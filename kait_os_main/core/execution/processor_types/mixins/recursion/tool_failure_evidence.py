"""Explicit retryability and stable evidence for repeated tool failures.

RecursionState owns the streak; the executor owns threshold admission and
terminal effects. This owner neither reads nor mutates runtime state.
"""
from __future__ import annotations

from hashlib import sha256
from typing import TypedDict

from kait_os_main.core.common.tool_events import TOOL_EVENT_ERROR, TOOL_EVENT_RESULT
from kait_os_main.utils.json_utils import safe_json_dumps


class ToolFailureCandidate(TypedDict):
    signature: str
    tool_name: str
    error_code: str | None
    error_message: str | None
    correctable: bool
    hint: str | None


_VOLATILE_TOOL_FAILURE_SIGNATURE_KEYS = frozenset(
    {
        "command_id",
        "created_at",
        "duration_ms",
        "elapsed_ms",
        "ended_at",
        "event_id",
        "execution_id",
        "finished_at",
        "journal_seq",
        "request_id",
        "response_id",
        "seq",
        "started_at",
        "timestamp",
        "trace_id",
        "turn_id",
        "updated_at",
    }
)


# Keys that may carry a nested tool result/error payload. Handler envelopes use
# error/result/data/payload/output, while the public error projection nests the
# contract under details/detail. A walker that knows only some of these loses
# flags such as correctable and silently downgrades the circuit threshold, so
# every walk below reads this one list instead of repeating its own copy.
_NESTED_PAYLOAD_KEYS = ("error", "result", "data", "payload", "output", "details", "detail")


def _coerce_explicit_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return None


def _find_explicit_retryability(value: object) -> bool | None:
    if isinstance(value, dict):
        for key in ("retriable", "retryable"):
            if key in value:
                resolved = _coerce_explicit_bool(value.get(key))
                if resolved is not None:
                    return resolved
        for key in _NESTED_PAYLOAD_KEYS:
            if key in value:
                resolved = _find_explicit_retryability(value.get(key))
                if resolved is not None:
                    return resolved
    elif isinstance(value, (list, tuple)):
        for item in value:
            resolved = _find_explicit_retryability(item)
            if resolved is not None:
                return resolved
    return None


def _find_explicit_correctability(value: object) -> bool:
    """Read the tool-declared ``correctable`` flag.

    A correctable failure cannot succeed by resending the identical request, so it
    stays non-retryable. The flag only tells the circuit that the caller owns the
    fix, which is what justifies extra correction attempts before the turn ends.
    """
    if isinstance(value, dict):
        if "correctable" in value:
            resolved = _coerce_explicit_bool(value.get("correctable"))
            if resolved is not None:
                return resolved
        for key in _NESTED_PAYLOAD_KEYS:
            if key in value and _find_explicit_correctability(value.get(key)):
                return True
    elif isinstance(value, (list, tuple)):
        for item in value:
            if _find_explicit_correctability(item):
                return True
    return False


def _find_failure_hint(value: object) -> str | None:
    if isinstance(value, dict):
        hint = str(value.get("hint") or "").strip()
        if hint:
            return hint
        for key in _NESTED_PAYLOAD_KEYS:
            if key in value:
                nested = _find_failure_hint(value.get(key))
                if nested:
                    return nested
    elif isinstance(value, (list, tuple)):
        for item in value:
            nested = _find_failure_hint(item)
            if nested:
                return nested
    return None


def _find_failure_error_details(value: object) -> tuple[str | None, str | None]:
    if not isinstance(value, dict):
        return None, None
    code = str(value.get("error_code") or "").strip() or None
    message = str(value.get("error_message") or "").strip() or None
    error_value = value.get("error")
    if isinstance(error_value, dict):
        code = code or str(error_value.get("code") or "").strip() or None
        message = message or str(error_value.get("message") or "").strip() or None
    elif not message and isinstance(error_value, str):
        message = error_value.strip() or None
    if code or message:
        return code, message
    for key in _NESTED_PAYLOAD_KEYS:
        nested_code, nested_message = _find_failure_error_details(value.get(key))
        if nested_code or nested_message:
            return nested_code, nested_message
    return None, None


def _stable_tool_failure_value(value: object) -> object:
    if isinstance(value, dict):
        normalized: dict[str, object] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            lowered = key.lower()
            if lowered in _VOLATILE_TOOL_FAILURE_SIGNATURE_KEYS:
                continue
            if lowered.endswith("_timestamp") or lowered.endswith("_trace_id"):
                continue
            normalized[key] = _stable_tool_failure_value(item)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_stable_tool_failure_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _build_non_retryable_failure_candidate(event: dict[str, object]) -> ToolFailureCandidate | None:
    event_type = event.get("event")
    event_data = event.get("data")
    if event_type not in {TOOL_EVENT_RESULT, TOOL_EVENT_ERROR} or not isinstance(event_data, dict):
        return None
    if _find_explicit_retryability(event_data) is not False:
        return None
    if event_data.get("interrupted") is True or str(event_data.get("status") or "").strip().lower() == "interrupted":
        return None
    if event_type == TOOL_EVENT_RESULT and event_data.get("is_error") is not True:
        return None

    tool_name = str(event_data.get("tool_name") or event_data.get("name") or "unknown").strip() or "unknown"
    tool_args = event_data.get("tool_args")
    if tool_args is None:
        tool_args = event_data.get("args", {})
    result_value = event_data.get("result")
    if result_value is None:
        result_value = event_data.get("output")
    if result_value is None:
        result_value = event_data.get("error_payload") or event_data.get("error")
    error_code, error_message = _find_failure_error_details(event_data)
    correctable = _find_explicit_correctability(event_data)
    hint = _find_failure_hint(event_data)
    stable_result = _stable_tool_failure_value(result_value)
    stable_payload = {
        "tool_call": {"tool": tool_name, "args": _stable_tool_failure_value(tool_args)},
        "error_code": error_code,
        "result": stable_result,
        "retryable": False,
    }
    digest = sha256(
        safe_json_dumps(stable_payload, ensure_ascii=False, sort_keys=True).encode("utf-8", errors="replace")
    ).hexdigest()
    return {
        "signature": digest,
        "tool_name": tool_name,
        "error_code": error_code,
        "error_message": error_message,
        "correctable": correctable,
        "hint": hint,
    }


def _build_repeated_non_retryable_failure_visible_output(
    *,
    tool_name: str,
    error_code: str | None,
    error_message: str | None,
    count: int,
    hint: str | None = None,
) -> str:
    error_label = error_code or "tool failure"
    output = f"Stopped retrying {tool_name} after the same non-retryable {error_label} failure repeated {count} times."
    if error_message:
        output = f"{output} {error_message}"
    if hint:
        output = f"{output} {hint}"
    return output
