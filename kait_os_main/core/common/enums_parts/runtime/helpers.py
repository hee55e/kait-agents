"""
Enum helper functions.
"""

from __future__ import annotations

from kait_os_main.core.common.segment_registry import normalize_segment_type

from ..contracts.segment import SegmentType
from ..contracts.streaming import ChunkType


def segment_type_from_str(value: str) -> SegmentType:
    """
    문자열을 SegmentType Enum으로 변환.
    알 수 없는 값은 CONTENT로 폴백.
    """
    canonical = normalize_segment_type(value)
    try:
        return SegmentType(canonical)
    except ValueError:
        return SegmentType.CONTENT


def chunk_type_from_str(value: str) -> ChunkType:
    """
    문자열을 ChunkType Enum으로 변환.
    알 수 없는 값은 CONTENT로 폴백.
    """
    try:
        return ChunkType(value)
    except ValueError:
        return ChunkType.CONTENT


def is_persist_by_default(segment_type: SegmentType | str) -> bool:
    """
    해당 Segment 타입이 기본적으로 persist되어야 하는지 확인.
    """
    if isinstance(segment_type, SegmentType):
        canonical = segment_type.value
    else:
        canonical = normalize_segment_type(segment_type)

    if not canonical:
        return False

    try:
        from kait_os_main.core.common.segment_registry import segment_registry

        if segment_registry.has_type(canonical):
            return segment_registry.get_persist_default(canonical)
    except Exception:
        pass

    return False
