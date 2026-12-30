"""
CognitiveSegment facade module.

Backward-compatible public import path:
`kait_os_main.core.common.cognitive_segment`
"""

from __future__ import annotations

# Legacy-compatible re-exports for star-import users.
from datetime import datetime
from typing import Any, Literal, Union

from pydantic import BaseModel, Field, field_validator, model_validator

from kait_os_main.core.common.enums import SegmentType

from .cognitive_segment_parts import (
    COGNITIVE_SEGMENTS_KEY,
    COGNITIVE_SEGMENTS_LOG_KEY,
    CONTROL_ONLY_SEGMENT_TYPES,
    NON_RENDERABLE_SEGMENT_TYPES,
    NON_TOOL_RENDER_SIGNAL_SEGMENT_TYPES,
    RESPONSE_RENDER_SIGNAL_SEGMENT_TYPES,
    TOOL_ACTIVITY_SEGMENT_TYPES,
    TOOL_CALL_SEGMENT_TYPES,
    TOOL_RESULT_SEGMENT_TYPES,
    AudioGenerationSegment,
    BaseSegment,
    CognitiveSegment,
    ContentSegment,
    ErrorSegment,
    HITLInputSegment,
    ImageGenerationSegment,
    MediaGenerationSegment,
    MergeResultSegment,
    NativeToolSegment,
    PerceptionLogSegment,
    ProcessorStartSegment,
    ThinkingSegment,
    ToolSegment,
    VideoGenerationSegment,
    VisualBlockSegment,
    append_cognitive_segments_snapshot,
    create_content_segment,
    create_error_segment,
    create_thinking_segment,
    create_tool_segment,
    create_visual_block_segment,
    extract_cognitive_segments_log,
    from_dict,
    is_control_only_segment_type,
    is_non_renderable_segment_type,
    is_non_tool_render_signal_segment_type,
    is_response_render_signal_segment_type,
    is_tool_call_segment_type,
    is_tool_result_segment_type,
    is_utcp_tool_call_segment_type,
    is_utcp_tool_output_segment_type,
    make_content_dict,
    make_media_dict,
    make_thinking_dict,
    make_tool_dict,
    make_visual_block_dict,
    materialize_cognitive_segments_from_log,
    materialize_cognitive_segments_from_metadata,
    materialize_stream_content_from_metadata,
    materialize_thinking_text_from_cognitive_segments,
    materialize_thinking_text_from_metadata,
    materialize_stream_text_from_cognitive_segments,
    materialize_stream_text_from_metadata,
    normalize_cognitive_segments_log_entries,
    to_dict,
    validate_segments,
    with_materialized_cognitive_segments,
)
