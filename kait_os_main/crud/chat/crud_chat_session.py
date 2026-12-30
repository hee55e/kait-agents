from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.core.sessions.personal.session_binding import require_personal_session_binding
from kait_os_main.db_models.chat_session import ChatSession


async def get_session(db: AsyncSession, session_id: UUID) -> ChatSession | None:
    res = await db.execute(select(ChatSession).where(ChatSession.session_id == session_id))
    return res.scalar_one_or_none()


async def upsert_session(
    db: AsyncSession,
    session_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID,
    name: str | None = None,
    summary: str | None = None,
    *,
    overwrite_name: bool = False,
    overwrite_summary: bool = False,
    is_pinned: bool | None = None,
    overwrite_is_pinned: bool = False,
) -> ChatSession:
    sess = await require_personal_session_binding(
        db,
        session_id=session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        allow_create=True,
    )
    if sess is None:
        now = datetime.now(UTC)
        sess = ChatSession(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            name=name,
            summary=summary,
            created_at=now,
            updated_at=now,
        )
        db.add(sess)
    else:
        if name is not None and (overwrite_name or not sess.name):
            sess.name = name
        if summary is not None and (overwrite_summary or not sess.summary):
            sess.summary = summary
        if is_pinned is not None and overwrite_is_pinned:
            if bool(is_pinned) != bool(sess.is_pinned):
                sess.pinned_at = datetime.now(UTC) if is_pinned else None
            sess.is_pinned = bool(is_pinned)
        sess.updated_at = datetime.now(UTC)
    await db.flush()
    await db.refresh(sess)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return sess
