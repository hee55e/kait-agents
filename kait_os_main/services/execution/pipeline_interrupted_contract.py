"""Canonical payload helpers for pipeline_interrupted terminal events."""

from __future__ import annotations

import copy
from typing import Any

from kait_os_main.core.common.interrupted_policy import resolve_interrupted_reason_policy
from kait_os_main.core.common.persistable_processors import set_persistable_processors
from kait_os_main.db_models.execution_state import ExecutionStatus

TERMINAL_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.TIMEOUT,
        ExecutionStatus.INTERRUPTED,
    }
)

_MISSING_DIAGNOSTIC_VALUES = (None, "", [])


def is_terminal_execution_status(status: str | None) -> bool:
    if not status:
        return False
    return str(status).lower() in TERMINAL_EXECUTION_STATUSES


def derive_pipeline_interrupted_reason(
    *,
    status: str | None,
    error_info: dict[str, Any] | None,
    fallback: str = "interrupted",
) -> str:
    if isinstance(error_info, dict):
        for key in ("reason", "normalized_reason", "code", "error_code"):
            value = error_info.get(key)
            if value not in (None, ""):
                return str(value)

    normalized_status = str(status or "").strip().lower()
    if normalized_status == ExecutionStatus.TIMEOUT:
        return "timeout"
    if normalized_status == ExecutionStatus.FAILED:
        return "error"
    if normalized_status == ExecutionStatus.INTERRUPTED:
        return "cancelled"

    if isinstance(error_info, dict):
        for key in ("message", "detail"):
            value = error_info.get(key)
            if value not in (None, ""):
                return str(value)

    return fallback


def _resolve_nested_diagnostic(
    payload: dict[str, Any],
    key: str,
    *,
    owner_label: str,
) -> Any:
    root_value = payload.get(key)
    stream_error = payload.get("stream_error")
    stream_error_value = stream_error.get(key) if isinstance(stream_error, dict) else None

    root_present = root_value not in _MISSING_DIAGNOSTIC_VALUES
    stream_error_present = stream_error_value not in _MISSING_DIAGNOSTIC_VALUES
    if root_present and stream_error_present and root_value != stream_error_value:
        raise ValueError(
            f"pipeline_interrupted {owner_label} diagnostic conflict for {key}: "
            "root payload and stream_error carry different values"
        )
    if root_present:
        return root_value
    if stream_error_present:
        return stream_error_value
    return None


def _resolve_interrupted_metadata_diagnostic(
    metadata_payload: dict[str, Any],
    key: str,
) -> Any:
    return _resolve_nested_diagnostic(metadata_payload, key, owner_label="metadata")


def _resolve_interrupted_error_info_diagnostic(
    error_info_payload: dict[str, Any],
    key: str,
) -> Any:
    return _resolve_nested_diagnostic(error_info_payload, key, owner_label="error_info")


def build_pipeline_interrupted_payload(
    *,
    status: str | None,
    execution_id: str | None = None,
    final_response: Any = "",
    error_info: dict[str, Any] | None = None,
    error_traceback: str | None = None,
    metadata: dict[str, Any] | None = None,
    interrupt_mode: str = "cancel",
    reason: str | None = None,
    has_renderable_progress: bool = False,
) -> dict[str, Any]:
    resolved_reason = str(
        reason
        or derive_pipeline_interrupted_reason(
            status=status,
            error_info=error_info,
        )
    )
    reason_policy = resolve_interrupted_reason_policy(
        interrupt_mode=interrupt_mode,
        event_reason=resolved_reason,
        has_renderable_progress=has_renderable_progress,
    )

    payload: dict[str, Any] = {
        "final_response": final_response if final_response is not None else "",
        "interrupted": True,
        "reason": resolved_reason,
        "reason_category": reason_policy.get("category"),
        "reason_policy": reason_policy,
        "should_persist_interrupted": bool(reason_policy.get("should_persist_backend")),
        "pipeline_state": {},
        "metadata": dict(metadata) if isinstance(metadata, dict) else {},
        "title": reason_policy.get("ui_title") or "Pipeline interrupted",
        "interrupted_badge": reason_policy.get("ui_badge"),
        "interrupted_message": reason_policy.get("ui_message"),
        "interrupted_severity": reason_policy.get("ux_severity"),
        "interrupted_user_action": reason_policy.get("user_action"),
    }
    set_persistable_processors(payload, [])
    metadata_payload = payload["metadata"] if isinstance(payload.get("metadata"), dict) else {}
    error_info_payload = error_info if isinstance(error_info, dict) else {}
    error_info_stream_error = error_info_payload.get("stream_error") if isinstance(error_info_payload, dict) else None
    if isinstance(error_info_stream_error, dict) and error_info_stream_error:
        metadata_stream_error = metadata_payload.get("stream_error")
        if isinstance(metadata_stream_error, dict) and metadata_stream_error and metadata_stream_error != error_info_stream_error:
            raise ValueError(
                "pipeline_interrupted stream_error diagnostic conflict: "
                "metadata and error_info carry different stream_error payloads"
            )
        metadata_payload.setdefault("stream_error", copy.deepcopy(error_info_stream_error))
        payload["stream_error"] = copy.deepcopy(error_info_stream_error)
    for source_key, target_key in (
        ("openai_response_id", "openai_response_id"),
        ("response_status", "response_status"),
        ("terminal_event_observed", "terminal_event_observed"),
        (
            "response_lifecycle_terminal_event_observed",
            "response_lifecycle_terminal_event_observed",
        ),
        ("provider_error_event_observed", "provider_error_event_observed"),
        ("stream_end_cause", "stream_end_cause"),
        ("retry_provenance", "retry_provenance"),
        ("request_id", "request_id"),
    ):
        metadata_value = _resolve_interrupted_metadata_diagnostic(metadata_payload, source_key)
        error_info_value = _resolve_interrupted_error_info_diagnostic(error_info_payload, source_key)
        if (
            metadata_value not in _MISSING_DIAGNOSTIC_VALUES
            and error_info_value not in _MISSING_DIAGNOSTIC_VALUES
            and metadata_value != error_info_value
        ):
            raise ValueError(
                f"pipeline_interrupted diagnostic conflict for {source_key}: "
                "metadata and error_info carry different values"
            )
        value = metadata_value if metadata_value not in _MISSING_DIAGNOSTIC_VALUES else error_info_value
        if value not in _MISSING_DIAGNOSTIC_VALUES:
            payload[target_key] = copy.deepcopy(value)

    if execution_id:
        payload["execution_id"] = execution_id
    if status:
        payload["status"] = status
    if error_info:
        payload["error_info"] = error_info

    return payload
