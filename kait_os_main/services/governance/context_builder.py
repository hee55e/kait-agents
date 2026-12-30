from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.repositories import MessageRepository


def _row_role(row: dict[str, Any]) -> str:
    role = str(row.get("role") or row.get("sender_type") or "").strip().lower()
    if role == "ai":
        return "assistant"
    return role


def _row_metadata(row: dict[str, Any]) -> dict[str, Any]:
    metadata = row.get("message_metadata")
    if isinstance(metadata, dict):
        return metadata
    metadata = row.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _row_content(row: dict[str, Any]) -> Any:
    for key in ("content", "message", "text"):
        if key in row:
            return row.get(key)
    return None


def _latest_by_role(history: list[dict[str, Any]], role: str) -> Any | None:
    for row in reversed(history):
        if _row_role(row) == role:
            return _row_content(row)
    return None


def _latest_canonical_turn_transcript(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for row in reversed(history):
        metadata = _row_metadata(row)
        transcript = metadata.get("canonical_turn_transcript") or row.get("canonical_turn_transcript")
        if isinstance(transcript, list):
            return [item for item in transcript if isinstance(item, dict)]
    return []


async def build_supervisor_context(
    *,
    session_id: UUID,
    user_id: UUID,
    target_ai_instance_id: UUID,
    supervisor_ai_instance_id: UUID,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | None = None,
    latest_user_input: Any | None = None,
    latest_assistant_output: Any | None = None,
    recent_history: list[dict[str, Any]] | None = None,
    cycle_index: int = 0,
    remaining_cycles: int | None = None,
) -> dict[str, Any]:
    """Build an explicit supervisor context envelope from provided durable facts."""

    history = list(recent_history or [])
    return {
        "session_id": str(session_id),
        "user_id": str(user_id),
        "target_ai_instance_id": str(target_ai_instance_id),
        "supervisor_ai_instance_id": str(supervisor_ai_instance_id),
        "reviewed_turn_id": reviewed_turn_id,
        "reviewed_execution_id": str(reviewed_execution_id) if reviewed_execution_id else None,
        "latest_user_input": latest_user_input,
        "latest_user_text": extract_text(latest_user_input),
        "latest_assistant_output": latest_assistant_output,
        "latest_assistant_text": extract_text(latest_assistant_output),
        "recent_history": history,
        "canonical_turn_transcript": _latest_canonical_turn_transcript(history),
        "cycle_index": int(cycle_index),
        "remaining_cycles": remaining_cycles,
    }


async def build_durable_supervisor_context(
    db,
    *,
    session_id: UUID,
    user_id: UUID,
    target_ai_instance_id: UUID,
    supervisor_ai_instance_id: UUID,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | None = None,
    history_limit: int = 12,
    cycle_index: int = 0,
    remaining_cycles: int | None = None,
    repository: Any | None = None,
) -> dict[str, Any]:
    """Build supervisor context from Layer-4 durable session history.

    Runtime snapshots are intentionally not accepted as inputs. Tests may pass a
    repository stub; production code should use MessageRepository.
    """

    repo = repository or MessageRepository(db)
    bounded_limit = min(50, max(1, int(history_limit)))
    history = await repo.get_session_history(
        session_id,
        limit=bounded_limit,
        include_multimodal=True,
    )
    durable_history = [row for row in history if isinstance(row, dict)]
    latest_user_input = _latest_by_role(durable_history, "user")
    latest_assistant_output = _latest_by_role(durable_history, "assistant")
    return await build_supervisor_context(
        session_id=session_id,
        user_id=user_id,
        target_ai_instance_id=target_ai_instance_id,
        supervisor_ai_instance_id=supervisor_ai_instance_id,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
        latest_user_input=latest_user_input,
        latest_assistant_output=latest_assistant_output,
        recent_history=durable_history,
        cycle_index=cycle_index,
        remaining_cycles=remaining_cycles,
    )
