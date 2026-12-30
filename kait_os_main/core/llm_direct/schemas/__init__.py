"""
Structured Output Schemas for KAIT
"""

from .registry import (
    SCHEMA_REGISTRY,
    UVIP_SEGMENTS_SCHEMA,
    UVIP_SEGMENTS_SCHEMA_STRICT,
    get_schema,
    get_schema_info,
    list_schemas,
)

__all__ = [
    "UVIP_SEGMENTS_SCHEMA",
    "UVIP_SEGMENTS_SCHEMA_STRICT",
    "SCHEMA_REGISTRY",
    "get_schema",
    "get_schema_info",
    "list_schemas",
]
