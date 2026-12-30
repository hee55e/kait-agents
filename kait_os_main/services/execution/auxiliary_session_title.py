"""Conditional write for an auxiliary-generated personal-session title.

The generator is detached from the turn that scheduled it, so its result can
arrive after the Owner turned auxiliary intelligence off, switched the task's
model, renamed the session, or replaced the opening message.  Nothing here
trusts the scheduling-time snapshot: eligibility is re-proved immediately before
the model call (in ``auxiliary_intelligence``) and the write itself is a single
compare-and-set statement, so a stale result is discarded instead of overwriting
a decision that was made after the excerpt was sent.

Two separate authorities decide that, and neither is a Python-side read:

- the settings row says which model may still write this title.  ``ChatSession``
  carries no title revision, so the model id recorded at scheduling time is
  compared against the freshly *locked* settings row; a mismatch means the
  decision that produced this title no longer exists.
- the session row says whether the name and opening message are still the ones
  the title describes.  Those predicates live inside the ``UPDATE`` itself, so a
  rename committed between the eligibility check and the write loses nothing —
  the statement simply matches no row.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import func, select, update

from kait_os_main.core.execution.executor_config_access import get_executor_custom_settings
from kait_os_main.crud.user.crud_user_executor_config import get_user_config_for_update
from kait_os_main.db_models import database
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.schemas.user_executor_config import resolve_auxiliary_model_id

logger = logging.getLogger(__name__)

_TASK_ID = "session_title"
_MAX_TITLE_CHARS = 160
_USER_SENDER = "user"


def _title_write_predicates(
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID,
    message_id: UUID,
    expected_name: str,
) -> tuple:
    """Every condition that must still hold for this title to describe this session.

    Shared by the pre-call eligibility read and the write, so the two can never
    disagree about what "still applicable" means.  The opening-message test is
    expressed in SQL rather than as a separate read: the target message must
    exist in this session for this user and AI, be a user message, and carry the
    lowest ``message_order`` among this session's user messages (an assistant row
    ordered ahead of it must not disable the title permanently).
    """

    earliest_order = (
        select(func.min(ChatMessage.message_order))
        .where(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
            ChatMessage.ai_instance_id == ai_instance_id,
            ChatMessage.sender_type == _USER_SENDER,
        )
        .scalar_subquery()
    )
    source_is_opening = (
        select(ChatMessage.message_id)
        .where(
            ChatMessage.message_id == message_id,
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == user_id,
            ChatMessage.ai_instance_id == ai_instance_id,
            ChatMessage.sender_type == _USER_SENDER,
            ChatMessage.message_order == earliest_order,
        )
        .exists()
    )
    return (
        ChatSession.session_id == session_id,
        ChatSession.user_id == user_id,
        ChatSession.ai_instance_id == ai_instance_id,
        ChatSession.name == expected_name,
        source_is_opening,
    )


async def eligible_title_source(
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID,
    message_id: UUID,
    expected_name: str,
) -> bool:
    """Re-prove, right before the model call, that the excerpt is still relevant."""

    try:
        async with database.AsyncSessionLocal(purpose="auxiliary.session_title_eligible") as db:
            result = await db.execute(
                select(ChatSession.session_id).where(
                    *_title_write_predicates(
                        user_id=user_id,
                        ai_instance_id=ai_instance_id,
                        session_id=session_id,
                        message_id=message_id,
                        expected_name=expected_name,
                    )
                )
            )
            return result.scalar_one_or_none() is not None
    except Exception as exc:
        logger.debug("[Auxiliary] session_title eligibility check failed (%s)", type(exc).__name__)
        return False


async def _publish_title_change(
    *,
    user_id: UUID,
    session_id: UUID,
    ai_instance_id: UUID,
) -> None:
    """Best-effort UI notification; the rename is already durable."""

    try:
        from kait_os_main.services.conversation.flow.session_sync import publish_session_sync_event

        async with database.AsyncSessionLocal(purpose="auxiliary.session_title_sync") as db:
            await publish_session_sync_event(
                db,
                user_id,
                session_id,
                logger,
                source="auxiliary_session_title",
                ai_instance_id=ai_instance_id,
            )
    except Exception as exc:
        logger.debug("[Auxiliary] session_title sync skipped (%s)", type(exc).__name__)


async def apply_generated_title(
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    session_id: UUID,
    message_id: UUID,
    expected_name: str,
    title: str,
    model_id: str,
) -> bool:
    """Apply one generated title, or discard it. True only when the write committed.

    ``model_id`` is the model the excerpt was actually sent to.  The settings row
    is locked first and re-resolved, so a result produced before the Owner turned
    this task off or switched its model is dropped without touching the session.
    The rename itself is one conditional ``UPDATE`` whose predicates cover the
    owner, AI instance, expected name and opening message, so a concurrent rename
    cannot be overwritten even though it is not serialized by this transaction.
    """

    if not isinstance(model_id, str) or not model_id:
        return False
    normalized = " ".join(str(title or "").split())
    if not normalized or len(normalized) > _MAX_TITLE_CHARS:
        return False

    try:
        async with database.AsyncSessionLocal(purpose="auxiliary.session_title_apply") as db:
            # The lock is the whole point: it serializes this CAS against the
            # settings mutation that would make the result stale.
            config = await get_user_config_for_update(db, user_id)
            if resolve_auxiliary_model_id(get_executor_custom_settings(config), _TASK_ID) != model_id:
                await db.rollback()
                logger.debug("[Auxiliary] session_title discarded: auxiliary routing changed")
                return False

            result = await db.execute(
                update(ChatSession)
                .where(
                    *_title_write_predicates(
                        user_id=user_id,
                        ai_instance_id=ai_instance_id,
                        session_id=session_id,
                        message_id=message_id,
                        expected_name=expected_name,
                    )
                )
                .values(name=normalized)
            )
            if result.rowcount != 1:
                await db.rollback()
                logger.debug("[Auxiliary] session_title discarded: session state moved on")
                return False
            await db.commit()
    except Exception as exc:
        logger.warning("[Auxiliary] session_title not applied (%s)", type(exc).__name__)
        return False

    await _publish_title_change(user_id=user_id, session_id=session_id, ai_instance_id=ai_instance_id)
    return True


__all__ = ["apply_generated_title", "eligible_title_source"]
