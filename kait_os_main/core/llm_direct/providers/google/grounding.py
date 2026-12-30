from __future__ import annotations

from typing import Any

from kait_os_main.core.common.enums import SegmentType


def _as_dict(raw_value: Any) -> dict[str, Any] | None:
    return raw_value if isinstance(raw_value, dict) else None


def is_google_maps_grounding_metadata(metadata: Any) -> bool:
    metadata_dict = _as_dict(metadata)
    if not metadata_dict:
        return False

    if metadata_dict.get("googleMapsWidgetContextToken") or metadata_dict.get("google_maps_widget_context_token"):
        return True

    grounding_chunks = metadata_dict.get("groundingChunks") or metadata_dict.get("grounding_chunks") or []
    if not isinstance(grounding_chunks, list):
        return False

    for chunk in grounding_chunks:
        chunk_dict = _as_dict(chunk)
        if not chunk_dict:
            continue
        if _as_dict(chunk_dict.get("maps")):
            return True
    return False


def infer_google_grounding_tool_name(metadata: Any) -> str:
    return "google_maps" if is_google_maps_grounding_metadata(metadata) else "google_search"


def build_google_grounding_native_tool_events(metadata: Any) -> list[dict[str, Any]]:
    """Project Google grounding metadata into provider-neutral native tool events."""
    metadata_dict = _as_dict(metadata)
    if not metadata_dict:
        return []

    tool_name = infer_google_grounding_tool_name(metadata_dict)
    tool_call_id = f"grounding_{id(metadata_dict)}"
    base_payload = {
        "tool_name": tool_name,
        "provider": "gemini",
        "native_tool_provider": "gemini",
        "provider_native_tool_name": "grounding_metadata",
        "attribution_provider": "google",
        "usage_observability": "provider_usage",
        "tool_call_id": tool_call_id,
        "data": metadata_dict,
    }
    return [
        {"type": SegmentType.NATIVE_TOOL_CALL, **base_payload},
        {"type": SegmentType.NATIVE_TOOL_RESULT, **base_payload},
    ]
