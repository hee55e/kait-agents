"""Layer-neutral projection contract for session continuation admission."""

from __future__ import annotations

from typing import Any

from sqlalchemy import or_

from kait_os_main.db_models.execution_state import ExecutionState

ADMISSION_STATE_CANDIDATE = "candidate"
ADMISSION_STATE_RUNNABLE = "runnable"
ADMISSION_STATE_DEFERRED = "deferred"
ADMISSION_STATE_SUPPRESSED = "suppressed"

QUEUE_STATE_NOT_ENQUEUED = "not_enqueued"
QUEUE_STATE_ENQUEUE_CLAIMED = "enqueue_claimed"
QUEUE_STATE_ENQUEUED = "enqueued"
QUEUE_STATE_ENQUEUE_FAILED = "enqueue_failed"

SESSION_CONTINUATION_ADMISSION_METADATA_KEY = "session_continuation_admission"
SESSION_CONTINUATION_ADMISSION_VERSION = 1


def get_session_continuation_admission(value: Any) -> dict[str, Any]:
    """Return a detached admission marker from a state or input-data mapping."""

    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    marker = metadata.get(SESSION_CONTINUATION_ADMISSION_METADATA_KEY)
    return dict(marker) if isinstance(marker, dict) else {}


def is_non_runnable_session_continuation(value: object) -> bool:
    return get_session_continuation_admission(value).get("state") in {
        ADMISSION_STATE_DEFERRED,
        ADMISSION_STATE_SUPPRESSED,
    }


def session_continuation_state_expression():
    return ExecutionState.input_data["metadata"][SESSION_CONTINUATION_ADMISSION_METADATA_KEY][
        "state"
    ].as_string()


def session_continuation_queue_state_expression():
    return ExecutionState.input_data["metadata"][SESSION_CONTINUATION_ADMISSION_METADATA_KEY][
        "queue_state"
    ].as_string()


def session_continuation_settled_enqueue_generation_expression():
    return ExecutionState.input_data["metadata"][SESSION_CONTINUATION_ADMISSION_METADATA_KEY][
        "settled_enqueue_process_generation"
    ].as_string()


def runnable_execution_filter_expression():
    state_expression = session_continuation_state_expression()
    return or_(
        state_expression.is_(None),
        state_expression == ADMISSION_STATE_RUNNABLE,
    )


def deferred_execution_filter_expression():
    return session_continuation_state_expression() == ADMISSION_STATE_DEFERRED


__all__ = [
    "ADMISSION_STATE_CANDIDATE",
    "ADMISSION_STATE_DEFERRED",
    "ADMISSION_STATE_RUNNABLE",
    "ADMISSION_STATE_SUPPRESSED",
    "QUEUE_STATE_ENQUEUE_CLAIMED",
    "QUEUE_STATE_ENQUEUE_FAILED",
    "QUEUE_STATE_ENQUEUED",
    "QUEUE_STATE_NOT_ENQUEUED",
    "SESSION_CONTINUATION_ADMISSION_METADATA_KEY",
    "SESSION_CONTINUATION_ADMISSION_VERSION",
    "deferred_execution_filter_expression",
    "get_session_continuation_admission",
    "is_non_runnable_session_continuation",
    "runnable_execution_filter_expression",
    "session_continuation_queue_state_expression",
    "session_continuation_settled_enqueue_generation_expression",
    "session_continuation_state_expression",
]
