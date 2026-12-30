"""One provider-overflow recovery phase; raw attempts/correlation stay outer-owned."""
from __future__ import annotations
import logging
from collections.abc import AsyncGenerator
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.processor_termination import (
    ProcessorTerminationClass,
    build_processor_termination_payload,
)
from kait_os_main.core.common.session_compaction_candidate import build_compaction_source_prompt_digest
from kait_os_main.core.common.session_compaction_config import OVERFLOW_RECOVERY_MODE_COMPACTION, OVERFLOW_RECOVERY_MODE_HYBRID, OVERFLOW_RECOVERY_MODE_TRIM
from kait_os_main.core.common.session_compaction_summary import (
    CompactionSummaryCapacityExhausted,
    CompactionSummaryGenerationError,
)
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import projection as overflow_projection
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.hybrid import HybridOverflowRecoveryAdapter
from kait_os_main.core.execution.processor_types.llm import provider_prompt_projection as prompt_projection
from kait_os_main.core.execution.processor_types.llm.oauth_outcomes import OAuthOutcomeRecorder
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption

from kait_os_main.core.execution.processor_types.llm import compaction_presentation
from kait_os_main.core.execution.processor_types.llm.overflow_recovery import hybrid as hybrid_recovery
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.runtime import OverflowRuntime
from kait_os_main.core.execution.processor_types.llm.overflow_recovery.contracts import (
    ProviderOverflowRequest, OverflowPromptState, OverflowHistory,
    OverflowSnapshotBuilder, CompactionTerminalMaterializer,
)
logger = logging.getLogger(f"{__package__.rsplit('.', 1)[0]}.execution_pipeline")


async def recover_provider_overflow(
    *, request: ProviderOverflowRequest, prompt: OverflowPromptState,
    history: OverflowHistory, runtime: OverflowRuntime, oauth_outcomes: OAuthOutcomeRecorder,
    streaming_handler: object, turn_stage_emitter: object | None,
    materialize_terminal: CompactionTerminalMaterializer, build_snapshot: OverflowSnapshotBuilder,
) -> AsyncGenerator[object, None]:
    exc = request.exc
    current_llm = request.current_llm
    current_model_name = request.current_model_name
    current_processor_config = request.current_processor_config
    provider = request.provider
    recovery_mode = request.recovery_mode
    recovery_mode_label = request.recovery_mode_label
    max_retry_on_overflow = request.max_retry_on_overflow
    iteration = request.iteration
    input_limit = request.input_limit
    snapshot_total_tokens = request.snapshot_total_tokens
    processor_name = request.processor_name
    session_id_str = request.session_id_str
    runtime_execution_id = request.execution_id
    runtime_turn_id = request.turn_id
    streaming_enabled = request.streaming_enabled
    messages = history.canonical
    current_turn_messages = history.current_turn
    prompt_projection_state = history.cache
    pre_call_overflow_recovery_state = history.recovery_state
    overflow = runtime.read_budget_manager().extract_prompt_overflow_details(exc)
    reported_limit = overflow.get("limit_tokens") if isinstance(overflow, dict) else None
    # Only a numeric provider ceiling covers the whole request. A configured
    # fallback, like prompt.prompt_budget, is already a base-message budget.
    has_ceiling = type(reported_limit) is int and reported_limit > 0
    no_base_room = has_ceiling and reported_limit <= request.delegated_tail_reserve
    if overflow is None and runtime.read_budget_manager().is_prompt_overflow_error(exc):
        generic_limit = runtime.read_budget_manager().generic_prompt_overflow_limit(
            prompt.prompt_budget if isinstance(prompt.prompt_budget, int) and prompt.prompt_budget > 0 else None,
            current_processor_config,
        )
        if isinstance(generic_limit, int) and generic_limit > 0:
            observed_tokens = (
                snapshot_total_tokens
                if isinstance(snapshot_total_tokens, int) and snapshot_total_tokens > generic_limit
                else generic_limit + 1
            )
            overflow = {"used_tokens": observed_tokens, "limit_tokens": generic_limit}
            logger.warning(
                "[LLMExecutionPipelineService] Generic provider context-window overflow detected without numeric limit; retry_budget=%s retry_budget_source=explicit_config provider_reported_limit=null configured_prompt_budget=%s observed_tokens=%s error=%s",
                generic_limit,
                prompt.prompt_budget,
                observed_tokens,
                exc,
            )
    can_retry = (
        prompt.retry_count < max_retry_on_overflow
        and not request.emitted_any_event
        and isinstance(overflow, dict)
        and not no_base_room
    )
    if not can_retry:
        if (
            not no_base_room
            and recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION
            and isinstance(overflow, dict)
            and not request.emitted_any_event
        ):
            provider_reentry_cycle = int(
                pre_call_overflow_recovery_state.get(
                    "provider_reentry_cycles",
                    0,
                )
                or 0
            ) + 1
            pre_call_overflow_recovery_state[
                "provider_reentry_cycles"
            ] = provider_reentry_cycle
            pre_call_overflow_recovery_state["last_failure"] = (
                "provider_overflow_after_payload_reentry"
                if request.emitted_any_event
                else "provider_overflow_retry_exhausted_reentry"
            )
            logger.warning(
                "[LLMExecutionPipelineService] Provider overflow phase yielded control for wrapper recovery re-entry (provider=%s, model=%s, overflow=%s, emitted_any_event=%s, cycle=%s)",
                provider,
                current_model_name,
                overflow,
                request.emitted_any_event,
                provider_reentry_cycle,
            )
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=str(
                    pre_call_overflow_recovery_state["last_failure"]
                ),
                signature=None,
                recovery_phase="provider_overflow_reentry",
                recovery_cycle=provider_reentry_cycle,
            )
            prompt.exit = "stop"
            return
        await oauth_outcomes.record_failure(
            provider=provider,
            processor_config=current_processor_config,
            model_name=current_model_name,
            exc=exc,
        )
        prompt.exit = "propagate"
        return

    provider_limit = overflow.get("limit_tokens")
    configured_budget = prompt.prompt_budget if isinstance(prompt.prompt_budget, int) and prompt.prompt_budget > 0 else None
    provider_base = reported_limit - request.delegated_tail_reserve if has_ceiling else provider_limit
    recovery_candidates = [
        candidate
        for candidate in (provider_base, configured_budget)
        if isinstance(candidate, int) and candidate > 0
    ]
    recovery_budget = min(recovery_candidates) if recovery_candidates else None
    used_tokens = overflow.get("used_tokens")
    overflow_limit = provider_limit if isinstance(provider_limit, int) and provider_limit > 0 else recovery_budget
    overflow_used = used_tokens if isinstance(used_tokens, int) and used_tokens > 0 else overflow_limit
    if recovery_mode == OVERFLOW_RECOVERY_MODE_COMPACTION:
        trigger_reason = f"provider_prompt_overflow:{overflow_used}/{overflow_limit}"
        session_uuid, ai_instance_uuid = runtime.read_identity(session_id_str)
        if (
            not isinstance(recovery_budget, int)
            or recovery_budget <= 0
            or session_uuid is None
            or ai_instance_uuid is None
        ):
            bridge_budget = recovery_budget
            bridge_diagnostic = None
            if isinstance(bridge_budget, int) and bridge_budget > 0:
                bridged_messages, bridge_diagnostic = (
                    await overflow_projection._build_pre_call_overflow_projection_bridge(
                        read_trim_owner=lambda: runtime.read_budget_manager(),
                        messages=messages,
                        processor_config=current_processor_config,
                        model_name=current_model_name,
                        processor_name=processor_name,
                        iteration=iteration,
                        prompt_budget=bridge_budget,
                        recovery_state=pre_call_overflow_recovery_state,
                        reason="provider_prompt_overflow_identity_bridge",
                    )
                )
                if bridged_messages is not None:
                    prompt.call_messages = bridged_messages
                    prompt.prompt_budget = bridge_budget
                    prompt.prompt_snapshot = await build_snapshot(
                        prompt.prompt_budget,
                        input_limit,
                        snapshot_messages=prompt.call_messages,
                    )
                    prompt.retry_count += 1
                    pre_call_overflow_recovery_state[
                        "last_failure"
                    ] = "provider_overflow_identity_bridge"
                    pre_call_overflow_recovery_state[
                        "last_bridge"
                    ] = bridge_diagnostic
                    prompt.exit = "retry_provider"
                    return
            pre_call_overflow_recovery_state[
                "last_bridge"
            ] = bridge_diagnostic
            recovery_phase = "provider_overflow_identity_reentry"
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=recovery_phase,
                signature=None,
                recovery_phase=recovery_phase,
                recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                    recovery_state=pre_call_overflow_recovery_state,
                    phase=recovery_phase,
                    error=exc,
                ),
            )
            prompt.exit = "stop"
            return

        compaction_processor_config = dict(current_processor_config or {})
        boundary_signature_before = compaction_presentation._build_compaction_boundary_signature(messages)
        compaction_messages_snapshot = runtime_adoption._clone_compaction_messages(messages)
        pre_compaction_current_turn_source_messages = runtime_adoption._clone_compaction_messages(messages)
        auto_compaction = None
        live_compaction_event = None
        adoption_validated = False
        try:
            async with runtime.open_db_phase(
                "processor.overflow_compaction", policy="processor_required_open",
            ) as lease:
                db_session = lease.db_session
                if db_session is not None:
                    from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

                    summary_user_id = await runtime_adoption._resolve_compaction_summary_user_id(
                        db_session=db_session,
                        session_uuid=session_uuid,
                    )
                    compaction_service = SessionCompactionManager()
                    compaction_working_messages = messages
                    compaction_bridge_active = False
                    compaction_bridge_canonical_digest: str | None = None
                    compaction_bridge_source_digest: str | None = None
                    try:
                        auto_compaction = await compaction_service.try_auto_compact_prompt_overflow(
                            session_id=session_uuid,
                            ai_instance_id=ai_instance_uuid,
                            messages=compaction_working_messages,
                            processor_config=compaction_processor_config,
                            preferred_llm=current_llm,
                            provider_limit=overflow_limit,
                            prompt_budget=recovery_budget,
                            trigger_reason=trigger_reason,
                            compaction_gate="overflow",
                            db_session=db_session,
                            user_id=summary_user_id,
                        )
                    except CompactionSummaryCapacityExhausted as capacity_error:
                        runtime_adoption._restore_compaction_messages(
                            messages,
                            compaction_messages_snapshot,
                        )
                        pre_call_overflow_recovery_state[
                            "last_summary_capacity_diagnostic"
                        ] = capacity_error.as_diagnostic()
                        (
                            compaction_working_messages,
                            bridge_diagnostic,
                        ) = await overflow_projection._build_pre_call_overflow_projection_bridge(
                            read_trim_owner=lambda: runtime.read_budget_manager(),
                            messages=messages,
                            processor_config=compaction_processor_config,
                            model_name=current_model_name,
                            processor_name=processor_name,
                            iteration=iteration,
                            prompt_budget=recovery_budget,
                            recovery_state=pre_call_overflow_recovery_state,
                            reason="provider_summary_capacity_bridge",
                            require_compaction_source=True,
                        )
                        if compaction_working_messages is None:
                            pre_call_overflow_recovery_state[
                                "last_failure"
                            ] = "provider_summary_capacity_bridge_unavailable"
                            pre_call_overflow_recovery_state[
                                "last_bridge"
                            ] = bridge_diagnostic
                            auto_compaction = None
                        else:
                            compaction_bridge_active = True
                            compaction_bridge_canonical_digest = (
                                build_compaction_source_prompt_digest(messages)
                            )
                            compaction_bridge_source_digest = (
                                build_compaction_source_prompt_digest(
                                    compaction_working_messages
                                )
                            )
                            try:
                                auto_compaction = await compaction_service.try_auto_compact_prompt_overflow(
                                    session_id=session_uuid,
                                    ai_instance_id=ai_instance_uuid,
                                    messages=compaction_working_messages,
                                    processor_config=compaction_processor_config,
                                    preferred_llm=current_llm,
                                    provider_limit=overflow_limit,
                                    prompt_budget=recovery_budget,
                                    trigger_reason=trigger_reason,
                                    compaction_gate="overflow",
                                    db_session=db_session,
                                    user_id=summary_user_id,
                                )
                            except CompactionSummaryCapacityExhausted as capacity_error:
                                pre_call_overflow_recovery_state[
                                    "last_failure"
                                ] = "provider_summary_capacity_bridge_exhausted"
                                pre_call_overflow_recovery_state[
                                    "last_summary_capacity_diagnostic"
                                ] = capacity_error.as_diagnostic()
                                auto_compaction = None
                    if auto_compaction is not None:
                        bridge = None
                        if compaction_bridge_active:
                            bridge = runtime_adoption.prevalidate_bridge(
                                messages=messages,
                                source_messages=compaction_working_messages,
                                auto_compaction=auto_compaction,
                                expected_canonical_digest=compaction_bridge_canonical_digest,
                                expected_bridge_source_digest=compaction_bridge_source_digest,
                            )
                        await runtime_adoption.commit_with_retry(
                            recovery_state=pre_call_overflow_recovery_state,
                            request=runtime_adoption.AdoptionRequest(
                                read_unit_of_work=runtime.read_uow,
                                session_uuid=session_uuid,
                                ai_instance_uuid=ai_instance_uuid,
                                summary_user_id=summary_user_id,
                                auto_compaction=auto_compaction,
                                current_turn_messages=current_turn_messages,
                                current_turn_source_messages=pre_compaction_current_turn_source_messages,
                                live_messages=messages,
                                bridge=bridge,
                                execution_id=runtime_execution_id,
                                turn_id=runtime_turn_id,
                                source='session_compaction:provider_overflow',
                            ),
                        )
                        adoption_validated = True
                        if bridge is not None and not runtime_adoption.rejoin_or_defer(
                            messages=messages, bridge=bridge, recovery_state=pre_call_overflow_recovery_state,
                        ):
                            yield compaction_presentation._build_compaction_boundary_restart_event(
                                reason="validated_adoption_rejoin_pending",
                                signature=None,
                                recovery_phase="durable_boundary_rejoin",
                                recovery_cycle=int(
                                    pre_call_overflow_recovery_state.get(
                                        "pending_rejoin_cycles",
                                        0,
                                    )
                                    or 0
                                ),
                            )
                            prompt.exit = "stop"
                            return

                        if streaming_enabled:
                            live_compaction_event = await compaction_presentation._build_live_compaction_summary_event(
                                db_session=db_session,
                                session_uuid=session_uuid,
                                ai_instance_uuid=ai_instance_uuid,
                                auto_compaction=auto_compaction,
                            )
        except Exception as compaction_exc:
            if adoption_validated:
                logger.exception(
                    "[LLMExecutionPipelineService] Provider-overflow side effect failed after validated adoption; retaining the adopted boundary."
                )
            else:
                runtime_adoption._restore_compaction_messages(messages, compaction_messages_snapshot)
                await runtime.rollback(
                    context="provider_prompt_overflow_auto_compaction",
                    error=compaction_exc,
                )
                if isinstance(
                    compaction_exc,
                    CompactionSummaryGenerationError,
                ) and runtime_adoption._summary_failure_requires_causal_propagation(
                    compaction_exc
                ):
                    raise
                if auto_compaction is not None:
                    adoption_error = runtime_adoption._coerce_compaction_adoption_error(
                        compaction_exc,
                        stage="provider_overflow_adoption",
                        recovery_state=pre_call_overflow_recovery_state,
                    )
                    terminal_events = await materialize_terminal(
                        adoption_error,
                        terminal_model_name=current_model_name,
                        terminal_prompt_budget=recovery_budget,
                    )
                    if terminal_events is None:
                        if adoption_error is compaction_exc:
                            raise
                        raise adoption_error from compaction_exc
                    for terminal_event in terminal_events:
                        yield terminal_event
                    prompt.exit = "stop"
                    return
                recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                    recovery_state=pre_call_overflow_recovery_state,
                    phase="provider_compaction_operational_reentry",
                    error=compaction_exc,
                )
                yield compaction_presentation._build_compaction_boundary_restart_event(
                    reason=(
                        str(
                            getattr(compaction_exc, "reason", "") or ""
                        ).strip()
                        or "provider_compaction_operational_reentry"
                    ),
                    signature=None,
                    recovery_phase="provider_compaction_operational_reentry",
                    recovery_cycle=recovery_cycle,
                )
                prompt.exit = "stop"
                return

        if auto_compaction is None and not adoption_validated:
            runtime_adoption._restore_compaction_messages(
                messages,
                compaction_messages_snapshot,
            )

        if auto_compaction is None:
            bridged_messages, bridge_diagnostic = (
                await overflow_projection._build_pre_call_overflow_projection_bridge(
                    read_trim_owner=lambda: runtime.read_budget_manager(),
                    messages=messages,
                    processor_config=current_processor_config,
                    model_name=current_model_name,
                    processor_name=processor_name,
                    iteration=iteration,
                    prompt_budget=recovery_budget,
                    recovery_state=pre_call_overflow_recovery_state,
                    reason="provider_prompt_overflow_compaction_unresolved_bridge",
                )
            )
            if bridged_messages is not None:
                prompt.call_messages = bridged_messages
                prompt.prompt_budget = recovery_budget
                prompt.prompt_snapshot = await build_snapshot(
                    prompt.prompt_budget,
                    input_limit,
                    snapshot_messages=prompt.call_messages,
                )
                prompt.retry_count += 1
                pre_call_overflow_recovery_state[
                    "last_bridge"
                ] = bridge_diagnostic
                prompt.exit = "retry_provider"
                return
            pre_call_overflow_recovery_state[
                "last_bridge"
            ] = bridge_diagnostic
            recovery_phase = "provider_compaction_unresolved_reentry"
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=recovery_phase,
                signature=None,
                recovery_phase=recovery_phase,
                recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                    recovery_state=pre_call_overflow_recovery_state,
                    phase=recovery_phase,
                    error=exc,
                ),
            )
            prompt.exit = "stop"
            return

        prompt.retry_count += 1
        target_prompt_budget = recovery_budget
        resolved_target_budget = getattr(auto_compaction, "target_prompt_budget", None)
        if isinstance(resolved_target_budget, int) and resolved_target_budget > 0:
            target_prompt_budget = min(resolved_target_budget, recovery_budget)
        effective_retry_budget, post_compaction_prompt_tokens = overflow_projection._resolve_effective_post_compaction_budget(
            messages=await prompt_projection._build_provider_call_messages(
                messages=messages,
                processor_config=current_processor_config,
            ),
            model_name=current_model_name,
            iteration=iteration,
            hard_prompt_budget=recovery_budget,
            requested_prompt_budget=target_prompt_budget,
            request_footprint=current_processor_config.get("_request_token_footprint"),
        )
        prompt.call_messages = await prompt_projection._build_provider_call_messages(
            messages=messages,
            processor_config=current_processor_config,
        )
        if not isinstance(effective_retry_budget, int) or effective_retry_budget <= 0:
            bridged_messages, bridge_diagnostic = (
                await overflow_projection._build_pre_call_overflow_projection_bridge(
                    read_trim_owner=lambda: runtime.read_budget_manager(),
                    messages=messages,
                    processor_config=current_processor_config,
                    model_name=current_model_name,
                    processor_name=processor_name,
                    iteration=iteration,
                    prompt_budget=recovery_budget,
                    recovery_state=pre_call_overflow_recovery_state,
                    reason="provider_post_compaction_projection_bridge",
                )
            )
            if bridged_messages is None:
                recovery_phase = "provider_post_compaction_projection_reentry"
                pre_call_overflow_recovery_state[
                    "last_bridge"
                ] = bridge_diagnostic
                yield compaction_presentation._build_compaction_boundary_restart_event(
                    reason=recovery_phase,
                    signature=None,
                    recovery_phase=recovery_phase,
                    recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                        recovery_state=pre_call_overflow_recovery_state,
                        phase=recovery_phase,
                        error=exc,
                    ),
                )
                prompt.exit = "stop"
                return
            prompt.call_messages = bridged_messages
            effective_retry_budget = recovery_budget
        prompt.prompt_budget = effective_retry_budget
        prompt.prompt_snapshot = await build_snapshot(prompt.prompt_budget, input_limit, snapshot_messages=prompt.call_messages)
        if streaming_enabled:
            try:
                compaction_presentation._reset_streaming_handler_compaction_boundary(streaming_handler)
            except Exception:
                logger.exception(
                    "[LLMExecutionPipelineService] Provider-overflow stream boundary reset failed after validated adoption; retaining the adopted boundary."
                )
            if live_compaction_event is not None:
                yield live_compaction_event
        boundary_signature_after = compaction_presentation._build_compaction_boundary_signature(messages)
        if boundary_signature_after != boundary_signature_before:
            stage_event = compaction_presentation._emit_turn_stage(
                turn_stage_emitter,
                stage="retry",
                transition_reason=RuntimeTransitionReason.COMPACTION_BOUNDARY_RESTART.value,
                details={
                    "iteration": iteration,
                    "trigger_reason": trigger_reason,
                    "used_tokens": overflow_used,
                    "limit_tokens": overflow_limit,
                },
            )
            if stage_event:
                yield stage_event
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=trigger_reason,
                signature=boundary_signature_after,
            )
            logger.warning(
                "[LLMExecutionPipelineService] Restarting recursion after provider prompt overflow compaction split (used=%s, limit=%s, retry_budget=%s, target_budget=%s, post_tokens=%s)",
                overflow_used,
                overflow_limit,
                effective_retry_budget,
                target_prompt_budget,
                post_compaction_prompt_tokens,
            )
            prompt.exit = "stop"
            return
        stage_event = compaction_presentation._emit_turn_stage(
            turn_stage_emitter,
            stage="retry",
            transition_reason=RuntimeTransitionReason.PROVIDER_PROMPT_OVERFLOW_COMPACTION_RETRY.value,
            details={
                "iteration": iteration,
                "trigger_reason": trigger_reason,
                "used_tokens": overflow_used,
                "limit_tokens": overflow_limit,
                "retry_budget": effective_retry_budget,
                "target_budget": target_prompt_budget,
                "post_compaction_prompt_tokens": post_compaction_prompt_tokens,
                "processor_termination": build_processor_termination_payload(
                    ProcessorTerminationClass.PROMPT_OVERFLOW_COMPACTION_RETRY,
                    details={
                        "used_tokens": overflow_used,
                        "limit_tokens": overflow_limit,
                        "retry_budget": effective_retry_budget,
                        "target_budget": target_prompt_budget,
                        "post_compaction_prompt_tokens": post_compaction_prompt_tokens,
                    },
                ),
            },
        )
        if stage_event:
            yield stage_event
        logger.warning(
            "[LLMExecutionPipelineService] Retrying once after provider prompt overflow in summary-compaction mode (used=%s, limit=%s, retry_budget=%s, target_budget=%s, post_tokens=%s)",
            overflow_used,
            overflow_limit,
            effective_retry_budget,
            target_prompt_budget,
            post_compaction_prompt_tokens,
        )
        prompt.exit = "retry_provider"
        return

    if recovery_mode in (OVERFLOW_RECOVERY_MODE_TRIM, OVERFLOW_RECOVERY_MODE_HYBRID):
        if not isinstance(recovery_budget, int) or recovery_budget <= 0:
            recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                recovery_state=pre_call_overflow_recovery_state,
                phase=f"provider_{recovery_mode}_budget_reentry",
                error=exc,
            )
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=f"provider_{recovery_mode}_budget_unavailable_reentry",
                signature=None,
                recovery_phase=f"provider_{recovery_mode}_budget_reentry",
                recovery_cycle=recovery_cycle,
            )
            prompt.exit = "stop"
            return
        hybrid_prompt_tokens: int | None = None
        hybrid_threshold_tokens: int | None = None
        if recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID:
            hybrid_prompt_tokens, hybrid_threshold_tokens = (
                HybridOverflowRecoveryAdapter.resolve_threshold_prompt_tokens(
                    messages=prompt.call_messages,
                    processor_config=current_processor_config,
                    model_name=current_model_name,
                    iteration=iteration,
                )
            )
            if (
                not isinstance(hybrid_prompt_tokens, int)
                and isinstance(hybrid_threshold_tokens, int)
                and hybrid_threshold_tokens > 0
                and isinstance(overflow_used, int)
                and overflow_used >= hybrid_threshold_tokens
            ):
                hybrid_prompt_tokens = overflow_used
        trimmed = runtime.read_budget_manager().force_trim_to_prompt_budget(
            messages=prompt.call_messages,
            model_name=current_model_name,
            processor_name=processor_name,
            prompt_budget=recovery_budget,
            processor_config=current_processor_config,
            reason=f"provider_prompt_overflow:{overflow_used}/{overflow_limit}",
            messages_already_projected=True,
        )
        if not trimmed:
            recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                recovery_state=pre_call_overflow_recovery_state,
                phase=f"provider_{recovery_mode}_trim_reentry",
                error=exc,
            )
            yield compaction_presentation._build_compaction_boundary_restart_event(
                reason=f"provider_{recovery_mode}_trim_unresolved_reentry",
                signature=None,
                recovery_phase=f"provider_{recovery_mode}_trim_reentry",
                recovery_cycle=recovery_cycle,
            )
            prompt.exit = "stop"
            return
        if isinstance(prompt_projection_state, dict):
            prompt_projection._invalidate_projection_state(prompt_projection_state)
            logger.info(
                "[ProviderCallMessages] trim_projection_cache=invalidated reason=provider_prompt_overflow_%s_retry",
                recovery_mode,
            )
        prompt.retry_count += 1
        prompt.prompt_budget = recovery_budget
        if (
            recovery_mode == OVERFLOW_RECOVERY_MODE_HYBRID
            and isinstance(hybrid_prompt_tokens, int)
            and isinstance(hybrid_threshold_tokens, int)
        ):
            hybrid_trigger_reason = HybridOverflowRecoveryAdapter.build_provider_overflow_trigger_reason(
                prompt_tokens=hybrid_prompt_tokens,
                threshold_tokens=hybrid_threshold_tokens,
            )
            if streaming_enabled:
                yield compaction_presentation._build_session_compaction_status_event(
                    status="running",
                    phase="summarizing",
                    iteration=iteration,
                    processor_name=processor_name,
                    trigger_reason=hybrid_trigger_reason,
                    prompt_tokens=hybrid_prompt_tokens,
                    prompt_budget=recovery_budget,
                    mode=OVERFLOW_RECOVERY_MODE_HYBRID,
                )
            hybrid_messages_snapshot = runtime_adoption._clone_compaction_messages(messages)
            hybrid_adoption_state = {}
            try:
                hybrid_result = await HybridOverflowRecoveryAdapter.try_compact_runtime_messages(
                    hooks=hybrid_recovery._build_hybrid_runtime_hooks(
                        runtime=runtime,
                        execution_id=runtime_execution_id,
                        turn_id=runtime_turn_id,
                        adoption_state=hybrid_adoption_state,
                    ),
                    runtime=runtime,
                    llm=current_llm,
                    messages=messages,
                    processor_config=current_processor_config,
                    session_id_str=session_id_str,
                    current_turn_messages=current_turn_messages,
                    streaming_enabled=streaming_enabled,
                    streaming_handler=streaming_handler,
                    turn_stage_emitter=turn_stage_emitter,
                    iteration=iteration,
                    provider_limit=overflow_limit,
                    prompt_budget=recovery_budget,
                    trigger_reason=hybrid_trigger_reason,
                    compaction_gate="hybrid_overflow",
                )
            except Exception as hybrid_exc:
                if not hybrid_adoption_state.get("validated"):
                    runtime_adoption._restore_compaction_messages(messages, hybrid_messages_snapshot)
                    if isinstance(hybrid_exc, CompactionAdoptionError):
                        terminal_events = await materialize_terminal(
                            hybrid_exc,
                            terminal_model_name=current_model_name,
                            terminal_prompt_budget=recovery_budget,
                        )
                        if terminal_events is None:
                            raise
                        for terminal_event in terminal_events:
                            yield terminal_event
                        prompt.exit = "stop"
                        return
                    if isinstance(
                        hybrid_exc,
                        CompactionSummaryGenerationError,
                    ) and runtime_adoption._summary_failure_requires_causal_propagation(
                        hybrid_exc
                    ):
                        raise
                    recovery_phase = "provider_hybrid_operational_reentry"
                    recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                        recovery_state=pre_call_overflow_recovery_state,
                        phase=recovery_phase,
                        error=hybrid_exc,
                    )
                    yield compaction_presentation._build_compaction_boundary_restart_event(
                        reason=(
                            str(getattr(hybrid_exc, "reason", "") or "").strip()
                            or recovery_phase
                        ),
                        signature=None,
                        recovery_phase=recovery_phase,
                        recovery_cycle=recovery_cycle,
                    )
                    prompt.exit = "stop"
                    return
                logger.exception(
                    "[LLMExecutionPipelineService] Provider-overflow hybrid side effect failed after validated adoption; retaining the adopted boundary."
                )
                hybrid_result = hybrid_recovery._build_hybrid_result_after_validated_adoption_failure(
                    adoption_state=hybrid_adoption_state,
                    messages=messages,
                    messages_snapshot=hybrid_messages_snapshot,
                    trigger_reason=hybrid_trigger_reason,
                    compaction_gate="hybrid_overflow",
                )
            compacted = hybrid_result.compacted
            if not compacted:
                runtime_adoption._restore_compaction_messages(messages, hybrid_messages_snapshot)
            hybrid_events = hybrid_result.events
            auto_compaction = hybrid_result.auto_compaction
            for hybrid_event in hybrid_events:
                yield hybrid_event
            if streaming_enabled and compaction_presentation._has_compaction_summary_event(hybrid_events):
                yield compaction_presentation._build_session_compaction_status_event(
                    status="completed",
                    phase="complete",
                    iteration=iteration,
                    processor_name=processor_name,
                    trigger_reason=hybrid_trigger_reason,
                    prompt_tokens=hybrid_prompt_tokens,
                    prompt_budget=recovery_budget,
                    mode=OVERFLOW_RECOVERY_MODE_HYBRID,
                )
            if compacted:
                if compaction_presentation._compaction_restart_requested(hybrid_events):
                    logger.warning(
                        "[LLMExecutionPipelineService] Restarting recursion after provider prompt overflow hybrid compaction split (used=%s, limit=%s, retry_budget=%s)",
                        overflow_used,
                        overflow_limit,
                        recovery_budget,
                    )
                    prompt.exit = "stop"
                    return
                prompt.call_messages = await prompt_projection._build_provider_call_messages(
                    messages=messages,
                    processor_config=current_processor_config,
                )
                target_prompt_budget = recovery_budget
                resolved_target_budget = getattr(auto_compaction, "target_prompt_budget", None)
                if isinstance(resolved_target_budget, int) and resolved_target_budget > 0:
                    target_prompt_budget = min(resolved_target_budget, recovery_budget)
                effective_retry_budget, post_compaction_prompt_tokens = overflow_projection._resolve_effective_post_compaction_budget(
                    messages=prompt.call_messages,
                    model_name=current_model_name,
                    iteration=iteration,
                    hard_prompt_budget=recovery_budget,
                    requested_prompt_budget=target_prompt_budget,
                    request_footprint=current_processor_config.get("_request_token_footprint"),
                )
                if not isinstance(effective_retry_budget, int) or effective_retry_budget <= 0:
                    recovery_cycle = runtime_adoption._record_compaction_operational_reentry(
                        recovery_state=pre_call_overflow_recovery_state,
                        phase="provider_hybrid_compaction_projection_reentry",
                        error=exc,
                    )
                    yield compaction_presentation._build_compaction_boundary_restart_event(
                        reason="provider_hybrid_compaction_projection_unresolved_reentry",
                        signature=None,
                        recovery_phase="provider_hybrid_compaction_projection_reentry",
                        recovery_cycle=recovery_cycle,
                    )
                    prompt.exit = "stop"
                    return
                prompt.prompt_budget = effective_retry_budget
                runtime.read_budget_manager().force_trim_to_prompt_budget(
                    messages=prompt.call_messages,
                    model_name=current_model_name,
                    processor_name=processor_name,
                    prompt_budget=prompt.prompt_budget,
                    processor_config=current_processor_config,
                    reason=hybrid_trigger_reason,
                    messages_already_projected=True,
                )
                prompt.prompt_snapshot = await build_snapshot(prompt.prompt_budget, input_limit, snapshot_messages=prompt.call_messages)
                stage_event = compaction_presentation._emit_turn_stage(
                    turn_stage_emitter,
                    stage="retry",
                    transition_reason=RuntimeTransitionReason.PROVIDER_PROMPT_OVERFLOW_COMPACTION_RETRY.value,
                    details={
                        "iteration": iteration,
                        "trigger_reason": hybrid_trigger_reason,
                        "used_tokens": overflow_used,
                        "limit_tokens": overflow_limit,
                        "retry_budget": effective_retry_budget,
                        "target_budget": target_prompt_budget,
                        "post_compaction_prompt_tokens": post_compaction_prompt_tokens,
                        "overflow_recovery_mode": OVERFLOW_RECOVERY_MODE_HYBRID,
                        "processor_termination": build_processor_termination_payload(
                            ProcessorTerminationClass.PROMPT_OVERFLOW_COMPACTION_RETRY,
                            details={
                                "used_tokens": overflow_used,
                                "limit_tokens": overflow_limit,
                                "retry_budget": effective_retry_budget,
                                "target_budget": target_prompt_budget,
                                "post_compaction_prompt_tokens": post_compaction_prompt_tokens,
                                "overflow_recovery_mode": OVERFLOW_RECOVERY_MODE_HYBRID,
                            },
                        ),
                    },
                )
                if stage_event:
                    yield stage_event
                logger.warning(
                    "[LLMExecutionPipelineService] Retrying once after provider prompt overflow in hybrid mode with compaction (used=%s, limit=%s, retry_budget=%s, target_budget=%s, post_tokens=%s)",
                    overflow_used,
                    overflow_limit,
                    effective_retry_budget,
                    target_prompt_budget,
                    post_compaction_prompt_tokens,
                )
                prompt.exit = "retry_provider"
                return
        prompt.prompt_snapshot = await build_snapshot(prompt.prompt_budget, input_limit, snapshot_messages=prompt.call_messages)
        stage_event = compaction_presentation._emit_turn_stage(
            turn_stage_emitter,
            stage="retry",
            transition_reason=RuntimeTransitionReason.PROVIDER_PROMPT_OVERFLOW_TRIM_RETRY.value,
            details={
                "iteration": iteration,
                "used_tokens": overflow_used,
                "limit_tokens": overflow_limit,
                "retry_budget": recovery_budget,
                "overflow_recovery_mode": recovery_mode,
                "processor_termination": build_processor_termination_payload(
                    ProcessorTerminationClass.TRIM_RETRY,
                    details={
                        "used_tokens": overflow_used,
                        "limit_tokens": overflow_limit,
                        "retry_budget": recovery_budget,
                        "overflow_recovery_mode": recovery_mode,
                    },
                ),
            },
        )
        if stage_event:
            yield stage_event
        logger.warning(
            "[LLMExecutionPipelineService] Retrying once after provider prompt overflow in %s mode (used=%s, limit=%s, retry_budget=%s)",
            recovery_mode_label,
            overflow_used,
            overflow_limit,
            recovery_budget,
        )
        prompt.exit = "retry_provider"
        return

    await oauth_outcomes.record_failure(
        provider=provider,
        processor_config=current_processor_config,
        model_name=current_model_name,
        exc=exc,
    )
    raise RuntimeError(f"Unsupported overflow recovery mode: {recovery_mode}") from exc
