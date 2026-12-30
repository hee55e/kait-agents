"""Stale execution reconciliation: liveness re-check, stale terminal transition, and its durable journal fact."""

# quality-gate: allow-any because=pure relocation from crud/execution/crud_execution_state.py (2026-09-03); the Any-typed lease/recovery payload boundary is unchanged

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.execution.semantic_durable_ledger import build_semantic_checkpoint_metadata
from kait_os_main.core.execution.session_continuation_contract import (
    is_non_runnable_session_continuation,
    runnable_execution_filter_expression,
)
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution import delegation_evidence_cohort, goal_publication_recovery, terminal_hitl_cleanup
from kait_os_main.services.execution import journal_writer as journal_writer_module
from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES, resolve_stale_transition

logger = logging.getLogger(__name__)


_STALE_TERMINAL_JOURNAL_SOURCE = "execution_liveness_reconcile"
_STALE_TERMINAL_IDEMPOTENCY_PREFIX = "stale_terminal_fact"


def _terminal_journal_event_type_for_status(status: str | None) -> str | None:
    normalized_status = str(status or "").strip().lower()
    if normalized_status == ExecutionStatus.TIMEOUT:
        return "execution_timeout"
    if normalized_status == ExecutionStatus.FAILED:
        return "execution_failed"
    if normalized_status == ExecutionStatus.INTERRUPTED:
        return "execution_cancelled"
    if normalized_status == ExecutionStatus.COMPLETED:
        return "execution_completed"
    return None


def _stale_transition(
    state: ExecutionState,
    *,
    now_ts: datetime,
) -> tuple[str | None, dict[str, Any] | None]:
    return resolve_stale_transition(
        status=state.status,
        created_at=state.created_at,
        started_at=state.started_at,
        updated_at=state.updated_at,
        input_data=getattr(state, "input_data", None),
        now=now_ts,
    )


def _apply_stale_transition_if_needed(
    state: ExecutionState,
    *,
    now_ts: datetime,
) -> dict[str, Any] | None:
    previous_status = str(state.status or "").strip().lower() or None
    next_status, next_error_info = _stale_transition(state, now_ts=now_ts)
    if not next_status:
        return None

    state.status = next_status
    state.updated_at = now_ts
    state.completed_at = now_ts
    if next_error_info is not None:
        state.error_info = next_error_info

    reason = (next_error_info or {}).get("reason")
    logger.warning(
        "[CRUD] Reconciled stale execution: %s -> %s (%s)",
        state.execution_id,
        next_status,
        reason,
    )
    return {
        "previous_status": previous_status,
        "status": str(next_status or "").strip().lower(),
        "error_info": next_error_info,
        "reason": str(reason or "").strip() or None,
    }


async def _append_stale_terminal_journal_fact(
    db: AsyncSession,
    state: ExecutionState,
    *,
    transition: dict[str, Any],
    now_ts: datetime,
) -> None:
    event_type = _terminal_journal_event_type_for_status(transition.get("status"))
    if not event_type:
        raise ValueError(f"Unsupported stale terminal status for journal fact: {transition.get('status')!r}")


    execution_id = str(getattr(state, "execution_id", "") or "").strip()
    reason = str(transition.get("reason") or "stale_execution_reconciled").strip()
    error_info = transition.get("error_info") if isinstance(transition.get("error_info"), dict) else None
    metadata = build_semantic_checkpoint_metadata(
        event_type=event_type,
        reason=RuntimeTransitionReason.STALE_EXECUTION_TIMEOUT,
        extra={
            "stale_reconciliation": True,
            "previous_status": transition.get("previous_status"),
            "status": transition.get("status"),
            "stale_reason": reason,
        },
    )
    await journal_writer_module.append_execution_event(
        db,
        execution_id=execution_id,
        event_type=event_type,
        source=_STALE_TERMINAL_JOURNAL_SOURCE,
        session_id=getattr(state, "session_id", None),
        ai_instance_id=getattr(state, "ai_instance_id", None),
        user_id=getattr(state, "user_id", None),
        created_at=now_ts,
        transition_reason=RuntimeTransitionReason.STALE_EXECUTION_TIMEOUT,
        idempotency_key=f"{_STALE_TERMINAL_IDEMPOTENCY_PREFIX}:{execution_id}:{event_type}:{reason}",
        data={
            "status": transition.get("status"),
            "previous_status": transition.get("previous_status"),
            "reason": reason,
            "error_info": error_info,
            "terminalized": True,
            "metadata": metadata,
        },
    )


async def _apply_stale_transition_with_journal_if_needed(
    db: AsyncSession,
    candidate: ExecutionState,
    *,
    now_ts: datetime,
) -> bool:
    # A scan is only a hint. A worker can claim the row, renew its heartbeat
    # or publish a fresh admission before we write. Lock only expiry candidates
    # and refresh the identity map before deciding or emitting any terminal fact.
    observed_status = candidate.status
    next_status, _ = _stale_transition(candidate, now_ts=now_ts)
    if not next_status:
        return False
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Enter its writer transaction without
        # touching timestamps or requiring the session-slot table.
        await db.execute(text("UPDATE execution_states SET updated_at = updated_at WHERE 0"))
    state = await db.scalar(
        select(ExecutionState)
        .where(
            ExecutionState.execution_id == candidate.execution_id,
            ExecutionState.user_id == candidate.user_id,
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if state is None or state.status != observed_status or is_non_runnable_session_continuation(state):
        return False
    transition = _apply_stale_transition_if_needed(state, now_ts=now_ts)
    if transition is None:
        return False
    await _append_stale_terminal_journal_fact(db, state, transition=transition, now_ts=now_ts)


    await goal_publication_recovery.append_goal_publication_recovery_failure_if_needed(
        db=db,
        continuation_state=state,
        continuation_status=transition.get("status"),
        continuation_error_info=transition.get("error_info"),
        occurred_at=now_ts,
    )


    if delegation_evidence_cohort.is_evidence_cohort_synthesis_input(getattr(state, "input_data", None)):
        settled = await delegation_evidence_cohort.mark_evidence_cohort_synthesis_terminal(
            db=db,
            synthesis_execution_id=state.execution_id,
            status=state.status,
            error_info=state.error_info,
        )
        if not settled:
            raise RuntimeError(
                "stale evidence cohort synthesis could not settle its claimed cohort"
            )


    terminal_hitl_cleanup.queue_terminal_hitl_cleanup_for_state(db, state)
    return True


async def reconcile_execution_liveness(
    db: AsyncSession,
    execution_id: UUID,
    *,
    user_id: UUID | None = None,
    now: datetime | None = None,
) -> tuple[ExecutionState | None, bool]:
    """
    단건 실행 상태를 조회하면서 stale 상태를 즉시 정리합니다.

    Returns:
        (state, reconciled)
    """
    state = (
        await crud_execution_state.get_execution_state_for_user(db, execution_id, user_id)
        if user_id is not None
        else await crud_execution_state.get_execution_state(db, execution_id)
    )
    if not state:
        return None, False


    if is_non_runnable_session_continuation(state):
        return state, False

    now_ts = now or datetime.now(UTC)
    reconciled = await _apply_stale_transition_with_journal_if_needed(db, state, now_ts=now_ts)
    if reconciled:
        await db.flush()
        await db.refresh(state)
    return state, reconciled


async def reconcile_stale_executions(
    db: AsyncSession,
    *,
    user_id: UUID | None = None,
    now: datetime | None = None,
) -> int:
    """
    pending/running 실행 전체에서 stale 상태를 정리합니다.

    commit은 호출자가 담당합니다.
    """

    query = select(ExecutionState).where(
        ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
        runnable_execution_filter_expression(),
    )
    if user_id:
        query = query.where(ExecutionState.user_id == user_id)

    result = await db.execute(query)
    states = list(result.scalars().all())
    now_ts = now or datetime.now(UTC)
    reconciled_count = 0
    for state in states:
        if await _apply_stale_transition_with_journal_if_needed(db, state, now_ts=now_ts):
            reconciled_count += 1

    if reconciled_count:
        await db.flush()
    return reconciled_count


async def reconcile_stale_executions_for_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    now: datetime | None = None,
) -> int:
    """
    특정 세션의 pending/running 실행에서 stale 상태를 정리합니다.

    commit은 호출자가 담당합니다.
    """

    result = await db.execute(
        select(ExecutionState).where(
            and_(
                ExecutionState.session_id == session_id,
                ExecutionState.user_id == user_id,
                ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
                runnable_execution_filter_expression(),
            )
        )
    )
    states = list(result.scalars().all())
    now_ts = now or datetime.now(UTC)
    reconciled_count = 0
    for state in states:
        if await _apply_stale_transition_with_journal_if_needed(db, state, now_ts=now_ts):
            reconciled_count += 1

    if reconciled_count:
        await db.flush()
    return reconciled_count
