"""Connector-first tool discovery and processor binding facade.

This module coordinates existing owners only:
- ConnectorRegistry owns catalog, readiness, and connection state.
- connector capability_surface owns connector action declarations.
- Lazy/UserTool registries own executable tool identity.
- Toolsmith binding owns processor membership, policy, locks, and retries.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.services.connector_handlers.registry import connector_registry

from .contracts import (
    TS_INTERNAL_ERROR,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .shared_context import get_context_with_fallback

_ACTIONS = ("list", "inspect", "bind", "unbind")
_ACTION_FIELDS: dict[str, frozenset[str]] = {
    "list": frozenset({"action", "query", "limit", "processor_id"}),
    "inspect": frozenset({"action", "connector_id", "processor_id"}),
    "bind": frozenset({"action", "connector_id", "connector_action", "processor_id"}),
    "unbind": frozenset({"action", "connector_id", "connector_action", "processor_id"}),
}
_DEFAULT_LIMIT = 100
_MAX_LIMIT = 200


def _validation_error(
    message: str,
    *,
    field: str,
    expected: str,
    received: Any,
    hint: str,
) -> dict[str, Any]:
    return {
        "error": message,
        "error_code": TS_VALIDATION_FAILED,
        "error_detail": {
            "field": field,
            "expected": expected,
            "received": received,
            "hint": hint,
        },
    }


def _reason_error(
    message: str,
    *,
    reason_code: str,
    connector_id: str,
    connector_action: str | None = None,
    error_code: str = TS_VALIDATION_FAILED,
    next_action: str | None = None,
    connection_state: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": message,
        "error_code": error_code,
        "reason_code": reason_code,
        "connector_id": connector_id,
    }
    if connector_action:
        payload["connector_action"] = connector_action
    if next_action:
        payload["next_action"] = next_action
    if connection_state:
        payload["connection_state"] = connection_state
    return payload


def _normalize_limit(value: Any) -> int:
    if value is None:
        return _DEFAULT_LIMIT
    if isinstance(value, bool):
        raise ValueError("limit must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if parsed < 1 or parsed > _MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIMIT}")
    return parsed


def _resolve_user_id(context: dict[str, Any]) -> UUID | None:
    raw_user_id = context.get("user_id")
    if raw_user_id is None:
        current_user = context.get("current_user") or context.get("user")
        raw_user_id = getattr(current_user, "user_id", None) if current_user is not None else None
    if raw_user_id is None:
        try:
            from kait_os_main.tools.tool_context import get_current_processor

            current_processor = get_current_processor()
            raw_user_id = getattr(current_processor, "user_id", None) if current_processor is not None else None
        except Exception:
            raw_user_id = None
    if raw_user_id is None:
        return None
    try:
        return raw_user_id if isinstance(raw_user_id, UUID) else UUID(str(raw_user_id))
    except (TypeError, ValueError):
        return None


def _connection_state(row: dict[str, Any]) -> str:
    if row.get("_connection_checked") is False:
        return "not_checked"
    if bool(row.get("is_connected")):
        return "connected"
    status = str(row.get("status") or "").strip().lower()
    return status if status in {"connecting", "expired", "error"} else "disconnected"


def _readiness_state(row: dict[str, Any]) -> str:
    readiness = row.get("readiness") if isinstance(row.get("readiness"), dict) else {}
    stage = str(readiness.get("stage") or "").strip()
    if stage:
        return stage
    return "ready" if bool(row.get("is_ready")) else "not_ready"


def _merge_connector_row(base: dict[str, Any], active: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key in (
        "connector_instance_id",
        "selected_auth_mode",
        "is_connected",
        "is_ready",
        "status",
        "status_message",
        "expires_at",
        "readiness",
    ):
        if key in active:
            merged[key] = active[key]
    merged["_connection_checked"] = True
    return merged


async def _load_catalog(context: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    rows = [dict(item) for item in connector_registry.list_available() if isinstance(item, dict)]
    warnings: list[str] = []
    db = context.get("db")
    user_id = _resolve_user_id(context)

    if db is None or user_id is None:
        for row in rows:
            row["_connection_checked"] = str(row.get("auth_mode") or "").strip().lower() == "none"
        return rows, warnings

    try:
        active_rows = await connector_registry.list_active(db, user_id)
    except Exception:
        for row in rows:
            row["_connection_checked"] = str(row.get("auth_mode") or "").strip().lower() == "none"
        warnings.append("connector connection state could not be checked")
        return rows, warnings

    active_by_id = {
        str(item.get("id") or "").strip(): item
        for item in active_rows
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    merged_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        connector_id = str(row.get("id") or "").strip()
        seen.add(connector_id)
        active = active_by_id.get(connector_id)
        if active is not None:
            merged_rows.append(_merge_connector_row(row, active))
        else:
            row["_connection_checked"] = True
            merged_rows.append(row)
    for connector_id, active in active_by_id.items():
        if connector_id not in seen:
            custom = dict(active)
            custom["_connection_checked"] = True
            merged_rows.append(custom)
    return merged_rows, warnings


async def _load_user_tool_names(context: dict[str, Any]) -> set[str]:
    db = context.get("db")
    user_id = _resolve_user_id(context)
    if db is None or user_id is None:
        return set()
    try:
        from kait_os_main.crud.user import crud_user_tools

        tools = await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True)
    except Exception:
        return set()
    return {
        str(getattr(tool, "name", "") or "").strip()
        for tool in tools
        if str(getattr(tool, "name", "") or "").strip()
    }


def _dynamic_mcp(row: dict[str, Any], config: dict[str, Any] | None) -> bool:
    if row.get("connector_type") != "mcp":
        return False
    if config is None:
        return connector_registry.is_user_defined(str(row.get("id") or ""))
    if not isinstance(config, dict) or config.get("connector_type") != "mcp":
        return False
    # Never use discovery as a fallback for explicit, empty or malformed action policy.
    metadata = config.get("metadata", {})
    surface = metadata.get("capability_surface", {}) if isinstance(metadata, dict) else None
    return isinstance(surface, dict) and "actions" not in surface


def _visible_mcp_registration(tool: Any, owner: UUID, connector_id: str) -> bool:
    from kait_os_main.services.connector_handlers.tool_reconcile import validate_connector_provenance
    from kait_os_main.tools.tool_visibility import is_public_tool_manual

    definition = tool.definition
    if tool.user_id != owner or not isinstance(definition, dict) or not is_public_tool_manual(definition):
        return False
    metadata, provider = definition.get("metadata"), definition.get("tool_provider")
    if not isinstance(metadata, dict) or not isinstance(provider, dict) or provider.get("provider_type") != "mcp":
        return False
    if metadata.get("connector_id") != connector_id or metadata.get("source") != "connector":
        return False
    config = provider.get("config")
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    original = metadata.get("original_tool_name")
    if not isinstance(servers, dict) or set(servers) != {connector_id} or not isinstance(original, str):
        return False
    if config.get("target_tool_name") != original or definition.get("name") != tool.name:
        return False
    descriptor = metadata.get("mcp_descriptor")
    raw_meta = descriptor.get("_meta") if isinstance(descriptor, dict) else None
    raw_ui = raw_meta.get("ui") if isinstance(raw_meta, dict) else None
    for app in (metadata.get("tool_app"), raw_ui):
        if app is None:
            continue
        if not isinstance(app, dict):
            return False
        visibility = app.get("visibility")
        if visibility is not None and (not isinstance(visibility, list) or "model" not in visibility):
            return False
    return validate_connector_provenance(
        definition, connector_id=connector_id, connector_type="mcp", original_tool_name=original,
    )


async def _registered_mcp_inventory(
    context: dict[str, Any], connector_id: str, bound_tools: set[str],
) -> dict[str, Any]:
    """Read only active, visible local registrations. Never probe servers or mint action IDs."""
    from kait_os_main.crud.user import crud_user_tools

    owner, db = _resolve_user_id(context), context.get("db")
    unknown = {"status": "not_checked", "remote_discovery": "not_checked"}
    if owner is None or db is None:
        return unknown
    try:
        tools = await crud_user_tools.get_user_tools(db, user_id=owner, connector_id=connector_id, is_active=True)
    except Exception:
        return {**unknown, "reason_code": "registration_lookup_failed"}
    names = sorted(tool.name for tool in tools if _visible_mcp_registration(tool, owner, connector_id))
    return {
        "status": "checked",
        "scope": "active_visible_registrations",
        "remote_discovery": "not_checked",
        "registered_count": len(names),
        "truncated": len(names) > _MAX_LIMIT,
        "tools": [
            {"name": name, "binding": "bound" if name in bound_tools else "unbound"}
            for name in names[:_MAX_LIMIT]
        ],
    }


def _resolve_system_tool_name(tool_name: str) -> str | None:
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry
        from kait_os_main.tools.tool_visibility import is_public_tool_metadata

        resolved = lazy_registry.resolve_tool_name(tool_name)
        metadata = lazy_registry.metadata_registry.get(resolved or "")
        if resolved and metadata is not None and is_public_tool_metadata(metadata):
            return resolved
    except Exception:
        return None
    return None


def _extract_primary_actions(
    connector_id: str,
    config: dict[str, Any] | None,
    user_tool_names: set[str],
) -> tuple[list[dict[str, Any]], str | None]:
    metadata = config.get("metadata") if isinstance(config, dict) else None
    surface = metadata.get("capability_surface") if isinstance(metadata, dict) else None
    raw_actions = surface.get("actions") if isinstance(surface, dict) else None
    if not isinstance(raw_actions, list):
        return [], "unsupported_connector_surface"

    actions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_tools: set[str] = set()
    for raw in raw_actions:
        if not isinstance(raw, dict) or str(raw.get("presentation") or "").strip().lower() != "primary":
            continue
        action_id = str(raw.get("id") or "").strip()
        tool_name = str(raw.get("tool") or "").strip()
        if not action_id or not tool_name or action_id in seen_ids or tool_name in seen_tools:
            return [], "unsupported_connector_surface"
        seen_ids.add(action_id)
        seen_tools.add(tool_name)

        resolved_tool_name = _resolve_system_tool_name(tool_name)
        if resolved_tool_name is None and tool_name in user_tool_names:
            resolved_tool_name = tool_name
        actions.append(
            {
                "id": action_id,
                "label": str(raw.get("label") or action_id.replace("_", " ").title()).strip(),
                "description": str(raw.get("description") or "").strip(),
                "risk": str(raw.get("risk") or "unknown").strip().lower(),
                "_tool_name": resolved_tool_name or tool_name,
                "_registered": resolved_tool_name is not None,
            }
        )

    if not actions:
        return [], "unsupported_connector_surface"
    if any(not action["_registered"] for action in actions):
        return actions, "registration_required"
    return actions, None


async def _load_processor_tools(
    context: dict[str, Any],
    processor_id: str | None,
) -> tuple[set[str] | None, str | None, str | None]:
    if context.get("db") is None:
        return None, None, "processor state could not be checked"

    from .binding import get_processor_tools

    payload: dict[str, Any] = {}
    if processor_id:
        payload["processor_id"] = processor_id
    env = await get_processor_tools(payload, context)
    ok, data, _error_code, error_message = unwrap_toolsmith_data(env)
    if not ok or not isinstance(data, dict):
        return None, None, error_message or "processor state could not be checked"

    raw_tools = data.get("tools") if isinstance(data.get("tools"), list) else []
    tool_names: set[str] = set()
    for item in raw_tools:
        if isinstance(item, str) and item.strip():
            tool_names.add(item.strip())
        elif isinstance(item, dict) and str(item.get("name") or "").strip():
            tool_names.add(str(item.get("name")).strip())
    resolved_processor_id = str(data.get("processor_id") or processor_id or "").strip() or None
    return tool_names, resolved_processor_id, None


def _binding_state(actions: list[dict[str, Any]], bound_tools: set[str] | None) -> str:
    if bound_tools is None or not actions:
        return "not_checked"
    mapped = {str(action.get("_tool_name") or "") for action in actions if action.get("_registered")}
    if not mapped:
        return "not_checked"
    bound_count = len(mapped & bound_tools)
    if bound_count == 0:
        return "none"
    if bound_count == len(mapped):
        return "all"
    return "partial"


def _next_action(*, surface_status: str, connection_state: str, binding_state: str) -> str:
    if surface_status == "unsupported_connector_surface":
        return "inspect_connector_definition"
    if surface_status == "registration_required":
        return "register_connector_tools"
    if connection_state in {"disconnected", "expired", "error", "not_checked"}:
        return "connect_or_verify_connector"
    if binding_state == "none":
        return "bind_connector_action"
    if binding_state in {"partial", "not_checked"}:
        return "inspect_connector_actions"
    return "use_connector_action"


def _project_action(action: dict[str, Any], bound_tools: set[str] | None) -> dict[str, Any]:
    if bound_tools is None or not action.get("_registered"):
        binding = "not_checked"
    else:
        binding = "bound" if action.get("_tool_name") in bound_tools else "unbound"
    return {
        "id": action.get("id"),
        "label": action.get("label"),
        "description": action.get("description"),
        "risk": action.get("risk"),
        "availability": "ready" if action.get("_registered") else "registration_required",
        "binding": binding,
    }


def _project_connector(
    row: dict[str, Any],
    actions: list[dict[str, Any]],
    surface_status: str | None,
    bound_tools: set[str] | None,
    *,
    detailed: bool,
) -> dict[str, Any]:
    connection_state = _connection_state(row)
    binding_state = _binding_state(actions, bound_tools)
    normalized_surface = surface_status or "ready"
    payload: dict[str, Any] = {
        "id": str(row.get("id") or "").strip(),
        "name": str(row.get("display_name") or row.get("id") or "").strip(),
        "description": str(row.get("description") or "").strip(),
        "type": str(row.get("connector_type") or "unknown").strip().lower(),
        "readiness": _readiness_state(row),
        "connection": connection_state,
        "surface": normalized_surface,
        "action_count": len(actions),
        "binding": binding_state,
        "next_action": _next_action(
            surface_status=normalized_surface,
            connection_state=connection_state,
            binding_state=binding_state,
        ),
    }
    availability = row.get("availability") if isinstance(row.get("availability"), dict) else {}
    availability_status = str(availability.get("status") or "").strip()
    if availability_status:
        payload["availability"] = availability_status
    if detailed:
        payload["actions"] = [_project_action(action, bound_tools) for action in actions]
        readiness = row.get("readiness") if isinstance(row.get("readiness"), dict) else {}
        if isinstance(readiness.get("warnings"), list) and readiness.get("warnings"):
            payload["warnings"] = [str(item) for item in readiness["warnings"] if str(item).strip()]
    return payload


def _find_connector(rows: list[dict[str, Any]], connector_id: str) -> dict[str, Any] | None:
    for row in rows:
        if str(row.get("id") or "").strip() == connector_id:
            return row
    return None


async def _handle_list(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    try:
        limit = _normalize_limit(params.get("limit"))
    except ValueError as exc:
        return _validation_error(
            str(exc),
            field="limit",
            expected=f"integer 1..{_MAX_LIMIT}",
            received=params.get("limit"),
            hint=f"limit을 1 이상 {_MAX_LIMIT} 이하 정수로 지정하세요.",
        )

    rows, warnings = await _load_catalog(context)
    user_tool_names = await _load_user_tool_names(context)
    bound_tools, processor_id, processor_warning = await _load_processor_tools(
        context,
        str(params.get("processor_id") or "").strip() or None,
    )
    if processor_warning:
        warnings.append(processor_warning)

    query = str(params.get("query") or "").strip().lower()
    projected: list[dict[str, Any]] = []
    for row in rows:
        searchable = " ".join(
            str(row.get(key) or "") for key in ("id", "display_name", "description", "connector_type")
        ).lower()
        if query and query not in searchable:
            continue
        connector_id = str(row.get("id") or "").strip()
        config = connector_registry.get_config_safe(connector_id)
        actions, surface_status = _extract_primary_actions(connector_id, config, user_tool_names)
        item = _project_connector(row, actions, surface_status, bound_tools, detailed=False)
        if _dynamic_mcp(row, config):
            item["next_action"] = (
                "inspect_registered_tools" if item["connection"] == "connected" else "connect_or_verify_connector"
            )
        projected.append(item)

    projected.sort(key=lambda item: (item.get("type") != "native", str(item.get("name") or "").lower()))
    total_count = len(projected)
    return {
        "action": "list",
        "connectors": projected[:limit],
        "count": min(total_count, limit),
        "total_count": total_count,
        "processor_id": processor_id,
        "truncated": total_count > limit,
        "warnings": list(dict.fromkeys(warnings)),
    }


async def resolve_declared_connector_actions(
    context: dict[str, Any],
    connector_id: str,
) -> dict[str, Any]:
    """Public read-only resolver: a connector's declared primary actions and readiness.

    Same catalog/surface owners as ``inspect`` (``_load_catalog``,
    ``_extract_primary_actions``), with no binding or mutation. Used by the
    subagent worker spawn to validate a definition's connector action scopes
    against what the connector actually declares.
    """
    normalized_id = str(connector_id or "").strip()
    rows, warnings = await _load_catalog(context)
    row = _find_connector(rows, normalized_id)
    if row is None:
        return {"connector_id": normalized_id, "found": False, "actions": [], "warnings": warnings}
    user_tool_names = await _load_user_tool_names(context)
    actions, surface_status = _extract_primary_actions(
        normalized_id,
        connector_registry.get_config_safe(normalized_id),
        user_tool_names,
    )
    return {
        "connector_id": normalized_id,
        "found": True,
        "connection_state": _connection_state(row),
        "readiness_state": _readiness_state(row),
        "surface_status": surface_status,
        "connector_instance_id": str(row.get("connector_instance_id") or row.get("instance_id") or "") or None,
        "actions": [
            {"id": str(action.get("id") or ""), "tool_name": str(action.get("_tool_name") or "")}
            for action in actions
            if isinstance(action, dict)
        ],
        "warnings": warnings,
    }


async def _inspect_connector(
    connector_id: str,
    params: dict[str, Any],
    context: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None, set[str] | None, str | None, list[str]]:
    rows, warnings = await _load_catalog(context)
    row = _find_connector(rows, connector_id)
    if row is None:
        return None, [], "connector_not_found", None, None, warnings
    config = connector_registry.get_config_safe(connector_id)
    dynamic = _dynamic_mcp(row, config)
    user_tool_names = set() if dynamic else await _load_user_tool_names(context)
    actions, surface_status = _extract_primary_actions(connector_id, config, user_tool_names)
    row = {**row, "_dynamic_mcp": dynamic}
    bound_tools, processor_id, processor_warning = await _load_processor_tools(
        context,
        str(params.get("processor_id") or "").strip() or None,
    )
    if processor_warning:
        warnings.append(processor_warning)
    return row, actions, surface_status, bound_tools, processor_id, warnings


async def _handle_inspect(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    connector_id = str(params.get("connector_id") or "").strip()
    if not connector_id:
        return _validation_error(
            "connector_id is required for inspect action",
            field="connector_id",
            expected="non-empty string",
            received=params.get("connector_id"),
            hint="inspect 액션에서는 connector_id를 지정하세요.",
        )

    row, actions, surface_status, bound_tools, processor_id, warnings = await _inspect_connector(
        connector_id,
        params,
        context,
    )
    if row is None:
        return _reason_error(
            f"Connector '{connector_id}' was not found",
            reason_code="connector_not_found",
            connector_id=connector_id,
            error_code=TS_TOOL_NOT_FOUND,
            next_action="list_connectors",
        )
    connector = _project_connector(row, actions, surface_status, bound_tools, detailed=True)
    if row.get("_dynamic_mcp"):
        inventory: dict[str, Any] = {"status": "not_checked", "remote_discovery": "not_checked"}
        next_action = "connect_or_verify_connector"
        if connector["connection"] == "connected":
            next_action = "verify_tool_registration"
            if bound_tools is not None and processor_id:
                inventory = await _registered_mcp_inventory(context, connector_id, bound_tools)
                if inventory["status"] == "checked":
                    next_action = "review_registered_tools" if inventory["registered_count"] else "discover_connector_tools"
        connector.update(mcp_inventory=inventory, next_action=next_action)
    return {
        "action": "inspect",
        "connector": connector,
        "processor_id": processor_id,
        "warnings": list(dict.fromkeys(warnings)),
    }


async def _handle_mutation(params: dict[str, Any], context: dict[str, Any], *, action: str) -> dict[str, Any]:
    connector_id = str(params.get("connector_id") or "").strip()
    connector_action = str(params.get("connector_action") or "").strip()
    if not connector_id:
        return _validation_error(
            f"connector_id is required for {action} action",
            field="connector_id",
            expected="non-empty string",
            received=params.get("connector_id"),
            hint=f"{action} 액션에서는 connector_id를 지정하세요.",
        )
    if not connector_action:
        return _validation_error(
            f"connector_action is required for {action} action",
            field="connector_action",
            expected="non-empty string",
            received=params.get("connector_action"),
            hint=f"{action} 액션에서는 inspect 결과의 action id를 connector_action으로 지정하세요.",
        )

    row, actions, surface_status, bound_tools, processor_id, _warnings = await _inspect_connector(
        connector_id,
        params,
        context,
    )
    if row is None:
        return _reason_error(
            f"Connector '{connector_id}' was not found",
            reason_code="connector_not_found",
            connector_id=connector_id,
            connector_action=connector_action,
            error_code=TS_TOOL_NOT_FOUND,
            next_action="list_connectors",
        )
    if surface_status == "unsupported_connector_surface":
        return _reason_error(
            f"Connector '{connector_id}' does not declare a bindable primary action surface",
            reason_code="unsupported_connector_surface",
            connector_id=connector_id,
            connector_action=connector_action,
            next_action="inspect_connector_definition",
        )
    if surface_status == "registration_required":
        return _reason_error(
            f"Connector '{connector_id}' has actions that are not registered as executable tools",
            reason_code="registration_required",
            connector_id=connector_id,
            connector_action=connector_action,
            error_code=TS_TOOL_NOT_FOUND,
            next_action="register_connector_tools",
        )

    selected = next((item for item in actions if item.get("id") == connector_action), None)
    if selected is None:
        return _reason_error(
            f"Connector action '{connector_action}' was not found for '{connector_id}'",
            reason_code="connector_action_not_found",
            connector_id=connector_id,
            connector_action=connector_action,
            error_code=TS_TOOL_NOT_FOUND,
            next_action="inspect_connector_actions",
        )

    connection_state = _connection_state(row)
    if action == "bind" and connection_state != "connected":
        return _reason_error(
            f"Connector '{connector_id}' must be connected before binding its actions",
            reason_code="connection_required",
            connector_id=connector_id,
            connector_action=connector_action,
            next_action="connect_or_verify_connector",
            connection_state=connection_state,
        )

    from .binding import bind_tool_to_processor, unbind_tool_from_processor

    binding_payload: dict[str, Any] = {
        "tool_name": selected["_tool_name"],
        "connector_id": connector_id,
    }
    requested_processor_id = str(params.get("processor_id") or "").strip()
    if requested_processor_id:
        binding_payload["processor_id"] = requested_processor_id
    operation = bind_tool_to_processor if action == "bind" else unbind_tool_from_processor
    env = await operation(binding_payload, context)
    ok, data, error_code, error_message = unwrap_toolsmith_data(env)
    if not ok or not isinstance(data, dict):
        return _reason_error(
            error_message or f"Failed to {action} connector action",
            reason_code=f"{action}_failed",
            connector_id=connector_id,
            connector_action=connector_action,
            error_code=error_code or TS_INTERNAL_ERROR,
            next_action="inspect_connector_actions",
        )

    raw_bound_tools = data.get("bound_tools") if isinstance(data.get("bound_tools"), list) else []
    resulting_bound_tools = {str(name).strip() for name in raw_bound_tools if str(name).strip()}
    noop_key = "already_bound" if action == "bind" else "already_unbound"
    changed = not bool(data.get(noop_key, False))
    return {
        "action": action,
        "connector_id": connector_id,
        "connector_action": connector_action,
        "processor_id": str(data.get("processor_id") or processor_id or requested_processor_id or "").strip() or None,
        "status": "bound" if action == "bind" else "unbound",
        "changed": changed,
        "binding": _binding_state(actions, resulting_bound_tools),
    }


@toolsmith_public_handler(default_error_code=TS_INTERNAL_ERROR)
async def connector_tools(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    params = dict(params or {})
    context = get_context_with_fallback(context)
    action = str(params.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        return {
            "error": "action must be one of list|inspect|bind|unbind",
            "error_code": TS_VALIDATION_FAILED,
            "allowed_actions": list(_ACTIONS),
        }

    unsupported = sorted(str(key) for key in params if key not in _ACTION_FIELDS[action])
    if unsupported:
        return {
            "error": f"unsupported arguments for connector_tools action '{action}': {', '.join(unsupported)}",
            "error_code": TS_VALIDATION_FAILED,
            "unsupported_fields": unsupported,
            "allowed_fields": sorted(_ACTION_FIELDS[action]),
            "hint": "Send only fields owned by the selected action.",
        }

    if action == "list":
        return await _handle_list(params, context)
    if action == "inspect":
        return await _handle_inspect(params, context)
    return await _handle_mutation(params, context, action=action)


__all__ = ["connector_tools"]
