"""UTCP tool output_type contract (Single Source of Truth)."""

from __future__ import annotations

from collections.abc import Mapping

from kait_os_main.core.common.path_usage_observability import record_path_usage

DEFAULT_TOOL_OUTPUT_TYPE = "default"

# Canonical output types used by runtime + UI routing.
# Keep this list additive for backward compatibility.
KNOWN_TOOL_OUTPUT_TYPES: tuple[str, ...] = (
    DEFAULT_TOOL_OUTPUT_TYPE,
    "image",
    "video",
    "audio",
    "artifact",
    "app",
    "browser",
    "filesystem",
    "terminal",
    "command",
    "corpus",
    "fetch",
    "planning",
    "visual_block",
    "json",
    "validation",
    "analysis",
    "world_evidence",
    "multimedia",
    "version_list",
    "app_version",
    "special",
)

_KNOWN_TOOL_OUTPUT_TYPES_SET = set(KNOWN_TOOL_OUTPUT_TYPES)

# Legacy aliases -> canonical type
TOOL_OUTPUT_TYPE_ALIASES: dict[str, str] = {
    "text": DEFAULT_TOOL_OUTPUT_TYPE,
    "image_generation": "image",
}

MEDIA_TOOL_OUTPUT_TYPES: tuple[str, ...] = ("image", "video", "audio")
_MEDIA_TOOL_OUTPUT_TYPES_SET = set(MEDIA_TOOL_OUTPUT_TYPES)


def normalize_tool_output_type(value: object, *, fallback: str = DEFAULT_TOOL_OUTPUT_TYPE) -> str:
    """Normalize output_type with alias compatibility."""
    if value is None:
        return fallback

    normalized = str(value).strip().lower()
    if not normalized:
        return fallback

    resolved = TOOL_OUTPUT_TYPE_ALIASES.get(normalized, normalized)
    if resolved != normalized:
        record_path_usage(
            "legacy_compat_mapping_usage",
            "tool_output_type.normalize_tool_output_type",
            detail=f"{normalized}->{resolved}",
        )
    return resolved


def resolve_tool_output_type(
    metadata: Mapping[str, object] | None,
    *,
    action: object = None,
    fallback: str = DEFAULT_TOOL_OUTPUT_TYPE,
) -> str:
    """Resolve output_type from metadata with optional action-specific override."""
    normalized_action = str(action or "").strip().lower()
    metadata_dict = metadata if isinstance(metadata, Mapping) else {}
    if normalized_action:
        per_action = metadata_dict.get("output_type_by_action")
        if isinstance(per_action, Mapping):
            candidate = per_action.get(normalized_action)
            if candidate is not None:
                return normalize_tool_output_type(candidate, fallback=fallback)
    return normalize_tool_output_type(metadata_dict.get("output_type"), fallback=fallback)


def validate_tool_output_type(
    value: object,
    *,
    allow_unknown: bool = False,
    fallback: str = DEFAULT_TOOL_OUTPUT_TYPE,
) -> str:
    """Normalize and validate output_type against SSOT."""
    normalized = normalize_tool_output_type(value, fallback=fallback)
    if allow_unknown or normalized in _KNOWN_TOOL_OUTPUT_TYPES_SET:
        return normalized
    allowed = ", ".join(KNOWN_TOOL_OUTPUT_TYPES)
    raise ValueError(f"output_type must be one of [{allowed}]")


def is_media_tool_output_type(value: object) -> bool:
    """Return True if output_type is media (image/video/audio)."""
    normalized = normalize_tool_output_type(value)
    return normalized in _MEDIA_TOOL_OUTPUT_TYPES_SET
