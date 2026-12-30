"""Helpers for MCP tool registration/update sync."""

from __future__ import annotations

from typing import Any, cast

from kait_os_main.config.tool_output_type import DEFAULT_TOOL_OUTPUT_TYPE
from kait_os_main.services.connector_handlers.tool_reconcile import attach_connector_provenance
from kait_os_main.utils.json_utils import clone_json_value


def build_registered_tool_update(
    *,
    existing: Any,
    connector_id: str,
    normalized_server_config: dict[str, Any],
    tool_info: dict[str, Any],
    tool_payload: Any,
    resource_uri: str | None,
    visibility: list[str] | None,
) -> tuple[dict[str, Any], str | None, str, bool]:
    existing_def = cast(dict[str, Any], clone_json_value(existing.definition or {}))
    existing_metadata = (existing.definition or {}).get("metadata", {})
    provider = existing_def.setdefault("tool_provider", {})
    provider["provider_type"] = "mcp"
    config_dict = provider.setdefault("config", {})

    needs_update = False
    desired_mcp_servers = {connector_id: clone_json_value(normalized_server_config)}
    if config_dict.get("mcpServers") != desired_mcp_servers:
        config_dict["mcpServers"] = desired_mcp_servers
        needs_update = True

    desired_target = tool_info.get("name")
    current_target = config_dict.get("target_tool_name")
    if desired_target and current_target != desired_target:
        config_dict["target_tool_name"] = desired_target
        needs_update = True

    desired_output_type = "app" if resource_uri else DEFAULT_TOOL_OUTPUT_TYPE
    metadata = existing_def.setdefault("metadata", {})
    metadata["connector_id"] = connector_id
    metadata["original_tool_name"] = tool_info.get("name")
    metadata["source"] = "connector"
    metadata["mcp_descriptor"] = clone_json_value(tool_info)
    metadata["output_type"] = desired_output_type
    if metadata.pop("server_config", None) is not None:
        needs_update = True
    if resource_uri:
        tool_app_meta: dict[str, Any] = {"resource_uri": resource_uri}
        if visibility:
            tool_app_meta["visibility"] = visibility
        metadata["tool_app"] = clone_json_value(tool_app_meta)
    else:
        metadata.pop("tool_app", None)
        metadata.pop("mcp_app", None)

    desired_description = tool_payload.description
    desired_definition = tool_payload.definition or {}
    if connector_id in {"unreal_engine", "canva"}:
        desired_risk = desired_definition.get("metadata", {}).get("risk_level", "high")
        if metadata.get("risk_level") != desired_risk:
            metadata["risk_level"] = desired_risk
            needs_update = True
    desired_inputs = cast(dict[str, Any], clone_json_value(desired_definition.get("inputs") or {}))
    desired_outputs = cast(dict[str, Any], clone_json_value(desired_definition.get("outputs") or {}))

    if (existing.definition or {}).get("metadata", {}).get("connector_id") != connector_id:
        needs_update = True
    if existing.output_type != desired_output_type:
        needs_update = True
    if existing.description != desired_description:
        needs_update = True
    if existing_def.get("description") != desired_definition.get("description"):
        existing_def["description"] = desired_definition.get("description")
        needs_update = True
    if existing_def.get("inputs") != desired_inputs:
        existing_def["inputs"] = desired_inputs
        needs_update = True
    if existing_def.get("outputs") != desired_outputs:
        existing_def["outputs"] = desired_outputs
        needs_update = True
    if existing_metadata.get("tool_app") != metadata.get("tool_app"):
        needs_update = True
    if existing_metadata.get("mcp_app") != metadata.get("mcp_app"):
        needs_update = True
    if existing_metadata.get("output_type") != metadata.get("output_type"):
        needs_update = True
    if existing_metadata.get("mcp_descriptor") != metadata.get("mcp_descriptor"):
        needs_update = True

    previous_provenance = existing_metadata.get("connector_provenance")
    attach_connector_provenance(
        existing_def,
        connector_id=connector_id,
        connector_type="mcp",
        original_tool_name=str(tool_info.get("name") or ""),
    )
    if previous_provenance != metadata.get("connector_provenance"):
        needs_update = True

    return existing_def, desired_description, desired_output_type, needs_update
