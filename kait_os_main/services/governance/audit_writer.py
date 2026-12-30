from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.governance import crud_governance
from kait_os_main.db_models.governance import GovernanceModeDecision
from kait_os_main.schemas.governance import GovernanceModeDecisionCreate


def _uuid(value: Any) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def build_decision_create_from_payload(payload: dict[str, Any]) -> GovernanceModeDecisionCreate:
    return GovernanceModeDecisionCreate(
        decision_id=_uuid(payload["decision_id"]) if payload.get("decision_id") else None,
        assignment_id=_uuid(payload["assignment_id"]),
        user_id=_uuid(payload["user_id"]),
        session_id=_uuid(payload["session_id"]),
        mode_id="supervisor",
        target_ai_instance_id=_uuid(payload["target_ai_instance_id"]),
        mode_ai_instance_id=_uuid(payload["mode_ai_instance_id"]),
        trigger_type=payload.get("trigger_type") or "post_turn_completed",
        trigger_ref=payload.get("trigger_ref") or {},
        action=payload["action"],
        confidence=payload.get("confidence"),
        reason=payload.get("reason"),
        message_payload=payload.get("message_payload"),
        cycle_index=int(payload.get("cycle_index") or 0),
        status=payload.get("status") or "decided",
        raw_output=payload.get("raw_output"),
        error_info=payload.get("error_info"),
    )


async def write_governance_decision(
    db: AsyncSession,
    *,
    data: GovernanceModeDecisionCreate,
) -> GovernanceModeDecision:
    """Persist one governance decision without committing the transaction."""

    return await crud_governance.create_decision(db, data=data)


async def write_governance_decision_payload(
    db: AsyncSession,
    *,
    payload: dict[str, Any],
    commit: bool = False,
) -> GovernanceModeDecision:
    """Persist one governance decision payload, optionally committing.

    Default commit=False preserves CRUD/service transaction discipline. The
    terminal scheduler may opt into commit when running in its fresh DB session.
    """

    row = await write_governance_decision(
        db,
        data=build_decision_create_from_payload(payload),
    )
    if commit:
        commit_fn = getattr(db, "commit", None)
        if callable(commit_fn):
            await commit_fn()
    return row
