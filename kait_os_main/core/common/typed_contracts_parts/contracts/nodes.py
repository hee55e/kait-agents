from __future__ import annotations

from typing import Any, NotRequired, Required, TypedDict, Union


class NodeDataBase(TypedDict, total=False):
    """Base node data - common fields for all node types."""

    type: Required[str]  # Node type (llm_node, tool_node, processor_node, etc.)
    name: str  # Human-readable name
    label: str  # UI display label
    description: str  # Documentation

    # Response configuration
    response_segments: dict[str, Any]  # Segment output configuration

    # Edge connections (managed by GraphExecutor)
    edges: list[dict[str, Any]]  # Outgoing edges


class LLMNodeData(NodeDataBase):
    """Inline LLM node data - direct LLM configuration without processor reference."""

    llm_config: NotRequired[dict[str, Any]]  # Will be LLMConfig when typed
    system_prompt: NotRequired[str]
    model: NotRequired[str]
    temperature: NotRequired[float]
    max_tokens: NotRequired[int]
    tools: NotRequired[list[str]]
    allowed_tools: NotRequired[list[str]]  # Legacy alias (prefer tools)
    enable_tool_recursion: NotRequired[bool]
    max_iterations: NotRequired[int]


class ToolNodeData(NodeDataBase):
    """Tool node data - direct UTCP tool execution."""

    tool_name: str  # UTCP tool name
    tool_config: NotRequired[dict[str, Any]]  # Tool-specific configuration
    tool_args: NotRequired[dict[str, Any]]  # Tool input arguments (can use expressions)


class ProcessorNodeData(NodeDataBase):
    """Processor reference node - delegates to stored ProcessorUnit."""

    processor_id: str  # UUID reference to ProcessorUnit in DB
    processor_ref: NotRequired[str]  # Alternative: processor name reference


class HITLNodeData(NodeDataBase):
    """Human-in-the-loop node - requires human approval."""

    approval_mode: NotRequired[str]  # "inline", "blocking", "async"
    timeout: NotRequired[int]  # Timeout in seconds
    prompt: NotRequired[str]  # Prompt shown to human
    options: NotRequired[list[str]]  # Approval options


class ScriptNodeData(NodeDataBase):
    """Script execution node."""

    script_type: NotRequired[str]  # "python", "javascript", etc.
    code: NotRequired[str]  # Inline code
    script_path: NotRequired[str]  # Path to script file


class MergeNodeData(NodeDataBase):
    """Merge node - aggregates parallel branch outputs."""

    merge_strategy: NotRequired[str]  # "concat", "last", "first", "all"


class SubgraphNodeData(NodeDataBase):
    """Subgraph node - executes nested graph."""

    graph_id: NotRequired[str]  # Reference to another graph
    inline_graph: NotRequired[dict[str, Any]]  # Inline graph definition


class SandboxNodeData(NodeDataBase):
    """Sandbox code execution node."""

    language: NotRequired[str]  # "python", "javascript", etc.
    code: NotRequired[str]  # Code to execute
    timeout: NotRequired[int]  # Execution timeout


NodeData = Union[
    LLMNodeData,
    ToolNodeData,
    ProcessorNodeData,
    HITLNodeData,
    ScriptNodeData,
    MergeNodeData,
    SubgraphNodeData,
    SandboxNodeData,
    NodeDataBase,  # Fallback for unknown types
]


__all__ = [
    "NodeDataBase",
    "LLMNodeData",
    "ToolNodeData",
    "ProcessorNodeData",
    "HITLNodeData",
    "ScriptNodeData",
    "MergeNodeData",
    "SubgraphNodeData",
    "SandboxNodeData",
    "NodeData",
]

