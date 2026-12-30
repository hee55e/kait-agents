from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_for_summary
from kait_os_main.schemas.tool_apps import ToolAppBridgeRequest, ToolAppBridgeResponse
from kait_os_main.services.tools.tool_app_resources import resolve_builtin_tool_app_resource
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


def _normalize_tool_definition(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _normalize_json_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (int, float, bool)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (dict, list)):
        return safe_json_dumps(value, ensure_ascii=False, separators=(",", ":"))
    return ""


def _get_tool_app_metadata(definition: dict[str, Any]) -> dict[str, Any]:
    metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
    if isinstance(metadata.get("tool_app"), dict):
        return metadata["tool_app"]
    if isinstance(metadata.get("mcp_app"), dict):
        return metadata["mcp_app"]
    return {}


def _build_mcp_style_tool_result(execution_result: dict[str, Any]) -> dict[str, Any]:
    status = str(execution_result.get("status") or "").strip().lower()
    payload = project_tool_result_for_summary(execution_result.get("result"))
    raw_error_text = execution_result.get("error")
    error_text = (
        project_tool_result_for_summary(raw_error_text)
        if raw_error_text is not None
        else None
    )
    structured = payload if isinstance(payload, dict) else None

    if status == "success":
        result_payload: dict[str, Any] = {
            "content": [{"type": "text", "text": _normalize_json_text(payload)}],
        }
        if structured is not None:
            result_payload["structuredContent"] = structured
        return result_payload

    normalized_error = _normalize_json_text(error_text or payload or "Tool execution failed")
    result_payload: dict[str, Any] = {
        "isError": True,
        "content": [{"type": "text", "text": normalized_error}],
    }
    if structured is not None:
        result_payload["structuredContent"] = structured
    return result_payload


async def _resolve_user_tool(*, db: AsyncSession, user_id: UUID, tool_name: str) -> Any | None:
    from kait_os_main.crud.user import crud_user_tools

    resolved_name = str(tool_name or "").strip()
    if not resolved_name:
        return None

    tool = await crud_user_tools.get_user_tool_by_name(db=db, user_id=user_id, tool_name=resolved_name)
    if tool:
        return tool

    active_tools = await crud_user_tools.get_user_tools(db=db, user_id=user_id, is_active=True)
    for candidate in active_tools:
        definition = candidate.definition or {}
        metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
        if metadata.get("original_tool_name") == resolved_name:
            return candidate
    return None


def _resolve_utcp_tool_definition(tool_name: str) -> dict[str, Any] | None:
    from kait_os_main.tools.tool_registry import get_utcp_manual

    manual = get_utcp_manual(str(tool_name or "").strip(), enforce_policy=False)
    if isinstance(manual, dict):
        return manual
    return None


async def _resolve_source_tool_definition(
    *,
    db: AsyncSession,
    user_id: UUID,
    tool_name: str,
) -> dict[str, Any] | None:
    source_tool = await _resolve_user_tool(db=db, user_id=user_id, tool_name=tool_name)
    if source_tool:
        if not source_tool.is_active:
            raise HTTPException(status_code=400, detail=f"Tool '{tool_name}' is inactive")
        source_definition = _normalize_tool_definition(source_tool.definition)
        if source_definition:
            return source_definition
    return _resolve_utcp_tool_definition(tool_name)


def _resolve_mcp_target_tool_name(definition: dict[str, Any]) -> str | None:
    tool_provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    provider_config = tool_provider.get("config") if isinstance(tool_provider.get("config"), dict) else {}
    metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
    for candidate in (
        provider_config.get("target_tool_name"),
        provider_config.get("tool_name"),
        metadata.get("original_tool_name"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


async def execute_registered_tool_via_gate(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    current_user: Any,
    db: AsyncSession,
    source: str,
) -> dict[str, Any]:
    """Execute one registered tool through the canonical ToolExecutor policy gate."""
    from kait_os_main.services.tools.tool_executor_service import ToolExecutorService
    from kait_os_main.tools.tool_registry import (
        get_request_utcp_manuals,
        seed_request_user_utcp_manuals_for_names,
        set_request_utcp_manuals,
    )

    user_id = getattr(current_user, "user_id", None)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid authenticated user context")

    previous_manuals = get_request_utcp_manuals()
    try:
        await seed_request_user_utcp_manuals_for_names(db, user_id, [tool_name])
        executor = ToolExecutorService(db=db, user=current_user, session_id=None, ai_instance_id=None)
        return await executor.execute_tool_by_name(
            tool_name=tool_name,
            tool_args=tool_args,
            pipeline_state={"source": source},
        )
    finally:
        set_request_utcp_manuals(previous_manuals)


async def _bridge_mcp_app(
    *,
    payload: ToolAppBridgeRequest,
    user_id: UUID,
    current_user: Any,
    definition: dict[str, Any],
    db: AsyncSession,
) -> Any:
    if payload.method == "tools/call":
        expected_target_name = _resolve_mcp_target_tool_name(definition)
        if not expected_target_name:
            raise HTTPException(status_code=500, detail="MCP target tool name missing in tool definition")

        raw_name = payload.params.get("name")
        requested_name = str(raw_name).strip() if isinstance(raw_name, str) else ""
        if not requested_name:
            raise HTTPException(status_code=400, detail="tools/call requires params.name")
        if requested_name != expected_target_name:
            raise HTTPException(
                status_code=403,
                detail=f"MCP app is bound to tool '{expected_target_name}', not '{requested_name}'",
            )

        raw_args = payload.params.get("arguments", {})
        if not isinstance(raw_args, dict):
            raise HTTPException(status_code=400, detail="tools/call requires params.arguments as an object")

        local_tool_name = str(definition.get("name") or payload.tool_name).strip()
        execution_result = await execute_registered_tool_via_gate(
            tool_name=local_tool_name,
            tool_args=raw_args,
            current_user=current_user,
            db=db,
            source="tool_app_bridge_mcp",
        )
        if not isinstance(execution_result, dict):
            execution_result = {"status": "success", "result": execution_result}
        return _build_mcp_style_tool_result(execution_result)

    if payload.method != "resources/read":
        raise HTTPException(status_code=400, detail=f"Unsupported MCP app method: {payload.method}")

    from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

    tool_provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    mcp_servers = (tool_provider.get("config") or {}).get("mcpServers") or {}
    if not mcp_servers:
        raise HTTPException(status_code=500, detail="MCP server config missing in tool definition")

    server_name, server_config = next(iter(mcp_servers.items()))
    manager = get_user_mcp_manager()
    last_error: str | None = None
    transient_error_tokens = (
        "timed out",
        "timeout",
        "temporarily unavailable",
        "connection",
        "network",
        "broken pipe",
        "eof",
    )

    for attempt in range(1, 3):
        rpc_result = await manager.execute_rpc(
            user_id=str(user_id),
            server_name=server_name,
            server_config=server_config,
            method=payload.method,
            params=payload.params,
            db=db,
        )
        if not (isinstance(rpc_result, str) and rpc_result.startswith("[MCP Error]")):
            return rpc_result

        last_error = rpc_result.replace("[MCP Error]", "").strip()
        logger.warning(
            "tool_app mcp resource bridge failed server=%s attempt=%s/2 error=%s",
            server_name,
            attempt,
            last_error,
        )
        is_transient = any(token in last_error.lower() for token in transient_error_tokens)
        if attempt < 2 and is_transient:
            await asyncio.sleep(0.2)
            continue
        break

    detail = last_error or "Unknown MCP bridge error"
    raise HTTPException(status_code=502, detail=detail)


def _build_resource_read_result_from_metadata(
    *,
    definition: dict[str, Any],
    uri: str,
) -> dict[str, Any]:
    tool_app = _get_tool_app_metadata(definition)
    resources = tool_app.get("resources")
    if not isinstance(resources, dict):
        builtin = resolve_builtin_tool_app_resource(uri)
        if builtin is None:
            raise HTTPException(status_code=404, detail=f"Resource '{uri}' is not declared in tool_app.resources")
        return {"contents": [builtin]}

    resource_payload = resources.get(uri)
    if resource_payload is None:
        builtin = resolve_builtin_tool_app_resource(uri)
        if builtin is None:
            raise HTTPException(status_code=404, detail=f"Resource '{uri}' not found")
        return {"contents": [builtin]}

    if isinstance(resource_payload, str):
        return {"contents": [{"uri": uri, "mimeType": "text/html", "text": resource_payload}]}

    if not isinstance(resource_payload, dict):
        raise HTTPException(status_code=400, detail=f"Resource '{uri}' has unsupported payload format")

    entry: dict[str, Any] = {"uri": uri}
    mime_type = resource_payload.get("mimeType")
    if isinstance(mime_type, str) and mime_type.strip():
        entry["mimeType"] = mime_type.strip()
    else:
        entry["mimeType"] = "text/html"

    text = resource_payload.get("text")
    blob = resource_payload.get("blob")
    if isinstance(text, str):
        entry["text"] = text
    elif isinstance(blob, str):
        entry["blob"] = blob
    else:
        raise HTTPException(status_code=400, detail=f"Resource '{uri}' must define text or blob")

    return {"contents": [entry]}


async def _bridge_non_mcp_app(
    *,
    payload: ToolAppBridgeRequest,
    source_tool_definition: dict[str, Any],
    user_id: UUID,
    current_user: Any,
    db: AsyncSession,
) -> Any:
    if payload.method == "resources/read":
        raw_uri = payload.params.get("uri")
        if not isinstance(raw_uri, str) or not raw_uri.strip():
            raise HTTPException(status_code=400, detail="resources/read requires params.uri")
        uri = raw_uri.strip()
        return _build_resource_read_result_from_metadata(definition=source_tool_definition, uri=uri)

    if payload.method != "tools/call":
        raise HTTPException(status_code=400, detail=f"Unsupported tool_app method: {payload.method}")

    raw_name = payload.params.get("name")
    target_tool_name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else payload.tool_name
    raw_args = payload.params.get("arguments", {})
    if not isinstance(raw_args, dict):
        raise HTTPException(status_code=400, detail="tools/call requires params.arguments as an object")

    execution_tool_name = target_tool_name
    target_tool = await _resolve_user_tool(db=db, user_id=user_id, tool_name=target_tool_name)
    if target_tool:
        if not target_tool.is_active:
            raise HTTPException(status_code=400, detail=f"Tool '{target_tool_name}' is inactive")
        resolved_name = str(getattr(target_tool, "name", "") or "").strip()
        if resolved_name:
            execution_tool_name = resolved_name

    try:
        execution_result = await execute_registered_tool_via_gate(
            tool_name=execution_tool_name,
            tool_args=raw_args,
            current_user=current_user,
            db=db,
            source="tool_app_bridge",
        )
    except Exception as exc:
        logger.error("tool_app bridge tools/call failed target=%s: %s", execution_tool_name, exc, exc_info=True)
        raise HTTPException(status_code=502, detail=f"Tool execution failed: {exc}") from exc

    if not isinstance(execution_result, dict):
        execution_result = {"status": "success", "result": execution_result}
    return _build_mcp_style_tool_result(execution_result)


async def execute_tool_app_bridge(
    *,
    payload: ToolAppBridgeRequest,
    current_user: Any,
    db: AsyncSession,
) -> ToolAppBridgeResponse:
    user_id = getattr(current_user, "user_id", None)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid authenticated user context")

    definition = await _resolve_source_tool_definition(
        db=db,
        user_id=user_id,
        tool_name=payload.tool_name,
    )
    if definition is None and payload.method == "resources/read":
        raw_uri = payload.params.get("uri")
        if not isinstance(raw_uri, str) or not raw_uri.strip():
            raise HTTPException(status_code=400, detail="resources/read requires params.uri")
        builtin = resolve_builtin_tool_app_resource(raw_uri.strip())
        if builtin is not None:
            return ToolAppBridgeResponse(result={"contents": [builtin]})

    definition = definition or {}
    tool_provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    provider_type = str(tool_provider.get("provider_type", "")).strip().lower()

    if provider_type == "mcp":
        result = await _bridge_mcp_app(
            payload=payload,
            user_id=user_id,
            current_user=current_user,
            definition=definition,
            db=db,
        )
        return ToolAppBridgeResponse(result=result)

    result = await _bridge_non_mcp_app(
        payload=payload,
        source_tool_definition=definition,
        user_id=user_id,
        current_user=current_user,
        db=db,
    )
    return ToolAppBridgeResponse(result=result)
