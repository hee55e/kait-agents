"""
Helpers for handling native tool chunks in streaming response mode.
"""

from __future__ import annotations

from typing import Any


def resolve_native_tool_call_id(
    chunk: dict[str, Any],
    *,
    tool_name: str | None,
    provider_name: str | None,
    step: int,
) -> str:
    """Resolve a stable native tool call id from chunk payload."""
    data = chunk.get("data")
    data_dict = data if isinstance(data, dict) else {}
    return (
        chunk.get("tool_call_id")
        or data_dict.get("tool_id")
        or data_dict.get("tool_use_id")
        or data_dict.get("call_id")
        or data_dict.get("item_id")
        or f"native_{tool_name}_{provider_name}_{step}"
    )


def resolve_native_tool_result_call_id(chunk: dict[str, Any]) -> str | None:
    """Resolve native tool call id for result chunks without inventing a fallback id."""
    data = chunk.get("data")
    data_dict = data if isinstance(data, dict) else {}
    return (
        chunk.get("tool_call_id")
        or data_dict.get("tool_use_id")
        or data_dict.get("tool_id")
        or data_dict.get("call_id")
        or data_dict.get("item_id")
    )


def resolve_native_tool_update_call_id(chunk: dict[str, Any]) -> str | None:
    """Resolve native tool call id for update chunks without inventing a fallback id."""
    return resolve_native_tool_result_call_id(chunk)


def build_native_tool_call_payload(
    *,
    tool_name: str | None,
    provider_name: str | None,
    data: dict[str, Any],
    step: int,
    tool_call_id: str,
) -> dict[str, Any]:
    """Build SSE payload for native_tool_call."""
    return {
        "tool_name": tool_name,
        "provider": provider_name,
        "data": data,
        "step": step,
        "tool_call_id": tool_call_id,
    }


def build_native_tool_result_payload(
    *,
    tool_name: str | None,
    provider_name: str | None,
    data: dict[str, Any],
    step: int,
    tool_call_id: str | None,
) -> dict[str, Any]:
    """Build SSE payload for native_tool_result."""
    return {
        "tool_name": tool_name,
        "provider": provider_name,
        "data": data,
        "step": step,
        "tool_call_id": tool_call_id,
    }


def build_native_tool_update_payload(
    *,
    tool_name: str | None,
    provider_name: str | None,
    data: dict[str, Any],
    step: int,
    processor_name: str | None,
    tool_call_id: str | None = None,
) -> dict[str, Any]:
    """Build SSE payload for native_tool_update."""
    payload = {
        "step": step,
        "tool_name": tool_name,
        "provider": provider_name,
        "data": data,
    }
    if tool_call_id:
        payload["tool_call_id"] = tool_call_id
    if processor_name:
        payload["processor_name"] = processor_name
    return payload
