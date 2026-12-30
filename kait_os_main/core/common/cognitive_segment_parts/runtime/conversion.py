"""Conversion helpers for cognitive segment models."""

from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_registry import normalize_segment_type

from ..contracts import (
    AudioGenerationSegment,
    BaseSegment,
    CognitiveSegment,
    ContentSegment,
    ErrorSegment,
    HITLInputSegment,
    ImageGenerationSegment,
    MergeResultSegment,
    NativeToolSegment,
    PerceptionLogSegment,
    ProcessorStartSegment,
    ThinkingSegment,
    ToolSegment,
    VideoGenerationSegment,
    VisualBlockSegment,
)

logger = logging.getLogger(__name__)

_TYPE_MODEL_MAP: dict[str, type[BaseSegment]] = {
    SegmentType.CONTENT.value: ContentSegment,
    SegmentType.THINKING.value: ThinkingSegment,
    SegmentType.TOOL_CALL.value: ToolSegment,
    SegmentType.NATIVE_TOOL_CALL.value: NativeToolSegment,
    SegmentType.NATIVE_TOOL_RESULT.value: NativeToolSegment,
    SegmentType.VISUAL_BLOCK.value: VisualBlockSegment,
    SegmentType.IMAGE_GENERATION.value: ImageGenerationSegment,
    SegmentType.AUDIO_GENERATION.value: AudioGenerationSegment,
    SegmentType.VIDEO_GENERATION.value: VideoGenerationSegment,
    SegmentType.PERCEPTION_LOG.value: PerceptionLogSegment,
    SegmentType.HITL_INPUT.value: HITLInputSegment,
    SegmentType.PROCESSOR_START.value: ProcessorStartSegment,
    SegmentType.ERROR.value: ErrorSegment,
    SegmentType.MERGE_RESULT.value: MergeResultSegment,
}


def from_dict(data: dict[str, Any]) -> CognitiveSegment:
    """Convert dict payload to typed cognitive segment model."""
    segment_type = normalize_segment_type(data.get("type"))
    normalized_data = dict(data)
    if segment_type:
        normalized_data["type"] = segment_type
    model_cls = _TYPE_MODEL_MAP.get(segment_type, BaseSegment)
    try:
        return model_cls.model_validate(normalized_data)
    except Exception as exc:
        logger.warning(
            "Failed to validate segment as %s: %s. Falling back to BaseSegment. Data type: %s",
            model_cls.__name__,
            exc,
            segment_type,
        )
        return BaseSegment.model_validate(normalized_data)


def to_dict(segment: CognitiveSegment) -> dict[str, Any]:
    """Convert cognitive segment model to dict."""
    return segment.model_dump(exclude_none=True)


def validate_segments(segments: list[dict[str, Any]]) -> list[CognitiveSegment]:
    """Validate list of segment dicts and skip malformed entries."""
    result: list[CognitiveSegment] = []
    for segment_dict in segments:
        try:
            result.append(from_dict(segment_dict))
        except Exception as exc:
            logger.warning("Failed to validate segment: %s. Data: %s", exc, segment_dict)
    return result
