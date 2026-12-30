from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.governance import GovernanceModeAssignment, GovernanceModeDecision
from kait_os_main.schemas.governance import (
    GovernanceModeAssignmentCreate,
    GovernanceModeAssignmentUpdate,
    GovernanceModeDecisionCreate,
)


def _assignment_payload(data: GovernanceModeAssignmentCreate | GovernanceModeAssignmentUpdate) -> dict:
    return data.model_dump(exclude_unset=True) if hasattr(data, "model_dump") else dict(data)


async def create_assignment(
    db: AsyncSession,
    *,
    user_id: UUID,
    data: GovernanceModeAssignmentCreate,
) -> GovernanceModeAssignment:
    payload = _assignment_payload(data)
    row = GovernanceModeAssignment(
        user_id=user_id,
        scope_type=payload.get("scope_type", "session"),
        scope_id=payload["scope_id"],
        mode_id=payload.get("mode_id", "supervisor"),
        enabled=payload.get("enabled", True),
        target_config=payload.get("target_config") or {},
        actor_config=payload.get("actor_config") or {},
        context_config=payload.get("context_config") or {},
        decision_config=payload.get("decision_config") or {},
        guard_config=payload.get("guard_config") or {},
    )
    db.add(row)
    try:
        await db.flush()
        await db.refresh(row)
        return row
    except IntegrityError as exc:
        if "uq_governance_assignments_user_scope_mode" in str(exc):
            raise ValueError("Governance mode assignment already exists for this user/scope/mode") from exc
        raise


async def get_assignment(
    db: AsyncSession,
    *,
    user_id: UUID,
    assignment_id: UUID,
) -> GovernanceModeAssignment | None:
    result = await db.execute(
        select(GovernanceModeAssignment).where(
            and_(
                GovernanceModeAssignment.user_id == user_id,
                GovernanceModeAssignment.assignment_id == assignment_id,
            )
        )
    )
    return result.scalar_one_or_none()


async def get_assignment_for_scope_mode(
    db: AsyncSession,
    *,
    user_id: UUID,
    scope_type: str,
    scope_id: UUID,
    mode_id: str = "supervisor",
) -> GovernanceModeAssignment | None:
    result = await db.execute(
        select(GovernanceModeAssignment).where(
            and_(
                GovernanceModeAssignment.user_id == user_id,
                GovernanceModeAssignment.scope_type == scope_type,
                GovernanceModeAssignment.scope_id == scope_id,
                GovernanceModeAssignment.mode_id == mode_id,
            )
        )
    )
    return result.scalar_one_or_none()


async def get_enabled_assignment_for_session_mode(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    mode_id: str = "supervisor",
) -> GovernanceModeAssignment | None:
    result = await db.execute(
        select(GovernanceModeAssignment).where(
            and_(
                GovernanceModeAssignment.user_id == user_id,
                GovernanceModeAssignment.scope_type == "session",
                GovernanceModeAssignment.scope_id == session_id,
                GovernanceModeAssignment.mode_id == mode_id,
                GovernanceModeAssignment.enabled.is_(True),
            )
        )
    )
    return result.scalar_one_or_none()


async def update_assignment(
    db: AsyncSession,
    *,
    row: GovernanceModeAssignment,
    data: GovernanceModeAssignmentUpdate,
) -> GovernanceModeAssignment:
    payload = _assignment_payload(data)
    for field, value in payload.items():
        setattr(row, field, value)
    db.add(row)
    try:
        await db.flush()
        await db.refresh(row)
        return row
    except IntegrityError as exc:
        if "uq_governance_assignments_user_scope_mode" in str(exc):
            raise ValueError("Governance mode assignment already exists for this user/scope/mode") from exc
        raise


async def create_decision(
    db: AsyncSession,
    *,
    data: GovernanceModeDecisionCreate,
) -> GovernanceModeDecision:
    payload = data.model_dump()
    row = GovernanceModeDecision(
        decision_id=payload.get("decision_id"),
        assignment_id=payload["assignment_id"],
        user_id=payload["user_id"],
        session_id=payload["session_id"],
        mode_id=payload.get("mode_id", "supervisor"),
        target_ai_instance_id=payload["target_ai_instance_id"],
        mode_ai_instance_id=payload["mode_ai_instance_id"],
        trigger_type=payload.get("trigger_type", "post_turn_completed"),
        trigger_ref=payload.get("trigger_ref") or {},
        action=payload["action"],
        confidence=payload.get("confidence"),
        reason=payload.get("reason"),
        message_payload=payload.get("message_payload"),
        cycle_index=payload.get("cycle_index") or 0,
        status=payload.get("status") or "decided",
        raw_output=payload.get("raw_output"),
        error_info=payload.get("error_info"),
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return row


async def list_recent_decisions(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    assignment_id: UUID | None = None,
    mode_id: str | None = None,
    limit: int = 20,
) -> list[GovernanceModeDecision]:
    bounded_limit = min(100, max(1, int(limit)))
    query = select(GovernanceModeDecision).where(
        and_(
            GovernanceModeDecision.user_id == user_id,
            GovernanceModeDecision.session_id == session_id,
        )
    )
    if assignment_id is not None:
        query = query.where(GovernanceModeDecision.assignment_id == assignment_id)
    if mode_id:
        query = query.where(GovernanceModeDecision.mode_id == mode_id)
    query = query.order_by(desc(GovernanceModeDecision.created_at)).limit(bounded_limit)
    result = await db.execute(query)
    return list(result.scalars().all())
