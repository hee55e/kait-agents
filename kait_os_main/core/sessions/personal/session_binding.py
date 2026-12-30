"""Personal-session identity admission.

The caller-selected ``session_id`` is only a locator.  Reusing it is allowed
after the durable user/AI binding has been proved; possession of the UUID is
never authority.  A UUID without a ``chat_sessions`` row is considered fresh
only when no authoritative message or execution-journal residue already uses
it.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

PersonalSessionBindingFailure = Literal[
    "missing",
    "owner_mismatch",
    "ai_instance_mismatch",
    "orphan_message_history",
    "orphan_execution_journal",
]


class PersonalSessionBindingError(ValueError):
    """Raised when a personal session cannot be admitted for a user/AI pair."""

    public_message = "Session is not available for this user and AI instance."

    def __init__(self, reason: PersonalSessionBindingFailure):
        self.reason = reason
        super().__init__(self.public_message)


async def _has_row_for_session(
    db: AsyncSession,
    identity_column: InstrumentedAttribute[Any],
    session_column: InstrumentedAttribute[Any],
    *,
    session_id: UUID,
) -> bool:
    result = await db.execute(select(identity_column).where(session_column == session_id).limit(1))
    return result.scalar_one_or_none() is not None


async def require_personal_session_binding(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID | None = None,
    allow_create: bool = False,
) -> ChatSession | None:
    """Prove an existing binding or admit a genuinely unused UUID for creation.

    ``allow_create`` is intentionally strict.  ``chat_messages`` and the
    append-only execution journal can outlive a missing metadata row, so either
    form of durable residue makes the UUID unavailable instead of allowing old
    history to be injected into a new principal's model context.
    """
    result = await db.execute(select(ChatSession).where(ChatSession.session_id == session_id))
    session = result.scalar_one_or_none()

    if session is not None:
        if session.user_id != user_id:
            raise PersonalSessionBindingError("owner_mismatch")
        if ai_instance_id is not None and session.ai_instance_id != ai_instance_id:
            raise PersonalSessionBindingError("ai_instance_mismatch")
        return session

    if not allow_create:
        raise PersonalSessionBindingError("missing")
    if ai_instance_id is None:
        raise ValueError("ai_instance_id is required when admitting a new personal session")

    if await _has_row_for_session(
        db,
        ChatMessage.message_id,
        ChatMessage.session_id,
        session_id=session_id,
    ):
        raise PersonalSessionBindingError("orphan_message_history")
    if await _has_row_for_session(
        db,
        ExecutionEventJournal.journal_id,
        ExecutionEventJournal.session_id,
        session_id=session_id,
    ):
        raise PersonalSessionBindingError("orphan_execution_journal")

    return None


__all__ = [
    "PersonalSessionBindingError",
    "require_personal_session_binding",
]
