"""Final-synthesis journal watermark contract.

The live recursion cursor may continue advancing while a provider response is in
flight.  A terminal projection must therefore carry the cursor captured *before*
the provider call that produced its final answer, not a later persistence-time
snapshot.
"""

from __future__ import annotations

from typing import Any

RUNTIME_WAKE_CATCHUP_CURSOR_KEY = "runtime_wake_catchup_cursor"
FINAL_SYNTHESIS_INPUT_CURSOR_KEY = "final_synthesis_input_cursor"
FINAL_SYNTHESIS_INPUT_CURSOR_SCHEMA = "kait.final_synthesis_input_cursor.v1"


def _require_nonnegative_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Final-synthesis cursor {field_name} must be a nonnegative integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Final-synthesis cursor {field_name} must be a nonnegative integer"
        ) from exc
    if normalized < 0:
        raise ValueError(f"Final-synthesis cursor {field_name} must be a nonnegative integer")
    return normalized


def build_final_synthesis_input_cursor(
    *,
    execution_id: Any,
    journal_seq: Any,
    pending_input_revision: Any = 0,
) -> dict[str, Any]:
    normalized_execution_id = str(execution_id or "").strip()
    if not normalized_execution_id:
        raise ValueError("Final-synthesis cursor requires execution_id")
    return {
        "schema": FINAL_SYNTHESIS_INPUT_CURSOR_SCHEMA,
        "execution_id": normalized_execution_id,
        "journal_seq": _require_nonnegative_int(journal_seq, field_name="journal_seq"),
        "pending_input_revision": _require_nonnegative_int(
            pending_input_revision,
            field_name="pending_input_revision",
        ),
    }


def validate_final_synthesis_input_cursor(
    value: Any,
    *,
    expected_execution_id: Any | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Final-synthesis cursor must be an object")
    if value.get("schema") != FINAL_SYNTHESIS_INPUT_CURSOR_SCHEMA:
        raise ValueError("Final-synthesis cursor schema is invalid")
    normalized = build_final_synthesis_input_cursor(
        execution_id=value.get("execution_id"),
        journal_seq=value.get("journal_seq"),
        pending_input_revision=value.get("pending_input_revision", 0),
    )
    expected = str(expected_execution_id or "").strip()
    if expected and normalized["execution_id"] != expected:
        raise ValueError("Final-synthesis cursor execution identity mismatch")
    return normalized


def freeze_final_synthesis_input_cursor(
    pipeline_state: Any,
    *,
    execution_id: Any,
    journal_seq: Any,
    pending_input_revision: Any = 0,
) -> dict[str, Any] | None:
    if not isinstance(pipeline_state, dict):
        return None
    cursor = build_final_synthesis_input_cursor(
        execution_id=execution_id,
        journal_seq=journal_seq,
        pending_input_revision=pending_input_revision,
    )
    pipeline_state[FINAL_SYNTHESIS_INPUT_CURSOR_KEY] = dict(cursor)
    return dict(cursor)


def capture_final_synthesis_input_cursor(
    pipeline_state: Any,
    *,
    expected_execution_id: Any | None = None,
) -> dict[str, Any] | None:
    if not isinstance(pipeline_state, dict):
        return None
    value = pipeline_state.get(FINAL_SYNTHESIS_INPUT_CURSOR_KEY)
    if value is None:
        return None
    return validate_final_synthesis_input_cursor(
        value,
        expected_execution_id=expected_execution_id,
    )


__all__ = [
    "FINAL_SYNTHESIS_INPUT_CURSOR_KEY",
    "FINAL_SYNTHESIS_INPUT_CURSOR_SCHEMA",
    "RUNTIME_WAKE_CATCHUP_CURSOR_KEY",
    "build_final_synthesis_input_cursor",
    "capture_final_synthesis_input_cursor",
    "freeze_final_synthesis_input_cursor",
    "validate_final_synthesis_input_cursor",
]
