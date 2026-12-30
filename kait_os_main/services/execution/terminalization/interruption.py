"""Durable execution terminal-transition orchestration.

This module owns the transaction boundary that converts an execution pipeline
interruption into durable terminal state, then runs explicitly post-commit
continuation/delegation effects. ``execution_runner`` remains the compatibility
facade and injects runner hooks so established imports and test patch targets do
not become a second migration concern.
"""

from __future__ import annotations

from kait_os_main.core.common.interrupted_policy import build_resume_intent
from kait_os_main.services.execution import worker_fact_publication

import copy
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias, cast
from uuid import UUID

from kait_os_main.services.execution.delegation_evidence_cohort import (
    is_evidence_cohort_synthesis_input,
    mark_evidence_cohort_synthesis_terminal,
)
from kait_os_main.services.execution.delegation_state_events import (
    is_delegation_execution_input,
)
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.services.execution import result_diagnostics
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)

# quality-gate: allow-deepcopy because=terminal state and journal ports require isolated nested provider receipts; owner=services.execution.terminalization.

AsyncHook: TypeAlias = Callable[..., Awaitable[object]]
SyncHook: TypeAlias = Callable[..., object]
LeaseLostErrorFactory: TypeAlias = Callable[[str], RuntimeError]


@dataclass(frozen=True, slots=True)
class PipelineInterruptionDependencies:
    """Ports supplied by the runner facade for one interruption transition."""

    classify_interrupted_reason: Callable[[str | None], str]
    extract_generic_pre_dispatch_candidate_marker: SyncHook
    materialize_generic_pre_dispatch_continuation_in_transaction: AsyncHook
    lock_execution_for_runner_mutation: AsyncHook
    build_transactional_journal_append: SyncHook
    append_pipeline_interrupted_transition_journal_events: AsyncHook
    build_terminalized_lease_identity: SyncHook
    mark_pipeline_interrupted_state: SyncHook
    release_session_runnable_slot_for_state: AsyncHook
    clear_execution_lease_fields: Callable[[object], None]
    settle_evidence_cohort_synthesis_terminal_in_transaction: AsyncHook
    drain_session_continuations_after_terminal_best_effort: AsyncHook
    dispatch_delegation_queue_after_terminal_if_needed: AsyncHook
    commit_managed_restart_execution_terminal_receipt: AsyncHook
    lease_lost_error_factory: LeaseLostErrorFactory



def _extract_execution_turn_id(input_data: object) -> str | None:
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    normalized = str(metadata.get("turn_id") or "").strip()
    return normalized or None


async def settle_evidence_cohort_synthesis_terminal_in_transaction(
    *,
    db: object,
    state: object,
    execution_id: str,
) -> bool:
    """Settle synthesis ownership before commit exposes a continuation drain."""

    if not is_evidence_cohort_synthesis_input(getattr(state, "input_data", None)):
        return False
    settled = await mark_evidence_cohort_synthesis_terminal(
        db=db,
        synthesis_execution_id=UUID(execution_id),
        status=getattr(state, "status", None),
        error_info=getattr(state, "error_info", None),
    )
    if not settled:
        raise RuntimeError(
            "terminal evidence cohort synthesis could not settle its claimed cohort"
        )
    return True


async def drain_session_continuations_after_terminal_best_effort(
    *,
    execution_id: str,
) -> None:
    """Drain one continuation without invalidating the terminal commit."""

    try:
        from kait_os_main.services.execution.session_continuation_admission import (
            drain_session_continuations_after_terminal,
        )

        result = await drain_session_continuations_after_terminal(
            terminal_execution_id=UUID(execution_id),
        )
        logger.info(
            "[ExecutionRunner] Session continuation terminal drain processed: execution=%s result=%s",
            mask_identifier(execution_id),
            result,
        )
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] Session continuation terminal drain failed after commit: execution=%s error=%s",
            mask_identifier(execution_id),
            exc,
            exc_info=True,
        )


async def dispatch_delegation_queue_after_terminal_if_needed(
    *,
    db: object,
    execution_id: str,
    state: object,
) -> None:
    input_data = getattr(state, "input_data", None)
    delegation_ticket = is_delegation_execution_input(input_data if isinstance(input_data, dict) else {})
    try:
        from kait_os_main.services.execution.delegation_queue import (
            complete_ticket_and_dispatch_next_queue_item,
            dispatch_waiting_followups_after_session_turn,
        )

        if delegation_ticket:
            result = await complete_ticket_and_dispatch_next_queue_item(
                db=db,
                ticket_id=UUID(execution_id),
                state=state,
            )
        else:
            # Any other turn of a worker session (the turn that resumes a HITL
            # decision, an Owner turn) also frees it for follow-ups the queue
            # kept waiting; one indexed probe for every other session.
            result = await dispatch_waiting_followups_after_session_turn(
                db=db,
                state=state,
            )
        if isinstance(result, dict):
            logger.info(
                "[ExecutionRunner] Delegation queue terminal hook processed: execution=%s result=%s",
                mask_identifier(execution_id),
                result,
            )
    except Exception as exc:
        logger.warning(
            "[ExecutionRunner] Delegation queue terminal hook failed: execution=%s error=%s",
            mask_identifier(execution_id),
            exc,
        )


async def settle_delegation_after_direct_cancel(*, execution_id: str) -> None:
    """Terminal effects of a delegation ticket cancelled before any runner owned it.

    The shared cancel owner terminalizes a PENDING ticket itself, so the runner's
    post-commit effects never run for it. Run the same owners in the same order
    as ``terminalize_status_update``: worker_fact publication (which also closes
    the evidence-cohort slot), then the worker-session queue hook (explicit stop
    gate), then the Studio worker status. Fresh session; best effort per step:
    a step that fails and rolls the session back never costs the later steps
    (the ticket row is reloaded, and the Studio event uses values read first).
    """

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState
    from kait_os_main.services.execution.delegation_state_events import (
        publish_delegation_session_event,
    )

    ticket_id = UUID(str(execution_id))
    async with AsyncSessionLocal() as db:
        state = await db.get(ExecutionState, ticket_id)
        if state is None:
            return
        input_data = getattr(state, "input_data", None)
        if not is_delegation_execution_input(input_data if isinstance(input_data, dict) else {}):
            return
        error_info = getattr(state, "error_info", None)
        studio_event = {
            "user_id": state.user_id,
            "ai_instance_id": state.ai_instance_id,
            "session_id": state.session_id,
            "execution_id": str(execution_id),
            "status": state.status,
            "reason_category": error_info.get("reason_category") if isinstance(error_info, dict) else None,
        }
        try:
            await worker_fact_publication.append_parent_worker_fact_if_needed(
                db=db,
                execution_id=str(execution_id),
                state=cast(worker_fact_publication.WorkerResultState, state),
            )
        except Exception as exc:
            logger.warning(
                "[ExecutionRunner] Direct-cancel worker_fact publication failed: execution=%s error=%s",
                mask_identifier(execution_id),
                exc,
            )
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                await rollback()
            # The rollback expired every row this session mapped; the queue
            # hook reads the ticket again, so reload it instead of lazy IO.
            try:
                state = await db.get(ExecutionState, ticket_id, populate_existing=True)
            except Exception as reload_exc:
                logger.warning(
                    "[ExecutionRunner] Direct-cancel ticket reload failed; queue hook skipped: execution=%s error=%s",
                    mask_identifier(execution_id),
                    reload_exc,
                )
                state = None
        if state is not None:
            await dispatch_delegation_queue_after_terminal_if_needed(
                db=db,
                execution_id=str(execution_id),
                state=state,
            )
        await publish_delegation_session_event(**studio_event)


async def terminalize_pipeline_interruption(
    execution_id: str,
    *,
    reason: str | None,
    event_payload: dict[str, object] | None,
    process_identity: ExecutionProcessIdentity | None,
    managed_restart_ack_receipt: object | None,
    dependencies: PipelineInterruptionDependencies,
) -> None:
    """Commit one pipeline interruption and then run post-commit effects."""

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus

    normalized_reason = str(reason or "interrupted")
    reason_category = dependencies.classify_interrupted_reason(normalized_reason)
    final_response_candidate: object | None = None
    stream_error_info: dict[str, object] | None = None
    if isinstance(event_payload, dict):
        final_response_candidate = event_payload.get("final_response")
        payload_metadata = event_payload.get("metadata")
        if isinstance(payload_metadata, dict):
            raw_stream_error = payload_metadata.get("stream_error")
            if isinstance(raw_stream_error, dict) and raw_stream_error:
                stream_error_info = copy.deepcopy(raw_stream_error)

    has_saved_partial_response = final_response_candidate not in (None, "", [])
    partial_output_preserved = bool(
        (stream_error_info or {}).get("partial_output_preserved")
    )
    generic_pre_dispatch_candidate = (
        dependencies.extract_generic_pre_dispatch_candidate_marker(stream_error_info)
        is not None
    )
    should_soft_interrupt = (
        not generic_pre_dispatch_candidate
        and normalized_reason == "error_partial_stream"
        and (has_saved_partial_response or partial_output_preserved)
    )
    desired_status = (
        ExecutionStatus.FAILED
        if generic_pre_dispatch_candidate
        else ExecutionStatus.INTERRUPTED
        if should_soft_interrupt
        else ExecutionStatus.FAILED
        if reason_category == "error"
        else ExecutionStatus.INTERRUPTED
    )

    merged_error_info: dict[str, object] = {
        "reason": normalized_reason,
        "reason_category": reason_category,
        "source": "pipeline_interrupted_event",
        # A backend closure declares its own resumability here, so recovery does
        # not have to infer it from recency. Non-lifecycle reasons (user cancel,
        # HITL, errors) produce no marker and keep their refusal paths.
        **build_resume_intent(normalized_reason),
    }
    if isinstance(stream_error_info, dict):
        merged_error_info["stream_error"] = copy.deepcopy(stream_error_info)
        if stream_error_info.get("error") not in (None, ""):
            merged_error_info.setdefault("message", str(stream_error_info.get("error")))
    if isinstance(event_payload, dict):
        payload_error = event_payload.get("error_info")
        if isinstance(payload_error, dict):
            merged_error_info = result_diagnostics.merge_pipeline_interrupted_error_info(
                merged_error_info,
                payload_error,
            )
        if event_payload.get("message") not in (None, ""):
            payload_message = str(event_payload.get("message"))
            existing_message = merged_error_info.get("message")
            if result_diagnostics.is_empty_error_info_value(existing_message):
                merged_error_info["message"] = payload_message
            elif existing_message != payload_message:
                raise ValueError(
                    "pipeline_interrupted message conflict: "
                    f"canonical={existing_message!r} payload={payload_message!r}"
                )

    merged_error_info = (
        result_diagnostics.augment_terminal_error_info(merged_error_info)
        or merged_error_info
    )

    if should_soft_interrupt:
        logger.warning(
            "[ExecutionRunner] Soft-interrupting partial stream with preserved response: execution_id=%s execution=%s reason=%s response_id=%s response_status=%s emitted_payload_count=%s partial_output_preserved=%s final_response_present=%s retry_provenance=%s",
            execution_id,
            mask_identifier(execution_id),
            normalized_reason,
            (stream_error_info or {}).get("openai_response_id"),
            (stream_error_info or {}).get("response_status"),
            (stream_error_info or {}).get("emitted_payload_count"),
            partial_output_preserved,
            has_saved_partial_response,
            (stream_error_info or {}).get("retry_provenance"),
            extra={
                "execution_id": execution_id,
                "openai_response_id": (stream_error_info or {}).get("openai_response_id"),
                "response_status": (stream_error_info or {}).get("response_status"),
            },
        )

    async with AsyncSessionLocal() as db:
        state = await dependencies.lock_execution_for_runner_mutation(
            db,
            execution_id=execution_id,
            process_identity=process_identity,
        )
        if state is None:
            if process_identity is not None:
                raise dependencies.lease_lost_error_factory(
                    "execution lease lost before pipeline interruption terminalization: "
                    f"{process_identity.lease_owner}"
                )
            return

        turn_id = _extract_execution_turn_id(getattr(state, "input_data", None))
        generic_continuation_receipt = (
            await dependencies.materialize_generic_pre_dispatch_continuation_in_transaction(
                db=db,
                state=state,
                execution_id=execution_id,
                stream_error_info=stream_error_info,
                turn_id=turn_id,
            )
        )
        if generic_continuation_receipt is not None:
            merged_error_info["generic_pre_dispatch_continuation"] = copy.deepcopy(
                generic_continuation_receipt
            )
        if desired_status == ExecutionStatus.INTERRUPTED and managed_restart_ack_receipt is None:
            from kait_os_main.services.execution.execution_cancel_request import (
                accepted_stop_error_info,
            )

            stop_error_info = await accepted_stop_error_info(
                db,
                execution_id=UUID(execution_id),
                error_info=merged_error_info,
            )
            if stop_error_info is not None:
                merged_error_info = (
                    result_diagnostics.augment_terminal_error_info(stop_error_info)
                    or stop_error_info
                )
                normalized_reason = str(merged_error_info["reason"])
                reason_category = str(merged_error_info["reason_category"])

        terminalized_lease = dependencies.build_terminalized_lease_identity(
            execution_id=execution_id,
            lease_owner=getattr(state, "lease_owner", None),
            process_generation=getattr(state, "process_generation", None),
        )
        await dependencies.append_pipeline_interrupted_transition_journal_events(
            append_event=dependencies.build_transactional_journal_append(db),
            execution_id=execution_id,
            source="execution_runner_pipeline_interrupted",
            session_id=getattr(state, "session_id", None),
            ai_instance_id=getattr(state, "ai_instance_id", None),
            user_id=getattr(state, "user_id", None),
            turn_id=turn_id,
            previous_status=getattr(state, "status", None),
            desired_status=desired_status,
            reason=normalized_reason,
            reason_category=reason_category,
            error_info=merged_error_info,
            final_response=final_response_candidate,
            event_payload=event_payload if isinstance(event_payload, dict) else {},
            terminalized_lease=terminalized_lease,
        )

        dependencies.mark_pipeline_interrupted_state(
            state,
            status=desired_status,
            timestamp=datetime.now(UTC),
            error_info=merged_error_info,
            final_response=final_response_candidate,
        )
        if desired_status == ExecutionStatus.FAILED:
            from kait_os_main.services.execution.goal_publication_recovery import (
                append_goal_publication_recovery_failure_if_needed,
            )

            await append_goal_publication_recovery_failure_if_needed(
                db=db,
                continuation_state=state,
                continuation_status=desired_status,
                continuation_error_info=merged_error_info,
            )
        await dependencies.release_session_runnable_slot_for_state(
            db=db,
            state=state,
            process_identity=process_identity,
        )
        dependencies.clear_execution_lease_fields(state)
        await dependencies.settle_evidence_cohort_synthesis_terminal_in_transaction(
            db=db,
            state=state,
            execution_id=execution_id,
        )
        from kait_os_main.services.execution.terminal_hitl_cleanup import (
            queue_terminal_hitl_cleanup_for_state,
        )

        queue_terminal_hitl_cleanup_for_state(db, state)
        if managed_restart_ack_receipt is not None:
            await dependencies.commit_managed_restart_execution_terminal_receipt(
                db=db,
                execution_id=execution_id,
                terminal_status=desired_status,
                terminalized_lease=terminalized_lease,
                managed_restart_ack_receipt=managed_restart_ack_receipt,
                parent_scope_locked_session_id=getattr(
                    state,
                    "_runner_parent_snapshot_scope_locked_session_id",
                    None,
                ),
            )
        else:
            await db.commit()
        await dependencies.drain_session_continuations_after_terminal_best_effort(
            execution_id=execution_id,
        )
        await worker_fact_publication.append_parent_worker_fact_if_needed(
            db=db,
            execution_id=execution_id,
            # The runner lock returns the mapped execution row; its legacy hook erases that type.
            state=cast(worker_fact_publication.WorkerResultState, state),
        )
        await dependencies.dispatch_delegation_queue_after_terminal_if_needed(
            db=db,
            execution_id=execution_id,
            state=state,
        )
