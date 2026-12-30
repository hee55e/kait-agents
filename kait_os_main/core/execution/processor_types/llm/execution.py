"""Execution flow mixin for LLMProcessorType."""
import asyncio
import copy
import logging
from kait_os_main.core.llm_direct.base import stream_lifetime
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import uuid4

from pydantic import ValidationError

from kait_os_main.core.common.content import extract_text, is_media_part, is_multimodal
from kait_os_main.core.common.error_payload import extract_error_message
from kait_os_main.core.common.events import (
    COMPACTION_BOUNDARY_RESTART_EVENT,
    COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY,
    InternalEventType,
    get_event_trace_context,
)

from kait_os_main.core.common.terminal_finality import worker_provider_response_successful_terminal
from kait_os_main.core.common.typed_contracts import PromptProjectionState
from kait_os_main.core.execution.response_modes import StreamingHandler
from kait_os_main.schemas.message import Message
from kait_os_main.schemas.node_configs import LlmProcessorConfig
from kait_os_main.tools.allowed_tools import resolve_processor_hard_bound_tool_names

from .execution_payload import LLMExecutionPayloadMixin
from . import predictive_compaction
from .tool_fold import parse_tool_exposure_policy
from .streaming_tool_scheduler import (
    StreamingToolExecutionKey,
    StreamingToolExecutionRuntime,
    StreamingToolExecutionRuntimeStore,
)
from .turn_owner import LLMTurnOwner

# Literal, not an import: the ordinary chat turn runs through here too and
# must decide "is this a worker turn?" before loading any worker module.
_SUBAGENT_WORKER_PIPELINE_KEY = "subagent_worker"

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class _StrategyExecutionResult:
    final_output: Any = ""
    tool_logs: list[Any] = field(default_factory=list)
    recursion_state: Any = None
    new_messages_for_turn: list[Any] = field(default_factory=list)


class LLMExecutionFlowMixin(LLMExecutionPayloadMixin):
    """`execute`/`stream` orchestration extracted from LLMProcessorType."""

    _COMPACTION_REENTRY_BASE_DELAY_SECONDS = 0.01
    _COMPACTION_REENTRY_MAX_DELAY_SECONDS = 1.0
    _MAX_CONSECUTIVE_COMPACTION_OPERATIONAL_REENTRIES = 16

    @asynccontextmanager
    async def _runtime_db_phase(self, purpose: str):
        if self.db is not None:
            yield self.db
            return
        unit_of_work = getattr(self, "unit_of_work", None)
        if unit_of_work is None:
            yield None
            return
        async with unit_of_work.open(purpose) as phase_db:
            yield phase_db

    async def _refresh_tool_exposure_policy_from_db(self, processor: Any) -> None:
        """Adopt an out-of-band Tool Fold policy edit before the next provider call.

        The invocation-local processor copy is frozen at turn start, so a policy
        edited in the DB mid-turn stays invisible here while fresh authority
        revalidation (which reads the DB) rejects every folded call for the rest
        of the execution with ``policy_revision_changed``. Re-reading only the
        exposure policy lets the existing in-turn hot-rebind path run instead.
        """
        plan = getattr(processor, "tool_fold_plan", None)
        authorities = getattr(plan, "authorities", None)
        if not isinstance(authorities, dict) or not authorities:
            return
        processor_id = getattr(processor, "processor_id", None) or getattr(processor, "id", None)
        if not processor_id:
            return
        local_config = getattr(processor, "config", None)
        if not isinstance(local_config, dict):
            return
        try:
            from uuid import UUID

            from kait_os_main.crud.ai.crud_cognitive_architecture import get_processor_unit

            async with self._runtime_db_phase("processor.tool_fold_policy_refresh") as db:
                if db is None:
                    return
                fresh_row = await get_processor_unit(db, UUID(str(processor_id)))
                fresh_config = getattr(fresh_row, "config", None)
        except Exception:
            logger.warning(
                "[LLMExecutionFlow] Tool Fold policy refresh unavailable; keeping the bound policy.",
                exc_info=True,
            )
            return
        if not isinstance(fresh_config, dict):
            return
        fresh_raw_policy = fresh_config.get("tool_exposure_policy")
        if not isinstance(fresh_raw_policy, dict):
            return
        try:
            fresh_policy = parse_tool_exposure_policy(fresh_config)
        except Exception:
            logger.warning(
                "[LLMExecutionFlow] Fresh Tool Fold policy is invalid; keeping the bound policy."
            )
            return
        if fresh_policy is None:
            return
        try:
            local_policy = parse_tool_exposure_policy(local_config)
        except Exception:
            local_policy = None
        if local_policy is not None and local_policy.policy_revision == fresh_policy.policy_revision:
            return
        local_config["tool_exposure_policy"] = copy.deepcopy(fresh_raw_policy)

    def _ensure_streaming_tool_runtime_store(self) -> StreamingToolExecutionRuntimeStore:
        store = getattr(self, "_streaming_tool_runtime_store", None)
        if isinstance(store, StreamingToolExecutionRuntimeStore):
            return store
        store = StreamingToolExecutionRuntimeStore()
        setattr(self, "_streaming_tool_runtime_store", store)
        return store

    @staticmethod
    def _build_streaming_tool_execution_key(
        *,
        session_id_str: str | None,
        step: int,
        iteration: int,
        recursion_id: str | None = None,
        execution_id: str | None = None,
    ) -> StreamingToolExecutionKey:
        return StreamingToolExecutionKey.from_runtime(
            session_id=session_id_str,
            execution_id=execution_id,
            recursion_id=recursion_id,
            step=step,
            iteration=iteration,
        )

    def open_streaming_tool_runtime(
        self,
        *,
        tool_handler: Any,
        processor: Any,
        processor_config: dict[str, Any],
        step: int,
        iteration: int,
        streaming_enabled: bool,
        recursion_id: str | None,
        session_id_str: str | None,
        execution_id: str | None,
    ) -> StreamingToolExecutionRuntime:
        runtime = StreamingToolExecutionRuntime(
            key=self._build_streaming_tool_execution_key(
                session_id_str=session_id_str,
                step=step,
                iteration=iteration,
                recursion_id=recursion_id,
                execution_id=execution_id,
            ),
            tool_handler=tool_handler,
            processor=processor,
            processor_config=processor_config,
            step=step,
            iteration=iteration,
            streaming_enabled=streaming_enabled,
            recursion_id=recursion_id,
        )
        return self._ensure_streaming_tool_runtime_store().start(runtime)

    def consume_prestarted_streaming_tool_tasks(
        self,
        *,
        tool_calls: list[dict[str, Any]] | None,
        session_id_str: str | None,
        step: int,
        iteration: int,
        recursion_id: str | None = None,
        execution_id: str | None = None,
    ) -> dict[str, asyncio.Task[Any]]:
        key = self._build_streaming_tool_execution_key(
            session_id_str=session_id_str,
            step=step,
            iteration=iteration,
            recursion_id=recursion_id,
            execution_id=execution_id,
        )
        return self._ensure_streaming_tool_runtime_store().consume_prestarted_tasks(key, tool_calls)

    async def finalize_streaming_tool_runtime(
        self,
        runtime: StreamingToolExecutionRuntime | None,
        *,
        tool_calls: list[dict[str, Any]] | None,
    ) -> None:
        await self._ensure_streaming_tool_runtime_store().finalize_runtime(runtime, tool_calls)

    async def cancel_streaming_tool_runtime(self, runtime: StreamingToolExecutionRuntime | None) -> None:
        await self._ensure_streaming_tool_runtime_store().cancel_runtime(runtime)

    async def _rollback_failed_transaction(self, *, context: str, error: Exception | None = None) -> None:
        """
        DB 트랜잭션이 실패 상태로 남아 후속 쿼리가 연쇄 실패하는 것을 방지한다.

        주로 compaction처럼 "실패를 경고로만 처리"하는 경로에서 사용한다.
        """
        db_session = getattr(self, "db", None)
        if db_session is None:
            return
        try:
            await db_session.rollback()
            if error is None:
                logger.warning("[LLMExecutionFlow] Rolled back failed transaction (%s).", context)
            else:
                logger.warning(
                    "[LLMExecutionFlow] Rolled back failed transaction (%s): %s",
                    context,
                    error,
                )
        except Exception as rollback_exc:
            logger.warning(
                "[LLMExecutionFlow] Rollback failed after %s error (%s): %s",
                context,
                error,
                rollback_exc,
            )

    @staticmethod
    def _build_validation_error_event(exc: ValidationError) -> dict[str, Any]:
        from ..mixins.error_handling import create_validation_error

        error = create_validation_error(
            "llm_processor",
            f"Invalid LLM configuration: {extract_error_message(exc)}",
            field_name="config",
        )
        error_payload = error.to_dict()
        message = error_payload.get("message") or error_payload.get("error") or "Invalid LLM configuration"
        return {"type": "error", "message": message, "details": error_payload}

    @staticmethod
    def _merge_processor_config(base_config: dict[str, Any] | None, runtime_config: dict[str, Any] | None) -> dict[str, Any]:
        """
        Merge runtime overrides onto persisted processor config.

        Contract:
        - runtime `None` values MUST NOT wipe persisted values.
        - nested dicts are merged recursively so partial overrides don't drop siblings.
        """
        merged: dict[str, Any] = dict(base_config or {})

        def _deep_merge_skip_none(target: dict[str, Any], incoming: dict[str, Any]) -> None:
            for key, value in incoming.items():
                if value is None:
                    continue
                existing = target.get(key)
                if isinstance(existing, dict) and isinstance(value, dict):
                    _deep_merge_skip_none(existing, value)
                    continue
                target[key] = value

        if isinstance(runtime_config, dict):
            _deep_merge_skip_none(merged, runtime_config)
        return merged

    def _prepare_streaming_runtime(
        self, input_data: dict[str, Any], context: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        streaming_handler = StreamingHandler()
        streaming_handler.reset_for_new_turn()

        processor = context.get("processor")
        if not processor:
            return None, {"type": "error", "message": "No processor in context"}

        pipeline_state = context.get("pipeline_state", {})
        streaming_handler.inject_initial_segments(pipeline_state)
        if hasattr(streaming_handler, "set_segment_context"):
            streaming_handler.set_segment_context(
                group_id=pipeline_state.get("parallel_group_id"),
                node_id=pipeline_state.get("node_id"),
            )

        runtime = {
            "streaming_handler": streaming_handler,
            "processor": processor,
            "pipeline_state": pipeline_state,
            "input_text": input_data.get("text", ""),
            "execution_logs": context.get("execution_logs", []),
            "step": context.get("step", 1),
            "total_steps": context.get("total_steps", 1),
            "multimodal_content": input_data.get("multimodal_content"),
        }
        return runtime, None

    @staticmethod
    def _has_multimodal_in_messages(messages: list[Message], has_multimodal_in_db: bool) -> bool:
        if has_multimodal_in_db:
            return True

        for msg in messages:
            if hasattr(msg, "content") and is_multimodal(getattr(msg, "content", None)):
                return True
        return False

    @staticmethod
    def _apply_multimodal_policy(messages: list[Message], multimodal_enabled: bool) -> None:
        if multimodal_enabled:
            return

        for msg in messages:
            if msg.content and isinstance(msg.content, list):
                preserved_parts: list[Any] = []
                for part in msg.content:
                    if is_media_part(part):
                        continue
                    preserved_parts.append(part)
                msg.content = preserved_parts

    @staticmethod
    def _resolve_multimodal_enabled(
        *,
        processor_config: dict[str, Any],
        has_multimodal_payload: bool,
        model_supports_vision: bool | None = None,
    ) -> bool:
        """
        Resolve multimodal policy with explicit model capability guard.

        Policy:
        - `multimodal` key exists -> hard policy (explicit user intent)
        - fallback to `supports_vision` only when `multimodal` is absent
        - if model capability explicitly says vision unsupported, force text-only
        """
        if "multimodal" in processor_config:
            enabled = bool(processor_config.get("multimodal"))
        else:
            enabled = True

        if model_supports_vision is False and enabled:
            if has_multimodal_payload:
                logger.warning(
                    "[LLMExecutionFlow] Model does not support vision; forcing text-only multimodal policy."
                )
            return False
        return enabled

    @classmethod
    def _resolve_compaction_reentry_delay_seconds(
        cls,
        recovery_cycle: int | None,
    ) -> float:
        """Return a capped cooperative backoff for repeated non-progress cycles."""

        try:
            cycle = int(recovery_cycle or 0)
        except (TypeError, ValueError):
            cycle = 0
        if cycle <= 0:
            return 0.0
        exponent = min(cycle - 1, 16)
        return min(
            cls._COMPACTION_REENTRY_BASE_DELAY_SECONDS * (2**exponent),
            cls._COMPACTION_REENTRY_MAX_DELAY_SECONDS,
        )

    @classmethod
    async def _yield_compaction_reentry_control(
        cls,
        *,
        recovery_cycle: int | None = None,
    ) -> None:
        """Yield with capped backoff before an operational compaction re-entry."""

        await asyncio.sleep(
            cls._resolve_compaction_reentry_delay_seconds(recovery_cycle)
        )

    @staticmethod
    def _compaction_restart_has_durable_boundary(event_data: dict[str, Any]) -> bool:
        snapshot_id = str(event_data.get("snapshot_id") or "").strip()
        try:
            boundary_index = int(event_data.get("boundary_index"))
        except (TypeError, ValueError):
            boundary_index = None
        return bool(snapshot_id and boundary_index is not None and boundary_index >= 0)

    def _build_ai_response_wrapper(
        self,
        *,
        streaming_enabled: bool,
        processor_config: dict[str, Any],
        model_name: str,
        provider: str,
        supports_vision: bool,
        has_multimodal_in_history: bool,
        current_turn_messages: list[Message],
        streaming_handler: StreamingHandler,
        context_token_trace: dict[str, Any] | None,
        tool_binding_trace: dict[str, Any] | None,
        multimodal_enabled: bool,
        binding_context: dict[str, Any],
        initial_binding_signature: tuple[tuple[str, ...], str],
        turn_id: str | None = None,
        turn_stage_emitter: Callable[..., str | None] | None = None,
    ) -> Callable[..., AsyncGenerator[Any, None]]:
        from .prompt_pin_refresh import PromptPinRefresh

        pin_refresh = PromptPinRefresh.from_context(binding_context, multimodal_enabled, context_token_trace)
        graph = binding_context.get("pipeline_state")
        graph = graph if isinstance(graph, dict) else {}
        active_llm_ref: dict[str, Any] = {"llm": None}
        active_tool_binding_trace_ref: dict[str, Any | None] = {"trace": tool_binding_trace}
        last_binding_signature = initial_binding_signature
        startup_history_admission_state: dict[str, bool] = {"applied": False}
        pre_call_overflow_recovery_state: dict[str, Any] = {
            "bridge_attempts": 0,
            "last_failure": None,
            "last_bridge": None,
        }
        compaction_reentry_state: dict[str, Any] = {
            "consecutive_operational_reentries": 0,
            "last_recovery_phase": None,
        }
        predictive_compaction_state: dict[str, Any] = {
            "generation": str(uuid4()),
            "task": None,
            "ready_candidate": None,
            "context_key": None,
            "closed": False,
        }

        tool_fold_activation_state: dict[str, Any] = {"activated_names": set()}

        async def get_ai_response_wrapper(
            llm,
            messages,
            processor,
            iteration,
            step,
            total_steps,
            execution_logs,
            session_id_str,
            recursion_id=None,
            execution_id=None,
            processor_config_override: dict[str, Any] | None = None,
            prompt_projection_state: PromptProjectionState | None = None,
        ):
            nonlocal last_binding_signature

            if active_llm_ref["llm"] is None:
                active_llm_ref["llm"] = llm

            await self._refresh_tool_exposure_policy_from_db(processor)
            current_allowed_tools_signature = tuple(
                resolve_processor_hard_bound_tool_names(processor)
            )
            current_processor_config = getattr(processor, "config", None)
            current_exposure_policy = parse_tool_exposure_policy(
                current_processor_config if isinstance(current_processor_config, dict) else None
            )
            current_policy_revision = (
                current_exposure_policy.policy_revision if current_exposure_policy is not None else ""
            )
            current_binding_signature = (
                current_allowed_tools_signature,
                current_policy_revision,
            )
            rebind = None
            if current_binding_signature != last_binding_signature:
                rebind = "binding" if current_allowed_tools_signature != last_binding_signature[0] else "policy"
                previous_tool_fold_plan = getattr(processor, "tool_fold_plan", None)
                tool_fold_activation_state["activated_names"].clear()
                try:
                    rebinding_result = await self._binding_manager.bind_tools(
                        active_llm_ref["llm"],
                        processor,
                        binding_context,
                    )
                    if isinstance(rebinding_result, tuple):
                        if rebinding_result:
                            active_llm_ref["llm"] = rebinding_result[0]
                        active_tool_binding_trace_ref["trace"] = (
                            rebinding_result[2] if len(rebinding_result) >= 3 else None
                        )
                    else:
                        active_llm_ref["llm"] = rebinding_result
                        active_tool_binding_trace_ref["trace"] = None
                    last_binding_signature = current_binding_signature
                    logger.info(
                        "[LLMExecutionFlow] Hot-rebound tools in-turn (binding signature changed): "
                        "allowed_tools=%s policy_revision=%s",
                        list(current_allowed_tools_signature),
                        current_policy_revision or None,
                    )
                except Exception:
                    setattr(processor, "tool_fold_plan", previous_tool_fold_plan)
                    last_binding_signature = ((), "__kait_tool_rebind_failed__")
                    logger.exception(
                        "[LLMExecutionFlow] In-turn tool hot-rebind failed; refusing stale provider binding."
                    )
                    raise

            effective_processor_config = self._merge_processor_config(
                processor_config,
                processor_config_override,
            )
            pending_compaction_restart_marker: dict[str, Any] | None = None
            while True:
                should_restart_after_compaction = False
                should_yield_before_restart = False
                exported_operational_reentry = False
                call_processor_config = dict(effective_processor_config)
                if pending_compaction_restart_marker is not None:
                    call_processor_config[COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY] = dict(
                        pending_compaction_restart_marker
                    )
                    pending_compaction_restart_marker = None
                async with stream_lifetime(aclosing(self._get_ai_response(
                    llm=active_llm_ref["llm"],
                    messages=messages,
                    processor=processor,
                    iteration=iteration,
                    step=step,
                    total_steps=total_steps,
                    execution_logs=execution_logs,
                    session_id_str=session_id_str,
                    streaming_enabled=streaming_enabled,
                    processor_config=call_processor_config,
                    model_name=model_name,
                    provider=provider,
                    supports_vision=supports_vision,
                    has_multimodal_in_history=has_multimodal_in_history,
                    current_turn_messages=current_turn_messages,
                    recursion_id=recursion_id,
                    execution_id=execution_id,
                    turn_id=turn_id,
                    streaming_handler=streaming_handler,
                    context_token_trace=context_token_trace,
                    tool_binding_trace=active_tool_binding_trace_ref["trace"],
                    startup_history_admission_state=startup_history_admission_state,
                    pre_call_overflow_recovery_state=pre_call_overflow_recovery_state,
                    predictive_compaction_state=predictive_compaction_state,
                    predictive_candidate_generation=predictive_compaction_state["generation"],
                    predictive_tool_binding_signature=last_binding_signature,
                    prompt_pin_refresh=pin_refresh,
                    cache_rebind=rebind,
                    cache_activated=len(tool_fold_activation_state["activated_names"]),
                    cache_graph_group=graph.get("parallel_group_id"),
                    cache_branch=graph.get("node_id") if graph.get("parallel_group_id") else None,
                    prompt_projection_state=prompt_projection_state,
                    turn_stage_emitter=turn_stage_emitter,
                ))) as _owned_stream:
                    async for event in _owned_stream:
                        event_name = str(event.get("event") or "").strip() if isinstance(event, dict) else ""
                        if event_name == COMPACTION_BOUNDARY_RESTART_EVENT:
                            event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
                            recovery_phase = str(event_data.get("recovery_phase") or "").strip()
                            has_durable_boundary = self._compaction_restart_has_durable_boundary(
                                event_data
                            )
                            if has_durable_boundary:
                                # Adoption alone consumes the stored buffer prefix. A
                                # prediction made for the old prompt is now obsolete.
                                predictive_compaction.invalidate(predictive_compaction_state)
                            is_operational_reentry = bool(
                                recovery_phase and not has_durable_boundary
                            )
                            if is_operational_reentry:
                                operational_count = int(
                                    compaction_reentry_state.get(
                                        "consecutive_operational_reentries",
                                        0,
                                    )
                                    or 0
                                ) + 1
                                compaction_reentry_state[
                                    "consecutive_operational_reentries"
                                ] = operational_count
                                compaction_reentry_state["last_recovery_phase"] = recovery_phase
                                if (
                                    operational_count
                                    > self._MAX_CONSECUTIVE_COMPACTION_OPERATIONAL_REENTRIES
                                ):
                                    raise RuntimeError(
                                        "Compaction operational re-entry exhausted without a durable boundary "
                                        f"or provider response (phase={recovery_phase}, "
                                        f"attempts={operational_count})."
                                    )
                                exported_operational_reentry = recursion_id is not None
                            else:
                                compaction_reentry_state[
                                    "consecutive_operational_reentries"
                                ] = 0
                                compaction_reentry_state["last_recovery_phase"] = None
                            if recursion_id is None:
                                pending_compaction_restart_marker = dict(event_data)
                                should_restart_after_compaction = True
                                should_yield_before_restart = is_operational_reentry
                                break
                        yield event
                if not should_restart_after_compaction:
                    if not exported_operational_reentry:
                        compaction_reentry_state[
                            "consecutive_operational_reentries"
                        ] = 0
                        compaction_reentry_state["last_recovery_phase"] = None
                    break
                if should_yield_before_restart:
                    recovery_cycle = (
                        pending_compaction_restart_marker.get("recovery_cycle")
                        if isinstance(pending_compaction_restart_marker, dict)
                        else None
                    )
                    await self._yield_compaction_reentry_control(
                        recovery_cycle=recovery_cycle,
                    )

        def _restore_verified_continuation_admission() -> None:
            # A verified HITL successor restores a live pre-wait transcript, not
            # optional completed startup history. Do not drop its active tool
            # occurrence for lacking completed-history row bookkeeping. Normal
            # per-call token-budget/projection/compaction checks still run.
            startup_history_admission_state["applied"] = True

        setattr(
            get_ai_response_wrapper,
            "_restore_verified_continuation_admission",
            _restore_verified_continuation_admission,
        )

        setattr(get_ai_response_wrapper, "_tool_fold_activation_state", tool_fold_activation_state)
        setattr(
            get_ai_response_wrapper,
            "_predictive_compaction_state",
            predictive_compaction_state,
        )

        setattr(
            get_ai_response_wrapper,
            "_close_predictive_compaction_state",
            lambda: predictive_compaction.invalidate(predictive_compaction_state, close=True),
        )

        def _reset_current_turn_messages() -> None:
            current_turn_messages.clear()
            predictive_compaction.invalidate(predictive_compaction_state)

        setattr(
            get_ai_response_wrapper,
            "_reset_current_turn_messages",
            _reset_current_turn_messages,
        )

        if pin_refresh is not None:
            get_ai_response_wrapper._prompt_pin_refresh = pin_refresh
        return get_ai_response_wrapper

    def _configure_segment_capture(
        self, streaming_handler: StreamingHandler, processor_config: dict[str, Any]
    ) -> dict[str, bool]:
        resolver = self._response_segments_resolver
        response_segments = resolver.resolve(processor_config)
        capture_config = resolver.get_capture_config(response_segments, processor_config, "llm")
        streaming_handler.configure_capture(capture_config)
        return capture_config

    def _resolve_strategy(
        self,
        *,
        processor: Any,
        processor_config: dict[str, Any],
        context: dict[str, Any],
        bound_tool_names: list[str] | None = None,
    ) -> Any:
        strategy_name = self._select_execution_strategy(
            processor,
            processor_config,
            context,
            bound_tool_names=bound_tool_names,
        )
        return self._strategies.get(strategy_name, self._strategies["recursion"])

    def _build_checkpoint_context(
        self, pipeline_state: dict[str, Any]
    ) -> tuple[str, str | None, Any | None]:
        session_id_str = str(self.session_id) if self.session_id else "temp"
        user_id_for_checkpoint = str(self.user.user_id) if self.user else None
        execution_ctx = pipeline_state.get("_execution_context")
        execution_id = getattr(execution_ctx, "execution_id", None) if execution_ctx else None
        return session_id_str, user_id_for_checkpoint, execution_id

    @staticmethod
    def _normalize_turn_identity(value: Any) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None

    @classmethod
    def _resolve_stream_turn_identity(
        cls,
        pipeline_state: dict[str, Any],
    ) -> str | None:
        explicit_candidates: dict[str, str] = {}

        def _record(label: str, value: Any) -> None:
            normalized = cls._normalize_turn_identity(value)
            if normalized:
                explicit_candidates[label] = normalized

        _record("pipeline_state.turn_id", pipeline_state.get("turn_id"))
        execution_ctx = pipeline_state.get("_execution_context")
        if execution_ctx is not None:
            _record("pipeline_state._execution_context.turn_id", getattr(execution_ctx, "turn_id", None))
        for key in ("execution_input_data", "input_data"):
            input_data = pipeline_state.get(key)
            if isinstance(input_data, dict):
                _record(f"pipeline_state.{key}.turn_id", input_data.get("turn_id"))

        explicit_values = set(explicit_candidates.values())
        if len(explicit_values) > 1:
            raise RuntimeError(
                "LLM turn identity conflict across explicit pipeline sources: "
                f"{explicit_candidates}"
            )
        explicit_turn_id = next(iter(explicit_values), None)

        trace_context = get_event_trace_context()
        ambient_turn_id = cls._normalize_turn_identity(
            trace_context.get("turn_id") if isinstance(trace_context, dict) else None
        )
        if explicit_turn_id and ambient_turn_id and explicit_turn_id != ambient_turn_id:
            raise RuntimeError(
                "LLM turn identity conflict between explicit pipeline state and ambient event trace: "
                f"pipeline_turn_id={explicit_turn_id} ambient_turn_id={ambient_turn_id}"
            )
        return explicit_turn_id or ambient_turn_id

    @staticmethod
    def _extract_context_token_trace(context_payload: Any) -> dict[str, Any] | None:
        structured_context = context_payload
        if isinstance(structured_context, dict):
            structured_context = structured_context.get("context")
        if structured_context is None:
            return None

        trace = getattr(structured_context, "context_token_trace", None)
        if isinstance(trace, dict):
            return trace
        if isinstance(structured_context, dict):
            dict_trace = structured_context.get("context_token_trace")
            if isinstance(dict_trace, dict):
                return dict_trace
        return None

    @staticmethod
    def _requires_streaming_transport(llm: Any) -> bool:
        requires_streaming = getattr(llm, "requires_streaming", None)
        if callable(requires_streaming):
            return bool(requires_streaming())

        provider = getattr(llm, "provider", None)
        provider_requires_streaming = getattr(provider, "requires_streaming", None)
        if callable(provider_requires_streaming):
            return bool(provider_requires_streaming())

        return False

    async def _prepare_llm_setup(
        self, runtime: dict[str, Any], config: dict[str, Any]
    ) -> tuple[Any, str, bool, dict[str, Any], bool]:
        # Resolve node/runtime overrides before the first provider construction.
        # Otherwise the first call pins the persisted account, while token refresh
        # rebuilds from the later merged config and requests a different account.
        # Factory normalization must only mutate this invocation-local snapshot.
        processor = copy.copy(runtime["processor"])
        processor.config = self._merge_processor_config(
            copy.deepcopy(getattr(processor, "config", None) or {}),
            copy.deepcopy(config),
        )
        # Trusted local worker adapter: a subagent worker turn carries a
        # server-owned contract in pipeline state. It is applied to this
        # invocation-local copy only (system prompt, tool narrowing, model,
        # effort, max_turns); the persisted processor row is never mutated.
        # The key check comes FIRST: this is the ordinary chat path as well, and
        # a mixed-generation worker module must not be able to break it.
        turn_pipeline_state = runtime.get("pipeline_state")
        worker_contract = None
        if isinstance(turn_pipeline_state, dict) and turn_pipeline_state.get(
            _SUBAGENT_WORKER_PIPELINE_KEY
        ):
            from kait_os_main.core.agents.worker_adapter import apply_worker_contract_to_local_processor
            from kait_os_main.core.agents.worker_contract import (
                extract_worker_contract_from_pipeline_state,
            )

            worker_contract = extract_worker_contract_from_pipeline_state(turn_pipeline_state)
        if worker_contract is not None:
            processor = apply_worker_contract_to_local_processor(processor, worker_contract)
            refused_preloads = (runtime.get("pipeline_state") or {}).get("subagent_worker_preload_refused")
            if refused_preloads:
                # Required Skill preload could not be honoured verbatim: fail the
                # turn before any provider call rather than run without it.
                raise RuntimeError(
                    "subagent worker preload refused: "
                    + ", ".join(f"{item.get('name')} ({item.get('reason')})" for item in refused_preloads)
                )
        runtime["processor"] = processor
        # Per-session execution override (model connection, reasoning effort):
        # server-owned pipeline state, applied to this invocation-local copy only.
        session_override = (
            turn_pipeline_state.get("session_execution_override")
            if isinstance(turn_pipeline_state, dict)
            else None
        )
        if isinstance(session_override, dict) and session_override:
            from kait_os_main.core.execution.session_execution_override_runtime import (
                apply_session_execution_override_to_processor,
            )

            processor = await apply_session_execution_override_to_processor(
                processor,
                session_override,
                pipeline_state=turn_pipeline_state,
            )
            runtime["processor"] = processor
        # Provider credential/profile owners perform their own bounded lookups;
        # DirectLLM providers do not consume the phase session injected into
        # config.  Do not open or retain a checkout merely to construct a
        # provider, regardless of provider name.
        llm, model_name, streaming_enabled, processor_config = await self.llm_handler.prepare_llm_instance(
            processor,
            db=None,
        )
        streaming_enabled = bool(processor_config.get("streaming_enabled", streaming_enabled))
        if not streaming_enabled and self._requires_streaming_transport(llm):
            streaming_enabled = True
            processor_config["streaming_enabled"] = True
            logger.info(
                "[LLMExecutionFlow] Forced streaming_enabled=True for stream-only provider transport: processor=%s model=%s",
                getattr(runtime.get("processor"), "name", "unknown"),
                model_name,
            )
        debug_execution_logs = bool(processor_config.get("debug_execution_logs", False))
        return llm, model_name, streaming_enabled, processor_config, debug_execution_logs

    async def _build_stream_execution_context(
        self,
        *,
        llm: Any,
        llm_config: LlmProcessorConfig,
        model_name: str,
        streaming_enabled: bool,
        processor_config: dict[str, Any],
        runtime: dict[str, Any],
        context: dict[str, Any],
        turn_stage_emitter: Callable[..., str | None] | None = None,
    ) -> dict[str, Any]:
        binding_result = await self._binding_manager.bind_tools(
            llm,
            runtime["processor"],
            context,
        )
        tool_binding_trace = None
        if isinstance(binding_result, tuple):
            if len(binding_result) >= 3:
                llm, bound_tool_names, tool_binding_trace = binding_result[0], binding_result[1], binding_result[2]
            elif len(binding_result) == 2:
                llm, bound_tool_names = binding_result
            else:
                llm = binding_result[0]
                bound_tool_names = []
        else:
            llm = binding_result
            bound_tool_names = []
        messages, has_multimodal_in_db = self._context_manager.assemble_messages(
            context_payload=context.get("context"),
            llm_config=llm_config,
            input_text=runtime["input_text"],
            multimodal_content=runtime["multimodal_content"],
            llm_instance_config=getattr(llm, "config", None),
            request_metadata=runtime["pipeline_state"].get("request_metadata"),
        )
        context_token_trace = self._extract_context_token_trace(context.get("context"))

        provider = processor_config.get("provider", "openai")
        supports_vision: bool | None = None
        try:
            if hasattr(llm, "supports_vision") and callable(llm.supports_vision):
                supports_vision = bool(llm.supports_vision())
        except Exception:
            supports_vision = None
        has_multimodal_in_history = self._has_multimodal_in_messages(messages, has_multimodal_in_db)
        multimodal_enabled = self._resolve_multimodal_enabled(
            processor_config=processor_config,
            has_multimodal_payload=has_multimodal_in_history,
            model_supports_vision=supports_vision,
        )
        self._apply_multimodal_policy(messages, multimodal_enabled)

        captured_turn_id = self._resolve_stream_turn_identity(runtime["pipeline_state"])

        current_turn_messages: list[Message] = []
        get_ai_response = self._build_ai_response_wrapper(
            streaming_enabled=streaming_enabled,
            processor_config=processor_config,
            model_name=model_name,
            provider=provider,
            supports_vision=bool(supports_vision) if supports_vision is not None else False,
            has_multimodal_in_history=has_multimodal_in_history,
            current_turn_messages=current_turn_messages,
            streaming_handler=runtime["streaming_handler"],
            context_token_trace=context_token_trace,
            tool_binding_trace=tool_binding_trace,
            multimodal_enabled=multimodal_enabled,
            binding_context=context,
            initial_binding_signature=(
                tuple(resolve_processor_hard_bound_tool_names(runtime["processor"])),
                (
                    getattr(getattr(runtime["processor"], "tool_fold_plan", None), "policy_revision", "")
                    or ""
                ),
            ),
            turn_id=captured_turn_id,
            turn_stage_emitter=turn_stage_emitter,
        )
        segment_capture_config = self._configure_segment_capture(runtime["streaming_handler"], processor_config)
        strategy = self._resolve_strategy(
            processor=runtime["processor"],
            processor_config=processor_config,
            context=context,
            bound_tool_names=bound_tool_names,
        )
        session_id_str, user_id_for_checkpoint, execution_id = self._build_checkpoint_context(
            runtime["pipeline_state"]
        )

        return {
            "llm": llm,
            "messages": messages,
            "current_turn_messages": current_turn_messages,
            "get_ai_response": get_ai_response,
            "segment_capture_config": segment_capture_config,
            "strategy": strategy,
            "session_id_str": session_id_str,
            "user_id_for_checkpoint": user_id_for_checkpoint,
            "execution_id": execution_id,
            "context_token_trace": context_token_trace,
            "turn_id": captured_turn_id,
            "tool_binding_trace": tool_binding_trace,
        }

    async def _run_strategy_with_passthrough(
        self,
        *,
        strategy: Any,
        messages: list[Message],
        llm: Any,
        processor: Any,
        processor_config: dict[str, Any],
        execution_logs: list[dict[str, Any]],
        session_id_str: str,
        step: int,
        total_steps: int,
        streaming_enabled: bool,
        get_ai_response: Callable[..., AsyncGenerator[Any, None]],
        streaming_handler: StreamingHandler,
        control_mode: str,
        decision_timeout: Any,
        user_id_for_checkpoint: str | None,
        execution_id: Any | None,
        pipeline_state: dict[str, Any],
        input_text: str,
        multimodal_content: Any,
        turn_id: Any | None = None,
    ) -> AsyncGenerator[Any | _StrategyExecutionResult, None]:
        final_output: Any = ""
        recursion_state: Any = None
        new_messages_for_turn: list[Any] = []
        tool_logs: list[Any] = []

        from kait_os_main.core.execution.browser_auth_wait import BROWSER_AUTH_RESUME_KEY, BrowserAuthVerificationRequired
        from .strategies.recursion_strategy import RecursionExecutionStrategy

        request_metadata = pipeline_state.get("request_metadata") or {}
        if BROWSER_AUTH_RESUME_KEY in request_metadata and not isinstance(strategy, RecursionExecutionStrategy):
            raise BrowserAuthVerificationRequired("browser auth linked continuation requires recursion strategy")

        try:
            async for event in strategy.execute(
                processor_instance=self,
                messages=messages,
                llm=llm,
                processor=processor,
                processor_config=processor_config,
                execution_logs=execution_logs,
                session_id_str=session_id_str,
                step=step,
                total_steps=total_steps,
                streaming_enabled=streaming_enabled,
                get_ai_response=get_ai_response,
                segment_recorder=streaming_handler,
                control_mode=control_mode,
                decision_timeout=decision_timeout,
                user_id_str=user_id_for_checkpoint,
                ai_instance_id_str=str(self.ai_instance_id) if getattr(self, "ai_instance_id", None) else None,
                execution_id_str=str(execution_id) if execution_id else None,
                pipeline_state=pipeline_state,
                turn_id=turn_id,
                input_text=input_text,
                multimodal_content=multimodal_content,

                unit_of_work=getattr(self, "unit_of_work", None),
            ):
                if isinstance(event, tuple):
                    if len(event) == 4:
                        final_output, tool_logs, recursion_state, new_messages_for_turn = event
                    elif len(event) == 3:
                        final_output, recursion_state, new_messages_for_turn = event
                    else:
                        final_output, recursion_state = event
                    continue
                yield event
        finally:
            close_predictive_compaction_state = getattr(
                get_ai_response,
                "_close_predictive_compaction_state",
                None,
            )
            if callable(close_predictive_compaction_state):
                close_predictive_compaction_state()
            activation_state = getattr(get_ai_response, "_tool_fold_activation_state", None)
            if isinstance(activation_state, dict):
                activated_names = activation_state.get("activated_names")
                if isinstance(activated_names, set):
                    activated_names.clear()

        yield _StrategyExecutionResult(
            final_output=final_output,
            tool_logs=tool_logs,
            recursion_state=recursion_state,
            new_messages_for_turn=new_messages_for_turn,
        )

    @staticmethod
    def _merge_confirmed_streaming_terminal_identity_for_worker_wait(
        response_metadata: dict[str, object] | None,
        streaming_handler: StreamingHandler,
    ) -> dict[str, object]:
        """Admit only scalar provider identity from the latest verified stream."""
        merged = dict(response_metadata or {})
        if "response_status" in merged:
            return merged
        provider_metadata = getattr(streaming_handler, "response_metadata", None)
        if not isinstance(provider_metadata, dict):
            return merged
        response_status = provider_metadata.get("response_status")
        if not isinstance(response_status, str):
            return merged
        if worker_provider_response_successful_terminal(response_status):
            response_id_value = provider_metadata.get("openai_response_id") or provider_metadata.get("response_id")
            response_id = response_id_value.strip() if isinstance(response_id_value, str) else ""
            confirmed_id = provider_metadata.get("response_completion_confirmed_response_id")
            stream_error = provider_metadata.get("stream_error")
            if (
                provider_metadata.get("response_completion_confirmed") is not True
                or not response_id
                or confirmed_id != response_id
                or (isinstance(stream_error, dict) and stream_error)
            ):
                return merged
            for key in (
                "openai_response_id",
                "response_id",
                "response_status",
                "response_completion_confirmed",
                "response_completion_confirmed_response_id",
            ):
                value = provider_metadata.get(key)
                if isinstance(value, (str, bool)):
                    merged[key] = value
            return merged
        merged["response_status"] = response_status
        for key in ("openai_response_id", "response_id"):
            value = provider_metadata.get(key)
            if isinstance(value, str):
                merged[key] = value
        return merged

    def _process_final_response(
        self,
        *,
        recursion_state: object,
        final_output: object,
        tool_logs: list[object],
        segment_capture_config: dict[str, bool],
        streaming_handler: StreamingHandler,
        current_turn_messages: list[Message],
        messages: list[Message],
        processor: object,
        new_messages_for_turn: list[object] | None = None,
    ) -> tuple[
        dict[str, object],
        object,
        list[object],
        dict[str, object] | None,
        list[dict[str, object]] | None,
    ]:
        return LLMTurnOwner.process_final_response(
            recursion_state=recursion_state,
            final_output=final_output,
            tool_logs=tool_logs,
            streaming_handler=streaming_handler,
            processor=processor,
            new_messages_for_turn=new_messages_for_turn,
            terminal_identity_merger=self._merge_confirmed_streaming_terminal_identity_for_worker_wait,
        )

    async def _save_execution_log(self, log_entry: dict[str, Any], session_id: str):
        """실행 로그를 메모리에 저장 (RecursionMixin에서 필요)."""
        await self.execution_log_service.add_log(session_id, log_entry)

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        return await LLMTurnOwner.consume_terminal_stream(
            self.stream(input_data, context, config)
        )

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[dict[str, Any], None]:
        try:
            llm_config = LlmProcessorConfig(**config)
        except ValidationError as exc:
            yield self._build_validation_error_event(exc)
            return

        self._initialize_handlers(context)
        runtime, error_event = self._prepare_streaming_runtime(input_data, context)
        if error_event:
            yield error_event
            return
        assert runtime is not None

        async for event in self._stream_impl(llm_config=llm_config, runtime=runtime, context=context, config=config):
            yield event

    async def _stream_impl(
        self,
        *,
        llm_config: LlmProcessorConfig,
        runtime: dict[str, Any],
        context: dict[str, Any],
        config: dict[str, Any],
    ) -> AsyncGenerator[Any, None]:
        turn_owner = LLMTurnOwner(
            mixin=self,
            llm_config=llm_config,
            runtime=runtime,
            context=context,
            config=config,
        )
        try:
            async for event in turn_owner.run():
                yield event
        except asyncio.CancelledError:
            logger.info(f"[LLMProcessorType] Stream cancelled for processor: {runtime['processor'].name}")
            raise
