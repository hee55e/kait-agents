"""Shared execution terminal event builders."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.events import EventType
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.execution.pipeline_interrupted_contract import build_pipeline_interrupted_payload


def resolve_deprecated_terminal_event_type(status: str) -> str:
    """Resolve legacy terminal event type for failed/timeout executions."""
    return EventType.EXECUTION_TIMEOUT.value if status == ExecutionStatus.TIMEOUT else EventType.EXECUTION_ERROR.value


def build_failure_terminal_events(
    *,
    execution_id: str,
    status: str,
    final_output: Any | None,
    error_info: dict[str, Any] | None,
    error_traceback: str | None,
    interrupt_mode: str,
    metadata_source: str,
    deprecated_payload: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build terminal failure events in canonical order.

    Contract:
    1) pipeline_interrupted
    2) deprecated execution_error/execution_timeout
    """
    interrupted_event = {
        "event": EventType.PIPELINE_INTERRUPTED.value,
        "data": build_pipeline_interrupted_payload(
            status=status,
            execution_id=execution_id,
            final_response=final_output,
            error_info=error_info,
            error_traceback=error_traceback,
            metadata={"source": metadata_source},
            interrupt_mode=interrupt_mode,
        ),
    }

    deprecated_event_data = (
        dict(deprecated_payload)
        if isinstance(deprecated_payload, dict)
        else {
            "execution_id": execution_id,
            "status": status,
            "final_output": final_output,
            "error_info": error_info,
            "error_traceback": error_traceback,
        }
    )
    deprecated_event_data.setdefault("execution_id", execution_id)
    deprecated_event_data.setdefault("status", status)

    deprecated_event = {
        "event": resolve_deprecated_terminal_event_type(status),
        "data": deprecated_event_data,
    }
    return [interrupted_event, deprecated_event]


__all__ = [
    "build_failure_terminal_events",
    "resolve_deprecated_terminal_event_type",
]
