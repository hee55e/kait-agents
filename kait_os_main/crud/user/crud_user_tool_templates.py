# 파일명: crud/user/crud_user_tool_templates.py
# 사용자 도구 세트 템플릿 CRUD

from __future__ import annotations

import asyncio
from uuid import UUID

from sqlalchemy import and_, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.state_emitter import emit_to_global_channel
from kait_os_main.db_models.user_tool_templates import UserToolTemplate
from kait_os_main.schemas.user_tool_templates import UserToolTemplateCreate, UserToolTemplateUpdate
from kait_os_main.utils.logger import get_logger

logger = get_logger("crud.user_tool_templates")


_TEMPLATE_EVENT_TYPE_MAP: dict[str, EventType] = {
    "created": EventType.TOOL_TEMPLATE_CREATED,
    "updated": EventType.TOOL_TEMPLATE_UPDATED,
    "deleted": EventType.TOOL_TEMPLATE_DELETED,
}
_PENDING_TEMPLATE_EVENTS_KEY = "_pending_user_tool_template_lifecycle_events"


async def _emit_user_tool_template_lifecycle_event(
    *,
    action: str,
    user_id: UUID | str,
    template_id: UUID | str | None,
    template_name: str,
    category: str | None = None,
    description: str | None = None,
) -> None:
    event_type = _TEMPLATE_EVENT_TYPE_MAP.get(action)
    if event_type is None:
        return

    payload: dict[str, object] = {
        "action": action,
        "template_name": template_name,
    }
    if template_id is not None:
        payload["template_id"] = str(template_id)
        payload["resource_id"] = str(template_id)
    if category:
        payload["category"] = category
    if description:
        payload["description"] = description

    try:
        await emit_to_global_channel(str(user_id), event_type, payload)
    except Exception as exc:
        logger.debug(
            "Failed to emit user tool template lifecycle event action=%s template=%s user=%s: %s",
            action,
            template_name,
            user_id,
            exc,
        )


def _queue_user_tool_template_lifecycle_event(
    *,
    db: AsyncSession,
    action: str,
    user_id: UUID,
    template_id: UUID | str | None,
    template_name: str,
    category: str | None = None,
    description: str | None = None,
) -> None:
    sync_session = getattr(db, "sync_session", None)
    session_info = sync_session.info if sync_session is not None else db.info
    queue = session_info.setdefault(_PENDING_TEMPLATE_EVENTS_KEY, [])
    queue.append(
        {
            "action": action,
            "user_id": user_id,
            "template_id": template_id,
            "template_name": template_name,
            "category": category,
            "description": description,
        }
    )


async def _flush_pending_user_tool_template_lifecycle_events(pending_events: list[dict[str, object]]) -> None:
    for item in pending_events:
        await _emit_user_tool_template_lifecycle_event(
            action=str(item.get("action", "")),
            user_id=item.get("user_id"),
            template_id=item.get("template_id"),
            template_name=str(item.get("template_name", "")),
            category=item.get("category") if isinstance(item.get("category"), str) else None,
            description=item.get("description") if isinstance(item.get("description"), str) else None,
        )


@event.listens_for(Session, "after_commit")
def _emit_pending_user_tool_template_events_after_commit(session: Session) -> None:
    pending_events = session.info.pop(_PENDING_TEMPLATE_EVENTS_KEY, None)
    if not pending_events:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("No running loop while flushing pending user tool template events after commit")
        return

    loop.create_task(_flush_pending_user_tool_template_lifecycle_events(list(pending_events)))


@event.listens_for(Session, "after_rollback")
def _clear_pending_user_tool_template_events_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_TEMPLATE_EVENTS_KEY, None)


def _dedupe_tool_names(tool_names: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()

    for item in tool_names:
        name = str(item or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        normalized.append(name)

    return normalized


async def create_user_tool_template(
    db: AsyncSession,
    user_id: UUID,
    template_data: UserToolTemplateCreate,
) -> UserToolTemplate:
    payload = template_data.model_dump()
    payload["tool_names"] = _dedupe_tool_names(payload.get("tool_names") or [])

    template = UserToolTemplate(
        user_id=user_id,
        name=payload["name"],
        category=payload.get("category") or "general",
        description=payload.get("description"),
        tool_names=payload["tool_names"],
        is_active=True,
    )

    db.add(template)
    try:
        await db.flush()
        await db.refresh(template)
        _queue_user_tool_template_lifecycle_event(
            db=db,
            action="created",
            user_id=user_id,
            template_id=template.template_id,
            template_name=template.name,
            category=template.category,
            description=template.description,
        )
        return template
    except IntegrityError as exc:
        if "uq_user_tool_templates_user_name" in str(exc):
            raise ValueError(f"Template with name '{template_data.name}' already exists")
        raise


async def list_user_tool_templates(
    db: AsyncSession,
    user_id: UUID,
    category: str | None = None,
    is_active: bool = True,
) -> list[UserToolTemplate]:
    query = select(UserToolTemplate).where(
        and_(
            UserToolTemplate.user_id == user_id,
            UserToolTemplate.is_active == is_active,
        )
    )

    if category:
        query = query.where(UserToolTemplate.category == category)

    query = query.order_by(UserToolTemplate.updated_at.desc())
    result = await db.execute(query)
    return list(result.scalars().all())


async def get_user_tool_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
) -> UserToolTemplate | None:
    query = select(UserToolTemplate).where(
        and_(
            UserToolTemplate.user_id == user_id,
            UserToolTemplate.template_id == template_id,
        )
    )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def update_user_tool_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
    template_update: UserToolTemplateUpdate,
) -> UserToolTemplate | None:
    template = await get_user_tool_template(db=db, user_id=user_id, template_id=template_id)
    if not template:
        return None

    update_data = template_update.model_dump(exclude_unset=True)
    if "tool_names" in update_data and update_data["tool_names"] is not None:
        update_data["tool_names"] = _dedupe_tool_names(update_data["tool_names"])

    for field, value in update_data.items():
        setattr(template, field, value)

    try:
        await db.flush()
        await db.refresh(template)
        _queue_user_tool_template_lifecycle_event(
            db=db,
            action="updated",
            user_id=user_id,
            template_id=template.template_id,
            template_name=template.name,
            category=template.category,
            description=template.description,
        )
        return template
    except IntegrityError as exc:
        if "uq_user_tool_templates_user_name" in str(exc):
            raise ValueError(f"Template with name '{template.name}' already exists")
        raise


async def delete_user_tool_template(
    db: AsyncSession,
    user_id: UUID,
    template_id: UUID,
) -> bool:
    template = await get_user_tool_template(db=db, user_id=user_id, template_id=template_id)
    if not template:
        return False

    deleted_template_name = str(template.name)
    deleted_template_id = template.template_id
    deleted_template_category = template.category
    deleted_template_description = template.description

    await db.delete(template)
    await db.flush()
    _queue_user_tool_template_lifecycle_event(
        db=db,
        action="deleted",
        user_id=user_id,
        template_id=deleted_template_id,
        template_name=deleted_template_name,
        category=deleted_template_category,
        description=deleted_template_description,
    )
    return True
