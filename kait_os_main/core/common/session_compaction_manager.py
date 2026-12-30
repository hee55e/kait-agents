from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.history_compaction import project_prompt_messages_for_model
from kait_os_main.core.common.repositories.message_repository import MessageRepository
from kait_os_main.core.common.session_compaction_budget import SessionCompactionBudgetManager
from kait_os_main.core.common.session_compaction_candidate import (
    COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
    CompactionCandidate,
    CompactionSourceCut,
    build_compaction_candidate_generation_fingerprint,
    build_compaction_candidate_identity,
    build_compaction_candidate_materialization,
    build_compaction_source_message_digests,
    build_compaction_source_prompt_digest,
    compaction_candidate_matches_source_prefix,
    deserialize_compaction_candidate_payload,
    digest_compaction_candidate_value,
    serialize_compaction_candidate_payload,
)
from kait_os_main.core.common.session_compaction_config import (
    COMPACTION_MODE_AUTO,
    COMPACTION_MODE_MANUAL,
    merge_runtime_processor_config,
    resolve_compaction_recovery_target_ratio,
    resolve_session_compaction_config,
)
from kait_os_main.core.common.session_compaction_context import (
    build_model_visible_history_payload,
    convert_history_payload_to_messages,
)
from kait_os_main.core.common.session_compaction_manager_parts.core.actor_metadata import HistoryActorMetadataMixin
from kait_os_main.core.common.session_compaction_manager_parts.core.original_prompt import OriginalPromptMixin
from kait_os_main.core.common.session_compaction_manager_parts.execution.diagnostics import (
    AutoCompactionDiagnosticsMixin,
)
from kait_os_main.core.common.session_compaction_manager_parts.execution.preserved_state import PreservedStateMixin
from kait_os_main.core.common.session_compaction_manager_parts.execution.summary_window import SummaryWindowMixin
from kait_os_main.core.common.session_compaction_policy import (
    build_auto_compaction_trigger_reason,
    resolve_auto_compaction_trigger_decision,
)
from kait_os_main.core.common.session_compaction_provenance import mark_runtime_owned_session_compaction_summary
from kait_os_main.core.common.session_compaction_runtime import (
    committed_span_boundaries,
    compute_auto_compaction_bounds,
    describe_auto_compaction_bounds,
    extract_history_order_from_prompt_message,
    inject_summary_into_prompt_messages,
    is_compaction_summary_prompt_message,
    repair_auto_cutoff_for_tool_turn_boundary,
    serialize_compaction_role,
    should_force_full_recovery_compaction,
    should_refresh_active_summary_compaction,
    should_require_post_summary_tail_for_active_refresh,
    summarize_compaction_roles,
)
from kait_os_main.core.common.session_compaction_summary import (
    CompactionSummaryCapacityExhausted,
    CompactionSummaryGenerationError,
    CompactionSummaryInvocation,
    CompactionSummaryProgress,
    CompactionSummaryRetryCallback,
    build_compaction_summary_invocation,
    prepare_compaction_summary_request,
    create_compaction_summary_text,
)
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    build_compaction_summary_content_parts,
    build_compaction_summary_payload_metadata,
)
from kait_os_main.core.execution.processor_types.llm.compaction import commit_compaction_summary_adoption
from kait_os_main.core.execution.processor_types.llm.compaction_turn_persistence import split_projection_endpoints
from kait_os_main.schemas.board import BoardProjectionDescriptor
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class SessionAutoCompactionResult:
    snapshot_id: UUID
    cutoff_message_order: int
    created_at: datetime
    summary_text: str
    original_user_prompt: str | None
    compacted_prompt_messages: int
    target_prompt_budget: int | None
    mode: str
    trigger_reason: str | None = None
    preserved_state: dict[str, Any] | None = None
    active_prompt_compaction_count: int | None = None
    board_projection_descriptors: tuple[BoardProjectionDescriptor, ...] = ()
    origin_request: CompactionOriginRequest | None = None
    summarized_source_messages: tuple[Message, ...] = ()


class SessionCompactionManager(
    HistoryActorMetadataMixin,
    OriginalPromptMixin,
    PreservedStateMixin,
    SummaryWindowMixin,
    AutoCompactionDiagnosticsMixin,
):
    """Simple summary-first session compaction manager.

    Design rules:
    - No DB snapshot table ownership.
    - A compaction round produces one persisted summary message.
    - Read-side boundary evaluation is owned by history compaction evaluator.
    """

    def __init__(self):
        self._last_auto_compaction_diagnostic: dict[str, Any] = {}
        # Per admitted call only. Speculative work must never activate the live indicator.
        self.summary_progress: CompactionSummaryProgress | None = None

    @classmethod
    async def _select_max_admissible_closed_summary_prefix(
        cls,
        *,
        candidate_items: list[dict[str, Any]],
        processor_config: dict[str, Any] | None,
        preferred_llm: Any,
        mode: str,
        trigger_reason: str | None,
        provider_limit: int | None,
        prompt_budget: int | None,
        custom_instructions: str | None = None,
        active_user_prompt: str | None = None,
        active_origin_request: CompactionOriginRequest | None = None,
        main_prefix_messages: Sequence[Message] | None = None,
        persistence_source_messages: Sequence[Message] | None = None,
        db: Any = None,
    ) -> tuple[
        list[tuple[int | None, str, Any]],
        list[dict[str, Any]],
        CompactionSummaryInvocation | None,
    ]:
        if not candidate_items:
            return [], [], None

        candidate_messages = [cls._message_from_compaction_candidate(item) for item in candidate_items]
        blocked, span_ends = committed_span_boundaries(candidate_messages)
        if span_ends:
            # A block's logical cutoff belongs to the selection, not to an individual tool row.
            candidate_items = [
                {**item, "actual_order": span_ends[id(message)]} if id(message) in span_ends else item
                for item, message in zip(candidate_items, candidate_messages, strict=True)
            ]
        byte_cut = trigger_reason == 'pre_call_request_bytes'
        # Byte cuts start at the logical head. A partial occurrence looks
        # falsely complete when inspected only inside the protected ceiling.
        repair_history = [
            message for message in (main_prefix_messages if byte_cut and main_prefix_messages else candidate_messages)
            if not is_compaction_summary_prompt_message(message) and not (byte_cut and message.role == 'system')
        ]
        split_endpoints: set[int] | None = None
        smallest_capacity_failure: CompactionSummaryCapacityExhausted | None = None
        # Frame extraction and encoding are real work even for a local probe.
        # Try adjacent closed cuts first, then back off toward the smallest.
        byte_probes = 0
        next_size = len(candidate_items)
        for prefix_len in range(len(candidate_items), 0, -1):
            if prefix_len > next_size:
                continue
            prefix_items = candidate_items[:prefix_len]
            prefix_messages = candidate_messages[:prefix_len]
            endpoint_role = serialize_compaction_role(prefix_items[-1].get("role"))
            if endpoint_role not in {"assistant", "tool"} or id(prefix_messages[-1]) in blocked:
                continue

            closed_prefix, pending_tool_ids = cls._resolve_closed_active_summary_refresh_window(prefix_messages)
            if pending_tool_ids or len(closed_prefix) != len(prefix_messages):
                continue

            repair_cutoff = sum(
                1
                for message in prefix_messages
                if not is_compaction_summary_prompt_message(message)
            )
            if repair_cutoff <= 0:
                continue
            repaired_cutoff = repair_auto_cutoff_for_tool_turn_boundary(
                history_window=repair_history,
                cutoff_order=repair_cutoff,
            )
            if repaired_cutoff != repair_cutoff:
                continue

            if split_endpoints is None:
                split_endpoints = split_projection_endpoints(
                    persistence_source_messages or main_prefix_messages or candidate_messages, candidate_messages,
                )
            if id(prefix_messages[-1]) in split_endpoints:
                continue

            prefix_rows = [
                (item.get("actual_order"), item.get("role"), item.get("content"))
                for item in prefix_items
            ]
            # Main-call limits are intentionally not summary-capacity owners.
            _ = provider_limit, prompt_budget
            invocation = build_compaction_summary_invocation(
                rows=prefix_rows,
                candidate_items=prefix_items,
                processor_config=processor_config,
                llm=preferred_llm,
                mode=mode,
                trigger_reason=trigger_reason,
                custom_instructions=custom_instructions,
                active_user_prompt=active_user_prompt,
                active_origin_request=active_origin_request,
                main_prefix_messages=main_prefix_messages,
                db=db,
            )
            if not invocation.admissible:
                smallest_capacity_failure = CompactionSummaryCapacityExhausted(invocation)
                continue
            # The provider image derivative can exceed capacity even when the
            # exact source references fit. Select against the request we will send.
            request = await prepare_compaction_summary_request(
                invocation, processor_config=processor_config,
            )
            if request.admissible:
                if byte_cut:
                    from kait_os_main.core.llm_direct.stream_admission import (
                        declares_local_admission, measure_stream_request,
                    )

                    size = await measure_stream_request(request.llm, list(request.prompt_messages))
                    if size is None:
                        # An unavailable probe is not a successful measurement. Only
                        # a separately bound, capacity-checked provider without a
                        # local envelope contract can use its normal token gate.
                        if (request.summary_llm_source != 'bound' or declares_local_admission(request.llm)
                                or type(request.input_budget) is not int or request.input_budget <= 0):
                            return [], [], None
                    elif size.actual > size.limit:
                        byte_probes += 1
                        if byte_probes >= 8:
                            break
                        if byte_probes >= 3:
                            next_size = max(2, prefix_len // 2)
                        continue
                if request is not invocation:
                    invocation = replace(invocation, prepared_request=request)
                return prefix_rows, prefix_items, invocation
            smallest_capacity_failure = CompactionSummaryCapacityExhausted(request)

        if smallest_capacity_failure is not None and not byte_cut:
            raise smallest_capacity_failure
        return [], [], None

    async def _try_refresh_active_summary_overflow(
        self,
        *,
        session_id: UUID,
        ai_instance_id: UUID,
        messages: list[Message],
        history_window: list[Message],
        prompt_source_messages: list[Message],
        preferred_llm: Any | None,
        processor_config: dict[str, Any] | None,
        provider_limit: int | None,
        prompt_budget: int | None,
        trigger_reason: str | None,
        compaction_gate: str,
        db_session: AsyncSession | None = None,
        user_id: UUID | None = None,
        runtime_planning_state: dict[str, Any] | None = None,
        summary_retry_callback: CompactionSummaryRetryCallback | None = None,
    ) -> SessionAutoCompactionResult | None:
        projected_history_window = list(history_window)
        latest_summary_index = self._latest_active_summary_index(projected_history_window)
        if latest_summary_index < 0:
            return None

        active_runtime_planning_state = await self._load_runtime_planning_state(
            db_session=db_session,
            user_id=user_id,
            session_id=session_id,
            runtime_planning_state=runtime_planning_state,
        )
        refresh_window = projected_history_window[latest_summary_index:]
        refresh_window, pending_tool_ids = self._resolve_closed_active_summary_refresh_window(refresh_window)
        if (
            should_require_post_summary_tail_for_active_refresh(trigger_reason)
            and len(refresh_window) <= 1
        ):
            self._log_auto_compaction_skip(
                reason="active_summary_refresh_no_tail",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
                details={
                    "latest_summary_index": latest_summary_index,
                    "refresh_window_len": len(projected_history_window[latest_summary_index:]),
                    "safe_refresh_window_len": len(refresh_window),
                },
            )
            return None
        if pending_tool_ids:
            details = {
                "pending_tool_ids": pending_tool_ids,
                "latest_summary_index": latest_summary_index,
                "refresh_window_len": len(projected_history_window[latest_summary_index:]),
                "safe_refresh_window_len": len(refresh_window),
            }
            if len(refresh_window) <= 1:
                self._log_auto_compaction_skip(
                    reason="active_summary_refresh_open_tool_turn",
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    compaction_gate=compaction_gate,
                    trigger_reason=trigger_reason,
                    details=details,
                )
                return None
            logger.info(
                "[SessionCompaction] Active summary refresh limited to closed prefix: %s",
                details,
            )
        candidate_rows: list[tuple[int | None, str, Any]] = []
        candidate_items: list[dict[str, Any]] = []
        snapshot_cutoff_order: int | None = None
        for message in refresh_window:
            actual_order = self._resolve_compaction_actual_order(message, snapshot_cutoff_order)
            if compaction_gate == 'request_bytes' and is_compaction_summary_prompt_message(message):
                # A persisted summary can sit physically AFTER its retained tail.
                actual_order = self._resolve_compaction_actual_order_from_boundary(message)
            role = serialize_compaction_role(getattr(message, "role", "assistant"))
            content = getattr(message, "content", [])
            if isinstance(actual_order, int):
                snapshot_cutoff_order = max(snapshot_cutoff_order or actual_order, actual_order)
            candidate_rows.append((actual_order, role, content))
            candidate_items.append(
                {
                    "message": message,
                    "actual_order": actual_order,
                    "role": role,
                    "content": content,
                    "tool_calls": getattr(message, "tool_calls", None),
                    "tool_call_id": getattr(message, "tool_call_id", None),
                    "metadata": dict(getattr(message, "metadata", None) or {}),
                }
            )

        if not candidate_rows:
            return None

        origin_request = self._resolve_compaction_origin_request(
            candidate_rows=candidate_rows,
            candidate_items=candidate_items,
            history_window=prompt_source_messages,
            fallback_history_window=history_window,
        )
        original_user_prompt = origin_request.content if origin_request else None
        candidate_rows, candidate_items, summary_invocation = await self._select_max_admissible_closed_summary_prefix(
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason=trigger_reason,
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
            active_user_prompt=original_user_prompt,
            active_origin_request=origin_request,
            main_prefix_messages=prompt_source_messages,
            persistence_source_messages=messages if compaction_gate == 'request_bytes' else history_window,
        )
        if not candidate_items:
            self._log_auto_compaction_skip(
                reason="summary_prompt_no_admissible_closed_prefix",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
            )
            return None
        refresh_window = [self._message_from_compaction_candidate(item) for item in candidate_items]
        snapshot_orders = [
            int(item["actual_order"])
            for item in candidate_items
            if isinstance(item.get("actual_order"), int)
        ]
        if snapshot_orders:
            snapshot_cutoff_order = max(snapshot_orders)
        unchecked_delegated_workers = self._collect_preloaded_unchecked_delegated_workers_for_footer(
            candidate_items=candidate_items,
        )

        active_prompt_compaction_count = self._count_active_prompt_compactions(
            messages,
            origin_request,
        ) + 1
        try:
            summary_for_model = await create_compaction_summary_text(
                rows=candidate_rows,
                candidate_items=candidate_items,
                llm=preferred_llm,
                mode=COMPACTION_MODE_AUTO,
                trigger_reason=trigger_reason,
                processor_config=processor_config,
                compaction_session_id=session_id,
                active_user_prompt=original_user_prompt,
                active_origin_request=origin_request,
                unchecked_delegated_workers=unchecked_delegated_workers,
                provider_limit=provider_limit,
                prompt_budget=prompt_budget,
                invocation=summary_invocation,
                retry_callback=summary_retry_callback,
                progress=self.summary_progress,
            )
            summary_for_model, preserved_state = self._finalize_summary_payload(
                summary_text=summary_for_model,
                candidate_items=candidate_items,
                processor_config=processor_config,
                preferred_llm=preferred_llm,
                runtime_planning_state=active_runtime_planning_state,
                summary_model_name=summary_invocation.model_name if summary_invocation else None,
            )
        except CompactionSummaryCapacityExhausted as exc:
            self._log_auto_compaction_skip(
                reason=exc.reason,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
                details={
                    **exc.as_diagnostic(),
                    "candidate_rows": len(candidate_rows),
                    "snapshot_cutoff_order": snapshot_cutoff_order,
                },
            )
            raise
        except CompactionSummaryGenerationError as exc:
            self._log_auto_compaction_skip(
                reason=f"summary_generation_failed:{exc.reason}",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
                details={
                    **{
                        key: value
                        for key, value in exc.as_diagnostic().items()
                        if key != "reason"
                    },
                    "summary_failure_reason": exc.reason,
                    "candidate_rows": len(candidate_rows),
                    "snapshot_cutoff_order": snapshot_cutoff_order,
                },
            )
            raise
        snapshot_id = uuid4()
        created_at = datetime.now(timezone.utc)
        summary_message = mark_runtime_owned_session_compaction_summary(
            Message(
                role="user",
                content=build_compaction_summary_content_parts(
                    str(summary_for_model or "").strip(),
                    original_user_prompt=original_user_prompt,
                    origin_request=origin_request,
                    preserved_state=preserved_state,
                ),
                metadata=build_compaction_summary_payload_metadata(
                    mode=COMPACTION_MODE_AUTO,
                    cutoff_order=snapshot_cutoff_order or 0,
                    snapshot_id=str(snapshot_id),
                    active_prompt_compaction_count=active_prompt_compaction_count,
                ),
            )
        )
        insertion_index: int | None = None
        refresh_window_ids = {id(message) for message in refresh_window}
        for index, message in enumerate(messages):
            if id(message) in refresh_window_ids:
                insertion_index = index + 1
        if insertion_index is None:
            return None
        messages.insert(insertion_index, summary_message)

        ratio = resolve_compaction_recovery_target_ratio(processor_config)
        target_prompt_budget = self._compute_target_prompt_budget(
            ratio=ratio,
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
        )
        self._log_auto_compaction_applied(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            compaction_gate=compaction_gate or "overflow",
            trigger_reason=trigger_reason,
            details={
                "reason": "active_summary_refresh",
                "candidate_rows": len(candidate_rows),
                "snapshot_cutoff_order": snapshot_cutoff_order,
                "message_count_after": len(messages),
                "snapshot_id": str(snapshot_id),
                "target_prompt_budget": target_prompt_budget,
                "active_prompt_compaction_count": active_prompt_compaction_count,
            },
        )
        return SessionAutoCompactionResult(
            snapshot_id=snapshot_id,
            cutoff_message_order=snapshot_cutoff_order or 0,
            created_at=created_at,
            summary_text=summary_for_model,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            compacted_prompt_messages=len(candidate_rows),
            target_prompt_budget=target_prompt_budget,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason=trigger_reason,
            preserved_state=preserved_state,
            board_projection_descriptors=self._extract_board_projection_descriptors(candidate_items),
            active_prompt_compaction_count=active_prompt_compaction_count,
            summarized_source_messages=tuple(refresh_window),
        )

    async def try_auto_compact_idle_context(
        self,
        *,
        db_session: AsyncSession | None,
        unit_of_work: Any | None = None,
        processor: Any,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        user_id: UUID | None,
        execution_id: UUID | str | None,
        turn_id: UUID | str | None = None,
        preferred_llm: Any | None = None,
    ) -> SessionAutoCompactionResult | None:
        normalized_execution_id = str(execution_id or "").strip()
        processor_type = str(getattr(processor, "processor_type", "") or "").strip().lower()
        if (
            unit_of_work is None
            or processor is None
            or processor_type != "llm"
            or session_id is None
            or ai_instance_id is None
            or user_id is None
            or not normalized_execution_id
        ):
            return None

        processor_config = merge_runtime_processor_config(
            getattr(processor, "config", None),
            llm=preferred_llm,
        )
        runtime_planning_state = None
        if db_session is not None:
            repo = MessageRepository(db_session)
            durable_history_payload = await repo.get_session_history(
                session_id=session_id,
                limit=None,
                include_multimodal=True,
                min_message_order=None,
            )
        else:
            async with unit_of_work.open("orchestration.idle_compaction_load") as load_db:
                repo = MessageRepository(load_db)
                durable_history_payload = await repo.get_session_history(
                    session_id=session_id,
                    limit=None,
                    include_multimodal=True,
                    min_message_order=None,
                )
                runtime_planning_state = await self._load_runtime_planning_state(
                    db_session=load_db,
                    user_id=user_id,
                    session_id=session_id,
                )
        history_limit = self._resolve_idle_history_limit(processor)
        history_payload = build_model_visible_history_payload(
            durable_history_payload,
            limit=history_limit,
        )
        messages, _has_multimodal = convert_history_payload_to_messages(history_payload)
        if not messages:
            self._log_auto_compaction_skip(
                reason="idle_history_empty",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate="idle",
                trigger_reason="metabolic_idle",
            )
            return None

        token_budget_manager = SessionCompactionBudgetManager()
        model_name = self._resolve_idle_compaction_model_name(processor_config)
        input_limit = token_budget_manager.resolve_input_token_limit(processor_config)
        output_reserve = token_budget_manager.resolve_output_reserve(processor_config) or 0
        prompt_budget = token_budget_manager.resolve_prompt_budget(
            processor_config,
            input_limit=input_limit,
            reserve=output_reserve,
        )
        if not isinstance(prompt_budget, int) or prompt_budget <= 0:
            self._log_auto_compaction_skip(
                reason="idle_prompt_budget_unresolved",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate="idle",
                trigger_reason="metabolic_idle",
            )
            return None

        decision = resolve_auto_compaction_trigger_decision(
            token_budget_manager=token_budget_manager,
            processor_config=processor_config,
            model_name=model_name,
            messages=messages,
            ensure_prompt_token_counter=token_budget_manager.ensure_prompt_token_counter,
            resolve_output_reserve=token_budget_manager.resolve_output_reserve,
            prompt_budget=prompt_budget,
            messages_already_projected=True,
        )

        compaction_gate = "threshold"
        trigger_reason: str | None = None
        if decision is not None and getattr(decision, "trigger_kind", None) != "on_turn_end":
            trigger_reason = build_auto_compaction_trigger_reason(
                prefix="metabolic_idle",
                decision=decision,
            )
        else:
            token_counter = token_budget_manager.ensure_prompt_token_counter(model_name)
            token_cache = token_budget_manager.get_token_cache()
            current_prompt_tokens = token_cache.count_messages_tokens(messages, token_counter)
            if not isinstance(current_prompt_tokens, int) or current_prompt_tokens <= prompt_budget:
                self._log_auto_compaction_skip(
                    reason="idle_below_threshold",
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    compaction_gate="idle",
                    trigger_reason="metabolic_idle",
                    details={
                        "prompt_tokens": current_prompt_tokens,
                        "prompt_budget": prompt_budget,
                    },
                )
                return None
            compaction_gate = "overflow"
            trigger_reason = f"metabolic_idle_over_budget:{current_prompt_tokens}/{prompt_budget}"

        auto_compaction = await self.try_auto_compact_prompt_overflow(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            messages=messages,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            provider_limit=prompt_budget,
            prompt_budget=prompt_budget,
            trigger_reason=trigger_reason,
            compaction_gate=compaction_gate,
            db_session=db_session,
            user_id=user_id,
            runtime_planning_state=runtime_planning_state,
        )
        if auto_compaction is None:
            return None

        await commit_compaction_summary_adoption(
            unit_of_work=unit_of_work,
            execution_id=normalized_execution_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            source="session_compaction:metabolic_idle",
            summary_text=str(getattr(auto_compaction, "summary_text", "") or ""),
            original_user_prompt=getattr(auto_compaction, "original_user_prompt", None),
            origin_request=getattr(auto_compaction, "origin_request", None),
            preserved_state=getattr(auto_compaction, "preserved_state", None),
            snapshot_id=str(getattr(auto_compaction, "snapshot_id", "") or ""),
            cutoff_message_order=getattr(auto_compaction, "cutoff_message_order", None),
            mode=str(getattr(auto_compaction, "mode", "") or ""),
            trigger_reason=getattr(auto_compaction, "trigger_reason", None),
            created_at=getattr(auto_compaction, "created_at", None),
            active_prompt_compaction_count=getattr(
                auto_compaction,
                "active_prompt_compaction_count",
                None,
            ),
            generation_diagnostics=getattr(
                auto_compaction,
                "generation_diagnostics",
                None,
            ),
        )
        return auto_compaction

    async def prepare_predictive_compaction_candidate(
        self,
        *,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        execution_id: UUID | str | None,
        process_generation: str | None,
        messages: list[Message],
        processor_config: dict[str, Any] | None,
        preferred_llm: Any | None,
        summary_provider: str,
        provider_limit: int | None,
        prompt_budget: int | None,
        turn_id: UUID | str | None = None,
        boundary_snapshot_id: str | None = None,
        boundary_signature: str | None = None,
        db_session: AsyncSession | None = None,
        user_id: UUID | None = None,
        runtime_planning_state: dict[str, Any] | None = None,
        summary_retry_callback: CompactionSummaryRetryCallback | None = None,
    ) -> CompactionCandidate | None:
        """Generate a process-local candidate without mutating or publishing history."""

        normalized_execution_id = str(execution_id or "").strip()
        normalized_process_generation = str(process_generation or "").strip()
        normalized_provider = str(summary_provider or "").strip().lower()
        if (
            session_id is None
            or ai_instance_id is None
            or not normalized_execution_id
            or not normalized_process_generation
            or not normalized_provider
            or preferred_llm is None
            or len(messages) < 3
        ):
            return None

        projected_messages = project_prompt_messages_for_model(messages)
        if len(projected_messages) < 3:
            return None
        raw_start_idx = 1 if messages and messages[0].role == "system" else 0
        raw_end_idx = len(messages) - 1 if messages and messages[-1].role == "user" else len(messages)
        if any(
            is_compaction_summary_prompt_message(message)
            for message in messages[raw_start_idx:raw_end_idx]
        ):
            # Active-summary refresh already owns this lifecycle; predictive
            # preparation is limited to the initial summary boundary.
            return None

        start_idx = 1 if projected_messages[0].role == "system" else 0
        end_idx = (
            len(projected_messages) - 1
            if projected_messages[-1].role == "user"
            else len(projected_messages)
        )
        history_window = projected_messages[start_idx:end_idx]
        working_items: list[dict[str, Any]] = []
        working_order = 0
        for message in history_window:
            if is_compaction_summary_prompt_message(message):
                continue
            working_order += 1
            working_items.append(
                {
                    "message": message,
                    "working_order": working_order,
                    "actual_order": extract_history_order_from_prompt_message(message),
                    "role": serialize_compaction_role(getattr(message, "role", "assistant")),
                    "content": getattr(message, "content", []),
                    "tool_calls": getattr(message, "tool_calls", None),
                    "tool_call_id": getattr(message, "tool_call_id", None),
                    "metadata": dict(getattr(message, "metadata", None) or {}),
                }
            )
        if not working_items:
            return None

        compaction_config = resolve_session_compaction_config(processor_config)
        bounds = compute_auto_compaction_bounds(
            working_items=working_items,
            retention_window=compaction_config.retention_window,
            eviction_window=compaction_config.eviction_window,
        )
        if bounds is None:
            return None
        start_order, cutoff_order = bounds
        cutoff_order = repair_auto_cutoff_for_tool_turn_boundary(
            history_window=history_window,
            cutoff_order=cutoff_order,
        )
        if cutoff_order < start_order:
            return None
        candidate_items = [
            item
            for item in working_items
            if start_order <= item["working_order"] <= cutoff_order
        ]
        if not candidate_items:
            return None
        candidate_rows = [
            (item["actual_order"], item["role"], item["content"])
            for item in candidate_items
        ]
        origin_request = self._resolve_compaction_origin_request(
            candidate_rows=candidate_rows,
            candidate_items=candidate_items,
            history_window=projected_messages,
            fallback_history_window=messages,
        )
        original_user_prompt = origin_request.content if origin_request else None
        candidate_rows, candidate_items, summary_invocation = await self._select_max_admissible_closed_summary_prefix(
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason="predictive_candidate_prepare",
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
            active_user_prompt=original_user_prompt,
            active_origin_request=origin_request,
            main_prefix_messages=projected_messages,
            persistence_source_messages=messages,
        )
        if not candidate_items or summary_invocation is None:
            return None

        summary_for_model = await create_compaction_summary_text(
            rows=candidate_rows,
            candidate_items=candidate_items,
            llm=preferred_llm,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason="predictive_candidate_prepare",
            processor_config=processor_config,
            compaction_session_id=session_id,
            active_user_prompt=original_user_prompt,
            active_origin_request=origin_request,
            unchecked_delegated_workers=self._collect_preloaded_unchecked_delegated_workers_for_footer(
                candidate_items=candidate_items,
            ),
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
            invocation=summary_invocation,
            retry_callback=summary_retry_callback,
        )
        active_runtime_planning_state = await self._load_runtime_planning_state(
            db_session=db_session,
            user_id=user_id,
            session_id=session_id,
            runtime_planning_state=runtime_planning_state,
        )
        summary_for_model, preserved_state = self._finalize_summary_payload(
            summary_text=summary_for_model,
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            summary_model_name=summary_invocation.model_name if summary_invocation else None,
            runtime_planning_state=active_runtime_planning_state,
        )
        candidate_messages = [
            self._message_from_compaction_candidate(item) for item in candidate_items
        ]
        actual_orders = [
            int(item["actual_order"])
            for item in candidate_items
            if isinstance(item.get("actual_order"), int)
        ]
        snapshot_cutoff_order = (
            max(actual_orders)
            if actual_orders
            else int(candidate_items[-1]["working_order"])
        )
        generation = build_compaction_candidate_generation_fingerprint(
            summary_provider=normalized_provider,
            summary_model=str(summary_invocation.model_name or "unknown"),
            summary_config=processor_config or {},
            invocation_messages=summary_invocation.prompt_messages,
            prompt_schema_version=COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
        )
        source_cut = CompactionSourceCut(
            session_id=str(session_id),
            ai_instance_id=str(ai_instance_id),
            execution_id=normalized_execution_id,
            process_generation=normalized_process_generation,
            turn_id=str(turn_id or "").strip() or None,
            boundary_snapshot_id=str(boundary_snapshot_id or "").strip() or None,
            boundary_signature=str(boundary_signature or "").strip() or None,
            prompt_digest=build_compaction_source_prompt_digest(candidate_messages),
            cutoff_message_order=snapshot_cutoff_order,
            source_message_count=len(candidate_messages),
        )
        identity = build_compaction_candidate_identity(
            source_cut=source_cut,
            generation=generation,
            trigger_class="pre_call_threshold",
            mode=COMPACTION_MODE_AUTO,
        )
        active_prompt_compaction_count = self._count_active_prompt_compactions(
            messages,
            origin_request,
        ) + 1
        ratio = resolve_compaction_recovery_target_ratio(processor_config)
        return CompactionCandidate(
            identity=identity,
            summary_text=summary_for_model,
            created_at=datetime.now(timezone.utc),
            compacted_prompt_messages=len(candidate_messages),
            source_message_digests=build_compaction_source_message_digests(
                candidate_messages
            ),
            materialization=build_compaction_candidate_materialization(
                original_user_prompt=original_user_prompt,
                origin_request=origin_request,
                preserved_state=preserved_state,
                board_projection_descriptors=self._extract_board_projection_descriptors(
                    candidate_items
                ),
                active_prompt_compaction_count=active_prompt_compaction_count,
            ),
            target_prompt_budget=self._compute_target_prompt_budget(
                ratio=ratio,
                provider_limit=provider_limit,
                prompt_budget=prompt_budget,
            ),
        )

    async def _try_finalize_predictive_compaction_candidate(
        self,
        *,
        candidate: CompactionCandidate,
        session_id: UUID,
        ai_instance_id: UUID,
        execution_id: UUID | str | None,
        process_generation: str | None,
        turn_id: UUID | str | None,
        boundary_snapshot_id: str | None,
        boundary_signature: str | None,
        summary_provider: str | None,
        candidate_items: list[dict[str, Any]],
        main_prefix_messages: Sequence[Message],
        origin_request: CompactionOriginRequest | None,
        runtime_planning_state: dict[str, Any] | None,
        processor_config: dict[str, Any] | None,
        preferred_llm: Any,
        provider_limit: int | None,
        prompt_budget: int | None,
        summary_retry_callback: CompactionSummaryRetryCallback | None,
    ) -> tuple[str, dict[str, Any] | None] | None:
        source_cut = candidate.identity.source_cut
        normalized_provider = str(summary_provider or "").strip().lower()
        if (
            source_cut.session_id != str(session_id)
            or source_cut.ai_instance_id != str(ai_instance_id)
            or source_cut.execution_id != str(execution_id or "").strip()
            or source_cut.process_generation != str(process_generation or "").strip()
            or source_cut.turn_id != (str(turn_id or "").strip() or None)
            or source_cut.boundary_snapshot_id
            != (str(boundary_snapshot_id or "").strip() or None)
            or source_cut.boundary_signature
            != (str(boundary_signature or "").strip() or None)
            or candidate.identity.mode != COMPACTION_MODE_AUTO
            or candidate.identity.generation.prompt_schema_version
            != COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION
            or candidate.identity.generation.summary_provider != normalized_provider
            or candidate.identity.generation.summary_config_digest
            != digest_compaction_candidate_value(processor_config or {})
        ):
            return None

        current_messages = [
            self._message_from_compaction_candidate(item) for item in candidate_items
        ]
        if not compaction_candidate_matches_source_prefix(candidate, current_messages):
            return None
        base_count = candidate.compacted_prompt_messages
        base_items = candidate_items[:base_count]
        base_rows = [
            (item.get("actual_order"), item.get("role"), item.get("content"))
            for item in base_items
        ]
        base_actual_orders = [
            int(item["actual_order"])
            for item in base_items
            if isinstance(item.get("actual_order"), int)
        ]
        if base_actual_orders and max(base_actual_orders) != source_cut.cutoff_message_order:
            return None

        materialization = candidate.materialization
        current_origin_payload = (
            serialize_compaction_candidate_payload(origin_request)
            if origin_request is not None
            else None
        )
        if (
            materialization.origin_request_payload != current_origin_payload
            or materialization.original_user_prompt
            != (origin_request.content if origin_request else None)
        ):
            return None

        try:
            base_invocation = build_compaction_summary_invocation(
                rows=base_rows,
                candidate_items=base_items,
                processor_config=processor_config,
                llm=preferred_llm,
                mode=COMPACTION_MODE_AUTO,
                trigger_reason="predictive_candidate_prepare",
                active_user_prompt=materialization.original_user_prompt,
                active_origin_request=origin_request,
                # Rebuild the same shared head as preparation, but from live history:
                # a changed prefix must still invalidate the invocation digest.
                main_prefix_messages=main_prefix_messages,
            )
        except Exception:
            return None
        if (
            str(base_invocation.model_name or "unknown")
            != candidate.identity.generation.summary_model
            or build_compaction_source_prompt_digest(base_invocation.prompt_messages)
            != candidate.identity.generation.invocation_digest
        ):
            return None

        tail_items = candidate_items[base_count:]
        summary_for_model = candidate.summary_text
        if tail_items:
            provisional_message = Message(
                role="user",
                content=build_compaction_summary_content_parts(
                    candidate.summary_text,
                    original_user_prompt=materialization.original_user_prompt,
                    origin_request=origin_request,
                    preserved_state=deserialize_compaction_candidate_payload(
                        materialization.preserved_state_payload
                    ),
                ),
                metadata={
                    "session_compaction_candidate_base": True,
                    "session_compaction_candidate_id": candidate.identity.candidate_id,
                },
            )
            finalize_items = [
                {
                    "message": provisional_message,
                    "actual_order": source_cut.cutoff_message_order,
                    "role": "user",
                    "content": provisional_message.content,
                    "tool_calls": None,
                    "tool_call_id": None,
                    "metadata": dict(provisional_message.metadata or {}),
                },
                *tail_items,
            ]
            finalize_rows = [
                (item.get("actual_order"), item.get("role"), item.get("content"))
                for item in finalize_items
            ]
            try:
                finalize_invocation = build_compaction_summary_invocation(
                    rows=finalize_rows,
                    candidate_items=finalize_items,
                    processor_config=processor_config,
                    llm=preferred_llm,
                    mode=COMPACTION_MODE_AUTO,
                    trigger_reason="predictive_candidate_tail_finalize",
                    active_user_prompt=materialization.original_user_prompt,
                    active_origin_request=origin_request,
                )
                if not finalize_invocation.admissible:
                    return None
                summary_for_model = await create_compaction_summary_text(
                    rows=finalize_rows,
                    candidate_items=finalize_items,
                    llm=preferred_llm,
                    mode=COMPACTION_MODE_AUTO,
                    trigger_reason="predictive_candidate_tail_finalize",
                    processor_config=processor_config,
                    compaction_session_id=session_id,
                    active_user_prompt=materialization.original_user_prompt,
                    active_origin_request=origin_request,
                    unchecked_delegated_workers=self._collect_preloaded_unchecked_delegated_workers_for_footer(
                        candidate_items=candidate_items,
                    ),
                    provider_limit=provider_limit,
                    prompt_budget=prompt_budget,
                    invocation=finalize_invocation,
                    retry_callback=summary_retry_callback,
                    progress=self.summary_progress,
                )
            except Exception:
                logger.info(
                    "[SessionCompaction] Predictive tail finalization missed; using full-summary fallback.",
                    exc_info=True,
                )
                return None

        return self._finalize_summary_payload(
            summary_text=summary_for_model,
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            summary_model_name=base_invocation.model_name,
            runtime_planning_state=runtime_planning_state,
        )

    async def try_auto_compact_prompt_overflow(
        self,
        *,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        messages: list[Message],
        processor_config: dict[str, Any] | None,
        preferred_llm: Any | None,
        provider_limit: int | None,
        prompt_budget: int | None,
        trigger_reason: str | None,
        compaction_gate: str = "overflow",
        db_session: AsyncSession | None = None,
        user_id: UUID | None = None,
        runtime_planning_state: dict[str, Any] | None = None,
        summary_retry_callback: CompactionSummaryRetryCallback | None = None,
        predictive_candidate: CompactionCandidate | None = None,
        predictive_execution_id: UUID | str | None = None,
        predictive_process_generation: str | None = None,
        predictive_turn_id: UUID | str | None = None,
        predictive_boundary_snapshot_id: str | None = None,
        predictive_boundary_signature: str | None = None,
        predictive_summary_provider: str | None = None,
    ) -> SessionAutoCompactionResult | None:
        if session_id is None or ai_instance_id is None:
            self._log_auto_compaction_skip(
                reason="missing_identity",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
            )
            return None
        if not messages or len(messages) < 3:
            self._log_auto_compaction_skip(
                reason="insufficient_messages",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=compaction_gate,
                trigger_reason=trigger_reason,
                details={"message_count": len(messages) if isinstance(messages, list) else 0},
            )
            return None
        normalized_gate = str(compaction_gate or "").strip().lower()
        projected_messages = project_prompt_messages_for_model(messages)
        raw_has_leading_system = bool(messages) and messages[0].role == "system"
        raw_has_trailing_user = bool(messages) and messages[-1].role == "user"
        raw_start_idx = 1 if raw_has_leading_system else 0
        raw_end_idx = len(messages) - 1 if raw_has_trailing_user else len(messages)
        raw_history_window = messages[raw_start_idx:raw_end_idx]
        active_runtime_planning_state = await self._load_runtime_planning_state(
            db_session=db_session,
            user_id=user_id,
            session_id=session_id,
            runtime_planning_state=runtime_planning_state,
        )
        if not projected_messages or len(projected_messages) < 3:
            self._log_auto_compaction_skip(
                reason="insufficient_projected_messages",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "message_count": len(messages),
                    "projected_message_count": len(projected_messages),
                },
            )
            return None
        has_leading_system = projected_messages[0].role == "system"
        has_trailing_user = projected_messages[-1].role == "user"
        start_idx = 1 if has_leading_system else 0
        end_idx = len(projected_messages) - 1 if has_trailing_user else len(projected_messages)
        history_window = projected_messages[start_idx:end_idx]
        byte_cut = normalized_gate == 'request_bytes' and trigger_reason == 'pre_call_request_bytes'
        if byte_cut:
            # Work from the logical projection only, including the last user.
            # Never fall through to ordinary eviction when refresh is unsafe.
            history_window = self._request_byte_summary_window(projected_messages[start_idx:])
            if any(is_compaction_summary_prompt_message(m) for m in history_window):
                return await self._try_refresh_active_summary_overflow(
                    session_id=session_id, ai_instance_id=ai_instance_id, messages=messages,
                    history_window=history_window, prompt_source_messages=projected_messages,
                    preferred_llm=preferred_llm, processor_config=processor_config,
                    provider_limit=provider_limit, prompt_budget=prompt_budget,
                    trigger_reason=trigger_reason, compaction_gate=normalized_gate,
                    db_session=db_session, user_id=user_id, runtime_planning_state=active_runtime_planning_state,
                    summary_retry_callback=summary_retry_callback,
                )
        if not history_window:
            self._log_auto_compaction_skip(
                reason="empty_history_window",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
            )
            return None
        has_active_summary = any(is_compaction_summary_prompt_message(message) for message in raw_history_window)
        refresh_active_summary = should_refresh_active_summary_compaction(trigger_reason)
        working_items: list[dict[str, Any]] = []
        working_order = 0
        for msg in history_window:
            if is_compaction_summary_prompt_message(msg):
                continue
            working_order += 1
            order = extract_history_order_from_prompt_message(msg)
            metadata = dict(getattr(msg, "metadata", None) or {})
            role = serialize_compaction_role(getattr(msg, "role", "assistant"))
            content = getattr(msg, "content", [])
            working_items.append(
                {
                    "message": msg,
                    "working_order": working_order,
                    "actual_order": order,
                    "role": role,
                    "content": content,
                    "tool_calls": getattr(msg, "tool_calls", None),
                    "tool_call_id": getattr(msg, "tool_call_id", None),
                    "metadata": metadata,
                }
            )
        if not working_items:
            if refresh_active_summary and has_active_summary:
                refreshed = await self._try_refresh_active_summary_overflow(
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    messages=messages,
                    history_window=raw_history_window,
                    prompt_source_messages=projected_messages,
                    preferred_llm=preferred_llm,
                    processor_config=processor_config,
                    provider_limit=provider_limit,
                    prompt_budget=prompt_budget,
                    trigger_reason=trigger_reason,
                    compaction_gate=normalized_gate,
                    db_session=db_session,
                    user_id=user_id,
                    runtime_planning_state=active_runtime_planning_state,
                    summary_retry_callback=summary_retry_callback,
                )
                if refreshed is not None:
                    return refreshed
                if self._active_summary_refresh_stopped():
                    return None
            self._log_auto_compaction_skip(
                reason="no_compactable_working_items",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
            )
            return None
        working_role_counts = summarize_compaction_roles(working_items)
        compaction_config = resolve_session_compaction_config(processor_config)
        retention_window = compaction_config.retention_window
        eviction_window = compaction_config.eviction_window
        force_full_recovery = should_force_full_recovery_compaction(trigger_reason)
        effective_eviction_window = None if force_full_recovery else eviction_window
        if refresh_active_summary and has_active_summary:
            refreshed = await self._try_refresh_active_summary_overflow(
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                messages=messages,
                history_window=raw_history_window,
                prompt_source_messages=projected_messages,
                preferred_llm=preferred_llm,
                processor_config=processor_config,
                provider_limit=provider_limit,
                prompt_budget=prompt_budget,
                trigger_reason=trigger_reason,
                compaction_gate=normalized_gate,
                db_session=db_session,
                user_id=user_id,
                runtime_planning_state=active_runtime_planning_state,
                summary_retry_callback=summary_retry_callback,
            )
            if refreshed is not None:
                return refreshed
            if self._active_summary_refresh_stopped():
                return None
        # Include earlier instructions in the material being summarized too:
        # the logical cutoff would otherwise expel them without ever reading them.
        bounds = (1, len(working_items)) if byte_cut else compute_auto_compaction_bounds(
            working_items=working_items,
            retention_window=retention_window,
            eviction_window=effective_eviction_window,
        )
        if bounds is None:
            if refresh_active_summary and has_active_summary:
                refreshed = await self._try_refresh_active_summary_overflow(
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    messages=messages,
                    history_window=raw_history_window,
                    prompt_source_messages=projected_messages,
                    preferred_llm=preferred_llm,
                    processor_config=processor_config,
                    provider_limit=provider_limit,
                    prompt_budget=prompt_budget,
                    trigger_reason=trigger_reason,
                    compaction_gate=normalized_gate,
                    db_session=db_session,
                    user_id=user_id,
                    runtime_planning_state=active_runtime_planning_state,
                    summary_retry_callback=summary_retry_callback,
                )
                if refreshed is not None:
                    return refreshed
                if self._active_summary_refresh_stopped():
                    return None
            self._log_auto_compaction_skip(
                reason="no_compaction_bounds",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "retention_window": retention_window,
                    "eviction_window": eviction_window,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                    # Which of the four declines actually fired.
                    **describe_auto_compaction_bounds(
                        working_items=working_items,
                        retention_window=retention_window,
                        eviction_window=effective_eviction_window,
                    ),
                },
            )
            return None
        start_order, cutoff_order = bounds
        if not byte_cut:
            cutoff_order = repair_auto_cutoff_for_tool_turn_boundary(
                history_window=history_window,
                cutoff_order=cutoff_order,
            )
        if cutoff_order < start_order:
            self._log_auto_compaction_skip(
                reason="cutoff_repair_disabled_compaction",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            return None
        candidate_rows = [
            (item["actual_order"], item["role"], item["content"])
            for item in working_items
            if start_order <= item["working_order"] <= cutoff_order
        ]
        candidate_items = [
            item
            for item in working_items
            if start_order <= item["working_order"] <= cutoff_order
        ]
        if not candidate_rows:
            self._log_auto_compaction_skip(
                reason="empty_candidate_rows",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            return None
        origin_request = self._resolve_compaction_origin_request(
            candidate_rows=candidate_rows,
            candidate_items=candidate_items,
            history_window=projected_messages,
            fallback_history_window=messages,
        )
        original_user_prompt = origin_request.content if origin_request else None
        candidate_rows, candidate_items, summary_invocation = await self._select_max_admissible_closed_summary_prefix(
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason=trigger_reason,
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
            active_user_prompt=original_user_prompt,
            active_origin_request=origin_request,
            main_prefix_messages=projected_messages,
            persistence_source_messages=messages,
        )
        if not candidate_items:
            self._log_auto_compaction_skip(
                reason="summary_prompt_no_admissible_closed_prefix",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            return None
        candidate_messages = [self._message_from_compaction_candidate(item) for item in candidate_items]
        cutoff_order = int(candidate_items[-1]["working_order"])
        actual_orders = [
            int(item["actual_order"])
            for item in candidate_items
            if isinstance(item.get("actual_order"), int)
        ]
        snapshot_cutoff_order = max(actual_orders) if actual_orders else cutoff_order
        unchecked_delegated_workers = self._collect_preloaded_unchecked_delegated_workers_for_footer(
            candidate_items=candidate_items,
        )
        active_prompt_compaction_count = self._count_active_prompt_compactions(
            messages,
            origin_request,
        ) + 1
        try:
            predictive_finalization = None
            if predictive_candidate is not None:
                predictive_finalization = await self._try_finalize_predictive_compaction_candidate(
                    candidate=predictive_candidate,
                    session_id=session_id,
                    ai_instance_id=ai_instance_id,
                    execution_id=predictive_execution_id,
                    process_generation=predictive_process_generation,
                    turn_id=predictive_turn_id,
                    boundary_snapshot_id=predictive_boundary_snapshot_id,
                    boundary_signature=predictive_boundary_signature,
                    summary_provider=predictive_summary_provider,
                    candidate_items=candidate_items,
                    main_prefix_messages=projected_messages,
                    origin_request=origin_request,
                    runtime_planning_state=active_runtime_planning_state,
                    processor_config=processor_config,
                    preferred_llm=preferred_llm,
                    provider_limit=provider_limit,
                    prompt_budget=prompt_budget,
                    summary_retry_callback=summary_retry_callback,
                )
            if predictive_finalization is not None:
                summary_for_model, preserved_state = predictive_finalization
            else:
                summary_for_model = await create_compaction_summary_text(
                    rows=candidate_rows,
                    candidate_items=candidate_items,
                    llm=preferred_llm,
                    mode=COMPACTION_MODE_AUTO,
                    trigger_reason=trigger_reason,
                    processor_config=processor_config,
                    compaction_session_id=session_id,
                    active_user_prompt=original_user_prompt,
                    active_origin_request=origin_request,
                    unchecked_delegated_workers=unchecked_delegated_workers,
                    provider_limit=provider_limit,
                    prompt_budget=prompt_budget,
                    invocation=summary_invocation,
                    retry_callback=summary_retry_callback,
                    progress=self.summary_progress,
                )
                summary_for_model, preserved_state = self._finalize_summary_payload(
                    summary_text=summary_for_model,
                    candidate_items=candidate_items,
                    processor_config=processor_config,
                    preferred_llm=preferred_llm,
                    summary_model_name=summary_invocation.model_name if summary_invocation else None,
                    runtime_planning_state=active_runtime_planning_state,
                )
        except CompactionSummaryCapacityExhausted as exc:
            self._log_auto_compaction_skip(
                reason=exc.reason,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    **exc.as_diagnostic(),
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "candidate_rows": len(candidate_rows),
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            raise
        except CompactionSummaryGenerationError as exc:
            self._log_auto_compaction_skip(
                reason=f"summary_generation_failed:{exc.reason}",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    **{
                        key: value
                        for key, value in exc.as_diagnostic().items()
                        if key != "reason"
                    },
                    "summary_failure_reason": exc.reason,
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "candidate_rows": len(candidate_rows),
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            raise
        snapshot_id = uuid4()
        created_at = datetime.now(timezone.utc)
        compacted_prompt_messages = 0
        compacted_prompt_messages = inject_summary_into_prompt_messages(
            messages=messages,
            compacted_messages=candidate_messages,
            summary_cutoff_order=snapshot_cutoff_order,
            summary_for_model=summary_for_model,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            preserved_state=preserved_state,
            marker_id=snapshot_id,
            created_at=created_at,
            compaction_mode=COMPACTION_MODE_AUTO,
            active_prompt_compaction_count=active_prompt_compaction_count,
        )
        if compacted_prompt_messages <= 0:
            self._log_auto_compaction_skip(
                reason="summary_injection_noop",
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                compaction_gate=normalized_gate,
                trigger_reason=trigger_reason,
                details={
                    "start_order": start_order,
                    "cutoff_order": cutoff_order,
                    "candidate_rows": len(candidate_rows),
                    "working_items": len(working_items),
                    "working_roles": working_role_counts,
                    "effective_eviction_window": effective_eviction_window,
                    "force_full_recovery": force_full_recovery,
                },
            )
            return None
        ratio = resolve_compaction_recovery_target_ratio(processor_config)
        target_prompt_budget = self._compute_target_prompt_budget(
            ratio=ratio,
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
        )
        self._log_auto_compaction_applied(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            compaction_gate=normalized_gate or "overflow",
            trigger_reason=trigger_reason,
            details={
                "start_order": start_order,
                "cutoff_order": cutoff_order,
                "snapshot_cutoff_order": snapshot_cutoff_order,
                "candidate_rows": len(candidate_rows),
                "working_items": len(working_items),
                "working_roles": working_role_counts,
                "effective_eviction_window": effective_eviction_window,
                "force_full_recovery": force_full_recovery,
                "compacted_prompt_messages": compacted_prompt_messages,
                "message_count_after": len(messages),
                "snapshot_id": str(snapshot_id),
                "target_prompt_budget": target_prompt_budget,
                "active_prompt_compaction_count": active_prompt_compaction_count,
            },
        )
        return SessionAutoCompactionResult(
            snapshot_id=snapshot_id,
            cutoff_message_order=snapshot_cutoff_order,
            created_at=created_at,
            summary_text=summary_for_model,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            compacted_prompt_messages=compacted_prompt_messages,
            target_prompt_budget=target_prompt_budget,
            mode=COMPACTION_MODE_AUTO,
            trigger_reason=trigger_reason,
            preserved_state=preserved_state,
            board_projection_descriptors=self._extract_board_projection_descriptors(candidate_items),
            active_prompt_compaction_count=active_prompt_compaction_count,
            summarized_source_messages=tuple(candidate_messages),
        )

    async def compact_session_manually(
        self,
        *,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        messages: list[Message],
        processor_config: dict[str, Any] | None,
        preferred_llm: Any,
        custom_instructions: str | None = None,
        provider_limit: int | None = None,
        prompt_budget: int | None = None,
        db_session: AsyncSession | None = None,
        user_id: UUID | None = None,
        runtime_planning_state: dict[str, Any] | None = None,
    ) -> SessionAutoCompactionResult | None:
        if session_id is None or ai_instance_id is None or not messages or len(messages) < 3:
            return None
        if preferred_llm is None:
            raise ValueError("Manual compaction requires a runnable LLM.")

        active_runtime_planning_state = await self._load_runtime_planning_state(
            db_session=db_session,
            user_id=user_id,
            session_id=session_id,
            runtime_planning_state=runtime_planning_state,
        )
        has_leading_system = messages[0].role == "system"
        has_trailing_user = messages[-1].role == "user"
        start_idx = 1 if has_leading_system else 0
        end_idx = len(messages) - 1 if has_trailing_user else len(messages)
        history_window = messages[start_idx:end_idx]
        if not history_window:
            return None

        working_items: list[dict[str, Any]] = []
        working_order = 0
        for msg in history_window:
            if is_compaction_summary_prompt_message(msg):
                continue
            working_order += 1
            order = extract_history_order_from_prompt_message(msg)
            metadata = dict(getattr(msg, "metadata", None) or {})
            working_items.append(
                {
                    "message": msg,
                    "working_order": working_order,
                    "actual_order": order,
                    "role": serialize_compaction_role(getattr(msg, "role", "assistant")),
                    "content": getattr(msg, "content", []),
                    "tool_calls": getattr(msg, "tool_calls", None),
                    "tool_call_id": getattr(msg, "tool_call_id", None),
                    "metadata": metadata,
                }
            )

        if not working_items:
            return None

        first_assistant_order: int | None = None
        for item in working_items:
            if item.get("role") == "assistant":
                first_assistant_order = int(item["working_order"])
                break
        if first_assistant_order is None:
            return None

        cutoff_order = int(working_items[-1]["working_order"])
        candidate_items = [
            item
            for item in working_items
            if first_assistant_order <= int(item["working_order"]) <= cutoff_order
        ]
        if not candidate_items:
            return None

        candidate_rows = [
            (item["actual_order"], item["role"], item["content"])
            for item in candidate_items
        ]
        origin_request = self._resolve_compaction_origin_request(
            candidate_rows=candidate_rows,
            candidate_items=candidate_items,
            history_window=messages,
        )
        original_user_prompt = origin_request.content if origin_request else None
        candidate_rows, candidate_items, summary_invocation = await self._select_max_admissible_closed_summary_prefix(
            candidate_items=candidate_items,
            processor_config=processor_config,
            preferred_llm=preferred_llm,
            mode=COMPACTION_MODE_MANUAL,
            trigger_reason="manual",
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
            custom_instructions=custom_instructions,
            active_user_prompt=original_user_prompt,
            active_origin_request=origin_request,
            main_prefix_messages=messages,
        )
        if not candidate_items:
            logger.warning(
                "[SessionCompaction] Manual compact skipped: summary_prompt_no_admissible_closed_prefix session=%s ai_instance=%s",
                session_id,
                ai_instance_id,
            )
            return None
        cutoff_order = int(candidate_items[-1]["working_order"])
        active_prompt_compaction_count = self._count_active_prompt_compactions(
            messages,
            origin_request,
        ) + 1
        try:
            summary_for_model = await create_compaction_summary_text(
                rows=candidate_rows,
                candidate_items=candidate_items,
                llm=preferred_llm,
                mode=COMPACTION_MODE_MANUAL,
                trigger_reason="manual",
                processor_config=processor_config,
                compaction_session_id=session_id,
                custom_instructions=custom_instructions,
                active_user_prompt=original_user_prompt,
                active_origin_request=origin_request,
                provider_limit=provider_limit,
                prompt_budget=prompt_budget,
                invocation=summary_invocation,
            )
            summary_for_model, preserved_state = self._finalize_summary_payload(
                summary_text=summary_for_model,
                candidate_items=candidate_items,
                processor_config=processor_config,
                preferred_llm=preferred_llm,
                summary_model_name=summary_invocation.model_name if summary_invocation else None,
                runtime_planning_state=active_runtime_planning_state,
            )
        except CompactionSummaryCapacityExhausted as exc:
            logger.warning(
                "[SessionCompaction] Manual compact failed: %s session=%s ai_instance=%s diagnostic=%s",
                exc.reason,
                session_id,
                ai_instance_id,
                exc.as_diagnostic(),
            )
            raise
        except CompactionSummaryGenerationError as exc:
            logger.warning(
                "[SessionCompaction] Manual compact skipped: summary_generation_failed:%s session=%s ai_instance=%s candidate_rows=%s",
                exc.reason,
                session_id,
                ai_instance_id,
                len(candidate_rows),
            )
            return None
        candidate_messages = [item["message"] for item in candidate_items]
        actual_orders = [
            int(item["actual_order"])
            for item in candidate_items
            if isinstance(item.get("actual_order"), int)
        ]
        snapshot_cutoff_order = max(actual_orders) if actual_orders else cutoff_order
        snapshot_id = uuid4()
        created_at = datetime.now(timezone.utc)
        compacted_prompt_messages = inject_summary_into_prompt_messages(
            messages=messages,
            compacted_messages=candidate_messages,
            summary_cutoff_order=snapshot_cutoff_order,
            summary_for_model=summary_for_model,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            preserved_state=preserved_state,
            marker_id=snapshot_id,
            created_at=created_at,
            compaction_mode=COMPACTION_MODE_MANUAL,
            active_prompt_compaction_count=active_prompt_compaction_count,
        )
        if compacted_prompt_messages <= 0:
            return None

        ratio = resolve_compaction_recovery_target_ratio(processor_config)
        target_prompt_budget = self._compute_target_prompt_budget(
            ratio=ratio,
            provider_limit=provider_limit,
            prompt_budget=prompt_budget,
        )
        return SessionAutoCompactionResult(
            snapshot_id=snapshot_id,
            cutoff_message_order=snapshot_cutoff_order,
            created_at=created_at,
            summary_text=summary_for_model,
            original_user_prompt=original_user_prompt,
            origin_request=origin_request,
            compacted_prompt_messages=compacted_prompt_messages,
            target_prompt_budget=target_prompt_budget,
            mode=COMPACTION_MODE_MANUAL,
            trigger_reason="manual",
            preserved_state=preserved_state,
            board_projection_descriptors=self._extract_board_projection_descriptors(candidate_items),
            active_prompt_compaction_count=active_prompt_compaction_count,
            summarized_source_messages=tuple(candidate_messages),
        )
__all__ = [
    "COMPACTION_MODE_AUTO",
    "COMPACTION_MODE_MANUAL",
    "SessionAutoCompactionResult",
    "SessionCompactionManager",
]
