"""LLM execution pipeline service.

Owner of pre-call admission/delivery, prompt-budget recovery routing and response execution.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY
from kait_os_main.core.common.observability import emit_execution_trace, execution_trace_span
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.common.session_compaction_config import OVERFLOW_RECOVERY_MODE_COMPACTION, OVERFLOW_RECOVERY_MODE_HYBRID, OVERFLOW_RECOVERY_MODE_TRIM, merge_runtime_processor_config, resolve_overflow_recovery_mode
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryGenerationError
from kait_os_main.core.common.session_compaction_summary_prompt import (
    has_compaction_summary_boundary,
)
from kait_os_main.core.common.startup_history_admission import (
    admit_startup_history_to_prompt_budget,
)
from kait_os_main.core.common.token_usage import build_prompt_snapshot
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.execution.executor_config_access import to_positive_int
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError, persist_compaction_summary_message
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.hybrid import HybridOverflowRecoveryAdapter
from kait_os_main.core.execution.processor_types.llm import provider_prompt_projection as prompt_projection
from kait_os_main.core.execution.processor_types.llm.oauth_outcomes import OAuthOutcomeRecorder
from kait_os_main.core.execution.processor_types.llm.provider_attempt import ProviderAttempt
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import compaction_presentation
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import hybrid as hybrid_recovery
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.runtime import bind_runtime
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import pre_call_compaction
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import pre_provider_admission
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import request_bytes
from kait_os_main.core.llm_direct.stream_admission import RequestSize, UnsentRequestTooLarge, claim_unsent, measure_stream_request
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.contracts import AdmittedPreCallCompaction, PreCallCompactionHistory, PreCallCompactionPresentation
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.provider import recover_provider_overflow
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.contracts import ProviderOverflowRequest, OverflowPromptState, OverflowHistory
from kait_os_main.core.execution.processor_types.llm.retry_service import LLMRetryService
from kait_os_main.core.execution.processor_types.llm.streaming_tool_scheduler import (
    StreamingToolExecutionRuntime,
)
from kait_os_main.core.execution.response_modes.exceptions import (
    NoFinalResponseTokenError,
    ProviderRetryExhaustedBeforePayloadError,
    ProviderStreamErrorBeforePayloadError,
)
from kait_os_main.core.runtime.service_ports import (
    record_board_compaction_handoffs_best_effort,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.logger import (
    bind_log_correlation_context,
    reset_log_correlation_context,
)

logger = logging.getLogger(__name__)

# Fixed envelope reserved for the read-only delegated-work tail. The snapshot is
# projected to fit this envelope; the over-budget raise stays a last resort.
DELEGATED_WORK_TAIL_RESERVE_TOKENS = 4096
_DELEGATED_WORK_TAIL_PROJECTION_NAMES = ("full", "short_text", "identity_only", "counts_only", "minimal")
_DELEGATED_WORK_TAIL_FRAMING = (
    '<delegated_work_ledger scope="current_parent_session" read_only="true">\n'
    'Current authoritative ticket snapshot supersedes earlier worker-status snapshots. '
    'Own execution running count is NOT delegated work count. '
    'Missing bounded items are not closed. Ticket and queued-followup counts are separate. '
    'Delivery is not semantic integration (not tracked). '
    'Plans/source tests are not outcome acceptance. Unavailable state is unknown, never zero.\n'
)


class LLMExecutionPipelineService:
    """Centralized LLM execution pipeline service for LLMProcessorType."""



    @staticmethod
    @asynccontextmanager
    async def _processor_db_phase(processor_type: Any, purpose: str):
        db = getattr(processor_type, "db", None)
        if db is not None:
            yield db
            return
        unit_of_work = getattr(processor_type, "unit_of_work", None)
        if unit_of_work is None:
            yield None
            return
        async with unit_of_work.open(purpose) as phase_db:
            yield phase_db


    @staticmethod
    def _has_delegated_work_scope(processor_type: Any, session_id: Any) -> bool:
        # Standalone processor utility calls carry neither authenticated owner nor
        # database/UoW. They are not parent-session execution invocations.
        return bool(session_id and (
            getattr(getattr(processor_type, "user", None), "user_id", None)
            or callable(getattr(getattr(processor_type, "db", None), "execute", None))
            or getattr(processor_type, "unit_of_work", None) is not None
        ))

    @staticmethod
    def _render_delegated_work_tail(snapshot: Any) -> str:
        import json

        return (
            _DELEGATED_WORK_TAIL_FRAMING
            + json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + '\n</delegated_work_ledger>'
        )

    @staticmethod
    def _clip_delegated_tail_text(value: Any, limit: int) -> Any:
        if isinstance(value, str) and len(value) > limit:
            return value[:limit]
        return value

    @classmethod
    def _project_delegated_work_snapshot(cls, snapshot: Any, level: int) -> Any:
        """Progressively degrade tail detail so the snapshot fits its reserve.

        Counts, must_* flags and omitted counts stay exact at every level; only
        presentation detail (task text, worker names, item identity) is dropped.
        """
        if not isinstance(snapshot, dict) or level <= 0:
            return snapshot
        projected = dict(snapshot)
        items = snapshot.get("items") if isinstance(snapshot.get("items"), list) else []
        queued = snapshot.get("queued_followups") if isinstance(snapshot.get("queued_followups"), dict) else None
        if level == 1:
            short_items = []
            for item in items:
                if isinstance(item, dict):
                    item = dict(item)
                    if "task_summary" in item:
                        item["task_summary"] = cls._clip_delegated_tail_text(item["task_summary"], 48)
                    if "worker_name" in item:
                        item["worker_name"] = cls._clip_delegated_tail_text(item["worker_name"], 24)
                short_items.append(item)
            projected["items"] = short_items
            if queued is not None:
                projected["queued_followups"] = {
                    **queued,
                    "items": [
                        {**q, "task": cls._clip_delegated_tail_text(q.get("task"), 48)}
                        if isinstance(q, dict) and "task" in q else q
                        for q in (queued.get("items") or [])
                    ],
                }
        elif level == 2:
            projected["items"] = [
                {key: item[key] for key in (
                    "ticket_id", "status", "execution_status", "fetch_required",
                    "auto_wake_expected", "wait_strategy",
                ) if key in item} if isinstance(item, dict) else item
                for item in items
            ]
            if queued is not None:
                projected["queued_followups"] = {
                    **queued,
                    "items": [
                        {key: q[key] for key in ("queue_item_id", "status") if key in q}
                        if isinstance(q, dict) else q
                        for q in (queued.get("items") or [])
                    ],
                }
        else:
            if items:
                projected["items"] = []
                projected["items_complete"] = False
                projected["omitted_count"] = len(items) + int(snapshot.get("omitted_count") or 0)
            if queued is not None:
                queue_items = queued.get("items") or []
                if queue_items:
                    projected["queued_followups"] = {
                        **queued, "items": [],
                        "omitted_count": len(queue_items) + int(queued.get("omitted_count") or 0),
                    }
            if level >= 4:
                projected.pop("retrieval", None)
                projected.pop("waiting_owner_status", None)
                if isinstance(projected.get("queued_followups"), dict):
                    projected["queued_followups"] = {
                        key: value for key, value in projected["queued_followups"].items() if key != "retrieval"
                    }
        projected["tail_projection"] = _DELEGATED_WORK_TAIL_PROJECTION_NAMES[min(level, 4)]
        return projected

    @staticmethod
    def _delegated_work_tail_counter(*, model_name: str | None, provider: str | None):
        from kait_os_main.core.llm_direct.utils.runtime.token_counter import TokenCounter

        return TokenCounter(model=model_name, provider=provider)

    @staticmethod
    def _measure_delegated_work_tail(
        content: str, *, model_name: str | None, provider: str | None, counter: Any = None,
    ) -> int:
        counter = counter or LLMExecutionPipelineService._delegated_work_tail_counter(
            model_name=model_name, provider=provider,
        )
        message = Message.user(content, metadata={"delegated_work_runtime_tail": True, "runtime_internal": True})
        return int(counter.message_token_accounting(message)["total_tokens"])

    @classmethod
    def _fit_delegated_work_tail(
        cls, snapshot: Any, *, max_tokens: int | None, model_name: str | None, provider: str | None,
    ) -> str:
        content = cls._render_delegated_work_tail(snapshot)
        if not isinstance(max_tokens, int) or max_tokens <= 0:
            return content
        counter = cls._delegated_work_tail_counter(model_name=model_name, provider=provider)
        if cls._measure_delegated_work_tail(content, model_name=model_name, provider=provider, counter=counter) <= max_tokens:
            return content
        for level in range(1, 5):
            content = cls._render_delegated_work_tail(cls._project_delegated_work_snapshot(snapshot, level))
            if cls._measure_delegated_work_tail(content, model_name=model_name, provider=provider, counter=counter) <= max_tokens:
                return content
        return content

    async def _with_delegated_work_tail(
        self, *, processor_type: Any, messages: list[Message], session_id: Any,
        max_tokens: int | None = None, model_name: str | None = None, provider: str | None = None,
    ) -> list[Message]:
        """Refresh a read-only volatile tail once per actual provider attempt.

        Never store this in canonical history or trim projection state. A failed
        read is unknown, not proof that delegated obligations have disappeared.
        When ``max_tokens`` is given the snapshot is projected to fit that
        envelope (counts and must_* flags always survive); the caller's
        over-budget invariant remains a last resort.
        """
        from kait_os_main.core.execution.delegation_obligation import read_delegated_work_snapshot

        source = "delegated_work_runtime_tail"
        base = [m for m in messages if not (isinstance(m.metadata, dict) and m.metadata.get(source) is True)]
        # Non-session utility invocations have no parent scope at all. A real
        # session whose storage/scope cannot be read still gets unknown, not zero.
        if not self._has_delegated_work_scope(processor_type, session_id):
            return messages if len(base) == len(messages) else base
        try:
            user_id = getattr(getattr(processor_type, "user", None), "user_id", None)
            unit_of_work = getattr(processor_type, "unit_of_work", None)
            phase = (unit_of_work.open("processor.delegated_work_snapshot") if unit_of_work is not None
                     else self._processor_db_phase(processor_type, "processor.delegated_work_snapshot"))
            async with phase as db:
                snapshot = await read_delegated_work_snapshot(
                    db=db, user_id=user_id, session_id=session_id,
                )
        except Exception:
            logger.warning("[DelegatedWorkTail] authoritative ledger unavailable", exc_info=True)
            snapshot = {
                "schema": "kait.delegated_work.v1", "state": "unavailable", "counts": None,
                "must_review_before_final_answer": True, "must_hold_dependent_final_answer": True,
                "retrieval": "ai_network.open_tickets (recovery only; do not infer zero work)",
            }
        content = self._fit_delegated_work_tail(
            snapshot, max_tokens=max_tokens, model_name=model_name, provider=provider,
        )
        from kait_os_main.core.context.user_prompt_boundary import InvocationTail

        tail = Message.user(content, metadata={source: True, "runtime_internal": True})
        tail._invocation_tail = InvocationTail(content)
        return [*base, tail]


    @staticmethod
    def _resolve_no_final_token_continuation_retry_budget(
        processor_config: dict[str, Any] | None,
    ) -> int:
        if not isinstance(processor_config, dict):
            return 1
        raw_value = processor_config.get("no_final_token_continuation_retries", 1)
        if isinstance(raw_value, bool):
            return 1 if raw_value else 0
        try:
            return max(int(raw_value), 0)
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def _record_no_final_token_continuation_retry(
        *,
        provider: str,
        model_name: str,
        attempt: int,
        max_attempts: int,
        emitted_any_event: bool,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        termination_details = copy.deepcopy(details) if isinstance(details, dict) else {}
        processor_termination = build_processor_termination_payload(
            ProcessorTerminationClass.NO_FINAL_OUTPUT,
            details=termination_details,
        )
        payload = {
            "termination_class": processor_termination["termination_class"],
            "termination_owner": processor_termination["termination_owner"],
            "transition_reason": RuntimeTransitionReason.NO_FINAL_TOKEN_CONTINUATION_RETRY.value,
            "provider": provider,
            "model_name": model_name,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "emitted_any_event": emitted_any_event,
            "details": termination_details,
            "processor_termination": processor_termination,
        }
        logger.warning(
            "[LLMExecutionPipelineService] no_final_token_continuation_retry: provider=%s model=%s attempt=%s/%s emitted_any_event=%s details=%s",
            provider,
            model_name,
            attempt,
            max_attempts,
            emitted_any_event,
            termination_details,
        )
        return payload

    @staticmethod
    def _build_no_final_token_continuation_message(*, attempt: int) -> Message:
        return Message.user(
            [
                {
                    "type": "text",
                    "text": (
                        "The previous model call ended without a final assistant response token. "
                        "Produce the final assistant response now. "
                        f"Continuation attempt: {attempt}."
                    ),
                }
            ]
        )

    @staticmethod
    def _merge_runtime_processor_config(
        *,
        processor_config: dict[str, Any] | None,
        llm: Any,
    ) -> dict[str, Any]:
        """Delegate to the shared compaction runtime-config SSOT helper."""
        return merge_runtime_processor_config(processor_config, llm=llm)

    @staticmethod
    def _apply_provider_transport_prompt_budget_ceiling(
        *,
        llm: Any,
        provider: str,
        model_name: str,
        processor_config: dict[str, Any],
        input_limit: int | None,
        prompt_budget: int | None,
        output_reserve: int,
        processor_name: str,
    ) -> tuple[int | None, int | None, dict[str, Any] | None]:
        provider_obj = getattr(llm, "provider", None)
        resolver = getattr(provider_obj, "resolve_provider_transport_prompt_budget_ceiling", None)
        if not callable(resolver):
            return input_limit, prompt_budget, None

        resolved_input_limit, resolved_prompt_budget, diagnostic = resolver(
            model_name=model_name,
            processor_config=processor_config,
            input_limit=input_limit,
            prompt_budget=prompt_budget,
            output_reserve=output_reserve,
            processor_name=processor_name,
        )
        normalized_diagnostic = diagnostic if isinstance(diagnostic, dict) else None
        logger.info(
            "[LLMExecutionPipelineService] Applying provider transport prompt-budget ceiling: processor=%s provider=%s model=%s input_limit=%s prompt_budget=%s diagnostic=%s",
            processor_name,
            provider,
            model_name,
            resolved_input_limit,
            resolved_prompt_budget,
            normalized_diagnostic,
        )
        return resolved_input_limit, resolved_prompt_budget, normalized_diagnostic

    async def _persist_auto_compaction_summary(
        self,
        *,
        db_session: Any,
        session_uuid: Any,
        ai_instance_uuid: Any,
        auto_compaction: Any,
    ) -> bool:
        summary_text = str(getattr(auto_compaction, "summary_text", "") or "").strip()
        original_user_prompt = str(getattr(auto_compaction, "original_user_prompt", "") or "").strip() or None
        snapshot_id = str(getattr(auto_compaction, "snapshot_id", "") or "").strip()
        cutoff_message_order = getattr(auto_compaction, "cutoff_message_order", None)
        created_at = getattr(auto_compaction, "created_at", None)
        mode = str(getattr(auto_compaction, "mode", "") or "").strip()
        if (
            not summary_text
            or not snapshot_id
            or not isinstance(cutoff_message_order, int)
            or cutoff_message_order < 0
            or created_at is None
            or not mode
        ):
            return False

        summary_user_id = await runtime_adoption._resolve_compaction_summary_user_id(
            db_session=db_session,
            session_uuid=session_uuid,
        )
        if summary_user_id is None:
            logger.warning(
                "[LLMExecutionPipelineService] Auto compaction summary skipped: user_id unresolved (session=%s)",
                session_uuid,
            )
            return False

        with execution_trace_span(
            "compaction.summary_persistence",
            compaction_session_id=str(session_uuid),
            compaction_ai_instance_id=str(ai_instance_uuid),
            compaction_snapshot_id=snapshot_id,
            compaction_cutoff_message_order=cutoff_message_order,
            compaction_mode=mode,
        ) as persistence_span:
            persisted = await persist_compaction_summary_message(
                db_session=db_session,
                session_id=session_uuid,
                ai_instance_id=ai_instance_uuid,
                user_id=summary_user_id,
                summary_text=summary_text,
                original_user_prompt=original_user_prompt,
                origin_request=getattr(auto_compaction, "origin_request", None),
                preserved_state=getattr(auto_compaction, "preserved_state", None),
                snapshot_id=snapshot_id,
                cutoff_message_order=cutoff_message_order,
                mode=mode,
                trigger_reason=getattr(auto_compaction, "trigger_reason", None),
                created_at=created_at,
            )
            persistence_span.add_fields(summary_persisted=bool(persisted))
            if not persisted:
                return False

            commit = getattr(db_session, "commit", None)
            if not callable(commit):
                return True
            commit_result = commit()
            if inspect.isawaitable(commit_result):
                await commit_result

            await record_board_compaction_handoffs_best_effort(
                db_session=db_session,
                user_id=summary_user_id,
                session_id=session_uuid,
                snapshot_id=snapshot_id,
                descriptors=getattr(auto_compaction, "board_projection_descriptors", ()),
            )
            return True

    async def get_ai_response(
        self,
        *,
        processor_type: Any,
        llm: Any,
        messages: list[Message],
        processor: Any,
        iteration: int,
        step: int,
        total_steps: int,
        execution_logs: list[Any],
        session_id_str: str,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        overflow_runtime = bind_runtime(processor_type)
        streaming_enabled = kwargs.get("streaming_enabled", True)
        turn_stage_emitter = kwargs.get("turn_stage_emitter")
        processor_config = dict(
            self._merge_runtime_processor_config(
                processor_config=kwargs.get("processor_config", {}),
                llm=llm,
            )
        )
        # Carry the selected history policy into this detached request only.
        # Processor.perception_config is separate from persisted processor.config.
        from kait_os_main.core.context.filters.history_parts.base.chat_history_filter.execution.history_image_processor import (
            HistoryImageProcessor,
        )
        processor_config[prompt_projection.HISTORY_IMAGE_PROJECTION_CONFIG_KEY] = (
            HistoryImageProcessor().resolve_config(getattr(processor, "perception_config", None))
        )
        compaction_restart_marker = compaction_presentation._normalize_compaction_restart_marker(
            processor_config.pop(COMPACTION_BOUNDARY_RESTART_MARKER_CONFIG_KEY, None)
        )
        prompt_projection_state = kwargs.get("prompt_projection_state")
        if not isinstance(prompt_projection_state, dict):
            prompt_projection_state = None
        oauth_outcomes = OAuthOutcomeRecorder(
            user_id=lambda: getattr(getattr(processor_type, "user", None), "user_id", None),
            health_phase=lambda: self._processor_db_phase(
                processor_type, "processor.oauth_health"
            ),
            logger=logger,
        )
        retry_service = LLMRetryService()
        llm_timeout_seconds = to_positive_int(processor_config.get("llm_request_timeout"))
        llm_stream_first_chunk_timeout_seconds = to_positive_int(
            processor_config.get("llm_stream_first_chunk_timeout")
        )
        llm_stream_idle_timeout_seconds = to_positive_int(processor_config.get("llm_stream_idle_timeout"))
        streaming_chunk_size = to_positive_int(processor_config.get("streaming_chunk_size"))
        provider = kwargs.get("provider", "openai")
        supports_vision = kwargs.get("supports_vision", False)
        has_multimodal_in_history = kwargs.get("has_multimodal_in_history", False)
        current_turn_messages = kwargs.get("current_turn_messages", [])
        runtime_execution_id = kwargs.get("execution_id")
        runtime_turn_id = kwargs.get("turn_id")
        predictive_compaction_state = kwargs.get("predictive_compaction_state")
        if not isinstance(predictive_compaction_state, dict):
            predictive_compaction_state = None
        predictive_candidate_generation = str(
            kwargs.get("predictive_candidate_generation") or ""
        ).strip()
        predictive_tool_binding_signature = kwargs.get(
            "predictive_tool_binding_signature"
        )
        pre_call_overflow_recovery_state = kwargs.get(
            "pre_call_overflow_recovery_state"
        )
        if not isinstance(pre_call_overflow_recovery_state, dict):
            pre_call_overflow_recovery_state = {}
        pending_rejoin_signature = runtime_adoption._apply_pending_compaction_boundary_rejoin(
            messages=messages,
            recovery_state=pre_call_overflow_recovery_state,
        )
        if pending_rejoin_signature is not None:
            logger.warning(
                "[LLMExecutionPipelineService] Rejoined a previously validated durable compaction boundary before provider projection (snapshot=%s, boundary_index=%s)",
                pending_rejoin_signature[0],
                pending_rejoin_signature[1],
            )
        elif isinstance(
            pre_call_overflow_recovery_state.get("pending_validated_boundary"),
            dict,
        ):
            pending_rejoin_cycle = int(
                pre_call_overflow_recovery_state.get("pending_rejoin_cycles", 0) or 0
            ) + 1
            pre_call_overflow_recovery_state["pending_rejoin_cycles"] = pending_rejoin_cycle
            pre_call_overflow_recovery_state["last_failure"] = (
                "validated_adoption_rejoin_pending"
            )
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason="validated_adoption_rejoin_pending",
                signature=None,
                recovery_phase="durable_boundary_rejoin",
                recovery_cycle=pending_rejoin_cycle,
            )
            return
        pin_refresh = kwargs.get("prompt_pin_refresh")
        if pin_refresh is not None:
            await pin_refresh.apply(processor_type, processor, messages, session_id_str, prompt_projection_state)
        streaming_handler = kwargs.get("streaming_handler") or processor_type.streaming_response_handler
        debug_messages = bool(processor_config.get("debug_messages", False))
        context_token_trace = kwargs.get("context_token_trace")
        tool_binding_trace = kwargs.get("tool_binding_trace")
        model_name = kwargs.get("model_name", "")
        processor_name = processor.name if processor else "unknown"
        recovery_mode = resolve_overflow_recovery_mode(processor_config)
        recovery_mode_label = (
            "summary-compaction"
            if recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION
            else ("hybrid" if recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID else "trim")
        )
        if debug_messages:
            logger.info(
                "[LLMExecutionPipelineService][Debug] model=%s, streaming=%s, request_timeout=%s, messages=%s",
                model_name,
                streaming_enabled,
                llm_timeout_seconds or "none",
                len(messages) if isinstance(messages, list) else 0,
            )
            if streaming_enabled:
                logger.info(
                    "[LLMExecutionPipelineService][Debug] stream first chunk timeout=%s, idle timeout=%s",
                    llm_stream_first_chunk_timeout_seconds if llm_stream_first_chunk_timeout_seconds is not None else "none",
                    llm_stream_idle_timeout_seconds if llm_stream_idle_timeout_seconds is not None else "none",
                )

        from kait_os_main.core.common.token_usage import build_request_token_footprint

        # Replace, never trust a persisted/caller-supplied footprint. This copy
        # lives only for the prepared provider call and its recovery projections.
        processor_config["_request_token_footprint"] = await asyncio.to_thread(
            build_request_token_footprint, llm, messages, model_name=model_name, provider=provider, streaming=streaming_enabled,
        )
        input_limit = processor_type._token_budget_manager.resolve_input_token_limit(processor_config)
        output_reserve = processor_type._resolve_output_reserve(processor_config) or 0
        prompt_budget = processor_type._token_budget_manager.resolve_prompt_budget(
            processor_config,
            input_limit=input_limit,
            reserve=output_reserve,
        )
        input_limit, prompt_budget, _provider_transport_budget_diagnostic = (
            self._apply_provider_transport_prompt_budget_ceiling(
                llm=llm,
                provider=provider,
                model_name=model_name,
                processor_config=processor_config,
                input_limit=input_limit,
                prompt_budget=prompt_budget,
                output_reserve=output_reserve,
                processor_name=processor_name,
            )
        )
        # Fixed reserve keeps base admission/cache behavior independent of ledger
        # contents. 8 bounded compact tickets plus framing must fit this envelope.
        delegated_tail_reserve = (
            DELEGATED_WORK_TAIL_RESERVE_TOKENS if self._has_delegated_work_scope(processor_type, session_id_str) else 0
        )
        processor_config["_delegated_work_tail_reserve_tokens"] = delegated_tail_reserve
        if isinstance(prompt_budget, int) and delegated_tail_reserve:
            prompt_budget = max(1, prompt_budget - delegated_tail_reserve)
            # All later trim/retry budget resolution consumes the same detached
            # fixed base ceiling; otherwise a retry could spend the tail reserve.
            settings = dict(processor_config.get("token_settings") or {})
            settings["input_token_limit"] = prompt_budget
            processor_config["token_settings"] = settings

        if (isinstance(prompt_budget, int) and prompt_budget > 0
                and processor_config["_request_token_footprint"]["tool_definition_tokens"] >= prompt_budget):
            raise ValueError("Bound tool definitions exhaust the prompt budget; compaction cannot reduce request schemas")

        async def _materialize_compaction_terminal_events(
            error: CompactionSummaryGenerationError | CompactionAdoptionError,
            *,
            terminal_provider: str | None = None,
            terminal_model_name: str | None = None,
            terminal_prompt_budget: int | None = None,
        ) -> list[Any] | None:
            materialize_terminal = getattr(
                streaming_handler,
                "materialize_terminal_stream_error",
                None,
            )
            if not streaming_enabled or not callable(materialize_terminal):
                return None
            resolved_provider = str(terminal_provider or provider)
            resolved_model_name = str(terminal_model_name or model_name)
            resolved_prompt_budget = (
                terminal_prompt_budget
                if isinstance(terminal_prompt_budget, int)
                else prompt_budget
            )
            if isinstance(error, CompactionAdoptionError):
                terminal_receipt = compaction_presentation._build_compaction_adoption_terminal_receipt(
                    error=error,
                    iteration=iteration,
                    processor_name=processor_name,
                    provider=resolved_provider,
                    model_name=resolved_model_name,
                    prompt_budget=resolved_prompt_budget,
                )
            else:
                terminal_receipt = compaction_presentation._build_compaction_summary_terminal_receipt(
                    error=error,
                    iteration=iteration,
                    processor_name=processor_name,
                    provider=resolved_provider,
                    model_name=resolved_model_name,
                    prompt_budget=resolved_prompt_budget,
                )
            terminal_events: list[Any] = []
            async for terminal_event in materialize_terminal(
                receipt=terminal_receipt,
                processor=processor,
                step=step,
                total_steps=total_steps,
                iteration=iteration,
                execution_logs=execution_logs,
                current_turn_messages=current_turn_messages,
                session_id_str=session_id_str,
                save_execution_log_callback=processor_type._save_execution_log,
                prompt_snapshot=None,
                context_token_trace=context_token_trace,
                tool_binding_trace=tool_binding_trace,
            ):
                terminal_events.append(terminal_event)
            return terminal_events

        startup_history_admission_state = kwargs.get("startup_history_admission_state")
        if not isinstance(startup_history_admission_state, dict):
            startup_history_admission_state = None
        if isinstance(startup_history_admission_state, dict) and not bool(
            startup_history_admission_state.get("applied")
        ):
            footprint = processor_config["_request_token_footprint"]
            token_counter = processor_type._token_budget_manager.ensure_prompt_token_counter(
                model_name, provider=footprint.get("provider"),
            )
            token_cache = processor_type._token_budget_manager.get_token_cache()
            startup_admission = await asyncio.to_thread(
                admit_startup_history_to_prompt_budget,
                messages,
                prompt_budget=max(0, int(prompt_budget or 0) - int(footprint["tool_definition_tokens"])),
                token_counter=token_counter,
                token_cache=token_cache,
            )
            if startup_admission.trimmed:
                messages[:] = startup_admission.messages
                if isinstance(prompt_projection_state, dict):
                    prompt_projection._invalidate_projection_state(prompt_projection_state)
                logger.info(
                    "[StartupHistoryAdmission] admitted startup history before first provider call: "
                    "original_tokens=%s admitted_tokens=%s dropped_messages=%s dropped_blocks=%s prompt_budget=%s",
                    startup_admission.original_tokens,
                    startup_admission.admitted_tokens,
                    startup_admission.dropped_message_count,
                    startup_admission.dropped_block_count,
                    prompt_budget,
                )
            if startup_history_admission_state is not None:
                startup_history_admission_state["applied"] = True
        stage_event = compaction_presentation._emit_turn_stage(
            turn_stage_emitter,
            stage="pre_call_compaction",
            transition_reason=RuntimeTransitionReason.TOOL_RESULT_BUDGET.value,
            details={"iteration": iteration},
        )
        if stage_event:
            yield stage_event

        stage_event = compaction_presentation._emit_turn_stage(
            turn_stage_emitter,
            stage="pre_call_compaction",
            transition_reason=RuntimeTransitionReason.SNIP.value,
            details={"iteration": iteration},
        )
        if stage_event:
            yield stage_event

        if recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION:
            compaction_progress_queue: asyncio.Queue[Any] = asyncio.Queue()

            async def _publish_compaction_progress(event: Any) -> None:
                await compaction_progress_queue.put(event)

            compaction_task = asyncio.create_task(
                self.maybe_auto_compact_before_llm_call(
                    processor_type=processor_type,
                    llm=llm,
                    messages=messages,
                    processor_config=processor_config,
                    model_name=model_name,
                    prompt_budget=prompt_budget,
                    streaming_enabled=streaming_enabled,
                    streaming_handler=streaming_handler,
                    iteration=iteration,
                    processor_name=processor_name,
                    session_id_str=session_id_str,
                    current_turn_messages=current_turn_messages,
                    turn_stage_emitter=turn_stage_emitter,
                    compaction_restart_marker=compaction_restart_marker,
                    execution_id=runtime_execution_id,
                    turn_id=runtime_turn_id,
                    retry_service=retry_service,
                    provider=provider,
                    predictive_compaction_state=predictive_compaction_state,
                    predictive_candidate_generation=predictive_candidate_generation,
                    predictive_tool_binding_signature=predictive_tool_binding_signature,
                    overflow_recovery_state=pre_call_overflow_recovery_state,
                    progress_event_sink=(
                        _publish_compaction_progress if streaming_enabled else None
                    ),
                )
            )
            try:
                while not compaction_task.done():
                    progress_task = asyncio.create_task(compaction_progress_queue.get())
                    done, _pending = await asyncio.wait(
                        {compaction_task, progress_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if progress_task in done:
                        yield progress_task.result()
                    else:
                        progress_task.cancel()
                        try:
                            await progress_task
                        except asyncio.CancelledError:
                            pass
                while not compaction_progress_queue.empty():
                    yield compaction_progress_queue.get_nowait()
                pre_call_compaction_events, prompt_budget = await compaction_task
            except (
                CompactionSummaryGenerationError,
                CompactionAdoptionError,
            ) as compaction_error:
                while not compaction_progress_queue.empty():
                    yield compaction_progress_queue.get_nowait()
                terminal_events = await _materialize_compaction_terminal_events(
                    compaction_error,
                )
                if terminal_events is None:
                    raise
                for terminal_event in terminal_events:
                    yield terminal_event
                return
            finally:
                if not compaction_task.done():
                    compaction_task.cancel()
                    try:
                        await compaction_task
                    except asyncio.CancelledError:
                        pass
            for pre_call_event in pre_call_compaction_events:
                yield pre_call_event
            if compaction_presentation._compaction_restart_requested(pre_call_compaction_events):
                logger.info(
                    "[LLMExecutionPipelineService] Restarting recursion after pre-call compaction boundary split."
                )
                return
        elif recovery_mode in (OVERFLOW_RECOVERY_MODE_TRIM, OVERFLOW_RECOVERY_MODE_HYBRID):
            stage_event = compaction_presentation._emit_turn_stage(
                turn_stage_emitter,
                stage="pre_call_compaction",
                transition_reason=RuntimeTransitionReason.MICROCOMPACT.value,
                details={"iteration": iteration},
            )
            if stage_event:
                yield stage_event
            stage_event = compaction_presentation._emit_turn_stage(
                turn_stage_emitter,
                stage="pre_call_compaction",
                transition_reason=RuntimeTransitionReason.COLLAPSE.value,
                details={"iteration": iteration},
            )
            if stage_event:
                yield stage_event
            call_messages = None
            if (
                recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID
                and isinstance(prompt_projection_state, dict)
                and prompt_projection_state
            ):
                # Hybrid promotion must measure the current projected runtime
                # prompt before prompt-budget trim. A cached projection contains
                # an already-trimmed prefix, so reusing it here can permanently
                # hide accumulated context growth from hybrid_threshold_tokens.
                prompt_projection._invalidate_projection_state(prompt_projection_state)
                logger.info(
                    "[ProviderCallMessages] trim_projection_cache=invalidated reason=hybrid_threshold_requires_fresh_projection"
                )
            if (
                recovery_mode == OVERFLOW_RECOVERY_MODE_TRIM
                and prompt_projection._trim_projection_cache_enabled(processor_config)
            ):
                call_messages = await prompt_projection._try_build_provider_call_messages_from_projection_state(
                    messages=messages,
                    processor_config=processor_config,
                    projection_state=prompt_projection_state,
                    trace_context={"iteration": iteration, "model_name": model_name},
                )
            if call_messages is None:
                call_messages = await prompt_projection._build_provider_call_messages(
                    messages=messages,
                    processor_config=processor_config,
                )
            hybrid_prompt_tokens: int | None = None
            hybrid_threshold_tokens: int | None = None
            if recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID:
                # Threshold is evaluated against the projected provider-call prompt
                # before prompt-budget trim. When crossed, hybrid compacts the
                # runtime messages through the normal summary-boundary path.
                hybrid_evaluation = HybridOverflowRecoveryAdapter.evaluate_threshold(
                    messages=call_messages,
                    processor_config=processor_config,
                    model_name=model_name,
                    iteration=iteration,
                )
                # The hybrid gate historically failed SILENTLY on every leg
                # (threshold unset, measurement failure, below threshold),
                # which made "compaction never fires" undiagnosable. This
                # trace is the per-iteration truth of the decision.
                emit_execution_trace(
                    "llm.hybrid_threshold.evaluated",
                    status="info",
                    processor_name=processor_name,
                    iteration=iteration,
                    model_name=model_name,
                    crossed=bool(hybrid_evaluation.get("crossed")),
                    reason=str(hybrid_evaluation.get("reason") or ""),
                    prompt_tokens=hybrid_evaluation.get("prompt_tokens"),
                    threshold_tokens=hybrid_evaluation.get("threshold_tokens"),
                    call_message_count=len(call_messages) if isinstance(call_messages, list) else None,
                )
                if hybrid_evaluation.get("crossed"):
                    hybrid_prompt_tokens = hybrid_evaluation.get("prompt_tokens")
                    hybrid_threshold_tokens = hybrid_evaluation.get("threshold_tokens")
                else:
                    hybrid_threshold_tokens = None
            if recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID:
                if isinstance(hybrid_prompt_tokens, int) and isinstance(hybrid_threshold_tokens, int):
                    hybrid_trigger_reason = HybridOverflowRecoveryAdapter.build_threshold_trigger_reason(
                        prompt_tokens=hybrid_prompt_tokens,
                        threshold_tokens=hybrid_threshold_tokens,
                    )
                    hybrid_outcome = hybrid_recovery.PreCallHybridOutcome()
                    hybrid_phase = hybrid_recovery.run_pre_call_hybrid_promotion(
                        request=hybrid_recovery.PreCallHybridRequest(
                            gate="hybrid_threshold", trigger_reason=hybrid_trigger_reason,
                            prompt_tokens=hybrid_prompt_tokens, provider_limit=hybrid_threshold_tokens, prompt_budget=prompt_budget,
                            iteration=iteration, processor_name=processor_name, session_id_str=session_id_str,
                            execution_id=runtime_execution_id, turn_id=runtime_turn_id,
                            streaming_enabled=streaming_enabled,
                        ),
                        outcome=hybrid_outcome, runtime=overflow_runtime, llm=llm, messages=messages,
                        processor_config=processor_config, current_turn_messages=current_turn_messages,
                        recovery_state=pre_call_overflow_recovery_state, streaming_handler=streaming_handler,
                        turn_stage_emitter=turn_stage_emitter, materialize_terminal=_materialize_compaction_terminal_events,
                    )
                    try:
                        hybrid_event = await anext(hybrid_phase)
                    except StopAsyncIteration:
                        hybrid_done = True
                    else:
                        hybrid_done = False
                    while not hybrid_done:
                        try:
                            yield hybrid_event
                        except BaseException as injected:
                            try:
                                hybrid_event = await hybrid_phase.athrow(injected)
                            except StopAsyncIteration:
                                hybrid_done = True
                        else:
                            try:
                                hybrid_event = await anext(hybrid_phase)
                            except StopAsyncIteration:
                                hybrid_done = True
                    if hybrid_outcome.disposition == "stop":
                        return
                    if hybrid_outcome.disposition != "continue":
                        raise RuntimeError("Pre-call hybrid phase exhausted without an outcome")
                    if hybrid_outcome.compacted:
                        call_messages = await prompt_projection._build_provider_call_messages(
                            messages=messages,
                            processor_config=processor_config,
                        )
            processor_type._enforce_input_token_budget(
                call_messages,
                model_name,
                processor_name,
                processor_config,
                messages_already_projected=True,
            )
        else:
            raise RuntimeError(f"Unsupported overflow recovery mode: {recovery_mode}")

        if recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION:
            call_messages = await prompt_projection._build_provider_call_messages(
                messages=messages,
                processor_config=processor_config,
            )

        async def _build_snapshot(
            current_prompt_budget: int | None,
            current_input_limit: int | None = None,
            *,
            snapshot_messages: list[Message] | None = None,
            scratch: dict[str, object] | None = None,
        ) -> dict[str, Any]:
            target = processor_config if scratch is None else scratch
            effective_input_limit = current_input_limit
            if (
                isinstance(current_prompt_budget, int)
                and current_prompt_budget > 0
                and isinstance(effective_input_limit, int)
                and effective_input_limit > 0
            ):
                effective_input_limit = min(effective_input_limit, current_prompt_budget)
            measured_messages = snapshot_messages if snapshot_messages is not None else call_messages
            footprint = await asyncio.to_thread(
                build_request_token_footprint, llm, measured_messages, model_name=model_name, provider=provider, streaming=streaming_enabled,
            )
            target["_request_token_footprint"] = footprint
            if (isinstance(current_prompt_budget, int) and current_prompt_budget > 0
                    and footprint["tool_definition_tokens"] >= current_prompt_budget):
                raise ValueError("Bound tool definitions exhaust the prompt budget; compaction cannot reduce request schemas")
            # 토큰 카운팅(tiktoken)은 컨텍스트 크기에 비례하는 동기 CPU 비용이라
            # 이벤트루프 밖에서 돈다 (2026-07-19 py-spy 실측: 온루프 시 전 스트림 동결).
            snapshot = await asyncio.to_thread(
                build_prompt_snapshot,
                messages=snapshot_messages if snapshot_messages is not None else call_messages,
                model_name=model_name,
                request_footprint=footprint,
                iteration=iteration,
                input_limit=effective_input_limit,
                output_reserve=output_reserve,
                prompt_budget=current_prompt_budget,
            )
            return snapshot

        admission_state = pre_provider_admission.PreProviderAdmissionState(
            call_messages=call_messages, prompt_budget=prompt_budget,
        )
        admission_phase = pre_provider_admission.run_pre_provider_admission(
            request=pre_provider_admission.PreProviderAdmissionRequest(
                llm=llm, processor_config=processor_config, model_name=model_name,
                recovery_mode=recovery_mode, recovery_mode_label=recovery_mode_label,
                iteration=iteration, input_limit=input_limit, processor_name=processor_name,
                session_id_str=session_id_str, execution_id=runtime_execution_id,
                turn_id=runtime_turn_id, streaming_enabled=streaming_enabled,
                compaction_restart_marker=compaction_restart_marker,
            ),
            state=admission_state,
            history=OverflowHistory(
                canonical=messages, current_turn=current_turn_messages,
                cache=prompt_projection_state, recovery_state=pre_call_overflow_recovery_state,
            ),
            runtime=overflow_runtime, build_snapshot=_build_snapshot,
            streaming_handler=streaming_handler, turn_stage_emitter=turn_stage_emitter,
            materialize_terminal=_materialize_compaction_terminal_events,
        )
        try:
            admission_event = await anext(admission_phase)
        except StopAsyncIteration:
            admission_done = True
        else:
            admission_done = False
        while not admission_done:
            try:
                yield admission_event
            except BaseException as injected:
                try:
                    admission_event = await admission_phase.athrow(injected)
                except StopAsyncIteration:
                    admission_done = True
            else:
                try:
                    admission_event = await anext(admission_phase)
                except StopAsyncIteration:
                    admission_done = True
        if admission_state.disposition == "stop":
            return
        if admission_state.disposition != "admit":
            raise RuntimeError("Pre-provider admission phase exhausted without an outcome")
        call_messages = admission_state.call_messages
        prompt_budget = admission_state.prompt_budget
        prompt_snapshot = admission_state.prompt_snapshot
        snapshot_total_tokens = admission_state.snapshot_total_tokens
        retry_count = 0
        max_retry_on_overflow = 1
        no_final_retry_count = 0
        retry_state: dict[str, int] = {}
        current_llm = llm
        current_model_name = model_name
        current_processor_config = processor_config
        oauth_preflight_checked = False
        transport_attempt = 0

        async def _prepare_transport(
            base: list[Message], base_snapshot: dict[str, Any], attempt_number: int,
            *, scratch: dict[str, object] | None = None,
        ) -> tuple[list[Message], dict[str, Any]]:
            from dataclasses import replace
            from uuid import uuid4
            from kait_os_main.core.common.observability.cache_events import tag

            config = processor_config if scratch is None else scratch
            envelope = await self._with_delegated_work_tail(
                processor_type=processor_type, messages=base, session_id=session_id_str,
                max_tokens=delegated_tail_reserve or None, model_name=model_name,
                provider=(config.get("_request_token_footprint") or {}).get("provider"),
            )
            snapshot = base_snapshot
            if envelope != base:
                limit = prompt_budget + delegated_tail_reserve if isinstance(prompt_budget, int) else input_limit
                if isinstance(input_limit, int) and isinstance(limit, int):
                    limit = min(input_limit, limit)
                snapshot = await _build_snapshot(limit, input_limit, snapshot_messages=envelope, scratch=scratch)
                total, base_total = snapshot.get("total_tokens"), base_snapshot.get("total_tokens")
                if isinstance(total, int) and isinstance(base_total, int) and total - base_total > delegated_tail_reserve:
                    raise ValueError("Delegated-work tail exceeds reserved envelope")
                if isinstance(limit, int) and isinstance(total, int) and total > limit:
                    raise ValueError("Delegated-work tail exceeds admitted prompt budget")
            envelope = prompt_projection.render_message_timing_for_transport(envelope)
            if envelope and hasattr(envelope[-1], "_invocation_tail"):
                tail = envelope[-1]
                tail._invocation_tail = replace(
                    tail._invocation_tail, iteration=iteration, attempt=attempt_number, receipt=uuid4().hex,
                    recursion=tag("loop", kwargs.get("recursion_id")),
                    graph_group=tag("group", kwargs.get("cache_graph_group")),
                    branch=tag("branch", kwargs.get("cache_branch")),
                    activated=kwargs.get("cache_activated"), rebind=kwargs.get("cache_rebind"),
                    execution=str(runtime_execution_id or ""), turn=str(runtime_turn_id or ""),
                    processor=str(getattr(processor, "processor_id", None) or ""),
                )
            return envelope, snapshot

        async def _measure_replacement(base: list[Message]) -> RequestSize | None:
            scratch = dict(current_processor_config)
            expected = scratch.get("_request_token_footprint")
            snapshot = await _build_snapshot(prompt_budget, input_limit, snapshot_messages=base, scratch=scratch)
            total = snapshot.get("total_tokens")
            if (type(total) is not int or total > prompt_budget or scratch["_request_token_footprint"] != expected
                    or getattr(current_llm, 'model', None) != current_model_name):
                return None
            envelope, final = await _prepare_transport(base, snapshot, 1, scratch=scratch)
            if type(final.get('total_tokens')) is not int or scratch["_request_token_footprint"] != expected:
                return None
            return await measure_stream_request(current_llm, envelope)

        while True:
            # Same-call recovery/admission may install a boundary without a
            # wrapper restart. Never send its stale detached projection. Re-enter
            # before footprint/admission, not after charging or starting a call.
            if pin_refresh is not None and await pin_refresh.apply(
                processor_type, processor, messages, session_id_str, prompt_projection_state,
            ):
                yield compaction_presentation._build_compaction_boundary_restart_event(
                    reason="prompt_pin_generation_changed",
                    signature=compaction_presentation._build_compaction_boundary_signature(messages),
                )
                return
            attempt = ProviderAttempt()
            streaming_tool_runtime: StreamingToolExecutionRuntime | None = None
            provider_log_correlation_token = bind_log_correlation_context(
                provider=provider,
                model=current_model_name,
            )
            try:
                if not oauth_preflight_checked:
                    oauth_preflight = await retry_service.resolve_oauth_call_preflight(
                        llm=current_llm,
                        model_name=current_model_name,
                        provider=provider,
                        processor_type=processor_type,
                        processor=processor,
                        processor_config=current_processor_config,
                    )
                    oauth_preflight_checked = True
                    if oauth_preflight is not None:
                        current_llm = oauth_preflight.llm
                        current_model_name = oauth_preflight.model_name
                        current_processor_config = oauth_preflight.processor_config
                        llm = current_llm
                        model_name = current_model_name
                        processor_config = dict(current_processor_config)
                        current_processor_config = processor_config
                        prompt_snapshot = await _build_snapshot(prompt_budget, input_limit)

                if callable(turn_stage_emitter):
                    stage_event = turn_stage_emitter(
                        "model_call",
                        transition_reason=RuntimeTransitionReason.MODEL_CALL.value,
                        details={
                            "iteration": iteration,
                            "model_name": current_model_name,
                            "streaming_enabled": streaming_enabled,
                        },
                    )
                    if stage_event:
                        yield stage_event

                logger.info(
                    "[ProviderCallPreflight] session=%s iteration=%s model=%s streaming=%s recovery_mode=%s call_messages=%s original_messages=%s",
                    session_id_str,
                    iteration,
                    current_model_name,
                    streaming_enabled,
                    recovery_mode_label,
                    prompt_projection._summarize_messages_for_observability(call_messages),
                    prompt_projection._summarize_messages_for_observability(messages),
                )

                # Recovery/rebinding may have replaced the request footprint;
                # overflow diagnostics must never reuse the first attempt total.
                transport_messages, transport_prompt_snapshot = await _prepare_transport(
                    call_messages, prompt_snapshot, transport_attempt + 1,
                )
                snapshot_total_tokens = transport_prompt_snapshot.get("total_tokens")
                transport_attempt += 1
                if hasattr(current_llm, "astream") and streaming_enabled:
                    resolver = processor_type._response_segments_resolver
                    response_segments = resolver.resolve(current_processor_config)
                    segment_capture_config = resolver.get_capture_config(response_segments, current_processor_config, "llm")
                    streaming_handler.configure_capture(segment_capture_config)
                    tool_handler = getattr(processor_type, "tool_handler", None)
                    if bool(current_processor_config.get("streaming_tool_execution", True)) and tool_handler is not None:
                        streaming_tool_runtime = processor_type.open_streaming_tool_runtime(
                            tool_handler=tool_handler,
                            processor=processor,
                            processor_config=current_processor_config,
                            step=step,
                            iteration=iteration,
                            streaming_enabled=streaming_enabled,
                            recursion_id=kwargs.get("recursion_id"),
                            session_id_str=session_id_str,
                            execution_id=kwargs.get("execution_id"),
                        )

                    response_stream = streaming_handler.process_streaming_response(
                        llm=current_llm,
                        messages=transport_messages,
                        processor=processor,
                        step=step,
                        total_steps=total_steps,
                        iteration=iteration,
                        execution_logs=execution_logs,
                        current_turn_messages=current_turn_messages,
                        session_id_str=session_id_str,
                        save_execution_log_callback=processor_type._save_execution_log,
                        provider=provider,
                        model_name=current_model_name,
                        supports_vision=supports_vision,
                        has_multimodal_in_history=has_multimodal_in_history,
                        recursion_iteration=iteration,
                        debug_messages=debug_messages,
                        streaming_chunk_size=streaming_chunk_size,
                        prompt_snapshot=transport_prompt_snapshot,
                        context_token_trace=context_token_trace,
                        tool_binding_trace=tool_binding_trace,
                        overflow_recovery_mode=recovery_mode,
                        streaming_tool_scheduler=streaming_tool_runtime,
                    )
                    async def _finalize_attempt_tools(tool_calls: list[dict[str, object]] | None) -> None:
                        if streaming_tool_runtime is not None:
                            await processor_type.finalize_streaming_tool_runtime(
                                streaming_tool_runtime,
                                tool_calls=tool_calls,
                            )

                    async with attempt.open(
                        processor_type._iterate_with_timeout_with_idle(
                            source=response_stream,
                            timeout_seconds=llm_stream_first_chunk_timeout_seconds,
                            idle_timeout_seconds=llm_stream_idle_timeout_seconds,
                        ),
                        oauth_outcomes=oauth_outcomes,
                        provider=provider,
                        processor_config=current_processor_config,
                        model_name=current_model_name,
                        streaming_handler=streaming_handler,
                        finalize=_finalize_attempt_tools,
                    ) as _owned_attempt:
                        async for event in _owned_attempt:
                            request_bytes.accept_result(pre_call_overflow_recovery_state, event)
                            yield event
                    return

                response_stream = processor_type.non_streaming_handler.process_non_streaming_response(
                    llm=current_llm,
                    messages=transport_messages,
                    processor=processor,
                    step=step,
                    total_steps=total_steps,
                    iteration=iteration,
                    execution_logs=execution_logs,
                    current_turn_messages=current_turn_messages,
                    session_id_str=session_id_str,
                    save_execution_log_callback=processor_type._save_execution_log,
                    debug_messages=debug_messages,
                    prompt_snapshot=transport_prompt_snapshot,
                    context_token_trace=context_token_trace,
                    tool_binding_trace=tool_binding_trace,
                    overflow_recovery_mode=recovery_mode,
                    provider=provider,
                    model_name=current_model_name,
                )
                async with attempt.open(
                    processor_type._iterate_with_timeout(response_stream, llm_timeout_seconds),
                    oauth_outcomes=oauth_outcomes,
                    provider=provider,
                    processor_config=current_processor_config,
                    model_name=current_model_name,
                ) as _owned_attempt:
                    async for event in _owned_attempt:
                        request_bytes.accept_result(pre_call_overflow_recovery_state, event)
                        yield event

                return
            except BaseException as exc:
                tool_side_effect_started = bool(
                    streaming_tool_runtime is not None
                    and streaming_tool_runtime.has_started_side_effect()
                )
                if streaming_tool_runtime is not None:
                    await processor_type.cancel_streaming_tool_runtime(streaming_tool_runtime)

                if not isinstance(exc, Exception):
                    raise

                if isinstance(exc, UnsentRequestTooLarge):
                    if not transport_attempt or not claim_unsent(exc, current_llm, transport_messages):
                        raise
                    if (transport_attempt == 1 and streaming_enabled and not attempt.emitted_any_event
                            and not tool_side_effect_started and recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION
                            and request_bytes.PENDING_FLIGHT not in pre_call_overflow_recovery_state
                            and type(prompt_budget) is int and prompt_budget > 0):
                        recovery = request_bytes.recover(
                            request_bytes.ByteRecovery(
                                original=RequestSize(exc.actual_bytes, exc.limit_bytes), llm=current_llm,
                                config=current_processor_config, sent_projection=call_messages, budget=prompt_budget,
                                iteration=iteration, processor_name=processor_name, session_id=session_id_str,
                                execution_id=runtime_execution_id, turn_id=runtime_turn_id, handler=streaming_handler,
                                stage_emitter=turn_stage_emitter, predictive_state=predictive_compaction_state,
                                measure=_measure_replacement,
                            ),
                            OverflowHistory(messages, current_turn_messages, prompt_projection_state,
                                            pre_call_overflow_recovery_state), overflow_runtime,
                        )
                        try:
                            async with aclosing(recovery):
                                async for event in recovery:
                                    yield event
                        except (CompactionSummaryGenerationError, CompactionAdoptionError) as failure:
                            events = await _materialize_compaction_terminal_events(failure)
                            if events is None:
                                raise
                            for event in events:
                                yield event
                            return
                        if request_bytes.PENDING_FLIGHT in pre_call_overflow_recovery_state:
                            return

                if isinstance(exc, NoFinalResponseTokenError):
                    max_no_final_retries = self._resolve_no_final_token_continuation_retry_budget(
                        current_processor_config
                    )
                    if no_final_retry_count >= max_no_final_retries:
                        raise

                    no_final_retry_count += 1
                    retry_details = self._record_no_final_token_continuation_retry(
                        provider=provider,
                        model_name=current_model_name,
                        attempt=no_final_retry_count,
                        max_attempts=max_no_final_retries,
                        emitted_any_event=attempt.emitted_any_event,
                        details=exc.to_details(),
                    )
                    stage_event = compaction_presentation._emit_turn_stage(
                        turn_stage_emitter,
                        stage="retry",
                        transition_reason=RuntimeTransitionReason.NO_FINAL_TOKEN_CONTINUATION_RETRY.value,
                        details=retry_details,
                    )
                    if stage_event:
                        yield stage_event
                    reset_boundary = getattr(streaming_handler, "start_new_assistant_boundary", None)
                    if callable(reset_boundary):
                        reset_boundary()
                    continuation_message = self._build_no_final_token_continuation_message(
                        attempt=no_final_retry_count
                    )
                    call_messages = [*call_messages, continuation_message]
                    prompt_snapshot = await _build_snapshot(prompt_budget, input_limit)
                    continue

                resolution = None if isinstance(exc, UnsentRequestTooLarge) else await retry_service.resolve_retry(
                    exc=exc,
                    emitted_any_event=attempt.emitted_any_event,
                    llm=current_llm,
                    model_name=current_model_name,
                    provider=provider,
                    processor_type=processor_type,
                    processor=processor,
                    processor_config=current_processor_config,
                    state=retry_state,
                    tool_side_effect_started=tool_side_effect_started,
                )
                if resolution is not None:
                    current_llm = resolution.llm
                    current_model_name = resolution.model_name
                    current_processor_config = resolution.processor_config
                    llm = current_llm
                    model_name = current_model_name
                    processor_config = dict(current_processor_config)
                    current_processor_config = processor_config
                    call_messages = await prompt_projection._build_provider_call_messages(
                        messages=messages,
                        processor_config=current_processor_config,
                    )
                    prompt_snapshot = await _build_snapshot(prompt_budget, input_limit)
                    if callable(turn_stage_emitter):
                        stage_event = turn_stage_emitter(
                            "retry",
                            transition_reason=resolution.transition_reason,
                            details=resolution.details,
                        )
                        if stage_event:
                            yield stage_event
                    await retry_service.maybe_sleep(resolution)
                    continue

                if isinstance(
                    exc,
                    (ProviderRetryExhaustedBeforePayloadError, ProviderStreamErrorBeforePayloadError, UnsentRequestTooLarge),
                ):
                    if isinstance(exc, UnsentRequestTooLarge):
                        terminal_receipt = exc.receipt
                    else:
                        await oauth_outcomes.record_failure(
                            provider=provider,
                            processor_config=current_processor_config,
                            model_name=current_model_name,
                            exc=exc,
                        )
                        terminal_receipt = exc.to_terminal_receipt(retry_state=retry_state)
                    materialize_terminal = getattr(
                        streaming_handler,
                        "materialize_terminal_stream_error",
                        None,
                    )
                    if not callable(materialize_terminal):
                        raise
                    async for event in materialize_terminal(
                        receipt=terminal_receipt,
                        processor=processor,
                        step=step,
                        total_steps=total_steps,
                        iteration=iteration,
                        execution_logs=execution_logs,
                        current_turn_messages=current_turn_messages,
                        session_id_str=session_id_str,
                        save_execution_log_callback=processor_type._save_execution_log,
                        prompt_snapshot=transport_prompt_snapshot,
                        context_token_trace=context_token_trace,
                        tool_binding_trace=tool_binding_trace,
                    ):
                        yield event
                    return

                overflow_prompt = OverflowPromptState(
                    call_messages=call_messages, prompt_budget=prompt_budget,
                    prompt_snapshot=prompt_snapshot, retry_count=retry_count,
                )
                phase = recover_provider_overflow(
                    request=ProviderOverflowRequest(
                        exc=exc, emitted_any_event=attempt.emitted_any_event, provider=provider,
                        current_llm=current_llm, current_model_name=current_model_name,
                        current_processor_config=current_processor_config, recovery_mode=recovery_mode,
                        recovery_mode_label=recovery_mode_label, max_retry_on_overflow=max_retry_on_overflow,
                        iteration=iteration, input_limit=input_limit, snapshot_total_tokens=snapshot_total_tokens,
                        processor_name=processor_name, session_id_str=session_id_str,
                        execution_id=runtime_execution_id, turn_id=runtime_turn_id, streaming_enabled=streaming_enabled,
                        delegated_tail_reserve=delegated_tail_reserve,
                    ),
                    prompt=overflow_prompt,
                    history=OverflowHistory(
                        canonical=messages, current_turn=current_turn_messages,
                        cache=prompt_projection_state, recovery_state=pre_call_overflow_recovery_state,
                    ),
                    runtime=overflow_runtime, oauth_outcomes=oauth_outcomes, streaming_handler=streaming_handler,
                    turn_stage_emitter=turn_stage_emitter, materialize_terminal=_materialize_compaction_terminal_events,
                    build_snapshot=_build_snapshot,
                )
                try:
                    phase_event = await anext(phase)
                except StopAsyncIteration:
                    phase_done = True
                else:
                    phase_done = False
                while not phase_done:
                    try:
                        yield phase_event
                    except BaseException as injected:
                        # Relay GeneratorExit too: a postvalidated DB-exit error
                        # can be handled by the phase and select provider retry.
                        # aclose() here would silently discard that continuation.
                        try:
                            phase_event = await phase.athrow(injected)
                        except StopAsyncIteration:
                            phase_done = True
                    else:
                        try:
                            phase_event = await anext(phase)
                        except StopAsyncIteration:
                            phase_done = True
                call_messages = overflow_prompt.call_messages
                prompt_budget = overflow_prompt.prompt_budget
                prompt_snapshot = overflow_prompt.prompt_snapshot
                retry_count = overflow_prompt.retry_count
                if overflow_prompt.exit == "retry_provider":
                    continue
                if overflow_prompt.exit == "stop":
                    return
                if overflow_prompt.exit == "propagate":
                    raise
                raise RuntimeError("Provider overflow phase exhausted without an exit")
            finally:
                reset_log_correlation_context(provider_log_correlation_token)

    async def maybe_auto_compact_before_llm_call(
        self,
        *,
        processor_type: Any,
        llm: Any,
        messages: list[Message],
        processor_config: dict[str, Any],
        model_name: str,
        prompt_budget: int | None,
        streaming_enabled: bool,
        streaming_handler: Any,
        iteration: int,
        processor_name: str,
        session_id_str: str | None = None,
        current_turn_messages: list[Message] | None = None,
        turn_stage_emitter: Any | None = None,
        compaction_restart_marker: dict[str, Any] | None = None,
        execution_id: Any | None = None,
        turn_id: Any | None = None,
        retry_service: LLMRetryService | None = None,
        provider: str = "openai",
        predictive_compaction_state: dict[str, Any] | None = None,
        predictive_candidate_generation: str | None = None,
        predictive_tool_binding_signature: Any | None = None,
        overflow_recovery_state: dict[str, Any] | None = None,
        progress_event_sink: Any | None = None,
    ) -> tuple[list[Any], int | None]:
        overflow_runtime = bind_runtime(processor_type)
        compaction_events: list[Any] = []


        async def _emit_compaction_status(event: Any) -> None:
            if callable(progress_event_sink):
                result = progress_event_sink(event)
                if inspect.isawaitable(result):
                    await result
                return
            compaction_events.append(event)
        if not isinstance(prompt_budget, int) or prompt_budget <= 0:
            return compaction_events, prompt_budget

        boundary_signature_before_projection = compaction_presentation._build_compaction_boundary_signature(messages)
        if compaction_presentation._compaction_restart_marker_matches_signature(
            compaction_restart_marker,
            boundary_signature_before_projection,
        ):
            restart_tool_result_budget = (
                compaction_restart_marker.get("tool_result_budget_chars")
                if isinstance(compaction_restart_marker, dict)
                else None
            )
            if isinstance(restart_tool_result_budget, int) and restart_tool_result_budget > 0:
                configured_tool_result_budget = processor_config.get("tool_result_budget_chars")
                processor_config["tool_result_budget_chars"] = (
                    min(configured_tool_result_budget, restart_tool_result_budget)
                    if isinstance(configured_tool_result_budget, int) and configured_tool_result_budget > 0
                    else restart_tool_result_budget
                )

        # Provider-call compaction projection is evaluation-only for threshold checks.
        # The one pre-compaction runtime mutation allowed here is active-boundary
        # normalization: once a persisted summary marker exists, stale pre-boundary
        # rows and orphaned tool-turn fragments must not be replayed to providers,
        # even when no DB/session context is available for a new compaction attempt.
        projected_messages = await prompt_projection._build_provider_call_messages(
            messages=messages,
            processor_config=processor_config,
        )
        projected_removed_count = max(len(messages) - len(projected_messages), 0)
        has_active_compaction_marker = any(
            has_compaction_summary_boundary(
                metadata=getattr(message, "metadata", None),
                content=getattr(message, "content", None),
            )
            for message in projected_messages
        )
        if has_active_compaction_marker:
            logger.info(
                "[LLMExecutionPipelineService] Active compaction boundary projected prompt: removed=%s runtime_message_count=%s projected_message_count=%s summary_preserved=%s",
                projected_removed_count,
                len(messages),
                len(projected_messages),
                True,
            )
            normalized_messages = processor_type._token_budget_manager._normalize_active_compaction_boundary(messages)
            if normalized_messages != messages:
                original_message_count = len(messages)
                messages.clear()
                messages.extend(normalized_messages)
                logger.info(
                    "[LLMExecutionPipelineService] Active compaction boundary normalized runtime messages: normalized=True original=%s normalized=%s",
                    original_message_count,
                    len(messages),
                )

        active_boundary_signature = compaction_presentation._build_compaction_boundary_signature(messages)
        if compaction_presentation._compaction_restart_marker_matches_signature(
            compaction_restart_marker,
            active_boundary_signature,
        ):
            logger.info(
                "[LLMExecutionPipelineService] Consuming one-shot compaction boundary restart marker without re-compacting (snapshot=%s, boundary_index=%s, marker_boundary_index=%s)",
                active_boundary_signature[0] if active_boundary_signature is not None else "unknown",
                active_boundary_signature[1] if active_boundary_signature is not None else "unknown",
                compaction_restart_marker.get("boundary_index") if compaction_restart_marker else "unknown",
            )
            return compaction_events, prompt_budget

        db_session = getattr(processor_type, "db", None)
        unit_of_work = getattr(processor_type, "unit_of_work", None)
        session_uuid = coerce_uuid(session_id_str)
        if session_uuid is None:
            session_uuid = coerce_uuid(getattr(processor_type, "session_id", None))
        ai_instance_uuid = coerce_uuid(getattr(processor_type, "ai_instance_id", None))
        if (db_session is None and unit_of_work is None) or session_uuid is None or ai_instance_uuid is None:
            return compaction_events, prompt_budget

        # NOTE:
        # Pre-call compaction must remain eligible across recursive iterations in the
        # same turn. Prompt/context can regrow after the first compaction, so a strict
        # "once-per-turn" gate causes subsequent threshold crossings to be ignored.

        return await pre_call_compaction.run_admitted_pre_call_compaction(
            request=AdmittedPreCallCompaction(
                session_uuid=session_uuid,
                ai_instance_uuid=ai_instance_uuid,
                db_session=db_session,
                projected_messages=projected_messages,
                active_boundary_signature=active_boundary_signature,
                llm=llm,
                execution_id=execution_id,
                turn_id=turn_id,
                predictive_candidate_generation=predictive_candidate_generation,
                predictive_tool_binding_signature=predictive_tool_binding_signature,
                model_name=model_name,
                provider=provider,
                iteration=iteration,
                processor_name=processor_name,
                prompt_budget=prompt_budget,
            ),
            history=PreCallCompactionHistory(
                messages=messages,
                current_turn_messages=current_turn_messages,
                processor_config=processor_config,
                predictive_compaction_state=predictive_compaction_state,
                overflow_recovery_state=overflow_recovery_state,
            ),
            runtime=overflow_runtime,
            retry_service=retry_service,
            presentation=PreCallCompactionPresentation(
                streaming_enabled=streaming_enabled,
                streaming_handler=streaming_handler,
                turn_stage_emitter=turn_stage_emitter,
                compaction_events=compaction_events,
                emit_status=_emit_compaction_status,
            ),
        )
