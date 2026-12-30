"""ExecutionState field mutation helpers.

The DB/session owner remains ``execution_runner``.  These helpers only mutate an
already-loaded ExecutionState-like object after journal facts have been appended,
so the journal-before-projection-commit invariant remains explicit and testable.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def mark_running_state(state: Any, *, started_at: datetime, running_status: str) -> None:
    state.status = running_status
    state.started_at = started_at


def mark_completed_state(state: Any, *, completed_at: datetime, completed_status: str, final_output: Any) -> None:
    state.status = completed_status
    state.completed_at = completed_at
    state.final_output = final_output
    # Completion is the canonical non-error terminal projection. Any stale
    # interruption/failure metadata would make completed executions look
    # incomplete to downstream delegation/read-model consumers.
    state.error_info = None
    state.error_traceback = None


def mark_pipeline_interrupted_state(
    state: Any,
    *,
    status: str,
    timestamp: datetime,
    error_info: dict[str, Any],
    final_response: Any,
) -> None:
    state.status = status
    state.updated_at = timestamp
    state.completed_at = timestamp

    existing_error_info = state.error_info if isinstance(getattr(state, "error_info", None), dict) else {}
    combined_error_info = dict(existing_error_info)
    combined_error_info.update(error_info)
    state.error_info = combined_error_info
    if final_response not in (None, "", []):
        state.final_output = final_response


def mark_status_update_state(
    state: Any,
    *,
    status: str,
    timestamp: datetime,
    error_info: dict[str, Any] | None,
    error_traceback: str | None,
    interrupted_default_error_info: dict[str, Any] | None = None,
) -> None:
    state.status = status
    state.updated_at = timestamp
    state.completed_at = timestamp
    if error_info:
        state.error_info = error_info
    elif interrupted_default_error_info is not None and not isinstance(getattr(state, "error_info", None), dict):
        state.error_info = interrupted_default_error_info
    if error_traceback:
        state.error_traceback = error_traceback
