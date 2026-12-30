# 파일명: routers/mcp_tools.py
"""
MCP 도구 관리 API 엔드포인트
프론트엔드가 MCP 서버를 쉽게 연결하고 테스트할 수 있게 지원
"""

import json
import logging
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.mcp_tools import (
    MCPAppBridgeRequest,
    MCPAppBridgeResponse,
    MCPAppStateDeleteResponse,
    MCPAppStateGetResponse,
    MCPAppStateRequest,
    MCPAppStateSetRequest,
    MCPAppStateSetResponse,
    MCPTestRequest,
)
from kait_os_main.services.connector_handlers.tool_reconcile import (
    SYNC_CONFLICT,
    SYNC_UNCHANGED,
    attach_connector_provenance,
    classify_existing_tool,
    classify_removal_target,
    get_definition_hash,
    validate_connector_provenance,
)
from kait_os_main.services.system.authn import get_current_active_user, get_current_user
from kait_os_main.utils.json_utils import clone_json_value

# UserMCPHandler를 통해 MCP 도구 관리

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tools/mcp")
from kait_os_main.routers.tools.local_mcp_approvals import router as local_approval_router
router.include_router(local_approval_router)


# ========================================
# DEPRECATED: mcp_servers_storage 제거됨
# 모든 MCP 서버 정보는 user_tools 테이블에 저장됩니다.
# 도구의 metadata.connector_id로 서버 식별
# ========================================


def _default_mcp_object_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "required": []}


def _default_mcp_output_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {"result": {"description": "Structured result payload from MCP tool"}}}


def _normalize_mcp_schema(schema: Any, *, fallback: dict[str, Any]) -> dict[str, Any]:
    if isinstance(schema, dict):
        return cast(dict[str, Any], clone_json_value(schema))
    return cast(dict[str, Any], clone_json_value(fallback))


def _build_synced_mcp_definition(
    *,
    existing_definition: dict[str, Any],
    discovered_tool: dict[str, Any],
    server_id: str,
    server_config: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    definition = cast(dict[str, Any], clone_json_value(existing_definition or {}))
    normalized_server_config = normalize_mcp_server_config(server_config)

    provider = definition.setdefault("tool_provider", {})
    provider["provider_type"] = "mcp"
    config_dict = provider.setdefault("config", {})
    config_dict["mcpServers"] = {server_id: clone_json_value(normalized_server_config)}

    discovered_tool_name = discovered_tool.get("name")
    if isinstance(discovered_tool_name, str) and discovered_tool_name.strip():
        config_dict["target_tool_name"] = discovered_tool_name

    discovered_description = discovered_tool.get("description")
    normalized_description = None
    if isinstance(discovered_description, str):
        normalized_description = discovered_description.strip() or None
    if normalized_description is not None:
        definition["description"] = normalized_description

    definition["inputs"] = _normalize_mcp_schema(
        discovered_tool.get("inputSchema"),
        fallback=_default_mcp_object_schema(),
    )

    output_schema = discovered_tool.get("outputSchema")
    raw_descriptor = discovered_tool.get("raw")
    if not isinstance(output_schema, dict) and isinstance(raw_descriptor, dict):
        output_schema = raw_descriptor.get("outputSchema")
    definition["outputs"] = _normalize_mcp_schema(
        output_schema,
        fallback=_default_mcp_output_schema(),
    )

    metadata = definition.setdefault("metadata", {})
    metadata["connector_id"] = server_id
    metadata.pop("server_config", None)
    if isinstance(discovered_tool_name, str) and discovered_tool_name.strip():
        metadata["original_tool_name"] = discovered_tool_name
    if isinstance(raw_descriptor, dict):
        metadata["mcp_descriptor"] = clone_json_value(raw_descriptor)

    if isinstance(discovered_tool_name, str) and discovered_tool_name.strip():
        attach_connector_provenance(
            definition,
            connector_id=server_id,
            connector_type="mcp",
            original_tool_name=discovered_tool_name,
        )

    return definition, normalized_description


def _normalize_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_string_map(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None

    normalized: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        normalized_key = _normalize_text(raw_key)
        normalized_value = _normalize_text(raw_value)
        if normalized_key and normalized_value is not None:
            normalized[normalized_key] = normalized_value

    return normalized or None


def _normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [item for item in (_normalize_text(entry) for entry in value) if item]
    if isinstance(value, str):
        return [item for item in value.split() if item]
    return []


def _normalize_add_server_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = cast(dict[str, Any], clone_json_value(payload))
    nested_config = normalized.get("config")
    if not isinstance(nested_config, dict):
        return normalized

    for key in (
        "transport",
        "command",
        "args",
        "url",
        "mcp_server_url",
        "description",
        "env",
        "auth_type",
        "auth_token",
        "icon_url",
        "headers",
        "query_params",
    ):
        if normalized.get(key) is None and nested_config.get(key) is not None:
            normalized[key] = clone_json_value(nested_config.get(key))

    if normalized.get("url") is None and nested_config.get("mcp_server_url") is not None:
        normalized["url"] = nested_config.get("mcp_server_url")

    nested_transport = _normalize_text(nested_config.get("transport"))
    current_transport = _normalize_text(normalized.get("transport"))
    has_remote_config = _normalize_text(normalized.get("url")) or _normalize_text(normalized.get("mcp_server_url"))
    has_stdio_command = _normalize_text(normalized.get("command"))
    if nested_transport and (
        current_transport is None or (current_transport.lower() == "stdio" and not has_stdio_command and has_remote_config)
    ):
        normalized["transport"] = nested_transport

    return normalized


def _infer_remote_mcp_transport(url: str) -> str:
    parsed_url = urlparse(url)
    query_params = parse_qs(parsed_url.query)
    if "api_key" in query_params and "profile" in query_params:
        return "sse"
    return "http"


def _resolve_add_server_transport(server_config: dict[str, Any]) -> str:
    command = _normalize_text(server_config.get("command"))
    url = _normalize_text(server_config.get("url")) or _normalize_text(server_config.get("mcp_server_url"))
    transport = _normalize_text(server_config.get("transport"))

    if transport:
        normalized_transport = transport.lower()
        if normalized_transport == "stdio":
            if not command and url:
                return _infer_remote_mcp_transport(url)
            return "stdio"
        if normalized_transport in {"http", "sse"}:
            return normalized_transport
        raise ValueError(f"Unsupported MCP transport: {normalized_transport}")

    if command:
        return "stdio"
    if url:
        return _infer_remote_mcp_transport(url)
    return "stdio"


def _extract_connector_profiles(connectors: list[dict[str, Any]]) -> dict[str, dict[str, str | None]]:
    profiles: dict[str, dict[str, str | None]] = {}
    for connector in connectors:
        connector_id = _normalize_text(connector.get("id"))
        if not connector_id:
            continue
        profiles[connector_id] = {
            "display_name": _normalize_text(connector.get("display_name")),
            "icon_url": _normalize_text(connector.get("icon_url")),
        }
    return profiles


def _resolve_server_identity(
    *,
    connector_id: str,
    metadata: dict[str, Any],
    connector_profiles: dict[str, dict[str, str | None]],
) -> tuple[str | None, str | None]:
    profile = connector_profiles.get(connector_id) or {}
    if not profile and connector_id.startswith("mcp-"):
        profile = connector_profiles.get(connector_id[4:]) or {}
    resolved_name = _normalize_text(profile.get("display_name")) or _normalize_text(metadata.get("connector_display_name"))
    resolved_icon_url = _normalize_text(profile.get("icon_url")) or _normalize_text(metadata.get("connector_icon_url"))
    return resolved_name, resolved_icon_url


def _is_mcp_definition(definition: dict[str, Any]) -> bool:
    provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    return str(provider.get("provider_type") or "").strip().lower() == "mcp"


def _definition_matches_server_id(*, definition: dict[str, Any], tool_name: str, server_id: str) -> bool:
    metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
    connector_id = _normalize_text(metadata.get("connector_id"))
    if connector_id and connector_id == server_id:
        return True

    provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    provider_config = provider.get("config") if isinstance(provider.get("config"), dict) else {}
    mcp_servers = provider_config.get("mcpServers") if isinstance(provider_config.get("mcpServers"), dict) else {}
    if server_id in mcp_servers:
        return True

    if server_id.startswith("mcp-"):
        prefix = server_id[4:]
        return tool_name.startswith(prefix + "_") or tool_name == prefix

    return False


def _index_connector_tools_for_sync(
    *,
    tools: list[Any],
    server_id: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[Any]]:
    by_tool_id: dict[str, Any] = {}
    by_original_name: dict[str, Any] = {}
    by_target_tool_name: dict[str, Any] = {}
    connector_tools: list[Any] = []

    for tool in tools:
        definition = tool.definition if isinstance(tool.definition, dict) else {}
        if not _is_mcp_definition(definition):
            continue
        if not _definition_matches_server_id(definition=definition, tool_name=str(tool.name), server_id=server_id):
            continue

        connector_tools.append(tool)
        by_tool_id[str(tool.tool_id)] = tool

        metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
        original_name = _normalize_text(metadata.get("original_tool_name"))
        if original_name and original_name not in by_original_name:
            by_original_name[original_name] = tool

        provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
        provider_config = provider.get("config") if isinstance(provider.get("config"), dict) else {}
        target_name = _normalize_text(provider_config.get("target_tool_name"))
        if target_name and target_name not in by_target_tool_name:
            by_target_tool_name[target_name] = tool

    return by_tool_id, by_original_name, by_target_tool_name, connector_tools


@router.post("/register")
async def register_mcp_tools(
    payload: dict[str, Any], current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    MCP 도구를 사용자 커스텀 도구로 등록
    """
    try:
        from kait_os_main.crud.user import crud_user_tools
        from kait_os_main.schemas.user_tools import UserToolCreate

        tools = payload.get("tools", [])
        registered = []

        for tool in tools:
            # 중복 확인 - async 방식으로
            existing = await crud_user_tools.get_user_tool_by_name(
                db=db, user_id=current_user.user_id, tool_name=tool["name"]
            )

            if not existing:
                description = tool.get("description", tool["name"])

                # display_name is VARCHAR(255); description is an unbounded Text column.
                display_name = tool.get("display_name") or tool["name"].replace("_", " ").replace("-", " ").title()
                if len(display_name) > 250:
                    display_name = display_name[:247] + "..."

                # UserToolCreate schema 사용
                tool_data = UserToolCreate(
                    name=tool["name"],
                    display_name=display_name,
                    description=description,
                    category="mcp",
                    definition=tool,
                    tags=["mcp", "auto-generated"],
                )

                # CRUD 함수를 사용하여 도구 생성
                await crud_user_tools.create_user_tool(db=db, user_id=current_user.user_id, tool_data=tool_data)
                registered.append(tool["name"])

        await db.commit()

        return {
            "success": True,
            "registered": registered,
            "message": f"{len(registered)}개의 MCP 도구가 등록되었습니다",
        }

    except Exception as e:
        logger.error(f"MCP tool registration failed: {e}", exc_info=True)
        return {"success": False, "error": str(e)}


@router.post("/test")
async def test_mcp_connection(
    request: MCPTestRequest,
    user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    MCP 서버 연결 테스트
    - initialize 호출
    - tools/list 호출
    - 결과를 UTCP 형식으로 변환
    """
    provider = request.provider
    user_id = str(user.user_id)
    result = ""
    tools = []
    utcp_tools = []
    server_name = ""
    raw_response_for_debug = None

    try:
        server_config = provider.get("config", {}).get("mcpServers", {})
        if not server_config:
            raise ValueError("No mcpServers configuration found in provider")

        server_name = list(server_config.keys())[0]
        server_details = server_config[server_name]
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        mcp_manager = get_user_mcp_manager()
        tools = await mcp_manager.discover_tools(
            user_id=user_id,
            server_name=server_name,
            server_config=server_details,
        )
        result = f"Successfully fetched {len(tools)} tools via UserMCPManager."

        if not tools:
            if not result.startswith("[MCP Error]"):
                result = "[MCP Error] No tools found or returned from the server."

        # Convert tools to UTCP format
        if tools:
            from kait_os_main.modules.tool_converters.mcp_to_utcp_converter import MCPToUTCPConverter

            converter = MCPToUTCPConverter()

            mcp_server_config = server_details

            conversion_result = converter.auto_convert_and_register(
                mcp_server_name=server_name,
                mcp_tools=tools,
                mcp_config=mcp_server_config,
                save_to_file=False,  # 테스트 중에는 파일로 저장하지 않음
                register_runtime=False,  # 런타임에 등록하지 않음
            )
            utcp_tools = conversion_result["utcp_tools"]
            logger.info(f"Converted {conversion_result['tool_count']} MCP tools to UTCP format")

    except ValueError as value_error:
        result = f"[MCP Error] {value_error}"
        logger.error(f"MCP validation error during test: {result}", exc_info=True)
    except Exception as e:
        result = f"[MCP Error] An unexpected error occurred: {e}"
        logger.error(f"Unexpected error in test_mcp_connection: {result}", exc_info=True)

    if "[MCP Error]" in result:
        return JSONResponse(status_code=400, content={"error": result.replace("[MCP Error]", "").strip()})

    return {
        "message": "MCP 서버 연결 및 도구 변환 성공",
        "server_name": server_name,
        "discovered_tools_count": len(tools),
        "converted_utcp_tools_count": len(utcp_tools),
        "utcp_tools": utcp_tools,
        "raw_response_for_debug": raw_response_for_debug,
    }


@router.get("/servers")
async def list_mcp_servers(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    사용자의 MCP 서버 목록 조회

    DB에서 MCP 도구를 조회하고 connector_id별로 그룹핑하여 서버 목록 반환.
    """
    from collections import defaultdict

    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.services.connector_handlers import connector_registry

    try:
        # MCP 도구 조회 (category가 mcp로 시작하는 도구들)
        all_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)
        logger.info(f"[MCP LIST DEBUG] Fetched {len(all_tools)} active tools")

        connector_profiles: dict[str, dict[str, str | None]] = {}
        try:
            active_connectors = await connector_registry.list_active(db, current_user.user_id)
            connector_profiles = _extract_connector_profiles(active_connectors)
        except Exception as profile_error:
            logger.warning("[MCP LIST DEBUG] Failed to load connector profiles for icon/name fallback: %s", profile_error)

        # connector_id별로 그룹핑
        servers_map: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "tools": [],
                "config": None,
                "name": None,
                "transport": "stdio",
                "status": "connected",
                "lastSync": None,
                "icon_url": None,
            }
        )

        for tool in all_tools:
            try:
                definition = tool.definition or {}

                # definition이 문자열인 경우 JSON 파싱
                if isinstance(definition, str):
                    try:
                        definition = json.loads(definition)
                    except json.JSONDecodeError:
                        logger.warning(f"Failed to parse definition for tool {tool.name}")
                        continue

                metadata = definition.get("metadata") or {}
                connector_id = metadata.get("connector_id")

                # MCP 도구가 아니면 스킵
                if not connector_id:
                    tool_provider = definition.get("tool_provider") or {}
                    provider_type = tool_provider.get("provider_type")
                    if provider_type != "mcp":
                        continue

                    # connector_id가 없는 MCP 도구는 도구 이름 기반으로 그룹핑 (레거시 지원)
                    tool_name_parts = tool.name.split("_")
                    if len(tool_name_parts) > 1:
                        connector_id = f"mcp-{tool_name_parts[0]}"
                    else:
                        connector_id = f"mcp-{tool.name}"

                    logger.info(f"[MCP LIST DEBUG] Tool {tool.name} -> Assigned to Legacy Server: {connector_id}")

                tool_provider = definition.get("tool_provider") or {}
                mcp_config = tool_provider.get("config") or {}
                mcp_servers = mcp_config.get("mcpServers") or {}
                server_config = {}
                if mcp_servers:
                    # 첫 번째 서버 설정 사용
                    server_name = list(mcp_servers.keys())[0]
                    server_config = mcp_servers[server_name]

                # 서버 정보 업데이트
                server_data = servers_map[connector_id]
                resolved_name, resolved_icon_url = _resolve_server_identity(
                    connector_id=connector_id,
                    metadata=metadata,
                    connector_profiles=connector_profiles,
                )

                # 서버 이름 설정 (한 번만)
                if resolved_name:
                    server_data["name"] = resolved_name
                elif not server_data["name"]:
                    server_data["name"] = connector_id

                # 아이콘 URL 설정 (프로필 우선, 없으면 metadata)
                if resolved_icon_url:
                    server_data["icon_url"] = resolved_icon_url

                # 설정 업데이트 (있는 경우에만)
                if server_config and not server_data["config"]:
                    normalized_server_config = normalize_mcp_server_config(server_config)
                    server_data["config"] = normalized_server_config
                    server_data["transport"] = normalized_server_config.get("transport", "stdio")

                # 마지막 동기화 시간 (가장 최근 것 사용)
                if tool.updated_at:
                    tool_updated_str = tool.updated_at.isoformat()
                    if not server_data["lastSync"] or tool_updated_str > server_data["lastSync"]:
                        server_data["lastSync"] = tool_updated_str

                # 도구 추가
                original_tool_name = metadata.get("original_tool_name", tool.name)
                server_data["tools"].append(
                    {
                        "id": str(tool.tool_id),
                        # Display/provider-native MCP tool name.
                        "name": original_tool_name,
                        # Canonical UTCP/UserTool name to bind to processors/nodes.
                        "toolName": tool.name,
                        "canonicalName": tool.name,
                        "utcpName": tool.name,
                        "description": tool.description,
                        "serverId": connector_id,
                        "parameters": definition.get("inputs", {}),
                        "enabled": tool.is_active,
                        "usageCount": 0,
                    }
                )
            except Exception as e:
                logger.warning(f"Error processing tool {tool.name} for MCP server list: {e}")
                continue

        # 결과 변환
        servers = []
        for server_id, server_data in servers_map.items():
            servers.append(
                {
                    "id": server_id,
                    "name": server_data["name"] or server_id,
                    "type": server_data["transport"],
                    "config": server_data["config"] or {},
                    "tools": server_data["tools"],
                    "status": server_data["status"],
                    "lastSync": server_data["lastSync"],
                    "icon_url": server_data["icon_url"],
                }
            )

        logger.info(f"[MCP LIST DEBUG] Returning {len(servers)} servers: {[s['id'] for s in servers]}")
        return {"servers": servers}

    except Exception as e:
        logger.error(f"Failed to list MCP servers: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to list MCP servers: {str(e)}")


@router.post("/servers")
async def add_mcp_server(
    server_config: dict[str, Any], current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    새 MCP 서버 추가

    connector 시스템을 통해 MCP 서버를 등록하고 도구를 발견합니다.
    """
    from kait_os_main.services.connector_handlers.mcp_handler import MCPConnectorHandler

    handler = MCPConnectorHandler()

    try:
        server_config = _normalize_add_server_payload(server_config)

        # MCP 서버 설정 구성
        transport = _resolve_add_server_transport(server_config)
        display_name = _normalize_text(server_config.get("name")) or "MCP Server"
        description = _normalize_text(server_config.get("description"))
        icon_url = _normalize_text(server_config.get("icon_url"))
        headers = _normalize_string_map(server_config.get("headers"))
        query_params = _normalize_string_map(server_config.get("query_params"))

        if transport == "stdio":
            result = await handler.create_connector(
                db=db,
                user_id=current_user.user_id,
                display_name=display_name,
                description=description,
                icon_url=icon_url,
                transport="stdio",
                command=_normalize_text(server_config.get("command")),
                args=_normalize_string_list(server_config.get("args")),
                env=_normalize_string_map(server_config.get("env")) or {},
            )
        else:
            # HTTP/SSE transport
            result = await handler.create_connector(
                db=db,
                user_id=current_user.user_id,
                display_name=display_name,
                description=description,
                icon_url=icon_url,
                transport=transport,
                mcp_server_url=_normalize_text(server_config.get("url")) or _normalize_text(server_config.get("mcp_server_url")),
                auth_type=_normalize_text(server_config.get("auth_type")) or "none",
                auth_token=_normalize_text(server_config.get("auth_token")),
                headers=headers,
                query_params=query_params,
            )

        await db.commit()

        return {
            "success": True,
            "serverId": result["connector_id"],
            "toolCount": result.get("tool_count", 0),
            "message": f"MCP 서버가 추가되었습니다. {result.get('tool_count', 0)}개의 도구가 발견되었습니다.",
        }

    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to add MCP server: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/servers/{server_id}/sync")
async def sync_mcp_tools(
    server_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    MCP 서버의 도구 목록 동기화

    connector 시스템을 통해 도구를 재발견합니다.
    server_id는 connector_id 또는 합성 ID(mcp-{prefix})일 수 있습니다.
    """
    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.services.connector_handlers.mcp_handler import MCPConnectorHandler
    from kait_os_main.services.connector_handlers.registry import connector_registry

    handler = MCPConnectorHandler()

    try:
        # 1. 먼저 connector_registry에서 설정 조회
        config = await connector_registry.get_connector_config(db, current_user.user_id, server_id)

        # 2. 없으면 기존 도구에서 서버 설정 추출 시도
        if not config and server_id.startswith("mcp-"):
            prefix = server_id[4:]
            all_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)
            # MCP 도구에서 서버 설정 추출
            for tool in all_tools:
                definition = tool.definition or {}
                provider_type = definition.get("tool_provider", {}).get("provider_type")
                if provider_type == "mcp" and tool.name.startswith(prefix + "_"):
                    # 1차: mcpServers에서 추출
                    tool_provider = definition.get("tool_provider", {})
                    mcp_servers = tool_provider.get("config", {}).get("mcpServers", {})
                    if mcp_servers:
                        server_name = list(mcp_servers.keys())[0]
                        config = mcp_servers[server_name]
                        break

        if not config:
            raise HTTPException(
                status_code=404,
                detail="Server config not found. The MCP tools may be outdated. Please delete and re-add the MCP server.",
            )

        # 도구 발견
        discover_config = config
        if config and not connector_registry.is_user_defined(server_id):
            discover_config = {"mcp_server_config": clone_json_value(config)}

        tools = await handler.discover_tools(
            db=db,
            user_id=current_user.user_id,
            connector_id=server_id,
            config=discover_config,
        )

        # 기존 등록 도구의 계약(inputs/outputs/description) 강제 동기화
        from uuid import UUID as PyUUID

        from kait_os_main.schemas.user_tools import UserToolUpdate

        all_existing_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)
        by_tool_id, by_original_name, by_target_tool_name, connector_tools = _index_connector_tools_for_sync(
            tools=all_existing_tools,
            server_id=server_id,
        )
        connector_tools_by_name = {str(tool.name): tool for tool in connector_tools}

        updated_count = 0
        skipped_count = 0
        conflicts: list[dict[str, Any]] = []
        pending_updates: list[tuple[Any, Any, str | None, dict[str, Any]]] = []
        for t in tools:
            tool_id_str = t.get("tool_id")
            existing = None
            if tool_id_str:
                existing = by_tool_id.get(str(tool_id_str))
                if existing is None:
                    try:
                        tool_id = PyUUID(tool_id_str) if isinstance(tool_id_str, str) else tool_id_str
                    except (ValueError, TypeError):
                        tool_id = None
                    if tool_id is not None:
                        existing = await crud_user_tools.get_user_tool(db, current_user.user_id, tool_id)

            discovered_name = _normalize_text(t.get("name"))
            if not discovered_name:
                skipped_count += 1
                logger.warning(
                    "Skipped MCP sync row without a non-empty provider tool name (connector=%s)",
                    server_id,
                )
                continue
            if existing is None and discovered_name:
                existing = by_original_name.get(discovered_name)
            if existing is None and discovered_name:
                existing = by_target_tool_name.get(discovered_name)
            if existing is None and discovered_name:
                sanitized = connector_registry.sanitize_tool_name(discovered_name).lower()
                if sanitized:
                    suffix = f"_{sanitized}"
                    matched = [tool for name, tool in connector_tools_by_name.items() if name.lower().endswith(suffix)]
                    if len(matched) == 1:
                        existing = matched[0]

            if not existing:
                skipped_count += 1
                logger.warning(
                    "Skipped MCP sync update for discovered tool '%s' (no registered tool mapping for connector=%s)",
                    t.get("name"),
                    server_id,
                )
                continue

            # Keep the sync response display name provider-native, but expose canonical
            # UTCP/UserTool name for processor/node binding clients.
            t["tool_name"] = existing.name
            t["canonicalName"] = existing.name

            synced_definition, synced_description = _build_synced_mcp_definition(
                existing_definition=existing.definition or {},
                discovered_tool=t,
                server_id=server_id,
                server_config=config,
            )

            classification = classify_existing_tool(
                existing=existing,
                connector_id=server_id,
                desired_definition=synced_definition,
            )
            if classification == SYNC_CONFLICT:
                conflicts.append(
                    {
                        "tool_id": str(existing.tool_id),
                        "tool_name": existing.name,
                        "definition_hash": get_definition_hash(existing.definition),
                    }
                )
                continue
            if classification == SYNC_UNCHANGED and (
                synced_description is None or getattr(existing, "description", None) == synced_description
            ):
                continue

            pending_updates.append((existing, synced_definition, synced_description, t))

        if conflicts:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Some MCP tools failed exact connector provenance validation; nothing was synchronized.",
                    "connector_id": server_id,
                    "conflicts": conflicts,
                },
            )

        for existing, synced_definition, synced_description, discovered in pending_updates:
            update_payload: dict[str, Any] = {"definition": synced_definition}
            if synced_description is not None:
                update_payload["description"] = synced_description

            await crud_user_tools.update_user_tool(
                db,
                current_user.user_id,
                existing.tool_id,
                UserToolUpdate(**update_payload),
            )
            updated_count += 1
            logger.info(
                "Synced MCP contract for tool '%s' (inputs/outputs/description, connector=%s)",
                existing.name,
                server_id,
            )

            by_tool_id[str(existing.tool_id)] = existing
            synced_name = _normalize_text(discovered.get("name"))
            if synced_name:
                by_original_name.setdefault(synced_name, existing)
                by_target_tool_name.setdefault(synced_name, existing)

        await db.commit()

        return {
            "success": True,
            "toolCount": len(tools),
            "updatedCount": updated_count,
            "skippedCount": skipped_count,
            "tools": [
                {
                    "id": t.get("tool_id"),
                    # Provider-native MCP name for display.
                    "name": t.get("name"),
                    # If this discovery row was matched to an existing tool_id, clients should
                    # keep using the already-registered canonical UserTool.name from the tool list.
                    "toolName": t.get("tool_name") or t.get("canonicalName") or t.get("name"),
                    "description": t.get("description"),
                    "serverId": server_id,
                    "parameters": t.get("inputSchema", {}),
                    "enabled": True,
                    "registered": t.get("registered", False),
                }
                for t in tools
            ],
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"MCP sync failed: {e}", exc_info=True)
        return {"success": False, "error": str(e)}


@router.patch("/servers/{server_id}")
async def update_mcp_server(
    server_id: str,
    payload: dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    MCP 서버 정보 업데이트 (이름, 설명, 아이콘)
    """
    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.schemas.user_tools import UserToolUpdate

    try:
        # 업데이트할 필드 추출
        updates = {}
        if "name" in payload:
            updates["connector_display_name"] = payload["name"]
        if "description" in payload:
            updates["connector_description"] = payload["description"]
        if "icon_url" in payload:
            updates["connector_icon_url"] = payload["icon_url"]

        if not updates:
            return {"success": True, "message": "No changes requested"}

        # 1. 명시적 connector_id로 검색
        tools = await crud_user_tools.get_user_tools(
            db=db, user_id=current_user.user_id, connector_id=server_id, is_active=True
        )

        # 2. 없으면 합성 ID 패턴으로 검색 (mcp-{prefix})
        if not tools and server_id.startswith("mcp-"):
            prefix = server_id[4:]
            all_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)
            tools = []
            for tool in all_tools:
                definition = tool.definition or {}
                provider_type = definition.get("tool_provider", {}).get("provider_type")
                metadata = definition.get("metadata", {})
                explicit_connector_id = metadata.get("connector_id")

                if provider_type == "mcp" and not explicit_connector_id:
                    if tool.name.startswith(prefix + "_") or tool.name == prefix:
                        tools.append(tool)

        if not tools:
            raise HTTPException(status_code=404, detail="Server not found")

        pending_updates: list[tuple[Any, dict[str, Any]]] = []
        conflicts: list[dict[str, Any]] = []
        for tool in tools:
            definition = cast(dict[str, Any], clone_json_value(tool.definition or {}))
            metadata = definition.setdefault("metadata", {})
            original_tool_name = metadata.get("original_tool_name") if isinstance(metadata, dict) else None
            if not validate_connector_provenance(
                definition,
                connector_id=server_id,
                connector_type="mcp",
                original_tool_name=str(original_tool_name) if original_tool_name else None,
            ):
                conflicts.append(
                    {
                        "tool_id": str(tool.tool_id),
                        "tool_name": tool.name,
                        "definition_hash": get_definition_hash(tool.definition),
                    }
                )
                continue

            for key, value in updates.items():
                metadata[key] = value

            attach_connector_provenance(
                definition,
                connector_id=server_id,
                connector_type="mcp",
                original_tool_name=str(original_tool_name),
            )
            pending_updates.append((tool, definition))

        if conflicts:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Some MCP tools failed exact connector provenance validation; nothing was updated.",
                    "connector_id": server_id,
                    "conflicts": conflicts,
                },
            )

        updated_count = 0
        for tool, definition in pending_updates:
            await crud_user_tools.update_user_tool(
                db=db,
                user_id=current_user.user_id,
                tool_id=tool.tool_id,
                tool_update=UserToolUpdate(definition=definition),
            )
            updated_count += 1

        await db.commit()

        return {
            "success": True,
            "server_id": server_id,
            "updated_tools": updated_count,
            "message": f"MCP 서버 정보가 업데이트되었습니다. ({updated_count}개 도구)",
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to update MCP server: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/servers/{server_id}")
async def remove_mcp_server(
    server_id: str, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    MCP 서버 제거

    해당 connector의 모든 도구를 삭제합니다.
    server_id는 connector_id 또는 합성 ID(mcp-{prefix})일 수 있습니다.
    """
    from kait_os_main.crud.user import crud_user_tools

    try:
        # 1. 먼저 명시적 connector_id로 검색
        tools = await crud_user_tools.get_user_tools(
            db=db, user_id=current_user.user_id, connector_id=server_id, is_active=True
        )

        # 2. 없으면 합성 ID 패턴으로 검색 (mcp-{prefix} 형태)
        if not tools and server_id.startswith("mcp-"):
            prefix = server_id[4:]  # "mcp-" 제거
            all_tools = await crud_user_tools.get_user_tools(db=db, user_id=current_user.user_id, is_active=True)
            # MCP 도구 중 이름이 prefix로 시작하는 것들 필터
            tools = []
            for tool in all_tools:
                definition = tool.definition or {}
                provider_type = definition.get("tool_provider", {}).get("provider_type")
                metadata = definition.get("metadata", {})
                explicit_connector_id = metadata.get("connector_id")

                # connector_id가 없는 MCP 도구만 대상
                if provider_type == "mcp" and not explicit_connector_id:
                    if tool.name.startswith(prefix + "_") or tool.name == prefix:
                        tools.append(tool)

        if not tools:
            raise HTTPException(status_code=404, detail="Server not found")

        conflicts: list[dict[str, Any]] = []
        for tool in tools:
            metadata = (tool.definition or {}).get("metadata", {})
            ownership = classify_removal_target(
                existing=tool,
                connector_id=server_id,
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

        if conflicts:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Some MCP tools failed exact connector provenance validation; nothing was removed.",
                    "connector_id": server_id,
                    "conflicts": conflicts,
                },
            )

        deleted_count = 0
        for tool in tools:
            await crud_user_tools.delete_user_tool(db=db, user_id=current_user.user_id, tool_id=tool.tool_id)
            deleted_count += 1

        await db.commit()

        return {
            "success": True,
            "deletedTools": deleted_count,
            "message": f"MCP 서버가 제거되었습니다. {deleted_count}개의 도구가 삭제되었습니다.",
        }

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to remove MCP server: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/execute")
async def execute_mcp_tool(
    payload: dict[str, Any], current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """
    MCP 도구 실행 (테스트용)

    DB에서 도구 정보를 조회하여 실행합니다.
    """
    from kait_os_main.crud.user import crud_user_tools
    from kait_os_main.services.tools.tool_app_bridge import execute_registered_tool_via_gate

    try:
        server_id = payload.get("serverId")  # connector_id
        tool_name = payload.get("toolName")
        parameters = payload.get("parameters", {})

        if not server_id or not tool_name:
            raise HTTPException(status_code=400, detail="serverId and toolName are required")

        # DB에서 도구 조회
        tools = await crud_user_tools.get_user_tools(
            db=db, user_id=current_user.user_id, connector_id=server_id, is_active=True
        )

        # 도구 이름으로 찾기
        target_tool = None
        for tool in tools:
            definition = tool.definition or {}
            metadata = definition.get("metadata", {})
            original_name = metadata.get("original_tool_name", tool.name)
            if original_name == tool_name or tool.name == tool_name:
                target_tool = tool
                break

        if not target_tool:
            raise HTTPException(status_code=404, detail=f"Tool '{tool_name}' not found")

        if not isinstance(parameters, dict):
            raise HTTPException(status_code=400, detail="parameters must be an object")

        execution_tool_name = str(getattr(target_tool, "name", "") or "").strip()
        if not execution_tool_name:
            raise HTTPException(status_code=500, detail="Registered MCP tool name is missing")

        execution_result = await execute_registered_tool_via_gate(
            tool_name=execution_tool_name,
            tool_args=parameters,
            current_user=current_user,
            db=db,
            source="mcp_router_execute",
        )
        if not isinstance(execution_result, dict):
            execution_result = {"status": "success", "result": execution_result}

        execution_status = str(execution_result.get("status") or "").strip().lower()
        if execution_status == "success":
            return {"success": True, "result": execution_result.get("result")}
        return {
            "success": False,
            "status": execution_status or "error",
            "error": execution_result.get("error") or execution_result.get("result") or "Tool execution failed",
            **({"data": execution_result["data"]} if "data" in execution_result else {}),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"MCP tool execution failed: {e}", exc_info=True)
        return {"success": False, "error": str(e)}


@router.post("/apps/bridge", response_model=MCPAppBridgeResponse)
async def bridge_mcp_app_rpc(
    payload: MCPAppBridgeRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MCPAppBridgeResponse:
    """Backward-compatible bridge path. Use /api/v1/tools/apps/bridge."""
    from kait_os_main.routers.tools.tool_app_endpoints import execute_app_bridge

    return await execute_app_bridge(payload=payload, current_user=current_user, db=db)


@router.post("/apps/state/get", response_model=MCPAppStateGetResponse)
async def get_mcp_app_state(
    payload: MCPAppStateRequest,
    current_user: User = Depends(get_current_user),
) -> MCPAppStateGetResponse:
    """Backward-compatible state path. Use /api/v1/tools/apps/state/get."""
    from kait_os_main.routers.tools.tool_app_endpoints import load_app_state

    result = await load_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        logger=logger,
        app_label="mcp app",
    )
    return MCPAppStateGetResponse(**result)


@router.post("/apps/state/set", response_model=MCPAppStateSetResponse)
async def set_mcp_app_state(
    payload: MCPAppStateSetRequest,
    current_user: User = Depends(get_current_user),
) -> MCPAppStateSetResponse:
    """Backward-compatible state path. Use /api/v1/tools/apps/state/set."""
    from kait_os_main.routers.tools.tool_app_endpoints import save_app_state

    result = await save_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        value=payload.value,
        logger=logger,
        app_label="mcp app",
    )
    return MCPAppStateSetResponse(**result)


@router.post("/apps/state/delete", response_model=MCPAppStateDeleteResponse)
async def delete_mcp_app_state(
    payload: MCPAppStateRequest,
    current_user: User = Depends(get_current_user),
) -> MCPAppStateDeleteResponse:
    """Backward-compatible state path. Use /api/v1/tools/apps/state/delete."""
    from kait_os_main.routers.tools.tool_app_endpoints import remove_app_state

    result = await remove_app_state(
        user_id=str(current_user.user_id),
        tool_name=payload.tool_name,
        key=payload.key,
        namespace=payload.namespace,
        logger=logger,
        app_label="mcp app",
    )
    return MCPAppStateDeleteResponse(**result)


@router.get("/stats")
async def get_mcp_stats(current_user: User = Depends(get_current_user)):
    """
    MCP 매니저 통계 조회

    Returns:
        - stdio 프로세스 풀 통계
        - HTTP 클라이언트 통계
        - SSE 클라이언트 통계
        - 사용 횟수, 재사용률, 정리 횟수 등
    """
    try:
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        manager = get_user_mcp_manager()
        stats = manager.get_stats()

        # 추가 통계 계산
        sse_reuse_rate = 0.0
        if stats.get("sse_clients_created", 0) > 0:
            total_sse_uses = stats.get("sse_clients_created", 0) + stats.get("sse_clients_reused", 0)
            sse_reuse_rate = (stats.get("sse_clients_reused", 0) / total_sse_uses) * 100

        pool_reuse_rate = 0.0
        if stats.get("pools_created", 0) > 0:
            total_pool_uses = stats.get("pools_created", 0) + stats.get("pools_reused", 0)
            pool_reuse_rate = (stats.get("pools_reused", 0) / total_pool_uses) * 100

        return {
            "success": True,
            "stats": stats,
            "metrics": {
                "sse_reuse_rate_percent": round(sse_reuse_rate, 2),
                "pool_reuse_rate_percent": round(pool_reuse_rate, 2),
                "active_connections": {
                    "stdio_pools": stats.get("active_pools", 0),
                    "http_clients": stats.get("active_http_clients", 0),
                    "sse_clients": stats.get("active_sse_clients", 0),
                    "total_stdio_processes": stats.get("total_processes", 0),
                },
                "lifecycle": {
                    "pools_created": stats.get("pools_created", 0),
                    "pools_reused": stats.get("pools_reused", 0),
                    "pools_cleaned": stats.get("pools_cleaned", 0),
                    "processes_created": stats.get("processes_created", 0),
                    "processes_terminated": stats.get("processes_terminated", 0),
                    "sse_clients_created": stats.get("sse_clients_created", 0),
                    "sse_clients_reused": stats.get("sse_clients_reused", 0),
                    "sse_clients_reconnected": stats.get("sse_clients_reconnected", 0),
                    "sse_clients_cleaned": stats.get("sse_clients_cleaned", 0),
                    "http_requests": stats.get("http_requests", 0),
                },
                "configuration": {
                    "max_pools": stats.get("max_pools", 0),
                    "max_processes_per_user": stats.get("max_processes_per_user", 0),
                },
            },
        }

    except Exception as e:
        logger.error(f"Failed to get MCP stats: {e}", exc_info=True)
        return {"success": False, "error": str(e)}
