# config/tool_metadata.py
"""
Tool Provider Metadata - Single Source of Truth

외부 import 경로 호환성을 위해 facade를 유지합니다.
"""

from .tool_metadata_parts import (
    OUTPUT_TYPES,
    PROVIDER_CATEGORIES,
    PROVIDER_METADATA,
    TOOL_CATEGORIES,
    get_allowed_provider_types,
    get_tool_metadata,
    get_visible_provider_types,
)

__all__ = [
    "PROVIDER_CATEGORIES",
    "PROVIDER_METADATA",
    "OUTPUT_TYPES",
    "TOOL_CATEGORIES",
    "get_allowed_provider_types",
    "get_visible_provider_types",
    "get_tool_metadata",
]
