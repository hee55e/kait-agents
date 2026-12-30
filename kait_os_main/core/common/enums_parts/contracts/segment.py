"""Segment-related enums."""

from __future__ import annotations

import re
from enum import Enum

from kait_os_main.core.common.segment_registry import segment_registry


def _member_name_for_type(type_name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]+", "_", str(type_name or "").strip().upper())
    if not name:
        raise ValueError(f"invalid segment type name: {type_name!r}")
    if name[0].isdigit():
        name = f"TYPE_{name}"
    return name


def _build_segment_type_enum() -> type[Enum]:
    canonical_types = sorted(segment_registry.list_types())
    if not canonical_types:
        raise RuntimeError("segment_registry returned no canonical segment types")
    members: dict[str, str] = {}
    for type_name in canonical_types:
        member_name = _member_name_for_type(type_name)
        if member_name in members and members[member_name] != type_name:
            raise RuntimeError(f"segment type enum member collision: {member_name}")
        members[member_name] = type_name

    # Backward-compatible enum aliases used by workbench and legacy contracts.
    alias_targets = {
        "HITL_REQUEST": "hitl_input",
        "TOOL_RESULT": "tool_output",
    }
    for alias_name, target_type in alias_targets.items():
        if alias_name in members:
            continue
        if target_type in members.values():
            members[alias_name] = target_type
    return Enum("SegmentType", members, type=str)


SegmentType = _build_segment_type_enum()
