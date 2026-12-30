from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict

from kait_os_main.core.common.content import UniversalContent


class OutputSegmentStyle(TypedDict, total=False):
    """UI rendering hints for segment payloads."""

    collapsible: bool
    collapsed_by_default: bool
    syntax: str
    language: str
    icon: str
    color: str
    max_height: int
    scrollable: bool
    preset: str


class OutputSegment(TypedDict, total=False):
    """Normalized segment payload contract."""

    type: str
    content: UniversalContent

    persist: bool
    stream: bool

    timestamp: str
    step: int
    node_id: str
    processor_name: str
    group_id: str

    tool_call_id: str
    tool_name: str
    tool_args: dict[str, Any]
    is_success: bool
    error: str

    style: OutputSegmentStyle

