"""Managed-restart execution terminal receipt owner."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from kait_os_main.services.execution.durable_transition_barrier import (
    DurableTransitionVerificationRequired,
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


async def commit_managed_restart_execution_terminal_receipt(
    *,
    db: object,
    execution_id: str,
    terminal_status: str,
    terminalized_lease: Mapping[str, object] | None,
    managed_restart_ack_receipt: object,
    parent_scope_locked_session_id: UUID | None = None,
) -> None:
    """Commit the managed-restart T2 causally after its exact ACK receipt."""

    if managed_restart_ack_receipt is None:
        return
    ack_execution_id = str(
        getattr(managed_restart_ack_receipt, "execution_id", "") or ""
    ).strip()
    ack_seq = getattr(managed_restart_ack_receipt, "committed_seq", None)
    if ack_execution_id != execution_id or not isinstance(ack_seq, int) or ack_seq < 1:
        raise DurableTransitionVerificationRequired(
            "managed restart ACK receipt identity is invalid"
        )
    if terminalized_lease is None:
        raise DurableTransitionVerificationRequired(
            "managed restart terminalization requires exact historical lease identity"
        )

    execution_terminal_receipt = await commit_transition(
        build_execution_terminal_transition_spec(
            terminal_projection_receipt=managed_restart_ack_receipt,
            terminal_status=terminal_status,
            terminalized_lease=terminalized_lease,
        ),
        unit_of_work=ExistingSessionCommitUnitOfWork(
            db,
            fresh_unit_of_work=fresh_unit_of_work_from_session(db),
        ),
        participants=(
            persist_execution_terminal_receipt_participant(
                parent_scope_locked_session_id=parent_scope_locked_session_id
            ),
        ),
        participant_verifiers=execution_terminal_participant_verifiers(
            expected_status=terminal_status,
            expected_terminalized_lease=terminalized_lease,
        ),
    )
    validation = await validate_execution_terminal_receipt(
        execution_terminal_receipt,
        unit_of_work=fresh_unit_of_work_from_session(db),
        expected_status=terminal_status,
        expected_terminalized_lease=terminalized_lease,
    )
    if not validation.accepted or validation.receipt != execution_terminal_receipt:
        raise DurableTransitionVerificationRequired(
            "managed restart execution terminal receipt validation failed"
        )
