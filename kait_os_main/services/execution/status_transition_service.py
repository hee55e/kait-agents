"""Execution status transition journal helpers.

This module intentionally has no DB/session ownership.  The runner still owns
loading and mutating ``ExecutionState`` for now, while this service owns the
small but critical invariant that status transition journal facts are appended
in a deterministic order before the caller commits the state projection.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kait_os_main.db_models.execution_state import ExecutionStatus

AppendExecutionJournalEvent = Callable[..., Awaitable[None]]



def build_terminalized_lease_identity(
    *,
    execution_id: Any,
    lease_owner: Any,
    process_generation: Any,
) -> dict[str, str] | None:
    """Return exact historical lease proof only when the full identity exists."""
    execution_text = str(execution_id or "").strip()
    owner_text = str(lease_owner or "").strip()
    generation_text = str(process_generation or "").strip()
    if not execution_text or not owner_text or not generation_text:
        return None
    return {
        "execution_id": execution_text,
        "lease_owner": owner_text,
        "process_generation": generation_text,
    }


def _terminalized_lease_payload(
    value: dict[str, Any] | None,
    *,
    previous_status: str,
) -> dict[str, str] | None:
    if value is None:
        return None
    if previous_status != ExecutionStatus.RUNNING:
        raise ValueError("terminalized lease proof requires previous_status=running")
    proof = build_terminalized_lease_identity(
        execution_id=value.get("execution_id"),
        lease_owner=value.get("lease_owner"),
        process_generation=value.get("process_generation"),
    )
    if proof is None:
        raise ValueError("terminalized lease proof requires exact execution, owner, and generation")
    return proof


@dataclass(frozen=True, slots=True)
class StatusTransitionJournalPlan:
    """Journal plan for one ExecutionState status transition."""

    payload: dict[str, Any]
    terminal_event_type: str | None
    terminal_idempotency_key: str | None


def build_status_transition_journal_payload(
    *,
    previous_status: str,
    status: str,
    error_info: dict[str, Any] | Any | None,
    error_traceback: str | None,
    final_output: Any,
    reason: str | None,
    reason_category: str | None,
    terminalized_lease: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the canonical journal payload for a status transition."""
    payload = {
        "previous_status": previous_status,
        "status": status,
        "error_info": copy.deepcopy(error_info) if isinstance(error_info, dict) else error_info,
        "error_traceback": error_traceback,
        "final_output": copy.deepcopy(final_output),
        "reason": reason,
        "reason_category": reason_category,
    }
    lease_proof = _terminalized_lease_payload(
        terminalized_lease,
        previous_status=previous_status,
    )
    if lease_proof is not None:
        payload["terminalized"] = True
        payload["terminalized_lease"] = lease_proof
    return payload


def build_status_transition_journal_plan(
    *,
    previous_status: str,
    status: str,
    error_info: dict[str, Any] | Any | None,
    error_traceback: str | None,
    final_output: Any,
    reason: str | None,
    reason_category: str | None,
    terminalized_lease: dict[str, Any] | None = None,
) -> StatusTransitionJournalPlan:
    """Resolve ordered journal facts for a status transition.

    ``execution_status_changed`` is always first.  Terminal detail events are
    appended second only when the status contract requires them.
    """
    payload = build_status_transition_journal_payload(
        previous_status=previous_status,
        status=status,
        error_info=error_info,
        error_traceback=error_traceback,
        final_output=final_output,
        reason=reason,
        reason_category=reason_category,
        terminalized_lease=terminalized_lease,
    )

    terminal_event_type: str | None = None
    terminal_idempotency_key: str | None = None
    if status == ExecutionStatus.FAILED:
        terminal_event_type = "execution_failed"
        terminal_idempotency_key = f"execution_failed:{reason or 'none'}"
    elif status == ExecutionStatus.TIMEOUT:
        terminal_event_type = "execution_timeout"
        terminal_idempotency_key = f"execution_timeout:{reason or 'timeout'}"
    elif status == ExecutionStatus.INTERRUPTED and reason_category == "cancel":
        terminal_event_type = "execution_cancelled"
        terminal_idempotency_key = f"execution_cancelled:{reason or 'cancelled'}"

    return StatusTransitionJournalPlan(
        payload=payload,
        terminal_event_type=terminal_event_type,
        terminal_idempotency_key=terminal_idempotency_key,
    )


async def append_status_transition_journal_events(
    *,
    append_event: AppendExecutionJournalEvent,
    execution_id: str,
    source: str,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    turn_id: str | None,
    previous_status: str,
    status: str,
    error_info: dict[str, Any] | Any | None,
    error_traceback: str | None,
    final_output: Any,
    reason: str | None,
    reason_category: str | None,
    terminalized_lease: dict[str, Any] | None = None,
) -> StatusTransitionJournalPlan:
    """Append status transition journal facts in their protected order."""
    plan = build_status_transition_journal_plan(
        previous_status=previous_status,
        status=status,
        error_info=error_info,
        error_traceback=error_traceback,
        final_output=final_output,
        reason=reason,
        reason_category=reason_category,
        terminalized_lease=terminalized_lease,
    )
    await append_event(
        execution_id=execution_id,
        event_type="execution_status_changed",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=plan.payload,
        idempotency_key=f"status:{previous_status}->{status}:{reason or 'none'}",
    )
    if plan.terminal_event_type is not None:
        await append_event(
            execution_id=execution_id,
            event_type=plan.terminal_event_type,
            source=source,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            data=plan.payload,
            idempotency_key=plan.terminal_idempotency_key,
        )
    return plan


async def append_start_transition_journal_events(
    *,
    append_event: AppendExecutionJournalEvent,
    execution_id: str,
    source: str,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    turn_id: str | None,
    previous_status: str,
    input_type: Any,
    interrupt_mode: Any,
    is_resumption: bool,
) -> dict[str, Any]:
    """Append execution start/status journal facts in protected order."""
    payload = {
        "previous_status": previous_status,
        "status": ExecutionStatus.RUNNING,
        "input_type": input_type,
        "interrupt_mode": interrupt_mode,
        "is_resumption": bool(is_resumption),
    }
    await append_event(
        execution_id=execution_id,
        event_type="execution_started",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key="execution_started",
    )
    await append_event(
        execution_id=execution_id,
        event_type="execution_status_changed",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key=f"status:{previous_status}->{ExecutionStatus.RUNNING}",
    )
    return payload


async def append_completed_transition_journal_events(
    *,
    append_event: AppendExecutionJournalEvent,
    execution_id: str,
    source: str,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    turn_id: str | None,
    previous_status: str,
    final_output: Any,
    terminalized_lease: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append completed status/detail journal facts in protected order."""
    payload = {
        "previous_status": previous_status,
        "status": ExecutionStatus.COMPLETED,
        "final_output": copy.deepcopy(final_output),
    }
    lease_proof = _terminalized_lease_payload(
        terminalized_lease,
        previous_status=previous_status,
    )
    if lease_proof is not None:
        payload["terminalized"] = True
        payload["terminalized_lease"] = lease_proof
    await append_event(
        execution_id=execution_id,
        event_type="execution_status_changed",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key=f"status:{previous_status}->{ExecutionStatus.COMPLETED}",
    )
    await append_event(
        execution_id=execution_id,
        event_type="execution_completed",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key="execution_completed",
    )
    return payload


async def append_pipeline_interrupted_transition_journal_events(
    *,
    append_event: AppendExecutionJournalEvent,
    execution_id: str,
    source: str,
    session_id: Any,
    ai_instance_id: Any,
    user_id: Any,
    turn_id: str | None,
    previous_status: str,
    desired_status: str,
    reason: str,
    reason_category: str,
    error_info: dict[str, Any],
    final_response: Any,
    event_payload: dict[str, Any] | None,
    terminalized_lease: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append pipeline-interrupted journal facts before caller commits projection."""
    payload = {
        "previous_status": previous_status,
        "status": desired_status,
        "reason": reason,
        "reason_category": reason_category,
        "error_info": copy.deepcopy(error_info),
        "final_response": final_response,
        "event_payload": copy.deepcopy(event_payload) if isinstance(event_payload, dict) else {},
    }

    lease_proof = _terminalized_lease_payload(
        terminalized_lease,
        previous_status=previous_status,
    )
    if lease_proof is not None:
        payload["terminalized"] = True
        payload["terminalized_lease"] = lease_proof
    await append_event(
        execution_id=execution_id,
        event_type="pipeline_interrupted",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key=f"pipeline_interrupted:{desired_status}:{reason}",
    )
    await append_event(
        execution_id=execution_id,
        event_type="execution_status_changed",
        source=source,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        data=payload,
        idempotency_key=f"status:{previous_status}->{desired_status}:{reason}",
    )
    if desired_status == ExecutionStatus.FAILED:
        await append_event(
            execution_id=execution_id,
            event_type="execution_failed",
            source=source,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            data=payload,
            idempotency_key=f"execution_failed:{reason}",
        )
    elif desired_status == ExecutionStatus.INTERRUPTED and reason_category == "cancel":
        await append_event(
            execution_id=execution_id,
            event_type="execution_cancelled",
            source=source,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=user_id,
            turn_id=turn_id,
            data=payload,
            idempotency_key=f"execution_cancelled:{reason}",
        )
    return payload
