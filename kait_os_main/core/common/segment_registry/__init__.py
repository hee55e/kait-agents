"""
Segment registry public facade.

Public import contract is intentionally stable:
    from kait_os_main.core.common.segment_registry import (
        SegmentRegistry,
        segment_registry,
        canonicalize_segment_type,
        get_segment_persist_default,
        get_segment_stream_default,
        get_segment_style_preset,
    )
"""

from .registry import SegmentRegistry, segment_registry


def canonicalize_segment_type(type_name: str | None) -> str:
    return segment_registry.canonicalize_type_name(type_name)


def normalize_segment_type(value: object) -> str:
    if value is None:
        return ""
    if hasattr(value, "value"):
        enum_value = getattr(value, "value")
        if isinstance(enum_value, str):
            return canonicalize_segment_type(enum_value)
    return canonicalize_segment_type(str(value))


def get_segment_persist_default(type_name: str) -> bool:
    return segment_registry.get_persist_default(type_name)


def get_segment_stream_default(type_name: str) -> bool:
    return segment_registry.get_stream_default(type_name)


def get_segment_style_preset(type_name: str) -> str | None:
    return segment_registry.get_style_preset(type_name)

__all__ = [
    "SegmentRegistry",
    "segment_registry",
    "canonicalize_segment_type",
    "normalize_segment_type",
    "get_segment_persist_default",
    "get_segment_stream_default",
    "get_segment_style_preset",
]
