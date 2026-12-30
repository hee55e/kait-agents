"""
Helpers for media/metadata chunk handling in streaming response mode.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.timestamps import utc_now_iso


def extract_chunk_data(chunk: dict[str, Any]) -> dict[str, Any]:
    """Return chunk['data'] as dict if possible."""
    data = chunk.get("data")
    return data if isinstance(data, dict) else {}


def build_llm_token_payload(
    *,
    step: int,
    processor_name: str | None,
    delta: dict[str, Any],
) -> dict[str, Any]:
    """Build llm_token payload shape."""
    payload = {
        "step": step,
        "delta": delta,
    }
    if processor_name:
        payload["processor_name"] = processor_name
    return payload


def build_media_segment(
    *,
    segment_type: str,
    step: int,
    processor_name: str | None,
    field_name: str,
    field_value: Any,
) -> dict[str, Any]:
    """Build a generic media segment payload."""
    segment = {
        "type": segment_type,
        "timestamp": utc_now_iso(),
        "step": step,
        field_name: field_value,
    }
    if processor_name:
        segment["processor_name"] = processor_name
    return segment


def build_image_generation_event_payload(
    *,
    step: int,
    processor_name: str | None,
    image_data: dict[str, Any],
) -> dict[str, Any]:
    """Build image_generation event payload."""
    payload = {
        "step": step,
        "image": image_data,
    }
    if processor_name:
        payload["processor_name"] = processor_name
    return payload


def build_visual_block_event_payload(
    *,
    step: int,
    processor_name: str | None,
    visual_data: dict[str, Any],
) -> dict[str, Any]:
    """Build visual_block event payload."""
    payload = {
        "step": step,
        "visual_block": visual_data,
    }
    if processor_name:
        payload["processor_name"] = processor_name
    return payload


def build_usage_event_payload(
    *,
    step: int,
    processor_name: str | None,
    usage_data: dict[str, Any],
) -> dict[str, Any]:
    """Build token_usage event payload."""
    payload = {
        "step": step,
        "usage": usage_data,
    }
    if processor_name:
        payload["processor_name"] = processor_name
    return payload
