"""Shared public/internal visibility contract for UTCP manuals."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


INTERNAL_GENERATE_DEPENDENCY_MARKER = "internal_generate_dependency"


def is_internal_generate_dependency_manual(manual: Any) -> bool:
    """Return whether a manual is reserved for Generate-owned dependency execution."""
    if not isinstance(manual, Mapping):
        return False
    metadata = manual.get("metadata")
    return isinstance(metadata, Mapping) and metadata.get(INTERNAL_GENERATE_DEPENDENCY_MARKER) is True


def is_public_tool_manual(manual: Any) -> bool:
    """Public discovery/execution must exclude Generate-owned dependency manuals."""
    return not is_internal_generate_dependency_manual(manual)


def is_public_tool_metadata(metadata: Any) -> bool:
    """Metadata-only equivalent used by the lazy registry without loading implementations."""
    return not bool(getattr(metadata, INTERNAL_GENERATE_DEPENDENCY_MARKER, False))


__all__ = [
    "INTERNAL_GENERATE_DEPENDENCY_MARKER",
    "is_internal_generate_dependency_manual",
    "is_public_tool_manual",
    "is_public_tool_metadata",
]
