"""One admitted pre-call compaction lifecycle, outside early admission.

Own trigger/overflow arbitration, summary passes and bridge closure, adoption
sequencing and bounded convergence. Canonical policy, summary, projection,
adoption, presentation and wrapper-scoped prediction remain separate owners.
"""
from __future__ import annotations

import logging
from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.observability import emit_execution_trace, execution_trace_span
from kait_os_main.core.common.session_compaction_candidate import build_compaction_source_prompt_digest
from kait_os_main.core.common.session_compaction_config import OVERFLOW_RECOVERY_MODE_COMPACTION, resolve_session_compaction_config
from kait_os_main.core.common.session_compaction_policy import build_auto_compaction_trigger_reason, resolve_auto_compaction_trigger_decision
from kait_os_main.core.common.session_compaction_summary import CompactionSummaryCapacityExhausted, CompactionSummaryGenerationError
from kait_os_main.core.execution.processor_types.llm.compaction import CompactionAdoptionError
from kait_os_main.core.execution.processor_types.llm import compaction_runtime_adoption as runtime_adoption
from kait_os_main.core.execution.processor_types.llm import compaction_presentation, predictive_compaction
from kait_os_main.core.execution.processor_types.llm import provider_prompt_projection as prompt_projection
from kait_os_main.core.execution.processor_types.llm.retry_service import LLMRetryService
from . import projection as overflow_projection
from .contracts import AdmittedPreCallCompaction, PreCallCompactionHistory, PreCallCompactionPresentation
from .runtime import OverflowRuntime

logger = logging.getLogger("kait_os_main.core.execution.processor_types.llm.execution_pipeline")
_PRE_CALL_COMPACTION_CONVERGENCE_PASS_LIMIT = 16
# Local guards bound one recovery phase, not the execution. Unresolved prompt
# pressure is re-entered through a provider-only bridge or a recursion restart.

async def run_admitted_pre_call_compaction(
    *, request: AdmittedPreCallCompaction, history: PreCallCompactionHistory,
    runtime: OverflowRuntime, retry_service: LLMRetryService | None,
    presentation: PreCallCompactionPresentation,
) -> tuple[list[object], int | None]:
    session_uuid = request.session_uuid
    ai_instance_uuid = request.ai_instance_uuid
    db_session = request.db_session
    projected_messages = request.projected_messages
    active_boundary_signature = request.active_boundary_signature
    llm = request.llm
    execution_id = request.execution_id
    turn_id = request.turn_id
    predictive_candidate_generation = request.predictive_candidate_generation
    predictive_tool_binding_signature = request.predictive_tool_binding_signature
    model_name = request.model_name
    provider = request.provider
    iteration = request.iteration
    processor_name = request.processor_name
    prompt_budget = request.prompt_budget
    messages = history.messages
    current_turn_messages = history.current_turn_messages
    processor_config = history.processor_config
    predictive_compaction_state = history.predictive_compaction_state
    overflow_recovery_state = history.overflow_recovery_state
    streaming_enabled = presentation.streaming_enabled
    streaming_handler = presentation.streaming_handler
    turn_stage_emitter = presentation.turn_stage_emitter
    compaction_events = presentation.compaction_events
    _emit_compaction_status = presentation.emit_status
    try:
        from kait_os_main.core.common.session_compaction_manager import SessionCompactionManager

        compaction_service = SessionCompactionManager()
        if callable(turn_stage_emitter):
            stage_event = turn_stage_emitter(
                "pre_call_compaction",
                transition_reason=RuntimeTransitionReason.AUTOCOMPACT_GATE_CHECK.value,
                details={"iteration": iteration},
            )
            if stage_event:
                compaction_events.append(stage_event)
        compaction_config = resolve_session_compaction_config(processor_config)
        normalized_predictive_generation = str(
            predictive_candidate_generation or ""
        ).strip()
        predictive_context_key = predictive_compaction.context_key(
            execution_id=execution_id,
            generation=normalized_predictive_generation,
            turn_id=turn_id,
            boundary_signature=active_boundary_signature,
            processor_config=processor_config,
            provider=provider,
            model_name=model_name,
            tool_binding_signature=predictive_tool_binding_signature,
        )
        predictive_compaction.refresh(
            predictive_compaction_state,
            context_key=predictive_context_key,
        )
        logger.info(
            "[LLMExecutionPipelineService] Pre-call compaction entry: session=%s iteration=%s message_count=%s prompt_budget=%s token_threshold=%s message_threshold=%s turn_threshold=%s on_turn_end=%s retention_window=%s eviction_window=%s",
            session_uuid,
            iteration,
            len(messages),
            prompt_budget,
            compaction_config.token_threshold,
            compaction_config.message_threshold,
            compaction_config.turn_threshold,
            compaction_config.on_turn_end,
            compaction_config.retention_window,
            compaction_config.eviction_window,
        )
        decision = resolve_auto_compaction_trigger_decision(
            token_budget_manager=runtime.read_budget_manager(),
            processor_config=processor_config,
            model_name=model_name,
            messages=projected_messages,
            ensure_prompt_token_counter=lambda model: runtime.read_budget_manager().ensure_prompt_token_counter(model),
            resolve_output_reserve=lambda config: runtime.read_budget_manager().resolve_output_reserve(config),
            prompt_budget=prompt_budget,
            messages_already_projected=True,
        )
        resolved_prompt_budget = prompt_budget
        current_prompt_tokens: int | None = None
        trigger_reason: str | None = None
        compaction_gate = "threshold"
        if decision is not None:
            resolved_prompt_budget = decision.prompt_budget
            current_prompt_tokens = decision.current_prompt_tokens
            trigger_reason = build_auto_compaction_trigger_reason(

                prefix="pre_call_prompt_budget",

                decision=decision,

            )

        if (

            not isinstance(resolved_prompt_budget, int)

            or resolved_prompt_budget <= 0

        ):

            return compaction_events, prompt_budget

        snapshot_prompt_tokens = overflow_projection._resolve_snapshot_prompt_tokens(
            messages=projected_messages,
            model_name=model_name,
            iteration=iteration,
            prompt_budget=resolved_prompt_budget,
            request_footprint=processor_config.get("_request_token_footprint"),
        )
        if isinstance(snapshot_prompt_tokens, int) and snapshot_prompt_tokens >= 0:
            current_prompt_tokens = snapshot_prompt_tokens
            if current_prompt_tokens > resolved_prompt_budget:
                trigger_reason = (
                    f"pre_call_prompt_over_budget:{current_prompt_tokens}/{resolved_prompt_budget}"
                )
                compaction_gate = "overflow"

        if decision is None:
            footprint = processor_config.get("_request_token_footprint") or {}
            counter_kwargs = {"provider": footprint["provider"]} if footprint.get("provider") else {}
            token_counter = runtime.read_budget_manager().ensure_prompt_token_counter(model_name, **counter_kwargs)
            token_cache = runtime.read_budget_manager().get_token_cache()
            counted_prompt_tokens = (token_cache.count_messages_tokens(projected_messages, token_counter)
                                     + int(footprint.get("tool_definition_tokens", 0)))
            if (
                isinstance(counted_prompt_tokens, int)
                and counted_prompt_tokens >= 0
                and (
                    not isinstance(current_prompt_tokens, int)
                    or counted_prompt_tokens > current_prompt_tokens
                )
            ):
                current_prompt_tokens = counted_prompt_tokens
            if (
                not isinstance(current_prompt_tokens, int)
                or current_prompt_tokens <= resolved_prompt_budget
            ):
                predictive_decision = predictive_compaction.evaluate_policy(
                    processor_config=processor_config,
                    current_prompt_tokens=(
                        current_prompt_tokens
                        if isinstance(current_prompt_tokens, int)
                        else 0
                    ),
                    hard_threshold_tokens=compaction_config.token_threshold,
                )
                emit_execution_trace(
                    "compaction.predictive_candidate.evaluated",
                    status="info",
                    mode=compaction_config.predictive_policy.mode.value,
                    eligible=predictive_decision.eligible,
                    should_prepare=predictive_decision.should_prepare,
                    reason=predictive_decision.reason,
                    current_prompt_tokens=predictive_decision.current_prompt_tokens,
                    soft_threshold_tokens=predictive_decision.soft_threshold_tokens,
                    hard_threshold_tokens=predictive_decision.hard_threshold_tokens,
                    predicted_tokens_at_ready=predictive_decision.predicted_tokens_at_ready,
                    expected_utility_units=predictive_decision.expected_utility_units,
                )
                if (
                    predictive_decision.should_prepare
                    and normalized_predictive_generation
                    and str(execution_id or "").strip()
                ):
                    boundary_snapshot_id, boundary_signature = (
                        predictive_compaction.normalize_boundary_identity(
                            active_boundary_signature
                        )
                    )
                    projected_request_key = (
                        predictive_context_key,
                        build_compaction_source_prompt_digest(projected_messages),
                    )

                    async def _prepare_predictive_candidate() -> object:
                        return await compaction_service.prepare_predictive_compaction_candidate(
                            session_id=session_uuid,
                            ai_instance_id=ai_instance_uuid,
                            execution_id=execution_id,
                            process_generation=normalized_predictive_generation,
                            messages=runtime_adoption._clone_compaction_messages(messages),
                            processor_config=dict(processor_config),
                            preferred_llm=llm,
                            summary_provider=provider,
                            provider_limit=resolved_prompt_budget,
                            prompt_budget=resolved_prompt_budget,
                            turn_id=turn_id,
                            boundary_snapshot_id=boundary_snapshot_id,
                            boundary_signature=boundary_signature,
                        )

                    if predictive_compaction.start_preparation(
                        predictive_compaction_state,
                        context_key=predictive_context_key,
                        request_key=projected_request_key,
                        factory=_prepare_predictive_candidate,
                    ):
                        emit_execution_trace(
                            "compaction.predictive_candidate.started",
                            status="info",
                            execution_id=str(execution_id),
                            iteration=iteration,
                        )
                logger.info(
                    "[LLMExecutionPipelineService] Pre-call compaction skipped: threshold not reached and prompt not over budget."
                )
                return compaction_events, prompt_budget
            trigger_reason = (
                f"pre_call_prompt_over_budget:{current_prompt_tokens}/{resolved_prompt_budget}"
            )
            compaction_gate = "overflow"

        normalized_messages = runtime.read_budget_manager()._normalize_active_compaction_boundary(messages)
        if normalized_messages != messages:
            messages.clear()
            messages.extend(normalized_messages)
        boundary_signature_before = compaction_presentation._build_compaction_boundary_signature(messages)
        predictive_candidate = None
        if (
            isinstance(predictive_compaction_state, dict)
            and normalized_predictive_generation
            and str(execution_id or "").strip()
        ):
            predictive_compaction.refresh(
                predictive_compaction_state,
                context_key=predictive_context_key,
            )
            predictive_candidate = predictive_compaction_state.get(
                "ready_candidate"
            )
        predictive_boundary_snapshot_id, predictive_boundary_signature = (
            predictive_compaction.normalize_boundary_identity(
                compaction_presentation._build_compaction_boundary_signature(messages)
            )
        )
        pre_compaction_current_turn_source_messages = runtime_adoption._clone_compaction_messages(messages)

        compaction_processor_config = dict(processor_config or {})
        if streaming_enabled:
            progress_seq = 0

            async def _summary_progress(stage: str, characters: int = 0) -> None:
                nonlocal progress_seq
                progress_seq += 1
                await _emit_compaction_status(
                    compaction_presentation._build_session_compaction_status_event(
                        status="running",
                        phase="summarizing",
                        iteration=iteration,
                        processor_name=processor_name,
                        trigger_reason=trigger_reason,
                        prompt_tokens=current_prompt_tokens,
                        prompt_budget=resolved_prompt_budget,
                        mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                        summary_stage=stage,
                        summary_chars=characters,
                        progress_seq=progress_seq,
                    )
                )

            compaction_service.summary_progress = _summary_progress
            await _summary_progress("preparing")
        runtime_planning_state = None
        summary_user_id = None
        if db_session is not None:
            summary_user_id = await runtime_adoption._resolve_compaction_summary_user_id(
                db_session=db_session,
                session_uuid=session_uuid,
            )
        else:
            async with runtime.open_db_phase(
                "processor.compaction_preflight", policy="processor_required_open",
            ) as preflight_lease:
                preflight_db = preflight_lease.db_session
                if preflight_db is not None:
                    summary_user_id = await runtime_adoption._resolve_compaction_summary_user_id(
                        db_session=preflight_db,
                        session_uuid=session_uuid,
                    )
                    runtime_planning_state = await compaction_service._load_runtime_planning_state(
                        db_session=preflight_db,
                        user_id=summary_user_id,
                        session_id=session_uuid,
                    )

        summary_retry_service = retry_service or LLMRetryService()
        summary_retry_state: dict[str, int] = {}

        async def _retry_frozen_summary_once(
            exc: Exception,
            frozen_invocation: object,
            retry_frozen_summary: object,
        ) -> str:
            frozen_llm = getattr(frozen_invocation, "llm", None)
            frozen_model_name = str(getattr(frozen_invocation, "model_name", "") or model_name)
            resolution = summary_retry_service.resolve_frozen_summary_semantic_retry(
                exc=exc,
                frozen_invocation=frozen_invocation,
                processor_config=compaction_processor_config,
                state=summary_retry_state,
                max_retries=1,
            )
            if resolution is None:
                resolution = summary_retry_service.resolve_overload_retry(
                    exc=exc,
                    llm=frozen_llm,
                    model_name=frozen_model_name,
                    provider=provider,
                    processor_config=compaction_processor_config,
                    state=summary_retry_state,
                    max_retries=1,
                    required_provider_code="server_is_overloaded",
                )
            if resolution is None:
                resolution = summary_retry_service.resolve_frozen_stream_transport_retry(
                    exc=exc,
                    frozen_invocation=frozen_invocation,
                    processor_config=compaction_processor_config,
                    state=summary_retry_state,
                    max_retries=1,
                )
            if resolution is None:
                raise exc
            await summary_retry_service.maybe_sleep(resolution)
            return await retry_frozen_summary()

        async def _run_compaction_pass() -> object:
            return await compaction_service.try_auto_compact_prompt_overflow(
                session_id=session_uuid,
                ai_instance_id=ai_instance_uuid,
                messages=messages,
                processor_config=compaction_processor_config,
                preferred_llm=llm,
                provider_limit=resolved_prompt_budget,
                prompt_budget=resolved_prompt_budget,
                trigger_reason=trigger_reason,
                compaction_gate=compaction_gate,
                db_session=db_session,
                user_id=summary_user_id,
                runtime_planning_state=runtime_planning_state,
                summary_retry_callback=_retry_frozen_summary_once,
                predictive_candidate=predictive_candidate,
                predictive_execution_id=execution_id,
                predictive_process_generation=normalized_predictive_generation,
                predictive_turn_id=turn_id,
                predictive_boundary_snapshot_id=predictive_boundary_snapshot_id,
                predictive_boundary_signature=predictive_boundary_signature,
                predictive_summary_provider=provider,
            )

        def _result_requires_multi_pass(auto_compaction: object) -> bool:
            return (
                bool(str(getattr(auto_compaction, "summary_text", "") or "").strip())
                and isinstance(getattr(auto_compaction, "cutoff_message_order", None), int)
                and getattr(auto_compaction, "created_at", None) is not None
                and bool(str(getattr(auto_compaction, "mode", "") or "").strip())
            )

        current_pass_messages_snapshot = runtime_adoption._clone_compaction_messages(messages)
        compaction_working_messages = messages
        compaction_bridge_active = False
        compaction_bridge_diagnostic: dict[str, object] | None = None
        compaction_bridge_canonical_digest: str | None = None
        compaction_bridge_source_digest: str | None = None
        try:
            auto_compaction = await _run_compaction_pass()
        except CompactionSummaryCapacityExhausted as capacity_error:
            runtime_adoption._restore_compaction_messages(messages, current_pass_messages_snapshot)
            if isinstance(overflow_recovery_state, dict):
                overflow_recovery_state[
                    "last_summary_capacity_diagnostic"
                ] = capacity_error.as_diagnostic()
            (
                compaction_working_messages,
                compaction_bridge_diagnostic,
            ) = await overflow_projection._build_pre_call_overflow_projection_bridge(
                read_trim_owner=runtime.read_budget_manager,
                messages=messages,
                processor_config=compaction_processor_config,
                model_name=model_name,
                processor_name=processor_name,
                iteration=iteration,
                prompt_budget=resolved_prompt_budget,
                recovery_state=overflow_recovery_state,
                reason="pre_call_summary_capacity_bridge",
                require_compaction_source=True,
            )
            if compaction_working_messages is None:
                if isinstance(overflow_recovery_state, dict):
                    overflow_recovery_state["last_failure"] = (
                        "summary_capacity_bridge_unavailable"
                    )
                    overflow_recovery_state["last_bridge"] = (
                        compaction_bridge_diagnostic
                    )
                return compaction_events, prompt_budget
            compaction_bridge_active = True
            compaction_bridge_canonical_digest = (
                build_compaction_source_prompt_digest(messages)
            )
            compaction_bridge_source_digest = (
                build_compaction_source_prompt_digest(compaction_working_messages)
            )

            async def _run_compaction_pass() -> object:
                return await compaction_service.try_auto_compact_prompt_overflow(
                    session_id=session_uuid,
                    ai_instance_id=ai_instance_uuid,
                    messages=compaction_working_messages,
                    processor_config=compaction_processor_config,
                    preferred_llm=llm,
                    provider_limit=resolved_prompt_budget,
                    prompt_budget=resolved_prompt_budget,
                    trigger_reason=trigger_reason,
                    compaction_gate=compaction_gate,
                    db_session=db_session,
                    user_id=summary_user_id,
                    runtime_planning_state=runtime_planning_state,
                    summary_retry_callback=_retry_frozen_summary_once,
                    predictive_candidate=None,
                    predictive_execution_id=execution_id,
                    predictive_process_generation=normalized_predictive_generation,
                    predictive_turn_id=turn_id,
                    predictive_boundary_snapshot_id=predictive_boundary_snapshot_id,
                    predictive_boundary_signature=predictive_boundary_signature,
                    predictive_summary_provider=provider,
                )

            try:
                auto_compaction = await _run_compaction_pass()
            except CompactionSummaryCapacityExhausted as capacity_error:
                if isinstance(overflow_recovery_state, dict):
                    overflow_recovery_state["last_failure"] = (
                        "summary_capacity_bridge_exhausted"
                    )
                    overflow_recovery_state["last_bridge"] = (
                        compaction_bridge_diagnostic
                    )
                    overflow_recovery_state[
                        "last_summary_capacity_diagnostic"
                    ] = capacity_error.as_diagnostic()
                compaction_events.append(
                    compaction_presentation._build_compaction_boundary_restart_event(
                        reason="summary_capacity_bridge_exhausted",
                        signature=None,
                        recovery_phase="summary_capacity_reentry",
                        recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                            recovery_state=overflow_recovery_state,
                            phase="summary_capacity_reentry",
                            error=capacity_error,
                        ),
                    )
                )
                return compaction_events, prompt_budget
        except Exception:
            runtime_adoption._restore_compaction_messages(messages, current_pass_messages_snapshot)
            if predictive_candidate is not None:
                predictive_compaction.invalidate(
                    predictive_compaction_state,
                    context_key=predictive_context_key,
                )
            raise
        if auto_compaction is None:
            if not compaction_bridge_active:
                runtime_adoption._restore_compaction_messages(messages, current_pass_messages_snapshot)
            if predictive_candidate is not None:
                predictive_compaction.invalidate(
                    predictive_compaction_state,
                    context_key=predictive_context_key,
                )
            if streaming_enabled:
                await _emit_compaction_status(
                    compaction_presentation._build_session_compaction_status_event(
                        status="failed",
                        phase="unresolved",
                        iteration=iteration,
                        processor_name=processor_name,
                        trigger_reason=trigger_reason,
                        prompt_tokens=current_prompt_tokens,
                        prompt_budget=resolved_prompt_budget,
                        mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                    )
                )
            diagnostic_getter = getattr(compaction_service, "get_last_auto_compaction_diagnostic", None)
            diagnostic = diagnostic_getter() if callable(diagnostic_getter) else None
            post_compaction_prompt_tokens = overflow_projection._resolve_snapshot_prompt_tokens(
                messages=await prompt_projection._build_provider_call_messages(
                    messages=messages,
                    processor_config=processor_config,
                ),
                model_name=model_name,
                iteration=iteration,
                prompt_budget=resolved_prompt_budget,
                request_footprint=processor_config.get("_request_token_footprint"),
            )
            if (
                isinstance(post_compaction_prompt_tokens, int)
                and post_compaction_prompt_tokens > resolved_prompt_budget
            ):
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call compaction unresolved: prompt still over budget after compaction attempt (%s/%s, reason=%s, diagnostic=%s)",
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    trigger_reason,
                    diagnostic if diagnostic else None,
                )
            if isinstance(overflow_recovery_state, dict):
                overflow_recovery_state["last_failure"] = "auto_compaction_none"
                overflow_recovery_state["last_bridge"] = compaction_bridge_diagnostic
            return compaction_events, prompt_budget

        convergence_pass = 0
        previous_prompt_tokens = current_prompt_tokens
        boundary_signature_after = boundary_signature_before
        pass_boundary_signature_before = boundary_signature_before
        effective_prompt_budget: int | None = None
        post_compaction_prompt_tokens: int | None = current_prompt_tokens
        restart_tool_result_budget_chars: int | None = None
        target_prompt_budget = resolved_prompt_budget

        applied_stage_emitted = False

        while auto_compaction is not None:
            convergence_pass += 1
            predictive_compaction.invalidate(
                predictive_compaction_state,
            )
            live_compaction_event = None
            bridge = None
            if compaction_bridge_active:
                try:
                    bridge = runtime_adoption.prevalidate_bridge(
                        messages=messages,
                        source_messages=compaction_working_messages,
                        auto_compaction=auto_compaction,
                        expected_canonical_digest=compaction_bridge_canonical_digest,
                        expected_bridge_source_digest=compaction_bridge_source_digest,
                    )
                except Exception as adoption_exc:
                    runtime_adoption._restore_compaction_messages(
                        messages,
                        current_pass_messages_snapshot,
                    )
                    if isinstance(adoption_exc, CompactionAdoptionError):
                        raise
                    raise runtime_adoption._coerce_compaction_adoption_error(
                        adoption_exc,
                        stage="pre_call_adoption_prevalidation",
                        recovery_state=overflow_recovery_state,
                    ) from adoption_exc
            try:
                await runtime_adoption.commit_with_retry(
                    recovery_state=overflow_recovery_state,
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
                        execution_id=execution_id,
                        turn_id=turn_id,
                        source='session_compaction:pre_call',
                    ),
                )
            except Exception as adoption_exc:
                runtime_adoption._restore_compaction_messages(
                    messages,
                    current_pass_messages_snapshot,
                )
                if isinstance(adoption_exc, CompactionAdoptionError):
                    raise
                raise runtime_adoption._coerce_compaction_adoption_error(
                    adoption_exc,
                    stage="pre_call_adoption",
                    recovery_state=overflow_recovery_state,
                ) from adoption_exc
            if bridge is not None:
                if not runtime_adoption.rejoin_or_defer(
                    messages=messages, bridge=bridge, recovery_state=overflow_recovery_state,
                ):
                    logger.warning(
                        "[LLMExecutionPipelineService] Pre-call durable adoption validated but canonical rejoin was deferred to the next wrapper cycle (snapshot=%s, boundary_index=%s)",
                        bridge.snapshot_id,
                        bridge.boundary_index,
                    )
                    compaction_events.append(
                        compaction_presentation._build_compaction_boundary_restart_event(
                            reason="validated_adoption_rejoin_pending",
                            signature=None,
                            recovery_phase="durable_boundary_rejoin",
                            recovery_cycle=int(
                                (overflow_recovery_state or {}).get(
                                    "pending_rejoin_cycles",
                                    0,
                                )
                                or 0
                            ),
                        )
                    )
                    return compaction_events, prompt_budget
                compaction_bridge_active = False

            if not applied_stage_emitted and callable(turn_stage_emitter):
                try:
                    stage_event = turn_stage_emitter(
                        "pre_call_compaction",
                        transition_reason=RuntimeTransitionReason.AUTOCOMPACT_APPLIED.value,
                        details={"iteration": iteration, "trigger_reason": trigger_reason},
                    )
                    if stage_event:
                        compaction_events.append(stage_event)
                except Exception:
                    logger.exception(
                        "[LLMExecutionPipelineService] Pre-call compaction stage projection failed after validated adoption; retaining the adopted boundary."
                    )
                applied_stage_emitted = True

            if streaming_enabled:
                try:
                    async with runtime.open_db_phase(
                        "processor.compaction_live_event", policy="processor_required_open",
                    ) as live_event_lease:
                        live_event_db = live_event_lease.db_session
                        if live_event_db is not None:
                            live_compaction_event = await compaction_presentation._build_live_compaction_summary_event(
                                db_session=live_event_db,
                                session_uuid=session_uuid,
                                ai_instance_uuid=ai_instance_uuid,
                                auto_compaction=auto_compaction,
                            )
                except Exception:
                    logger.exception(
                        "[LLMExecutionPipelineService] Pre-call live compaction event failed after validated adoption; retaining the adopted boundary."
                    )
                try:
                    compaction_presentation._reset_streaming_handler_compaction_boundary(streaming_handler)
                except Exception:
                    logger.exception(
                        "[LLMExecutionPipelineService] Pre-call stream boundary reset failed after validated adoption; retaining the adopted boundary."
                    )
                if live_compaction_event is not None:
                    compaction_events.append(live_compaction_event)

            with execution_trace_span(
                "compaction.post_summary_convergence",
                compaction_session_id=str(session_uuid),
                compaction_ai_instance_id=str(ai_instance_uuid),
                compaction_iteration=iteration,
                compaction_convergence_pass=convergence_pass,
                compaction_trigger_reason=str(trigger_reason or "") or None,
                compaction_hard_prompt_budget=resolved_prompt_budget,
            ) as convergence_span:
                target_prompt_budget = resolved_prompt_budget
                resolved_target_budget = getattr(auto_compaction, "target_prompt_budget", None)
                if isinstance(resolved_target_budget, int) and resolved_target_budget > 0:
                    target_prompt_budget = min(resolved_target_budget, resolved_prompt_budget)
                post_compaction_call_messages = await prompt_projection._build_provider_call_messages(
                    messages=messages,
                    processor_config=processor_config,
                )
                effective_prompt_budget, post_compaction_prompt_tokens = overflow_projection._resolve_effective_post_compaction_budget(
                    messages=post_compaction_call_messages,
                    model_name=model_name,
                    iteration=iteration,
                    hard_prompt_budget=resolved_prompt_budget,
                    requested_prompt_budget=target_prompt_budget,
                    request_footprint=processor_config.get("_request_token_footprint"),
                )
                boundary_signature_after = compaction_presentation._build_compaction_boundary_signature(messages)
                boundary_progressed = boundary_signature_after != pass_boundary_signature_before

                token_progressed = (
                    isinstance(previous_prompt_tokens, int)
                    and isinstance(post_compaction_prompt_tokens, int)
                    and post_compaction_prompt_tokens < previous_prompt_tokens
                )
                restart_tool_result_budget_chars = None
                if (
                    boundary_signature_after != pass_boundary_signature_before
                    and (not isinstance(effective_prompt_budget, int) or effective_prompt_budget <= 0)
                ):
                    (
                        restart_tool_result_budget_chars,
                        recovered_effective_prompt_budget,
                        recovered_post_compaction_prompt_tokens,
                    ) = await overflow_projection._resolve_converged_tool_result_budget_projection(
                        messages=post_compaction_call_messages,
                        model_name=model_name,
                        iteration=iteration,
                        hard_prompt_budget=resolved_prompt_budget,
                        requested_prompt_budget=target_prompt_budget,
                        request_footprint=processor_config.get("_request_token_footprint"),
                    )
                    if (
                        isinstance(restart_tool_result_budget_chars, int)
                        and restart_tool_result_budget_chars > 0
                        and isinstance(recovered_effective_prompt_budget, int)
                        and recovered_effective_prompt_budget > 0
                    ):
                        effective_prompt_budget = recovered_effective_prompt_budget
                        post_compaction_prompt_tokens = recovered_post_compaction_prompt_tokens
                        logger.warning(
                            "[LLMExecutionPipelineService] Post-compaction provider projection converged only after bounded tool-result projection (max_chars=%s, post_tokens=%s, hard_budget=%s)",
                            restart_tool_result_budget_chars,
                            post_compaction_prompt_tokens,
                            resolved_prompt_budget,
                        )

                convergence_span.add_fields(
                    compaction_boundary_progressed=boundary_progressed,
                    compaction_token_progressed=token_progressed,
                    compaction_post_prompt_tokens=post_compaction_prompt_tokens,
                    compaction_effective_prompt_budget=(
                        effective_prompt_budget
                        if isinstance(effective_prompt_budget, int) and effective_prompt_budget > 0
                        else target_prompt_budget
                    ),
                    compaction_tool_result_budget_chars=restart_tool_result_budget_chars,
                )
            if (
                boundary_signature_after != boundary_signature_before
                and isinstance(effective_prompt_budget, int)
                and effective_prompt_budget > 0
            ):
                if streaming_enabled:
                    await _emit_compaction_status(
                        compaction_presentation._build_session_compaction_status_event(
                            status="completed",
                            phase="complete",
                            iteration=iteration,
                            processor_name=processor_name,
                            trigger_reason=trigger_reason,
                            prompt_tokens=post_compaction_prompt_tokens,
                            prompt_budget=effective_prompt_budget,
                            mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                        )
                    )
                compaction_events.append(
                    compaction_presentation._build_compaction_boundary_restart_event(
                        reason=str(trigger_reason or "pre_call_compaction"),
                        signature=boundary_signature_after,
                        tool_result_budget_chars=restart_tool_result_budget_chars,
                    )
                )
                logger.info(
                    "[LLMExecutionPipelineService] Persisted a converged compaction boundary after %s pass(es); restarting provider projection (snapshot=%s, boundary_index=%s, post_tokens=%s, hard_budget=%s, tool_result_budget_chars=%s)",
                    convergence_pass,
                    boundary_signature_after[0] if boundary_signature_after is not None else "unknown",
                    boundary_signature_after[1] if boundary_signature_after is not None else "unknown",
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    restart_tool_result_budget_chars,
                )
                return compaction_events, effective_prompt_budget

            if not _result_requires_multi_pass(auto_compaction):
                logger.info(
                    "[LLMExecutionPipelineService] Compaction result had no active boundary marker; preserving legacy single-pass budget result (pass=%s, post_tokens=%s, target_budget=%s)",
                    convergence_pass,
                    post_compaction_prompt_tokens,
                    target_prompt_budget,
                )
                if streaming_enabled:
                    await _emit_compaction_status(
                        compaction_presentation._build_session_compaction_status_event(
                            status="completed",
                            phase="complete",
                            iteration=iteration,
                            processor_name=processor_name,
                            trigger_reason=trigger_reason,
                            prompt_tokens=post_compaction_prompt_tokens,
                            prompt_budget=effective_prompt_budget,
                            mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                        )
                    )
                return compaction_events, effective_prompt_budget

            if not boundary_progressed and not token_progressed:
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call compaction convergence stopped without progress (pass=%s, post_tokens=%s, hard_budget=%s, reason=%s)",
                    convergence_pass,
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    trigger_reason,
                )
                break
            if not token_progressed and restart_tool_result_budget_chars is None:
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call compaction convergence stopped because neither summary nor tool-result projection reduced provider tokens (pass=%s, post_tokens=%s, hard_budget=%s, reason=%s)",
                    convergence_pass,
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    trigger_reason,
                )
                break
            if convergence_pass >= _PRE_CALL_COMPACTION_CONVERGENCE_PASS_LIMIT:
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call compaction convergence reached the pass limit (passes=%s, post_tokens=%s, hard_budget=%s, reason=%s)",
                    convergence_pass,
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    trigger_reason,
                )
                break
            if isinstance(post_compaction_prompt_tokens, int):
                previous_prompt_tokens = post_compaction_prompt_tokens
            logger.warning(
                "[LLMExecutionPipelineService] Pre-call compaction remains over budget; continuing bounded active-summary convergence (pass=%s/%s, post_tokens=%s, hard_budget=%s, snapshot=%s)",
                convergence_pass,
                _PRE_CALL_COMPACTION_CONVERGENCE_PASS_LIMIT,
                post_compaction_prompt_tokens,
                resolved_prompt_budget,
                boundary_signature_after[0] if boundary_signature_after is not None else "unknown",
            )
            pass_boundary_signature_before = boundary_signature_after
            current_pass_messages_snapshot = runtime_adoption._clone_compaction_messages(messages)
            compaction_working_messages = messages
            compaction_bridge_active = False
            if streaming_enabled:
                await _summary_progress("preparing")
            try:
                auto_compaction = await _run_compaction_pass()
            except Exception:
                runtime_adoption._restore_compaction_messages(messages, current_pass_messages_snapshot)
                raise
            if auto_compaction is None:
                runtime_adoption._restore_compaction_messages(messages, current_pass_messages_snapshot)
                logger.warning(
                    "[LLMExecutionPipelineService] Pre-call compaction convergence could not produce another active-summary refresh (pass=%s, post_tokens=%s, hard_budget=%s, reason=%s)",
                    convergence_pass + 1,
                    post_compaction_prompt_tokens,
                    resolved_prompt_budget,
                    trigger_reason,
                )
                break

        logger.warning(
            "[LLMExecutionPipelineService] Pre-call compaction unresolved after bounded convergence (passes=%s, post_tokens=%s, hard_budget=%s, reason=%s)",
            convergence_pass,
            post_compaction_prompt_tokens,
            resolved_prompt_budget,
            trigger_reason,
        )
        if isinstance(overflow_recovery_state, dict):
            overflow_recovery_state["last_failure"] = "bounded_compaction_convergence_unresolved"
            overflow_recovery_state["last_boundary_signature"] = boundary_signature_after
            overflow_recovery_state["last_prompt_tokens"] = post_compaction_prompt_tokens
        if streaming_enabled:
            await _emit_compaction_status(
                compaction_presentation._build_session_compaction_status_event(
                    status="failed",
                    phase="unresolved",
                    iteration=iteration,
                    processor_name=processor_name,
                    trigger_reason=trigger_reason,
                    prompt_tokens=post_compaction_prompt_tokens,
                    prompt_budget=resolved_prompt_budget,
                    mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                )
            )
        return compaction_events, prompt_budget

    except Exception as compaction_exc:
        await runtime.rollback(
            context="pre_call_auto_compaction",
            error=compaction_exc,
        )
        logger.exception(
            "[LLMExecutionPipelineService] Pre-call auto compaction failed: session=%s iteration=%s",
            session_uuid,
            iteration,
        )
        if streaming_enabled:
            await _emit_compaction_status(
                compaction_presentation._build_session_compaction_status_event(
                    status="failed",
                    phase="failed",
                    iteration=iteration,
                    processor_name=processor_name,
                    prompt_budget=prompt_budget,
                    mode=OVERFLOW_RECOVERY_MODE_COMPACTION,
                    error=str(compaction_exc),
                )
            )
        if isinstance(compaction_exc, CompactionAdoptionError):
            raise
        if isinstance(compaction_exc, CompactionSummaryGenerationError) and (
            runtime_adoption._summary_failure_requires_causal_propagation(compaction_exc)
        ):
            raise
        compaction_events.append(
            compaction_presentation._build_compaction_boundary_restart_event(
                reason=(
                    str(getattr(compaction_exc, "reason", "") or "").strip()
                    or "pre_call_compaction_operational_reentry"
                ),
                signature=None,
                recovery_phase="pre_call_compaction_operational_reentry",
                recovery_cycle=runtime_adoption._record_compaction_operational_reentry(
                    recovery_state=overflow_recovery_state,
                    phase="pre_call_compaction_operational_reentry",
                    error=compaction_exc,
                ),
            )
        )
        return compaction_events, prompt_budget
