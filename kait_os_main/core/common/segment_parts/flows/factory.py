from __future__ import annotations

from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_parts.contracts.types import (
    OutputSegment,
    OutputSegmentStyle,
)
from kait_os_main.core.common.segment_parts.core.defaults import (
    canonicalize_segment_type_name,
    default_persist_for_type,
    default_stream_for_type,
    default_style_for_type,
)
from kait_os_main.core.common.segment_parts.validators.models import OutputSegmentModel
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.common.timestamps import utc_now_iso


def create_segment(
    segment_type: str | SegmentType,
    content: Any,
    *,
    persist: bool | None = None,
    stream: bool | None = None,
    step: int | None = None,
    node_id: str | None = None,
    processor_name: str | None = None,
    group_id: str | None = None,
    style: OutputSegmentStyle | None = None,
    use_preset_style: bool = True,
    **kwargs: Any,
) -> OutputSegment:
    """Create a normalized OutputSegment payload."""
    stype = canonicalize_segment_type_name(segment_type)
    if not stype:
        raise ValueError("segment_type must be a non-empty string")

    if persist is None:
        persist = default_persist_for_type(stype)
    if stream is None:
        stream = default_stream_for_type(stype)

    segment: OutputSegment = {
        "type": stype,
        "content": ensure_ucf(content),
        "persist": persist,
        "stream": stream,
        "timestamp": utc_now_iso(),
    }

    if step is not None:
        segment["step"] = step
    if node_id:
        segment["node_id"] = node_id
    if processor_name:
        segment["processor_name"] = processor_name
    if group_id:
        segment["group_id"] = group_id

    if style:
        segment["style"] = style
    elif use_preset_style:
        preset_style = default_style_for_type(stype)
        if preset_style:
            segment["style"] = preset_style

    for key, value in kwargs.items():
        if value is not None:
            segment[key] = value

    return segment


def to_cognitive_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert output segments into cognitive segment dictionaries."""
    converted: list[dict[str, Any]] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        stype = normalize_segment_type(segment.get("type")) or "content"
        content = segment.get("content", "")

        cognitive: dict[str, Any] = {"type": stype}
        if stype in {"tool_output", "native_tool_result", "api_response", "script_result"}:
            if "result" in segment:
                cognitive["result"] = segment.get("result")
            else:
                cognitive["result"] = content
        else:
            cognitive["text"] = extract_text(content)

        for key in (
            "timestamp",
            "step",
            "node_id",
            "processor_name",
            "group_id",
            "tool_call_id",
            "tool_name",
            "tool_args",
            "is_success",
            "error",
        ):
            if key in segment:
                cognitive[key] = segment[key]
        converted.append(cognitive)
    return converted


def from_cognitive_segment(cognitive_segment: dict[str, Any]) -> OutputSegment:
    """Convert a cognitive segment dictionary into OutputSegment."""
    if not isinstance(cognitive_segment, dict):
        raise TypeError("cognitive_segment must be a dict")

    stype = normalize_segment_type(cognitive_segment.get("type")) or "content"
    if "content" in cognitive_segment:
        content = cognitive_segment.get("content")
    elif "text" in cognitive_segment:
        content = cognitive_segment.get("text")
    elif "result" in cognitive_segment:
        content = cognitive_segment.get("result")
    else:
        content = ""

    passthrough: dict[str, Any] = {}
    for key in (
        "timestamp",
        "step",
        "node_id",
        "processor_name",
        "group_id",
        "tool_call_id",
        "tool_name",
        "tool_args",
        "is_success",
        "error",
    ):
        if key in cognitive_segment:
            passthrough[key] = cognitive_segment[key]

    return create_segment(stype, content, **passthrough)


def validate_segment(segment: dict[str, Any]) -> OutputSegmentModel:
    """Validate output segment payload."""
    if not isinstance(segment, dict):
        raise TypeError("segment must be a dict")
    return OutputSegmentModel.from_dict(segment)


def segment_to_model(segment: dict[str, Any]) -> OutputSegmentModel:
    """Compatibility wrapper: dict payload -> model."""
    return validate_segment(segment)


def model_to_segment(model: OutputSegmentModel) -> OutputSegment:
    """Compatibility wrapper: model -> dict payload."""
    return model.to_dict()

