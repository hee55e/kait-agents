"""Terminal FAILED/TIMEOUT/INTERRUPTED status transition owner."""

from __future__ import annotations

from kait_os_main.services.execution import worker_fact_publication

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias, cast

from kait_os_main.services.execution.process_identity import ExecutionProcessIdentity
from kait_os_main.services.execution import result_diagnostics

logger = logging.getLogger(__name__)

AsyncHook: TypeAlias = Callable[..., Awaitable[object]]
SyncHook: TypeAlias = Callable[..., object]
PublishEvent: TypeAlias = Callable[[str, dict[str, object]], Awaitable[None]]
LeaseLostErrorFactory: TypeAlias = Callable[[str], RuntimeError]


@dataclass(frozen=True, slots=True)
class StatusTerminalizationDependencies:
    """Runner facade ports for one terminal status mutation."""

    lock_execution_for_runner_mutation: AsyncHook
    mark_status_update_state: SyncHook
    build_transactional_journal_append: SyncHook
    append_status_transition_journal_events: AsyncHook
    build_terminalized_lease_identity: SyncHook
    normalize_trace_text: SyncHook
    classify_interrupted_reason: SyncHook
    release_session_runnable_slot_for_state: AsyncHook
    clear_execution_lease_fields: Callable[[object], None]
    settle_pending_worker_wake_terminal_in_transaction: AsyncHook
    settle_evidence_cohort_synthesis_terminal_in_transaction: AsyncHook
    commit_managed_restart_execution_terminal_receipt: AsyncHook
    drain_session_continuations_after_terminal_best_effort: AsyncHook
    dispatch_delegation_queue_after_terminal_if_needed: AsyncHook
    publish_session_runtime_state_event_snapshot: AsyncHook
    publish_delegation_session_event: AsyncHook
    build_failure_terminal_events: SyncHook
    is_delegation_execution_input: SyncHook
    extract_execution_turn_id: SyncHook
    lease_lost_error_factory: LeaseLostErrorFactory


async def terminalize_status_update(
    execution_id: str,
    *,
    status: str,
    publish_event: PublishEvent,
    error_info: dict[str, object] | None,
    error_traceback: str | None,
    process_identity: ExecutionProcessIdentity | None,
    managed_restart_ack_receipt: object | None,
    dependencies: StatusTerminalizationDependencies,
) -> None:
    """Commit one terminal status transition and publish its terminal events."""

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionStatus

    terminal_statuses = (
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.TIMEOUT,
        ExecutionStatus.FAILED,
    )
    if status not in terminal_statuses:
        raise ValueError(f"terminalize_status_update received nonterminal status: {status}")

    final_output_for_event: object = None
    interrupt_mode_for_event = "cancel"
    effective_error_info = result_diagnostics.augment_terminal_error_info(error_info)
    delegated_user_id: object = None
    delegated_ai_instance_id: object = None
    delegated_session_id: object = None
    is_delegated_execution = False
    runtime_sync_user_id: object = None
    runtime_sync_session_id: object = None
    runtime_sync_ai_instance_id: object = None

    async with AsyncSessionLocal() as db:
        state = await dependencies.lock_execution_for_runner_mutation(
            db,
            execution_id=execution_id,
            process_identity=process_identity,
        )
        if state is None and process_identity is not None:
            raise dependencies.lease_lost_error_factory(
                f"execution lease lost before status terminalization: {process_identity.lease_owner}"
            )

        if state:
            previous_status = getattr(state, "status", None)
            now_ts = datetime.now(UTC)
            existing_error_info_was_dict = isinstance(
                getattr(state, "error_info", None),
                dict,
            )
            if status == ExecutionStatus.INTERRUPTED and managed_restart_ack_receipt is None:
                # An accepted stop outranks the interruption reason this caller
                # computed before taking the lock (e.g. the lease-stall reason).
                from uuid import UUID

                from kait_os_main.services.execution.execution_cancel_request import (
                    accepted_stop_error_info,
                )

                stop_error_info = await accepted_stop_error_info(
                    db,
                    execution_id=UUID(execution_id),
                    error_info=effective_error_info,
                )
                if stop_error_info is not None:
                    effective_error_info = (
                        result_diagnostics.augment_terminal_error_info(stop_error_info)
                        or stop_error_info
                    )
                    error_info = effective_error_info
            dependencies.mark_status_update_state(
                state,
                status=status,
                timestamp=now_ts,
                error_info=effective_error_info,
                error_traceback=error_traceback,
                interrupted_default_error_info=(
                    result_diagnostics.augment_terminal_error_info(
                        {
                            "reason": "user_cancelled",
                            "reason_category": "cancel",
                            "message": "User cancelled",
                        }
                    )
                    if status == ExecutionStatus.INTERRUPTED
                    else None
                ),
            )
            final_output_for_event = getattr(state, "final_output", None)
            if isinstance(getattr(state, "error_info", None), dict):
                augmented_error_info = result_diagnostics.augment_terminal_error_info(
                    getattr(state, "error_info", None)
                )
                effective_error_info = augmented_error_info
                if error_info is not None or not existing_error_info_was_dict:
                    state.error_info = augmented_error_info

            input_data = state.input_data if isinstance(state.input_data, dict) else {}
            is_delegated_execution = bool(
                dependencies.is_delegation_execution_input(input_data)
            )
            delegated_user_id = state.user_id
            delegated_ai_instance_id = state.ai_instance_id
            delegated_session_id = state.session_id
            runtime_sync_user_id = state.user_id
            runtime_sync_session_id = state.session_id
            runtime_sync_ai_instance_id = state.ai_instance_id
            interrupt_mode_for_event = str(input_data.get("interrupt_mode") or "cancel")
            turn_id = dependencies.extract_execution_turn_id(input_data)

            terminalized_lease = dependencies.build_terminalized_lease_identity(
                execution_id=execution_id,
                lease_owner=getattr(state, "lease_owner", None),
                process_generation=getattr(state, "process_generation", None),
            )
            normalized_reason = None
            reason_category = None
            if isinstance(effective_error_info, dict):
                normalized_reason = dependencies.normalize_trace_text(
                    effective_error_info.get("reason")
                )
                reason_category = effective_error_info.get("reason_category")
                if reason_category is None and normalized_reason is not None:
                    reason_category = dependencies.classify_interrupted_reason(
                        normalized_reason
                    )

            await dependencies.append_status_transition_journal_events(
                append_event=dependencies.build_transactional_journal_append(db),
                execution_id=execution_id,
                source="execution_runner_status_update",
                session_id=state.session_id,
                ai_instance_id=state.ai_instance_id,
                user_id=state.user_id,
                turn_id=turn_id,
                previous_status=previous_status,
                status=status,
                error_info=effective_error_info,
                error_traceback=error_traceback,
                final_output=final_output_for_event,
                reason=normalized_reason,
                reason_category=reason_category,
                terminalized_lease=terminalized_lease,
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
                terminal_status=status,
            )
            await dependencies.settle_evidence_cohort_synthesis_terminal_in_transaction(
                db=db,
                state=state,
                execution_id=execution_id,
            )
            if status in (ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT):
                from kait_os_main.services.execution.goal_publication_recovery import (
                    append_goal_publication_recovery_failure_if_needed,
                )

                await append_goal_publication_recovery_failure_if_needed(
                    db=db,
                    continuation_state=state,
                    continuation_status=status,
                    continuation_error_info=effective_error_info,
                    occurred_at=now_ts,
                )
            from kait_os_main.services.execution.terminal_hitl_cleanup import (
                queue_terminal_hitl_cleanup_for_state,
            )

            queue_terminal_hitl_cleanup_for_state(db, state)
            if managed_restart_ack_receipt is not None:
                await dependencies.commit_managed_restart_execution_terminal_receipt(
                    db=db,
                    execution_id=execution_id,
                    terminal_status=status,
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
            if runtime_sync_session_id:
                await dependencies.publish_session_runtime_state_event_snapshot(
                    db=db,
                    user_id=runtime_sync_user_id,
                    session_id=runtime_sync_session_id,
                    source="execution_runner_status_update",
                    execution_id=execution_id,
                    owner_profile_id=runtime_sync_ai_instance_id,
                )

    if is_delegated_execution and delegated_user_id and delegated_ai_instance_id:
        reason_category = (
            effective_error_info.get("reason_category")
            if isinstance(effective_error_info, dict)
            else None
        )
        await dependencies.publish_delegation_session_event(
            user_id=delegated_user_id,
            ai_instance_id=delegated_ai_instance_id,
            session_id=delegated_session_id,
            execution_id=execution_id,
            status=status,
            reason_category=reason_category,
        )

    terminal_events = dependencies.build_failure_terminal_events(
        execution_id=execution_id,
        status=status,
        final_output=final_output_for_event,
        error_info=effective_error_info,
        error_traceback=error_traceback,
        interrupt_mode=interrupt_mode_for_event,
        metadata_source="execution_runner_status_update",
        deprecated_payload={
            "execution_id": execution_id,
            "status": status,
            "error": effective_error_info,
        },
    )
    for event in terminal_events:
        await publish_event(execution_id, event)
