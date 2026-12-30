from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.governance import crud_governance
from kait_os_main.db_models.governance import GovernanceModeAssignment


def _normalize_uuid_text(value: object) -> str:
    return str(value or "").strip().lower()


def assignment_targets_ai(assignment: GovernanceModeAssignment, target_ai_instance_id: UUID | str) -> bool:
    config = assignment.target_config if isinstance(assignment.target_config, dict) else {}
    if config.get("mode", "selected") != "selected":
        return False
    target_text = _normalize_uuid_text(target_ai_instance_id)
    ai_ids = config.get("ai_instance_ids")
    if not isinstance(ai_ids, list):
        return False
    return target_text in {_normalize_uuid_text(item) for item in ai_ids}


def resolve_single_supervisor_ai_id(assignment: GovernanceModeAssignment) -> UUID | None:
    config = assignment.actor_config if isinstance(assignment.actor_config, dict) else {}
    if config.get("mode", "selected") != "selected":
        return None
    ai_ids = config.get("ai_instance_ids")
    if not isinstance(ai_ids, list) or len(ai_ids) != 1:
        return None
    try:
        return UUID(str(ai_ids[0]))
    except Exception:
        return None


async def resolve_supervisor_assignment(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
) -> GovernanceModeAssignment | None:
    assignment = await crud_governance.get_enabled_assignment_for_session_mode(
        db,
        user_id=user_id,
        session_id=session_id,
        mode_id="supervisor",
    )
    if assignment is None:
        return None
    if not assignment_targets_ai(assignment, target_ai_instance_id):
        return None
    if resolve_single_supervisor_ai_id(assignment) is None:
        return None
    return assignment
