from __future__ import annotations

import json
from typing import Any

from kait_os_main.core.common.content import extract_text, extract_thinking_text
from kait_os_main.core.common.enums import ContentPartType


def _get_attr_or_item(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _build_invalid_tool_arguments_payload(
    raw_arguments: str,
    *,
    error: str,
    reason: str = "invalid_json",
) -> dict[str, Any]:
    return {
        "reason": reason,
        "raw": raw_arguments,
        "wrapped": {"INVALID_JSON": raw_arguments},
        "error": error,
    }


def parse_openai_message_tool_calls(message_obj: Any) -> list[dict[str, Any]] | None:
    tool_calls = _get_attr_or_item(message_obj, "tool_calls")
    if not tool_calls:
        return None

    parsed_tool_calls: list[dict[str, Any]] = []
    for tool_call in tool_calls:
        function = _get_attr_or_item(tool_call, "function")
        raw_arguments = _get_attr_or_item(function, "arguments")
        tool_call_payload: dict[str, Any] = {
            "id": _get_attr_or_item(tool_call, "id"),
            "name": _get_attr_or_item(function, "name"),
            "args": {},
        }

        if isinstance(raw_arguments, dict):
            tool_call_payload["args"] = raw_arguments
        elif isinstance(raw_arguments, str):
            try:
                decoded_arguments = json.loads(raw_arguments)
            except json.JSONDecodeError as exc:
                tool_call_payload["invalid_tool_arguments"] = _build_invalid_tool_arguments_payload(
                    raw_arguments,
                    error=str(exc),
                )
            else:
                if isinstance(decoded_arguments, dict):
                    tool_call_payload["args"] = decoded_arguments
                else:
                    tool_call_payload["invalid_tool_arguments"] = _build_invalid_tool_arguments_payload(
                        raw_arguments,
                        reason="invalid_shape",
                        error=(
                            "Tool arguments must decode to a JSON object; "
                            f"got {type(decoded_arguments).__name__}."
                        ),
                    )
        elif raw_arguments is not None:
            raw_text = str(raw_arguments)
            tool_call_payload["invalid_tool_arguments"] = _build_invalid_tool_arguments_payload(
                raw_text,
                reason="invalid_shape",
                error=(
                    "Tool arguments must be a JSON object or JSON string; "
                    f"got {type(raw_arguments).__name__}."
                ),
            )

        parsed_tool_calls.append(tool_call_payload)
    return parsed_tool_calls


def _normalize_reasoning_content(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    extracted = extract_text(value).strip()
    return extracted or None


def extract_reasoning_content_from_message(message: Any) -> str | None:
    """Resolve reasoning continuity from canonical assistant content only."""

    thinking_text = extract_thinking_text(getattr(message, "content", None))
    if thinking_text:
        return thinking_text

    return None


def build_openai_compat_assistant_content(
    content: Any,
    tool_calls: list[dict[str, Any]] | None,
    *,
    thinking: Any = None,
    provider: str | None = None,
) -> str | list[dict[str, Any]]:
    """Materialize chat-completions text/tool_calls into canonical assistant content."""
    normalized_thinking = _normalize_reasoning_content(thinking)
    normalized_tool_calls = tool_calls or []
    if not normalized_tool_calls and not normalized_thinking:
        return content or ""

    parts: list[dict[str, Any]] = []
    if normalized_thinking and not extract_thinking_text(content).strip():
        thinking_part = {"type": "thinking", "thinking": normalized_thinking}
        if isinstance(provider, str) and provider.strip():
            thinking_part["provider"] = provider.strip()
        parts.append(thinking_part)

    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                parts.append(item)
            elif item is not None:
                parts.append({"type": "text", "text": str(item)})
    elif isinstance(content, str):
        if content:
            parts.append({"type": "text", "text": content})
    elif content is not None:
        parts.append({"type": "text", "text": str(content)})

    for tool_call in normalized_tool_calls:
        part = {
            "type": ContentPartType.TOOL_USE.value,
            "name": tool_call.get("name") or "unknown_function",
            "input": tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {},
        }
        tool_call_id = tool_call.get("id")
        if isinstance(tool_call_id, str) and tool_call_id.strip():
            part["id"] = tool_call_id.strip()
        parts.append(part)

    return parts
