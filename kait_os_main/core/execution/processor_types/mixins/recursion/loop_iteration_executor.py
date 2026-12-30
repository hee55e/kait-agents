"""Iteration execution engine for recursion loop."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any, cast
from uuid import UUID, uuid4

from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    resolve_tool_output_type,
)
from kait_os_main.core.common.cognitive_segment import (
    with_materialized_cognitive_segments,
)
from kait_os_main.core.common.content import extract_text, has_visible_content, to_content_parts
from kait_os_main.core.common.enums import RecursionCheckpointPhase, RuntimeTransitionReason
from kait_os_main.core.common.error_payload import resolve_websocket_close_code
from kait_os_main.core.common.events import (
    COMPACTION_BOUNDARY_RESTART_EVENT,
    COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY,
    EventType,
)
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    ProcessorTerminationOwner,
    build_processor_termination_payload,
)
from kait_os_main.core.common.terminal_finality import (
    build_worker_wait_trusted_ack_evidence,
    is_resolved_tool_activity_segment,
    provider_response_terminal,
)
from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_HITL_INTERRUPT, TOOL_EVENT_RESULT
from kait_os_main.core.context.sensor_events import (
    JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE,
    resolve_context_sensor_filter_names,
)
from kait_os_main.core.execution.browser_auth_wait import (
    BrowserAuthParkRequested,
    BrowserAuthVerificationRequired,
    BrowserAuthWaitOffered,
    browser_auth_offer_slot,
    matches_browser_auth_tool_args,
    require_browser_auth_transcript,
)
from kait_os_main.core.execution.input_injection_registry import (
    enqueue_execution_input_injection,
    list_execution_input_injections,
)
from kait_os_main.core.execution.park_wait import (
    ParkVerificationRequired,
    ParkWaitOffered,
    ParkWaitRequested,
    park_offer_slot,
    validate_park_wait,
)
from kait_os_main.core.execution.processor_types.llm.tool_fold import (
    ToolFoldError,
    ToolFoldPrincipal,
    tool_call_arguments,
    tool_call_id,
    tool_call_name,
)
from kait_os_main.core.execution.processor_types.mixins.recursion import finalized_tool_fold_batch
from kait_os_main.core.execution.response_modes.exceptions import (
    is_complete_openai_overload_retry_exhaustion_receipt,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
)
from kait_os_main.core.runtime.service_ports import (
    append_execution_journal_event_isolated,
    fence_structured_recursion_hitl_resume_side_effect,
    get_bound_execution_process_identity,
    get_event_bus,
    load_execution_pending_input_snapshot,
    read_execution_journal_page,
)
from kait_os_main.schemas.context_keys import (
    ASSISTANT_DURABLE_BOUNDARY_RESET_REQUIRED,
    CONTEXT_SENSOR_DIRTY_EPOCH,
    CONTEXT_SENSOR_DIRTY_FILTERS,
    PIPELINE_STATE_RUN_CACHE,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps
from kait_os_main.utils.logger import mask_identifier
from kait_os_main.utils.sse_helper import SSEHelper

from . import (
    native_web_search_interruption,
    persistent_reasoning_continuation,
    tool_failure_evidence,
    tool_occurrence_finality,
)
from .durable_history_worker_fact_reconciler import (
    ContextRebuildRequest,
    DurableHistoryWorkerFactReconciler,
    HistoryRefreshOutcome,
    ProcessorDbPhase,
    WorkerActorInput,
    coerce_history_uuid,
)
from .hitl import HitlProcessResult, construct_hitl_resume_response
from .hitl_iteration_adapter import (
    HitlIterationAdapter,
    HitlIterationRuntimePorts,
    ToolEventOccurrenceCycle,
    build_hitl_terminal_tool_result_event,
    hitl_event_tool_call_id,
    replace_hitl_occurrence,
)
from .input_injection_coordinator import RecursionExecutionIdentity, RecursionInputInjectionCoordinator
from .input_injection_tool_phase import prepare_tool_phase_before_input_injection
from .loop_hitl_impl import _bounded_pre_wait_transcript, _execute_approved_hitl
from .loop_iteration_utils import (
    detect_delegate_route_node_id,
    ensure_unique_tool_call_ids,
)
from .post_tool_provider_stream_recovery import (
    PostToolProviderStreamRecovery,
    build_post_tool_provider_stream_recovery_message,
    message_is_post_tool_provider_stream_recovery,
    message_post_tool_provider_stream_recovery_attempt,
)
from .provider_generation_race import ProviderGenerationRace
from .runtime_wake_journal_observer import (
    RuntimeJournalCatchupError,
    RuntimeSubscriptionDisconnected,
    RuntimeWakeApplicationPorts,
    RuntimeWakeJournalObserver,
    RuntimeWakeObservationPorts,
)
from .semantic_work_containment import SemanticWorkContainment
from .state import RecursionStatus
from .tool_execution import (
    _append_tool_barrier_checkpoint_if_possible,
    process_tool_execution_events,
)
from .tool_execution_messages import stamp_next_recursion_occurrence_index
from .tool_execution_runtime import build_id_normalization_context, normalize_tool_event_identity
from .tool_rescue import rescue_tool_calls
from .worker_fact_identity import build_worker_fact_continuation_message

# Keep the historical monkeypatch surface while changing production semantics from
# destructive consume to a process-local reservation.

logger = logging.getLogger(__name__)
observability_logger = logging.getLogger("kait_os_main.core.context.observability")


_POST_TOOL_FINAL_CONTINUATION_PROMPT = (
    "Tool results were observed but no final answer was produced after tool execution. "
    "Continue normally from the resolved tool results. If more tool work is required, call the appropriate tool; "
    "otherwise produce the final answer. Do not repeat the pre-tool acknowledgement."
)
_POST_TOOL_FINAL_CONTINUATION_RETRY_CONFIG_KEYS = (
    "post_tool_final_continuation_retries",
    "max_post_tool_final_continuation_retries",
)
_DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES = 2
_MAX_ITERATIONS_FINAL_SYNTHESIS_PROMPT = (
    "The maximum tool-recursion iteration budget has been reached. "
    "Produce the final answer now using only the existing conversation and already resolved tool results. "
    "Do not call, repeat, request, or hand off any tool. Do not claim work that is not present in the context."
)

_MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE = (
    "Maximum tool-recursion iterations were reached, and the final answer could not be completed. "
    "The execution may be incomplete."
)

_RECOVERY_BLOCKED_ACTIVITY_SEGMENT_TYPES = frozenset(
    {
        "native_tool_call",
        "native_tool_result",
        "native_tool_update",
        "image_generation",
        "audio_generation",
        "video_generation",
    }
)
_OPENAI_CODEX_RECOVERY_PROVIDER_NAMES = frozenset({"openai", "openai-codex-oauth"})
_RECOVERABLE_CODEX_UNTERMINATED_CLOSE_CODES = frozenset({1000, 1006})

_GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY = "generic_pre_dispatch_continuation_candidate"
_GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA = "kait.generic_pre_dispatch_continuation_candidate.v1"
_GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA = (
    "kait.generic_pre_dispatch_continuation_candidate.renderable_codex_cutoff.v2"
)
_NON_RETRYABLE_TOOL_FAILURE_CIRCUIT_THRESHOLD = 2
# Correctable failures (wrong request shape, stale read, unmatched oldText) are
# still non-retryable as-is: resending the identical call cannot succeed. But the
# caller owns the fix and the tool now returns an actionable hint, so ending the
# whole turn on the second identical attempt threw away otherwise healthy work.
# Give correction a wider budget before the circuit opens.
_CORRECTABLE_TOOL_FAILURE_CIRCUIT_THRESHOLD = 4

_RUNTIME_JOURNAL_CATCHUP_PAGE_SIZE = 128

# Historical exception names remain importable from this module.
_RuntimeJournalCatchupError = RuntimeJournalCatchupError
_RuntimeSubscriptionDisconnected = RuntimeSubscriptionDisconnected


@dataclass(slots=True)
class _ResponseDeliveryTiming:
    """Monotonic, step-local observations only. No events or task ownership."""

    pump_generation: int = 0
    pump_done_at: float | None = None
    done_consumed_at: float | None = None
    resolved_at: float | None = None
    drain_yield_s: float = 0.0
    post_yield_s: float = 0.0

    def observe_yield(self, started: float, resumed: float) -> None:
        # The pump can finish while the outer consumer holds the current event.
        if self.resolved_at is not None:
            self.post_yield_s += resumed - started
        elif self.pump_done_at is not None and self.done_consumed_at is None:
            self.drain_yield_s += resumed - max(started, self.pump_done_at)

    def trace_fields(self, finished: float) -> dict[str, float | int | None]:
        pump, done, resolved = self.pump_done_at, self.done_consumed_at, self.resolved_at
        drain_ms = round((done - pump) * 1000, 3) if pump is not None and done is not None else None
        return {
            "pump_generation": self.pump_generation,
            "pump_to_done_ms": drain_ms,
            "pump_to_done_yield_ms": round(self.drain_yield_s * 1000, 3) if drain_ms is not None else None,
            "done_to_response_resolved_ms": (
                round((resolved - done) * 1000, 3) if resolved is not None and done is not None else None
            ),
            "post_response_ms": round((finished - resolved) * 1000, 3) if resolved is not None else None,
            "post_response_yield_ms": round(self.post_yield_s * 1000, 3) if resolved is not None else None,
        }


@dataclass
class IterationCycle:
    """단일 재귀 iteration 상태."""

    iteration: int
    group_id: str
    segment_start_index: int = 0
    ai_message: Any | None = None
    ai_text: str = ""
    ai_text_parts: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    provider_history_tool_calls: list[dict[str, Any]] | None = None
    tool_fold_authority_rejection: dict[str, Any] | None = None
    tool_fold_virtual_result_events: list[dict[str, Any]] = field(default_factory=list)
    tool_fold_activation_names: set[str] = field(default_factory=set)
    tool_fold_executable_ordinals: list[int] = field(default_factory=list)
    tool_fold_batch_settled: bool = False
    tool_phase_receipts_settled: bool = False
    semantic_work_barrier_snapshot: dict[str, Any] | None = None
    raw_provider_tool_call_ids_complete_and_unique: bool | None = None
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    runtime_media_activity_types: set[str] = field(default_factory=set)
    should_continue: bool = False
    should_break: bool = False
    yield_to_next_step: bool = False
    skip_postprocess: bool = False
    post_tool_final_continuation_attempt: int | None = None
    native_web_search_interruption_attempt: int | None = None
    persistent_reasoning_deadline_continuation_attempt: int | None = None
    post_tool_provider_stream_recovery_attempt: int | None = None
    max_iterations_final_synthesis_attempt: int | None = None
    suppress_cognitive_segment_persistence: bool = False
    post_tool_provider_stream_recovery_cleanup: dict[str, Any] = field(default_factory=dict)
    deferred_runtime_signal: dict[str, Any] | None = None
    compaction_boundary_restart: bool = False

    post_tool_provider_stream_recovery_snapshot_captured: bool = False
    post_tool_provider_stream_recovery_trusted_canonical_turn_transcript: list[dict[str, Any]] | None = None
    post_tool_provider_stream_recovery_trusted_segments: tuple[Any, ...] | None = None
    post_tool_provider_stream_recovery_trusted_aliases: dict[Any, Any] | None = None
    post_tool_provider_stream_recovery_rejected_tool_call_count: int = 0

    post_tool_provider_stream_recovery_rejected_generic_activity: dict[str, Any] = field(
        default_factory=dict
    )
    delivery_timing: _ResponseDeliveryTiming = field(
        default_factory=_ResponseDeliveryTiming, init=False, repr=False, compare=False
    )


class RecursionIterationExecutor:
    """RecursionLoopRunner iteration 단계 전담 실행기."""

    @asynccontextmanager
    async def _processor_db_phase(self, purpose: str):
        processor = getattr(self.runner, "processor", None)
        processor_db = getattr(processor, "db", None)
        if processor_db is not None:
            yield processor_db
            return
        mixin = getattr(self.runner, "mixin", None)
        unit_of_work = getattr(mixin, "unit_of_work", None)
        if unit_of_work is None:
            unit_of_work = getattr(processor, "unit_of_work", None)
        open_phase = getattr(unit_of_work, "open", None)
        if not callable(open_phase):
            yield None
            return
        async with open_phase(purpose) as phase_db:
            yield phase_db

    def __init__(self, runner: Any) -> None:
        self.runner = runner
        self.last_cycle: IterationCycle | None = None
        self.semantic_work_containment = SemanticWorkContainment()
        self.semantic_work_budget = None
        self._semantic_review_prompt = None
        self.input_injection_coordinator = RecursionInputInjectionCoordinator(
            messages=self.runner.messages,
            recursion_state=self.runner.recursion_state,
            processor_config=getattr(self.runner, "processor_config", {}),
            reset_assistant_boundary=self._mark_assistant_durable_boundary_reset_requested,
        )
        self.hitl_iteration_adapter = HitlIterationAdapter(
            executor=self,
            runner=self.runner,
            runtime_ports=HitlIterationRuntimePorts(
                get_bound_execution_process_identity=(
                    lambda: get_bound_execution_process_identity()
                ),
                fence_structured_recursion_hitl_resume_side_effect=(
                    lambda **kwargs: fence_structured_recursion_hitl_resume_side_effect(**kwargs)
                ),
                execute_approved_hitl=(
                    lambda **kwargs: _execute_approved_hitl(**kwargs)
                ),
                append_tool_barrier_checkpoint_if_possible=(
                    lambda **kwargs: _append_tool_barrier_checkpoint_if_possible(**kwargs)
                ),
                build_id_normalization_context=(
                    lambda tool_calls: build_id_normalization_context(tool_calls)
                ),
                normalize_tool_event_identity=(
                    lambda event_data, context: normalize_tool_event_identity(
                        event_data,
                        context,
                    )
                ),
            ),
        )
        self.durable_history_worker_fact_reconciler = DurableHistoryWorkerFactReconciler(
            messages=self.runner.messages,
            recursion_state=self.runner.recursion_state,
            db_phase=ProcessorDbPhase(
                processor=getattr(self.runner, "processor", None),
                mixin_unit_of_work=getattr(getattr(self.runner, "mixin", None), "unit_of_work", None),
            ),
        )
        self.post_tool_provider_stream_recovery = PostToolProviderStreamRecovery(
            messages=self.runner.messages, recursion_state=self.runner.recursion_state,
        )
        self.runtime_wake_journal_observer = RuntimeWakeJournalObserver(
            self.runner,
            RuntimeWakeObservationPorts(
                get_event_bus=lambda: get_event_bus(),
                read_execution_journal_page=lambda **kwargs: read_execution_journal_page(**kwargs),
                load_execution_pending_input_snapshot=lambda execution_id: (
                    load_execution_pending_input_snapshot(execution_id)
                ),
                list_execution_input_injections=lambda execution_id: (
                    list_execution_input_injections(execution_id)
                ),
                enqueue_execution_input_injection=lambda execution_id, payload, **kwargs: (
                    enqueue_execution_input_injection(execution_id, payload, **kwargs)
                ),
                catchup_page_size=lambda: _RUNTIME_JOURNAL_CATCHUP_PAGE_SIZE,
            ),
            RuntimeWakeApplicationPorts(
                intercept_pending_input_injection=(
                    lambda cycle: self._intercept_pending_input_injection(cycle)
                ),
                refresh_messages_from_context_builder=self._apply_context_refresh,
                append_tool_result_from_journal_signal=self._apply_journal_signal,
            ),
        )

    @staticmethod
    def _message_text_for_prompt_shape(message: Any) -> str:
        content = getattr(message, "content", "")
        text = extract_text(content)
        if text:
            return str(text)
        if isinstance(content, (dict, list, tuple)):
            return safe_json_dumps(content, ensure_ascii=False, sort_keys=True)
        return str(content or "")

    def _install_history_refresh(self, outcome: HistoryRefreshOutcome) -> bool:
        if outcome.initial_msg_count is not None:
            self.runner.initial_msg_count = outcome.initial_msg_count
        for diagnostic in outcome.diagnostics:
            self._log_prompt_shape(
                diagnostic.reason, diagnostic.messages, extra=diagnostic.extra,
                initial_msg_count=diagnostic.initial_msg_count,
            )
        return outcome.applied

    async def _apply_context_refresh(
        self, signal_data: dict[str, Any], messages_for_llm: list[Any], *,
        invalidate_history_cache: bool = False,
    ) -> bool:
        config = self.runner.processor_config
        request = ContextRebuildRequest(
            processor=getattr(self.runner, "processor", None),
            pipeline_state=getattr(self.runner, "pipeline_state", None),
            session_id=getattr(self.runner, "session_id_str", None),
            ai_instance_id=getattr(self.runner, "ai_instance_id_str", None),
            user_id=getattr(self.runner, "user_id_str", None),
            context_manager=getattr(getattr(self.runner, "mixin", None), "_context_manager", None),
            system_prompt=config.get("system_prompt") if isinstance(config, dict) else None,
            input_text=getattr(self.runner, "input_text", ""),
            multimodal_content=getattr(self.runner, "multimodal_content", None),
            llm_instance_config=getattr(getattr(self.runner, "llm", None), "config", None),
        )
        outcome = await self.durable_history_worker_fact_reconciler.refresh_context(
            signal_data, messages_for_llm, request=request,
            initial_msg_count=int(getattr(self.runner, "initial_msg_count", 0) or 0),
            invalidate_history_cache=invalidate_history_cache,
        )
        return self._install_history_refresh(outcome)

    async def _admit_worker_actor(self, *, request: WorkerActorInput, cycle: IterationCycle | None) -> None:
        if cycle is not None:
            async for _event in self._close_tool_phase_before_input_injection(
                cycle, steering_preview=extract_text(request.content) or "",
            ):
                pass
        message = build_worker_fact_continuation_message(
            data=request.data, tool_call_id=request.tool_call_id, tool_result_content=request.content,
        )
        metadata = getattr(message, "metadata", None)
        if isinstance(metadata, dict):
            actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else {}
            if isinstance(actor, dict) and not actor.get("account_id"):
                actor["account_id"] = str(request.user_id or "") or None
                metadata["actor"] = actor
        await self.input_injection_coordinator._admit_actor_input(
            injected_user_message=message.content, injected_attachments=[],
            injected_metadata=message.metadata if isinstance(message.metadata, dict) else {},
            cycle=cycle, pending_identity=None, identity=self._input_injection_identity(),
            initial_msg_count=int(getattr(self.runner, "initial_msg_count", 0) or 0),
        )

    async def _admit_background_task_actor(
        self,
        *,
        injected_user_message: Any,
        injected_metadata: dict[str, Any],
        cycle: IterationCycle | None,
        identity: RecursionExecutionIdentity,
        initial_msg_count: int,
    ) -> None:
        """Persist a background-task fact through the shared actor admission path.

        Attribute the journal fact before both projections. A missing author
        would otherwise be inferred from the protocol role (user) on save.
        """
        metadata = dict(injected_metadata or {})
        fact = metadata.get("tool_background_task_fact")
        if isinstance(fact, dict) and "actor" not in metadata:
            actor = {"kind": "tool_result", "origin": "tool_output"}
            task_id = fact.get("tool_task_id")
            if isinstance(task_id, str) and task_id.strip():
                actor["id"] = task_id
            metadata["actor"] = actor
            metadata["exclude_from_compaction_original_user_prompt"] = True
        await self.input_injection_coordinator._admit_actor_input(
            injected_user_message=injected_user_message,
            injected_attachments=[],
            injected_metadata=metadata,
            cycle=cycle,
            pending_identity=None,
            identity=identity,
            initial_msg_count=initial_msg_count,
            announce_boundary=False,
        )

    async def _apply_journal_signal(
        self, signal_data: dict[str, Any], messages_for_llm: list[Any], *,
        cycle: IterationCycle | None = None,
    ) -> bool:
        outcome = await self.durable_history_worker_fact_reconciler.apply_journal_signal(
            signal_data, messages_for_llm, cycle=cycle,
            identity=self._input_injection_identity(),
            provider=self.runner.processor_config.get("provider", "openai"),
            pipeline_state=getattr(self.runner, "pipeline_state", None),
            admit_worker_actor=self._admit_worker_actor,
            close_tool_phase=self._close_tool_phase_before_input_injection,
            initial_msg_count=int(getattr(self.runner, "initial_msg_count", 0) or 0),
            admit_actor_input=self._admit_background_task_actor,
        )
        return outcome.applied

    def _sync_runner_messages_from_llm_projection(self, messages_for_llm: list[Any]) -> None:
        # 표준 에이전트 루프 계약: provider가 보는 메시지 목록이 곧 재귀
        # 히스토리다. 과거의 active_turn_objective 재주입(원문 중복·프롬프트
        # 캐시 파괴)은 제거됐다 — trim/compaction 하의 활성 목표 보존은
        # 컴팩션 owner(session_compaction_manager의 preserved user prompt)가
        # 소유한다.
        self.runner.messages[:] = list(messages_for_llm)
        initial_msg_count = int(getattr(self.runner, "initial_msg_count", 0) or 0)
        if initial_msg_count > len(self.runner.messages):
            self.runner.initial_msg_count = len(self.runner.messages)

    @staticmethod
    def _prompt_shape_fingerprint(text: str) -> str | None:
        normalized = str(text or "")
        if not normalized:
            return None
        return sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()[:12]

    def _summarize_prompt_shape_message(self, message: Any, *, index: int) -> dict[str, Any]:
        role = str(getattr(message, "role", "") or "unknown").strip().lower() or "unknown"
        text = self._message_text_for_prompt_shape(message)
        metadata = getattr(message, "metadata", None)
        metadata_dict = metadata if isinstance(metadata, dict) else {}
        tool_calls = getattr(message, "tool_calls", None)
        tool_call_summaries: list[dict[str, Any]] = []
        if isinstance(tool_calls, list):
            for tool_call in tool_calls[:5]:
                if not isinstance(tool_call, dict):
                    continue
                tool_call_summaries.append(
                    {
                        "id": str(tool_call.get("id") or tool_call.get("tool_call_id") or "")[:48] or None,
                        "name": str(tool_call.get("name") or "")[:80] or None,
                    }
                )

        summary: dict[str, Any] = {
            "index": index,
            "role": role,
            "content_len": len(text),
            "content_hash": self._prompt_shape_fingerprint(text),
            "user_input_markers": text.count("<user_input>"),
            "metadata_source": metadata_dict.get("source"),
            "metadata_visibility": metadata_dict.get("visibility"),
            "metadata_hint": metadata_dict.get("canonical_turn_transcript_hint"),
            "input_injection_owner": metadata_dict.get("input_injection_owner"),
            "runtime_internal": bool(
                metadata_dict.get("runtime_internal")
                or metadata_dict.get("is_runtime_internal")
                or metadata_dict.get("exclude_from_compaction_original_user_prompt")
            ),
        }
        if tool_call_summaries:
            summary["tool_calls"] = tool_call_summaries
        tool_call_id = str(getattr(message, "tool_call_id", "") or "").strip()
        if tool_call_id:
            summary["tool_call_id"] = tool_call_id[:48]
        name = str(getattr(message, "name", "") or "").strip()
        if name:
            summary["name"] = name[:80]
        return summary

    def _build_prompt_shape_payload(
        self,
        *,
        reason: str,
        messages: list[Any],
        iteration: int | None = None,
        extra: dict[str, Any] | None = None,
        initial_msg_count: int | None = None,
    ) -> dict[str, Any]:
        if initial_msg_count is None:
            initial_msg_count = int(getattr(self.runner, "initial_msg_count", 0) or 0)
        safe_initial = initial_msg_count if 0 <= initial_msg_count <= len(messages) else None
        input_text = str(getattr(self.runner, "input_text", "") or "")
        input_text_hash = self._prompt_shape_fingerprint(input_text)

        user_hash_counts: dict[str, int] = {}
        latest_user_hash: str | None = None
        latest_user_contains_runner_input = False
        runner_input_occurrences = 0
        user_input_marker_count = 0
        role_counts: dict[str, int] = {}
        for message in messages:
            role = str(getattr(message, "role", "") or "unknown").strip().lower() or "unknown"
            role_counts[role] = role_counts.get(role, 0) + 1
            text = self._message_text_for_prompt_shape(message)
            user_input_marker_count += text.count("<user_input>")
            if input_text:
                runner_input_occurrences += text.count(input_text)
            if role != "user":
                continue
            content_hash = self._prompt_shape_fingerprint(text)
            if content_hash:
                latest_user_hash = content_hash
                user_hash_counts[content_hash] = user_hash_counts.get(content_hash, 0) + 1
            if input_text and input_text in text:
                latest_user_contains_runner_input = True

        duplicate_user_hashes = {
            fingerprint: count
            for fingerprint, count in user_hash_counts.items()
            if count > 1
        }
        tail_count = len(messages[safe_initial:]) if safe_initial is not None else None
        payload: dict[str, Any] = {
            "reason": reason,
            "execution_id": mask_identifier(getattr(self.runner, "execution_id_str", None)),
            "recursion_id": getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            "iteration": iteration,
            "message_count": len(messages),
            "initial_msg_count": initial_msg_count,
            "tail_count_after_initial": tail_count,
            "hot_reignite_pending": bool(getattr(self.runner, "hot_reignite_pending", False)),
            "input_injection_turn_start_pending": self.input_injection_coordinator.has_pending_turn_start,
            "role_counts": role_counts,
            "user_input_marker_count": user_input_marker_count,
            "runner_input_text_len": len(input_text),
            "runner_input_text_hash": input_text_hash,
            "latest_user_content_hash": latest_user_hash,
            "latest_user_contains_runner_input": latest_user_contains_runner_input,
            "runner_input_text_occurrences": runner_input_occurrences,
            "duplicate_user_content_hashes": duplicate_user_hashes,
            "last_messages": [
                self._summarize_prompt_shape_message(message, index=index)
                for index, message in list(enumerate(messages))[-12:]
            ],
        }
        if extra:
            payload["extra"] = clone_json_value(extra)
        return payload

    def _log_prompt_shape(
        self,
        reason: str,
        messages: list[Any],
        *,
        iteration: int | None = None,
        extra: dict[str, Any] | None = None,
        initial_msg_count: int | None = None,
    ) -> None:
        try:
            payload = self._build_prompt_shape_payload(
                reason=reason,
                messages=list(messages),
                iteration=iteration,
                extra=extra,
                initial_msg_count=initial_msg_count,
            )
            observability_logger.info(
                "[RecursionPromptShape] %s",
                safe_json_dumps(payload, ensure_ascii=False, sort_keys=True),
            )
            emit_execution_trace("recursion.prompt_shape", **payload)
        except Exception as exc:  # pragma: no cover - defensive diagnostics must not affect recursion
            logger.debug("[RecursionPromptShape] logging failed: %s", exc)

    async def run_iterations(self) -> AsyncGenerator[Any, None]:
        """재귀 single-step 실행."""
        iteration = self.resolve_next_iteration_index()
        if (
            self._has_exhausted_max_iterations(iteration)
            and not self._has_pending_post_tool_final_continuation_call()
            and not self._has_pending_native_web_search_interruption_call()
            and not self._has_pending_persistent_reasoning_continuation_call()
            and not self.post_tool_provider_stream_recovery.has_pending_call()
            and not self._has_pending_max_iterations_final_synthesis_call()
            and not self._has_pending_tool_fold_continuation_call()
        ):
            if not self._schedule_max_iterations_final_synthesis(iteration=iteration):
                self._mark_max_iterations_exhausted(iteration=iteration)
                return

        async for event in self.run_iteration_step(iteration=iteration):
            yield event

    def resolve_next_iteration_index(self) -> int:
        current_iteration = int(getattr(getattr(self.runner, "recursion_state", None), "current_iteration", 0) or 0)
        compaction_restart_marker = getattr(
            self.runner,
            "compaction_boundary_restart_marker",
            None,
        )
        if self._compaction_restart_has_durable_boundary(compaction_restart_marker):
            # A validated durable boundary reopens the same provider generation.
            # Signature-less operational recovery is different: it must advance
            # the recursion safety budget instead of pinning one iteration forever.
            return max(current_iteration - 1, 0)
        return max(current_iteration, 0)

    def _has_exhausted_max_iterations(self, iteration: int) -> bool:
        return bool(self.runner.max_iterations > 0 and iteration >= self.runner.effective_max_iterations)

    def _has_pending_tool_fold_continuation_call(self) -> bool:
        checker = getattr(self.runner, "_has_pending_tool_fold_continuation_call", None)
        return bool(callable(checker) and checker())

    def _mark_max_iterations_exhausted(self, *, iteration: int | None = None) -> None:
        if getattr(self.runner.recursion_state, "status", None) != RecursionStatus.IN_PROGRESS:
            return
        resolved_iteration = self.resolve_next_iteration_index() if iteration is None else iteration
        if self._mark_post_tool_final_missing_after_max_exhaustion(iteration=resolved_iteration):
            return
        mark_max_iterations_reached = getattr(self.runner.recursion_state, "mark_max_iterations_reached", None)
        if callable(mark_max_iterations_reached):
            mark_max_iterations_reached()
        if self.runner.recursion_state.status == RecursionStatus.MAX_ITERATIONS_REACHED:
            self._set_terminal_reason(RuntimeTransitionReason.MAX_ITERATIONS_REACHED.value, overwrite=False)
            self._log_monitoring_summary("max_iterations_reached")
            logger.info(
                "[Recursion] Max iterations reached. Allowing LLM to decide final response based on available context."
            )

    def _mark_post_tool_final_missing_after_max_exhaustion(self, *, iteration: int) -> bool:
        """Fail closed when max-iteration exhaustion strands an existing post-tool final retry.

        A plain max-iteration stop is still valid for generic loops.  But once the
        runtime has already detected missing post-tool final output and queued the
        internal continuation retry, reaching the iteration cap must not terminate
        as an empty ``max_iterations_reached`` success-ish state.  If this path is
        reached, the bounded normal continuation has not produced a post-tool
        assistant final, so the safe owner is the existing
        post_tool_final_missing fail-closed contract.
        """
        retry_count = int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0)
        if retry_count <= 0:
            return False

        cycle = IterationCycle(
            iteration=iteration,
            group_id=f"group_{self.runner.recursion_state.recursion_id}_{iteration}",
            segment_start_index=self._resolve_segment_start_index(iteration),
        )
        if not self._is_post_tool_final_missing(cycle):
            return False

        self.last_cycle = cycle
        self._mark_post_tool_final_missing(cycle)
        self._log_monitoring_summary("max_iterations_post_tool_final_missing")
        logger.error(
            "[Recursion] Max iterations exhausted with unresolved post-tool final retry; "
            "failing closed as post_tool_final_missing: execution_id=%s recursion_id=%s retry_count=%s",
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            retry_count,
        )
        emit_execution_trace(
            "llm.post_tool_final_missing_after_max_iterations",
            status="error",
            action=RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            iteration=iteration,
            continuation_retry_count=retry_count,
            max_iterations=getattr(self.runner, "max_iterations", None),
        )
        return True

    def _should_allow_post_tool_final_settlement_after_retry(self, *, iteration: int) -> bool:
        """Allow one bounded post-retry settlement turn after retry-issued tool output.

        A post-tool-final continuation retry is now a normal continuation.  That
        retry may legitimately call one more tool.  When the original iteration
        cap was already reached, the loop must still allow the next provider turn
        to convert that resolved retry tool result into a final assistant answer;
        otherwise the normal-continuation path fails closed immediately after the
        retry tool result.
        """
        retry_count = int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0)
        if retry_count <= 0:
            return False
        cycle = IterationCycle(
            iteration=iteration,
            group_id=f"group_{self.runner.recursion_state.recursion_id}_{iteration}",
            segment_start_index=self._resolve_segment_start_index(iteration),
        )
        return self._is_post_tool_final_missing(cycle)

    def _schedule_post_tool_final_continuation_retry_at_iteration_boundary(self, *, iteration: int) -> bool:
        """Use the reserved recovery slot when the max-iteration cap lands right after a tool result.

        The regular post-tool-final detector runs when an LLM iteration returns
        no tool calls after resolved tool output. If the configured iteration cap
        is reached immediately after executing the tool, that detector never gets
        a chance to schedule its bounded normal continuation. This boundary
        guard reuses the same finality predicate before marking
        max_iterations_reached so tool activity is not terminally saved without a
        post-tool assistant answer.
        """
        if self._has_pending_post_tool_final_continuation_call():
            return False
        attempts = int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0)
        max_attempts = self._resolve_post_tool_final_continuation_retry_budget()
        if attempts >= max_attempts:
            return False

        cycle = IterationCycle(
            iteration=iteration,
            group_id=f"group_{self.runner.recursion_state.recursion_id}_{iteration}",
            segment_start_index=self._resolve_segment_start_index(iteration),
        )
        if not self._is_post_tool_final_missing(cycle):
            return False

        self.last_cycle = cycle
        scheduled = self._schedule_post_tool_final_continuation_retry(cycle)
        if scheduled:
            self._log_monitoring_summary("max_iterations_post_tool_final_retry_scheduled")
            logger.warning(
                "[Recursion] max-iteration boundary scheduled post_tool_final_continuation_retry: "
                "iteration=%s execution_id=%s recursion_id=%s attempts=%s/%s",
                iteration,
                getattr(self.runner, "execution_id_str", None),
                getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                attempts + 1,
                max_attempts,
            )
        return scheduled

    async def _emit_pending_input_injection_turn_start(self) -> AsyncGenerator[str, None]:
        payload = self.input_injection_coordinator.take_pending_turn_start()
        if payload is None:
            return

        segment_recorder = getattr(self.runner, "segment_recorder", None)
        reset_boundary = getattr(segment_recorder, "start_new_assistant_boundary", None)
        if callable(reset_boundary):
            reset_boundary()
        elif segment_recorder is not None:
            preserved_segment_context = getattr(segment_recorder, "segment_context", None)
            if hasattr(segment_recorder, "cognitive_segments"):
                segment_recorder.cognitive_segments = []
            if hasattr(segment_recorder, "response_metadata"):
                segment_recorder.response_metadata = {}
            if hasattr(segment_recorder, "_tool_segment_index"):
                segment_recorder._tool_segment_index = {}
            if hasattr(segment_recorder, "segment_context"):
                group_id = None
                node_id = None
                if isinstance(preserved_segment_context, dict):
                    group_id = preserved_segment_context.get("group_id")
                    node_id = preserved_segment_context.get("node_id")
                segment_recorder.segment_context = {"group_id": group_id, "node_id": node_id}

        if not self.runner.streaming_enabled:
            return

        payload_dict = clone_json_value(payload) if isinstance(payload, dict) else {}
        payload_dict.setdefault("recursion_id", self.runner.recursion_state.recursion_id)
        yield safe_json_dumps(
            {
                "event": EventType.INPUT_INJECTION_TURN_START.value,
                "data": payload_dict,
            }
        )

    async def run_iteration_step(self, *, iteration: int) -> AsyncGenerator[Any, None]:
        cycle = IterationCycle(
            iteration=iteration,
            group_id=f"group_{self.runner.recursion_state.recursion_id}_{iteration}",
            segment_start_index=self._resolve_segment_start_index(iteration),
        )
        self._mark_cycle_internal_continuation_if_pending(cycle, getattr(self.runner, "messages", []))

        self._capture_tools_disabled_final_synthesis_snapshot(cycle)
        self.last_cycle = cycle

        async for event in self._emit_pending_input_injection_turn_start():
            yield event
        self._log_iteration_header(iteration)

        if (
            getattr(self.runner, "structured_hitl_resume", None) is not None
            and not bool(getattr(self.runner, "structured_hitl_resume_consumed", False))
        ):
            async for event in self._consume_structured_hitl_resume(cycle):
                yield event
            return

        async for event in self._resolve_ai_response(cycle):
            yield event
        cycle.delivery_timing.resolved_at = time.perf_counter()

        await self._intercept_finalized_tool_fold_calls(cycle)
        self._postprocess_ai_response(cycle)
        async for event in self._apply_deferred_runtime_signal_after_generation(cycle):
            yield event
        if cycle.yield_to_next_step or cycle.should_break:
            return
        if cycle.tool_fold_authority_rejection is not None:
            await self._materialize_tool_fold_authority_rejection_results(cycle)
            async for event in self._process_tool_events(cycle):
                yield event
            cycle.tool_phase_receipts_settled = True
            async for event in self._apply_deferred_runtime_signal_after_generation(cycle):
                yield event
            return
        if cycle.yield_to_next_step:
            return

        if cycle.should_break:
            async for event in self._intercept_pending_input_injection(cycle):
                yield event
            return

        async for event in self._handle_delegate_or_plain_exit(cycle):
            yield event
        if cycle.yield_to_next_step:
            return
        if cycle.should_break:
            # Provider-native tools (for example OpenAI Responses image_generation)
            # can complete inside a terminal/plain assistant response without KAIT
            # tool_calls. In that early-break path _finalize_iteration() is skipped,
            # so attach the current segment delta here before ResponseProcessor builds
            # canonical_turn_transcript from runner.messages.
            if not cycle.suppress_cognitive_segment_persistence:
                self._update_ai_message_segments(
                    cycle.ai_message,
                    segment_start_index=cycle.segment_start_index,
                )
            async for event in self._intercept_pending_input_injection(cycle):
                yield event
            return

        # The assistant text written before this tool batch is now a closed
        # piece. Journal it as a semantic boundary fact *before* the tool
        # barrier rows so the durable re-entry lane keeps text/tool interleaving.
        await self._append_assistant_text_piece_fact(cycle)
        async for event in self._emit_pre_execution_events(cycle):
            yield event
        async for event in self._execute_tool_calls(cycle):
            yield event
        self._settle_tool_fold_batch_plan(cycle)
        async for event in self._intercept_pending_input_injection(cycle):
            yield event
        if cycle.yield_to_next_step or cycle.should_break:
            return
        async for event in self._process_hitl_events(cycle):
            yield event
        async for event in self._process_tool_events(cycle):
            yield event
        if self._apply_repeated_non_retryable_tool_failure_circuit(cycle):
            return
        # Tool execution alone is not the receipt boundary: event processing
        # must persist and materialize every exact result before actor admission.
        cycle.tool_phase_receipts_settled = True
        async for event in self._apply_deferred_runtime_signal_after_generation(cycle):
            yield event
        if cycle.yield_to_next_step or cycle.should_break:
            return
        async for event in self._finalize_iteration(cycle):
            yield event

    async def _consume_structured_hitl_resume(
        self,
        cycle: IterationCycle,
    ) -> AsyncGenerator[Any, None]:
        # This branch bypasses provider generation and ordinary tool dispatch,
        # where the execution-owned identity is normally restored. Rebind from
        # the verified runner before issuing an exact question completion.
        self._sync_runtime_identity_to_tool_context(iteration=cycle.iteration)
        async for event in self.hitl_iteration_adapter.consume_structured_hitl_resume(cycle):
            yield event

    def _log_iteration_header(self, iteration: int) -> None:
        cycle = getattr(self, "last_cycle", None)
        allow_beyond_max = bool(
            self.runner.max_iterations > 0
            and iteration >= self.runner.effective_max_iterations
            and (
                getattr(cycle, "post_tool_final_continuation_attempt", None) is not None
                or getattr(cycle, "native_web_search_interruption_attempt", None) is not None
                or getattr(cycle, "persistent_reasoning_deadline_continuation_attempt", None) is not None
                or getattr(cycle, "post_tool_provider_stream_recovery_attempt", None) is not None
                or getattr(cycle, "max_iterations_final_synthesis_attempt", None) is not None
                or self._has_pending_tool_fold_continuation_call()
                or self._should_allow_post_tool_final_settlement_after_retry(iteration=iteration)
            )
        )
        if allow_beyond_max:
            original_max_iterations = getattr(self.runner.recursion_state, "max_iterations", 0)
            self.runner.recursion_state.max_iterations = 0
            try:
                self.runner.recursion_state.update_iteration(iteration)
            finally:
                self.runner.recursion_state.max_iterations = original_max_iterations
        else:
            self.runner.recursion_state.update_iteration(iteration)
        display_max = "∞" if self.runner.max_iterations == 0 else str(self.runner.max_iterations)
        logger.debug(
            "[Recursion] Iteration %s/%s | ID: %s",
            self.runner.recursion_state.current_iteration,
            display_max,
            mask_identifier(self.runner.recursion_state.recursion_id),
        )
        self._log_monitoring_summary("iteration_started")

    async def _resolve_ai_response(self, cycle: IterationCycle) -> AsyncGenerator[Any, None]:
        await self._prepare_semantic_work_budget()
        if self.semantic_work_budget is not None and self.semantic_work_budget.phase == 'exhausted':
            # This is terminal admission, not a provider bootstrap. Give the
            # existing durable FIFO/consumption owner a chance to admit a new
            # Owner boundary before applying the predecessor work's stop. A
            # command or metadata claim alone never resets the durable budget.
            signal = await self.runtime_wake_journal_observer._catch_up_runtime_pending_input(
                self.runner.execution_id_str, owner_steering_only=True)
            if signal is not None:
                async for event in self.runtime_wake_journal_observer._apply_runtime_abort_signal(
                    cycle=cycle, messages_for_llm=list(self.runner.messages), signal=signal):
                    if not isinstance(event, bool):
                        yield event
                await self._prepare_semantic_work_budget()
            if self.semantic_work_budget.phase == 'exhausted':
                from .semantic_work_containment import WorkReview
                self._materialize_semantic_work_review(cycle, WorkReview(self.semantic_work_budget.family, stop=True))
                return
            if cycle.yield_to_next_step or cycle.should_break:
                return
        messages_for_llm = list(self.runner.messages)
        if cycle.iteration > 0:
            from .sanitization import validate_model_visible_tool_turns

            validate_model_visible_tool_turns(
                messages_for_llm,
                boundary="before_next_provider_iteration",
            )
        self._log_prompt_shape(
            "before_llm_call",
            messages_for_llm,
            iteration=cycle.iteration,
            extra={
                "cycle_group_id": cycle.group_id,
                "skip_postprocess": cycle.skip_postprocess,
                "yield_to_next_step": cycle.yield_to_next_step,
            },
        )

        logger.debug(
            "[Recursion] Pre-flight messages check: count=%s, roles=%s",
            len(messages_for_llm),
            [getattr(message, "role", "unknown") for message in messages_for_llm][-5:],
        )
        if self.runner.streaming_enabled:
            yield safe_json_dumps({"event": "recursion_step_update", "data": self.runner.recursion_state.to_dict()})

        if self.runner.hitl_resume_pending_tool:
            logger.info(
                "[RecursionMixin] 🔄 HITL Resume: Skipping LLM call, executing pending tool '%s' directly",
                self.runner.hitl_resume_pending_tool.get("tool_name"),
            )
            cycle.ai_message, cycle.tool_calls = construct_hitl_resume_response(
                self.runner.hitl_resume_pending_tool,
                self.runner.hitl_resume_ai_message_content,
                self.runner.llm,
            )
            cycle.ai_text = ""

            if self.runner.streaming_enabled:
                tool_call = cycle.tool_calls[0] if cycle.tool_calls else {}
                yield safe_json_dumps(
                    {
                        "event": "hitl_tool_execution",
                        "data": {
                            "tool_name": tool_call.get("name"),
                            "tool_args": tool_call.get("args"),
                            "tool_call_id": tool_call.get("id"),
                        },
                    }
                )

            self.runner.hitl_resume_pending_tool = None
            self.runner.hitl_resume_ai_message_content = None
            return

        execution_id = str(getattr(self.runner, "execution_id_str", "") or "").strip()
        if not execution_id:
            logger.debug("[RecursionMixin] 🔥 Calling get_ai_response for iteration %s", cycle.iteration)
            ai_response_kwargs = self._build_ai_response_kwargs(cycle, messages_for_llm)
            async for event in self.runner.get_ai_response(**ai_response_kwargs):
                restart_data = self._extract_internal_compaction_restart_data(event)
                if restart_data is not None:
                    self._materialize_cycle_ai_text(cycle)
                    await self._yield_internal_compaction_reentry_control(restart_data)
                    self._apply_internal_compaction_restart(
                        cycle=cycle,
                        messages_for_llm=messages_for_llm,
                        restart_data=restart_data,
                    )
                    return
                if isinstance(event, tuple) and len(event) == 3:
                    ai_message, ai_text, tool_calls = event
                    self._set_cycle_ai_response(cycle, ai_message, ai_text, tool_calls)
                else:
                    self._accumulate_runtime_content_event(cycle, event)
                    yield event
            self._materialize_cycle_ai_text(cycle)
            self._sync_runner_messages_from_llm_projection(messages_for_llm)
            return

        while True:
            cycle.ai_message = None
            cycle.ai_text = ""
            cycle.ai_text_parts.clear()
            cycle.tool_calls = []
            cycle.provider_history_tool_calls = None
            cycle.raw_provider_tool_call_ids_complete_and_unique = None

            # A runtime wake can admit a new durable actor/user boundary and then
            # restart this provider-generation loop without returning through
            # run_iteration_step(). Drain that pending boundary before opening the
            # next subscription or allowing any provider token to overtake it.
            async for event in self._emit_pending_input_injection_turn_start():
                yield event

            bus = get_event_bus()
            subscription: Any | None = None
            try:
                # Registration acknowledgement must precede every durable bootstrap
                # read. Publications racing pending/journal catch-up stay buffered on
                # the acknowledged subscription and are drained before provider start.
                subscription = await self.runtime_wake_journal_observer._open_runtime_subscription(execution_id, bus=bus)
                bootstrap_signal = await self.runtime_wake_journal_observer._bootstrap_runtime_watcher(
                    execution_id,
                    subscription=subscription,
                )
            except BaseException:
                await self.runtime_wake_journal_observer._close_runtime_subscription(subscription)
                raise

            if bootstrap_signal is not None:
                await self.runtime_wake_journal_observer._close_runtime_subscription(subscription)
                restarted = False
                async for runtime_event in self.runtime_wake_journal_observer._apply_runtime_abort_signal(
                    cycle=cycle,
                    messages_for_llm=messages_for_llm,
                    signal=bootstrap_signal,
                ):
                    if runtime_event is True:
                        restarted = True
                        continue
                    if runtime_event is False:
                        continue
                    yield runtime_event
                if restarted:
                    continue
                if cycle.yield_to_next_step or cycle.should_break:
                    self._sync_runner_messages_from_llm_projection(messages_for_llm)
                    return
                # The durable fact was observed but could not be applied. Its cursor
                # has advanced, so reopen and bootstrap again before provider start.
                continue

            # Freeze the exact durable journal prefix supplied to this provider call.
            # The live cursor may advance while generation is in flight; terminal
            # persistence must never mistake those later facts for model-observed input.
            self.runtime_wake_journal_observer._freeze_final_synthesis_input_cursor()

            # A restarted generation must not inherit an abandoned pump's tail.
            cycle.delivery_timing = _ResponseDeliveryTiming(cycle.delivery_timing.pump_generation + 1)
            generation = ProviderGenerationRace(
                produce=lambda queue: self._pump_ai_response_stream(
                    cycle=cycle,
                    messages_for_llm=messages_for_llm,
                    stream_queue=queue,
                ),
                wake_observer=self.runtime_wake_journal_observer,
                execution_id=execution_id,
                bus=bus,
                acknowledged_subscription=subscription,
            )
            restart_generation = False
            stop_generation = False

            try:
                while True:
                    ready = await generation.next_ready()
                    simultaneous_stream_item = ready.stream_item
                    # A restart is internal control, even when a wake wins the same
                    # wait. Install the cut before admitting any post-cut input.
                    if simultaneous_stream_item is not None and simultaneous_stream_item[0] == "event":
                        restart_data = self._extract_internal_compaction_restart_data(simultaneous_stream_item[1])
                        if restart_data is not None:
                            self._materialize_cycle_ai_text(cycle)
                            await self._yield_internal_compaction_reentry_control(restart_data)
                            self._apply_internal_compaction_restart(
                                cycle=cycle, messages_for_llm=messages_for_llm, restart_data=restart_data,
                            )
                            if ready.signal is None:
                                break
                            simultaneous_stream_item = None
                    if ready.wake_completed:
                        abort_signal = ready.signal
                        if abort_signal is not None:
                            if simultaneous_stream_item is not None and simultaneous_stream_item[0] == "event":
                                pending_payload = simultaneous_stream_item[1]
                                if not (isinstance(pending_payload, tuple) and len(pending_payload) == 3):
                                    self._accumulate_runtime_content_event(cycle, pending_payload)
                                    yield pending_payload
                                    simultaneous_stream_item = None

                            if not self.runtime_wake_journal_observer._runtime_signal_preempts_active_generation(abort_signal):
                                cycle.deferred_runtime_signal = abort_signal
                                if cycle.compaction_boundary_restart:
                                    break  # settle the deferred fact on this boundary, without another watcher
                                logger.info(
                                    "[Recursion] Deferred non-steering runtime wake until active provider settlement: reason=%s journal_event_type=%s",
                                    abort_signal.get("reason"),
                                    abort_signal.get("journal_event_type"),
                                )
                                # Deferring one durable fact must not blind the active
                                # generation to later owner steering. Re-arm a narrowed
                                # watcher that ignores further non-steering journal wakes;
                                # those rows remain behind durability for later bootstrap.
                                await generation.rearm_watcher(owner_steering_only=True)
                                if simultaneous_stream_item is None:
                                    continue
                            else:
                                self._materialize_cycle_ai_text(cycle)
                                self._sync_runner_messages_from_llm_projection(messages_for_llm)
                                # Owner steering takes generation ownership immediately.
                                # Cancel provider work before any potentially slow durable
                                # application, while preserving causal model-context order:
                                # the earlier deferred fact is applied before the owner row.
                                await generation.cancel_provider()
                                restarted = False
                                deferred_signal = cycle.deferred_runtime_signal
                                cycle.deferred_runtime_signal = None
                                if isinstance(deferred_signal, dict):
                                    async for runtime_event in self.runtime_wake_journal_observer._apply_runtime_abort_signal(
                                        cycle=cycle,
                                        messages_for_llm=messages_for_llm,
                                        signal=deferred_signal,
                                    ):
                                        if runtime_event is True:
                                            restarted = True
                                            continue
                                        if runtime_event is False:
                                            continue
                                        yield runtime_event

                                async for runtime_event in self.runtime_wake_journal_observer._apply_runtime_abort_signal(
                                    cycle=cycle,
                                    messages_for_llm=messages_for_llm,
                                    signal=abort_signal,
                                ):
                                    if runtime_event is True:
                                        restarted = True
                                        continue
                                    if runtime_event is False:
                                        continue
                                    yield runtime_event

                                if restarted or cycle.yield_to_next_step or cycle.should_break:
                                    await generation.cancel_provider()
                                # Owner input may follow an earlier durable fact whose
                                # application requested a restart. The owner boundary wins:
                                # leave this resolution call after applying both in FIFO order
                                # instead of launching a second provider inside the old step.
                                if cycle.yield_to_next_step or cycle.should_break:
                                    stop_generation = True
                                    break
                                if restarted:
                                    restart_generation = True
                                    break

                                # A normalized owner-steering wake may still be
                                # inapplicable. Re-arm only in that case; non-steering
                                # facts are already durable and intentionally wait for
                                # provider settlement before model-context application.
                                await generation.rearm_watcher()
                                if simultaneous_stream_item is None:
                                    continue
                        elif simultaneous_stream_item is None:
                            # The watcher ended without a usable fact. Keep consuming
                            # this provider stream without an abort watcher.
                            continue

                        stream_kind, payload = simultaneous_stream_item
                    else:
                        stream_kind, payload = ready.stream_item

                    if stream_kind == "error":
                        raise payload
                    if stream_kind == "done":
                        cycle.delivery_timing.done_consumed_at = time.perf_counter()
                        break
                    if stream_kind != "event":
                        continue

                    event = payload
                    if isinstance(event, tuple) and len(event) == 3:
                        ai_message, ai_text, tool_calls = event
                        self._set_cycle_ai_response(cycle, ai_message, ai_text, tool_calls)
                        continue

                    self._accumulate_runtime_content_event(cycle, event)
                    yield event
            except BaseException:
                await generation.cancel_provider()
                raise
            finally:
                await generation.close_waiters()

            if restart_generation or stop_generation:
                await generation.cancel_provider()
            if restart_generation:
                continue
            if stop_generation:
                self._sync_runner_messages_from_llm_projection(messages_for_llm)
                return

            await generation.finish_provider()
            self._materialize_cycle_ai_text(cycle)
            self._sync_runner_messages_from_llm_projection(messages_for_llm)
            return

    @staticmethod
    def _payload_item_count(value: Any) -> int:
        if isinstance(value, (dict, list, tuple, set, frozenset)):
            return len(value)
        return 0

    def _sync_runtime_identity_to_tool_context(self, iteration: int | None = None) -> None:
        """Project the active recursion runtime identity into tool execution context.

        Tool handlers such as delegate_task build parent linkage from the
        request-scoped tool context. The runner already owns the current
        execution/session/user identifiers, but ContextVars can be reset or
        copied across async tool boundaries before dispatch. Refresh these
        identity fields immediately before LLM/tool execution so delegated
        workers can append parent worker_fact and wake the parent loop.
        """
        updates: dict[str, Any] = {}
        for context_key, runner_attr in (
            ("execution_id", "execution_id_str"),
            ("session_id", "session_id_str"),
            ("user_id", "user_id_str"),
            ("ai_instance_id", "ai_instance_id_str"),
        ):
            value = str(getattr(self.runner, runner_attr, "") or "").strip()
            if value:
                updates[context_key] = value
        # A park tool must name the exact occurrence it suspends, and that
        # occurrence is (recursion_id, iteration, tool_call_id). The first two
        # live only in the loop, so project them with the rest of the identity.
        recursion_id_value = str(
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", "") or ""
        ).strip()
        if recursion_id_value:
            updates["recursion_id"] = recursion_id_value
        if iteration is not None:
            updates["iteration"] = int(iteration)
        # Subagent worker turns project their server-owned contract and tool
        # narrowing into the tool context so the Tool Executor gate and nested
        # `subagent` calls see the same immutable policy the loop runs under.
        runner_pipeline_state = getattr(self.runner, "pipeline_state", None)
        # Scope diagnostics to the occurrence, including clearing prior branch state.
        updates["_cache_graph_group"] = None
        if isinstance(runner_pipeline_state, dict):
            updates["_cache_graph_group"] = runner_pipeline_state.get("parallel_group_id")
            from kait_os_main.core.agents.worker_contract import SUBAGENT_WORKER_PIPELINE_KEY
            from kait_os_main.core.execution.tool_exposure_narrowing import SERVER_OWNED_TOOL_NARROWING_KEY

            for projected_key in (SUBAGENT_WORKER_PIPELINE_KEY, SERVER_OWNED_TOOL_NARROWING_KEY):
                projected_value = runner_pipeline_state.get(projected_key)
                if isinstance(projected_value, dict):
                    updates[projected_key] = projected_value
            # Exact graph node of this processor occurrence, so a spawned worker
            # binds to the calling node rather than any node sharing the unit.
            node_id_value = str(runner_pipeline_state.get("node_id") or "").strip()
            if node_id_value:
                updates["node_id"] = node_id_value
        # Owner hook policy of this processor, rebuilt from the persisted config
        # on every sync (None clears a stale or injected value).
        from kait_os_main.core.agents.processor_hooks import (
            PROCESSOR_HOOKS_CONTEXT_KEY,
            build_processor_hooks_payload,
        )

        updates[PROCESSOR_HOOKS_CONTEXT_KEY] = build_processor_hooks_payload(
            getattr(getattr(self.runner, "processor", None), "processor_id", None),
            getattr(self.runner, "processor_config", None),
        )
        # Live model-visible turn: a `context: fork` worker inherits what this
        # AI can actually see at the spawn occurrence, which durable rows do not
        # carry yet (this turn's assistant/tool messages). A REFERENCE to the
        # canonical provider message list is published; the snapshot owner
        # copies and projects it under the Parent lock. No disclosure decision
        # is taken here and no worker module is imported on this path.
        live_messages = getattr(self.runner, "messages", None)
        if isinstance(live_messages, list):
            updates["subagent_current_turn"] = {
                "execution_id": updates.get("execution_id") or getattr(self.runner, "execution_id", None),
                "messages": live_messages,
                "initial_message_count": getattr(self.runner, "initial_msg_count", None),
            }
        if not updates:
            return

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

            current_context = get_tool_execution_context()
            changed_updates = {
                key: value
                for key, value in updates.items()
                if not isinstance(current_context, dict) or current_context.get(key) != value
            }
            # ContextVar recovery must restore the execution-owned mutable cache,
            # not only identity. Native bounded readers share their turn budget
            # through this exact object across streaming tasks and recursion calls.
            pipeline_state = getattr(self.runner, "pipeline_state", None)
            if isinstance(pipeline_state, dict):
                from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
                from kait_os_main.schemas.context_keys import PIPELINE_STATE_RUN_CACHE

                run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
                if run_cache is None:
                    existing = current_context.get(RUN_CACHE_KEY) if isinstance(current_context, dict) else None
                    run_cache = existing if isinstance(existing, dict) else {}
                    pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
                if isinstance(run_cache, dict) and (
                    not isinstance(current_context, dict)
                    or current_context.get(RUN_CACHE_KEY) is not run_cache
                ):
                    changed_updates[RUN_CACHE_KEY] = run_cache
            if not changed_updates:
                return
            update_tool_execution_context(changed_updates)
            logger.debug(
                "[RecursionMixin] Synced runtime identity into tool context: execution=%s session=%s user=%s ai=%s keys=%s",
                mask_identifier(updates.get("execution_id")),
                mask_identifier(updates.get("session_id")),
                mask_identifier(updates.get("user_id")),
                mask_identifier(updates.get("ai_instance_id")),
                sorted(changed_updates.keys()),
            )
        except Exception as exc:
            logger.warning("[RecursionMixin] Failed to sync runtime identity into tool context: %s", exc)

    def _sync_runtime_mounts_to_tool_context(self) -> None:
        """Bridge recursion-owned runtime mounts into the next tool context."""
        mounts = getattr(self.runner.recursion_state, "runtime_mounts", None)
        if not isinstance(mounts, list) or not mounts:
            processor_config = getattr(self.runner, "processor_config", None)
            if isinstance(processor_config, dict):
                mounts = processor_config.get("runtime_mounts") or processor_config.get("mounts")
        if not isinstance(mounts, list) or not mounts:
            return

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

            current_context = get_tool_execution_context()
            existing = current_context.get("runtime_mounts") if isinstance(current_context, dict) else []
            merged: list[dict[str, Any]] = []
            seen: set[str] = set()
            for item in list(existing or []) + list(mounts):
                if not isinstance(item, dict):
                    continue
                alias = str(item.get("alias") or "")
                if not alias or alias in seen:
                    continue
                seen.add(alias)
                merged.append(dict(item))
            if merged:
                update_tool_execution_context({"runtime_mounts": merged, "mounts": merged})
                logger.debug("[RecursionMixin] Synced runtime mounts into tool context: aliases=%s", sorted(seen))
        except Exception as exc:
            logger.warning("[RecursionMixin] Failed to sync runtime mounts into tool context: %s", exc)

    def _sync_skill_snapshot_to_tool_context_from_pipeline_state(self) -> None:
        """Bridge the request-scoped Skill catalog across async tool-task boundaries.

        The Skill catalog shown by SkillContextFilter is carried on
        ``runner.pipeline_state``. ContextVars can be empty in streaming
        prestarted tool tasks, so invoke_skill must receive the same explicit
        snapshot immediately before tool execution instead of re-querying live
        sources.
        """
        pipeline_state = getattr(self.runner, "pipeline_state", None)
        if not isinstance(pipeline_state, dict):
            return
        if "skill_manifest_snapshot" not in pipeline_state and "skill_manifest_conflicts" not in pipeline_state:
            return

        updates: dict[str, Any] = {}
        if "skill_manifest_snapshot" in pipeline_state:
            updates["skill_manifest_snapshot"] = clone_json_value(pipeline_state.get("skill_manifest_snapshot"))
        if "skill_manifest_conflicts" in pipeline_state:
            updates["skill_manifest_conflicts"] = clone_json_value(pipeline_state.get("skill_manifest_conflicts"))
        if "skill_manifest_snapshot_fingerprint" in pipeline_state:
            updates["skill_manifest_snapshot_fingerprint"] = clone_json_value(
                pipeline_state.get("skill_manifest_snapshot_fingerprint")
            )
        if not updates:
            return

        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

            current_context = get_tool_execution_context()
            current_snapshot_size = self._payload_item_count(
                current_context.get("skill_manifest_snapshot") if isinstance(current_context, dict) else None
            )
            update_tool_execution_context(updates)
            logger.debug(
                (
                    "[RecursionMixin] Synced Skill snapshot from pipeline_state into tool context: "
                    "manifests=%s conflicts=%s previous_context_manifests=%s"
                ),
                self._payload_item_count(updates.get("skill_manifest_snapshot")),
                self._payload_item_count(updates.get("skill_manifest_conflicts")),
                current_snapshot_size,
            )
        except Exception as exc:
            logger.warning("[RecursionMixin] Failed to sync Skill snapshot into tool context: %s", exc)

    def _build_ai_response_kwargs(self, cycle: IterationCycle, messages_for_llm: list[Any]) -> dict[str, Any]:
        # The provider call is the first consumer of this iteration's tools; a
        # stale iteration here makes WireImages.bind reject every reuse.
        self._sync_runtime_identity_to_tool_context(iteration=cycle.iteration)
        self._sync_runtime_mounts_to_tool_context()
        self._sync_skill_snapshot_to_tool_context_from_pipeline_state()
        processor_config_override = self._build_ai_response_processor_config_override(cycle, messages_for_llm)
        return {
            "llm": self.runner.llm,
            "messages": messages_for_llm,
            "processor": self.runner.processor,
            "iteration": cycle.iteration,
            "step": self.runner.step,
            "total_steps": self.runner.total_steps,
            "execution_logs": self.runner.execution_logs,
            "session_id_str": self.runner.session_id_str,
            "recursion_id": self.runner.recursion_state.recursion_id,
            "execution_id": getattr(self.runner, "execution_id_str", None),
            "processor_config_override": processor_config_override,
            "prompt_projection_state": getattr(self.runner, "provider_prompt_projection_state", None),
        }

    @staticmethod
    def _message_is_post_tool_final_continuation_retry(message: Any | None) -> bool:
        metadata = getattr(message, "metadata", None)
        return bool(
            isinstance(metadata, dict)
            and metadata.get("runtime_transition_reason")
            == RuntimeTransitionReason.POST_TOOL_FINAL_CONTINUATION_RETRY.value
        )

    @staticmethod
    def _message_post_tool_final_continuation_attempt(message: Any | None) -> int | None:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        raw_attempt = metadata.get("continuation_attempt")
        try:
            attempt = int(raw_attempt)
        except (TypeError, ValueError):
            return None
        return attempt if attempt > 0 else None

    def _has_pending_post_tool_final_continuation_call(self) -> bool:
        messages = getattr(self.runner, "messages", None)
        return bool(isinstance(messages, list) and messages and self._message_is_post_tool_final_continuation_retry(messages[-1]))

    def _has_pending_native_web_search_interruption_call(self) -> bool:
        messages = getattr(self.runner, "messages", None)
        return bool(
            isinstance(messages, list)
            and messages
            and native_web_search_interruption.message_is_retry(messages[-1])
        )

    def _has_pending_persistent_reasoning_continuation_call(self) -> bool:
        messages = getattr(self.runner, "messages", None)
        return bool(
            isinstance(messages, list)
            and messages
            and persistent_reasoning_continuation.message_is_continuation(messages[-1])
        )


    @staticmethod
    def _message_is_max_iterations_final_synthesis(message: Any | None) -> bool:
        metadata = getattr(message, "metadata", None)
        return bool(
            isinstance(metadata, dict)
            and metadata.get("runtime_transition_reason")
            == RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS.value
        )

    @staticmethod
    def _message_max_iterations_final_synthesis_attempt(message: Any | None) -> int | None:
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        try:
            attempt = int(metadata.get("synthesis_attempt"))
        except (TypeError, ValueError):
            return None
        return attempt if attempt > 0 else None

    def _has_pending_max_iterations_final_synthesis_call(self) -> bool:
        messages = getattr(self.runner, "messages", None)
        return bool(
            isinstance(messages, list)
            and messages
            and self._message_is_max_iterations_final_synthesis(messages[-1])
        )

    def _mark_cycle_internal_continuation_if_pending(
        self,
        cycle: IterationCycle,
        messages_for_llm: list[Any],
    ) -> None:
        last_message = messages_for_llm[-1] if isinstance(messages_for_llm, list) and messages_for_llm else None
        if self._message_is_post_tool_final_continuation_retry(last_message):
            cycle.post_tool_final_continuation_attempt = self._message_post_tool_final_continuation_attempt(last_message)
        else:
            cycle.post_tool_final_continuation_attempt = None
        if native_web_search_interruption.message_is_retry(last_message):
            cycle.native_web_search_interruption_attempt = native_web_search_interruption.message_attempt(last_message)
        else:
            cycle.native_web_search_interruption_attempt = None
        if persistent_reasoning_continuation.message_is_continuation(last_message):
            cycle.persistent_reasoning_deadline_continuation_attempt = (
                persistent_reasoning_continuation.message_attempt(last_message)
            )
        else:
            cycle.persistent_reasoning_deadline_continuation_attempt = None
        if message_is_post_tool_provider_stream_recovery(last_message):
            cycle.post_tool_provider_stream_recovery_attempt = (
                message_post_tool_provider_stream_recovery_attempt(last_message)
            )
        else:
            cycle.post_tool_provider_stream_recovery_attempt = None
        if self._message_is_max_iterations_final_synthesis(last_message):
            cycle.max_iterations_final_synthesis_attempt = (
                self._message_max_iterations_final_synthesis_attempt(last_message)
            )
        else:
            cycle.max_iterations_final_synthesis_attempt = None

    def _capture_tools_disabled_final_synthesis_snapshot(self, cycle: IterationCycle) -> None:
        if (
            (
                cycle.post_tool_provider_stream_recovery_attempt is None
                and cycle.max_iterations_final_synthesis_attempt is None
            )
            or cycle.post_tool_provider_stream_recovery_snapshot_captured
        ):
            return

        messages = list(getattr(self.runner, "messages", []) or [])
        if messages and (
            message_is_post_tool_provider_stream_recovery(messages[-1])
            or self._message_is_max_iterations_final_synthesis(messages[-1])
        ):
            messages = messages[:-1]
        initial_msg_count = int(getattr(self.runner, "initial_msg_count", 0) or 0)
        turn_tail = messages[initial_msg_count:]

        from kait_os_main.core.execution.response_processor import ResponseProcessor

        cycle.post_tool_provider_stream_recovery_trusted_canonical_turn_transcript = clone_json_value(
            ResponseProcessor.build_canonical_turn_transcript(
                new_messages_for_turn=turn_tail,
            )
        )

        segment_recorder = getattr(self.runner, "segment_recorder", None)
        segments = getattr(segment_recorder, "cognitive_segments", None)
        aliases = getattr(segment_recorder, "_tool_segment_index", None)
        if segment_recorder is None:
            cycle.post_tool_provider_stream_recovery_trusted_segments = ()
            cycle.post_tool_provider_stream_recovery_trusted_aliases = {}
        elif isinstance(segments, list) and isinstance(aliases, dict):
            cycle.post_tool_provider_stream_recovery_trusted_segments = tuple(segments)
            cycle.post_tool_provider_stream_recovery_trusted_aliases = dict(aliases)
        cycle.post_tool_provider_stream_recovery_snapshot_captured = True

    def _build_ai_response_processor_config_override(
        self, cycle: IterationCycle, messages_for_llm: list[Any]
    ) -> dict[str, Any] | None:
        hot_reignition_override = self._build_hot_reignition_processor_config_override(messages_for_llm)
        processor_config_override = dict(hot_reignition_override or {})
        compaction_restart_marker = getattr(self.runner, "compaction_boundary_restart_marker", None)
        if isinstance(compaction_restart_marker, dict):
            processor_config_override[COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY] = clone_json_value(
                compaction_restart_marker
            )
            self.runner.compaction_boundary_restart_marker = None
        self._mark_cycle_internal_continuation_if_pending(cycle, messages_for_llm)
        if cycle.post_tool_final_continuation_attempt is not None:
            emit_execution_trace(
                "llm.post_tool_final_continuation_call",
                status="info",
                action=RuntimeTransitionReason.POST_TOOL_FINAL_CONTINUATION_RETRY.value,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                attempt=cycle.post_tool_final_continuation_attempt,
                mode="normal_continuation",
            )
        if cycle.persistent_reasoning_deadline_continuation_attempt is not None:
            emit_execution_trace(
                "llm.persistent_reasoning_deadline_continuation_call",
                status="warning",
                action=RuntimeTransitionReason.PERSISTENT_REASONING_DEADLINE_CONTINUATION.value,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                attempt=cycle.persistent_reasoning_deadline_continuation_attempt,
                mode="renewed_deadline_continuation",
            )
        if cycle.native_web_search_interruption_attempt is not None:
            processor_config_override["disable_previous_response_id"] = True
            recovery_message_metadata = getattr(messages_for_llm[-1], "metadata", None) if messages_for_llm else None
            request_local_http_sse_requested = bool(
                isinstance(recovery_message_metadata, dict)
                and recovery_message_metadata.get("disable_codex_websocket_for_request") is True
            )
            if request_local_http_sse_requested:
                processor_config_override["disable_codex_websocket_for_request"] = True
            emit_execution_trace(
                "llm.native_web_search_interruption_call",
                status="warning",
                action=RuntimeTransitionReason.NATIVE_WEB_SEARCH_INTERRUPTION_RETRY.value,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                attempt=cycle.native_web_search_interruption_attempt,
                mode="fresh_provider_response",
                request_local_http_sse_requested=request_local_http_sse_requested,
            )

        if cycle.post_tool_provider_stream_recovery_attempt is not None:
            processor_config_override["disable_previous_response_id"] = True
            processor_config_override["disable_tools_for_request"] = True
            recovery_message_metadata = getattr(messages_for_llm[-1], "metadata", None) if messages_for_llm else None
            request_local_http_sse_requested = bool(
                isinstance(recovery_message_metadata, dict)
                and recovery_message_metadata.get("disable_codex_websocket_for_request") is True
            )
            if request_local_http_sse_requested:
                processor_config_override["disable_codex_websocket_for_request"] = True
            emit_execution_trace(
                "llm.post_tool_provider_stream_recovery_call",
                status="warning",
                action=RuntimeTransitionReason.POST_TOOL_PROVIDER_STREAM_RECOVERY.value,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                attempt=cycle.post_tool_provider_stream_recovery_attempt,
                mode=(
                    "visible_prefix_continuation"
                    if isinstance(recovery_message_metadata, dict)
                    and recovery_message_metadata.get("recovery_mode")
                    == "visible_prefix_continuation"
                    else "fresh_final_synthesis"
                ),
                tools_disabled=True,
                request_local_http_sse_requested=request_local_http_sse_requested,
                preserved_prefix_length=(
                    recovery_message_metadata.get("preserved_prefix_length")
                    if isinstance(recovery_message_metadata, dict)
                    else None
                ),
            )
        if cycle.max_iterations_final_synthesis_attempt is not None:
            processor_config_override.update(
                {
                    "disable_previous_response_id": True,
                    "disable_tools_for_request": True,
                    "enable_tool_recursion": False,
                    "tools": [],
                    "allowed_tools": [],
                }
            )
            emit_execution_trace(
                "llm.max_iterations_final_synthesis_call",
                status="warning",
                action=RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS.value,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                attempt=cycle.max_iterations_final_synthesis_attempt,
                mode="bounded_final_synthesis",
                tools_disabled=True,
            )
        return processor_config_override or None

    def _build_hot_reignition_processor_config_override(self, messages_for_llm: list[Any]) -> dict[str, Any] | None:
        if not bool(getattr(self.runner, "hot_reignite_pending", False)):
            return None

        prefix_messages = messages_for_llm[:-1] if len(messages_for_llm) > 1 else list(messages_for_llm)
        if not prefix_messages:
            prefix_messages = list(messages_for_llm)

        signature_payload: list[dict[str, Any]] = []
        for message in prefix_messages:
            signature_payload.append(
                {
                    "role": str(getattr(message, "role", "") or ""),
                    "content": getattr(message, "content", None),
                    "tool_calls": getattr(message, "tool_calls", None),
                    "tool_call_id": getattr(message, "tool_call_id", None),
                    "name": getattr(message, "name", None),
                }
            )

        execution_id = str(getattr(self.runner, "execution_id_str", "") or "").strip() or "runtime"
        signature = sha256(
            safe_json_dumps(signature_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        self.runner.hot_reignite_pending = False
        return {
            "cache_control": {"type": "ephemeral"},
            "prompt_cache_retention": "in-memory",
            "prompt_cache_key": f"{execution_id}:hot-reignite:{signature}",
        }

    @staticmethod
    def _extract_runtime_content_text(event: Any) -> str:
        parsed_event = SSEHelper.parse_event_data(event)
        if not isinstance(parsed_event, dict):
            return ""

        event_name = str(parsed_event.get("event") or "").strip().lower()
        data = parsed_event.get("data")
        payload = data if isinstance(data, dict) else {}

        if event_name == "llm_token":
            delta = payload.get("delta")
            if isinstance(delta, dict) and str(delta.get("type") or "").strip().lower() == "text":
                text = delta.get("text")
                return text if isinstance(text, str) else extract_text(text)
            return ""

        if event_name in {"intermediate_token", "content_chunk"}:
            content = payload.get("content")
            return content if isinstance(content, str) else extract_text(content)

        if event_name == "final_chunk":
            delta = payload.get("delta")
            if isinstance(delta, dict):
                text = delta.get("text")
                if isinstance(text, str):
                    return text
                extracted = extract_text(text)
                if extracted:
                    return extracted
            content = payload.get("content")
            return content if isinstance(content, str) else extract_text(content)

        return ""

    @staticmethod
    def _extract_runtime_media_activity_type(event: Any) -> str | None:
        parsed_event = SSEHelper.parse_event_data(event)
        if not isinstance(parsed_event, dict):
            return None

        event_name = str(parsed_event.get("event") or "").strip().lower()
        if event_name == "image_generation":
            return "image_generation"
        if event_name != "llm_token":
            return None

        data = parsed_event.get("data")
        payload = data if isinstance(data, dict) else {}
        delta = payload.get("delta")
        if not isinstance(delta, dict):
            return None
        delta_type = str(delta.get("type") or "").strip().lower()
        return {
            "image": "image_generation",
            "image_generation": "image_generation",
            "audio": "audio_generation",
            "audio_generation": "audio_generation",
            "video": "video_generation",
            "video_generation": "video_generation",
        }.get(delta_type)

    def _accumulate_runtime_content_event(self, cycle: IterationCycle, event: Any) -> None:
        media_activity_type = self._extract_runtime_media_activity_type(event)
        if media_activity_type:
            cycle.runtime_media_activity_types.add(media_activity_type)

        content_text = self._extract_runtime_content_text(event)
        if not content_text:
            return
        cycle.ai_text_parts.append(content_text)

    @staticmethod
    def _materialize_cycle_ai_text(cycle: IterationCycle) -> None:
        if not cycle.ai_text_parts:
            return
        if cycle.ai_text:
            cycle.ai_text = f"{cycle.ai_text}{''.join(cycle.ai_text_parts)}"
        else:
            cycle.ai_text = "".join(cycle.ai_text_parts)
        cycle.ai_text_parts.clear()

    @staticmethod
    def _validate_raw_provider_tool_call_ids(
        tool_calls: list[dict[str, Any]] | None,
    ) -> bool | None:
        if not tool_calls:
            return None

        raw_call_ids: set[str] = set()
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                return False
            tool_call_id = str(
                tool_call.get("id")
                or tool_call.get("tool_call_id")
                or tool_call.get("tool_use_id")
                or ""
            ).strip()
            if not tool_call_id or tool_call_id in raw_call_ids:
                return False
            raw_call_ids.add(tool_call_id)
        return True

    @staticmethod
    def _set_cycle_ai_response(
        cycle: IterationCycle,
        ai_message: Any,
        ai_text: str,
        tool_calls: list[dict[str, Any]] | None,
    ) -> None:
        cycle.raw_provider_tool_call_ids_complete_and_unique = (
            RecursionIterationExecutor._validate_raw_provider_tool_call_ids(tool_calls)
        )
        cycle.ai_message = ai_message
        cycle.ai_text = ai_text
        cycle.ai_text_parts.clear()
        cycle.tool_calls = tool_calls or []

    async def _pump_ai_response_stream(
        self,
        *,
        cycle: IterationCycle,
        messages_for_llm: list[Any],
        stream_queue: asyncio.Queue[tuple[str, Any]],
    ) -> None:
        logger.debug("[RecursionMixin] 🔥 Calling get_ai_response for iteration %s", cycle.iteration)
        pump_started = time.perf_counter()
        # Standalone pump callers can supply only an iteration, without a full step.
        timing = cycle.delivery_timing if isinstance(cycle, IterationCycle) else None
        event_count = 0
        first_event_ms: int | None = None
        stream: Any | None = None
        llm_config = getattr(getattr(self.runner, "llm", None), "config", None)
        provider_name = None
        model_name = None
        if isinstance(llm_config, dict):
            provider_name = llm_config.get("provider") or llm_config.get("provider_name")
            model_name = llm_config.get("model") or llm_config.get("model_name")
        try:
            emit_execution_trace(
                "recursion.ai_response.pump_started",
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                message_count=len(messages_for_llm),
                provider=provider_name,
                model=model_name,
                hot_reignite_pending=bool(getattr(self.runner, "hot_reignite_pending", False)),
            )
            ai_response_kwargs = self._build_ai_response_kwargs(cycle, messages_for_llm)
            stream = self.runner.get_ai_response(**ai_response_kwargs)
            async for event in stream:
                # A complete model-response tuple proves the review crossed the
                # response boundary. Progress/start hints are not delivery proof.
                if (self.semantic_work_budget is not None and self._semantic_review_prompt is not None
                        and self._semantic_review_prompt in messages_for_llm
                        and isinstance(event, tuple) and len(event) == 3
                        and isinstance(event[0], Message)):
                    await self.semantic_work_budget.review_delivered()
                event_count += 1
                if first_event_ms is None:
                    first_event_ms = int((time.perf_counter() - pump_started) * 1000)
                    emit_execution_trace(
                        "recursion.ai_response.first_event",
                        execution_id=getattr(self.runner, "execution_id_str", None),
                        recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                        iteration=cycle.iteration,
                        first_event_ms=first_event_ms,
                        event_python_type=type(event).__name__,
                    )
                await stream_queue.put(("event", event))
            pump_done_at = time.perf_counter()
            if timing is not None:
                timing.pump_done_at = pump_done_at
            emit_execution_trace(
                "recursion.ai_response.pump_done",
                pump_generation=timing.pump_generation if timing is not None else None,
                queued_event_count=stream_queue.qsize() if isinstance(stream_queue, asyncio.Queue) else None,
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                event_count=event_count,
                first_event_ms=first_event_ms,
                duration_ms=int((pump_done_at - pump_started) * 1000),
            )
            await stream_queue.put(("done", None))
        except asyncio.CancelledError:
            emit_execution_trace(
                "recursion.ai_response.pump_cancelled",
                status="warning",
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                event_count=event_count,
                first_event_ms=first_event_ms,
                duration_ms=int((time.perf_counter() - pump_started) * 1000),
            )
            raise
        except Exception as exc:
            emit_execution_trace(
                "recursion.ai_response.pump_exception",
                status="error",
                execution_id=getattr(self.runner, "execution_id_str", None),
                recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                iteration=cycle.iteration,
                event_count=event_count,
                first_event_ms=first_event_ms,
                duration_ms=int((time.perf_counter() - pump_started) * 1000),
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            await stream_queue.put(("error", exc))
        finally:
            close_stream = getattr(stream, "aclose", None) if stream is not None else None
            if callable(close_stream):
                try:
                    await close_stream()
                except Exception as close_exc:
                    emit_execution_trace(
                        "recursion.ai_response.pump_close_exception",
                        status="warning",
                        execution_id=getattr(self.runner, "execution_id_str", None),
                        recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
                        iteration=cycle.iteration,
                        error_type=type(close_exc).__name__,
                        error_message=str(close_exc),
                    )

    async def _prewarm_deferred_perception_update(self, signal_data: dict[str, Any]) -> bool:
        """Prewarm a settled perception fact without changing provider-visible history.

        Perception updates are PREWARM_ONLY by default.  Once the active provider
        generation has already settled, rebuilding ``runner.messages`` and returning
        a restart request would either strand its tool calls before execution or turn
        an already-terminal answer into a second provider call.  Keep the dirty-filter
        cache warm for later useful work while preserving the settled cycle verbatim.
        """

        from kait_os_main.core.context.provider import get_context_builder_instance

        context_builder = get_context_builder_instance()
        prewarm_context_delta = getattr(context_builder, "prewarm_context_delta", None)
        if not callable(prewarm_context_delta):
            return False

        pipeline_state = getattr(self.runner, "pipeline_state", None)
        if not isinstance(pipeline_state, dict):
            return False
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache

        sensor_dirty_filters = {
            str(name or "").strip().lower()
            for name in (run_cache.get(CONTEXT_SENSOR_DIRTY_FILTERS) or [])
            if str(name or "").strip()
        }
        sensor_dirty_filters.update(resolve_context_sensor_filter_names(signal_data))
        if sensor_dirty_filters:
            run_cache[CONTEXT_SENSOR_DIRTY_FILTERS] = sorted(sensor_dirty_filters)
            try:
                dirty_epoch = int(run_cache.get(CONTEXT_SENSOR_DIRTY_EPOCH, 0) or 0)
            except (TypeError, ValueError):
                dirty_epoch = 0
            run_cache[CONTEXT_SENSOR_DIRTY_EPOCH] = dirty_epoch + 1

        try:
            async with self._processor_db_phase("processor.recursion_context_prewarm") as processor_db:
                if processor_db is None:
                    return False
                await prewarm_context_delta(
                    db_session=processor_db,
                    processor=self.runner.processor,
                    pipeline_state=pipeline_state,
                    session_id=coerce_history_uuid(getattr(self.runner, "session_id_str", None)),
                    ai_instance_id=coerce_history_uuid(
                        getattr(self.runner, "ai_instance_id_str", None)
                    ),
                    user_id=coerce_history_uuid(getattr(self.runner, "user_id_str", None)),
                )
        except Exception as exc:
            logger.warning(
                "[Recursion] Deferred perception prewarm skipped without re-entry: %s",
                exc,
            )
            return False
        return True

    async def _apply_deferred_runtime_signal_after_generation(
        self,
        cycle: IterationCycle,
    ) -> AsyncGenerator[Any, None]:
        signal = cycle.deferred_runtime_signal
        if not isinstance(signal, dict):
            return
        # Non-owner facts may not take ownership between provider settlement
        # and the proposed batch's authoritative per-call receipt boundary.
        # Keep the signal on this cycle, including prestarted task handles;
        # ordinary tool/HITL/authority paths still own execution and settlement.
        signal_event_type = str(signal.get("journal_event_type") or "").strip().lower()
        if (
            signal_event_type != JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE
            and (cycle.tool_calls or cycle.provider_history_tool_calls)
            and not cycle.tool_phase_receipts_settled
        ):
            return
        cycle.deferred_runtime_signal = None

        # The pipeline can already have terminated before the graph writes
        # its terminal journal row. A deferred fact is durable, not evidence
        # that this generation consumed it or may retry a terminal failure.
        if self._cycle_nonrecoverable_pipeline_termination(cycle) is not None:
            return
        # A refusal before any output is final too. A later assembly failure
        # can carry the same retry policy *after* a usable tool call instead.
        error = self._cycle_stream_error(cycle)
        if (
            error is not None and self._cycle_nonretryable_transport_refusal(cycle)
            and error.get("partial_output_preserved") is False
            and type(error.get("emitted_payload_count")) is int and error["emitted_payload_count"] == 0
            and not (cycle.tool_calls or cycle.provider_history_tool_calls)
        ):
            return

        if signal_event_type == JOURNAL_EVENT_TYPE_PERCEPTION_UPDATE:
            signal_data = signal.get("signal_data") if isinstance(signal.get("signal_data"), dict) else {}
            prewarmed = await self._prewarm_deferred_perception_update(signal_data)
            logger.info(
                "[Recursion] Settled deferred perception update without recursion re-entry: prewarmed=%s",
                prewarmed,
            )
            return

        execution_id = str(getattr(self.runner, "execution_id_str", "") or "").strip()
        if execution_id:
            try:
                terminal_rows = await read_execution_journal_page(
                    execution_id=execution_id,
                    after_seq=0,
                    limit=_RUNTIME_JOURNAL_CATCHUP_PAGE_SIZE,
                    tail_window=True,
                )
            except Exception as exc:
                logger.warning(
                    "[Recursion] Deferred runtime wake discarded because authoritative "
                    "terminal state could not be re-read after provider settlement: %s",
                    exc,
                )
                return
            terminal_event_types = {
                "terminal_projection_committed",
                "execution_completed",
                "execution_failed",
                "execution_cancelled",
                "execution_timeout",
            }
            if any(
                str((row.get("data") or {}).get("event_type") or "").strip().lower()
                in terminal_event_types
                for row in terminal_rows
                if isinstance(row, dict)
            ):
                logger.info(
                    "[Recursion] Deferred runtime wake discarded after authoritative terminal re-read: "
                    "execution_id=%s journal_event_type=%s",
                    execution_id,
                    signal_event_type,
                )
                return

        messages_for_llm = list(self.runner.messages)
        restart_requested = False
        async for runtime_event in self.runtime_wake_journal_observer._apply_runtime_abort_signal(
            cycle=cycle,
            messages_for_llm=messages_for_llm,
            signal=signal,
        ):
            if runtime_event is True:
                restart_requested = True
                continue
            if runtime_event is False:
                continue
            yield runtime_event

        if restart_requested:
            cycle.yield_to_next_step = True
        if restart_requested or cycle.yield_to_next_step or cycle.should_break:
            logger.info(
                "[Recursion] Applied deferred runtime wake after provider settlement and scheduled next recursion step: reason=%s journal_event_type=%s",
                signal.get("reason"),
                signal.get("journal_event_type"),
            )

    @staticmethod
    def _resolve_compaction_reentry_delay_seconds(recovery_cycle: Any) -> float:
        """Return the same capped cooperative delay used by the non-recursive wrapper."""

        try:
            cycle = int(recovery_cycle or 0)
        except (TypeError, ValueError):
            cycle = 0
        if cycle <= 0:
            return 0.0
        exponent = min(cycle - 1, 16)
        return min(0.01 * (2**exponent), 1.0)

    async def _yield_internal_compaction_reentry_control(
        self,
        restart_data: dict[str, Any],
    ) -> None:
        if not str(restart_data.get("recovery_phase") or "").strip():
            return
        await asyncio.sleep(
            self._resolve_compaction_reentry_delay_seconds(
                restart_data.get("recovery_cycle")
            )
        )

    @staticmethod
    def _extract_internal_compaction_restart_data(event: Any) -> dict[str, Any] | None:
        parsed_event = RecursionIterationExecutor._parse_runtime_stream_event(event)
        if not isinstance(parsed_event, dict):
            return None
        if str(parsed_event.get("event") or "").strip() != COMPACTION_BOUNDARY_RESTART_EVENT:
            return None
        data = parsed_event.get("data")
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _compaction_restart_has_durable_boundary(restart_data: Any) -> bool:
        if not isinstance(restart_data, dict):
            return False
        snapshot_id = str(restart_data.get("snapshot_id") or "").strip()
        try:
            boundary_index = int(restart_data.get("boundary_index"))
        except (TypeError, ValueError):
            boundary_index = None
        return bool(snapshot_id and boundary_index is not None and boundary_index >= 0)

    def _apply_internal_compaction_restart(
        self,
        *,
        cycle: IterationCycle,
        messages_for_llm: list[Any],
        restart_data: dict[str, Any],
    ) -> None:
        boundary_index_raw = restart_data.get("boundary_index")
        try:
            boundary_index = int(boundary_index_raw)
        except (TypeError, ValueError):
            boundary_index = None

        has_durable_boundary = self._compaction_restart_has_durable_boundary(
            restart_data
        )
        self._sync_runner_messages_from_llm_projection(messages_for_llm)
        if has_durable_boundary:
            from kait_os_main.core.common.session_compaction_runtime import close_retained_projection

            self.runner.initial_msg_count = len(self.runner.messages)
            close_retained_projection(
                self.runner.messages, snapshot_id=str(restart_data["snapshot_id"]).strip(),
                boundary_index=boundary_index_raw,
            )
            self.runner.text_accumulator.clear()
            self.runner.final_output = ""
            cycle.ai_text_parts.clear()
            update_message_count = getattr(
                self.runner.recursion_state,
                "update_message_count",
                None,
            )
            if callable(update_message_count):
                update_message_count(len(self.runner.messages))
            # Adoption already consumed precisely the persisted outputs. Rotate
            # the assistant identity without clearing a newer, uncommitted tail.
            self._request_assistant_boundary_rotation()

        self.runner.hot_reignite_pending = True
        self.runner.compaction_boundary_restart_marker = clone_json_value(restart_data)
        cycle.ai_message = None
        cycle.ai_text = ""
        cycle.tool_calls = []
        cycle.tool_events = []
        cycle.compaction_boundary_restart = True
        cycle.skip_postprocess = True
        cycle.yield_to_next_step = True

        if has_durable_boundary:
            logger.info(
                "[Recursion] Split active execution at compaction boundary and yielded to next recursion step (snapshot=%s, boundary_index=%s)",
                str(restart_data.get("snapshot_id") or "").strip(),
                boundary_index,
            )
        else:
            logger.warning(
                "[Recursion] Yielded for compaction operational re-entry without claiming a durable boundary (phase=%s, recovery_cycle=%s)",
                str(restart_data.get("recovery_phase") or "").strip() or "unknown",
                restart_data.get("recovery_cycle"),
            )


    @staticmethod
    def _decode_tool_call_arguments(value: Any) -> Any:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return {}
            try:
                decoded = json.loads(text)
            except (TypeError, ValueError, json.JSONDecodeError):
                return value
            return decoded if isinstance(decoded, dict) else value
        return value

    @classmethod
    def _extract_tool_call_public_context(cls, tool_call: Any) -> dict[str, Any] | None:
        if not isinstance(tool_call, dict):
            return None
        function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
        tool_name = str(
            function_payload.get("name")
            or tool_call.get("name")
            or tool_call.get("tool_name")
            or ""
        ).strip()
        raw_args = (
            function_payload.get("arguments")
            if "arguments" in function_payload
            else tool_call.get("arguments")
        )
        if raw_args is None:
            raw_args = tool_call.get("tool_args") if "tool_args" in tool_call else tool_call.get("args")
        return {
            "tool_name": tool_name or None,
            "tool_args": cls._decode_tool_call_arguments(raw_args),
        }

    def _resolve_tool_call_public_context(self, tool_call_id: str) -> dict[str, Any] | None:
        if not tool_call_id:
            return None
        for message in reversed(getattr(self.runner, "messages", []) or []):
            for tool_call in getattr(message, "tool_calls", None) or []:
                if not isinstance(tool_call, dict):
                    continue
                candidate = str(
                    tool_call.get("id")
                    or tool_call.get("tool_call_id")
                    or tool_call.get("tool_use_id")
                    or ""
                ).strip()
                if candidate != tool_call_id:
                    continue
                return self._extract_tool_call_public_context(tool_call)
        return None


    @staticmethod
    def _parse_runtime_stream_event(event: Any) -> dict[str, Any] | None:
        if isinstance(event, dict):
            return event
        if not isinstance(event, str):
            return None
        try:
            parsed = json.loads(event)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def _ensure_cycle_assistant_occurrence_group(self, cycle: IterationCycle) -> None:
        """Anchor a tool phase to the assistant row that owns its occurrence group."""
        normalized_group = str(cycle.group_id or "").strip()
        if not normalized_group:
            return
        candidate = cycle.ai_message
        if candidate is not None and candidate in self.runner.messages:
            metadata = getattr(candidate, "metadata", None)
            if not isinstance(metadata, dict):
                metadata = {}
                candidate.metadata = metadata
            metadata["recursion_occurrence_group"] = normalized_group
            metadata["recursion_occurrence_index"] = 0
            return

        for message in reversed(self.runner.messages):
            if str(getattr(message, "role", "") or "").strip().lower() != "assistant":
                continue
            metadata = getattr(message, "metadata", None)
            if not isinstance(metadata, dict):
                metadata = {}
                message.metadata = metadata
            existing_group = str(metadata.get("recursion_occurrence_group") or "").strip()
            if existing_group and existing_group != normalized_group:
                continue
            metadata["recursion_occurrence_group"] = normalized_group
            metadata["recursion_occurrence_index"] = 0
            return

    def _tool_fold_principal(self) -> ToolFoldPrincipal:
        processor = getattr(self.runner, "processor", None)
        values = {
            "user_id": getattr(self.runner, "user_id_str", None),
            "ai_instance_id": getattr(self.runner, "ai_instance_id_str", None),
            "session_id": getattr(self.runner, "session_id_str", None),
            "processor_id": (
                getattr(processor, "processor_id", None)
                or getattr(processor, "id", None)
            ),
        }
        normalized = {key: str(value or "").strip() for key, value in values.items()}
        missing = [key for key, value in normalized.items() if not value]
        if missing:
            raise ToolFoldError(
                "Tool Fold principal context is incomplete: " + ", ".join(sorted(missing))
            )
        return ToolFoldPrincipal(**normalized)

    def _tool_fold_activation_state(self) -> dict[str, Any]:
        state = getattr(self.runner.get_ai_response, "_tool_fold_activation_state", None)
        if not isinstance(state, dict):
            raise ToolFoldError("Tool Fold execution-local activation state is unavailable")
        activated_names = state.get("activated_names")
        if not isinstance(activated_names, set):
            raise ToolFoldError("Tool Fold execution-local activation set is invalid")
        return state

    async def _intercept_finalized_tool_fold_calls(
        self,
        cycle: IterationCycle,
    ) -> list[dict[str, Any]]:
        plan = getattr(getattr(self.runner, "processor", None), "tool_fold_plan", None)
        authorities = getattr(plan, "authorities", None)
        if not isinstance(authorities, dict) or not authorities or not cycle.tool_calls:
            return []

        batch = finalized_tool_fold_batch.prepare_finalized_tool_fold_batch(
            original_calls=cycle.tool_calls, bound_plan=plan, authorities=authorities,
        )
        if batch is None:
            return []
        original_calls = batch.original_calls
        activated_names: set[str] = set()
        if batch.ordered_folded_names:
            activation_state = self._tool_fold_activation_state()
            activated_names = activation_state["activated_names"]
            principal = self._tool_fold_principal()
            async with self._processor_db_phase("processor.tool_fold_admission") as processor_db:
                if processor_db is None:
                    raise ToolFoldError("fresh authoritative Tool Fold lookup is unavailable")
                from kait_os_main.core.execution.tool_exposure_narrowing import (
                    resolve_tool_exposure_narrowing,
                )

                fold_narrowing = resolve_tool_exposure_narrowing(
                    getattr(self.runner, "pipeline_state", None),
                    getattr(getattr(self.runner, "processor", None), "config", None),
                )
                try:
                    await batch.revalidate(processor_db, principal=principal, narrowing=fold_narrowing)
                except ToolFoldError as exc:
                    first_entry = batch.rejected_entry
                    name = first_entry["tool_name"]
                    ordinal = int(first_entry["ordinal"])
                    cycle.tool_fold_authority_rejection = {
                        "ordinal": ordinal,
                        "call_id": tool_call_id(original_calls[ordinal]) or None,
                        "tool_name": name,
                        "message": str(exc),
                        "reason_code": (
                            "policy_revision_changed"
                            if str(exc) == "Tool Fold policy revision changed"
                            else "tool_fold_authority_invalid"
                        ),
                    }
                    cycle.provider_history_tool_calls = original_calls
                    cycle.tool_calls = []
                    cycle.tool_fold_executable_ordinals = []
                    cycle.tool_fold_virtual_result_events = []
                    cycle.tool_fold_activation_names = set()
                    emit_execution_trace(
                        "processor.tool_fold.authority_rejected",
                        status="warning",
                        execution_id=str(getattr(self.runner, "execution_id_str", "") or "") or None,
                        session_id=str(getattr(self.runner, "session_id_str", "") or "") or None,
                        processor_id=principal.processor_id,
                        tool_name=name,
                        reason=str(exc),
                    )
                    logger.warning(
                        "[ToolFold] Fresh authority rejected finalized batch before dispatch: tool=%s reason=%s",
                        name,
                        exc,
                    )
                    return []

        outcome = batch.materialize(activated_names=activated_names)
        execution_by_ordinal = outcome.execution_by_ordinal
        virtual_results = outcome.virtual_results
        same_batch_activation_names = outcome.same_batch_activation_names
        executable_ordinals = sorted(execution_by_ordinal)
        cycle.provider_history_tool_calls = original_calls
        cycle.tool_fold_executable_ordinals = executable_ordinals
        cycle.tool_fold_virtual_result_events = sorted(
            virtual_results,
            key=lambda entry: int(entry["ordinal"]),
        )
        cycle.tool_fold_activation_names = set(same_batch_activation_names)
        cycle.tool_calls = [execution_by_ordinal[ordinal] for ordinal in executable_ordinals]
        return []


    async def _materialize_tool_fold_authority_rejection_results(
        self,
        cycle: IterationCycle,
    ) -> None:
        rejection = cycle.tool_fold_authority_rejection or {}
        rejected_ordinal = rejection.get("ordinal")
        if isinstance(rejected_ordinal, bool) or not isinstance(rejected_ordinal, int):
            raise ToolFoldError("Tool Fold authority rejection requires the rejected ordinal")
        calls = cycle.provider_history_tool_calls or cycle.tool_calls
        consume = getattr(getattr(self.runner, "mixin", None), "consume_prestarted_streaming_tool_tasks", None)
        tasks = consume(
            tool_calls=calls, session_id_str=self.runner.session_id_str,
            step=self.runner.step, iteration=cycle.iteration,
            recursion_id=getattr(self.runner.recursion_state, "recursion_id", None),
            execution_id=getattr(self.runner, "execution_id_str", None),
        ) if callable(consume) else {}
        outcomes = dict(zip(tasks, await asyncio.gather(*tasks.values(), return_exceptions=True)))
        cycle.tool_events = []
        cycle.tool_fold_virtual_result_events = []
        for ordinal, call in enumerate(calls):
            call_id = tool_call_id(call)
            tool_name = tool_call_name(call) or "unknown"
            if not call_id:
                raise ToolFoldError("Tool Fold authority rejection requires a stable call id")
            is_rejected_call = ordinal == rejected_ordinal
            error_code = (
                "tool_fold_authority_rejected"
                if is_rejected_call
                else "tool_batch_aborted_due_to_tool_fold_authority_rejection"
            )
            policy_revision_changed = rejection.get("reason_code") == "policy_revision_changed"
            message = (
                "The tool call was not executed because its current Tool Fold authority is no longer valid. "
                "Do not retry this tool in the current execution. Start a fresh execution to acquire current authority."
                if is_rejected_call
                else "The tool call was not executed because another call in the finalized batch lost Tool Fold authority before dispatch. Retry this unstarted call independently without the rejected call; normal authority checks still apply."
            )
            metadata = {
                "tool_fold_authority_rejection": is_rejected_call,
                "tool_fold_batch_aborted": not is_rejected_call,
                "recursion_occurrence_group": cycle.group_id,
            }
            outcome = outcomes.get(call_id)
            settled = [event for event in outcome
                if isinstance(event, dict)
                and event.get("event") in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}
                and isinstance(event.get("data"), dict)
                and event["data"].get("tool_call_id") == call_id
            ] if isinstance(outcome, list) else []
            if settled:
                cycle.tool_events.extend(settled)
                continue
            prestarted = call_id in outcomes
            cycle.tool_fold_virtual_result_events.append(finalized_tool_fold_batch.build_virtual_result_entry(
                ordinal=ordinal, tool_name=tool_name, is_error=True,
                message_metadata=metadata,
                result={
                    "success": False,
                    "status": "in_doubt" if prestarted else "rejected",
                    "error_code": "tool_fold_prestarted_effect_unverified" if prestarted else error_code,
                    "message": (
                        "Prestarted tool effects could not be verified. Inspect the resource before any retry."
                        if prestarted else message
                    ),
                    "retryable": not is_rejected_call and not prestarted,
                    "reason_code": "policy_revision_changed" if policy_revision_changed else "tool_fold_authority_invalid",
                    "retry_in_current_execution": not is_rejected_call and not prestarted,
                    "recovery": (
                        "inspect_resource_before_retry" if prestarted else
                        "start_fresh_execution" if is_rejected_call else
                        "retry_independently_without_rejected_call"
                    ),
                },
            ))
        cycle.tool_events = finalized_tool_fold_batch.merge_events_by_original_ordinal(
            actual_events=cycle.tool_events,
            virtual_events=finalized_tool_fold_batch.materialize_virtual_result_events(
                calls=cycle.provider_history_tool_calls or cycle.tool_calls,
                entries=cycle.tool_fold_virtual_result_events,
            ),
            calls=cycle.provider_history_tool_calls or cycle.tool_calls,
        )
        cycle.tool_calls = calls
        self._stamp_terminal_tool_event_occurrences(cycle)
        cycle.tool_calls = []
        cycle.should_continue = True

    def _commit_tool_fold_activation_state(self, cycle: IterationCycle) -> None:
        if not cycle.tool_fold_activation_names:
            return
        activation_state = self._tool_fold_activation_state()
        new = set(cycle.tool_fold_activation_names).difference(activation_state["activated_names"])
        activation_state["activated_names"].update(cycle.tool_fold_activation_names)
        if new:
            from kait_os_main.core.common.observability.cache_events import binding

            binding("fold", getattr(getattr(self.runner, "processor", None), "processor_id", None), count=len(new))

    def _postprocess_ai_response(self, cycle: IterationCycle) -> None:
        if cycle.skip_postprocess:
            return
        cycle.tool_calls = cycle.tool_calls or []
        if not cycle.tool_calls and cycle.ai_text:
            rescued_calls, _cleaned_text = rescue_tool_calls(cycle.ai_text)
            if rescued_calls:
                cycle.tool_calls = rescued_calls

        provider_history_tool_calls = cycle.provider_history_tool_calls
        history_tool_calls = (
            provider_history_tool_calls
            if isinstance(provider_history_tool_calls, list)
            else cycle.tool_calls
        )
        if history_tool_calls and cycle.ai_message:
            ensure_unique_tool_call_ids(
                self.runner.messages,
                history_tool_calls,
                cycle.ai_message,
                self.runner.llm,
            )
            if isinstance(provider_history_tool_calls, list) and cycle.tool_calls:
                finalized_tool_fold_batch.synchronize_execution_tool_call_ids(
                    cycle.tool_calls,
                    history_tool_calls,
                    cycle.tool_fold_executable_ordinals,
                )
            if hasattr(cycle.ai_message, "tool_calls"):
                cycle.ai_message.tool_calls = list(history_tool_calls)

        if cycle.ai_text and cycle.ai_text.strip() and not cycle.tool_calls and self._cycle_has_visible_assistant_content(cycle):
            self.runner.text_accumulator.append(cycle.ai_text.strip())

        if not cycle.ai_message:
            return

        message_metadata = getattr(cycle.ai_message, "metadata", None)
        if not isinstance(message_metadata, dict):
            message_metadata = {}
            cycle.ai_message.metadata = message_metadata
        message_metadata["recursion_occurrence_group"] = cycle.group_id
        message_metadata["recursion_occurrence_index"] = 0

        self.runner.messages.append(cycle.ai_message)
        self.runner.recursion_state.update_message_count(len(self.runner.messages))

    @staticmethod
    def _resolve_stop_reason(ai_message: Any | None) -> str | None:
        if ai_message is None:
            return None
        metadata = getattr(ai_message, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        stop_reason = metadata.get("stop_reason")
        if isinstance(stop_reason, str) and stop_reason.strip():
            return stop_reason
        return None

    def _message_generic_function_call_activity_observed(self, cycle: IterationCycle) -> bool:
        message_metadata = getattr(cycle.ai_message, "metadata", None) if cycle.ai_message is not None else None
        return bool(isinstance(message_metadata, dict) and message_metadata.get("generic_function_call_activity_observed"))

    @staticmethod
    def _build_missing_executable_tool_call_visible_output(*, metadata: dict[str, Any], fallback: str) -> str:
        preserved_text = str(fallback or "").strip()
        if preserved_text:
            return preserved_text
        generic_ids = [str(item) for item in metadata.get("generic_function_call_ids") or [] if str(item).strip()]
        id_suffix = f" Observed function/tool ids: {', '.join(generic_ids)}." if generic_ids else ""
        stop_reason = str(metadata.get("stop_reason") or "").strip()
        stop_suffix = f" Provider stop_reason: {stop_reason}." if stop_reason else ""
        return (
            "Tool call failed before execution: the provider stream indicated function/tool-call activity, "
            "but no executable tool call payload was produced. No shell command was started and no command_id is available."
            f"{id_suffix}{stop_suffix}"
        )

    def _fail_closed_missing_executable_tool_call(self, cycle: IterationCycle) -> None:
        message_metadata = getattr(cycle.ai_message, "metadata", None) if cycle.ai_message is not None else None
        fail_closed_message = (
            "Generic function_call activity was observed in the provider stream, "
            "but no executable tool_call surfaced before termination."
        )
        fail_closed_metadata = clone_json_value(message_metadata) if isinstance(message_metadata, dict) else {}
        fail_closed_metadata["stream_error"] = {
            "error": fail_closed_message,
            "partial_output_preserved": bool(cycle.ai_text),
            "reason": "missing_executable_tool_call",
            "generic_function_call_ids": list(fail_closed_metadata.get("generic_function_call_ids") or []),
        }
        visible_output = self._build_missing_executable_tool_call_visible_output(
            metadata=fail_closed_metadata,
            fallback=cycle.ai_text,
        )
        fail_closed_metadata["stream_error"]["visible_output"] = visible_output
        if cycle.ai_message is not None:
            cycle.ai_message.metadata = fail_closed_metadata
            if not extract_text(cycle.ai_message.content).strip():
                cycle.ai_message.content = visible_output

        self.runner.emit_checkpoint(
            phase=RecursionCheckpointPhase.LLM_RESPONSE,
            iteration=cycle.iteration,
            ai_text=visible_output,
            response_metadata=fail_closed_metadata,
        )
        self._set_terminal_reason(RuntimeTransitionReason.MISSING_EXECUTABLE_TOOL_CALL.value)
        self.runner.recursion_state.fail(
            fail_closed_message,
            {
                "reason": "missing_executable_tool_call",
                "generic_function_call_ids": fail_closed_metadata.get("generic_function_call_ids") or [],
            },
        )
        self.runner.final_output = self._compose_final_output(visible_output)
        cycle.should_break = True

    @staticmethod
    def _cycle_stream_error(cycle: IterationCycle) -> dict[str, Any] | None:
        metadata = getattr(cycle.ai_message, "metadata", None) if cycle.ai_message is not None else None
        if not isinstance(metadata, dict):
            return None
        stream_error = metadata.get("stream_error")
        return stream_error if isinstance(stream_error, dict) else None

    def _cycle_pipeline_provider_retry_exhausted(self, cycle: IterationCycle) -> bool:
        stream_error = self._cycle_stream_error(cycle)
        return bool(
            stream_error is not None
            and stream_error.get("execution_pipeline_terminalized") is True
            and stream_error.get("execution_pipeline_retry_exhausted") is True
        )

    def _cycle_nonretryable_transport_refusal(self, cycle: IterationCycle) -> bool:
        stream_error = self._cycle_stream_error(cycle)
        return bool(
            stream_error is not None
            and stream_error.get("transport_retryable") is False
            and stream_error.get("safe_to_non_stream_recreate") is False
            and stream_error.get("retry_decision") == "not_retried_non_retryable_transport_error"
        )

    def _cycle_nonrecoverable_pipeline_termination(self, cycle: IterationCycle) -> dict[str, Any] | None:
        stream_error = self._cycle_stream_error(cycle)
        termination = stream_error.get("processor_termination") if stream_error is not None else None
        if (
            isinstance(termination, dict)
            and termination.get("termination_owner") == ProcessorTerminationOwner.EXECUTION_PIPELINE.value
            and termination.get("recoverable") is False
            and termination.get("current_runtime") is True
        ):
            return termination
        return None

    def _cycle_has_renderable_stream_error_output(self, cycle: IterationCycle) -> bool:
        if self._message_has_tool_activity(
            cycle.ai_message
        ) and not self._current_message_is_exact_settled_historical_tool_projection(cycle):
            return False
        if self._turn_has_resolved_tool_result_evidence(cycle):
            if self._cycle_canonical_transcript_has_post_tool_assistant_tail(cycle):
                return True
            return self._cycle_has_current_provider_final_content_after_tool(cycle)
        if extract_text(cycle.ai_text).strip():
            return True
        ai_message = cycle.ai_message
        if ai_message is None:
            return False
        return has_visible_content(getattr(ai_message, "content", None))

    def _fail_closed_provider_stream_error(self, cycle: IterationCycle) -> bool:
        stream_error = self._cycle_stream_error(cycle)
        if stream_error is None:
            return False

        has_renderable_output = self._cycle_has_renderable_stream_error_output(cycle)
        error_message = str(stream_error.get("error") or "Provider stream ended with an error before producing assistant content.")
        fail_metadata = clone_json_value(stream_error)
        failure_reason = str(fail_metadata.get("reason") or "provider_stream_error")
        historical_tool_projection = bool(
            has_renderable_output
            and self._current_message_is_exact_settled_historical_tool_projection(cycle)
        )
        if historical_tool_projection:
            fail_metadata["source_partial_output_preserved"] = bool(
                fail_metadata.get("partial_output_preserved")
            )
            fail_metadata["partial_output_preserved"] = True
            fail_metadata["preserved_output_source"] = (
                "historical_settled_tool_projection"
            )
        else:
            fail_metadata.setdefault(
                "partial_output_preserved", bool(has_renderable_output)
            )
        fail_metadata["final_output_preserved"] = bool(has_renderable_output)

        generic_activity_observed = self._message_generic_function_call_activity_observed(cycle)
        native_activity_types = self._cycle_native_tool_activity_types(cycle)
        # Historical tool metadata may survive a pre-call compaction failure.
        # It cannot reopen a pipeline-owned, explicitly nonrecoverable terminal.
        continuation_prohibited = bool(self._cycle_nonrecoverable_pipeline_termination(cycle))
        if continuation_prohibited:
            fail_metadata.pop(_GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY, None)
        if (
            not continuation_prohibited
            and not has_renderable_output
            and generic_activity_observed
            and not cycle.tool_calls
            and not native_activity_types
        ):
            fail_metadata[_GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY] = {
                "schema": _GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_SCHEMA,
                "provider_stream_error_observed": True,
                "no_renderable_output": True,
                "generic_function_activity_observed": True,
                "executable_tool_call_count": 0,
                "native_activity_observed": False,
                "journal_verification_required": True,
            }
        elif (
            not continuation_prohibited
            and has_renderable_output
            and generic_activity_observed
            and not cycle.tool_calls
            and not native_activity_types
            and self._is_complete_openai_codex_transport_cutoff_receipt(fail_metadata)
            and resolve_websocket_close_code(fail_metadata) == 1006
            and str(fail_metadata.get("last_upstream_event") or "").strip().lower()
            == "response.function_call_arguments.delta"
        ):
            message_metadata = getattr(cycle.ai_message, "metadata", None)
            diagnostics = (
                message_metadata.get("generic_function_call_diagnostics")
                if isinstance(message_metadata, dict)
                else None
            )
            surfaced_call_count = (
                diagnostics.get("surfaced_call_count")
                if isinstance(diagnostics, dict)
                else None
            )
            if (
                isinstance(surfaced_call_count, int)
                and not isinstance(surfaced_call_count, bool)
                and surfaced_call_count == 0
            ):
                fail_metadata[_GENERIC_PRE_DISPATCH_CONTINUATION_MARKER_KEY] = {
                    "schema": _GENERIC_PRE_DISPATCH_RENDERABLE_CODEX_MARKER_SCHEMA,
                    "provider_stream_error_observed": True,
                    "no_renderable_output": False,
                    "renderable_output_preserved": True,
                    "generic_function_activity_observed": True,
                    "executable_tool_call_count": 0,
                    "native_activity_observed": False,
                    "journal_verification_required": True,
                    "codex_transport_cutoff_verified": True,
                    "fresh_provider_response_required": True,
                    "request_local_http_sse_required": True,
                }
        if self._turn_has_resolved_tool_result_evidence(cycle) and not has_renderable_output:
            classified = self._classify_post_tool_final_missing_cause(cycle)
            fail_metadata.setdefault("post_tool_context_detected", True)
            fail_metadata.setdefault("post_tool_final_missing_cause", classified["cause"])
            fail_metadata.setdefault(
                "post_tool_final_missing_evidence",
                clone_json_value(classified["evidence"]),
            )
            fail_metadata.setdefault(
                "continuation_retry_count",
                int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0),
            )
        if not has_renderable_output:
            fail_metadata.setdefault("reason", failure_reason)
            fail_metadata.setdefault("execution_id", getattr(self.runner, "execution_id_str", None))
            fail_metadata.setdefault(
                "turn_id",
                self._resolve_runtime_turn_id(),
            )

        message_metadata = getattr(cycle.ai_message, "metadata", None)
        if not isinstance(message_metadata, dict):
            message_metadata = {}
        message_metadata["stream_error"] = fail_metadata
        if not has_renderable_output:
            supplied_termination = fail_metadata.get("processor_termination")
            if isinstance(supplied_termination, dict):
                message_metadata["processor_termination"] = clone_json_value(
                    supplied_termination
                )
            else:
                message_metadata["processor_termination"] = self._build_processor_termination_payload(
                    ProcessorTerminationClass.NO_FINAL_OUTPUT,
                    details=clone_json_value(fail_metadata),
                )
        if cycle.ai_message is None:
            cycle.ai_message = Message.assistant("", metadata=message_metadata)
            self.runner.messages.append(cycle.ai_message)
        else:
            cycle.ai_message.metadata = message_metadata
            if not any(message is cycle.ai_message for message in self.runner.messages):
                self.runner.messages.append(cycle.ai_message)

        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        self._set_terminal_reason(RuntimeTransitionReason.FAILED.value)
        self.runner.recursion_state.fail(
            error_message,
            {
                "reason": failure_reason,
                "stream_error": clone_json_value(fail_metadata),
            },
        )
        visible_fallback = extract_text(cycle.ai_text)
        if (
            has_renderable_output
            and not visible_fallback.strip()
            and cycle.ai_message is not None
        ):
            visible_fallback = extract_text(cycle.ai_message.content)
        preserved_output = (
            self._compose_final_output(visible_fallback) if has_renderable_output else ""
        )
        self.runner.final_output = preserved_output
        cycle.should_break = True
        logger.error(
            "[Recursion] Provider stream_error failed closed: execution_id=%s recursion_id=%s reason=%s "
            "partial_output_preserved=%s final_output_preserved=%s",
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            failure_reason,
            fail_metadata["partial_output_preserved"],
            fail_metadata["final_output_preserved"],
        )
        return True

    async def _handle_delegate_or_plain_exit(self, cycle: IterationCycle) -> AsyncGenerator[str, None]:
        stop_reason = self._resolve_stop_reason(cycle.ai_message)
        if cycle.post_tool_provider_stream_recovery_attempt is not None:
            self._handle_post_tool_provider_stream_recovery_result(cycle)
            return
        if cycle.max_iterations_final_synthesis_attempt is not None:
            self._handle_max_iterations_final_synthesis_result(cycle)
            return
        if stop_reason == "pause_turn":
            if not cycle.tool_calls and self._message_generic_function_call_activity_observed(cycle):
                logger.error(
                    "[Recursion] Provider requested pause_turn after generic function_call activity without executable tool_call; failing closed"
                )
                self._fail_closed_missing_executable_tool_call(cycle)
                return
            logger.info("[Recursion] Provider requested pause_turn; continuing with preserved assistant turn")
            cycle.should_continue = True
            return

        if cycle.ai_text:
            route_node = detect_delegate_route_node_id(cycle.ai_text)
            if route_node:
                logger.info("[RecursionMixin] Detected delegate_to command: node_id='%s'", route_node)
                self.runner.emit_checkpoint(
                    phase=RecursionCheckpointPhase.LLM_RESPONSE,
                    iteration=cycle.iteration,
                    ai_text=cycle.ai_text,
                    response_metadata=cycle.ai_message.metadata if hasattr(cycle.ai_message, "metadata") else {},
                )
                yield safe_json_dumps({"event": "_internal_select_route", "data": {"node_id": route_node}})
                self._set_terminal_reason(RuntimeTransitionReason.DELEGATE_ROUTED.value)
                self.runner.final_output = self._compose_final_output(cycle.ai_text)
                cycle.should_break = True
                return

        if cycle.tool_calls or cycle.tool_fold_virtual_result_events:
            return

        if self._cycle_is_persistent_reasoning_deadline_exceeded(cycle):
            if self._schedule_persistent_reasoning_deadline_continuation(cycle):
                return

        if self._is_native_web_search_interruption_retry_candidate(cycle):
            if self._schedule_native_web_search_interruption_retry(cycle):
                return
            self._fail_closed_provider_stream_error(cycle)
            return

        if self._is_post_tool_provider_stream_recovery_candidate(cycle):
            if self._schedule_post_tool_provider_stream_recovery(cycle):
                return
            self._fail_closed_provider_stream_error(cycle)
            return

        if self._is_post_tool_final_missing(cycle):
            if self._schedule_post_tool_final_continuation_retry(cycle):
                return
            self._mark_post_tool_final_missing(cycle)
            return

        if self._fail_closed_provider_stream_error(cycle):
            return

        if self._message_generic_function_call_activity_observed(cycle):
            self._fail_closed_missing_executable_tool_call(cycle)
            return

        self.runner.emit_checkpoint(
            phase=RecursionCheckpointPhase.LLM_RESPONSE,
            iteration=cycle.iteration,
            ai_text=cycle.ai_text,
            response_metadata=cycle.ai_message.metadata if hasattr(cycle.ai_message, "metadata") else {},
        )
        self._mark_converged_terminal_reason()
        self.runner.final_output = self._compose_final_output(cycle.ai_text)
        cycle.should_break = True

    def _turn_tail_has_tool_result_message(self) -> bool:
        return any(self._is_tool_role_message(message) for message in self._turn_tail_messages())

    @staticmethod
    def _canonical_row_role(row: Any) -> str:
        if not isinstance(row, dict):
            return ""
        return str(row.get("role") or "").strip().lower()

    @staticmethod
    def _canonical_assistant_row_has_tool_activity(row: dict[str, Any]) -> bool:
        tool_calls = row.get("tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            return True
        content = row.get("content")
        return bool(
            isinstance(content, list)
            and any(
                isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
                for part in content
            )
        )

    @staticmethod
    def _canonical_assistant_visible_content(row: dict[str, Any]) -> list[dict[str, Any]]:
        visible_parts: list[dict[str, Any]] = []
        for part in to_content_parts(row.get("content")):
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {"tool_use", "thinking", "reasoning", "redacted_thinking"}:
                continue
            if has_visible_content(part) or extract_text(part).strip():
                visible_parts.append(clone_json_value(part))
        return visible_parts

    def _cycle_canonical_turn_transcript(self, cycle: IterationCycle) -> list[dict[str, Any]]:
        metadata = getattr(cycle.ai_message, "metadata", None) if cycle.ai_message is not None else None
        if not isinstance(metadata, dict):
            return []
        canonical_turn_transcript = metadata.get("canonical_turn_transcript")
        if not isinstance(canonical_turn_transcript, list):
            return []
        return [row for row in canonical_turn_transcript if isinstance(row, dict)]

    def _cycle_canonical_transcript_has_tool_result_message(self, cycle: IterationCycle) -> bool:
        return any(
            self._canonical_row_role(row) == "tool"
            for row in self._cycle_canonical_turn_transcript(cycle)
        )

    def _cycle_segment_delta(self, cycle: IterationCycle) -> list[dict[str, Any]]:
        segment_recorder = getattr(self.runner, "segment_recorder", None)
        if not segment_recorder or not hasattr(segment_recorder, "cognitive_segments"):
            return []
        segments = segment_recorder.cognitive_segments
        start_index = cycle.segment_start_index
        if not isinstance(segments, list) or not isinstance(start_index, int):
            return []
        if start_index < 0 or start_index > len(segments):
            return []
        return [segment for segment in segments[start_index:] if isinstance(segment, dict)]

    @staticmethod
    def _segment_has_successfully_resolved_tool_result_evidence(segment: dict[str, Any]) -> bool:
        if not is_resolved_tool_activity_segment(segment):
            return False
        if segment.get("isSuccess") is False:
            return False
        if segment.get("error") not in (None, "", [], {}):
            return False
        status = str(segment.get("status") or "").strip().lower()
        if status in {"failed", "error", "cancelled", "canceled", "interrupted"}:
            return False
        result = segment.get("result") if isinstance(segment.get("result"), dict) else {}
        if result.get("error") not in (None, "", [], {}):
            return False
        result_status = str(result.get("status") or "").strip().lower()
        return result_status not in {"failed", "error", "cancelled", "canceled", "interrupted"}

    def _cycle_has_successfully_resolved_tool_result_evidence(self, cycle: IterationCycle) -> bool:
        return any(
            self._segment_has_successfully_resolved_tool_result_evidence(segment)
            for segment in self._cycle_segment_delta(cycle)
        )

    def _turn_has_resolved_tool_result_evidence(self, cycle: IterationCycle) -> bool:
        return bool(
            self._turn_tail_has_tool_result_message()
            or self._cycle_canonical_transcript_has_tool_result_message(cycle)
            or self._cycle_has_successfully_resolved_tool_result_evidence(cycle)
        )


    @staticmethod
    def _tool_occurrence_surface_value(surface: Any, key: str) -> Any:
        return tool_occurrence_finality.surface_value(surface, key)

    @classmethod
    def _tool_call_semantic_signature(cls, tool_call: Any) -> tuple[str, str, str] | None:
        return tool_occurrence_finality.tool_call_semantic_signature(tool_call)

    @classmethod
    def _assistant_tool_call_occurrence_signatures(
        cls,
        surface: Any,
    ) -> tuple[bool, list[tuple[str, str, str] | None]]:
        return tool_occurrence_finality.assistant_tool_call_occurrence_signatures(surface)

    @classmethod
    def _assistant_tool_call_occurrence_ids(cls, surface: Any) -> tuple[bool, list[str | None]]:
        return tool_occurrence_finality.assistant_tool_call_occurrence_ids(surface)

    @classmethod
    def _tool_result_occurrence_id(cls, surface: Any) -> str | None:
        return tool_occurrence_finality.tool_result_occurrence_id(surface)

    @classmethod
    def _tool_occurrence_sequence(
        cls,
        surfaces: list[Any],
    ) -> tuple[bool, list[tuple[str, str | None, str | None, str | None]]]:
        return tool_occurrence_finality.tool_occurrence_sequence(surfaces)

    @staticmethod
    def _tool_occurrences_are_fully_settled(
        occurrences: list[tuple[str, str | None, str | None, str | None]],
    ) -> bool:
        return tool_occurrence_finality.tool_occurrences_are_fully_settled(occurrences)

    def _turn_has_fully_settled_tool_occurrences(self, cycle: IterationCycle) -> bool:
        message_surface_observed, message_occurrences = self._tool_occurrence_sequence(
            self._turn_tail_messages(current_ai_message=cycle.ai_message)
        )
        canonical_surface_observed, canonical_occurrences = self._tool_occurrence_sequence(
            self._cycle_canonical_turn_transcript(cycle)
        )

        if message_surface_observed and canonical_surface_observed:
            return bool(
                self._tool_occurrences_are_fully_settled(message_occurrences)
                and self._tool_occurrences_are_fully_settled(canonical_occurrences)
                and message_occurrences == canonical_occurrences
            )
        if message_surface_observed:
            return self._tool_occurrences_are_fully_settled(message_occurrences)
        if canonical_surface_observed:
            return self._tool_occurrences_are_fully_settled(canonical_occurrences)
        return False

    def _current_message_is_exact_settled_historical_tool_projection(
        self,
        cycle: IterationCycle,
    ) -> bool:
        if cycle.ai_message is None or cycle.tool_calls:
            return False
        if self._cycle_stream_error(cycle) is None:
            return False
        historical_surfaces = self._turn_tail_messages(
            current_ai_message=cycle.ai_message
        )
        canonical_surfaces = self._cycle_canonical_turn_transcript(cycle)
        return tool_occurrence_finality.assistant_tool_projection_matches_settled_history(
            cycle.ai_message,
            historical_surfaces,
            canonical_surfaces=canonical_surfaces or None,
        )

    def _cycle_canonical_transcript_has_post_tool_assistant_tail(self, cycle: IterationCycle) -> bool:
        canonical_turn_transcript = self._cycle_canonical_turn_transcript(cycle)
        last_tool_index = -1
        for index, row in enumerate(canonical_turn_transcript):
            if self._canonical_row_role(row) == "tool":
                last_tool_index = index
        if last_tool_index < 0:
            return False

        for row in canonical_turn_transcript[last_tool_index + 1 :]:
            if self._canonical_row_role(row) != "assistant":
                continue
            if self._canonical_assistant_row_has_tool_activity(row):
                continue
            visible_content = self._canonical_assistant_visible_content(row)
            if self._normalize_post_tool_text(visible_content):
                return True
            if self._content_has_non_text_visible_final(visible_content):
                return True
        return False

    def _turn_tail_messages(self, *, current_ai_message: Any | None = None) -> list[Any]:
        initial_msg_count = int(getattr(self.runner, "initial_msg_count", 0) or 0)
        messages = list(getattr(self.runner, "messages", []))[initial_msg_count:]
        if current_ai_message is not None and messages and messages[-1] is current_ai_message:
            return messages[:-1]
        return messages

    @staticmethod
    def _is_tool_role_message(message: Any | None) -> bool:
        return str(getattr(message, "role", "") or "").strip().lower() == "tool"

    @staticmethod
    def _message_has_tool_activity(message: Any | None) -> bool:
        if message is None:
            return False
        tool_calls = getattr(message, "tool_calls", None)
        if isinstance(tool_calls, list) and tool_calls:
            return True
        content = getattr(message, "content", None)
        if isinstance(content, list):
            return any(
                isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "tool_use"
                for part in content
            )
        return False

    @staticmethod
    def _content_has_non_text_visible_final(content: Any) -> bool:
        for part in to_content_parts(content):
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if part_type in {"text", "thinking", "tool_use"}:
                continue
            if has_visible_content(part):
                return True
        return False

    @staticmethod
    def _normalize_post_tool_text(value: Any) -> str:
        return " ".join(extract_text(value).split())

    def _cycle_has_current_provider_final_content_after_tool(self, cycle: IterationCycle) -> bool:
        """Trust current-call provenance instead of deduplicating by text value.

        Provider generation clears ``cycle.ai_message``, ``cycle.ai_text``, and
        ``cycle.ai_text_parts`` before every call. Any non-empty value present here
        was therefore produced by the current call, even when the model happened to
        repeat an earlier pre-tool acknowledgement verbatim.
        """

        if self._normalize_post_tool_text(cycle.ai_text):
            return True

        ai_message = cycle.ai_message
        if ai_message is None:
            return False
        content = getattr(ai_message, "content", None)
        if self._normalize_post_tool_text(content):
            return True
        return self._content_has_non_text_visible_final(content)

    @staticmethod
    def _visible_text_length(value: Any) -> int:
        return len(extract_text(value).strip())

    def _cycle_thinking_part_count(self, cycle: IterationCycle) -> int:
        ai_message = cycle.ai_message
        if ai_message is None:
            return 0
        return sum(
            1
            for part in to_content_parts(getattr(ai_message, "content", None))
            if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "thinking"
        )

    def _classify_post_tool_final_missing_cause(self, cycle: IterationCycle) -> dict[str, Any]:
        """Name the specific reason this turn produced no confirmable post-tool answer.

        ``_cycle_has_visible_assistant_content`` answers one boolean for several
        genuinely different events: a stream that never terminalized while text was
        already on screen, a reasoning-only turn, an unexecuted tool_use envelope, and
        a provider that really did return nothing. Reporting them all as
        ``post_tool_final_missing`` makes the common case (a cut stream that *did*
        produce text) indistinguishable from the rare one (an actually empty turn), so
        every incident has to be re-derived from raw provider logs.

        The branches below mirror that predicate in the same order, so a reported cause
        can never disagree with the decision it explains. Evidence travels with the
        cause because the cause alone cannot be audited after the fact.
        """
        ai_message = cycle.ai_message
        metadata = getattr(ai_message, "metadata", None) if ai_message is not None else None
        response_status = metadata.get("response_status") if isinstance(metadata, dict) else None
        ai_text_len = self._visible_text_length(cycle.ai_text)
        content_text_len = (
            self._visible_text_length(getattr(ai_message, "content", None)) if ai_message is not None else 0
        )
        visible_text_len = max(ai_text_len, content_text_len)
        thinking_part_count = self._cycle_thinking_part_count(cycle)
        status_known = isinstance(metadata, dict)
        response_terminal = provider_response_terminal(response_status) if status_known else True
        stream_error = self._cycle_stream_error(cycle)
        if stream_error is not None and stream_error.get("terminal_event_observed") is False:
            response_terminal = False
        has_tool_result_evidence = self._turn_has_resolved_tool_result_evidence(cycle)
        pipeline_termination = self._cycle_nonrecoverable_pipeline_termination(cycle)

        if pipeline_termination is not None:
            cause = str(pipeline_termination.get("termination_class") or "execution_pipeline_failed")
        elif self._cycle_pipeline_provider_retry_exhausted(cycle):
            cause = "execution_pipeline_provider_retry_exhausted"
        elif self._cycle_nonretryable_transport_refusal(cycle):
            cause = str(stream_error.get("transport_failure_reason") or "provider_transport_nonretryable")
        elif self._message_has_tool_activity(
            ai_message
        ) and not self._current_message_is_exact_settled_historical_tool_projection(cycle):
            cause = "assistant_turn_carries_unexecuted_tool_use"
        elif not response_terminal:
            # The provider lifecycle never closed. Visible text here is real output the
            # model already streamed, not an empty turn - only its finality is unknown.
            cause = (
                "provider_stream_unterminated_with_partial_text"
                if visible_text_len
                else "provider_stream_unterminated_without_text"
            )
        elif has_tool_result_evidence:
            if visible_text_len:
                cause = "pre_tool_text_only_no_post_tool_answer"
            elif thinking_part_count:
                cause = "reasoning_only_no_visible_text"
            else:
                cause = "provider_returned_empty_terminal_turn"
        elif visible_text_len or thinking_part_count:
            cause = "visible_content_present_without_tool_result_evidence"
        else:
            cause = "provider_returned_empty_terminal_turn"

        return {
            "cause": cause,
            "evidence": {
                "response_status": str(response_status).strip() if response_status is not None else None,
                "provider_response_terminal": response_terminal,
                "provider_response_status_known": status_known,
                "ai_text_len": ai_text_len,
                "message_content_text_len": content_text_len,
                "visible_text_len": visible_text_len,
                "thinking_part_count": thinking_part_count,
                "has_resolved_tool_result_evidence": has_tool_result_evidence,
                "canonical_post_tool_assistant_tail": self._cycle_canonical_transcript_has_post_tool_assistant_tail(
                    cycle
                ),
                "iteration": getattr(cycle, "iteration", None),
            },
        }

    def _record_post_tool_final_missing_cause(self, cycle: IterationCycle, *, stage: str) -> dict[str, Any]:
        """Classify one occurrence and keep the per-attempt history on the runner.

        A turn can hit this path several times (detection, then one entry per
        continuation retry). Only the sequence shows whether retries kept failing for
        the same reason or drifted to a different one, which is the difference between
        "retrying is pointless" and "retrying nearly worked".
        """
        classified = self._classify_post_tool_final_missing_cause(cycle)
        history = getattr(self.runner, "post_tool_final_missing_cause_history", None)
        if not isinstance(history, list):
            history = []
            self.runner.post_tool_final_missing_cause_history = history
        history.append(
            {
                "stage": stage,
                "cause": classified["cause"],
                "iteration": classified["evidence"].get("iteration"),
                "response_status": classified["evidence"].get("response_status"),
                "visible_text_len": classified["evidence"].get("visible_text_len"),
            }
        )
        return classified

    def _cycle_has_visible_assistant_content(self, cycle: IterationCycle) -> bool:
        if self._message_has_tool_activity(
            cycle.ai_message
        ) and not self._current_message_is_exact_settled_historical_tool_projection(cycle):
            return False
        provider_metadata = getattr(cycle.ai_message, "metadata", None)
        if isinstance(provider_metadata, dict) and not provider_response_terminal(
            provider_metadata.get("response_status")
        ):
            return False
        if self._turn_has_resolved_tool_result_evidence(cycle):
            if self._cycle_canonical_transcript_has_post_tool_assistant_tail(cycle):
                return True
            return self._cycle_has_current_provider_final_content_after_tool(cycle)
        if extract_text(cycle.ai_text).strip():
            return True
        ai_message = cycle.ai_message
        if ai_message is None:
            return False
        return has_visible_content(getattr(ai_message, "content", None))

    @staticmethod
    def _tool_result_payload_is_background_handoff(payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        status = str(payload.get("status") or "").strip().lower()
        if status not in {"running", "submitted", "queued", "pending", "background"}:
            return False
        if payload.get("auto_background") is True:
            return True
        if str(payload.get("command_id") or "").strip():
            return True
        if str(payload.get("task_id") or "").strip():
            return True
        return False

    @classmethod
    def _message_tool_content_is_background_handoff(cls, content: Any) -> bool:
        if cls._tool_result_payload_is_background_handoff(content):
            return True
        if isinstance(content, list):
            return any(cls._message_tool_content_is_background_handoff(item) for item in content)
        if not isinstance(content, str):
            return False
        text = content.strip()
        if not text:
            return False
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            compact_lines = text.splitlines()
            if not compact_lines or not compact_lines[0].lstrip().startswith("OK "):
                return False
            compact_fields: dict[str, str] = {}
            for line in compact_lines[1:]:
                key, separator, value = line.partition(":")
                normalized_key = key.strip().lower()
                if separator and normalized_key in {"status", "command_id", "task_id", "auto_background"}:
                    compact_fields.setdefault(normalized_key, value.strip())
            if not compact_fields:
                return False
            parsed = {
                "status": compact_fields.get("status"),
                "command_id": compact_fields.get("command_id"),
                "task_id": compact_fields.get("task_id"),
                "auto_background": compact_fields.get("auto_background", "").lower() == "true",
            }
        return cls._tool_result_payload_is_background_handoff(parsed)

    def _turn_tail_has_background_tool_handoff(self) -> bool:
        return any(
            self._is_tool_role_message(message)
            and self._message_tool_content_is_background_handoff(getattr(message, "content", None))
            for message in self._turn_tail_messages()
        )

    @classmethod
    def _tool_result_event_is_background_handoff(cls, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict) or event.get("event") != TOOL_EVENT_RESULT:
            return False
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if cls._tool_result_payload_is_background_handoff(data):
            return True
        for key in ("result", "output", "content"):
            if cls._tool_result_payload_is_background_handoff(data.get(key)):
                return True
        return False

    def _tool_events_include_background_handoff(self, tool_events: list[dict[str, Any]] | None) -> bool:
        return any(self._tool_result_event_is_background_handoff(event) for event in tool_events or [])


    def _turn_has_background_tool_handoff(self, cycle: IterationCycle) -> bool:
        canonical_background_handoff = any(
            self._canonical_row_role(row) == "tool"
            and self._message_tool_content_is_background_handoff(row.get("content"))
            for row in self._cycle_canonical_turn_transcript(cycle)
        )
        return bool(
            self._turn_tail_has_background_tool_handoff()
            or canonical_background_handoff
            or self._tool_events_include_background_handoff(cycle.tool_events)
        )

    def _cycle_native_tool_activity_types(self, cycle: IterationCycle) -> list[str]:
        segment_activity_types = {
            segment_type
            for segment in self._cycle_segment_delta(cycle)
            if (segment_type := str(segment.get("type") or "").strip().lower())
            in _RECOVERY_BLOCKED_ACTIVITY_SEGMENT_TYPES
        }
        runtime_media_activity_types = {
            activity_type
            for activity_type in cycle.runtime_media_activity_types
            if activity_type in _RECOVERY_BLOCKED_ACTIVITY_SEGMENT_TYPES
        }
        return sorted(segment_activity_types | runtime_media_activity_types)

    def _is_native_web_search_interruption_retry_candidate(self, cycle: IterationCycle) -> bool:
        if (
            cycle.tool_calls
            or self._cycle_has_renderable_stream_error_output(cycle)
            or self._message_generic_function_call_activity_observed(cycle)
            or self._turn_has_background_tool_handoff(cycle)
        ):
            return False
        processor_config = getattr(self.runner, "processor_config", None)
        provider_name = (
            str(processor_config.get("provider") or "").strip().lower()
            if isinstance(processor_config, dict)
            else ""
        )
        if provider_name not in _OPENAI_CODEX_RECOVERY_PROVIDER_NAMES:
            return False
        stream_error = self._cycle_stream_error(cycle)
        if not isinstance(stream_error, dict):
            return False
        if not self._is_complete_openai_codex_transport_cutoff_receipt(stream_error):
            return False

        segment_delta = self._cycle_segment_delta(cycle)
        return native_web_search_interruption.segment_delta_is_retry_candidate(segment_delta)

    def _schedule_native_web_search_interruption_retry(self, cycle: IterationCycle) -> bool:
        max_attempts = native_web_search_interruption.resolve_retry_budget(getattr(self.runner, "processor_config", None))
        attempts = int(getattr(self.runner, "native_web_search_interruption_retries", 0) or 0)
        if attempts >= max_attempts:
            return False

        stream_error = self._cycle_stream_error(cycle)
        if not isinstance(stream_error, dict):
            return False
        close_code = resolve_websocket_close_code(stream_error)
        request_local_http_sse_requested = self._is_complete_openai_codex_transport_cutoff_receipt(
            stream_error
        )
        attempt = attempts + 1
        self.runner.native_web_search_interruption_retries = attempt
        self._remove_empty_current_ai_message(cycle)
        self.runner.messages.append(
            native_web_search_interruption.build_retry_message(
                attempt=attempt,
                request_local_http_sse_requested=request_local_http_sse_requested,
            )
        )
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        cycle.should_continue = True
        logger.warning(
            "[Recursion] native_web_search_interruption_retry: attempt=%s/%s execution_id=%s recursion_id=%s",
            attempt,
            max_attempts,
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
        )
        emit_execution_trace(
            "llm.native_web_search_interruption_retry",
            status="warning",
            action=RuntimeTransitionReason.NATIVE_WEB_SEARCH_INTERRUPTION_RETRY.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            attempt=attempt,
            max_attempts=max_attempts,
            close_code=close_code,
            mode="fresh_provider_response",
            request_local_http_sse_requested=request_local_http_sse_requested,
        )
        return True

    @staticmethod
    def _is_complete_openai_overload_retry_exhaustion_receipt(
        stream_error: dict[str, Any],
    ) -> bool:
        return is_complete_openai_overload_retry_exhaustion_receipt(stream_error)

    @staticmethod
    def _is_complete_openai_codex_transport_cutoff_receipt(
        stream_error: dict[str, Any],
    ) -> bool:
        close_code = resolve_websocket_close_code(stream_error)
        if close_code is None:
            return False
        emitted_payload_count = stream_error.get("emitted_payload_count")
        if isinstance(emitted_payload_count, bool) or not isinstance(emitted_payload_count, int):
            return False
        return bool(
            str(stream_error.get("provider") or "").strip().lower()
            in _OPENAI_CODEX_RECOVERY_PROVIDER_NAMES
            and str(stream_error.get("provider_transport") or "").strip().lower()
            == "chatgpt_codex_oauth_responses_websocket"
            and str(stream_error.get("stream_cutoff_fault_domain") or "").strip().lower()
            == "provider_or_network_transport"
            and str(stream_error.get("stream_cutoff_kind") or "").strip().lower()
            == "provider_stream_transport_closed"
            and close_code in _RECOVERABLE_CODEX_UNTERMINATED_CLOSE_CODES
            and bool(str(stream_error.get("openai_response_id") or "").strip())
            and str(stream_error.get("response_status") or "").strip().lower() == "in_progress"
            and stream_error.get("terminal_event_observed") is False
            and str(stream_error.get("same_response_recovery_result") or "").strip().lower()
            == "unsupported"
            and stream_error.get("terminal_recovery_supported") is False
            and str(stream_error.get("terminal_recovery_skip_reason") or "").strip().lower()
            == "provider_transport_does_not_support_responses_retrieve"
            and stream_error.get("partial_output_preserved") is True
            and emitted_payload_count > 0
            and stream_error.get("safe_to_non_stream_recreate") is False
        )

    def _cycle_visible_post_tool_codex_continuation_candidate(
        self,
        cycle: IterationCycle,
    ) -> bool:
        stream_error = self._cycle_stream_error(cycle)
        if (
            not isinstance(stream_error, dict)
            or not self._is_complete_openai_codex_transport_cutoff_receipt(stream_error)
            or not self._cycle_has_renderable_stream_error_output(cycle)
            or not self._turn_has_resolved_tool_result_evidence(cycle)
            or not self._turn_has_fully_settled_tool_occurrences(cycle)
            or self._message_generic_function_call_activity_observed(cycle)
            or self._turn_has_background_tool_handoff(cycle)
        ):
            return False
        last_upstream_event = str(
            stream_error.get("last_upstream_event") or ""
        ).strip().lower()
        if last_upstream_event not in {
            "response.output_text.delta",
            "response.output_text.done",
            "response.content_part.done",
        }:
            return False

        native_activity_types = self._cycle_native_tool_activity_types(cycle)
        if not native_activity_types:
            return True
        if set(native_activity_types) != {"native_tool_call"}:
            return False
        native_segments = [
            segment
            for segment in self._cycle_segment_delta(cycle)
            if str(segment.get("type") or "").strip().lower()
            == "native_tool_call"
        ]
        return bool(
            native_segments
            and all(
                str(segment.get("tool_name") or "").strip().lower()
                == "web_search"
                and self._segment_has_successfully_resolved_tool_result_evidence(
                    segment
                )
                for segment in native_segments
            )
        )

    def _is_post_tool_provider_stream_recovery_candidate(self, cycle: IterationCycle) -> bool:
        if cycle.post_tool_provider_stream_recovery_attempt is not None:
            return False
        has_renderable_output = self._cycle_has_renderable_stream_error_output(cycle)
        if (
            cycle.tool_calls
            or self._cycle_has_visible_assistant_content(cycle)
            or self._message_generic_function_call_activity_observed(cycle)
            or self._turn_has_background_tool_handoff(cycle)
            or not self._turn_has_fully_settled_tool_occurrences(cycle)
        ):
            return False
        processor_config = getattr(self.runner, "processor_config", None)
        provider_name = (
            str(processor_config.get("provider") or "").strip().lower()
            if isinstance(processor_config, dict)
            else ""
        )
        if provider_name not in _OPENAI_CODEX_RECOVERY_PROVIDER_NAMES:
            return False
        stream_error = self._cycle_stream_error(cycle)
        if not isinstance(stream_error, dict):
            return False
        if self._is_complete_openai_overload_retry_exhaustion_receipt(stream_error):
            return not has_renderable_output
        if not self._is_complete_openai_codex_transport_cutoff_receipt(stream_error):
            return False
        if not has_renderable_output:
            return not self._cycle_native_tool_activity_types(cycle)
        return bool(self._cycle_visible_post_tool_codex_continuation_candidate(cycle))


    @staticmethod
    def _build_max_iterations_final_synthesis_message(*, attempt: int) -> Message:
        return Message(
            role="user",
            content=[{"type": "text", "text": _MAX_ITERATIONS_FINAL_SYNTHESIS_PROMPT}],
            metadata={
                "kait_runtime_internal": True,
                "exclude_from_final_context": True,
                "exclude_from_canonical_turn_transcript": True,
                "exclude_from_compaction_original_user_prompt": True,
                "runtime_transition_reason": RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS.value,
                "runtime_internal_kind": "max_iterations_final_synthesis",
                "synthesis_attempt": attempt,
                "disable_previous_response_id": True,
                "disable_tools_for_request": True,
            },
        )

    def _schedule_max_iterations_final_synthesis(self, *, iteration: int) -> bool:
        attempts = int(getattr(self.runner, "max_iterations_final_synthesis_attempts", 0) or 0)
        if attempts >= 1 or self._has_pending_max_iterations_final_synthesis_call():
            return False
        if getattr(self.runner.recursion_state, "status", None) != RecursionStatus.IN_PROGRESS:
            return False

        attempt = attempts + 1
        self.runner.max_iterations_final_synthesis_attempts = attempt
        self.runner.max_iterations_final_synthesis_status = "pending"
        self.runner.messages.append(self._build_max_iterations_final_synthesis_message(attempt=attempt))
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        self._log_monitoring_summary("max_iterations_final_synthesis_scheduled")
        logger.warning(
            "[Recursion] Max iterations reached; scheduling exactly one tools-disabled final synthesis: "
            "iteration=%s execution_id=%s recursion_id=%s",
            iteration,
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
        )
        emit_execution_trace(
            "llm.max_iterations_final_synthesis_scheduled",
            status="warning",
            action=RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            iteration=iteration,
            attempt=attempt,
            max_iterations=getattr(self.runner, "max_iterations", None),
            effective_max_iterations=getattr(self.runner, "effective_max_iterations", None),
            tools_disabled=True,
        )
        return True


    def _schedule_post_tool_provider_stream_recovery(self, cycle: IterationCycle) -> bool:
        recovery = self.post_tool_provider_stream_recovery
        config = getattr(self.runner, "processor_config", None)
        # Budget exhaustion must precede stream error/receipt inspection.
        max_attempts = recovery.resolve_budget(config)
        if int(recovery.retries or 0) >= max_attempts:
            return False
        stream_error = self._cycle_stream_error(cycle)
        if not isinstance(stream_error, dict):
            return False
        outcome = recovery.schedule(
            cycle, max_attempts=max_attempts, stream_error=stream_error,
            codex_cutoff_verified=self._is_complete_openai_codex_transport_cutoff_receipt(stream_error),
        )
        if not outcome.scheduled:
            return False
        if outcome.preserved_prefix.strip() and self.runner.messages and self.runner.messages[-1] is cycle.ai_message:
            self.runner.messages.pop()
        else:
            self._remove_empty_current_ai_message(cycle)
        self.runner.messages.append(build_post_tool_provider_stream_recovery_message(
            attempt=outcome.attempt,
            request_local_http_sse_requested=outcome.request_local_http_sse_requested,
            preserved_prefix=outcome.preserved_prefix,
        ))
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        cycle.should_continue = True
        logger.warning(
            "[Recursion] post_tool_provider_stream_recovery: attempt=%s/%s execution_id=%s recursion_id=%s",
            outcome.attempt, outcome.max_attempts, getattr(self.runner, "execution_id_str", None),
            getattr(self.runner.recursion_state, "recursion_id", None),
        )
        root_cause = recovery.root_cause or {}
        emit_execution_trace(
            "llm.post_tool_provider_stream_recovery", status="warning",
            action=RuntimeTransitionReason.POST_TOOL_PROVIDER_STREAM_RECOVERY.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(self.runner.recursion_state, "recursion_id", None),
            iteration=cycle.iteration, attempt=outcome.attempt, max_attempts=outcome.max_attempts,
            mode="visible_prefix_continuation" if outcome.preserved_prefix.strip() else "fresh_final_synthesis",
            tools_disabled=True, preserved_prefix_length=len(outcome.preserved_prefix),
            request_local_http_sse_requested=outcome.request_local_http_sse_requested,
            stream_cutoff_fault_domain=root_cause.get("stream_cutoff_fault_domain"),
            stream_cutoff_kind=root_cause.get("stream_cutoff_kind"),
        )
        return True


    def _handle_post_tool_provider_stream_recovery_result(self, cycle: IterationCycle) -> None:
        outcome = None
        native_tool_activity_types = None
        if cycle.tool_calls or self._message_generic_function_call_activity_observed(cycle):
            outcome = "tool_call_blocked"
        else:
            native_tool_activity_types = self._cycle_native_tool_activity_types(cycle)
            if native_tool_activity_types:
                outcome = "native_tool_activity_blocked"
            elif self._turn_has_background_tool_handoff(cycle):
                outcome = "background_tool_handoff_blocked"
            elif self._cycle_stream_error(cycle) is not None:
                outcome = "provider_stream_error"
            elif not self._cycle_has_visible_assistant_content(cycle):
                outcome = "missing_final_output"
        recovery = self.post_tool_provider_stream_recovery
        if outcome is not None:
            recovery.discard_rejected_output(
                cycle, text_accumulator=getattr(self.runner, "text_accumulator", None),
                segment_recorder=getattr(self.runner, "segment_recorder", None),
            )
            failure = recovery.attach_failure(
                cycle, outcome=outcome, native_tool_activity_types=native_tool_activity_types,
                stream_error=self._cycle_stream_error(cycle),
                text_accumulator=getattr(self.runner, "text_accumulator", None),
            )
            if failure.final_output_override is not None:
                self.runner.final_output = failure.final_output_override
            self._fail_closed_provider_stream_error(cycle)
            return
        recovery.accept_result(cycle, text_accumulator=getattr(self.runner, "text_accumulator", None))
        self.runner.emit_checkpoint(
            phase=RecursionCheckpointPhase.LLM_RESPONSE, iteration=cycle.iteration, ai_text=cycle.ai_text,
            response_metadata=cast(Message, cycle.ai_message).metadata if hasattr(cycle.ai_message, "metadata") else {},
        )
        self._mark_converged_terminal_reason()
        self.runner.final_output = self._compose_final_output(cycle.ai_text)
        cycle.should_break = True

    def _attach_max_iterations_final_synthesis_failure(
        self,
        cycle: IterationCycle,
        *,
        outcome: str,
        native_tool_activity_types: list[str] | None = None,
    ) -> None:
        metadata = getattr(cycle.ai_message, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        stream_error = {
            "error": "Maximum-iteration final synthesis did not produce a valid tools-free final answer.",
            "reason": RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED.value,
            "transition_reason": RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED.value,
            "synthesis_transition_reason": RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS.value,
            "outcome": outcome,
            "synthesis_attempt": cycle.max_iterations_final_synthesis_attempt,
            "max_iterations": getattr(self.runner, "max_iterations", None),
            "effective_max_iterations": getattr(self.runner, "effective_max_iterations", None),
            "tools_disabled": True,
            "tools_executed": False,
            "partial_output_preserved": False,
            "final_output_preserved": False,
            "execution_id": getattr(self.runner, "execution_id_str", None),
            "turn_id": self._resolve_runtime_turn_id(),
        }
        if native_tool_activity_types:
            stream_error["native_tool_activity_types"] = list(native_tool_activity_types)
        cleanup = clone_json_value(cycle.post_tool_provider_stream_recovery_cleanup)
        if cleanup:
            stream_error["rejected_output_cleanup"] = cleanup
            stream_error["rejected_output_cleanup_failed"] = not bool(cleanup.get("cleanup_succeeded"))
        metadata["stream_error"] = stream_error
        if cycle.ai_message is None:
            cycle.ai_message = Message.assistant("", metadata=metadata)
        else:
            cycle.ai_message.metadata = metadata

    def _max_synthesis_has_new_background_handoff(self, cycle: IterationCycle) -> bool:
        # A past background start (even still running) does not invalidate a
        # bounded answer. Task settlement remains owned by its lifecycle, not
        # this tools-free response validator. Only new synthesis activity is
        # forbidden; do not scan the cumulative runner tail as current activity.
        if self._tool_events_include_background_handoff(cycle.tool_events):
            return True
        trusted_rows = list(
            cycle.post_tool_provider_stream_recovery_trusted_canonical_turn_transcript or []
        ) if cycle.post_tool_provider_stream_recovery_snapshot_captured else []
        for row in self._cycle_canonical_turn_transcript(cycle):
            content = row.get("content")
            if self._canonical_row_role(row) != "tool" or not (
                self._message_tool_content_is_background_handoff(content)
                or self._message_tool_content_is_background_handoff(extract_text(content))
            ):
                continue
            # Require exact pre-call evidence, including occurrence identity and
            # payload. Consume matches so duplicate/new rows cannot borrow it.
            if not row.get("tool_call_id") or row not in trusted_rows:
                return True
            trusted_rows.remove(row)
        return False

    def _handle_max_iterations_final_synthesis_result(self, cycle: IterationCycle) -> None:
        outcome: str | None = None
        native_tool_activity_types: list[str] | None = None
        if cycle.tool_calls or self._message_generic_function_call_activity_observed(cycle):
            outcome = "tool_call_blocked"
        else:
            native_tool_activity_types = self._cycle_native_tool_activity_types(cycle)
            if native_tool_activity_types:
                outcome = "native_tool_activity_blocked"
            elif self._max_synthesis_has_new_background_handoff(cycle):
                outcome = "background_tool_handoff_blocked"
            elif self._cycle_stream_error(cycle) is not None:
                outcome = "provider_stream_error"
            elif not self._cycle_has_visible_assistant_content(cycle):
                outcome = "missing_final_output"

        if outcome is not None:
            self.post_tool_provider_stream_recovery.discard_rejected_output(
                cycle, text_accumulator=getattr(self.runner, "text_accumulator", None),
                segment_recorder=getattr(self.runner, "segment_recorder", None),
            )
            self._attach_max_iterations_final_synthesis_failure(
                cycle,
                outcome=outcome,
                native_tool_activity_types=native_tool_activity_types,
            )
            metadata = getattr(cycle.ai_message, "metadata", None)
            if not isinstance(metadata, dict):
                metadata = {}
            stream_error = metadata.get("stream_error")
            if not isinstance(stream_error, dict):
                stream_error = {}
                metadata["stream_error"] = stream_error
            metadata["processor_termination"] = self._build_processor_termination_payload(
                ProcessorTerminationClass.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED,
                details=clone_json_value(stream_error),
            )
            if cycle.ai_message is None:
                cycle.ai_message = Message.assistant(
                    _MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE,
                    metadata=metadata,
                )
                self.runner.messages.append(cycle.ai_message)
            else:
                cycle.ai_message.content = _MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE
                cycle.ai_message.metadata = metadata
                if not any(message is cycle.ai_message for message in self.runner.messages):
                    self.runner.messages.append(cycle.ai_message)
            cycle.ai_text = _MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE
            cycle.ai_text_parts[:] = [_MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE]
            update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
            if callable(update_message_count):
                update_message_count(len(self.runner.messages))
            self.runner.max_iterations_final_synthesis_status = "failed"
            self._set_terminal_reason(
                RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED.value,
                overwrite=True,
            )
            self.runner.recursion_state.fail(
                str(stream_error.get("error") or _MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE),
                {
                    "reason": RuntimeTransitionReason.MAX_ITERATIONS_FINAL_SYNTHESIS_FAILED.value,
                    "stream_error": clone_json_value(stream_error),
                },
            )
            self.runner.final_output = _MAX_ITERATIONS_FINAL_SYNTHESIS_FAILURE_MESSAGE
            cycle.should_break = True
            return

        message_metadata = getattr(cycle.ai_message, "metadata", None)
        if not isinstance(message_metadata, dict):
            message_metadata = {}
            cycle.ai_message.metadata = message_metadata
        message_metadata["max_iterations_final_synthesis"] = {
            "attempt": cycle.max_iterations_final_synthesis_attempt,
            "mode": "bounded_final_synthesis",
            "previous_response_id_disabled": True,
            "tools_disabled": True,
            "tool_side_effects_executed": False,
            "max_iterations": getattr(self.runner, "max_iterations", None),
            "effective_max_iterations": getattr(self.runner, "effective_max_iterations", None),
        }
        self.runner.emit_checkpoint(
            phase=RecursionCheckpointPhase.LLM_RESPONSE,
            iteration=cycle.iteration,
            ai_text=cycle.ai_text,
            response_metadata=message_metadata,
        )
        self.runner.max_iterations_final_synthesis_status = "succeeded"
        self._set_terminal_reason(RuntimeTransitionReason.MAX_ITERATIONS_REACHED.value, overwrite=True)
        self.runner.final_output = self._compose_final_output(cycle.ai_text)
        cycle.should_break = True

    def _is_post_tool_final_missing(self, cycle: IterationCycle) -> bool:
        if cycle.tool_calls:
            return False
        # An exhausted pipeline failure receipt is not an empty completion.
        # Ordinary continuation would reopen the same failed provider/compaction
        # request and overwrite its original error with post_tool_final_missing.
        # Explicit bounded provider-recovery candidates are handled separately.
        if (
            self._cycle_nonrecoverable_pipeline_termination(cycle) is not None
            or self._cycle_pipeline_provider_retry_exhausted(cycle)
            or self._cycle_nonretryable_transport_refusal(cycle)
        ):
            return False
        if not self._turn_has_resolved_tool_result_evidence(cycle):
            return False
        # A nonterminal provider response with renderable current-call output is not
        # an empty post-tool turn. It must fail closed with that partial output
        # preserved; routing it through ordinary continuation could duplicate text
        # or provider-side activity that the user has already observed.
        if (
            self._cycle_stream_error(cycle) is not None
            and self._cycle_has_renderable_stream_error_output(cycle)
        ):
            return False
        return not self._cycle_has_visible_assistant_content(cycle)

    def _cycle_is_persistent_reasoning_deadline_exceeded(self, cycle: IterationCycle) -> bool:
        metadata = getattr(cycle.ai_message, "metadata", None)
        return persistent_reasoning_continuation.metadata_is_deadline_exceeded_incomplete(metadata)

    def _schedule_persistent_reasoning_deadline_continuation(self, cycle: IterationCycle) -> bool:
        """Continue an unfinished turn after the persistent reasoning deadline expired.

        Budget defaults to unlimited (owner contract 2026-12-18): the persistent
        mode exists to carry a goal through. A configured positive integer caps
        it, ``false`` disables it. A provider that keeps returning deadline-expired
        responses with no visible text and no tool calls is stopped after
        ``DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS`` consecutive attempts so the
        unlimited default cannot spin forever on a broken response.
        """
        budget = persistent_reasoning_continuation.resolve_continuation_budget(
            getattr(self.runner, "processor_config", None)
        )
        attempts = int(getattr(self.runner, "persistent_reasoning_deadline_continuations", 0) or 0)
        if budget is not None and attempts >= budget:
            return False
        no_progress = int(
            getattr(self.runner, "persistent_reasoning_deadline_no_progress_continuations", 0) or 0
        )
        if no_progress >= persistent_reasoning_continuation.DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS:
            return False

        produced_output = bool(self._cycle_has_visible_assistant_content(cycle))
        attempt = attempts + 1
        self.runner.persistent_reasoning_deadline_continuations = attempt
        self.runner.persistent_reasoning_deadline_no_progress_continuations = (
            0 if produced_output else no_progress + 1
        )
        self.runner.messages.append(
            persistent_reasoning_continuation.build_continuation_message(attempt=attempt)
        )
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        cycle.should_continue = True
        logger.warning(
            "[Recursion] persistent_reasoning_deadline_continuation: attempt=%s budget=%s "
            "produced_output=%s execution_id=%s recursion_id=%s",
            attempt,
            "unlimited" if budget is None else budget,
            produced_output,
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
        )
        emit_execution_trace(
            "llm.persistent_reasoning_deadline_continuation",
            status="warning",
            action=RuntimeTransitionReason.PERSISTENT_REASONING_DEADLINE_CONTINUATION.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            attempt=attempt,
            budget=budget,
            produced_output=produced_output,
        )
        return True

    def _resolve_post_tool_final_continuation_retry_budget(self) -> int:
        processor_config = getattr(self.runner, "processor_config", None)
        if not isinstance(processor_config, dict):
            return _DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES
        for key in _POST_TOOL_FINAL_CONTINUATION_RETRY_CONFIG_KEYS:
            if key not in processor_config:
                continue
            raw_value = processor_config.get(key)
            if isinstance(raw_value, bool):
                return _DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES if raw_value else 0
            try:
                return min(max(int(raw_value), 0), _DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES)
            except (TypeError, ValueError):
                return _DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES
        return _DEFAULT_POST_TOOL_FINAL_CONTINUATION_RETRIES

    def _remove_empty_current_ai_message(self, cycle: IterationCycle) -> None:
        messages = getattr(self.runner, "messages", None)
        if not isinstance(messages, list) or cycle.ai_message is None:
            return
        if not messages or messages[-1] is not cycle.ai_message:
            return
        if self._cycle_has_visible_assistant_content(cycle) or getattr(cycle.ai_message, "tool_calls", None):
            return
        messages.pop()
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(messages))

    @staticmethod
    def _build_post_tool_final_continuation_message(*, attempt: int) -> Message:
        return Message(
            role="user",
            content=[
                {
                    "type": "text",
                    "text": f"{_POST_TOOL_FINAL_CONTINUATION_PROMPT} Continuation attempt: {attempt}.",
                }
            ],
            metadata={
                "kait_runtime_internal": True,
                "exclude_from_final_context": True,
                "exclude_from_canonical_turn_transcript": True,
                "exclude_from_compaction_original_user_prompt": True,
                "runtime_transition_reason": RuntimeTransitionReason.POST_TOOL_FINAL_CONTINUATION_RETRY.value,
                "runtime_internal_kind": "post_tool_final_continuation_retry",
                "continuation_attempt": attempt,
            },
        )

    def _schedule_post_tool_final_continuation_retry(self, cycle: IterationCycle) -> bool:
        max_attempts = self._resolve_post_tool_final_continuation_retry_budget()
        attempts = int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0)
        if attempts >= max_attempts:
            return False

        attempt = attempts + 1
        self.runner.post_tool_final_continuation_retries = attempt
        # Classify BEFORE mutating the turn: the retry drops the current assistant
        # message, after which the cause of this attempt is no longer recoverable.
        classified = self._record_post_tool_final_missing_cause(cycle, stage=f"retry_{attempt}")
        self._remove_empty_current_ai_message(cycle)
        continuation_message = self._build_post_tool_final_continuation_message(attempt=attempt)
        self.runner.messages.append(continuation_message)
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        cycle.should_continue = True
        logger.warning(
            "[Recursion] post_tool_final_continuation_retry: attempt=%s/%s cause=%s "
            "response_status=%s visible_text_len=%s execution_id=%s recursion_id=%s",
            attempt,
            max_attempts,
            classified["cause"],
            classified["evidence"].get("response_status"),
            classified["evidence"].get("visible_text_len"),
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
        )
        emit_execution_trace(
            "llm.post_tool_final_continuation_retry",
            status="warning",
            action=RuntimeTransitionReason.POST_TOOL_FINAL_CONTINUATION_RETRY.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            attempt=attempt,
            max_attempts=max_attempts,
            cause=classified["cause"],
            cause_evidence=classified["evidence"],
        )
        return True

    def _mark_post_tool_final_missing(self, cycle: IterationCycle) -> None:
        error_message = "Tool results were observed but no final assistant content was produced after tool execution."
        metadata = getattr(cycle.ai_message, "metadata", None) if cycle.ai_message is not None else None
        if not isinstance(metadata, dict):
            metadata = {}
        continuation_retry_count = int(getattr(self.runner, "post_tool_final_continuation_retries", 0) or 0)
        continuation_retry_budget = self._resolve_post_tool_final_continuation_retry_budget()
        classified = self._record_post_tool_final_missing_cause(cycle, stage="terminal")
        cause_history = getattr(self.runner, "post_tool_final_missing_cause_history", None)
        stream_error = {
            "error": error_message,
            "reason": RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value,
            "partial_output_preserved": False,
            "transition_reason": RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value,
            # The reason above says only that no answer was confirmable. These say why,
            # and across which attempts, so an incident is classifiable from the
            # terminal record alone instead of from re-read provider logs.
            "post_tool_final_missing_cause": classified["cause"],
            "post_tool_final_missing_evidence": clone_json_value(classified["evidence"]),
            "post_tool_final_missing_cause_history": clone_json_value(cause_history)
            if isinstance(cause_history, list)
            else [],
            "continuation_retry_count": continuation_retry_count,
            "continuation_retry_budget": continuation_retry_budget,
            "continuation_retry_exhausted": continuation_retry_count >= continuation_retry_budget,
            "execution_id": getattr(self.runner, "execution_id_str", None),
            "turn_id": self._resolve_runtime_turn_id(),
        }
        for key in (
            "openai_response_id",
            "response_status",
            "request_id",
            "retry_provenance",
            "provider_raw_error",
            "provider_raw_event",
            "status_code",
            "code",
            "param",
        ):
            value = metadata.get(key)
            if value is not None:
                stream_error[key] = clone_json_value(value)
        metadata["stream_error"] = stream_error
        metadata["processor_termination"] = self._build_processor_termination_payload(
            ProcessorTerminationClass.POST_TOOL_FINAL_MISSING,
            details=clone_json_value(stream_error),
        )
        if cycle.ai_message is None:
            cycle.ai_message = Message.assistant("", metadata=metadata)
            self.runner.messages.append(cycle.ai_message)
        else:
            cycle.ai_message.metadata = metadata
            if not any(message is cycle.ai_message for message in self.runner.messages):
                self.runner.messages.append(cycle.ai_message)
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        self._set_terminal_reason(RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value)
        self.runner.recursion_state.fail(
            error_message,
            {
                "reason": RuntimeTransitionReason.POST_TOOL_FINAL_MISSING.value,
                "cause": classified["cause"],
                "continuation_retry_count": stream_error["continuation_retry_count"],
            },
        )
        self.runner.final_output = ""
        cycle.should_break = True
        logger.error(
            "[Recursion] post_tool_final_missing: cause=%s response_status=%s visible_text_len=%s "
            "cause_history=%s execution_id=%s recursion_id=%s retry_count=%s",
            classified["cause"],
            classified["evidence"].get("response_status"),
            classified["evidence"].get("visible_text_len"),
            [entry.get("cause") for entry in stream_error["post_tool_final_missing_cause_history"]],
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            stream_error["continuation_retry_count"],
        )

    @staticmethod
    def _stamp_tool_event_occurrence(
        event_data: dict[str, Any],
        *,
        cycle: ToolEventOccurrenceCycle,
        tool_call_ordinal: int,
    ) -> None:
        """Bind one tool event to the existing projected-row occurrence family."""

        event_data["recursion_occurrence_group"] = cycle.group_id
        event_data["recursion_occurrence_index"] = tool_call_ordinal + 1

    async def _emit_pre_execution_events(self, cycle: IterationCycle) -> AsyncGenerator[str, None]:
        if cycle.tool_calls:
            self.runner.emit_checkpoint(
                phase=RecursionCheckpointPhase.TOOL_CALL_PRE,
                iteration=cycle.iteration,
                ai_text=cycle.ai_text,
                tool_calls=cycle.tool_calls,
            )

        from kait_os_main.tools.tool_registry import get_utcp_manual

        from .streaming import build_pre_execution_tool_event

        for tool_call_ordinal, tool_call in enumerate(cycle.tool_calls):
            # The intent row is durable evidence that this call reached dispatch, so
            # restart recovery can tell "started, outcome unknown" from "never ran".
            # It is journaled in both streaming and non-streaming runs; only the SSE
            # yield below is streaming-only.
            lookup_name = tool_call.get("original_name") or tool_call.get("name", "")
            manual = get_utcp_manual(lookup_name)
            tool_metadata = manual.get("metadata", {}) if manual else {}

            event = build_pre_execution_tool_event(
                tool_call=tool_call,
                processor_name=self.runner.processor.name,
                step=self.runner.step,
                recursion_id=self.runner.recursion_state.recursion_id,
                tool_metadata=tool_metadata,
            )
            self._attach_segment_context(event, iteration=cycle.iteration)
            event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
            self._stamp_tool_event_occurrence(
                event_data,
                cycle=cycle,
                tool_call_ordinal=tool_call_ordinal,
            )
            await _append_tool_barrier_checkpoint_if_possible(
                event_type=event.get("event"),
                event_data=event_data,
                step=self.runner.step,
                iteration=cycle.iteration,
                group_id=cycle.group_id,
                processor_name=str(getattr(self.runner.processor, "name", "") or ""),
                **self._build_tool_execution_identity_kwargs(),
            )
            if not self.runner.streaming_enabled:
                continue
            yield safe_json_dumps(event)
            logger.debug(
                "[RecursionMixin] Pre-emitted tool_call: %s (output_type=%s)",
                tool_call.get("name"),
                resolve_tool_output_type(
                    tool_metadata,
                    action=(tool_call.get("args") or {}).get("action")
                    if isinstance(tool_call.get("args"), dict)
                    else None,
                    fallback=DEFAULT_TOOL_OUTPUT_TYPE,
                ),
            )

    def _attach_segment_context(self, event: dict[str, Any], *, iteration: int | None = None) -> None:
        segment_recorder = self.runner.segment_recorder
        if not segment_recorder or not hasattr(segment_recorder, "segment_context"):
            return

        data = event.get("data")
        if not isinstance(data, dict):
            return

        # Per-turn ordering identity: mirror the recorder-owned `seq` and the
        # recursion round onto the typed SSE payload so the live stream and the
        # persisted history serializations sort identically without frontend
        # heuristics. Lookup-only — recording flow is untouched, so a segment
        # not yet recorded simply ships without seq (snapshot carries it later).
        tool_call_id = data.get("tool_call_id")
        segment_index = getattr(segment_recorder, "_tool_segment_index", None)
        if tool_call_id and isinstance(segment_index, dict):
            segment = None
            if iteration is not None:
                segment = segment_index.get(f"{tool_call_id}__iter{iteration}")
            if segment is None:
                segment = segment_index.get(tool_call_id)
            if isinstance(segment, dict):
                seq = segment.get("seq")
                if seq is not None and "seq" not in data:
                    data["seq"] = seq
        if iteration is not None and "round_index" not in data:
            data["round_index"] = iteration

        segment_context = segment_recorder.segment_context or {}
        group_id = segment_context.get("group_id")
        node_id = segment_context.get("node_id")
        if not group_id or not node_id:
            return
        data["group_id"] = group_id
        data["node_id"] = node_id

    async def _execute_tool_calls(self, cycle: IterationCycle) -> AsyncGenerator[str, None]:
        if not cycle.tool_calls:
            cycle.tool_events = []
            return

        consume_prestarted = getattr(self.runner.mixin, "consume_prestarted_streaming_tool_tasks", None)
        self._sync_runtime_identity_to_tool_context(iteration=cycle.iteration)
        self._sync_runtime_mounts_to_tool_context()
        self._sync_skill_snapshot_to_tool_context_from_pipeline_state()
        prestarted_tasks = (
            consume_prestarted(
                tool_calls=cycle.tool_calls,
                session_id_str=self.runner.session_id_str,
                step=self.runner.step,
                iteration=cycle.iteration,
                recursion_id=self.runner.recursion_state.recursion_id,
                execution_id=getattr(self.runner, "execution_id_str", None),
            )
            if callable(consume_prestarted)
            else {}
        )
        self._sync_runtime_identity_to_tool_context()
        self._sync_runtime_mounts_to_tool_context()
        self._sync_skill_snapshot_to_tool_context_from_pipeline_state()
        execution_task = asyncio.create_task(
            self.runner.mixin.tool_handler.execute_tool_calls(
                cycle.tool_calls,
                self.runner.processor,
                self.runner.processor_config,
                self.runner.step,
                cycle.iteration,
                self.runner.streaming_enabled,
                recursion_id=self.runner.recursion_state.recursion_id,
                prestarted_tasks=prestarted_tasks,
            )
        )

        try:
            while not execution_task.done():
                done, _pending = await asyncio.wait([execution_task], timeout=5.0)
                if execution_task in done:
                    break
                if self.runner.streaming_enabled:
                    yield safe_json_dumps({"event": EventType.HEARTBEAT.value, "data": {"timestamp": time.time()}})

            cycle.tool_events = await execution_task
        except (BrowserAuthWaitOffered, ParkWaitOffered):
            cycle.tool_events = []
        except BaseException:
            if not execution_task.done():
                execution_task.cancel()
            await asyncio.gather(execution_task, return_exceptions=True)
            raise
        auth_slot = browser_auth_offer_slot.get()
        offer = auth_slot.offer if auth_slot is not None else None
        if offer is not None:
            calls = cycle.provider_history_tool_calls or cycle.tool_calls
            if (
                len(calls) != 1 or calls[0].get("id") != offer.wait.tool_call_id
                or calls[0].get("name") != "browser"
                or not matches_browser_auth_tool_args(offer.wait, calls[0].get("args"))
                or offer.wait.recursion_id != self.runner.recursion_state.recursion_id
                or offer.wait.iteration != cycle.iteration or cycle.tool_events
            ):
                raise BrowserAuthVerificationRequired("browser auth offer did not suspend exactly one tool occurrence")
            transcript = _bounded_pre_wait_transcript(self._build_hitl_pre_wait_messages(cycle))
            require_browser_auth_transcript(offer.wait, transcript)
            auth_slot.offer = None
            raise BrowserAuthParkRequested(offer, transcript)
        park_slot = park_offer_slot.get()
        park_offer = park_slot.offer if park_slot is not None else None
        if park_offer is not None:
            # Kind-neutral: the kind owns the tool name and the occurrence match,
            # so any park kind suspends exactly the call it was admitted for.
            calls = cycle.provider_history_tool_calls or cycle.tool_calls
            park_kind = validate_park_wait(park_offer.wait)
            if (
                len(calls) != 1 or calls[0].get("id") != park_offer.wait.tool_call_id
                or calls[0].get("name") != park_kind.vocabulary.tool_name
                or not park_kind.matches_occurrence(park_offer.wait, calls[0].get("args"))
                or park_offer.wait.recursion_id != self.runner.recursion_state.recursion_id
                or park_offer.wait.iteration != cycle.iteration or cycle.tool_events
            ):
                raise ParkVerificationRequired("park offer did not suspend exactly one tool occurrence")
            park_transcript = _bounded_pre_wait_transcript(self._build_hitl_pre_wait_messages(cycle))
            park_kind.require_transcript(park_offer.wait, park_transcript)
            park_slot.offer = None
            raise ParkWaitRequested(park_offer, park_transcript)
        self.runner.emit_checkpoint(
            phase=RecursionCheckpointPhase.TOOL_CALL_POST,
            iteration=cycle.iteration,
            ai_text=cycle.ai_text,
            tool_calls=cycle.tool_calls,
            tool_events=cycle.tool_events,
        )
        segment_recorder = self.runner.segment_recorder
        logger.debug(
            "[RecursionMixin] tool_events count: %s, segment_recorder present: %s",
            len(cycle.tool_events or []),
            segment_recorder is not None,
        )
        if cycle.tool_events:
            logger.debug("[RecursionMixin] tool_events types: %s", [e.get("event") for e in cycle.tool_events])

    def _settle_tool_fold_batch_plan(self, cycle: IterationCycle) -> None:
        if cycle.provider_history_tool_calls is None or cycle.tool_fold_batch_settled:
            return
        virtual_events = finalized_tool_fold_batch.materialize_virtual_result_events(
            calls=cycle.provider_history_tool_calls or cycle.tool_calls,
            entries=cycle.tool_fold_virtual_result_events,
        )
        cycle.tool_events = finalized_tool_fold_batch.merge_events_by_original_ordinal(
            actual_events=list(cycle.tool_events or []),
            virtual_events=virtual_events,
            calls=cycle.provider_history_tool_calls or cycle.tool_calls,
        )
        self._commit_tool_fold_activation_state(cycle)
        cycle.tool_fold_batch_settled = True

    def _build_hitl_pre_wait_messages(self, cycle: IterationCycle) -> list[Any]:
        return self.hitl_iteration_adapter.build_pre_wait_messages(cycle)

    @staticmethod
    def _hitl_event_tool_call_id(event: dict[str, Any]) -> str:
        return hitl_event_tool_call_id(event)

    def _validate_hitl_closing_events(
        self,
        selected_hitl_event: dict[str, Any],
        closing_events: list[dict[str, Any]],
    ) -> None:
        self.hitl_iteration_adapter.validate_closing_events(
            selected_hitl_event,
            closing_events,
        )

    @staticmethod
    def _replace_hitl_occurrence(
        settled_events: list[dict[str, Any]],
        selected_hitl_event: dict[str, Any],
        closing_events: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return replace_hitl_occurrence(
            settled_events,
            selected_hitl_event,
            closing_events,
        )

    async def _process_hitl_events(self, cycle: IterationCycle) -> AsyncGenerator[Any, None]:
        async for event in self.hitl_iteration_adapter.process_hitl_events(cycle):
            yield event

    async def _checkpoint_question_result_before_claim_acknowledgement(
        self,
        cycle: IterationCycle,
        question_event: dict[str, Any],
        tool_events: list[dict[str, Any]],
    ) -> None:
        await self.hitl_iteration_adapter.checkpoint_question_result_before_claim_acknowledgement(
            cycle,
            question_event,
            tool_events,
        )

    @staticmethod
    def _build_hitl_terminal_tool_result_event(
        hitl_result: HitlProcessResult,
        cycle: IterationCycle,
    ) -> dict[str, Any]:
        return build_hitl_terminal_tool_result_event(hitl_result, cycle)

    def _input_injection_identity(self) -> RecursionExecutionIdentity:
        return {
            "execution_id": getattr(self.runner, "execution_id_str", None),
            "session_id": getattr(self.runner, "session_id_str", None),
            "ai_instance_id": getattr(self.runner, "ai_instance_id_str", None),
            "user_id": getattr(self.runner, "user_id_str", None),
            "turn_id": self._resolve_runtime_turn_id(),
        }

    def _resolve_runtime_turn_id(self) -> str | None:
        explicit_turn_id = str(getattr(self.runner, "turn_id_str", "") or "").strip()
        if explicit_turn_id:
            return explicit_turn_id
        runner_mixin = getattr(self.runner, "mixin", None)
        return str(getattr(runner_mixin, "_current_turn_id", "") or "").strip() or None

    @staticmethod
    def _assistant_text_piece_id(cycle: IterationCycle) -> str:
        return f"{cycle.group_id}:piece"

    async def _append_assistant_text_piece_fact(self, cycle: IterationCycle) -> None:
        """Journal the closed assistant text piece that precedes a tool-call batch.

        Live tokens are never journaled (SSOT: two ordering planes). The piece
        boundary is a semantic checkpoint, so one small identity-keyed row per
        tool-calling iteration lets `LiveTurnReentryReadModel` fold the ordered
        lane as `[text, tool, text, tool, ...]` instead of losing or regrouping
        the intermediate commentary on refresh/re-entry. Failure never breaks
        the turn: the fact is recovery evidence, not execution truth.
        """
        if cycle.suppress_cognitive_segment_persistence or not cycle.tool_calls:
            return
        piece_text = extract_text(cycle.ai_text).strip()
        if not piece_text:
            return
        identity = self._build_tool_execution_identity_kwargs()
        execution_id = identity.get("execution_id")
        if not execution_id:
            return
        piece_id = self._assistant_text_piece_id(cycle)
        tool_call_ids = [
            str(call.get("id") or call.get("tool_call_id") or "").strip()
            for call in (cycle.tool_calls or [])
            if isinstance(call, dict)
        ]
        content_digest = sha256(piece_text.encode("utf-8", errors="ignore")).hexdigest()[:16]
        try:
            await append_execution_journal_event_isolated(
                execution_id=execution_id,
                event_type=JOURNAL_EVENT_TYPE_ASSISTANT_TEXT_PIECE,
                data={
                    "piece_id": piece_id,
                    "round_index": int(cycle.iteration),
                    "group_id": cycle.group_id,
                    "content": piece_text,
                    "tool_call_ids": [call_id for call_id in tool_call_ids if call_id],
                },
                session_id=identity.get("session_id"),
                ai_instance_id=identity.get("ai_instance_id"),
                user_id=identity.get("user_id"),
                turn_id=identity.get("turn_id"),
                source="recursion_assistant_text_piece",
                idempotency_key=":".join(
                    ["assistant_text_piece", execution_id, piece_id, content_digest]
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[Recursion] Skipping assistant text piece journal fact (execution=%s, piece=%s): %s",
                mask_identifier(execution_id),
                piece_id,
                exc,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )

    def _build_tool_execution_identity_kwargs(self) -> dict[str, str | None]:
        runner = self.runner
        turn_id = self._resolve_runtime_turn_id()
        return {
            "execution_id": str(getattr(runner, "execution_id_str", "") or "").strip() or None,
            "session_id": str(getattr(runner, "session_id_str", "") or "").strip() or None,
            "ai_instance_id": str(getattr(runner, "ai_instance_id_str", "") or "").strip() or None,
            "user_id": str(getattr(runner, "user_id_str", "") or "").strip() or None,
            "turn_id": turn_id or None,
        }

    @staticmethod
    def _stamp_terminal_tool_event_occurrences(cycle: ToolEventOccurrenceCycle) -> None:
        pending_ordinals_by_id: dict[str, list[int]] = {}
        pending_ordinals_by_name: dict[str, list[int]] = {}
        for ordinal, tool_call in enumerate(cycle.tool_calls or []):
            if not isinstance(tool_call, dict):
                continue
            call_id = str(
                tool_call.get("id")
                or tool_call.get("tool_call_id")
                or tool_call.get("tool_use_id")
                or ""
            ).strip()
            tool_name = str(tool_call.get("name") or tool_call.get("tool_name") or "").strip()
            if call_id:
                pending_ordinals_by_id.setdefault(call_id, []).append(ordinal)
            if tool_name:
                pending_ordinals_by_name.setdefault(tool_name, []).append(ordinal)

        consumed_ordinals: set[int] = set()

        def _take_unconsumed(ordinals: list[int] | None) -> int | None:
            while ordinals and ordinals[0] in consumed_ordinals:
                ordinals.pop(0)
            if not ordinals:
                return None
            ordinal = ordinals.pop(0)
            consumed_ordinals.add(ordinal)
            return ordinal

        for event in cycle.tool_events or []:
            data = event.get("data") if isinstance(event, dict) else None
            if not isinstance(data, dict):
                continue
            call_id = str(
                data.get("tool_call_id") or data.get("tool_use_id") or data.get("id") or ""
            ).strip()
            tool_name = str(data.get("tool_name") or data.get("name") or "").strip()
            ordinal = (
                _take_unconsumed(pending_ordinals_by_id.get(call_id))
                if call_id
                else _take_unconsumed(pending_ordinals_by_name.get(tool_name))
                if tool_name
                else None
            )
            if ordinal is None:
                continue
            RecursionIterationExecutor._stamp_tool_event_occurrence(
                data,
                cycle=cycle,
                tool_call_ordinal=ordinal,
            )

    def _tool_barrier_semantic_work_observation(
        self, cycle: IterationCycle, *, settled_events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Freeze server proof at the first barrier, including ASK's pre-ACK write.

        Later native activity cannot rewrite an immutable occurrence. Virtual
        activation packets are events, not additions to the executable manifest.
        Never obtain proof from tool data, including on a redelivered ASK result.
        """
        snapshot = getattr(cycle, "semantic_work_barrier_snapshot", None)
        if snapshot is not None:
            if snapshot["calls"] != cycle.tool_calls or snapshot["group_id"] != cycle.group_id:
                raise RuntimeError("tool barrier semantic observation manifest changed")
            return clone_json_value(snapshot["observation"])
        if self.semantic_work_budget is None:
            return None
        observation = self.semantic_work_budget.build_settled_observation(
            calls=cycle.tool_calls,
            events=cycle.tool_events if settled_events is None else settled_events,
            group_id=cycle.group_id,
            native_activity=bool(self._cycle_native_tool_activity_types(cycle)),
        )
        cycle.semantic_work_barrier_snapshot = {
            "calls": clone_json_value(cycle.tool_calls), "group_id": cycle.group_id,
            "observation": clone_json_value(observation),
        }
        return clone_json_value(observation)

    async def _append_tool_fold_virtual_result_intents(self, cycle: IterationCycle) -> None:
        """Journal the call identity of every finalized call that only got a result.

        A finalized call can be refused after the batch was built (stale
        authority, missing activation, invalid envelope), and a refusal also
        aborts its unstarted siblings. Their results are still journaled, but the
        calls never reach _emit_pre_execution_events because the executable
        manifest no longer contains them. The journal then held a result with no
        call, so tail projection refused the occurrence as
        ``partial_tool_result_without_tail_call`` and restart recovery turned
        that refusal into a HOLD - even though canonical history had recorded the
        complete pair. Write the intent through the existing tool_call barrier
        path, before the results, so the journal occurrence stays complete and
        ordered. No new event type or schema: this is the same row the executed
        path already writes.
        """

        entries = cycle.tool_fold_virtual_result_events
        calls = cycle.provider_history_tool_calls
        if not entries or not isinstance(calls, list) or not calls:
            return
        # An executable call already got its intent from _emit_pre_execution_events.
        # Every other finalized call - a refused fold, an unactivated fold, or a
        # sibling aborted by that refusal - reaches the journal only as a result.
        executable_ordinals = {
            ordinal
            for ordinal in (cycle.tool_fold_executable_ordinals or [])
            if isinstance(ordinal, int) and not isinstance(ordinal, bool)
        }
        # Mirror exactly what _stamp_terminal_tool_event_occurrences will assign.
        # The rejection path stamps against provider history, so its ordinals are
        # the provider ordinals. The ordinary path stamps against the executable
        # manifest, which contains none of these calls, so neither their results
        # nor their intents carry an index there; inventing one would make the
        # intent disagree with its own result row.
        stamps_provider_ordinals = cycle.tool_fold_authority_rejection is not None
        for ordinal, call in enumerate(calls):
            if ordinal in executable_ordinals:
                continue
            call_id = tool_call_id(call)
            if not call_id:
                continue
            event_data: dict[str, Any] = {
                "tool_call_id": call_id,
                # Mirror the result row exactly: tail projection rejects an
                # intent whose name or arguments differ from its result.
                "tool_name": tool_call_name(call) or "unknown",
                "tool_args": clone_json_value(tool_call_arguments(call)),
                "recursion_occurrence_group": cycle.group_id,
            }
            if stamps_provider_ordinals:
                event_data["recursion_occurrence_index"] = ordinal + 1
            await _append_tool_barrier_checkpoint_if_possible(
                event_type="tool_call",
                event_data=event_data,
                step=self.runner.step,
                iteration=cycle.iteration,
                group_id=cycle.group_id,
                processor_name=str(getattr(self.runner.processor, "name", "") or ""),
                **self._build_tool_execution_identity_kwargs(),
            )

    async def _process_tool_events(
        self, cycle: IterationCycle, *, require_durable: bool = False,
    ) -> AsyncGenerator[str, None]:
        self._ensure_cycle_assistant_occurrence_group(cycle)
        await self._append_tool_fold_virtual_result_intents(cycle)
        self._stamp_terminal_tool_event_occurrences(cycle)
        semantic_work_observation = self._tool_barrier_semantic_work_observation(cycle)
        provider = self.runner.processor_config.get("provider", "openai")
        async for event_json in process_tool_execution_events(
            tool_events=cycle.tool_events,
            recursion_state=self.runner.recursion_state,
            processor=self.runner.processor,
            step=self.runner.step,
            iteration=cycle.iteration,
            current_group_id=cycle.group_id,
            streaming_enabled=self.runner.streaming_enabled,
            segment_recorder=self.runner.segment_recorder,
            tool_logs=self.runner.tool_logs,
            messages=self.runner.messages,
            provider=provider,
            original_tool_calls=(
                cycle.provider_history_tool_calls
                if isinstance(cycle.provider_history_tool_calls, list)
                else cycle.tool_calls
            ),
            pipeline_state=getattr(self.runner, "pipeline_state", None),
            semantic_work_observation=semantic_work_observation,
            require_durable=require_durable,
            **self._build_tool_execution_identity_kwargs(),
        ):
            yield event_json

    def _trip_repeated_non_retryable_tool_failure_circuit(
        self,
        cycle: IterationCycle,
        *,
        candidate: dict[str, Any],
        count: int,
        threshold: int = _NON_RETRYABLE_TOOL_FAILURE_CIRCUIT_THRESHOLD,
    ) -> None:
        reason = RuntimeTransitionReason.REPEATED_NON_RETRYABLE_TOOL_FAILURE.value
        visible_output = tool_failure_evidence._build_repeated_non_retryable_failure_visible_output(
            tool_name=candidate["tool_name"],
            error_code=candidate.get("error_code"),
            error_message=candidate.get("error_message"),
            count=count,
            hint=candidate.get("hint"),
        )
        stream_error = {
            "error": visible_output,
            "reason": reason,
            "transition_reason": reason,
            "partial_output_preserved": False,
            "tool_name": candidate["tool_name"],
            "error_code": candidate.get("error_code"),
            "failure_count": count,
            "circuit_threshold": threshold,
            "execution_id": getattr(self.runner, "execution_id_str", None),
        }
        terminal_metadata = {"stream_error": stream_error}
        stamp_next_recursion_occurrence_index(
            self.runner.messages,
            terminal_metadata,
            cycle.group_id,
        )
        terminal_message = Message.assistant(
            visible_output,
            metadata=terminal_metadata,
        )
        self.runner.messages.append(terminal_message)
        update_message_count = getattr(self.runner.recursion_state, "update_message_count", None)
        if callable(update_message_count):
            update_message_count(len(self.runner.messages))
        self._set_terminal_reason(reason)
        self.runner.recursion_state.fail(
            visible_output,
            {
                "reason": reason,
                "tool_name": candidate["tool_name"],
                "error_code": candidate.get("error_code"),
                "failure_count": count,
                "failure_signature": candidate["signature"],
            },
        )
        self.runner.final_output = visible_output
        cycle.should_break = True
        logger.error(
            "[Recursion] repeated non-retryable tool failure circuit opened: tool=%s error_code=%s count=%s execution_id=%s recursion_id=%s",
            candidate["tool_name"],
            candidate.get("error_code"),
            count,
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
        )

    def _apply_repeated_non_retryable_tool_failure_circuit(self, cycle: IterationCycle) -> bool:
        candidates = [
            candidate
            for event in cycle.tool_events or []
            if (candidate := tool_failure_evidence._build_non_retryable_failure_candidate(event)) is not None
        ]
        if len(candidates) != 1:
            reset_streak = getattr(self.runner.recursion_state, "reset_non_retryable_failure_streak", None)
            if callable(reset_streak):
                reset_streak()
            return False

        candidate = candidates[0]
        note_failure = getattr(self.runner.recursion_state, "note_non_retryable_failure", None)
        if not callable(note_failure):
            return False
        count = note_failure(
            signature=candidate["signature"],
            tool_name=candidate["tool_name"],
            error_code=candidate.get("error_code"),
            error_message=candidate.get("error_message"),
        )
        threshold = (
            _CORRECTABLE_TOOL_FAILURE_CIRCUIT_THRESHOLD
            if candidate.get("correctable")
            else _NON_RETRYABLE_TOOL_FAILURE_CIRCUIT_THRESHOLD
        )
        if count < threshold:
            return False
        self._trip_repeated_non_retryable_tool_failure_circuit(
            cycle,
            candidate=candidate,
            count=count,
            threshold=threshold,
        )
        return True

    @staticmethod
    def _resolve_tool_batch_worker_wait_trusted_ack_evidence(
        cycle: IterationCycle,
    ) -> dict[str, Any] | None:
        if cycle.raw_provider_tool_call_ids_complete_and_unique is not True:
            return None

        canonical_tool_calls: list[dict[str, Any]] = []
        provider_call_ids: set[str] = set()
        for tool_call in cycle.tool_calls or []:
            if not isinstance(tool_call, dict):
                return None
            tool_call_id = str(
                tool_call.get("id")
                or tool_call.get("tool_call_id")
                or tool_call.get("tool_use_id")
                or ""
            ).strip()
            if not tool_call_id or tool_call_id in provider_call_ids:
                return None
            provider_call_ids.add(tool_call_id)
            canonical_tool_calls.append(
                {
                    "id": tool_call_id,
                    "type": "function",
                    "function": {
                        "name": tool_call.get("original_name") or tool_call.get("name"),
                        "arguments": (
                            tool_call.get("args")
                            if "args" in tool_call
                            else tool_call.get("tool_args")
                        ),
                    },
                }
            )

        if not canonical_tool_calls:
            return None

        settled_event_data_by_id: dict[str, dict[str, Any]] = {}
        for event in cycle.tool_events or []:
            if not isinstance(event, dict):
                return None
            event_type = event.get("event")
            if event_type not in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}:
                continue
            event_data = event.get("data")
            if not isinstance(event_data, dict):
                return None
            tool_call_id = str(
                event_data.get("tool_call_id")
                or event_data.get("tool_use_id")
                or ""
            ).strip()
            if (
                not tool_call_id
                or tool_call_id not in provider_call_ids
                or tool_call_id in settled_event_data_by_id
                or event_type != TOOL_EVENT_RESULT
                or event_data.get("is_error") is True
            ):
                return None
            settled_event_data_by_id[tool_call_id] = event_data

        if set(settled_event_data_by_id) != provider_call_ids:
            return None

        canonical_tool_rows = [
            {
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "name": settled_event_data_by_id[tool_call["id"]].get("tool_name"),
                "content": settled_event_data_by_id[tool_call["id"]].get("result"),
            }
            for tool_call in canonical_tool_calls
        ]
        canonical_batch_transcript = [
            {"role": "assistant", "tool_calls": canonical_tool_calls},
            *canonical_tool_rows,
        ]
        return build_worker_wait_trusted_ack_evidence(canonical_batch_transcript)

    @staticmethod
    def _tool_batch_requests_wake_backed_parent_yield(cycle: IterationCycle) -> bool:
        return (
            RecursionIterationExecutor._resolve_tool_batch_worker_wait_trusted_ack_evidence(cycle)
            is not None
        )

    def _apply_wake_backed_parent_yield_after_tool_batch(self, cycle: IterationCycle) -> bool:
        trusted_ack_evidence = self._resolve_tool_batch_worker_wait_trusted_ack_evidence(cycle)
        if trusted_ack_evidence is None:
            return False
        self._set_terminal_reason(RuntimeTransitionReason.YIELD_WAITING_FOR_WORKER.value)
        self.runner.recursion_state.worker_wait_trusted_ack_evidence = clone_json_value(
            trusted_ack_evidence
        )
        self.runner.final_output = ""
        cycle.should_continue = False
        cycle.should_break = True
        logger.info(
            "[Recursion] Parent yielded after completed tool batch until registered worker continuation: "
            "execution_id=%s recursion_id=%s iteration=%s tool_event_count=%s",
            getattr(self.runner, "execution_id_str", None),
            getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            cycle.iteration,
            len(cycle.tool_events or []),
        )
        emit_execution_trace(
            "recursion.parent_yielded_for_worker",
            status="waiting",
            action=RuntimeTransitionReason.YIELD_WAITING_FOR_WORKER.value,
            execution_id=getattr(self.runner, "execution_id_str", None),
            recursion_id=getattr(getattr(self.runner, "recursion_state", None), "recursion_id", None),
            iteration=cycle.iteration,
            tool_event_count=len(cycle.tool_events or []),
        )
        return True

    async def _prepare_semantic_work_budget(self):
        # The caller reads self.semantic_work_budget unconditionally, and this method
        # returns early for non-durable recursion. Do not rely on __init__ having run:
        # harnesses and resumed objects may reach here without it.
        if not hasattr(self, 'semantic_work_budget'):
            self.semantic_work_budget = None
        execution_id = str(getattr(self.runner, 'execution_id_str', '') or '').strip()
        try:
            UUID(execution_id)
        except (ValueError, TypeError):
            return  # non-durable/synthetic recursion retains the local P1 guard
        if self.semantic_work_budget is None:
            from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
            from kait_os_main.services.execution.semantic_work_budget import DurableSemanticWorkBudget
            uow = getattr(getattr(self.runner, 'mixin', None), 'unit_of_work', None)
            if uow is None:
                uow = getattr(getattr(self.runner, 'processor', None), 'unit_of_work', None)
            self.semantic_work_budget = DurableSemanticWorkBudget(
                unit_of_work=uow or SQLAlchemyOrchestrationUnitOfWork(),
                execution_id=execution_id,
                user_id=getattr(self.runner, 'user_id_str', None),
                session_id=getattr(self.runner, 'session_id_str', None),
                ai_instance_id=getattr(self.runner, 'ai_instance_id_str', None))
        await self.semantic_work_budget.load()
        if await self.semantic_work_budget.refresh_owner_input():
            if self._semantic_review_prompt in self.runner.messages:
                self.runner.messages.remove(self._semantic_review_prompt)
            self._semantic_review_prompt = None
        review = self.semantic_work_budget.pending_review
        if review is not None and self._semantic_review_prompt not in self.runner.messages:
            self._append_semantic_review_prompt(review)

    def _append_semantic_review_prompt(self, review):
        prompt = Message.user(review.message, metadata={
            'kait_runtime_internal': True,
            'exclude_from_final_context': True,
            'exclude_from_canonical_turn_transcript': True,
            'exclude_from_compaction_original_user_prompt': True,
            'runtime_internal_kind': 'semantic_evidence_review',
            'runtime_transition_reason': RuntimeTransitionReason.SEMANTIC_EVIDENCE_REVIEW.value,
        })
        self.runner.messages.append(prompt)
        self._semantic_review_prompt = prompt

    async def _apply_durable_semantic_work_containment(self, cycle):
        if self.semantic_work_budget is None:
            return self._apply_semantic_work_containment(cycle)
        if await self.semantic_work_budget.refresh_owner_input():
            return None  # the just-settled batch belongs to the predecessor Owner work
        review = await self.semantic_work_budget.observe(
            calls=cycle.tool_calls, events=cycle.tool_events,
            occurrence={'group': cycle.group_id, 'iteration': cycle.iteration},
            native_activity=bool(self._cycle_native_tool_activity_types(cycle)))
        return self._materialize_semantic_work_review(cycle, review)

    def _apply_semantic_work_containment(self, cycle: IterationCycle):
        # Run only after all effects, exact results, actor admission and worker-yield
        # decisions settle. Never cancel/replay a possibly prestarted tool.
        boundary = next((m for m in reversed(self.runner.messages)
            if getattr(m, "role", None) == "user"
            and not (getattr(m, "metadata", None) or {}).get("kait_runtime_internal")), None)
        review = self.semantic_work_containment.observe_settled_batch(
            calls=cycle.tool_calls, events=cycle.tool_events, boundary=boundary,
            native_activity=bool(self._cycle_native_tool_activity_types(cycle)),
        )
        return self._materialize_semantic_work_review(cycle, review)

    def _materialize_semantic_work_review(self, cycle, review):
        if review is None:
            return None
        if not review.stop:
            self._append_semantic_review_prompt(review)
            cycle.should_continue = True
        else:
            reason = RuntimeTransitionReason.SEMANTIC_EVIDENCE_REVIEW_EXHAUSTED.value
            stream_error = {
                "reason": reason, "transition_reason": reason, "error": review.message,
                "outcome_evidence": "unknown", "source_integrity": "unknown",
                "maintenance_kind": review.family.kind,
                "maintenance_signature_sha256": review.family.digest,
                "partial_output_preserved": True,
            }
            metadata = {"stream_error": stream_error}
            stamp_next_recursion_occurrence_index(self.runner.messages, metadata, cycle.group_id)
            self.runner.messages.append(Message.assistant(review.message, metadata=metadata))
            self._set_terminal_reason(reason)
            self.runner.recursion_state.fail(review.message, stream_error)
            self.runner.final_output = review.message
            cycle.should_break = True
        self.runner.recursion_state.update_message_count(len(self.runner.messages))
        self._log_monitoring_summary("semantic_evidence_review_exhausted" if review.stop else "semantic_evidence_review")
        return review

    async def _finalize_iteration(self, cycle: IterationCycle) -> AsyncGenerator[str, None]:
        async for event in self._intercept_pending_input_injection(cycle):
            yield event
        if cycle.should_break:
            return

        if self.runner.recursion_state.status in (RecursionStatus.COMPLETED, RecursionStatus.FAILED):
            cycle.should_break = True
            return

        if not cycle.suppress_cognitive_segment_persistence:
            self._update_ai_message_segments(
                cycle.ai_message,
                segment_start_index=cycle.segment_start_index,
            )


        # The model may explicitly declare that its answer depends on a notify
        # delegation. Apply that choice only after every call in the current batch
        # has completed, and only when the successful ACK proves a continuation
        # will resume the Parent. This ends the current execution without issuing
        # another provider generation; worker_fact/cohort synthesis remains the
        # durable re-entry owner.
        if self._resolve_tool_batch_worker_wait_trusted_ack_evidence(cycle) is not None:
            from .sanitization import validate_model_visible_tool_turns

            validate_model_visible_tool_turns(
                list(self.runner.messages),
                boundary="before_terminal_parent_yield",
            )
            if not self._apply_wake_backed_parent_yield_after_tool_batch(cycle):
                raise RuntimeError("worker wait evidence changed during terminal admission")
            return

        tool_result_events = [event for event in cycle.tool_events if event.get("event") == TOOL_EVENT_RESULT]
        all_break_recursion = tool_result_events and all(
            event.get("data", {}).get("break_recursion", False) for event in tool_result_events
        )
        if all_break_recursion:
            logger.warning(
                "[RecursionMixin] All tools requested break_recursion=true before a post-tool assistant final answer; failing closed"
            )
            self._mark_post_tool_final_missing(cycle)
            return

        review = await self._apply_durable_semantic_work_containment(cycle)
        if review is not None:
            if self.runner.streaming_enabled and not review.stop:
                yield safe_json_dumps({"event": "recursion_warning", "data": {
                    "reason": RuntimeTransitionReason.SEMANTIC_EVIDENCE_REVIEW.value,
                    "outcome_evidence": "unknown", "source_integrity": "unknown",
                    "message": review.message,
                }})
            if cycle.should_break:
                return

        # 다음 iteration이 이어서 텍스트를 스트리밍하는 모든 경계(도구 호출,
        # pause_turn/post-tool 연속)에서 조각 경계를 알린다. 최종 저장 경로는
        # 세그먼트 분할과 "\n\n" join으로 조각을 다시 나누므로, 라이브 스트림에도
        # 같은 경계 신호가 없으면 프론트 마크다운이 이어붙어 렌더링이 붕괴한다.
        # 각 방출은 고유 `id`를 실어야 한다: id 없는 상수 payload는 단일
        # legacy_<sha1> 정체성으로 해싱되어, 클라이언트의 세션 단위 이벤트 dedup이
        # 세션의 첫 new_paragraph 이후를 replay로 간주해 전부 드롭한다(멀티조각 턴
        # 라이브 마크다운 붕괴). 고유 id는 sha1 스탬핑을 건너뛰고 개별 dedup되게 한다.
        if self.runner.streaming_enabled and (
            cycle.tool_calls or cycle.provider_history_tool_calls or cycle.should_continue
        ):
            yield safe_json_dumps({"event": "new_paragraph", "data": {}, "id": f"np_{uuid4().hex}"})

        self.runner.recursion_state.update_message_count(len(self.runner.messages))
        self._log_monitoring_summary("iteration_completed")
        logger.debug(
            "[Recursion] End iteration %s: messages=%s, tool_calls=%s",
            self.runner.recursion_state.current_iteration,
            len(self.runner.messages),
            len(cycle.tool_calls or []),
        )

        if not self.runner.processor_config.get("enable_tool_recursion", True):
            if cycle.tool_calls or cycle.tool_events:
                from .sanitization import validate_model_visible_tool_turns

                validate_model_visible_tool_turns(
                    list(self.runner.messages),
                    boundary="before_recursion_disabled_terminalization",
                )
            logger.info("[Recursion] Recursion disabled by config. Ending loop.")
            cycle.should_break = True

    @staticmethod
    def _is_completed_tool_event(event: dict[str, Any]) -> bool:
        event_type = event.get("event")
        return event_type in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR}


    @staticmethod
    def _is_pending_question_interrupt(event: dict[str, Any]) -> bool:
        if not isinstance(event, dict) or event.get("event") != TOOL_EVENT_HITL_INTERRUPT:
            return False
        event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
        questions = event_data.get("questions")
        return (
            str(event_data.get("interrupt_type") or "").strip().lower() == "question"
            and isinstance(questions, (list, tuple))
            and bool(questions)
        )

    @classmethod
    def _has_pending_question_interrupt(cls, cycle: IterationCycle) -> bool:
        return any(cls._is_pending_question_interrupt(event) for event in cycle.tool_events or [])


    @staticmethod
    def _build_processor_termination_payload(
        termination_class: ProcessorTerminationClass,
        *,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return build_processor_termination_payload(
            termination_class,
            details=clone_json_value(details or {}),
        )


    async def _close_tool_phase_before_input_injection(
        self,
        cycle: IterationCycle,
        *,
        steering_preview: str,
    ) -> AsyncGenerator[str, None]:
        self._settle_tool_fold_batch_plan(cycle)
        finalizing_events = prepare_tool_phase_before_input_injection(
            cycle, messages=self.runner.messages, steering_preview=steering_preview,
        )
        if not finalizing_events:
            return
        self._ensure_cycle_assistant_occurrence_group(cycle)
        provider = self.runner.processor_config.get("provider", "openai")
        async for event in process_tool_execution_events(
            tool_events=finalizing_events,
            recursion_state=self.runner.recursion_state,
            processor=self.runner.processor,
            step=self.runner.step,
            iteration=cycle.iteration,
            current_group_id=cycle.group_id,
            streaming_enabled=self.runner.streaming_enabled,
            segment_recorder=self.runner.segment_recorder,
            tool_logs=self.runner.tool_logs,
            messages=self.runner.messages,
            provider=provider,
            original_tool_calls=(
                cycle.provider_history_tool_calls
                if isinstance(cycle.provider_history_tool_calls, list)
                else cycle.tool_calls
            ),
            pipeline_state=getattr(self.runner, "pipeline_state", None),
            **self._build_tool_execution_identity_kwargs(),
        ):
            yield event
        cycle.tool_events = []
        cycle.tool_calls = []
        cycle.provider_history_tool_calls = []


    def _mark_assistant_durable_boundary_reset_requested(self) -> None:
        reset_current_turn_messages = getattr(
            getattr(self.runner, "get_ai_response", None),
            "_reset_current_turn_messages",
            None,
        )
        if callable(reset_current_turn_messages):
            reset_current_turn_messages()
        self._request_assistant_boundary_rotation()

    def _request_assistant_boundary_rotation(self) -> None:
        pipeline_state = getattr(self.runner, "pipeline_state", None)
        if not isinstance(pipeline_state, dict):
            return
        pipeline_state[ASSISTANT_DURABLE_BOUNDARY_RESET_REQUIRED] = True


    async def _intercept_pending_input_injection(self, cycle: IterationCycle) -> AsyncGenerator[str, None]:

        if self._has_pending_question_interrupt(cycle):
            logger.debug(
                "[Recursion] Deferring pending input injection while a question interrupt owns the continuation boundary"
            )
            return
        async for event in self.input_injection_coordinator.intercept_pending_input_injection(
            cycle,
            identity=self._input_injection_identity(),
            initial_msg_count=int(getattr(self.runner, "initial_msg_count", 0) or 0),
            streaming_enabled=self.runner.streaming_enabled,
            close_tool_phase=self._close_tool_phase_before_input_injection,
        ):
            yield event

    def _set_terminal_reason(self, reason: str, *, overwrite: bool = True) -> None:
        self.runner.recursion_state.set_terminal_reason(reason, overwrite=overwrite)

    def _mark_converged_terminal_reason(self) -> None:
        """Record final convergence without erasing unrelated terminal causes.

        A rejected inline HITL request is first exposed to the model as a
        non-retryable tool result.  Once the provider returns a valid final
        answer, that intermediate decision no longer describes why the loop
        terminated; convergence does.  Other pre-existing reasons remain
        fail-closed and are intentionally preserved.
        """

        prior_reason = getattr(self.runner.recursion_state, "terminal_reason", None)
        self._set_terminal_reason(
            RuntimeTransitionReason.CONVERGED.value,
            overwrite=prior_reason == EventType.HITL_REJECTED.value,
        )

    def _set_waiting_input_injection(self, is_waiting: bool) -> None:
        self.runner.recursion_state.set_waiting_input_injection(is_waiting)

    def _log_monitoring_summary(self, reason: str) -> None:
        self.runner.recursion_state.log_monitoring_summary(reason)

    def _resolve_segment_start_index(self, iteration: int) -> int:
        segment_recorder = self.runner.segment_recorder
        if not segment_recorder or not hasattr(segment_recorder, "cognitive_segments"):
            return 0

        current_segments = segment_recorder.cognitive_segments
        if not isinstance(current_segments, list):
            return 0

        # The first iteration may inherit turn-initial segments. Later iterations must
        # persist only the delta added after the previous assistant/tool step finished.
        if iteration == 0:
            return 0
        return len(current_segments)

    def _update_ai_message_segments(self, ai_message: Any | None, *, segment_start_index: int = 0) -> None:
        segment_recorder = self.runner.segment_recorder
        if not segment_recorder or not ai_message or not hasattr(ai_message, "metadata"):
            return
        if not hasattr(segment_recorder, "cognitive_segments"):
            return

        updated_segments = clone_json_value(segment_recorder.cognitive_segments)
        if isinstance(updated_segments, list):
            if 0 <= segment_start_index <= len(updated_segments):
                updated_segments = updated_segments[segment_start_index:]
            else:
                updated_segments = list(updated_segments)
        if not isinstance(ai_message.metadata, dict):
            ai_message.metadata = {}

        ai_message.metadata = with_materialized_cognitive_segments(
            ai_message.metadata,
            fallback_segments=updated_segments,
        )
        logger.debug("[RecursionMixin] Updated cognitiveSegments (count=%s)", len(updated_segments))

    def _compose_final_output(self, fallback: str) -> str:
        if self._turn_tail_has_tool_result_message():
            return fallback
        return "\n\n".join(self.runner.text_accumulator) if self.runner.text_accumulator else fallback


__all__ = ["RecursionIterationExecutor", "IterationCycle"]
