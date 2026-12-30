from __future__ import annotations

from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.segment_registry import (
    get_segment_persist_default,
    get_segment_stream_default,
    normalize_segment_type,
)


def should_persist(segment: dict[str, Any]) -> bool:
    """Return whether a segment should be persisted in session history."""
    if "persist" in segment and segment.get("persist") is not None:
        return bool(segment.get("persist"))
    segment_type = normalize_segment_type(segment.get("type"))
    if not segment_type:
        return False
    return get_segment_persist_default(segment_type)


def should_stream(segment: dict[str, Any]) -> bool:
    """Return whether a segment should be streamed to clients."""
    if "stream" in segment and segment.get("stream") is not None:
        return bool(segment.get("stream"))
    segment_type = normalize_segment_type(segment.get("type"))
    if not segment_type:
        return True
    return get_segment_stream_default(segment_type)


def get_segment_text(segment: dict[str, Any]) -> str:
    """Extract plain text from segment content payload."""
    return extract_text(segment.get("content", ""))

