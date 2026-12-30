# 파일명: crud/crud_user_tools.py
# 사용자 도구 CRUD 작업

import asyncio
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    validate_tool_output_type,
)
from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.secret_classifier import KeyClass, classify_key, is_placeholder_only, scan_value
from kait_os_main.core.common.state_emitter import emit_to_global_channel
from kait_os_main.db_models.user_tools import UserTool
from kait_os_main.schemas.jsonb_validation import validate_utcp_tool
from kait_os_main.schemas.user_tools import UserToolCreate, UserToolUpdate
from kait_os_main.utils.logger import get_logger

logger = get_logger("crud.user_tools")

_CREDENTIAL_HEADER_CLASSES = frozenset({KeyClass.SECRET, KeyClass.OPAQUE_SENSITIVE_MAP})


_TOOL_EVENT_TYPE_MAP: dict[str, EventType] = {
    "created": EventType.TOOL_CREATED,
    "updated": EventType.TOOL_UPDATED,
    "deleted": EventType.TOOL_DELETED,
}
_PENDING_TOOL_EVENTS_KEY = "_pending_user_tool_lifecycle_events"
_PENDING_TOOL_CACHE_INVALIDATIONS_KEY = "_pending_user_tool_catalog_cache_invalidations"


async def _emit_user_tool_lifecycle_event(
    *,
    action: str,
    user_id: UUID | str,
    tool_name: str,
    tool_id: UUID | str | None,
    category: str | None = None,
    description: str | None = None,
) -> None:
    event_type = _TOOL_EVENT_TYPE_MAP.get(action)
    if event_type is None:
        return

    payload: dict[str, Any] = {
        "action": action,
        "tool_name": tool_name,
    }
    if tool_id is not None:
        payload["tool_id"] = str(tool_id)
    if category:
        payload["category"] = category
    if description:
        payload["description"] = description

    try:
        await emit_to_global_channel(str(user_id), event_type, payload)
    except Exception as exc:
        logger.debug(
            "Failed to emit user tool lifecycle event action=%s tool=%s user=%s: %s",
            action,
            tool_name,
            user_id,
            exc,
        )


def _queue_user_tool_catalog_cache_invalidation(*, db: AsyncSession, user_id: UUID) -> None:
    sync_session = getattr(db, "sync_session", None)
    session_info = sync_session.info if sync_session is not None else db.info
    pending = session_info.setdefault(_PENDING_TOOL_CACHE_INVALIDATIONS_KEY, set())
    pending.add(str(user_id))


def _queue_user_tool_lifecycle_event(
    *,
    db: AsyncSession,
    action: str,
    user_id: UUID,
    tool_name: str,
    tool_id: UUID | str | None,
    category: str | None = None,
    description: str | None = None,
) -> None:
    sync_session = getattr(db, "sync_session", None)
    session_info = sync_session.info if sync_session is not None else db.info
    queue = session_info.setdefault(_PENDING_TOOL_EVENTS_KEY, [])
    queue.append(
        {
            "action": action,
            "user_id": user_id,
            "tool_name": tool_name,
            "tool_id": tool_id,
            "category": category,
            "description": description,
        }
    )
    _queue_user_tool_catalog_cache_invalidation(db=db, user_id=user_id)


async def _flush_pending_user_tool_lifecycle_events(pending_events: list[dict[str, Any]]) -> None:
    for item in pending_events:
        await _emit_user_tool_lifecycle_event(
            action=str(item.get("action", "")),
            user_id=item.get("user_id"),
            tool_name=str(item.get("tool_name", "")),
            tool_id=item.get("tool_id"),
            category=item.get("category"),
            description=item.get("description"),
        )


@event.listens_for(Session, "after_commit")
def _emit_pending_user_tool_events_after_commit(session: Session) -> None:
    pending_invalidations = session.info.pop(_PENDING_TOOL_CACHE_INVALIDATIONS_KEY, None)
    if pending_invalidations:
        from kait_os_main.tools.user_tool_catalog_cache import invalidate_user_tool_catalog_cache

        for user_id in sorted(str(item) for item in pending_invalidations if item):
            invalidate_user_tool_catalog_cache(user_id)

    pending_events = session.info.pop(_PENDING_TOOL_EVENTS_KEY, None)
    if not pending_events:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("No running loop while flushing pending user tool events after commit")
        return

    loop.create_task(_flush_pending_user_tool_lifecycle_events(list(pending_events)))


@event.listens_for(Session, "after_rollback")
def _clear_pending_user_tool_events_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_TOOL_EVENTS_KEY, None)
    session.info.pop(_PENDING_TOOL_CACHE_INVALIDATIONS_KEY, None)


async def create_user_tool(db: AsyncSession, user_id: UUID, tool_data: UserToolCreate) -> UserTool:
    """사용자 도구 생성

    Note: CRUD 레이어는 flush만 수행합니다.
    호출자(router/service)가 commit을 처리해야 합니다.

    Raises:
        ValueError: 동일한 이름의 도구가 이미 존재하거나 UTCP 스키마 검증 실패 시
        IntegrityError: 데이터베이스 제약 조건 위반
    """
    # 도구 정의에서 API 키 제거 (안전장치)
    definition = tool_data.definition.copy() if tool_data.definition else {}
    _remove_sensitive_data(definition)

    # UTCP 스키마 검증
    try:
        validated_definition = validate_utcp_tool(definition)
        definition = validated_definition.model_dump(exclude_unset=True)
        logger.debug(f"Validated UTCP tool definition for '{tool_data.name}'")
    except ValidationError as e:
        logger.error(f"UTCP tool validation failed for '{tool_data.name}': {e}")
        raise ValueError(f"Invalid UTCP tool definition: {e}")

    metadata = definition.setdefault("metadata", {}) if isinstance(definition, dict) else {}
    if not isinstance(metadata, dict):
        metadata = {}
        definition["metadata"] = metadata
    output_type_was_explicit = "output_type" in tool_data.model_fields_set
    resolved_output_type = (
        tool_data.output_type
        if output_type_was_explicit
        else metadata.get("output_type") or DEFAULT_TOOL_OUTPUT_TYPE
    )
    resolved_output_type = validate_tool_output_type(
        resolved_output_type,
        allow_unknown=False,
        fallback=DEFAULT_TOOL_OUTPUT_TYPE,
    )
    metadata["output_type"] = resolved_output_type
    _refresh_connector_provenance(definition)

    tool = UserTool(
        user_id=user_id,
        name=tool_data.name,
        display_name=tool_data.display_name or tool_data.name,
        description=tool_data.description,
        category=tool_data.category or "custom",
        definition=definition,
        tags=tool_data.tags or [],
        output_type=resolved_output_type,
        slot_config=tool_data.slot_config.model_dump() if tool_data.slot_config else None,
    )

    db.add(tool)

    try:
        await db.flush()
        await db.refresh(tool)
        logger.info(f"Created user tool: {tool.name} for user {user_id}")
        _queue_user_tool_lifecycle_event(
            db=db,
            action="created",
            user_id=user_id,
            tool_name=tool.name,
            tool_id=tool.tool_id,
            category=tool.category,
            description=tool.description,
        )
        return tool
    except IntegrityError as e:
        if "uq_user_tools_user_name" in str(e):
            raise ValueError(f"Tool with name '{tool_data.name}' already exists")
        raise


def _refresh_connector_provenance(definition: dict[str, Any]) -> None:
    """Re-hash connector provenance after CRUD-owned definition normalization."""
    if not isinstance(definition, dict):
        return
    metadata = definition.get("metadata")
    if not isinstance(metadata, dict):
        return
    provenance = metadata.get("connector_provenance")
    if not isinstance(provenance, dict):
        return

    connector_id = provenance.get("definition_id")
    connector_type = provenance.get("connector_type")
    original_tool_name = provenance.get("original_tool_name")
    if not all(isinstance(value, str) and value.strip() for value in (connector_id, connector_type, original_tool_name)):
        return

    from kait_os_main.services.connector_handlers.tool_reconcile import attach_connector_provenance

    attach_connector_provenance(
        definition,
        connector_id=connector_id.strip(),
        connector_type=connector_type.strip(),
        original_tool_name=original_tool_name.strip(),
    )


def _coerce_user_tool_is_active(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)

    normalized = str(value).strip().lower()
    if normalized in {"true", "t", "1", "yes", "y", "on"}:
        return True
    if normalized in {"false", "f", "0", "no", "n", "off", "", "none", "null"}:
        return False
    return bool(normalized)


async def get_user_tools(
    db: AsyncSession,
    user_id: UUID,
    category: str | None = None,
    is_active: bool | None = True,
    connector_id: str | None = None,
) -> list[UserTool]:
    """사용자의 도구 목록 조회 (JSONB GIN 인덱스 최적화)

    Note: legacy/드리프트 환경에서는 user_tools.is_active 컬럼이 VARCHAR로 남아 있을 수 있다.
    읽기 경로는 SQL boolean 비교 대신 파이썬 정규화 필터를 사용해 동일한 의미를 유지한다.
    """
    query = select(UserTool).where(UserTool.user_id == user_id)

    if category:
        query = query.where(UserTool.category == category)

    dialect_name = ""
    try:
        bind = db.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    except Exception:
        dialect_name = ""

    # ✅ OPTIMIZED: PostgreSQL JSONB @> operator (uses GIN index)
    # NOTE: SQLite cannot compile JSONB casts. For client-local, fall back to Python filtering.
    use_postgres_jsonb = bool(connector_id) and dialect_name.lower() == "postgresql"
    if use_postgres_jsonb:
        from sqlalchemy import cast
        from sqlalchemy.dialects.postgresql import JSONB

        filter_value = {"metadata": {"connector_id": connector_id}}
        query = query.where(UserTool.definition.op("@>")(cast(filter_value, JSONB)))
        logger.debug(f"Using GIN index for connector_id={connector_id} filter")

    query = query.order_by(UserTool.created_at.desc())

    result = await db.execute(query)
    tools = result.scalars().all()

    if connector_id and not use_postgres_jsonb:
        tools = [
            tool
            for tool in tools
            if isinstance(getattr(tool, "definition", None), dict)
            and (tool.definition.get("metadata") or {}).get("connector_id") == connector_id
        ]

    if is_active is not None:
        desired_active = bool(is_active)
        tools = [
            tool
            for tool in tools
            if _coerce_user_tool_is_active(getattr(tool, "is_active", None)) is desired_active
        ]

    logger.debug(
        f"Found {len(tools)} tools for user {user_id}" + (f" with connector_id={connector_id}" if connector_id else "")
    )

    return tools


async def get_user_tool(db: AsyncSession, user_id: UUID, tool_id: UUID) -> UserTool | None:
    """특정 도구 조회"""
    query = select(UserTool).where(and_(UserTool.tool_id == tool_id, UserTool.user_id == user_id))

    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_user_tool_by_name(db: AsyncSession, user_id: UUID, tool_name: str) -> UserTool | None:
    """이름으로 도구 조회"""
    query = select(UserTool).where(and_(UserTool.user_id == user_id, UserTool.name == tool_name))

    result = await db.execute(query)
    return result.scalar_one_or_none()


async def update_user_tool(
    db: AsyncSession, user_id: UUID, tool_id: UUID, tool_update: UserToolUpdate
) -> UserTool | None:
    """도구 수정

    Note: CRUD 레이어는 flush만 수행합니다.
    호출자(router/service)가 commit을 처리해야 합니다.

    Raises:
        ValueError: 동일한 이름의 도구가 이미 존재하거나 UTCP 스키마 검증 실패 시
        IntegrityError: 데이터베이스 제약 조건 위반
    """
    tool = await get_user_tool(db, user_id, tool_id)
    if not tool:
        return None

    # 업데이트할 필드만 처리
    update_data = tool_update.model_dump(exclude_unset=True)

    # definition이 업데이트되면 민감한 데이터 제거 및 검증
    if "definition" in update_data:
        _remove_sensitive_data(update_data["definition"])

        # UTCP 스키마 검증
        try:
            validated_definition = validate_utcp_tool(update_data["definition"])
            update_data["definition"] = validated_definition.model_dump(exclude_unset=True)
            logger.debug(f"Validated UTCP tool definition for '{tool.name}'")
        except ValidationError as e:
            logger.error(f"UTCP tool validation failed for '{tool.name}': {e}")
            raise ValueError(f"Invalid UTCP tool definition: {e}")

        definition_metadata = update_data["definition"].setdefault("metadata", {})
        if not isinstance(definition_metadata, dict):
            definition_metadata = {}
            update_data["definition"]["metadata"] = definition_metadata
        resolved_output_type = validate_tool_output_type(
            update_data.get("output_type")
            or definition_metadata.get("output_type")
            or tool.output_type
            or DEFAULT_TOOL_OUTPUT_TYPE,
            allow_unknown=False,
            fallback=DEFAULT_TOOL_OUTPUT_TYPE,
        )
        definition_metadata["output_type"] = resolved_output_type
        _refresh_connector_provenance(update_data["definition"])
        update_data["output_type"] = resolved_output_type

    elif "output_type" in update_data:
        resolved_output_type = validate_tool_output_type(
            update_data.get("output_type"),
            allow_unknown=False,
            fallback=DEFAULT_TOOL_OUTPUT_TYPE,
        )
        definition = dict(tool.definition or {})
        definition_metadata = definition.setdefault("metadata", {})
        if not isinstance(definition_metadata, dict):
            definition_metadata = {}
            definition["metadata"] = definition_metadata
        definition_metadata["output_type"] = resolved_output_type
        _refresh_connector_provenance(definition)
        update_data["definition"] = definition
        update_data["output_type"] = resolved_output_type

    for field, value in update_data.items():
        # Handle Pydantic models for JSONB fields
        if field == "slot_config" and hasattr(value, "model_dump"):
            value = value.model_dump()
        setattr(tool, field, value)

    try:
        await db.flush()
        await db.refresh(tool)
        logger.info(f"Updated tool {tool_id} for user {user_id}")
        _queue_user_tool_lifecycle_event(
            db=db,
            action="updated",
            user_id=user_id,
            tool_name=tool.name,
            tool_id=tool.tool_id,
            category=tool.category,
            description=tool.description,
        )
        return tool
    except IntegrityError as e:
        if "uq_user_tools_user_name" in str(e):
            raise ValueError(f"Tool with name '{tool.name}' already exists for this user")
        raise


async def delete_user_tool(db: AsyncSession, user_id: UUID, tool_id: UUID) -> bool:
    """도구 삭제

    Note: CRUD 레이어는 flush만 수행합니다.
    호출자(router/service)가 commit을 처리해야 합니다.
    """
    tool = await get_user_tool(db, user_id, tool_id)
    if not tool:
        return False

    deleted_tool_name = str(tool.name)
    deleted_tool_id = tool.tool_id
    deleted_tool_category = tool.category
    deleted_tool_description = tool.description
    await db.delete(tool)
    await db.flush()

    removed_from_processors = await _remove_tool_binding_from_processors(db, user_id, deleted_tool_name)
    if removed_from_processors:
        logger.info(
            "Removed deleted tool '%s' from %s processor binding(s) for user %s",
            deleted_tool_name,
            removed_from_processors,
            user_id,
        )

    logger.info(f"Deleted tool {tool_id} for user {user_id}")
    _queue_user_tool_lifecycle_event(
        db=db,
        action="deleted",
        user_id=user_id,
        tool_name=deleted_tool_name,
        tool_id=deleted_tool_id,
        category=deleted_tool_category,
        description=deleted_tool_description,
    )
    return True


async def get_active_user_tools_as_utcp(db: AsyncSession, user_id: UUID) -> dict:
    """활성화된 사용자 도구를 UTCP 매뉴얼 형식으로 가져오기"""
    tools = await get_user_tools(db, user_id, is_active=True)

    utcp_manuals = {}
    for tool in tools:
        manual = tool.to_utcp_manual()
        # 원본 이름으로만 등록 (user. 접두사 없이)
        utcp_manuals[tool.name] = manual

    return utcp_manuals


def _remove_sensitive_data(definition: dict) -> None:
    """
    도구 정의에서 민감한 데이터 제거 (in-place)
    API 키, 토큰 등은 저장하지 않음
    """
    if not definition:
        return

    def _scrub_header_map(headers: Any) -> None:
        if not isinstance(headers, dict):
            return
        for key, value in headers.items():
            if not isinstance(value, str) or is_placeholder_only(value) is not None:
                continue
            # core.common.secret_classifier owns the decision: a credential header
            # name (Authorization, X-API-Key, Cookie, *-Token, X-Auth ...) or a
            # credential-shaped value (Bearer credentials, provider key prefixes).
            if classify_key(str(key)) in _CREDENTIAL_HEADER_CLASSES or scan_value(value):
                var_name = str(key).upper().replace("-", "_")
                headers[key] = f"${{{var_name}}}"
                logger.warning("Replaced sensitive value in header '%s' with variable", key)

    provider = definition.get("tool_provider")
    if not isinstance(provider, dict):
        return

    _scrub_header_map(provider.get("headers"))

    provider_config = provider.get("config")
    if isinstance(provider_config, dict):
        mcp_servers = provider_config.get("mcpServers")
        if isinstance(mcp_servers, dict):
            for server_config in mcp_servers.values():
                if isinstance(server_config, dict):
                    _scrub_header_map(server_config.get("headers"))

    url = provider.get("url_template")
    if url and "api_key=" in url and "${" not in url:
        import re

        provider["url_template"] = re.sub(r"api_key=[^&]+", "api_key=${API_KEY}", url)
        logger.warning("Replaced API key in URL with variable")


async def _remove_tool_binding_from_processors(db: AsyncSession, user_id: UUID, tool_name: str) -> int:
    """사용자 도구 삭제 시 Processor.allowed_tools의 dangling 참조를 함께 제거."""
    if not tool_name:
        return 0

    from sqlalchemy import select

    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    result = await db.execute(select(ProcessorUnit).where(ProcessorUnit.user_id == user_id))
    processors = result.scalars().all()

    changed = 0
    for processor in processors:
        allowed_tools = list(getattr(processor, "allowed_tools", []) or [])
        if not allowed_tools or tool_name not in allowed_tools:
            continue

        processor.allowed_tools = [name for name in allowed_tools if name != tool_name]
        changed += 1

    if changed:
        await db.flush()
    return changed
