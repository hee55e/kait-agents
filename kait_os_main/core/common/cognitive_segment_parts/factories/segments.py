"""Factory helpers for cognitive segment models."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import SegmentType

from ..contracts import (
    AudioGenerationSegment,
    ContentSegment,
    ErrorSegment,
    ImageGenerationSegment,
    ThinkingSegment,
    ToolSegment,
    VideoGenerationSegment,
    VisualBlockSegment,
)


def create_content_segment(
    text: str = "",
    *,
    step: int | None = None,
    processor_name: str | None = None,
    node_id: str | None = None,
    is_closed: bool = False,
) -> ContentSegment:
    return ContentSegment(
        type="content",
        text=text,
        step=step,
        processor_name=processor_name,
        node_id=node_id,
        isClosed=is_closed,
    )


def create_thinking_segment(
    text: str = "",
    *,
    step: int | None = None,
    processor_name: str | None = None,
    is_closed: bool = False,
) -> ThinkingSegment:
    return ThinkingSegment(
        text=text,
        step=step,
        processor_name=processor_name,
        isClosed=is_closed,
    )


def create_tool_segment(
    *,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    tool_args: dict[str, Any] | None = None,
    step: int,
    processor_name: str | None = None,
    iteration: int | None = None,
    provider: str | None = None,
    is_native: bool = False,
) -> ToolSegment:
    segment_type = "native_tool_call" if is_native else "tool_call"
    return ToolSegment(
        type=segment_type,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_args=tool_args,
        step=step,
        processor_name=processor_name,
        iteration=iteration,
        provider=provider,
        isExecuting=True,
    )


def create_visual_block_segment(
    component: str,
    *,
    data: dict[str, Any] | None = None,
    data_ref: dict[str, Any] | None = None,
    title: str | None = None,
    step: int | None = None,
) -> VisualBlockSegment:
    return VisualBlockSegment(
        component=component,
        data=data,
        data_ref=data_ref,
        title=title,
        step=step,
    )


def create_error_segment(
    error_message: str,
    *,
    error_code: str | None = None,
    error_type: str | None = None,
    traceback: str | None = None,
    recoverable: bool = False,
    step: int | None = None,
) -> ErrorSegment:
    return ErrorSegment(
        error_message=error_message,
        error_code=error_code,
        error_type=error_type,
        traceback=traceback,
        recoverable=recoverable,
        step=step,
    )


def make_content_dict(
    text: str = "",
    *,
    step: int | None = None,
    processor_name: str | None = None,
    is_closed: bool = False,
) -> dict[str, Any]:
    segment = ContentSegment(
        type=SegmentType.CONTENT,
        text=text,
        step=step,
        processor_name=processor_name,
        isClosed=is_closed,
    )
    return segment.model_dump(exclude_none=True)


def make_thinking_dict(
    text: str = "",
    *,
    step: int | None = None,
    processor_name: str | None = None,
    is_closed: bool = False,
) -> dict[str, Any]:
    segment = ThinkingSegment(
        text=text,
        step=step,
        processor_name=processor_name,
        isClosed=is_closed,
    )
    return segment.model_dump(exclude_none=True)


def make_tool_dict(
    *,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    tool_args: dict[str, Any] | None = None,
    step: int,
    processor_name: str | None = None,
    iteration: int | None = None,
    provider: str | None = None,
    is_native: bool = False,
    is_executing: bool = True,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    segment_type = SegmentType.NATIVE_TOOL_CALL if is_native else SegmentType.TOOL_CALL
    segment = ToolSegment(
        type=segment_type,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_args=tool_args,
        step=step,
        processor_name=processor_name,
        iteration=iteration,
        provider=provider,
        isExecuting=is_executing,
        metadata=metadata,
    )
    return segment.model_dump(exclude_none=True)


def make_visual_block_dict(
    component: str,
    *,
    data: dict[str, Any] | None = None,
    data_ref: dict[str, Any] | None = None,
    title: str | None = None,
    step: int | None = None,
    processor_name: str | None = None,
    persist: bool = True,
    stream: bool = True,
) -> dict[str, Any]:
    segment = VisualBlockSegment(
        component=component,
        data=data,
        data_ref=data_ref,
        title=title,
        step=step,
        processor_name=processor_name,
    )
    result = segment.model_dump(exclude_none=True)
    result["persist"] = persist
    result["stream"] = stream
    return result


def make_media_dict(
    media_type: str,
    media_data: dict[str, Any],
    *,
    step: int | None = None,
    processor_name: str | None = None,
) -> dict[str, Any]:
    if media_type == SegmentType.IMAGE_GENERATION:
        segment = ImageGenerationSegment(step=step, processor_name=processor_name, content=media_data)
    elif media_type == SegmentType.AUDIO_GENERATION:
        segment = AudioGenerationSegment(step=step, processor_name=processor_name, content=media_data)
    elif media_type == SegmentType.VIDEO_GENERATION:
        segment = VideoGenerationSegment(step=step, processor_name=processor_name, content=media_data)
    else:
        raise ValueError(f"Unknown media type: {media_type}")

    result = segment.model_dump(exclude_none=True)
    media_key = media_type.replace("_generation", "")
    result[media_key] = media_data
    return result
