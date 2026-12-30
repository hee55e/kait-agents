"""Durable per-session harness thread identity.

An external harness keeps a conversation inside its own thread. This module
remembers which thread belongs to a (session, processor) pair so a later KAIT
execution in the same session continues that thread instead of starting a new
one.

The stored id is a locator, never authority: every read and write is scoped to
the authenticated owner, AI instance and processor, so a foreign principal
cannot reach another session's thread. Storage is best-effort metadata — a read
or write failure degrades to "no stored thread" and never fails the run.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

logger = logging.getLogger(__name__)

# One bounded DB phase for the thread lookup/write, separate from credentials.
THREAD_PHASE = "processor.harness.thread"


def _uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except Exception:
        return None


def harness_thread_identity(context: dict[str, Any]) -> dict[str, UUID] | None:
    """The (session, processor, owner, AI) scope a stored thread belongs to."""
    processor = context.get("processor")
    processor_id = _uuid(getattr(processor, "processor_id", None))
    session_id = _uuid(context.get("session_id"))
    ai_instance_id = _uuid(context.get("ai_instance_id"))
    user_id = _uuid(getattr(context.get("user"), "user_id", None))
    if not all((processor_id, session_id, ai_instance_id, user_id)):
        return None
    return {
        "processor_id": processor_id,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "user_id": user_id,
    }


async def _load(db: Any, identity: dict[str, UUID]) -> str | None:
    from kait_os_main.db_models.chat_session_harness_thread import ChatSessionHarnessThread

    result = await db.execute(
        select(ChatSessionHarnessThread.thread_id).where(
            ChatSessionHarnessThread.session_id == identity["session_id"],
            ChatSessionHarnessThread.processor_id == identity["processor_id"],
            ChatSessionHarnessThread.user_id == identity["user_id"],
            ChatSessionHarnessThread.ai_instance_id == identity["ai_instance_id"],
        )
    )
    value = result.scalar_one_or_none()
    return str(value) if value else None


async def _save(db: Any, identity: dict[str, UUID], thread_id: str) -> None:
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    from kait_os_main.db_models.chat_session_harness_thread import ChatSessionHarnessThread as Row

    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    now = datetime.now(UTC)
    stmt = insert(Row).values(**identity, thread_id=thread_id, created_at=now, updated_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Row.session_id, Row.processor_id],
        set_={"thread_id": thread_id, "updated_at": now},
    )
    await db.execute(stmt)


async def load_harness_thread(context: dict[str, Any]) -> str | None:
    """The thread id stored for this session and processor, if any."""
    identity = harness_thread_identity(context)
    if identity is None:
        return None
    try:
        unit_of_work = context.get("unit_of_work")
        if unit_of_work is not None:
            async with unit_of_work.open(THREAD_PHASE) as db:
                return await _load(db, identity)
        db = context.get("db")
        if db is not None:
            return await _load(db, identity)
    except Exception:
        logger.warning(
            "[HarnessThread] Could not read the stored thread id; starting a new thread.", exc_info=True
        )
    return None


async def save_harness_thread(context: dict[str, Any], thread_id: str) -> bool:
    """Remember the thread this session runs in. Returns whether it was stored."""
    identity = harness_thread_identity(context)
    value = str(thread_id or "").strip()
    if identity is None or not value:
        return False
    try:
        unit_of_work = context.get("unit_of_work")
        if unit_of_work is not None:
            async with unit_of_work.open(THREAD_PHASE) as db:
                await _save(db, identity, value)
                await db.commit()
            return True
        db = context.get("db")
        if db is not None:
            await _save(db, identity, value)
            await db.commit()
            return True
    except Exception:
        logger.warning("[HarnessThread] Could not store the thread id; the session will start a new thread next time.", exc_info=True)
    return False


__all__ = ["THREAD_PHASE", "harness_thread_identity", "load_harness_thread", "save_harness_thread"]
