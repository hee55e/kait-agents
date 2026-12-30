"""
Finalization helpers for streaming response mode.
"""

from __future__ import annotations

from typing import Any


def extract_ai_text_from_content_parts(
    content_parts: list[dict[str, Any]],
    *,
    text_chunk_type: str,
) -> str:
    """Extract concatenated text from gathered content parts."""
    text_parts = [part.get("text", "") for part in content_parts if part.get("type") == text_chunk_type]
    return "".join(text_parts)


def split_valid_tool_calls(raw_tool_calls: list[Any]) -> tuple[list[dict[str, Any]], list[Any]]:
    """Split tool calls into valid(named) and filtered(empty) groups."""
    valid_tool_calls: list[dict[str, Any]] = []
    filtered_tool_calls: list[Any] = []
    for tc in raw_tool_calls:
        if tc and tc.get("name"):
            valid_tool_calls.append(tc)
        else:
            filtered_tool_calls.append(tc)
    return valid_tool_calls, filtered_tool_calls


def build_combined_metadata(
    *,
    metadata_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build final metadata from gathered metadata payload."""
    combined_metadata: dict[str, Any] = {}
    combined_metadata.update(metadata_payload or {})
    return combined_metadata


def close_open_tail_segments(
    *,
    current_content_segment: dict[str, Any] | None,
) -> None:
    """Close dangling content tail segment before persisting.

    Provider reasoning/thinking is intentionally not a cognitive segment live/snapshot
    owner. Its live owner is the dedicated ``thinking`` SSE event, and its durable
    continuity owner is assistant content. Keep this helper scoped to segment owners
    that still exist in ``StreamingHandler.cognitive_segments``.
    """
    if current_content_segment and not current_content_segment.get("isClosed"):
        current_content_segment["isClosed"] = True
