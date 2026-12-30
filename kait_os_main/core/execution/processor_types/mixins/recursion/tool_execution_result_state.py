"""Structured tool-result success/error classification.

This module owns the contract that normal TOOL_EVENT_RESULT payloads may still
represent business/process failure without being transported as TOOL_EVENT_ERROR.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.error_payload import normalize_error_payload
from kait_os_main.tools.tool_executor_parts.core.contracts.result_contracts import ToolExecutorContractsMixin

_RESULT_CONTRACT_INSPECTOR = ToolExecutorContractsMixin()


def tool_result_event_indicates_error(
    event_data: Mapping[str, Any],
    *,
    tool_result_content: Any | None = None,
) -> bool:
    """Return true when a normal tool_result event carries a failure contract.

    Some tool handlers return structured failures as TOOL_EVENT_RESULT payloads
    rather than TOOL_EVENT_ERROR events. Compact-card projection made that
    distinction more visible: without this guard the recursion state, journal
    barrier, and final transcript can mark a failed tool result as successful.
    """

    event_inspection = _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(dict(event_data))
    if event_inspection.get("outcome") in {
        "interrupted",
        "pending_approval",
        "non_terminal",
        "outcome_unknown",
    }:
        return False
    if event_inspection.get("failed"):
        return True
    if tool_result_content is None:
        return False
    return bool(_RESULT_CONTRACT_INSPECTOR.inspect_result_contract(tool_result_content).get("failed"))


def normalize_tool_result_event_error_state(
    event_data: dict[str, Any],
    *,
    tool_result_content: Any | None = None,
) -> bool:
    """Mutate event_data with canonical is_error/status for failed tool_result payloads."""

    is_error = tool_result_event_indicates_error(event_data, tool_result_content=tool_result_content)
    if not is_error:
        return False

    event_data["is_error"] = True
    if str(event_data.get("status") or "").strip().lower() not in {
        "error",
        "failed",
        "failure",
        "timeout",
        "timed_out",
        "cancelled",
        "canceled",
        "not_found",
        "denied",
    }:
        event_data["status"] = "error"

    inspection = _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(tool_result_content)
    if not inspection.get("failed"):
        inspection = _RESULT_CONTRACT_INSPECTOR.inspect_result_contract(event_data)
    error_code = inspection.get("error_code")
    error_message = inspection.get("error_message")
    if error_code and "error_code" not in event_data:
        event_data["error_code"] = error_code
    if error_message and "error" not in event_data:
        event_data["error"] = error_message
    return True

def _build_tool_error_message_metadata(
    event_data: dict[str, Any],
    *,
    default_content: Any = None,
) -> dict[str, Any] | None:
    metadata: dict[str, Any] = {}
    error_payload_value = event_data.get("error_payload")
    error_value = error_payload_value if error_payload_value is not None else event_data.get("error")
    error_code = event_data.get("error_code")

    if error_value is not None or error_code:
        metadata["error"] = normalize_error_payload(error_value or default_content, default_code=error_code or None)
    if error_code and "error_code" not in metadata:
        metadata["error_code"] = str(error_code)

    invalid_tool_arguments = event_data.get("invalid_tool_arguments")
    if isinstance(invalid_tool_arguments, dict) and invalid_tool_arguments:
        metadata["invalid_tool_arguments"] = invalid_tool_arguments

    if metadata:
        metadata.setdefault("is_error_fallback", True)
        return metadata
    return None

def _is_interrupted_tool_result_event(event_data: Mapping[str, Any]) -> bool:
    if event_data.get("interrupted") is True:
        return True
    status = str(event_data.get("status") or "").strip().lower()
    if status == "interrupted":
        return True
    interrupted_reason = str(event_data.get("interrupted_reason") or "").strip()
    return bool(interrupted_reason)


__all__ = [
    "tool_result_event_indicates_error",
    "normalize_tool_result_event_error_state",
    "_build_tool_error_message_metadata",
    "_is_interrupted_tool_result_event",
]
