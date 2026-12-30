from __future__ import annotations

from typing import TYPE_CHECKING, NotRequired, TypeAlias, TypedDict

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.utils.json_utils import JSONValue

if TYPE_CHECKING:
    from kait_os_main.schemas.message import Message as ChatMessage

ExecutionMetadata: TypeAlias = dict[str, JSONValue]
ProcessorConfigPayload: TypeAlias = dict[str, JSONValue]
ToolArguments: TypeAlias = dict[str, JSONValue]
ExecutionPayload: TypeAlias = UniversalContent | JSONValue
ToolActivityEntry: TypeAlias = dict[str, ExecutionPayload]


class ExecutionLogEntry(TypedDict, total=False):
    """Single execution log entry."""

    step: int
    node_id: str
    processor_name: str
    processor_type: str
    timestamp: str  # ISO format
    status: str  # "started", "completed", "failed"
    output: ExecutionPayload
    error: NotRequired[str]
    metadata: NotRequired[ExecutionMetadata]


class ProcessorMetadata(TypedDict, total=False):
    """Processor execution metadata (stored in ExecutionContext)."""

    processor_name: str
    processor_id: str
    step: int
    output: ExecutionPayload
    tool_activity: NotRequired[list[ToolActivityEntry]]
    config: NotRequired[ProcessorConfigPayload]
    metadata: NotRequired[ExecutionMetadata]


class ToolExecutionResult(TypedDict, total=False):
    """Result of a single tool execution."""

    tool_call_id: str
    tool_name: str
    tool_args: ToolArguments
    result: ExecutionPayload
    status: str  # "success", "error", "cancelled"
    error: NotRequired[str]
    execution_time_ms: NotRequired[int]


class PromptProjectionState(TypedDict, total=False):
    """Trim projection cache state for provider prompt reuse.

    Single-owner mutable state: created empty by the recursion loop runner and
    mutated by ``provider_prompt_projection`` at pipeline-selected store/reset
    boundaries (successful trim, source drift/overflow retry). ``source_signature`` and
    ``config_signature`` hold opaque snapshot tuples that are only compared for
    equality — see the 2026-07-03 trim projection cache receipt for the
    snapshot-vs-view semantics.
    """

    source_count: int
    source_ids: tuple[int, ...]
    source_signature: tuple[object, ...]
    messages: list[ChatMessage]
    config_signature: tuple[object, ...]
    model_name: str
    prompt_budget: int | None
    total_tokens: int | None


__all__ = [
    "ExecutionLogEntry",
    "ProcessorMetadata",
    "PromptProjectionState",
    "ToolExecutionResult",
]
