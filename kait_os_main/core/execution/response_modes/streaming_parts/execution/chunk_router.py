"""
Chunk routing helpers for StreamingHandler.

Keeps routing decisions out of streaming.py while preserving behavior.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.enums import ChunkType

_CHUNK_CONTENT = ChunkType.CONTENT.value
_CHUNK_THINKING = ChunkType.THINKING.value
_CHUNK_TOOL_CALL_START = ChunkType.TOOL_CALL_START.value
_CHUNK_TOOL_CALL_PARTIAL = ChunkType.TOOL_CALL_PARTIAL.value
_CHUNK_TOOL_CALL = ChunkType.TOOL_CALL.value
_CHUNK_NATIVE_TOOL_CALL = ChunkType.NATIVE_TOOL_CALL.value
_CHUNK_NATIVE_TOOL_RESULT = ChunkType.NATIVE_TOOL_RESULT.value
_CHUNK_NATIVE_TOOL_UPDATE = ChunkType.NATIVE_TOOL_UPDATE.value
_CHUNK_IMAGE = ChunkType.IMAGE.value
_CHUNK_IMAGE_URL = ChunkType.IMAGE_URL.value
_CHUNK_IMAGE_GENERATION = ChunkType.IMAGE_GENERATION.value
_CHUNK_AUDIO_GENERATION = ChunkType.AUDIO_GENERATION.value
_CHUNK_VIDEO_GENERATION = ChunkType.VIDEO_GENERATION.value
_CHUNK_VISUAL_BLOCK = ChunkType.VISUAL_BLOCK.value
_CHUNK_PROVIDER_RETRY = ChunkType.PROVIDER_RETRY.value
_CHUNK_RESPONSE_METADATA = ChunkType.RESPONSE_METADATA.value
_CHUNK_GROUNDING_METADATA = ChunkType.GROUNDING_METADATA.value
_CHUNK_USAGE_METADATA = ChunkType.USAGE_METADATA.value


@dataclass(slots=True)
class RoutedChunkResult:
    handled: bool = False
    events: list[Any] = field(default_factory=list)
    updates: dict[str, Any] = field(default_factory=dict)


def _handled(*, events: list[Any] | None = None, **updates: Any) -> RoutedChunkResult:
    return RoutedChunkResult(
        handled=True,
        events=events or [],
        updates=updates,
    )


def _coerce_events(event_or_events: Any) -> list[Any]:
    if event_or_events is None:
        return []
    if isinstance(event_or_events, list):
        return [event for event in event_or_events if event]
    return [event_or_events]


def route_pre_dict_chunk(
    *,
    handler: Any,
    chunk: dict[str, Any],
    step: int,
    processor_name: str | None,
    recursion_iteration: int | None,
    current_content_segment: dict[str, Any] | None,
) -> RoutedChunkResult:
    """Route chunks handled before generic dict/content processing."""
    chunk_type = chunk.get("type")

    if chunk_type == "stream_error":
        event = handler._handle_stream_error_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_PROVIDER_RETRY:
        event = handler._handle_provider_retry_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_NATIVE_TOOL_CALL:
        event_or_events, new_content_segment = handler._handle_native_tool_call_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            recursion_iteration=recursion_iteration,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=_coerce_events(event_or_events),
            current_content_segment=new_content_segment,
        )

    if chunk_type == _CHUNK_NATIVE_TOOL_RESULT:
        event_or_events = handler._handle_native_tool_result_chunk(
            chunk=chunk,
            step=step,
            recursion_iteration=recursion_iteration,
        )
        return _handled(events=_coerce_events(event_or_events))

    if chunk_type == _CHUNK_NATIVE_TOOL_UPDATE:
        event_or_events = handler._handle_native_tool_update_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=_coerce_events(event_or_events))

    if chunk_type == _CHUNK_RESPONSE_METADATA:
        handler._handle_response_metadata_chunk(chunk=chunk)
        return _handled()

    return RoutedChunkResult()


def route_thinking_chunk(
    *,
    handler: Any,
    chunk: Any,
    step: int,
    processor_name: str | None,
    gathered: dict[str, Any],
    is_in_reasoning: bool,
    reasoning_buffer: str,
    reasoning_boundary_count: int,
) -> RoutedChunkResult:
    """Route thinking chunk and return updated reasoning state."""
    if not isinstance(chunk, dict) or chunk.get("type") != _CHUNK_THINKING:
        return RoutedChunkResult()

    (
        events,
        next_is_in_reasoning,
        next_reasoning_buffer,
        next_reasoning_boundary_count,
    ) = handler._handle_thinking_chunk(
        chunk=chunk,
        step=step,
        processor_name=processor_name,
        gathered=gathered,
        is_in_reasoning=is_in_reasoning,
        reasoning_buffer=reasoning_buffer,
        reasoning_boundary_count=reasoning_boundary_count,
    )
    return _handled(
        events=events,
        is_in_reasoning=next_is_in_reasoning,
        reasoning_buffer=next_reasoning_buffer,
        reasoning_boundary_count=next_reasoning_boundary_count,
    )


def route_main_dict_chunk(
    *,
    handler: Any,
    chunk: dict[str, Any],
    step: int,
    processor_name: str | None,
    recursion_iteration: int | None,
    gathered: dict[str, Any],
    current_content_segment: dict[str, Any] | None,
    ai_text: str,
) -> RoutedChunkResult:
    """Route generic dict chunks (content/tool/media/metadata)."""
    chunk_type = chunk.get("type")

    if chunk_type == _CHUNK_CONTENT:
        events, next_ai_text, next_current_content_segment = handler._handle_content_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            gathered=gathered,
            ai_text=ai_text,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=events,
            ai_text=next_ai_text,
            current_content_segment=next_current_content_segment,
        )

    if chunk_type == _CHUNK_TOOL_CALL_START:
        event_or_events, next_current_content_segment = handler._handle_tool_call_start_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=_coerce_events(event_or_events),
            current_content_segment=next_current_content_segment,
        )

    if chunk_type == _CHUNK_TOOL_CALL_PARTIAL:
        event_or_events, next_current_content_segment = handler._handle_tool_call_partial_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=_coerce_events(event_or_events),
            current_content_segment=next_current_content_segment,
        )

    if chunk_type == _CHUNK_TOOL_CALL:
        event, next_current_content_segment = handler._handle_tool_call_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            recursion_iteration=recursion_iteration,
            gathered=gathered,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=[event] if event else [],
            current_content_segment=next_current_content_segment,
        )

    if chunk_type in (_CHUNK_IMAGE, _CHUNK_IMAGE_URL):
        event, next_current_content_segment = handler._handle_image_delta_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            current_content_segment=current_content_segment,
            gathered=gathered,
        )
        return _handled(
            events=[event] if event else [],
            current_content_segment=next_current_content_segment,
        )

    if chunk_type == _CHUNK_GROUNDING_METADATA:
        event = handler._handle_grounding_metadata_chunk(chunk=chunk, gathered=gathered)
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_IMAGE_GENERATION:
        events, next_current_content_segment = handler._handle_image_generation_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            current_content_segment=current_content_segment,
        )
        return _handled(
            events=events,
            current_content_segment=next_current_content_segment,
        )

    if chunk_type == _CHUNK_AUDIO_GENERATION:
        event = handler._handle_audio_generation_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_VIDEO_GENERATION:
        event = handler._handle_video_generation_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_VISUAL_BLOCK:
        event = handler._handle_visual_block_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
        )
        return _handled(events=[event] if event else [])

    if chunk_type == _CHUNK_USAGE_METADATA:
        events = handler._handle_usage_metadata_chunk(
            chunk=chunk,
            step=step,
            processor_name=processor_name,
            recursion_iteration=recursion_iteration,
        )
        return _handled(events=[event for event in events if event])

    return RoutedChunkResult()
