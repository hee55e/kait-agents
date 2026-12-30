from __future__ import annotations

import json
import re
from typing import Any

_DEFAULT_INPUT_SCHEMA = {"type": "object", "properties": {}, "required": []}


def _normalize_identifier(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", value)
    collapsed = re.sub(r"_+", "_", cleaned)
    return collapsed.strip("_")


def _build_utcp_name(mcp_server_name: str, tool_name: str) -> str:
    clean_server_name = _normalize_identifier(mcp_server_name)
    clean_tool_name = _normalize_identifier(tool_name)
    full_name = f"mcp_{clean_server_name}_{clean_tool_name}".lower()
    return _normalize_identifier(full_name)


def _build_nested_array_example(param_name: str, items_schema: dict[str, Any]) -> str | None:
    if items_schema.get("type") != "object" or "properties" not in items_schema:
        return None

    nested_example: dict[str, Any] = {}
    for nested_name, nested_schema in items_schema["properties"].items():
        nested_type = nested_schema.get("type", "string")
        if nested_type == "string":
            nested_example[nested_name] = f"<{nested_name} value>"
        elif nested_type == "number":
            nested_example[nested_name] = 0
        elif nested_type == "boolean":
            nested_example[nested_name] = True
    return f'"{param_name}": [{json.dumps(nested_example, ensure_ascii=False)}]'


def _build_param_examples(input_schema: dict[str, Any]) -> list[str]:
    examples: list[str] = []
    properties = input_schema.get("properties", {})
    if not isinstance(properties, dict):
        return examples

    for param_name, param_schema in properties.items():
        if not isinstance(param_schema, dict):
            continue
        param_type = param_schema.get("type", "any")

        if param_type == "array" and "items" in param_schema:
            nested_example = _build_nested_array_example(param_name, param_schema["items"])
            if nested_example:
                examples.append(nested_example)
            continue
        if param_type == "string":
            examples.append(f'"{param_name}": "<{param_name} value>"')
        elif param_type == "number":
            examples.append(f'"{param_name}": 0')
        elif param_type == "boolean":
            examples.append(f'"{param_name}": true')
        elif param_type == "object":
            examples.append(f'"{param_name}": {{}}')

    return examples


def _build_enhanced_description(tool_name: str, tool: dict[str, Any], input_schema: dict[str, Any]) -> str:
    original_desc = tool.get("description", f"MCP Tool: {tool_name}")
    param_examples = _build_param_examples(input_schema)
    if param_examples:
        example_params_str = ",\n  ".join(param_examples)
        return f"{original_desc}\n\nExample usage:\n{{\n  {example_params_str}\n}}"
    if not input_schema.get("properties"):
        return f"{original_desc}\n\nNo parameters required - just call the tool with empty object: {{}}"
    return original_desc


def _build_display_name(tool_name: str) -> str:
    return tool_name.replace("_", " ").replace("-", " ").title()


def build_utcp_tool_definition(mcp_server_name: str, tool: dict[str, Any], mcp_config: dict[str, Any]) -> dict[str, Any]:
    tool_name = tool["name"]
    input_schema = tool.get("inputSchema", _DEFAULT_INPUT_SCHEMA)
    return {
        "name": _build_utcp_name(mcp_server_name, tool_name),
        "display_name": _build_display_name(tool_name),
        "description": _build_enhanced_description(tool_name, tool, input_schema),
        "version": "1.0.0",
        "category": "mcp",
        "tags": ["mcp", mcp_server_name, "auto-generated"],
        "tool_provider": {
            "provider_type": "mcp",
            "config": {
                "mcpServers": {mcp_server_name: mcp_config},
                "target_tool_name": tool_name,
                # Legacy compatibility alias. Canonical owner is target_tool_name.
                "tool_name": tool_name,
            },
        },
        "inputs": input_schema,
        "outputs": {
            "type": "object",
            "properties": {"result": {"description": "Structured tool execution result"}},
        },
        "metadata": {
            "source": "mcp",
            "server": mcp_server_name,
            "connector_id": mcp_server_name,
            "connector_display_name": mcp_server_name.replace("_", " ").replace("-", " ").title(),
            "original_name": tool_name,
            "original_tool_name": tool_name,
            "auto_generated": True,
        },
    }
