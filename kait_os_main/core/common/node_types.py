"""Node type normalization helpers. Moved to L0 to break dependency cycles."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeAlias

from kait_os_main.core.common.enums import NodeType

# Owned graph-node type-discovery surface.  This helper only needs read-only
# access to a small set of discriminator keys, so callers pass any mapping-like
# node payload without widening the L0 helper signature to raw dict/object debt.
GraphNodeTypePayload: TypeAlias = Mapping[str, object]

_NODE_TYPE_ALIASES: dict[NodeType, set[str]] = {
    NodeType.PROCESSOR: {"processor", "processor_node", "processornode"},
    NodeType.LLM: {"llm", "llm_node"},
    NodeType.TOOL: {"tool", "tool_node"},
    NodeType.SMART_UNIT: {"smart_unit", "smartunit"},
    NodeType.MERGE: {"merge", "merge_node", "aggregator_node", "join_node"},
    NodeType.SCRIPT: {"script", "script_node"},
    NodeType.API: {"api", "api_node", "http_node", "request_node"},
    NodeType.SUBGRAPH: {"subgraph", "subgraph_node", "pipeline_node", "nested_graph_node"},
    NodeType.HITL: {"hitl", "hitl_node", "human_node", "approval_node"},
    NodeType.SANDBOX: {"sandbox", "sandbox_node"},
    NodeType.INPUT: {"input", "input_node"},  # 사용자 입력 노드
    NodeType.NOTE: {"note", "note_node", "memo", "comment"},  # 메모 노드
    NodeType.OUTPUT: {"output", "output_node"},  # 출력 노드
    NodeType.OUTPUT_GATE: {"outputgate"},  # 출력 게이트
}


def _resolve_alias(value: str) -> NodeType | None:
    if not value:
        return None
    value = value.lower()
    for node_type, aliases in _NODE_TYPE_ALIASES.items():
        if value in aliases:
            return node_type
    return None


def resolve_node_type(node_data: GraphNodeTypePayload) -> NodeType | None:
    """Normalize graph node type (including deprecated aliases and auto-detection)."""
    raw_type = str(node_data.get("type") or "").strip().lower()
    resolved = _resolve_alias(raw_type)
    if resolved:
        return resolved

    processor_id = node_data.get("processor_id")
    if processor_id and not raw_type:
        return NodeType.PROCESSOR

    if raw_type:
        return None

    # Auto-detect graph-only nodes when type is missing.
    tool_name = node_data.get("tool_name") or node_data.get("toolName")
    config_candidate = node_data.get("config")
    config = config_candidate if isinstance(config_candidate, Mapping) else {}
    if tool_name or (config.get("tool_name") or config.get("tool_args")):
        return NodeType.TOOL

    if (
        node_data.get("model_name")
        or node_data.get("model")
        or node_data.get("provider")
        or node_data.get("llm_config")
    ):
        return NodeType.LLM

    return None


def canonical_node_type(node_data: GraphNodeTypePayload) -> str | None:
    """Return the canonical node type string if resolvable."""
    resolved = resolve_node_type(node_data)
    return resolved.value if resolved else None


_CANONICAL_GRAPH_TYPES: dict[NodeType, str] = {
    NodeType.LLM: "llm_node",
    NodeType.TOOL: "tool_node",
    NodeType.API: "api_node",
    NodeType.SCRIPT: "script_node",
    NodeType.MERGE: "merge_node",
    NodeType.SUBGRAPH: "subgraph_node",
    NodeType.HITL: "hitl_node",
    NodeType.PROCESSOR: "processor",
    NodeType.SANDBOX: "sandbox_node",
    NodeType.INPUT: "input_node",
    NodeType.NOTE: "note_node",
    NodeType.OUTPUT: "output",
    NodeType.OUTPUT_GATE: "outputgate",
}

_META_NODE_TYPES = {"input", "inputgate", "output", "outputgate", "output_node"}


def canonical_graph_node_type(node_data: GraphNodeTypePayload | str) -> str | None:
    """Return canonical graph node type strings (llm_node/tool_node/etc)."""
    if isinstance(node_data, Mapping):
        raw_type = node_data.get("type")
        if isinstance(raw_type, str):
            raw_type = raw_type.strip().lower()
        else:
            raw_type = None
    else:
        raw_type = node_data.strip().lower()

    if raw_type in _META_NODE_TYPES:
        return raw_type

    if raw_type and raw_type.startswith("sandbox_"):
        return "sandbox_node"

    resolved = resolve_node_type(node_data if isinstance(node_data, Mapping) else {"type": raw_type})
    if resolved is None and raw_type:
        resolved = resolve_node_type({"type": raw_type})
    if resolved is None:
        return None

    return _CANONICAL_GRAPH_TYPES.get(resolved, resolved.value)
