"""Connector management API router."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.connectors import (
    ConnectorCreateRequest,
    ConnectorCreateResponse,
    ConnectorDetail,
    ConnectorListResponse,
    ConnectorSummary,
    ConnectorToolsResponse,
    ConnectorToolSummary,
    ConnectorUpdateRequest,
)
from kait_os_main.services.connector_handlers import connector_registry
from kait_os_main.services.connector_handlers.base import NoConnectorToolsDiscoveredError
from kait_os_main.services.system.authn import get_current_user

router = APIRouter(prefix="/connectors")
logger = logging.getLogger(__name__)


_POST_COMMIT_PROJECTION_TIMEOUT_SECONDS = 2.0
_T = TypeVar("_T")


async def _await_post_commit_projection(awaitable: Awaitable[_T]) -> _T:
    """Bound best-effort work so a committed mutation can return its receipt."""
    return await asyncio.wait_for(awaitable, timeout=_POST_COMMIT_PROJECTION_TIMEOUT_SECONDS)


def _to_summary(items: list[dict[str, Any]]) -> ConnectorListResponse:
    """Helper that coerces raw connector dicts into schema objects."""
    return ConnectorListResponse(connectors=[ConnectorSummary.model_validate(item) for item in items])


def _extract_missing_mcp_credentials(error_message: str) -> list[str]:
    marker = "Missing required MCP credentials:"
    if marker not in error_message:
        return []
    tail = error_message.split(marker, 1)[1]
    values = [item.strip() for item in tail.split(",")]
    return [item for item in values if item]


def _extract_tool_raw_descriptor(tool: dict[str, Any]) -> dict[str, Any] | None:
    raw = tool.get("raw")
    if not isinstance(raw, dict) or not raw:
        return None
    descriptor = {key: value for key, value in raw.items() if key != "raw"}
    return descriptor or None


def _to_tool_summary(tool: Any) -> ConnectorToolSummary:
    if isinstance(tool, dict):
        name_value = tool.get("name")
        description_value = tool.get("description")
        input_schema_value = tool.get("inputSchema")

        canonical_tool_name = tool.get("toolName") or tool.get("canonicalName") or tool.get("utcpName")

        return ConnectorToolSummary(
            name=str(name_value) if name_value is not None else None,
            toolName=str(canonical_tool_name) if canonical_tool_name is not None else None,
            canonicalName=str(canonical_tool_name) if canonical_tool_name is not None else None,
            utcpName=str(canonical_tool_name) if canonical_tool_name is not None else None,
            description=str(description_value) if description_value is not None else None,
            registered=bool(tool.get("registered", False)),
            input_schema=input_schema_value if isinstance(input_schema_value, dict) else None,
            connector_id=str(tool.get("connector_id")) if tool.get("connector_id") is not None else None,
            connector_type=str(tool.get("connector_type")) if tool.get("connector_type") is not None else None,
            definition_id=str(tool.get("definition_id")) if tool.get("definition_id") is not None else None,
            connector_instance_id=(
                str(tool.get("connector_instance_id")) if tool.get("connector_instance_id") is not None else None
            ),
            definition_hash=str(tool.get("definition_hash")) if tool.get("definition_hash") is not None else None,
            sync_status=str(tool.get("sync_status")) if tool.get("sync_status") is not None else None,
            connector_display_name=(
                str(tool.get("connector_display_name"))
                if tool.get("connector_display_name") is not None
                else None
            ),
            raw=_extract_tool_raw_descriptor(tool),
        )

    if isinstance(tool, (str, int, float, bool)) or tool is None:
        raw_value: Any = tool
    elif isinstance(tool, list):
        raw_value = tool
    else:
        raw_value = str(tool)

    return ConnectorToolSummary(
        name=str(tool) if tool is not None else None,
        description=None,
        registered=False,
        input_schema=None,
        raw={"value": raw_value},
    )


async def _emit_connector_sync_event(
    *,
    user_id: str,
    connector_id: str,
    action: str,
    data: dict[str, Any] | None = None,
) -> None:
    """Emit connector realtime sync event to global state channel."""
    channel = get_global_channel()
    if not channel:
        return

    try:
        emitter = StateEmitter(user_id=user_id, global_channel=channel)
        await emitter.emit_connector_event(
            action=action,
            connector_id=connector_id,
            data=data,
        )
    except Exception as exc:
        logger.debug(
            "[ConnectorsRouter] failed to emit connector sync event (error_type=%s)",
            type(exc).__name__,
        )


@router.get("/available", response_model=ConnectorListResponse)
async def list_available_connectors_endpoint(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorListResponse:
    """List available connectors."""
    available = connector_registry.list_available()
    from kait_os_main.services.tools.local_mcp_approval import project_local_connector
    for entry in available:
        if entry.get('connector_type') == 'mcp':
            await project_local_connector(entry, db, current_user.user_id, entry['id'])
    return _to_summary(available)


@router.get("/active", response_model=ConnectorListResponse)
async def list_active_connectors_endpoint(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorListResponse:
    """List active connectors for the current user."""
    connectors = await connector_registry.list_active(db, current_user.user_id)
    return _to_summary(connectors)


@router.get("", response_model=ConnectorListResponse)
async def list_connectors(
    state: str = Query(
        "available",
        pattern="^(available|active|all)$",
        description="Connector state filter",
    ),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorListResponse:
    """List connectors based on the requested state."""

    state = state.lower()
    if state == "active":
        connectors = await connector_registry.list_active(db, current_user.user_id)
        return _to_summary(connectors)

    available = connector_registry.list_available()
    from kait_os_main.services.tools.local_mcp_approval import project_local_connector
    for entry in available:
        if entry.get('connector_type') == 'mcp':
            await project_local_connector(entry, db, current_user.user_id, entry['id'])

    if state == "all":
        active = await connector_registry.list_active(db, current_user.user_id)
        active_map = {entry["id"]: entry for entry in active}
        merged: list[dict[str, Any]] = []
        seen = set()
        for entry in available:
            connector_id = entry["id"]
            if connector_id in active_map:
                active_entry = active_map[connector_id]
                merged_entry = {**entry, **active_entry}
                merged.append(merged_entry)
            else:
                merged.append(entry)
            seen.add(connector_id)
        for connector_id, entry in active_map.items():
            if connector_id not in seen:
                merged.append(entry)
        return _to_summary(merged)

    return _to_summary(available)


@router.get("/{connector_id}", response_model=ConnectorDetail)
async def get_connector_detail(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorDetail:
    """Return details for a connector (manifest or user-defined)."""
    handler = connector_registry.get_handler(connector_id)

    # 사용자 정의 커넥터 처리
    if connector_registry.is_user_defined(connector_id):
        if handler:
            custom = await handler.get_custom_connector(db, current_user.user_id, connector_id)
            if custom:
                return ConnectorDetail.model_validate(custom)
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    # manifest 커넥터
    try:
        config = connector_registry.get_config(connector_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if handler:
        detail = await handler.get_detail(db, current_user.user_id, connector_id, config)
        return ConnectorDetail.model_validate(detail)

    raise HTTPException(status_code=400, detail="No handler for connector type")


@router.post("", response_model=ConnectorCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_custom_connector(
    payload: ConnectorCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorCreateResponse:
    """Create a connector; server-local code stays pending until explicit consent."""
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
    if payload.transport == "stdio" and get_active_capability_profile().name == "server":
        from kait_os_main.routers.dependencies import require_admin
        from kait_os_main.routers.tools.local_mcp_approvals import LocalMCPDraft, create_draft
        await require_admin(current_user)
        from kait_os_main.services.tools.local_mcp_approval import get_local_mcp_approval_service
        runtime_enabled = (await get_local_mcp_approval_service().runtime_policy(current_user.user_id))['enabled']
        if payload.auth_type != "none" or (payload.env and not runtime_enabled):
            raise HTTPException(409, "Configure local credentials through canonical environment settings; installation consent is required")
        draft = await create_draft(LocalMCPDraft(display_name=payload.display_name.strip(), server_config={
            "transport": "stdio", "command": payload.command, "args": payload.args or [],
            "inherit_env": False, "isolate_working_directory": True,
            "env": payload.env or {},
        }), current_user, db)
        connector_registry.increment_epoch()
        await _emit_connector_sync_event(user_id=str(current_user.user_id), connector_id=draft["connector_id"],
                                         action="updated", data={"source":"create_connector", "status":"pending"})
        return ConnectorCreateResponse(**draft, definition_id=draft["connector_id"],
            display_name=payload.display_name.strip(), created_tools=[], updated_tools=[])
    # MCP 핸들러 사용
    handler = connector_registry.get_handler_by_type("mcp")
    if not handler:
        raise HTTPException(status_code=500, detail="MCP handler not available")

    try:
        result = await handler.create_connector(
            db=db,
            user_id=current_user.user_id,
            display_name=payload.display_name.strip(),
            description=payload.description.strip() if payload.description else None,
            icon_url=payload.icon_url.strip() if payload.icon_url else None,
            transport=payload.transport,
            command=payload.command,
            args=payload.args,
            env=payload.env,
            mcp_server_url=payload.mcp_server_url,
            auth_type=payload.auth_type,
            auth_token=payload.auth_token,
        )

        await db.commit()
        connector_registry.increment_epoch()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create connector"
        ) from exc

    connector_ref = str(result.get("connector_id") or result.get("id") or payload.display_name)
    await _emit_connector_sync_event(
        user_id=str(current_user.user_id),
        connector_id=connector_ref,
        action="connected",
        data={"source": "create_connector"},
    )
    return ConnectorCreateResponse(**result)


@router.patch("/{connector_id}", response_model=dict[str, Any])
async def update_custom_connector(
    connector_id: str,
    payload: ConnectorUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Update metadata for a user-defined connector."""

    if not any([payload.display_name, payload.description, payload.icon_url]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="수정할 필드를 지정하세요")

    handler = connector_registry.get_handler(connector_id)
    if not handler:
        raise HTTPException(status_code=400, detail="No handler for this connector type")

    try:
        result = await handler.update_metadata(
            db,
            current_user.user_id,
            connector_id,
            display_name=payload.display_name.strip() if payload.display_name else None,
            description=payload.description.strip() if payload.description else None,
            icon_url=payload.icon_url.strip() if payload.icon_url else None,
        )
        await db.commit()
        await _emit_connector_sync_event(
            user_id=str(current_user.user_id),
            connector_id=connector_id,
            action="updated",
            data={"source": "update_connector"},
        )
        return result
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/{connector_id}", status_code=status.HTTP_200_OK)
async def disconnect_connector(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Disconnect a connector (remove tokens and tools)."""
    from kait_os_main.routers.connectors.connector_auth import connector_oauth_disconnect_barrier
    from kait_os_main.crud.user import crud_user_connector
    from kait_os_main.services.gmail import GmailWatchServiceError, get_gmail_watch_service

    try:
        async with connector_oauth_disconnect_barrier(current_user.user_id, connector_id):
            if connector_id == "gmail":
                gmail_connector = await crud_user_connector.get_connector(
                    db,
                    current_user.user_id,
                    connector_id,
                )
                if gmail_connector is not None:
                    try:
                        await get_gmail_watch_service().disable_watch(
                            user_id=current_user.user_id,
                            connector_instance_id=gmail_connector.connector_instance_id,
                            local_cleanup_confirmed=False,
                        )
                    except GmailWatchServiceError as exc:
                        await db.rollback()
                        raise HTTPException(
                            status_code=exc.status_code,
                            detail=exc.public_detail(),
                        ) from exc
            await connector_registry.disconnect(
                db=db,
                user_id=current_user.user_id,
                connector_id=connector_id,
            )
            await db.commit()
        try:
            await _await_post_commit_projection(
                _emit_connector_sync_event(
                    user_id=str(current_user.user_id),
                    connector_id=connector_id,
                    action="disconnected",
                    data={"source": "disconnect_connector"},
                )
            )
        except Exception as exc:
            logger.warning(
                "Connector disconnected, but realtime projection failed (error_type=%s)",
                type(exc).__name__,
            )
    except RuntimeError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "error": "connector_runtime_close_failed",
                "message": str(exc).strip() or "Connector runtime close failed",
            },
        ) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return {"status": "disconnected"}


@router.get("/{connector_id}/tools", response_model=ConnectorToolsResponse, response_model_exclude_none=True)
async def list_connector_tools(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorToolsResponse:
    """List tools available from a connector."""
    handler = connector_registry.get_handler(connector_id)
    if not handler:
        raise HTTPException(status_code=400, detail="No handler for this connector type")

    # config 가져오기 (사용자 정의는 빈 dict)
    if connector_registry.is_user_defined(connector_id):
        config = {}
    else:
        try:
            config = connector_registry.get_config(connector_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        tools = await handler.discover_tools(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            config=config,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        message = str(exc).strip() or "Connector runtime error"
        missing_keys = _extract_missing_mcp_credentials(message)
        if missing_keys:
            raise HTTPException(
                status_code=status.HTTP_428_PRECONDITION_REQUIRED,
                detail={
                    "error": "missing_mcp_credentials",
                    "message": message,
                    "required_env_keys": missing_keys,
                },
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "error": "connector_runtime_error",
                "message": message,
            },
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch connector tools"
        ) from exc

    formatted = [_to_tool_summary(tool) for tool in tools]

    return ConnectorToolsResponse(connector_id=connector_id, tools=formatted)


@router.post("/{connector_id}/tools/register", response_model=dict[str, Any])
async def register_connector_tool(
    connector_id: str,
    payload: dict[str, str],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Register a single tool from a connector."""
    tool_name = payload.get("tool_name")
    if not tool_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="tool_name is required")

    handler = connector_registry.get_handler(connector_id)
    if not handler:
        raise HTTPException(status_code=400, detail="No handler for this connector type")

    # config 가져오기
    if connector_registry.is_user_defined(connector_id):
        config = {}
    else:
        try:
            config = connector_registry.get_config(connector_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        result = await handler.register_single_tool(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            tool_name=tool_name,
            config=config,
        )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # Registration is committed; publication is a best-effort projection hint.
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(current_user.user_id),
                connector_id=connector_id,
                action="updated",
                data={"source": "register_connector_tool", "tool_name": tool_name},
            )
        )
    except Exception as exc:
        logger.warning(
            "Connector tool committed but refresh event failed: connector=%s tool=%s error_type=%s",
            connector_id,
            tool_name,
            type(exc).__name__,
        )
    return result


@router.delete("/{connector_id}/tools/{tool_name}", response_model=dict[str, Any])
async def delete_connector_tool(
    connector_id: str,
    tool_name: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Remove a registered tool from a connector."""
    handler = connector_registry.get_handler(connector_id)
    if not handler:
        raise HTTPException(status_code=400, detail="No handler for this connector type")

    try:
        result = await handler.remove_tool(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            tool_name=tool_name,
        )
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # Removal is committed; publication is a best-effort projection hint.
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(current_user.user_id),
                connector_id=connector_id,
                action="updated",
                data={"source": "delete_connector_tool", "tool_name": tool_name},
            )
        )
    except Exception as exc:
        logger.warning(
            "Connector tool removal committed but refresh event failed: connector=%s tool=%s error_type=%s",
            connector_id,
            tool_name,
            type(exc).__name__,
        )
    return result


# ==================== MCP 도구 일괄 등록/제거 (Phase 2) ====================


@router.post("/{connector_id}/tools/register-all", response_model=dict[str, Any])
@router.post("/{connector_id}/mcp/register", response_model=dict[str, Any])
async def register_all_mcp_tools(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    커넥터의 모든 도구를 사용자에게 등록 (일괄 등록).

    경로 호환성:
    - `/connectors/{connector_id}/tools/register-all` : generic alias
    - `/connectors/{connector_id}/mcp/register` : legacy compatibility path

    전제조건: 커넥터가 연결 상태여야 함.
    """
    from kait_os_main.services.tools.local_mcp_approval import (
        get_local_mcp_approval_service, resolve_local_connector_config,
    )
    local_config = await resolve_local_connector_config(db, current_user.user_id, connector_id)
    if local_config is not None:
        try:
            await get_local_mcp_approval_service().authorize(current_user.user_id, connector_id, local_config)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    elif not await connector_registry.is_connected(db, current_user.user_id, connector_id):
        raise HTTPException(status_code=status.HTTP_412_PRECONDITION_FAILED,
                            detail="커넥터가 연결되지 않았습니다. 먼저 인증을 완료하세요.")

    handler = connector_registry.get_handler(connector_id)
    if not handler:
        raise HTTPException(status_code=400, detail="지원하지 않는 커넥터 타입입니다.")

    # config 가져오기
    if connector_registry.is_user_defined(connector_id):
        config = await handler._extract_user_defined_connector_config(db, current_user.user_id, connector_id)
    else:
        try:
            config = connector_registry.get_config(connector_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if local_config is not None and config.get('auth_type', 'none') != 'none':
        if not await connector_registry.is_connected(db, current_user.user_id, connector_id):
            raise HTTPException(412, 'Complete connector account authentication before registration')

    try:
        # 모든 도구 등록
        await handler.register_tools(db, current_user.user_id, connector_id, config)
        if local_config is not None:
            from kait_os_main.crud.user.crud_user_connector import get_connector, create_connector
            instance = await get_connector(db, current_user.user_id, connector_id)
            if instance is None:
                instance = await create_connector(db, current_user.user_id, connector_id, 'mcp', config.get('display_name', connector_id))
            instance.status = "connected"
            instance.status_message = "MCP discovery and tool registration succeeded; task execution verified separately"
        await db.commit()
    except NoConnectorToolsDiscoveredError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="등록할 도구를 찾지 못했습니다. 커넥터 상세 화면에서 도구 목록을 확인하세요.",
        ) from exc
    except Exception as exc:
        await db.rollback()
        logger.warning(
            "Connector tool registration failed before commit: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="connector 도구 등록에 실패했습니다.",
        ) from exc

    # Mutation은 이미 commit됐다. realtime 알림과 receipt count rediscovery는
    # best-effort projection/enrichment이며 등록 성공을 재분류하지 않는다.
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(current_user.user_id),
                connector_id=connector_id,
                action="updated",
                data={"source": "register_all_mcp_tools"},
            )
        )
    except Exception as exc:
        logger.warning(
            "Connector tools committed but refresh event failed: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )

    registered_count: int | None = None
    warning: str | None = None
    try:
        tools = await _await_post_commit_projection(
            handler.discover_tools(db, current_user.user_id, connector_id, config)
        )
        registered_count = len([t for t in tools if t.get("registered")])
    except Exception as exc:
        warning = "등록 후 도구 수를 다시 확인하지 못했습니다. 다음 새로고침에서 재시도합니다."
        logger.warning(
            "Connector tools committed but post-registration discovery failed: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )

    message = (
        f"{registered_count}개의 connector 도구가 등록되었습니다."
        if registered_count is not None
        else "connector 도구가 등록되었습니다. 도구 수 확인은 다음 새로고침에서 재시도합니다."
    )
    result: dict[str, Any] = {
        "status": "registered",
        "connector_id": connector_id,
        "tool_count": registered_count,
        "message": message,
    }
    if warning:
        result["warning"] = warning
    return result


@router.delete("/{connector_id}/mcp/tools", response_model=dict[str, Any])
async def remove_all_mcp_tools(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    커넥터의 모든 MCP 도구 제거 (연결은 유지)

    OAuth 연결은 유지하면서 등록된 도구만 삭제합니다.
    완전한 연결 해제는 DELETE /{connector_id} 엔드포인트를 사용하세요.
    """
    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.services.connector_handlers.tool_reconcile import (
        SYNC_CONFLICT,
        classify_removal_target,
        get_definition_hash,
    )

    user_tools = await crud_user_tools.get_user_tools(db, user_id=current_user.user_id, connector_id=connector_id)

    removable: list[Any] = []
    conflicts: list[dict[str, Any]] = []
    for tool in user_tools:
        metadata = (tool.definition or {}).get("metadata", {})
        ownership = classify_removal_target(
            existing=tool,
            connector_id=connector_id,
            connector_type="mcp",
            original_tool_name=metadata.get("original_tool_name") if isinstance(metadata, dict) else None,
        )
        if ownership == SYNC_CONFLICT:
            conflicts.append(
                {
                    "tool_id": str(tool.tool_id),
                    "tool_name": tool.name,
                    "definition_hash": get_definition_hash(tool.definition),
                }
            )
        else:
            removable.append(tool)

    if conflicts:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Some tools failed connector provenance ownership validation; nothing was removed.",
                "connector_id": connector_id,
                "conflicts": conflicts,
            },
        )

    removed = []
    for tool in removable:
        await crud_user_tools.delete_user_tool(db, current_user.user_id, tool.tool_id)
        removed.append(tool.name)

    await db.commit()

    # Removal is committed; publication is a best-effort projection hint.
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(current_user.user_id),
                connector_id=connector_id,
                action="updated",
                data={"source": "remove_all_mcp_tools", "removed_count": len(removed)},
            )
        )
    except Exception as exc:
        logger.warning(
            "Connector tools removal committed but refresh event failed: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )

    return {
        "status": "removed",
        "connector_id": connector_id,
        "removed_tools": removed,
        "removed_count": len(removed),
        "message": f"{len(removed)}개의 MCP 도구가 제거되었습니다." if removed else "제거할 도구가 없습니다.",
    }


# ==================== 환경변수 저장 (Phase 3) ====================


@router.post("/{connector_id}/save-to-env", response_model=dict[str, Any])
async def save_token_to_env_var(
    connector_id: str,
    payload: dict[str, str],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    커넥터의 액세스 토큰을 사용자 환경변수로 저장

    용도: 커스텀 도구에서 ${env.GOOGLE_DRIVE_TOKEN} 형태로 사용

    Body:
        env_var_name: 저장할 환경변수 이름 (예: "GOOGLE_DRIVE_TOKEN")
    """
    from kait_os_main.core.security.encryption import SecretEncryption
    from kait_os_main.crud.user import crud_user_executor_config

    env_var_name = payload.get("env_var_name")
    if not env_var_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="env_var_name is required")

    # 환경변수명 유효성 검사
    if not env_var_name.replace("_", "").isalnum():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="환경변수 이름은 영문자, 숫자, 밑줄만 사용할 수 있습니다."
        )

    # 런타임 토큰 조회 (AK/SK JWT처럼 저장 없이 생성되는 커넥터도 지원)
    access_token = await connector_registry.get_runtime_access_token(
        db=db,
        user_id=current_user.user_id,
        connector_id=connector_id,
    )
    if not access_token:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="액세스 토큰을 찾을 수 없습니다.")

    # 환경변수로 저장 (SecretEncryption 사용 - user_env_service와 동일한 방식)
    executor_config = await crud_user_executor_config.get_or_create_user_config(db, current_user.user_id)

    # 기존 secrets 복호화
    user_id_str = str(current_user.user_id)
    secrets = {}
    if executor_config.encrypted_secrets:
        try:
            secrets = SecretEncryption.decrypt_secrets(user_id_str, executor_config.encrypted_secrets)
        except Exception as exc:
            logger.error(
                "Stored runtime credentials could not be decrypted; save-to-env aborted "
                "(connector_id=%s user=%s)",
                connector_id,
                user_id_str[:8],
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Stored runtime credentials could not be decrypted; existing credentials were not modified.",
            ) from exc
        if not isinstance(secrets, dict):
            logger.error(
                "Stored runtime credentials have an invalid payload type; save-to-env aborted "
                "(connector_id=%s user=%s)",
                connector_id,
                user_id_str[:8],
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Stored runtime credentials have an invalid format; existing credentials were not modified.",
            )

    # 평문으로 저장 (SecretEncryption이 전체 dict를 암호화)
    secrets[env_var_name] = access_token
    executor_config.encrypted_secrets = SecretEncryption.encrypt_secrets(user_id_str, secrets)

    await db.commit()
    await _emit_connector_sync_event(
        user_id=str(current_user.user_id),
        connector_id=connector_id,
        action="updated",
        data={"source": "save_token_to_env", "env_var_name": env_var_name},
    )

    return {
        "status": "saved",
        "env_var_name": env_var_name,
        "connector_id": connector_id,
        "usage_hint": f"${{env.{env_var_name}}}",
        "message": f"토큰이 '{env_var_name}' 환경변수로 저장되었습니다.",
    }
