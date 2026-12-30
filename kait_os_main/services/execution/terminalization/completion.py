"""Verified execution completion terminalization owner."""

from __future__ import annotations

from kait_os_main.services.execution import worker_fact_publication

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.execution.final_synthesis_cursor import (
    FINAL_SYNTHESIS_INPUT_CURSOR_KEY,
    validate_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION,
    GOAL_PUBLICATION_HELD_SCHEMA_VERSION,
    JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
    JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
    WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION,
    build_goal_publication_held_idempotency_key,
    build_terminal_projection_commit_idempotency_key,
    build_worker_result_consumed_non_projection_idempotency_key,
    require_valid_goal_publication_held_candidate,
)
from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.utils.text_coercion import coerce_optional_text
from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)

AsyncHook: TypeAlias = Callable[..., Awaitable[object]]
SyncHook: TypeAlias = Callable[..., object]
LeaseLostErrorFactory: TypeAlias = Callable[[str], RuntimeError]


@dataclass(frozen=True, slots=True)
class PersonalCompletionReceipt:
    turn_id: str | None

    canonical_message_id: UUID | None = None
    verified_terminal_output: object = None
    final_synthesis_input_cursor: dict[str, object] | None = None
    publication_held: bool = False
    publication_hold_reason: str | None = None
    result_consumption_non_projection: bool = False
    consumed_worker_execution_id: UUID | None = None
    worker_wait_terminal_authority: dict[str, object] | None = None

    terminal_projection_transition_receipt: object | None = None


async def require_verified_personal_completion_receipt(
    db: AsyncSession,
    *,
    state: object,
    execution_id: str,
    turn_id: str | None,
) -> PersonalCompletionReceipt:
    """Require exactly one public projection or durable private Goal hold receipt."""
    input_data = getattr(state, "input_data", None)
    if isinstance(input_data, dict) and coerce_optional_text(input_data.get("world_session_id")):
        return PersonalCompletionReceipt(turn_id=turn_id)

    session_id = getattr(state, "session_id", None)
    if session_id is None:
        return PersonalCompletionReceipt(turn_id=turn_id)

    from kait_os_main.services.execution.terminal_projection_payload import (
        require_normalized_terminal_projection_coverage_receipts,
    )
    from kait_os_main.crud.execution import crud_execution_event_journal
    from kait_os_main.db_models.chat_session import ChatSession
    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

    binding_result = await db.execute(
        select(ChatSession)
        .where(
            ChatSession.session_id == session_id,
            ChatSession.user_id == getattr(state, "user_id", None),
            ChatSession.ai_instance_id == getattr(state, "ai_instance_id", None),
        )
        .limit(1)
    )
    if binding_result.scalar_one_or_none() is None:
        raise ValueError(
            "Personal execution completion requires exact ChatSession user/AI/session binding"
        )

    effective_turn_id = turn_id
    marker = None
    if effective_turn_id is None:
        marker_result = await db.execute(
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_id,
                ExecutionEventJournal.event_type.in_(
                    [
                        JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
                        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
                        JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
                    ]
                ),
            )
            .order_by(ExecutionEventJournal.seq.asc(), ExecutionEventJournal.created_at.asc())
            .limit(3)
        )
        marker_candidates = list(marker_result.scalars().all())
        if len(marker_candidates) != 1:
            raise ValueError(
                "Personal execution completion requires exactly one terminal_projection_committed marker, "
                "goal_publication_held marker, or worker_result_consumed_non_projection marker when "
                "execution turn_id is missing"
            )
        marker = marker_candidates[0]
        effective_turn_id = coerce_optional_text(getattr(marker, "turn_id", None))
        if effective_turn_id is None:
            raise ValueError("Personal execution completion publication receipt is missing turn_id")

    projection_marker = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=execution_id,
        idempotency_key=build_terminal_projection_commit_idempotency_key(
            execution_id=execution_id,
            turn_id=effective_turn_id,
        ),
    )
    held_marker = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=execution_id,
        idempotency_key=build_goal_publication_held_idempotency_key(
            execution_id=execution_id,
            turn_id=effective_turn_id,
        ),
    )
    consumed_non_projection_marker = (
        await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db,
            execution_id=execution_id,
            idempotency_key=build_worker_result_consumed_non_projection_idempotency_key(
                execution_id=execution_id,
                turn_id=effective_turn_id,
            ),
        )
    )
    marker_candidates = [
        candidate
        for candidate in (
            projection_marker,
            held_marker,
            consumed_non_projection_marker,
        )
        if candidate is not None
    ]
    if len(marker_candidates) != 1:
        raise ValueError(
            "Personal execution completion requires terminal_projection_committed receipt proof, "
            "goal_publication_held receipt proof, or worker_result_consumed_non_projection receipt "
            "proof, exactly one"
        )
    keyed_marker = marker_candidates[0]
    if marker is not None and getattr(keyed_marker, "journal_id", None) != getattr(marker, "journal_id", None):
        raise ValueError("Personal completion receipt idempotency identity mismatch")
    marker = keyed_marker

    expected_identity = {
        "execution_id": execution_id,
        "session_id": session_id,
        "user_id": getattr(state, "user_id", None),
        "ai_instance_id": getattr(state, "ai_instance_id", None),
        "turn_id": effective_turn_id,
    }
    for field_name, expected_value in expected_identity.items():
        if coerce_optional_text(getattr(marker, field_name, None)) != coerce_optional_text(
            expected_value
        ):
            raise ValueError(
                "Personal completion receipt owner identity mismatch: "
                f"field={field_name}"
            )
    marker_event_type = getattr(marker, "event_type", None)
    if marker_event_type not in {
        JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
        JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD,
        JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION,
    }:
        raise ValueError("Personal execution completion receipt has the wrong event type")

    payload = marker.payload if isinstance(getattr(marker, "payload", None), dict) else None
    if payload is None:
        raise ValueError("Personal execution completion marker is missing its payload envelope")
    envelope_identity = {
        "execution_id": execution_id,
        "session_id": session_id,
        "user_id": getattr(state, "user_id", None),
        "ai_instance_id": getattr(state, "ai_instance_id", None),
        "turn_id": effective_turn_id,
    }
    for field_name, expected_value in envelope_identity.items():
        if coerce_optional_text(payload.get(field_name)) != coerce_optional_text(
            expected_value
        ):
            raise ValueError(
                "Personal completion receipt payload owner identity mismatch: "
                f"field={field_name}"
            )
    if payload.get("event_type") != marker_event_type:
        raise ValueError("Personal execution completion receipt payload has the wrong event type")

    marker_data = payload.get("data") if isinstance(payload.get("data"), dict) else None
    from kait_os_main.core.common.terminal_finality import (
        WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY,
        validate_worker_wait_terminal_authority_receipt,
    )

    persisted_authority = (
        marker_data.get(WORKER_WAIT_TERMINAL_AUTHORITY_RECEIPT_KEY)
        if isinstance(marker_data, dict)
        else None
    )
    worker_wait_terminal_authority = None
    if persisted_authority is not None:
        worker_wait_terminal_authority = validate_worker_wait_terminal_authority_receipt(
            persisted_authority,
            execution_id=execution_id,
            turn_id=effective_turn_id,
        )
        if worker_wait_terminal_authority is None:
            raise ValueError("Personal completion receipt worker-wait authority is invalid")

    if marker_event_type == JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_HELD:
        hold_reason = coerce_optional_text(marker_data.get("reason")) if marker_data else None
        if (
            marker_data is None
            or marker_data.get("schema_version") != GOAL_PUBLICATION_HELD_SCHEMA_VERSION
            or marker_data.get("status") != "held"
            or marker_data.get("assistant_projection_committed") is not False
            or marker_data.get("visibility_classification")
            != GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION
            or hold_reason is None
        ):
            raise ValueError("Personal execution completion Goal hold receipt is invalid")
        require_valid_goal_publication_held_candidate(marker_data.get("candidate"))
        return PersonalCompletionReceipt(
            turn_id=effective_turn_id,
            publication_held=True,
            publication_hold_reason=hold_reason,
            worker_wait_terminal_authority=worker_wait_terminal_authority,
        )

    if marker_event_type == JOURNAL_EVENT_TYPE_WORKER_RESULT_CONSUMED_NON_PROJECTION:
        worker_execution_id_text = (
            coerce_optional_text(marker_data.get("worker_execution_id"))
            if marker_data
            else None
        )
        if (
            marker_data is None
            or marker_data.get("schema_version")
            != WORKER_RESULT_CONSUMED_NON_PROJECTION_SCHEMA_VERSION
            or marker_data.get("status") != "completed"
            or marker_data.get("assistant_projection_committed") is not False
            or marker_data.get("final_output_projected") is not False
            or marker_data.get("reason") != "worker_result_manually_consumed"
            or worker_execution_id_text is None
        ):
            raise ValueError(
                "Personal execution completion consumed worker-result non-projection receipt is invalid"
            )
        try:
            consumed_worker_execution_id = UUID(worker_execution_id_text)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(
                "Consumed worker-result non-projection receipt has an invalid worker identity"
            ) from exc

        from kait_os_main.services.execution.terminal_transition_barrier import (
            fresh_unit_of_work_from_session,
            reconstruct_worker_result_consumed_non_projection_receipt,
            validate_worker_result_consumed_non_projection_receipt,
        )

        fresh_transition_uow = fresh_unit_of_work_from_session(db)
        transition_receipt = (
            await reconstruct_worker_result_consumed_non_projection_receipt(
                execution_id=execution_id,
                session_id=session_id,
                user_id=getattr(state, "user_id", None),
                ai_instance_id=getattr(state, "ai_instance_id", None),
                turn_id=effective_turn_id,
                worker_execution_id=consumed_worker_execution_id,
                unit_of_work=fresh_transition_uow,
            )
        )
        transition_validation = (
            await validate_worker_result_consumed_non_projection_receipt(
                transition_receipt,
                worker_execution_id=consumed_worker_execution_id,
                unit_of_work=fresh_transition_uow,
            )
        )
        if not transition_validation.accepted or transition_validation.receipt is None:
            raise ValueError(
                "Consumed worker-result non-projection transition validation failed: "
                f"{transition_validation.status.value}:{transition_validation.reason}"
            )
        return PersonalCompletionReceipt(
            turn_id=effective_turn_id,
            result_consumption_non_projection=True,
            consumed_worker_execution_id=consumed_worker_execution_id,
            terminal_projection_transition_receipt=transition_validation.receipt,
        )

    raw_final_synthesis_input_cursor = (
        marker_data.get(FINAL_SYNTHESIS_INPUT_CURSOR_KEY)
        if isinstance(marker_data, dict)
        else None
    )
    final_synthesis_input_cursor = None
    if raw_final_synthesis_input_cursor is not None:
        final_synthesis_input_cursor = validate_final_synthesis_input_cursor(
            raw_final_synthesis_input_cursor,
            expected_execution_id=execution_id,
        )

    if marker_data is None or marker_data.get("status") != "completed":
        raise ValueError("Personal execution completion marker status is not completed")

    receipts = require_normalized_terminal_projection_coverage_receipts(marker_data)
    from kait_os_main.services.conversation.flow import (
        resolve_terminal_final_response_from_canonical_turn_transcript,
    )

    verified_terminal_output = resolve_terminal_final_response_from_canonical_turn_transcript(
        canonical_turn_transcript=marker_data.get("canonical_turn_transcript"),
        fallback_content=None,
    )
    final_receipt = receipts[-1]
    marker_message_id = coerce_optional_text(marker_data.get("message_id"))
    persisted_rows = final_receipt.get("persisted_rows")
    persisted_message_ids = (
        {
            coerce_optional_text(row.get("message_id"))
            for row in persisted_rows
            if isinstance(row, dict)
        }
        if isinstance(persisted_rows, list)
        else set()
    )
    if marker_message_id is None or marker_message_id not in persisted_message_ids:
        raise ValueError("Personal execution completion marker message identity is not receipt-backed")

    try:
        canonical_message_id = UUID(marker_message_id)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(
            "Personal execution completion marker canonical message identity is not a UUID"
        ) from exc

    from kait_os_main.services.execution.terminal_transition_barrier import (
        fresh_unit_of_work_from_session,
        reconstruct_terminal_projection_receipt,
        terminal_projection_participant_verifiers,
        validate_terminal_projection_receipt,
    )

    fresh_transition_uow = fresh_unit_of_work_from_session(db)
    terminal_projection_transition_receipt = await reconstruct_terminal_projection_receipt(
        execution_id=execution_id,
        session_id=session_id,
        user_id=getattr(state, "user_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        turn_id=effective_turn_id,
        terminal_receipt=marker_data,
        unit_of_work=fresh_transition_uow,
    )
    transition_validation = await validate_terminal_projection_receipt(
        terminal_projection_transition_receipt,
        unit_of_work=fresh_transition_uow,
        participant_verifiers=terminal_projection_participant_verifiers(
            execution_id=execution_id,
            turn_id=effective_turn_id,
            expected_status=marker_data.get("status"),
            expected_message_id=marker_data.get("message_id"),
        ),
    )
    if not transition_validation.accepted or transition_validation.receipt is None:
        raise ValueError(
            "Personal execution completion terminal projection transition validation failed: "
            f"{transition_validation.status.value}:{transition_validation.reason}"
        )
    terminal_projection_transition_receipt = transition_validation.receipt

    return PersonalCompletionReceipt(
        turn_id=effective_turn_id,
        canonical_message_id=canonical_message_id,
        verified_terminal_output=verified_terminal_output,
        final_synthesis_input_cursor=final_synthesis_input_cursor,
        worker_wait_terminal_authority=worker_wait_terminal_authority,
        terminal_projection_transition_receipt=terminal_projection_transition_receipt,
    )



@dataclass(frozen=True, slots=True)
class AcceptedStopTerminalization:
    """A stop accepted before the completion lock: the turn ends as that stop."""

    reason: str
    error_info: dict[str, object]
    final_output: object | None


@dataclass(frozen=True, slots=True)
class CompletionTerminalizationDependencies:
    """Runner facade ports for verified completion terminalization."""

    require_exact_personal_execution_scope_binding: AsyncHook
    lock_execution_for_runner_mutation: AsyncHook
    extract_execution_turn_id: SyncHook
    build_transactional_journal_append: SyncHook
    build_terminalized_lease_identity: SyncHook
    append_pipeline_interrupted_transition_journal_events: AsyncHook
    materialize_preterminal_pending_worker_wake_continuation_in_transaction: AsyncHook
    mark_pipeline_interrupted_state: SyncHook
    release_session_runnable_slot_for_state: AsyncHook
    clear_execution_lease_fields: Callable[[object], None]
    settle_pending_worker_wake_terminal_in_transaction: AsyncHook
    settle_evidence_cohort_synthesis_terminal_in_transaction: AsyncHook
    recover_specific_session_continuation_after_commit_best_effort: AsyncHook
    drain_session_continuations_after_terminal_best_effort: AsyncHook
    publish_session_runtime_state_event_snapshot: AsyncHook
    publication_held_terminalization_factory: SyncHook
    append_completed_transition_journal_events: AsyncHook
    materialize_terminalizing_background_fact_continuations_in_transaction: AsyncHook
    mark_completed_state: SyncHook
    dispatch_delegation_queue_after_terminal_if_needed: AsyncHook
    lease_lost_error_factory: LeaseLostErrorFactory


async def terminalize_execution_completion(
    execution_id: str,
    final_output: object | None,
    *,
    process_identity: ExecutionProcessIdentity | None,
    dependencies: CompletionTerminalizationDependencies,
) -> object | None:
    """Commit a verified completion or Goal-publication HOLD transition."""

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
    from kait_os_main.core.common.content import ensure_ucf, has_visible_content, to_content_parts

    async with AsyncSessionLocal() as db:
        prelock_state = await db.get(ExecutionState, UUID(execution_id))
        if prelock_state is not None:
            await dependencies.require_exact_personal_execution_scope_binding(
                db,
                state=prelock_state,
            )
        state = await dependencies.lock_execution_for_runner_mutation(
            db,
            execution_id=execution_id,
            process_identity=process_identity,
        )
        if state is None:
            if process_identity is not None:
                raise dependencies.lease_lost_error_factory(
                    "execution lease lost before completion terminalization: "
                    f"{process_identity.lease_owner}"
                )
            return None

        turn_id = dependencies.extract_execution_turn_id(
            getattr(state, "input_data", None)
        )
        effective_final_output = final_output
        completion_receipt = (
            await require_verified_personal_completion_receipt(
                db,
                state=state,
                execution_id=execution_id,
                turn_id=turn_id,
            )
        )
        turn_id = getattr(completion_receipt, "turn_id", None)
        if getattr(completion_receipt, "publication_held", False):
            effective_final_output = None
        elif getattr(completion_receipt, "result_consumption_non_projection", False):
            effective_final_output = None
        elif getattr(completion_receipt, "worker_wait_terminal_authority", None) is not None:
            # The signed, receipt-backed wait is a silent terminal predecessor,
            # not a missing assistant answer. Its exact worker linkage is still
            # installed/verified transactionally below before completion commits.
            if has_visible_content(effective_final_output) or has_visible_content(
                getattr(completion_receipt, "verified_terminal_output", None)
            ):
                raise ValueError("Verified worker-wait completion cannot publish visible final output")
            effective_final_output = None
        else:
            verified_terminal_output = getattr(
                completion_receipt,
                "verified_terminal_output",
                None,
            )
            if (
                effective_final_output not in (None, "", [])
                and verified_terminal_output not in (None, "", [])
                and to_content_parts(ensure_ucf(effective_final_output))
                != to_content_parts(ensure_ucf(verified_terminal_output))
            ):
                raise ValueError(
                    "Execution terminal event final output conflicts with the verified "
                    "terminal projection canonical transcript"
                )
            if effective_final_output in (None, "", []):
                effective_final_output = verified_terminal_output
            if effective_final_output in (None, "", []):
                raise ValueError(
                    "Execution completion requires authoritative terminal final output or "
                    "a verified terminal projection receipt recovery"
                )

        from kait_os_main.services.execution.execution_cancel_request import (
            accepted_stop_error_info,
        )

        stop_error_info = await accepted_stop_error_info(
            db,
            execution_id=UUID(execution_id),
            error_info=None,
        )
        if stop_error_info is not None:
            # The owner accepted a stop while this row was RUNNING (same row
            # lock). The already-produced output stays; the turn ends as the
            # user's stop, so every reason-only consumer (continuation drain,
            # goal/worker admission, recovery) sees one non-resumable stop.
            # No in-transaction continuation is materialized for it.
            from kait_os_main.services.execution import result_diagnostics
            from kait_os_main.services.execution.terminal_hitl_cleanup import (
                queue_terminal_hitl_cleanup_for_state,
            )

            stop_error_info = (
                result_diagnostics.augment_terminal_error_info(stop_error_info)
                or stop_error_info
            )
            stop_reason = str(stop_error_info["reason"])
            stop_reason_category = str(stop_error_info["reason_category"])
            terminalized_lease = dependencies.build_terminalized_lease_identity(
                execution_id=execution_id,
                lease_owner=getattr(state, "lease_owner", None),
                process_generation=getattr(state, "process_generation", None),
            )
            await dependencies.append_pipeline_interrupted_transition_journal_events(
                append_event=dependencies.build_transactional_journal_append(db),
                execution_id=execution_id,
                source="execution_runner_accepted_stop",
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                turn_id=turn_id,
                previous_status=state.status,
                desired_status=ExecutionStatus.INTERRUPTED,
                reason=stop_reason,
                reason_category=stop_reason_category,
                error_info=stop_error_info,
                final_response=effective_final_output,
                event_payload={
                    "execution_id": execution_id,
                    "status": ExecutionStatus.INTERRUPTED,
                    "reason": stop_reason,
                    "reason_category": stop_reason_category,
                    "explicit_user_action": True,
                },
                terminalized_lease=terminalized_lease,
            )
            dependencies.mark_pipeline_interrupted_state(
                state,
                status=ExecutionStatus.INTERRUPTED,
                timestamp=datetime.now(UTC),
                error_info=stop_error_info,
                final_response=effective_final_output,
            )
            await dependencies.release_session_runnable_slot_for_state(
                db=db,
                state=state,
                process_identity=process_identity,
            )
            dependencies.clear_execution_lease_fields(state)
            await dependencies.settle_pending_worker_wake_terminal_in_transaction(
                db=db,
                state=state,
                terminal_status=ExecutionStatus.INTERRUPTED,
            )
            await dependencies.settle_evidence_cohort_synthesis_terminal_in_transaction(
                db=db,
                state=state,
                execution_id=execution_id,
            )
            queue_terminal_hitl_cleanup_for_state(db, state)
            await db.commit()

            await dependencies.drain_session_continuations_after_terminal_best_effort(
                execution_id=execution_id,
            )
            await worker_fact_publication.append_parent_worker_fact_if_needed(
                db=db,
                execution_id=execution_id,
                state=cast(worker_fact_publication.WorkerResultState, state),
            )
            await dependencies.dispatch_delegation_queue_after_terminal_if_needed(
                db=db,
                execution_id=execution_id,
                state=state,
            )
            if state.session_id:
                await dependencies.publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=state.user_id,
                    session_id=state.session_id,
                    source="execution_runner_accepted_stop",
                    execution_id=execution_id,
                    owner_profile_id=state.ai_instance_id,
                )
            return AcceptedStopTerminalization(
                reason=stop_reason,
                error_info=dict(stop_error_info),
                final_output=effective_final_output,
            )

        worker_wait_terminal_authority = getattr(
            completion_receipt,
            "worker_wait_terminal_authority",
            None,
        )
        preterminal_worker_continuation_id: UUID | None = None
        if worker_wait_terminal_authority is not None:
            from kait_os_main.services.execution.session_continuation_admission import (
                install_pending_worker_wake_reservation,
            )

            await install_pending_worker_wake_reservation(
                db,
                state=state,
                authority=worker_wait_terminal_authority,
                verified_turn_id=turn_id,
            )

        if getattr(completion_receipt, "publication_held", False):
            from kait_os_main.services.execution.terminal_hitl_cleanup import (
                queue_terminal_hitl_cleanup_for_state,
            )

            hold_reason = (
                getattr(completion_receipt, "publication_hold_reason", None)
                or "goal_publication_held"
            )
            hold_error_info = {
                "reason": "goal_publication_held",
                "publication_hold_reason": hold_reason,
                "reason_category": "continuation",
                "recoverable": True,
                "source": "execution_runner_goal_publication_hold",
                "message": "Assistant publication is held pending Goal continuation",
            }
            terminalized_lease = dependencies.build_terminalized_lease_identity(
                execution_id=execution_id,
                lease_owner=getattr(state, "lease_owner", None),
                process_generation=getattr(state, "process_generation", None),
            )
            await dependencies.append_pipeline_interrupted_transition_journal_events(
                append_event=dependencies.build_transactional_journal_append(db),
                execution_id=execution_id,
                source="execution_runner_goal_publication_hold",
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                turn_id=turn_id,
                previous_status=state.status,
                desired_status=ExecutionStatus.INTERRUPTED,
                reason="goal_publication_held",
                reason_category="continuation",
                error_info=hold_error_info,
                final_response=None,
                event_payload={
                    "execution_id": execution_id,
                    "status": ExecutionStatus.INTERRUPTED,
                    "reason": "goal_publication_held",
                    "reason_category": "continuation",
                    "recoverable": True,
                },
                terminalized_lease=terminalized_lease,
            )
            if worker_wait_terminal_authority is not None:
                continuation_id = (
                    await dependencies.materialize_preterminal_pending_worker_wake_continuation_in_transaction(
                        db=db,
                        parent_state=state,
                        authority=worker_wait_terminal_authority,
                    )
                )
                if continuation_id is not None:
                    preterminal_worker_continuation_id = UUID(str(continuation_id))
            dependencies.mark_pipeline_interrupted_state(
                state,
                status=ExecutionStatus.INTERRUPTED,
                timestamp=datetime.now(UTC),
                error_info=hold_error_info,
                final_response=None,
            )
            state.final_output = None
            state.error_traceback = None
            await dependencies.release_session_runnable_slot_for_state(
                db=db,
                state=state,
                process_identity=process_identity,
            )
            dependencies.clear_execution_lease_fields(state)
            await dependencies.settle_pending_worker_wake_terminal_in_transaction(
                db=db,
                state=state,
                terminal_status=ExecutionStatus.INTERRUPTED,
            )
            await dependencies.settle_evidence_cohort_synthesis_terminal_in_transaction(
                db=db,
                state=state,
                execution_id=execution_id,
            )
            queue_terminal_hitl_cleanup_for_state(db, state)
            await db.commit()

            if preterminal_worker_continuation_id is not None:
                await dependencies.recover_specific_session_continuation_after_commit_best_effort(
                    continuation_execution_id=preterminal_worker_continuation_id,
                )
            await dependencies.drain_session_continuations_after_terminal_best_effort(
                execution_id=execution_id,
            )
            if state.session_id:
                await dependencies.publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=state.user_id,
                    session_id=state.session_id,
                    source="execution_runner_goal_publication_hold",
                    execution_id=execution_id,
                    owner_profile_id=state.ai_instance_id,
                )
            return dependencies.publication_held_terminalization_factory(
                reason="goal_publication_held"
            )

        terminalized_lease = dependencies.build_terminalized_lease_identity(
            execution_id=execution_id,
            lease_owner=getattr(state, "lease_owner", None),
            process_generation=getattr(state, "process_generation", None),
        )
        await dependencies.append_completed_transition_journal_events(
            append_event=dependencies.build_transactional_journal_append(db),
            execution_id=execution_id,
            source="execution_runner_complete",
            session_id=state.session_id,
            ai_instance_id=state.ai_instance_id,
            user_id=state.user_id,
            turn_id=turn_id,
            previous_status=state.status,
            final_output=effective_final_output,
            terminalized_lease=terminalized_lease,
        )

        background_leaf_evaluation = None
        canonical_message_id = getattr(completion_receipt, "canonical_message_id", None)
        final_synthesis_input_cursor = getattr(
            completion_receipt,
            "final_synthesis_input_cursor",
            None,
        )
        if canonical_message_id is not None and final_synthesis_input_cursor is not None:
            from kait_os_main.services.execution.background_leaf_evaluator import (
                evaluate_background_execution_leaf,
            )

            background_leaf_evaluation = await evaluate_background_execution_leaf(
                db,
                execution_id=execution_id,
                final_synthesis_input_cursor=final_synthesis_input_cursor,
            )
            logger.info(
                "[ExecutionRunner] Background terminal leaf evaluated: execution=%s leaf=%s "
                "starts=%d pairs=%d unresolved=%d malformed=%d late_facts=%d",
                mask_identifier(execution_id),
                background_leaf_evaluation.is_leaf,
                len(background_leaf_evaluation.parsed_starts),
                len(background_leaf_evaluation.terminal_pairs),
                len(background_leaf_evaluation.unresolved_identities),
                len(background_leaf_evaluation.malformed_evidence),
                len(background_leaf_evaluation.terminal_facts_after_cursor),
            )

        if worker_wait_terminal_authority is not None:
            continuation_id = (
                await dependencies.materialize_preterminal_pending_worker_wake_continuation_in_transaction(
                    db=db,
                    parent_state=state,
                    authority=worker_wait_terminal_authority,
                )
            )
            if continuation_id is not None:
                preterminal_worker_continuation_id = UUID(str(continuation_id))

        dependencies.mark_completed_state(
            state,
            completed_at=datetime.now(UTC),
            completed_status=ExecutionStatus.COMPLETED,
            final_output=effective_final_output,
        )
        await dependencies.release_session_runnable_slot_for_state(
            db=db,
            state=state,
            process_identity=process_identity,
        )
        dependencies.clear_execution_lease_fields(state)

        if background_leaf_evaluation is not None:
            await dependencies.materialize_terminalizing_background_fact_continuations_in_transaction(
                db=db,
                parent_state=state,
                leaf_evaluation=background_leaf_evaluation,
            )

        await dependencies.settle_pending_worker_wake_terminal_in_transaction(
            db=db,
            state=state,
            terminal_status=ExecutionStatus.COMPLETED,
        )
        await dependencies.settle_evidence_cohort_synthesis_terminal_in_transaction(
            db=db,
            state=state,
            execution_id=execution_id,
        )
        from kait_os_main.services.execution.terminal_hitl_cleanup import (
            queue_terminal_hitl_cleanup_for_state,
        )

        queue_terminal_hitl_cleanup_for_state(db, state)

        from kait_os_main.services.execution.durable_transition_barrier import (
            commit_transition,
        )
        from kait_os_main.services.execution.terminal_transition_barrier import (
            ExistingSessionCommitUnitOfWork,
            build_execution_terminal_transition_spec,
            execution_terminal_participant_verifiers,
            fresh_unit_of_work_from_session,
            persist_execution_terminal_receipt_participant,
            validate_execution_terminal_receipt,
        )

        terminal_predecessor_transition_receipt = getattr(
            completion_receipt,
            "terminal_projection_transition_receipt",
            None,
        )
        if terminal_predecessor_transition_receipt is None:
            await db.commit()
        else:
            execution_terminal_receipt = await commit_transition(
                build_execution_terminal_transition_spec(
                    terminal_projection_receipt=terminal_predecessor_transition_receipt,
                    terminal_status=ExecutionStatus.COMPLETED,
                    terminalized_lease=terminalized_lease,
                ),
                unit_of_work=ExistingSessionCommitUnitOfWork(
                    db,
                    fresh_unit_of_work=fresh_unit_of_work_from_session(db),
                ),
                participants=(
                    persist_execution_terminal_receipt_participant(
                        parent_scope_locked_session_id=getattr(
                            state,
                            "_runner_parent_snapshot_scope_locked_session_id",
                            None,
                        )
                    ),
                ),
                participant_verifiers=execution_terminal_participant_verifiers(
                    expected_status=ExecutionStatus.COMPLETED,
                    expected_terminalized_lease=terminalized_lease,
                ),
            )
            execution_terminal_validation = await validate_execution_terminal_receipt(
                execution_terminal_receipt,
                unit_of_work=fresh_unit_of_work_from_session(db),
                expected_status=ExecutionStatus.COMPLETED,
                expected_terminalized_lease=terminalized_lease,
            )
            if (
                not execution_terminal_validation.accepted
                or execution_terminal_validation.receipt is None
            ):
                raise ValueError(
                    "Execution terminal transition validation failed: "
                    f"{execution_terminal_validation.status.value}:"
                    f"{execution_terminal_validation.reason}"
                )

        if preterminal_worker_continuation_id is not None:
            await dependencies.recover_specific_session_continuation_after_commit_best_effort(
                continuation_execution_id=preterminal_worker_continuation_id,
            )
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
        if state.session_id:
            await dependencies.publish_session_runtime_state_event_snapshot(
                db=db,
                user_id=state.user_id,
                session_id=state.session_id,
                source="execution_runner_complete",
                execution_id=execution_id,
                owner_profile_id=state.ai_instance_id,
            )
        return effective_final_output
