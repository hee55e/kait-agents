"""MCP discovered-tool to UserTool payload conversion helpers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.services.connector_handlers.tool_reconcile import attach_connector_provenance
from kait_os_main.utils.json_utils import clone_json_value

if TYPE_CHECKING:
    from kait_os_main.schemas.user_tools import UserToolCreate

logger = logging.getLogger(__name__)


def extract_mcp_app_metadata(tool_info: dict[str, Any]) -> tuple[str | None, list[str] | None]:
    tool_meta = tool_info.get("_meta")
    if not isinstance(tool_meta, dict):
        return None, None

    ui_meta = tool_meta.get("ui")
    resource_uri: str | None = None
    visibility: list[str] | None = None

    if isinstance(ui_meta, dict):
        if isinstance(ui_meta.get("resourceUri"), str):
            candidate = ui_meta.get("resourceUri", "").strip()
            resource_uri = candidate or None
        raw_visibility = ui_meta.get("visibility")
        if isinstance(raw_visibility, list):
            normalized_visibility = [item.strip() for item in raw_visibility if isinstance(item, str) and item.strip()]
            visibility = list(dict.fromkeys(normalized_visibility)) or None

    if not resource_uri and isinstance(tool_meta.get("ui/resourceUri"), str):
        candidate = str(tool_meta.get("ui/resourceUri")).strip()
        resource_uri = candidate or None
    if not resource_uri and isinstance(tool_meta.get("openai/outputTemplate"), str):
        candidate = str(tool_meta.get("openai/outputTemplate")).strip()
        resource_uri = candidate or None

    return resource_uri, visibility


def build_mcp_user_tool_payload(
    *,
    connector_id: str,
    connector_config: dict[str, Any],
    server_config: dict[str, Any],
    tool_info: dict[str, Any],
) -> UserToolCreate | None:
    """Convert one discovered MCP tool descriptor to the persisted UserTool shape."""
    from kait_os_main.schemas.user_tools import UserToolCreate

    from ...registry import connector_registry

    normalized_server_config = normalize_mcp_server_config(server_config)
    tool_name_raw = tool_info.get("name")
    if not tool_name_raw:
        logger.warning("Skipping MCP tool without name for connector '%s'", connector_id)
        return None

    sanitized_tool_name = connector_registry.sanitize_tool_name(tool_name_raw)
    if connector_id.startswith("user-mcp-"):
        server_part = connector_id.replace("user-mcp-", "").rsplit("-", 1)[0].replace("-", "_")
        clean_server_name = connector_id.replace("user-mcp-", "").rsplit("-", 1)[0].replace("-", " ").title()
        display_name = f"{clean_server_name} · {tool_name_raw}"
    else:
        server_part = connector_id.replace("-", "_")
        display_name = f"{connector_config.get('display_name', connector_id)} · {tool_name_raw}"

    generated_name = f"{server_part}_{sanitized_tool_name}".lower()
    description = tool_info.get("description") or (
        f"MCP tool '{tool_name_raw}' from {connector_config.get('display_name', connector_id)}"
    )
    inputs = cast(
        dict[str, Any],
        clone_json_value(tool_info.get("inputSchema") or {"type": "object", "properties": {}, "required": []}),
    )
    outputs = cast(
        dict[str, Any],
        clone_json_value(
            tool_info.get("outputSchema")
            or {
                "type": "object",
                "properties": {"result": {"description": "Structured result payload from MCP tool"}},
            }
        ),
    )
    resource_uri, visibility = extract_mcp_app_metadata(tool_info)

    utcp_definition: dict[str, Any] = {
        "name": generated_name,
        "display_name": display_name,
        "description": description,
        "inputs": inputs,
        "outputs": outputs,
        "tool_provider": {
            "provider_type": "mcp",
            "config": {
                "mcpServers": {connector_id: clone_json_value(normalized_server_config)},
                "target_tool_name": tool_name_raw,
            },
        },
        "metadata": {
            "source": "connector",
            "connector_id": connector_id,
            "original_tool_name": tool_name_raw,
            "auto_generated": True,
            "mcp_descriptor": clone_json_value(tool_info),
        },
    }
    if connector_id == "canva":
        # Dynamic provider names/annotations are not local permission authority.
        # Even reads expose private designs; require the existing high-risk gate.
        utcp_definition["metadata"]["risk_level"] = "high"
    if connector_id == "unreal_engine":
        # Meta-dispatch and eager-mode tools can mutate/code-execute. Never
        # trust provider annotations to downgrade the local approval policy.
        utcp_definition["metadata"]["risk_level"] = (
            "safe" if tool_name_raw in {"list_toolsets", "describe_toolset"} else "high"
        )
    if resource_uri:
        mcp_app_meta: dict[str, Any] = {"resource_uri": resource_uri}
        if visibility:
            mcp_app_meta["visibility"] = visibility
        utcp_definition["metadata"]["tool_app"] = clone_json_value(mcp_app_meta)
        utcp_definition["metadata"]["output_type"] = "app"

    attach_connector_provenance(
        utcp_definition,
        connector_id=connector_id,
        connector_type="mcp",
        original_tool_name=str(tool_name_raw),
    )
    return UserToolCreate(
        name=generated_name,
        display_name=display_name,
        description=description,
        category=f"mcp_{connector_id.lower().replace('-', '_')}",
        definition=utcp_definition,
        tags=["connector", "mcp", connector_id],
        output_type="app" if resource_uri else None,
    )
