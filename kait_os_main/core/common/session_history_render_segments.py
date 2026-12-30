from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TypeAlias

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.utils.json_utils import clone_json_value

JsonValue: TypeAlias = object
HistoryRow: TypeAlias = Mapping[str, JsonValue]
RenderSegment: TypeAlias = dict[str, JsonValue]


def _extract_history_row_role(row: HistoryRow) -> str:
    role = str(row.get("role") or "").strip().lower()
    sender_type = str(row.get("sender_type") or "").strip().lower()
    if role:
        return role
    if sender_type in {"assistant", "ai"}:
        return "assistant"
    if sender_type in {"tool", "function"}:
        return "tool"
    if sender_type == "system":
        return "system"
    if sender_type == "user":
        return "user"
    return sender_type or "unknown"


def _text_segment(text: JsonValue) -> list[RenderSegment]:
    normalized = str(text or "")
    return [{"type": "content", "text": normalized}] if normalized else []


def _unknown_segment(raw: JsonValue) -> list[RenderSegment]:
    return [{"type": "unknown", "raw": clone_json_value(raw)}] if raw else []


def _parse_tool_args(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return clone_json_value(value)


def _tool_call_segment_from_tool_call(tool_call: HistoryRow) -> RenderSegment:
    function_payload = tool_call.get("function") if isinstance(tool_call.get("function"), Mapping) else {}
    tool_call_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id")
    tool_name = function_payload.get("name") or tool_call.get("name") or tool_call.get("tool_name")
    tool_args = (
        function_payload.get("arguments")
        if function_payload
        else tool_call.get("input") or tool_call.get("args") or tool_call.get("tool_args")
    )
    segment: RenderSegment = {"type": "tool_call", "status": "running"}
    if tool_call_id:
        segment["tool_call_id"] = str(tool_call_id)
    if tool_name:
        segment["tool_name"] = str(tool_name)
    if tool_args is not None:
        segment["tool_args"] = _parse_tool_args(tool_args)
    return segment


def _tool_call_segment_from_content_part(part: HistoryRow) -> RenderSegment:
    segment: RenderSegment = {"type": "tool_call", "status": "running"}
    tool_call_id = part.get("id") or part.get("tool_use_id") or part.get("tool_call_id")
    if tool_call_id:
        segment["tool_call_id"] = str(tool_call_id)
    tool_name = part.get("name") or part.get("tool_name")
    if tool_name:
        segment["tool_name"] = str(tool_name)
    if part.get("input") is not None:
        segment["tool_args"] = clone_json_value(part.get("input"))
    return segment


def _content_part_to_segments(part: JsonValue) -> list[RenderSegment]:
    if isinstance(part, str):
        return _text_segment(part)
    if not isinstance(part, Mapping):
        return _unknown_segment(part)
    part_type = str(part.get("type") or "").strip().lower()
    if part_type == "text":
        return _text_segment(part.get("text"))
    if part_type == "thinking":
        text = str(part.get("text") or part.get("thinking") or "")
        return [{"type": "thinking", "text": text}] if text else []
    if part_type == "tool_use":
        return [_tool_call_segment_from_content_part(part)]
    return _unknown_segment(part)


def _tool_result_segment(row: HistoryRow) -> RenderSegment:
    segment: RenderSegment = {
        "type": "tool_output",
        "status": "completed",
        "result": clone_json_value(row.get("content")),
    }
    tool_call_id = row.get("tool_call_id") or row.get("tool_use_id") or row.get("id")
    if tool_call_id:
        segment["tool_call_id"] = str(tool_call_id)
    tool_name = row.get("name") or row.get("tool_name")
    if tool_name:
        segment["tool_name"] = str(tool_name)
    return segment


def _merge_segment(segments: list[RenderSegment], incoming: RenderSegment) -> list[RenderSegment]:
    if incoming.get("type") != "tool_output" or not incoming.get("tool_call_id"):
        return [*segments, incoming]
    for index, existing in enumerate(segments):
        if existing.get("type") == "tool_call" and existing.get("tool_call_id") == incoming.get("tool_call_id"):
            merged = {**existing, **incoming, "type": "tool_call"}
            return [*segments[:index], merged, *segments[index + 1 :]]
    return [*segments, incoming]


def _assistant_segments_from_content_and_tool_calls(
    content: JsonValue,
    tool_calls: JsonValue,
) -> list[RenderSegment]:
    segments: list[RenderSegment] = []
    for part in to_content_parts(content):
        for segment in _content_part_to_segments(part):
            segments = _merge_segment(segments, segment)
    if not any(segment.get("type") == SegmentType.TOOL_CALL for segment in segments) and isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if isinstance(tool_call, Mapping):
                segments = _merge_segment(segments, _tool_call_segment_from_tool_call(tool_call))
    return segments


def build_ordered_history_render_segments(row: HistoryRow) -> list[RenderSegment]:
    """Build the backend-owned ordered render tape for `/conversation/history` rows.

    UI clients should render this field directly and treat raw content/tool_calls/
    metadata as compatibility/debug material, not ordering authority.
    """
    metadata = row.get("message_metadata") if isinstance(row.get("message_metadata"), Mapping) else {}
    transcript = metadata.get("canonical_turn_transcript") if isinstance(metadata, Mapping) else None
    if isinstance(transcript, list) and transcript:
        segments: list[RenderSegment] = []
        for item in transcript:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role == "assistant":
                for segment in _assistant_segments_from_content_and_tool_calls(
                    item.get("content"),
                    item.get("tool_calls"),
                ):
                    segments = _merge_segment(segments, segment)
            elif role == "tool":
                segments = _merge_segment(segments, _tool_result_segment(item))
        if segments:
            return segments

    role = _extract_history_row_role(row)
    if role == "tool":
        return [_tool_result_segment(row)]
    if role == "assistant":
        return _assistant_segments_from_content_and_tool_calls(row.get("content"), row.get("tool_calls"))
    return []
