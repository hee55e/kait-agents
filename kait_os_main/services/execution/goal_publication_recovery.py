"""Recovery receipts for private assistant publications held behind continuations."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.execution.semantic_durable_ledger import (
    GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION,
    GOAL_PUBLICATION_HELD_SCHEMA_VERSION,
    GOAL_PUBLICATION_RECOVERY_FAILED_SCHEMA_VERSION,
    JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED,
    build_goal_publication_held_idempotency_key,
    build_goal_publication_recovery_failed_idempotency_key,
    build_semantic_checkpoint_metadata,
    project_goal_publication_held_data_for_public,
    require_valid_goal_publication_held_candidate,
)


def _text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _continuation_parent_identity(value: Any) -> tuple[UUID, str] | None:
    input_data = getattr(value, "input_data", value)
    if not isinstance(input_data, dict):
        return None
    if _text(input_data.get("source")) != "goal_continuation":
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None

    parent_execution_id: UUID | None = None
    goal_automation = metadata.get("goal_automation")
    if isinstance(goal_automation, dict):
        parent_execution_id = _uuid(goal_automation.get("parent_execution_id"))
    goal_continue = metadata.get("goal_continue")
    if parent_execution_id is None and isinstance(goal_continue, dict):
        parent_execution_id = _uuid(goal_continue.get("reviewed_execution_id"))
    if parent_execution_id is None:
        parent_execution_id = _uuid(metadata.get("reviewed_execution_id"))

    reviewed_turn_id = _text(metadata.get("reviewed_turn_id"))
    if reviewed_turn_id is None and isinstance(goal_continue, dict):
        reviewed_turn_id = _text(goal_continue.get("reviewed_turn_id"))
    if parent_execution_id is None or reviewed_turn_id is None:
        return None
    return parent_execution_id, reviewed_turn_id


async def append_goal_publication_recovery_failure_if_needed(
    *,
    db: Any,
    continuation_state: Any,
    continuation_status: Any,
    continuation_error_info: Any,
    occurred_at: datetime | None = None,
) -> bool:
    """Append one public failure receipt when a Goal continuation cannot recover a hold."""

    normalized_status = _text(continuation_status)
    if normalized_status not in {"failed", "timeout"}:
        return False
    parent_identity = _continuation_parent_identity(continuation_state)
    if parent_identity is None:
        return False
    parent_execution_id, parent_turn_id = parent_identity
    continuation_execution_id = _uuid(
        getattr(continuation_state, "execution_id", None)
    )
    if continuation_execution_id is None:
        return False

    from kait_os_main.crud.execution import crud_execution_event_journal

    hold_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=parent_execution_id,
        idempotency_key=build_goal_publication_held_idempotency_key(
            execution_id=parent_execution_id,
            turn_id=parent_turn_id,
        ),
    )
    if hold_row is None:
        return False
    continuation_scope = (
        _uuid(getattr(continuation_state, "session_id", None)),
        _uuid(getattr(continuation_state, "ai_instance_id", None)),
        _uuid(getattr(continuation_state, "user_id", None)),
    )
    hold_scope = (
        _uuid(getattr(hold_row, "session_id", None)),
        _uuid(getattr(hold_row, "ai_instance_id", None)),
        _uuid(getattr(hold_row, "user_id", None)),
    )
    if None in continuation_scope or continuation_scope != hold_scope:
        raise ValueError("Goal publication recovery owner scope does not match the held source")

    payload = getattr(hold_row, "payload", None)
    hold_data = payload.get("data") if isinstance(payload, dict) else None
    hold_reason = _text(hold_data.get("reason")) if isinstance(hold_data, dict) else None
    if (
        not isinstance(hold_data, dict)
        or hold_data.get("schema_version") != GOAL_PUBLICATION_HELD_SCHEMA_VERSION
        or hold_data.get("status") != "held"
        or hold_data.get("assistant_projection_committed") is not False
        or hold_data.get("visibility_classification")
        != GOAL_PUBLICATION_HELD_PRIVATE_VISIBILITY_CLASSIFICATION
        or hold_reason is None
    ):
        raise ValueError("Goal publication recovery source hold receipt is invalid")
    require_valid_goal_publication_held_candidate(hold_data.get("candidate"))
    public_hold = project_goal_publication_held_data_for_public(hold_data)

    error_info = continuation_error_info if isinstance(continuation_error_info, dict) else {}
    continuation_reason = _text(error_info.get("reason")) or normalized_status
    event_type = JOURNAL_EVENT_TYPE_GOAL_PUBLICATION_RECOVERY_FAILED
    data = {
        "schema_version": GOAL_PUBLICATION_RECOVERY_FAILED_SCHEMA_VERSION,
        "status": "recovery_failed",
        "reason": "goal_publication_continuation_terminal",
        "source_execution_id": str(parent_execution_id),
        "continuation_execution_id": str(continuation_execution_id),
        "continuation_status": normalized_status,
        "continuation_reason": continuation_reason,
        "publication_hold_reason": hold_reason,
        "assistant_projection_committed": False,
        "candidate_present": bool(public_hold.get("candidate_present")),
        "candidate_sha256": public_hold.get("candidate_sha256"),
        "candidate_utf8_bytes": public_hold.get("candidate_utf8_bytes"),
        "recoverable": True,
        "owner_action": "retry_or_inspect",
        "metadata": build_semantic_checkpoint_metadata(
            event_type=event_type,
            extra={
                "source_execution_id": str(parent_execution_id),
                "continuation_execution_id": str(continuation_execution_id),
                "continuation_status": normalized_status,
            },
        ),
    }
    data = {key: item for key, item in data.items() if item is not None}

    from kait_os_main.services.execution.journal_writer import append_execution_event

    await append_execution_event(
        db,
        execution_id=str(parent_execution_id),
        event_type=event_type,
        source="goal_publication_recovery",
        session_id=getattr(hold_row, "session_id", None),
        ai_instance_id=getattr(hold_row, "ai_instance_id", None),
        user_id=getattr(hold_row, "user_id", None),
        turn_id=_text(getattr(hold_row, "turn_id", None)) or parent_turn_id,
        created_at=occurred_at or datetime.now(UTC),
        idempotency_key=build_goal_publication_recovery_failed_idempotency_key(
            source_execution_id=parent_execution_id,
            continuation_execution_id=continuation_execution_id,
        ),
        data=data,
    )
    return True


__all__ = ["append_goal_publication_recovery_failure_if_needed"]
