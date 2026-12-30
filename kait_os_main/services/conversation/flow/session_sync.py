from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.events import EventType
from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session
from kait_os_main.utils.text_coercion import coerce_optional_text

from .planning_projection import build_session_planning_projection


async def build_session_sync_payload(
    db: AsyncSession,
    session_id: UUID,
    *,
    source: str | None = None,
    delivery_status: str | None = None,
    execution_status: str | None = None,
    ai_instance_id: UUID | str | None = None,
) -> dict | None:
    """세션 동기화 페이로드 생성."""
    session_meta = await crud_chat_session.get_session(db, session_id)
    session_stats = await crud_chat_memory.get_session_summary(db, session_id)
    if not session_meta and not session_stats:
        return None

    payload: dict[str, Any] = {
        "session_id": str(session_id),
        "name": session_meta.name if session_meta else None,
        "message_count": session_stats.message_count if session_stats else 0,
        "updated_at": session_meta.updated_at.isoformat() if session_meta and session_meta.updated_at else None,
        "is_pinned": bool(getattr(session_meta, "is_pinned", False)) if session_meta else False,
    }

    normalized_source = coerce_optional_text(source)
    if normalized_source:
        payload["source"] = normalized_source

    normalized_delivery_status = coerce_optional_text(delivery_status)
    if normalized_delivery_status:
        payload["delivery_status"] = normalized_delivery_status

    normalized_execution_status = coerce_optional_text(execution_status)
    if normalized_execution_status:
        payload["execution_status"] = normalized_execution_status

    normalized_ai_instance_id = coerce_optional_text(ai_instance_id)
    durable_ai_instance_id = coerce_optional_text(
        getattr(session_meta, "ai_instance_id", None) if session_meta else None
    )
    resolved_ai_instance_id = normalized_ai_instance_id or durable_ai_instance_id
    if resolved_ai_instance_id:
        payload["ai_instance_id"] = resolved_ai_instance_id

    try:
        planning_projection = await build_session_planning_projection(
            db,
            session_meta.user_id if session_meta else "",
            session_id,
            ai_instance_id=resolved_ai_instance_id,
            source=normalized_source or "session_sync",
        )
        payload["planning_projection"] = planning_projection
    except Exception:
        # Session sync must remain best-effort; route-level fetch can still hydrate planning state.
        payload["planning_projection_error"] = "unavailable"

    return payload


async def publish_session_sync_event(
    db: AsyncSession,
    user_id: UUID,
    session_id: UUID,
    logger,
    *,
    source: str | None = None,
    delivery_status: str | None = None,
    execution_status: str | None = None,
    ai_instance_id: UUID | str | None = None,
) -> None:
    """세션 상태를 전역 state channel로 브로드캐스트."""
    try:
        from kait_os_main.services.events.state_event_channel import get_state_event_channel

        payload = await build_session_sync_payload(
            db,
            session_id,
            source=source,
            delivery_status=delivery_status,
            execution_status=execution_status,
            ai_instance_id=ai_instance_id,
        )
        if payload:
            event = {"event": EventType.SESSION_UPDATED.value, "data": payload}
        else:
            event = {"event": EventType.SESSION_DELETED.value, "data": {"session_id": str(session_id)}}

        await get_state_event_channel().publish(str(user_id), event)
    except Exception as exc:
        logger.debug("[ConversationSessionSync] Failed to publish session sync event: %s", exc)
