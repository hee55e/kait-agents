"""Canonical ownership contract for model-facing tool-result content."""

from __future__ import annotations

import math
from typing import Any

from kait_os_main.utils.json_utils import clone_json_value

TOOL_CONTENT_AUTHORITY_METADATA_KEY = "tool_content_authority"
TOOL_PRESENTATION_RESULT_METADATA_KEY = "tool_presentation_result"
MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY = "model_projection"


def mark_model_projection_tool_content(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Return metadata that marks content as the model-history projection owner."""
    projected = clone_json_value(metadata) if isinstance(metadata, dict) else {}
    projected[TOOL_CONTENT_AUTHORITY_METADATA_KEY] = MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY
    return projected


def _is_finite_number(value: Any) -> bool:
    return bool(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_file_diff_stats(value: Any) -> bool:
    return bool(
        isinstance(value, dict)
        and all(
            _is_finite_number(value.get(key))
            for key in ("added", "removed", "hunks", "diff_chars")
        )
    )


def _is_file_diff_file(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    replacements = value.get("replacements")
    unavailable_reason = value.get("unavailable_reason")
    return bool(
        isinstance(value.get("path"), str)
        and isinstance(value.get("status"), str)
        and isinstance(value.get("diff"), str)
        and _is_file_diff_stats(value.get("stats"))
        and (replacements is None or _is_finite_number(replacements))
        and (unavailable_reason is None or isinstance(unavailable_reason, str))
    )


def is_canonical_file_diff_presentation_result(value: Any) -> bool:
    """Accept only the canonical Studio-renderable file diff payload."""
    return bool(
        isinstance(value, dict)
        and value.get("type") == "file_diff"
        and isinstance(value.get("schema"), str)
        and isinstance(value.get("operation"), str)
        and isinstance(value.get("status"), str)
        and isinstance(value.get("dry_run"), bool)
        and isinstance(value.get("files"), list)
        and all(_is_file_diff_file(item) for item in value.get("files", []))
        and _is_file_diff_stats(value.get("stats"))
    )


def extract_tool_presentation_result(tool_result: Any) -> dict[str, Any] | None:
    """Extract the one typed presentation payload allowed from execution results."""
    if not isinstance(tool_result, dict):
        return None
    data = tool_result.get("data")
    if not isinstance(data, dict):
        return None
    file_diff = data.get("file_diff")
    if not is_canonical_file_diff_presentation_result(file_diff):
        return None
    return clone_json_value(file_diff)


def with_tool_presentation_result(
    metadata: dict[str, Any] | None,
    tool_result: Any,
) -> dict[str, Any]:
    """Attach only a validated canonical presentation payload to tool metadata."""
    projected = clone_json_value(metadata) if isinstance(metadata, dict) else {}
    presentation_result = extract_tool_presentation_result(tool_result)
    if presentation_result is None:
        projected.pop(TOOL_PRESENTATION_RESULT_METADATA_KEY, None)
    else:
        projected[TOOL_PRESENTATION_RESULT_METADATA_KEY] = presentation_result
    return projected


def project_tool_presentation_result_metadata(metadata: Any) -> dict[str, Any] | None:
    """Project validated presentation metadata across internal persistence boundaries."""
    if not isinstance(metadata, dict):
        return None
    presentation_result = metadata.get(TOOL_PRESENTATION_RESULT_METADATA_KEY)
    if not is_canonical_file_diff_presentation_result(presentation_result):
        return None
    return {
        TOOL_PRESENTATION_RESULT_METADATA_KEY: clone_json_value(presentation_result),
    }


def project_internal_tool_metadata(metadata: Any) -> dict[str, Any] | None:
    """Project internal tool ownership and typed presentation metadata together."""
    projected: dict[str, Any] = {}
    authority_metadata = project_tool_content_authority_metadata(metadata)
    if authority_metadata:
        projected.update(authority_metadata)
    presentation_metadata = project_tool_presentation_result_metadata(metadata)
    if presentation_metadata:
        projected.update(presentation_metadata)
    return projected or None


def metadata_has_model_projection_tool_content_authority(metadata: Any) -> bool:
    return bool(
        isinstance(metadata, dict)
        and metadata.get(TOOL_CONTENT_AUTHORITY_METADATA_KEY)
        == MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY
    )


def tool_row_has_model_projection_content_authority(row: Any) -> bool:
    return bool(
        isinstance(row, dict)
        and metadata_has_model_projection_tool_content_authority(row.get("metadata"))
    )


def project_tool_content_authority_metadata(metadata: Any) -> dict[str, Any] | None:
    """Project only the internal authority marker across row/read-model boundaries."""
    if not metadata_has_model_projection_tool_content_authority(metadata):
        return None
    return {
        TOOL_CONTENT_AUTHORITY_METADATA_KEY: MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY,
    }


def select_authoritative_tool_content(
    *,
    existing_row: dict[str, Any],
    incoming_row: dict[str, Any],
) -> tuple[bool, Any]:
    """Select one model-history content owner for the same tool occurrence.

    Exactly one authoritative row wins. If both rows are authoritative, a non-empty
    incoming revision wins; otherwise the existing authoritative revision remains.
    When neither row is authoritative, callers retain their historical lossless merge.
    """
    existing_authoritative = tool_row_has_model_projection_content_authority(existing_row)
    incoming_authoritative = tool_row_has_model_projection_content_authority(incoming_row)

    if incoming_authoritative and not existing_authoritative:
        return True, clone_json_value(incoming_row.get("content"))
    if existing_authoritative and not incoming_authoritative:
        return True, clone_json_value(existing_row.get("content"))
    if existing_authoritative and incoming_authoritative:
        incoming_content = incoming_row.get("content")
        if incoming_content not in (None, "", []):
            return True, clone_json_value(incoming_content)
        return True, clone_json_value(existing_row.get("content"))
    return False, None


__all__ = [
    "MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY",
    "TOOL_CONTENT_AUTHORITY_METADATA_KEY",
    "TOOL_PRESENTATION_RESULT_METADATA_KEY",
    "extract_tool_presentation_result",
    "is_canonical_file_diff_presentation_result",
    "mark_model_projection_tool_content",
    "metadata_has_model_projection_tool_content_authority",
    "project_internal_tool_metadata",
    "project_tool_content_authority_metadata",
    "project_tool_presentation_result_metadata",
    "select_authoritative_tool_content",
    "tool_row_has_model_projection_content_authority",
    "with_tool_presentation_result",
]
