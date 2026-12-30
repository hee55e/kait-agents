"""World-session execution identity admission.

Possession of a ``world_session_id`` is only a locator.  A conversation turn
may read or append world history only while the authenticated user is the
owner (or an explicit USER participant) and the selected AI is an explicit AI
participant in the same active session.  Legacy PUBLIC rows intentionally use
the same execution rule; public discovery is not write/read-history authority.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.world_session import (
    ParticipantType,
    SessionParticipant,
    WorldSession,
)

WorldSessionBindingFailure = Literal[
    "invalid_identity",
    "missing",
    "inactive",
    "user_not_participant",
    "ai_not_participant",
]


class WorldSessionBindingError(ValueError):
    """Raised when a world session is unavailable to one user/AI pair."""

    public_message = "World session is not available for this user and AI instance."

    def __init__(self, reason: WorldSessionBindingFailure):
        self.reason = reason
        super().__init__(self.public_message)


def _coerce_uuid(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise WorldSessionBindingError("invalid_identity") from exc


async def _has_participant(
    db: AsyncSession,
    *,
    session_id: UUID,
    participant_id: UUID,
    participant_type: ParticipantType,
) -> bool:
    result = await db.execute(
        select(SessionParticipant.id)
        .where(
            SessionParticipant.session_id == session_id,
            SessionParticipant.participant_id == participant_id,
            SessionParticipant.participant_type == participant_type,
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def require_world_session_binding(
    db: AsyncSession,
    *,
    world_session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
) -> WorldSession:
    """Prove active user and AI membership before a world-history operation."""

    session = await require_world_session_user_binding(
        db,
        world_session_id=world_session_id,
        user_id=user_id,
    )
    session_uuid = _coerce_uuid(world_session_id)
    ai_uuid = _coerce_uuid(ai_instance_id)

    if not await _has_participant(
        db,
        session_id=session_uuid,
        participant_id=ai_uuid,
        participant_type=ParticipantType.AI,
    ):
        raise WorldSessionBindingError("ai_not_participant")

    return session


async def require_world_session_user_binding(
    db: AsyncSession,
    *,
    world_session_id: UUID,
    user_id: UUID,
) -> WorldSession:
    """Prove active owner-or-USER-participant access without PUBLIC fail-open."""

    session_uuid = _coerce_uuid(world_session_id)
    user_uuid = _coerce_uuid(user_id)

    result = await db.execute(select(WorldSession).where(WorldSession.session_id == session_uuid))
    session = result.scalar_one_or_none()
    if session is None:
        raise WorldSessionBindingError("missing")
    if not bool(session.is_active):
        raise WorldSessionBindingError("inactive")

    if session.owner_id != user_uuid and not await _has_participant(
        db,
        session_id=session_uuid,
        participant_id=user_uuid,
        participant_type=ParticipantType.USER,
    ):
        raise WorldSessionBindingError("user_not_participant")

    return session


__all__ = [
    "WorldSessionBindingError",
    "require_world_session_binding",
    "require_world_session_user_binding",
]
