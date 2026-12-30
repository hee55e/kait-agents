"""Provider-neutral finish-reason normalization helpers."""

from __future__ import annotations

from typing import Any

_MAX_TOKEN_FINISH_REASONS = {
    "length",
    "max_output_length",
    "max_output_tokens",
    "max_token",
    "max_tokens",
    "token_limit",
}
_NON_TERMINAL_FINISH_REASONS = {
    "finish_reason_unspecified",
    "none",
    "unknown",
    "unspecified",
}


def normalize_finish_reason(value: Any) -> str | None:
    """Normalize SDK enum/string finish reasons without losing their meaning."""
    if value is None:
        return None

    enum_value = getattr(value, "value", value)
    if isinstance(enum_value, str) and enum_value.strip():
        raw = enum_value
    else:
        enum_name = getattr(value, "name", None)
        raw = enum_name if isinstance(enum_name, str) and enum_name.strip() else str(enum_value)

    normalized = raw.strip()
    if not normalized:
        return None
    if "." in normalized:
        normalized = normalized.rsplit(".", 1)[-1]
    return normalized.lower().replace("-", "_").replace(" ", "_")


def build_finish_reason_metadata(value: Any) -> dict[str, Any] | None:
    """Build the shared response metadata contract for a provider finish reason."""
    finish_reason = normalize_finish_reason(value)
    if not finish_reason or finish_reason in _NON_TERMINAL_FINISH_REASONS:
        return None

    metadata: dict[str, Any] = {
        "finish_reason": finish_reason,
        "response_status": "completed",
    }
    if finish_reason in _MAX_TOKEN_FINISH_REASONS:
        metadata["response_status"] = "incomplete"
        metadata["incomplete_details"] = {"reason": "max_output_tokens"}
    return metadata


def build_finish_reason_event(value: Any) -> dict[str, Any] | None:
    """Build a streaming response_metadata event for a provider finish reason."""
    metadata = build_finish_reason_metadata(value)
    if metadata is None:
        return None
    return {"type": "response_metadata", **metadata}


def extract_google_finish_reason(payload: Any) -> Any:
    """Return the first Gemini/Cloud Code candidate finish reason, if present."""
    response = _get_attr_or_item(payload, "response")
    if response is not None:
        payload = response

    candidates = _get_attr_or_item(payload, "candidates")
    if not isinstance(candidates, (list, tuple)):
        return None

    for candidate in candidates:
        finish_reason = _get_attr_or_item(candidate, "finish_reason")
        if finish_reason is None:
            finish_reason = _get_attr_or_item(candidate, "finishReason")
        if finish_reason is not None:
            return finish_reason
    return None


def _get_attr_or_item(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)
