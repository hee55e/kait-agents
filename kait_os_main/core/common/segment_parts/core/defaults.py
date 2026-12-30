from __future__ import annotations

from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.segment_parts.contracts.types import OutputSegmentStyle
from kait_os_main.core.common.segment_registry import (
    get_segment_persist_default,
    get_segment_stream_default,
    get_segment_style_preset,
    normalize_segment_type,
)


def canonicalize_segment_type_name(segment_type: str | SegmentType) -> str:
    """Normalize segment type aliases into canonical registry type."""
    raw = segment_type.value if isinstance(segment_type, SegmentType) else segment_type
    return normalize_segment_type(raw)


def default_persist_for_type(segment_type: str | SegmentType) -> bool:
    """Resolve persist default through segment registry."""
    stype = canonicalize_segment_type_name(segment_type)
    if not stype:
        return False
    return get_segment_persist_default(stype)


def default_stream_for_type(segment_type: str | SegmentType) -> bool:
    """Resolve stream default through segment registry."""
    stype = canonicalize_segment_type_name(segment_type)
    if not stype:
        return True
    return get_segment_stream_default(stype)


def default_style_for_type(segment_type: str) -> OutputSegmentStyle | None:
    """Expose registry style preset as OutputSegment style hint."""
    if not segment_type:
        return None
    preset = get_segment_style_preset(segment_type)
    if not preset:
        return None
    return {"preset": preset}

