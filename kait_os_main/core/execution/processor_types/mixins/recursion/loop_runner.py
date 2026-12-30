"""Recursion loop runner implementation."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import nullcontext
from typing import Any

from kait_os_main.core.common.enums import RecursionCheckpointPhase
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.typed_contracts import PromptProjectionState
from kait_os_main.core.execution.control_mode import ExecutionMode
from kait_os_main.contracts.execution_limits import resolve_effective_tool_iteration_limit
from kait_os_main.core.execution.browser_auth_wait import (
    BrowserAuthVerificationRequired,
    BrowserAuthWait,
    BrowserAuthWaitResume,
)
from kait_os_main.core.execution.park_wait import ParkWaitResume, validate_park_wait
from kait_os_main.utils.json_utils import safe_json_dumps

from .exceptions import RecursionCancelledException
from .loop_iteration_executor import IterationCycle, RecursionIterationExecutor
from . import native_web_search_interruption
from .state import RecursionState, RecursionStatus
from .structured_output import run_structured_output_mode, validate_and_setup_structured_output

logger = logging.getLogger(__name__)

_DEFAULT_CHECKPOINT_TASK_TIMEOUT_SECONDS = 0.25
_TOOL_FOLD_PROTOCOL_CORRECTION_BUDGET = 1


class RecursionLoopRunner:
    """RecursionMixin.run_recursion_loop의 실행 오케스트레이터."""

    def __init__(
        self,
        *,
        mixin: Any,
        messages: list[Any],
        llm: Any,
        processor: Any,
        processor_config: dict[str, Any],
        execution_logs: list[dict[str, Any]],
        session_id_str: str,
        step: int,
        total_steps: int,
        streaming_enabled: bool,
        get_ai_response: Any,
        user_id_str: str | None,
        ai_instance_id_str: str | None,
        execution_id_str: str | None,
        pipeline_state: dict[str, Any] | None,
        input_text: str,
        multimodal_content: Any,
        max_iterations: int,
        control_mode: str,
        segment_recorder: Any,
        hitl_resume_info: Any,
        checkpoint_writer: Any,
        turn_id_str: str | None = None,
        structured_hitl_resume: Any | None = None,
        unit_of_work: Any | None = None,
    ) -> None:
        self.mixin = mixin
        self.messages = messages
        self.llm = llm
        self.processor = processor
        self.processor_config = processor_config
        self.execution_logs = execution_logs
        self.session_id_str = session_id_str
        self.step = step
        self.total_steps = total_steps
        self.streaming_enabled = streaming_enabled
        self.get_ai_response = get_ai_response
        self.user_id_str = user_id_str
        self.ai_instance_id_str = ai_instance_id_str
        self.execution_id_str = execution_id_str
        self.pipeline_state = pipeline_state if isinstance(pipeline_state, dict) else {}

        self.turn_id_str = str(turn_id_str or "").strip() or None

        self.structured_hitl_resume = structured_hitl_resume
        self.structured_hitl_resume_consumed = False
        self.unit_of_work = unit_of_work
        self.input_text = input_text
        self.multimodal_content = multimodal_content
        self.max_iterations = max_iterations
        self.control_mode = control_mode
        self.segment_recorder = segment_recorder
        self.hitl_resume_info = hitl_resume_info
        self.checkpoint_writer = checkpoint_writer
        self._checkpoint_tasks: set[asyncio.Task[Any]] = set()

        self.final_output = ""
        self.text_accumulator: list[str] = []
        self.tool_logs: list[dict[str, Any]] = []
        self.initial_msg_count = 0
        self.hot_reignite_pending = False
        self.native_web_search_interruption_retries = 0
        self.persistent_reasoning_deadline_continuations = 0
        self.persistent_reasoning_deadline_no_progress_continuations = 0
        self.max_iterations_final_synthesis_attempts = 0
        self.tool_fold_protocol_correction_attempts = 0

        self.max_iterations_final_synthesis_status: str | None = None

        # Runtime-only provider prompt projection cache.
        # Durable/full message truth remains in self.messages; this shadow state
        # lets trim-mode provider calls reuse the already-compacted prompt prefix
        # across long recursion loops instead of re-trimming the same history on
        # every iteration.
        self.provider_prompt_projection_state: PromptProjectionState = {}

        self.hitl_resume_pending_tool: dict[str, Any] | None = None
        self.hitl_resume_ai_message_content: list[dict[str, Any]] | str | None = None

        self.effective_max_iterations = resolve_effective_tool_iteration_limit(max_iterations)
        self.recursion_state = RecursionState(max_iterations=max_iterations)
        self.iteration_executor = RecursionIterationExecutor(self)

    @staticmethod
    def _is_runtime_internal_message(message: Any) -> bool:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        return bool(
            metadata.get("kait_runtime_internal")
            or metadata.get("exclude_from_final_context")
            or metadata.get("exclude_from_canonical_turn_transcript")
        )

    @classmethod
    def _filter_persistable_new_messages(cls, messages: list[Any]) -> list[Any]:
        return [message for message in messages if not cls._is_runtime_internal_message(message)]

    async def run(self) -> AsyncGenerator[Any, None]:
        """재귀 루프 전체 실행."""
        recursion_started = time.perf_counter()
        terminal_status = "completed"
        emit_execution_trace(
            "recursion.loop.started",
            execution_id=self.execution_id_str,
            session_id=self.session_id_str,
            ai_instance_id=self.ai_instance_id_str,
            user_id=self.user_id_str,
            processor_id=str(getattr(self.processor, "processor_id", "") or "") or None,
            processor_name=str(getattr(self.processor, "name", "") or "") or None,
            streaming_enabled=self.streaming_enabled,
            max_iterations=self.max_iterations,
            effective_max_iterations=self.effective_max_iterations,

        )
        if not isinstance(self.structured_hitl_resume, BrowserAuthWaitResume) and (
            validate_and_setup_structured_output(self.processor_config, self.llm, self.processor)
        ):
            async for event in run_structured_output_mode(
                messages=self.messages,
                llm=self.llm,
                processor=self.processor,
                processor_config=self.processor_config,
                execution_logs=self.execution_logs,
                session_id_str=self.session_id_str,
                step=self.step,
                total_steps=self.total_steps,
                streaming_enabled=self.streaming_enabled,
                get_ai_response=self.get_ai_response,
                segment_recorder=self.segment_recorder,
                runtime_processor=self.mixin,
            ):
                yield event
            emit_execution_trace(
                "recursion.loop.finished",
                status="structured_output_completed",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )
            return

        # Canonical recursion history remains durable evidence only. Provider-facing
        # compatibility repair is owned by the deep-cloned provider projection in
        # execution_pipeline; assigning its synthetic rows back here makes the next
        # strict model-visible boundary reject the history it just repaired.
        self._initialize_state()
        self.emit_checkpoint(phase=RecursionCheckpointPhase.RECURSION_STARTED)

        async for event in self._emit_recursion_started_events():
            yield event

        async for event in self._prepare_hitl_resume():
            yield event

        if self.final_output:
            emit_execution_trace(
                "recursion.loop.finished",
                status="hitl_resume_final_output",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                current_iteration=getattr(self.recursion_state, "current_iteration", None),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )
            yield (self.final_output, self.recursion_state.to_dict(), [])
            return

        try:
            # Only the initialized loop owns transient provider projections.
            # No provider state enters the checkpoint or survives a closed generator.
            provider = getattr(self.llm, "provider", self.llm)
            begin = getattr(type(provider), "recursion_projection_scope", None)
            scope = begin(
                provider, user_id=self.user_id_str, session_id=self.session_id_str,
                execution_id=self.execution_id_str, turn_id=self.turn_id_str,
                processor_id=getattr(self.processor, "processor_id", None),
                recursion_id=self.recursion_state.recursion_id,
            ) if callable(begin) else nullcontext()
            with scope:
                async for event in self._run_iteration_steps():
                    yield event
            should_emit_finished = True
        except asyncio.CancelledError:
            terminal_status = "interrupted"
            self.recursion_state.interrupt("task_cancelled")
            emit_execution_trace(
                "recursion.loop.cancelled",
                status="interrupted",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                current_iteration=getattr(self.recursion_state, "current_iteration", None),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )
            raise
        except RecursionCancelledException as exc:
            terminal_status = "cancelled"
            self.recursion_state.interrupt("recursion_cancelled")
            emit_execution_trace(
                "recursion.loop.cancelled",
                status="interrupted",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                current_iteration=getattr(self.recursion_state, "current_iteration", None),
                error_type="RecursionCancelledException",
                error_message=str(exc),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )
            raise
        except Exception as exc:
            terminal_status = "error"
            self.recursion_state.fail(str(exc), {"exception": str(type(exc).__name__)})
            logger.error("[Recursion] Failed: %s", exc, exc_info=True)
            emit_execution_trace(
                "recursion.loop.exception",
                status="error",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                current_iteration=getattr(self.recursion_state, "current_iteration", None),
                error_type=type(exc).__name__,
                error_message=str(exc),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )
            raise
        finally:
            if "should_emit_finished" in locals() and should_emit_finished:
                async for event in self._emit_recursion_finished_events():
                    yield event
            await self._drain_checkpoint_tasks()
            emit_execution_trace(
                "recursion.loop.finished",
                status=terminal_status,
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                current_iteration=getattr(self.recursion_state, "current_iteration", None),
                recursion_status=str(getattr(self.recursion_state, "status", "") or ""),
                tool_log_count=len(self.tool_logs),
                text_fragment_count=len(self.text_accumulator),
                message_count=len(self.messages),
                duration_ms=int((time.perf_counter() - recursion_started) * 1000),
            )

        new_messages = self._filter_persistable_new_messages(self.messages[self.initial_msg_count :])
        yield (self.final_output, self.tool_logs, self.recursion_state.to_dict(), new_messages)

    def _has_pending_tool_fold_protocol_retry_call(self) -> bool:
        for message in reversed(self.messages):
            role = str(getattr(message, "role", "") or "").strip().lower()
            if role == "assistant":
                break
            if role != "tool":
                continue
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict) or not str(
                metadata.get("tool_fold_error_code") or ""
            ).strip():
                continue
            if metadata.get("tool_fold_retryable") is True:
                return True
            content = getattr(message, "content", None)
            if isinstance(content, dict) and content.get("retryable") is True:
                return True
        return False

    def _has_pending_tool_fold_continuation_call(self) -> bool:
        return bool(
            self._has_pending_tool_fold_protocol_retry_call()
            and self.tool_fold_protocol_correction_attempts
            < _TOOL_FOLD_PROTOCOL_CORRECTION_BUDGET
        )

    def _resolve_max_loop_slots(self) -> int:
        post_tool_final_retry_budget = (
            self.iteration_executor._resolve_post_tool_final_continuation_retry_budget()
        )
        # A post-tool-final retry is a normal continuation: it can either answer
        # directly or call another tool. Reserve one slot for the retry provider
        # turn and one bounded settlement slot for a final answer after a retry
        # tool result.
        post_tool_final_extra_slots = post_tool_final_retry_budget * 2
        native_web_search_retry_budget = (
            native_web_search_interruption.resolve_retry_budget(getattr(self, "processor_config", None))
        )
        provider_stream_recovery_budget = (
            self.iteration_executor.post_tool_provider_stream_recovery.resolve_budget(self.processor_config)
        )
        return (
            self.effective_max_iterations
            + post_tool_final_extra_slots
            + native_web_search_retry_budget
            + provider_stream_recovery_budget
            # Mixed activation/execute is admitted in one finalized batch. Reserve
            # only one bounded correction turn for genuinely malformed fold calls.
            + (1 if getattr(self.processor, "tool_fold_plan", None) is not None else 0)
            + 1  # exactly one tools-disabled max-iteration final-synthesis slot
        )

    async def _run_iteration_steps(self) -> AsyncGenerator[Any, None]:
        exhausted_max_iterations = False
        iteration_slots_used = 0
        max_loop_slots = self._resolve_max_loop_slots()

        while iteration_slots_used < max_loop_slots:
            next_iteration = self.iteration_executor.resolve_next_iteration_index()

            if (
                iteration_slots_used >= self.effective_max_iterations
                and not self.iteration_executor._has_pending_post_tool_final_continuation_call()
                and not self.iteration_executor._has_pending_native_web_search_interruption_call()
                and not self.iteration_executor._has_pending_persistent_reasoning_continuation_call()
                and not self.iteration_executor.post_tool_provider_stream_recovery.has_pending_call()
                and not self.iteration_executor._has_pending_max_iterations_final_synthesis_call()
                and not self._has_pending_tool_fold_continuation_call()
            ):
                if not self.iteration_executor._schedule_max_iterations_final_synthesis(
                    iteration=next_iteration
                ):
                    exhausted_max_iterations = True
                    break

            uses_tool_fold_protocol_correction_slot = bool(
                iteration_slots_used >= self.effective_max_iterations
                and self._has_pending_tool_fold_protocol_retry_call()
                and self.tool_fold_protocol_correction_attempts
                < _TOOL_FOLD_PROTOCOL_CORRECTION_BUDGET
            )

            iteration_started = time.perf_counter()
            emit_execution_trace(
                "recursion.iteration.started",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                iteration=next_iteration,
                message_count=len(self.messages),
            )
            yield_count = 0
            yield_total_s = yield_max_s = 0.0
            async for event in self.iteration_executor.run_iterations():
                yielded_at = time.perf_counter()
                yield event
                resumed_at = time.perf_counter()
                elapsed = resumed_at - yielded_at
                yield_count += 1
                yield_total_s += elapsed
                yield_max_s = max(yield_max_s, elapsed)
                current = getattr(self.iteration_executor, "last_cycle", None)
                if isinstance(current, IterationCycle):
                    current.delivery_timing.observe_yield(yielded_at, resumed_at)
            if uses_tool_fold_protocol_correction_slot:
                self.tool_fold_protocol_correction_attempts += 1

            cycle = self.iteration_executor.last_cycle
            # A deadline-renewal continuation is not new work: it resumes the
            # unfinished turn after the provider's 24h window rolled over, so it
            # must not consume the user's iteration budget (which would cut the
            # unlimited default short at the sentinel).
            if not bool(getattr(cycle, "compaction_boundary_restart", False)) and not bool(
                getattr(cycle, "persistent_reasoning_deadline_continuation_attempt", None) is not None
            ):
                iteration_slots_used += 1
            iteration_finished = time.perf_counter()
            delivery = cycle.delivery_timing if isinstance(cycle, IterationCycle) else None
            # A budget boundary can return before allocating a new cycle.
            if delivery is not None and delivery.resolved_at is not None and delivery.resolved_at < iteration_started:
                delivery = None
            emit_execution_trace(
                "recursion.iteration.finished",
                execution_id=self.execution_id_str,
                recursion_id=getattr(self.recursion_state, "recursion_id", None),
                iteration=getattr(cycle, "iteration", next_iteration),
                should_break=getattr(cycle, "should_break", None),
                should_continue=getattr(cycle, "should_continue", None),
                yield_to_next_step=getattr(cycle, "yield_to_next_step", None),
                tool_call_count=len(getattr(cycle, "tool_calls", []) or []),
                tool_event_count=len(getattr(cycle, "tool_events", []) or []),
                ai_text_length=len(getattr(cycle, "ai_text", "") or ""),
                duration_ms=int((iteration_finished - iteration_started) * 1000),
                yield_count=yield_count,
                yield_wait_ms_total=round(yield_total_s * 1000, 3),
                yield_wait_ms_max=round(yield_max_s * 1000, 3),
                **(delivery.trace_fields(iteration_finished) if delivery is not None else {}),
            )
            if cycle is None:
                break
            if cycle.should_break:
                break
            if self.recursion_state.status in (
                RecursionStatus.COMPLETED,
                RecursionStatus.FAILED,
                RecursionStatus.MAX_ITERATIONS_REACHED,
            ):
                break
        else:
            if (
                not self.iteration_executor._has_pending_post_tool_final_continuation_call()
                and not self.iteration_executor._has_pending_native_web_search_interruption_call()
                and not self.iteration_executor._has_pending_persistent_reasoning_continuation_call()
                and not self.iteration_executor.post_tool_provider_stream_recovery.has_pending_call()
                and not self.iteration_executor._has_pending_max_iterations_final_synthesis_call()
                and not self._has_pending_tool_fold_continuation_call()
            ):
                exhausted_max_iterations = True

        if exhausted_max_iterations:
            self.iteration_executor._mark_max_iterations_exhausted()

    def _initialize_state(self) -> None:
        """초기 상태 설정."""
        logger.debug(
            "[RecursionMixin] run_recursion_loop started with segment_recorder=%s (type: %s)",
            self.segment_recorder is not None,
            type(self.segment_recorder).__name__ if self.segment_recorder else "None",
        )
        logger.debug(
            "[RecursionMixin] max_iterations=%s, effective=%s",
            self.max_iterations,
            self.effective_max_iterations,
        )

        self.recursion_state.start(
            session_id=self.session_id_str,
            processor_name=self.processor.name,
            initial_message_count=len(self.messages),
            max_iterations=self.max_iterations,
        )
        structured_payload = getattr(self.structured_hitl_resume, "structured_resume", None)
        if isinstance(self.structured_hitl_resume, BrowserAuthWaitResume):
            wait = self.structured_hitl_resume.wait
            if not isinstance(wait, BrowserAuthWait):
                raise BrowserAuthVerificationRequired("invalid browser auth wait")
            wait.journal_binding()
            self.recursion_state.recursion_id = wait.recursion_id
            self.recursion_state.current_iteration = wait.iteration
        elif isinstance(self.structured_hitl_resume, ParkWaitResume):
            # Kind-neutral: the wait already carries the interrupted micro-step,
            # so reopening it settles that occurrence without replaying the call.
            wait = self.structured_hitl_resume.wait
            validate_park_wait(wait)
            self.recursion_state.recursion_id = wait.recursion_id
            self.recursion_state.current_iteration = wait.iteration
        elif isinstance(structured_payload, dict):
            recursion_id = str(structured_payload.get("recursion_id") or "").strip()
            if not recursion_id:
                raise RuntimeError("structured recursion HITL resume recursion_id is required")
            iteration = structured_payload.get("iteration")
            if isinstance(iteration, bool) or not isinstance(iteration, int) or iteration < 0:
                raise RuntimeError("structured recursion HITL resume iteration is invalid")
            self.recursion_state.recursion_id = recursion_id
            # The checkpoint stores the 0-based interrupted iteration. Keeping the
            # state count at that index makes resolve_next_iteration_index() reopen
            # exactly that micro-step for settlement without replaying its provider call.
            self.recursion_state.current_iteration = iteration
        self.recursion_state.log_monitoring_summary("recursion_started")
        self.initial_msg_count = len(self.messages)
        self._normalize_control_mode()

    def _normalize_control_mode(self) -> None:
        """Manual mode 미구현 경고 및 auto mode 폴백 로그 유지."""
        manual_mode = str(self.control_mode).lower() == ExecutionMode.MANUAL.value
        if not manual_mode:
            return

        logger.warning(
            "[RecursionMixin] Manual control mode requested but NOT IMPLEMENTED. "
            "Falling back to auto mode. Use InterruptEdge for Human-in-the-loop."
        )

    async def _emit_recursion_started_events(self) -> AsyncGenerator[str, None]:
        """재귀 시작 이벤트 전송."""
        if self.streaming_enabled:
            yield safe_json_dumps({"event": "recursion_started", "data": self.recursion_state.to_dict()})

    async def _prepare_hitl_resume(self) -> AsyncGenerator[str, None]:
        """HITL 재개 흐름 처리."""
        if not self.hitl_resume_info:
            return

        resume_context = {
            "pending_tool": None,
            "start_iteration": 0,
            "ai_message_content": None,
            "is_rejected": False,
            "rejection_message": None,
        }

        async for event in self.mixin._handle_hitl_resume_flow(
            self.hitl_resume_info,
            self.recursion_state,
            self.streaming_enabled,
            resume_context,
        ):
            yield event

        if resume_context["is_rejected"]:
            self.final_output = resume_context["rejection_message"] or ""
            return

        self.hitl_resume_pending_tool = resume_context["pending_tool"]
        self.hitl_resume_ai_message_content = resume_context["ai_message_content"]

    async def _emit_recursion_finished_events(self) -> AsyncGenerator[str, None]:
        """재귀 종료 이벤트 전송."""
        self.recursion_state.complete(self.final_output)
        self.emit_checkpoint(
            phase=RecursionCheckpointPhase.RECURSION_FINISHED,
            ai_text=self.final_output,
            iteration=max(self.recursion_state.current_iteration - 1, 0),
        )
        self.recursion_state.log_monitoring_summary("recursion_finished")
        if self.streaming_enabled:
            yield safe_json_dumps({"event": "recursion_finished", "data": self.recursion_state.to_dict()})

    async def _drain_checkpoint_tasks(self) -> None:
        if not self._checkpoint_tasks:
            return
        pending = tuple(self._checkpoint_tasks)
        self._checkpoint_tasks.clear()
        results = await asyncio.gather(*pending, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.debug("[Recursion] checkpoint task drain ignored exception: %s", result)

    def _resolve_checkpoint_task_timeout_seconds(self) -> float:
        writer_timeout = getattr(self.checkpoint_writer, "write_timeout_seconds", None)
        if isinstance(writer_timeout, (int, float)) and writer_timeout > 0:
            return float(writer_timeout)
        return _DEFAULT_CHECKPOINT_TASK_TIMEOUT_SECONDS

    def emit_checkpoint(
        self,
        *,
        phase: RecursionCheckpointPhase | str,
        iteration: int | None = None,
        ai_text: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        response_metadata: dict[str, Any] | None = None,
        hitl_info: dict[str, Any] | None = None,
    ) -> None:
        """체크포인트 기록을 fire-and-forget으로 트리거한다."""
        if self.checkpoint_writer is None:
            return

        kwargs: dict[str, Any] = {
            "phase": phase,
            "recursion_state": self.recursion_state,
            "iteration": iteration,
            "step": self.step,
            "total_steps": self.total_steps,
            "execution_id": self.execution_id_str,
            "ai_text": ai_text,
            "text_accumulator": list(self.text_accumulator),
            "tool_calls": tool_calls or [],
            "tool_events": tool_events or [],
            "segment_context": self._resolve_segment_context(),
            "response_metadata": response_metadata or {},
            "hitl_info": hitl_info or {},
        }
        checkpoint_timeout_seconds = self._resolve_checkpoint_task_timeout_seconds()

        async def _write() -> None:
            try:
                await asyncio.wait_for(
                    self.checkpoint_writer.write_checkpoint(**kwargs),
                    timeout=checkpoint_timeout_seconds,
                )
            except TimeoutError:
                logger.debug(
                    "[Recursion] checkpoint write timed out: phase=%s timeout=%.3fs",
                    phase,
                    checkpoint_timeout_seconds,
                )
            except Exception as exc:
                logger.debug("[Recursion] checkpoint write skipped: phase=%s error=%s", phase, exc)

        task = asyncio.create_task(_write())
        self._checkpoint_tasks.add(task)
        task.add_done_callback(lambda finished: self._checkpoint_tasks.discard(finished))

    def _resolve_segment_context(self) -> dict[str, Any]:
        if not self.segment_recorder:
            return {}
        segment_context = getattr(self.segment_recorder, "segment_context", None)
        if isinstance(segment_context, dict):
            return dict(segment_context)
        return {}


__all__ = ["RecursionLoopRunner"]
