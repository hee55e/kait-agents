"""Shared helpers for structured error payload contracts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TypedDict

from kait_os_main.core.common.error_taxonomy import classify_error_value
from kait_os_main.core.common.payload_text import coerce_payload_text
from kait_os_main.utils.json_utils import JSONValue, to_bounded_json_compatible
from kait_os_main.utils.logger import redact_sensitive_text


def _safe_text(value: object) -> str:
    text = coerce_payload_text(value, default="Unknown error").strip()
    return text or "Unknown error"


_SENSITIVE_RAW_ERROR_KEY_RE = re.compile(
    r"(?i)(authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|client[_-]?secret|password|passwd|secret|credential|cookie|set-cookie)"
)
_REDACTED_SECRET = "[REDACTED]"


class RawErrorSnapshot(TypedDict, total=False):
    _non_serializable_type: str
    type: str
    message: str
    args: JSONValue
    status_code: JSONValue
    status: JSONValue
    code: JSONValue
    param: JSONValue
    request_id: JSONValue
    response: JSONValue
    body: JSONValue
    close_code: JSONValue
    close_reason: JSONValue
    value: JSONValue


class ErrorPayload(TypedDict, total=False):
    message: str
    code: str
    details: object
    recoverable: bool


class TypedErrorPayload(ErrorPayload, total=False):
    error_category: str
    error_type: str
    severity: str
    classification_code: str
    exception_type: str


def _is_sensitive_raw_error_key(key: object) -> bool:
    return bool(_SENSITIVE_RAW_ERROR_KEY_RE.search(str(key or "")))


def _redact_raw_error_snapshot_value(value: object, *, parent_key: object | None = None) -> JSONValue:
    """Return a JSON-compatible diagnostic value with credentials removed.

    Provider SDK error objects often carry request headers, response bodies, and
    exception messages. Those fields are useful forensic evidence, but raw
    credentials must never survive into stream/error metadata. Redaction happens
    after bounding so it covers serialized provider objects as well as plain
    strings while preserving non-secret diagnostic structure.
    """
    if _is_sensitive_raw_error_key(parent_key):
        return _REDACTED_SECRET
    if isinstance(value, Mapping):
        redacted: dict[str, JSONValue] = {}
        for key, item in value.items():
            redacted[str(key)] = _redact_raw_error_snapshot_value(item, parent_key=key)
        return redacted
    if isinstance(value, list):
        return [_redact_raw_error_snapshot_value(item, parent_key=parent_key) for item in value]
    if isinstance(value, tuple):
        return [_redact_raw_error_snapshot_value(item, parent_key=parent_key) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


def _is_websockets_connection_closed(value: object) -> bool:
    value_type = type(value)
    return (
        getattr(value_type, "__module__", "") == "websockets.exceptions"
        and getattr(value_type, "__name__", "").startswith("ConnectionClosed")
    )


def _apply_websockets_connection_closed_snapshot(payload: RawErrorSnapshot, value: object) -> None:
    """Extract websocket close diagnostics without touching deprecated properties."""
    close_code = getattr(value, "close_code", None)
    close_reason = getattr(value, "close_reason", None)
    rcvd = getattr(value, "rcvd", None)
    sent = getattr(value, "sent", None)

    if rcvd is not None:
        if close_code is None:
            close_code = getattr(rcvd, "code", None)
        if close_reason is None:
            close_reason = getattr(rcvd, "reason", None)
    if sent is not None and close_reason is None:
        close_reason = getattr(sent, "reason", None)

    if close_code is None and rcvd is None and sent is None:
        # websockets.ConnectionClosed.code deprecated property reports 1006 in
        # this no-close-frame case. Preserve the diagnostic without accessing it.
        close_code = 1006

    normalized_code = to_bounded_json_compatible(close_code, max_depth=4, max_items=32) if close_code is not None else None
    normalized_reason = (
        to_bounded_json_compatible(close_reason, max_depth=4, max_items=32)
        if close_reason not in (None, "")
        else None
    )
    if normalized_code is not None:
        payload.setdefault("code", normalized_code)
        payload.setdefault("close_code", normalized_code)
    if normalized_reason is not None:
        payload.setdefault("close_reason", normalized_reason)


def normalize_raw_error_snapshot(value: object) -> RawErrorSnapshot:
    """Preserve provider/runtime error details as bounded diagnostics.

    Provider SDK exceptions may expose response objects that recursively contain
    exception/response snapshots. Raw-error evidence is useful, but it is not a
    completed-history owner and must stay bounded before it reaches stream
    metadata persistence.
    """
    is_websockets_connection_closed = _is_websockets_connection_closed(value)
    if isinstance(value, BaseException):
        payload: RawErrorSnapshot = {"_non_serializable_type": type(value).__name__}
        payload["type"] = type(value).__name__
        message = str(value)
        if message:
            payload["message"] = message
        if value.args:
            payload["args"] = to_bounded_json_compatible(value.args, max_depth=6, max_items=32)
    else:
        snapshot = to_bounded_json_compatible(value, max_depth=12, max_items=128)
        if isinstance(snapshot, dict):
            payload = dict(snapshot)
        else:
            payload = {"value": snapshot}
        payload.setdefault("type", type(value).__name__)

    attrs = ("status_code", "status", "param", "request_id") if is_websockets_connection_closed else ("status_code", "status", "code", "param", "request_id")
    for attr in attrs:
        attr_value = getattr(value, attr, None)
        if attr_value is not None:
            payload.setdefault(attr, to_bounded_json_compatible(attr_value, max_depth=4, max_items=32))
    if is_websockets_connection_closed:
        _apply_websockets_connection_closed_snapshot(payload, value)

    response = getattr(value, "response", None)
    if response is not None:
        payload.setdefault(
            "response",
            to_bounded_json_compatible(response, max_depth=6, max_items=64),
        )

    body = getattr(value, "body", None)
    if body is not None:
        payload.setdefault("body", to_bounded_json_compatible(body, max_depth=8, max_items=128))

    redacted_payload = _redact_raw_error_snapshot_value(payload)
    if not isinstance(redacted_payload, Mapping):
        return {"value": redacted_payload}
    return {str(key): item for key, item in redacted_payload.items() if item is not None}


def _normalize_websocket_close_code(value: object) -> int | None:
    """Return a bounded integer close code without treating bool as an int."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
    else:
        return None
    return parsed if 0 <= parsed <= 65535 else None


def normalize_websocket_close_receipt(receipt: Mapping[str, object]) -> dict[str, object]:
    """Promote bounded nested WebSocket close evidence into canonical receipt fields.

    ``provider_raw_error`` is the durable bounded snapshot owner, but downstream
    consumers should not need provider-specific nested-field knowledge. A lone
    valid top-level value remains backward compatible and a lone nested value is
    promoted. Dual-source evidence is canonical only when both values are valid
    and equal; conflict or an explicitly malformed second source invalidates the
    canonical code with ``None`` so repeated normalization remains fail-closed.
    """

    normalized = {str(key): value for key, value in receipt.items()}
    top_level_key = "codex_websocket_close_code"
    top_level_present = top_level_key in receipt
    top_level_code = _normalize_websocket_close_code(receipt.get(top_level_key))
    raw_error_present = "provider_raw_error" in receipt
    raw_error = receipt.get("provider_raw_error")
    nested = raw_error if isinstance(raw_error, Mapping) else None
    nested_code_present = nested is not None and "close_code" in nested
    nested_code = (
        _normalize_websocket_close_code(nested.get("close_code"))
        if nested_code_present
        else None
    )

    if not top_level_present:
        if nested_code is not None:
            normalized[top_level_key] = nested_code
    elif top_level_code is not None and raw_error_present:
        if nested is None or (
            nested_code_present
            and (nested_code is None or nested_code != top_level_code)
        ):
            normalized[top_level_key] = None

    if "codex_websocket_close_reason" not in receipt and nested is not None:
        raw_reason = nested.get("close_reason")
        if isinstance(raw_reason, str) and raw_reason.strip():
            normalized["codex_websocket_close_reason"] = raw_reason.strip()

    return normalized


def resolve_websocket_close_code(receipt: Mapping[str, object]) -> int | None:
    """Read the canonical close code after owner-level receipt normalization."""

    normalized = normalize_websocket_close_receipt(receipt)
    return _normalize_websocket_close_code(normalized.get("codex_websocket_close_code"))


def normalize_error_payload(
    value: object,
    *,
    default_code: str | None = None,
    default_message: str = "Unknown error",
) -> ErrorPayload:
    """
    Normalize heterogeneous error values into a stable object contract.

    Contract:
    - message: str (always present)
    - code: str (optional)
    - details: object (optional)
    - recoverable: bool (optional)
    """
    payload: ErrorPayload = {}

    if isinstance(value, BaseException):
        message_candidate = value.args[0] if value.args else type(value).__name__
        message = coerce_payload_text(message_candidate, default=default_message).strip() or default_message
        payload["message"] = message
        payload["code"] = default_code or type(value).__name__
        return payload

    if isinstance(value, dict):
        nested_error = value.get("error")
        nested_error_mapping = nested_error if isinstance(nested_error, Mapping) else None
        message_candidate = (
            value.get("message")
            or value.get("error_message")
            or (nested_error_mapping.get("message") if nested_error_mapping else None)
            or value.get("detail")
            or (nested_error_mapping.get("detail") if nested_error_mapping else None)
            or value.get("reason")
            or (nested_error_mapping.get("reason") if nested_error_mapping else None)
            or value.get("error")
        )
        payload["message"] = _safe_text(message_candidate) if message_candidate is not None else _safe_text(value)

        code = (
            value.get("code")
            or value.get("error_code")
            or (nested_error_mapping.get("code") if nested_error_mapping else None)
            or (nested_error_mapping.get("error_code") if nested_error_mapping else None)
            or default_code
        )
        if code is not None:
            payload["code"] = _safe_text(code)

        if "details" in value and value.get("details") is not None:
            payload["details"] = value.get("details")
        elif nested_error_mapping and nested_error_mapping.get("details") is not None:
            payload["details"] = nested_error_mapping.get("details")
        elif "context" in value and value.get("context") is not None:
            payload["details"] = value.get("context")

        recoverable = value.get("recoverable")
        if not isinstance(recoverable, bool) and nested_error_mapping:
            recoverable = nested_error_mapping.get("recoverable")
        if isinstance(recoverable, bool):
            payload["recoverable"] = recoverable

        return payload

    if isinstance(value, str):
        payload["message"] = value.strip() or default_message
        if default_code is not None:
            payload["code"] = default_code
        return payload

    payload["message"] = _safe_text(value)
    if default_code is not None:
        payload["code"] = default_code
    return payload


def normalize_typed_error_payload(
    value: object,
    *,
    default_code: str | None = None,
    default_message: str = "Unknown error",
) -> TypedErrorPayload:
    """Normalize an error payload and attach shared taxonomy fields.

    ``normalize_error_payload`` is intentionally kept backward-compatible for
    existing exact-shape callers. New diagnostics/storage boundaries should use
    this typed variant when they need stable category/severity/recoverability
    fields for filtering and warning traces.
    """
    payload = normalize_error_payload(
        value,
        default_code=default_code,
        default_message=default_message,
    )
    classification = classify_error_value(value)
    typed_fields = classification.to_dict()
    for key, item in typed_fields.items():
        if key == "recoverable" and "recoverable" in payload:
            continue
        payload.setdefault(key, item)
    if isinstance(value, BaseException):
        payload.setdefault("exception_type", type(value).__name__)
    return payload


def extract_error_message(value: object, *, default_message: str = "Unknown error") -> str:
    """Extract user-facing error message from arbitrary payload."""
    payload = normalize_error_payload(value, default_message=default_message)
    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return message
    return default_message


__all__ = [
    "normalize_error_payload",
    "normalize_raw_error_snapshot",
    "normalize_typed_error_payload",
    "extract_error_message",
]
