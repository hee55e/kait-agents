from __future__ import annotations

from typing import Any, NotRequired, Required, TypedDict


class OutputSegmentDict(TypedDict, total=False):
    """OutputSegment as TypedDict (mirrors Pydantic model)."""

    type: Required[str]  # content, tool_call, thinking, error, etc.
    content: Any
    style: NotRequired[str]
    processor_name: NotRequired[str]
    node_id: NotRequired[str]
    step: NotRequired[int]
    persist: NotRequired[bool]
    metadata: NotRequired[dict[str, Any]]


__all__ = [
    "OutputSegmentDict",
]

