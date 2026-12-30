"""Session persistence boundary for external messenger bridge."""

from __future__ import annotations

from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.utils.datetime_utils import get_utc_now

MESSENGER_SESSION_ID_CONTRACT_VERSION = "kait.messenger.session.v1"
MESSENGER_SESSION_ID_NAMESPACE = UUID("3529a6b2-281f-59d8-b148-4142550b47c1")


def build_deterministic_messenger_session_id(
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    connector_instance_id: UUID,
    session_key: str,
) -> UUID:
    """Return the versioned stable identity for one automatic Messenger session."""

    normalized_session_key = str(session_key or "").strip()
    if not normalized_session_key:
        raise ValueError("Messenger session_key must not be empty")
    seed = ":".join(
        (
            MESSENGER_SESSION_ID_CONTRACT_VERSION,
            str(user_id),
            str(ai_instance_id),
            str(connector_instance_id),
            normalized_session_key,
        )
    )
    return uuid5(MESSENGER_SESSION_ID_NAMESPACE, seed)


def _require_session_owner(
    session: ChatSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    expected_name: str | None = None,
) -> ChatSession:
    if session.user_id != user_id or session.ai_instance_id != ai_instance_id:
        raise ValueError("Messenger session owner or AI binding mismatch")
    if expected_name is not None and session.name != expected_name:
        raise ValueError("Deterministic Messenger session identity collision")
    return session


async def resolve_messenger_session_no_commit(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    connector_instance_id: UUID,
    session_key: str,
    candidate_session_id: UUID | None = None,
) -> ChatSession:
    """Resolve or materialize a Messenger session without committing.

    The caller owns the surrounding transaction and must acquire the appropriate
    session-continuation scope lock before automatic materialization.
    """

    normalized_session_key = str(session_key or "").strip()
    if not normalized_session_key:
        raise ValueError("Messenger session_key must not be empty")
    session_name = f"messenger:{normalized_session_key}"

    if candidate_session_id is not None:
        result = await db.execute(
            select(ChatSession).where(ChatSession.session_id == candidate_session_id)
        )
        candidate = result.scalar_one_or_none()
        if candidate is None:
            raise ValueError("Configured Messenger session does not exist")
        return _require_session_owner(
            candidate,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

    result = await db.execute(
        select(ChatSession).where(
            ChatSession.user_id == user_id,
            ChatSession.ai_instance_id == ai_instance_id,
            ChatSession.name == session_name,
        )
    )
    existing_named = result.scalar_one_or_none()
    if existing_named is not None:
        return _require_session_owner(
            existing_named,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

    deterministic_session_id = build_deterministic_messenger_session_id(
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        connector_instance_id=connector_instance_id,
        session_key=normalized_session_key,
    )
    result = await db.execute(
        select(ChatSession).where(ChatSession.session_id == deterministic_session_id)
    )
    existing_deterministic = result.scalar_one_or_none()
    if existing_deterministic is not None:
        return _require_session_owner(
            existing_deterministic,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            expected_name=session_name,
        )

    now = get_utc_now()
    session = ChatSession(
        session_id=deterministic_session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        name=session_name,
        created_at=now,
        updated_at=now,
    )
    db.add(session)
    await db.flush()
    return session


async def get_or_create_messenger_session(
    db: AsyncSession,
    user_id: UUID,
    ai_instance_id: UUID,
    session_key: str,
) -> UUID:
    """
    메신저용 세션 조회 또는 생성.

    Legacy attached-processing helper. Durable ingress must use
    ``resolve_messenger_session_no_commit`` under a caller-owned transaction.
    """
    session_name = f"messenger:{session_key}"
    stmt = select(ChatSession).where(
        ChatSession.user_id == user_id,
        ChatSession.ai_instance_id == ai_instance_id,
        ChatSession.name == session_name,
    )
    result = await db.execute(stmt)
    existing_session = result.scalar_one_or_none()

    if existing_session:
        return existing_session.session_id

    new_session_id = uuid4()
    new_session = ChatSession(
        session_id=new_session_id,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        name=session_name,
        created_at=get_utc_now(),
        updated_at=get_utc_now(),
    )
    db.add(new_session)
    await db.commit()
    return new_session_id


__all__ = [
    "MESSENGER_SESSION_ID_CONTRACT_VERSION",
    "build_deterministic_messenger_session_id",
    "get_or_create_messenger_session",
    "resolve_messenger_session_no_commit",
]
