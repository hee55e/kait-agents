"""Freeze the captured turn-start runtime suffix onto the pre-saved user row.

The live wire appends a runtime suffix after ``</user_input>`` on a turn-start
row, and replay must re-attach the exact same text or the prefix diverges at
that row and every later cached token is lost. Terminal persistence writes that
snapshot alongside the rest of the turn, but a turn that never reaches terminal
persistence — cancelled, errored, or orphaned by a backend restart — left its
user row without it, so the next turn replayed a prefix that no longer matched
the wire (measured 2026-12-26: 12 turn-start rows in 2 days, next-turn iter0
cache down to 32.6% and 39.0%, up to 124,687 uncached tokens).

The suffix is a snapshot of the live wire and cannot be reconstructed later:
neither ``execution_states.input_data`` (0 of 251 executions) nor the execution
journal (0 of 28,482 events in a day) carries it. It is therefore frozen at
capture time, right after the context build that produced it, and only ever
added to a row that carries none.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.context.message_timestamps import USER_PROMPT_RUNTIME_SUFFIX

logger = logging.getLogger(__name__)


def captured_runtime_suffix_snapshot(pipeline_state: Any) -> tuple[str, dict[str, Any]] | None:
    """The suffix this build froze, when it is bound to this turn's user row.

    The gate that decided the suffix exists already rejected world sessions and
    non-turn-start actors, so this only re-proves that the snapshot names the
    row this execution opened and carries plain text parts.
    """
    if not isinstance(pipeline_state, dict):
        return None
    if pipeline_state.get("world_session_id"):
        return None
    data = pipeline_state.get("execution_input_data")
    if not isinstance(data, dict):
        return None
    message_id = data.get("current_turn_user_message_id")
    if not isinstance(message_id, str) or not message_id.strip():
        return None
    snapshot = data.get(USER_PROMPT_RUNTIME_SUFFIX)
    if not isinstance(snapshot, dict) or snapshot.get("message_id") != message_id:
        return None
    parts = snapshot.get("parts")
    if not isinstance(parts, list) or not all(isinstance(part, str) for part in parts):
        return None
    return message_id, {"message_id": message_id, "parts": list(parts)}


async def persist_captured_user_prompt_runtime_suffix(
    *,
    pipeline_state: Any,
    session_id: Any,
    execution_id: str | None = None,
) -> str:
    """Add the frozen suffix to the pre-saved user row; never replace one.

    Returns one of ``written``, ``already_present``, ``skipped`` (nothing to
    freeze for this execution) or ``error``. The row is owned by the turn-start
    admission and already carries the owner-input attestation, so the existing
    metadata is copied verbatim and only this one allowlisted key is added. A
    row that already has a snapshot belongs to the terminal path and is left
    alone.
    """
    captured = captured_runtime_suffix_snapshot(pipeline_state)
    if captured is None or not session_id:
        return "skipped"
    message_id, snapshot = captured

    from kait_os_main.core.common.observability import emit_execution_trace
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.models import ChatMessage

    try:
        message_uuid = UUID(message_id)
    except (TypeError, ValueError):
        return "skipped"

    try:
        async with AsyncSessionLocal(purpose="conversation.runtime_suffix_persist") as db:
            row = await db.get(
                ChatMessage,
                message_uuid,
                populate_existing=True,
                with_for_update=True,
            )
            if row is None:
                return "skipped"
            if row.sender_type != "user" or str(row.session_id) != str(session_id):
                return "skipped"
            stored = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            if stored.get(USER_PROMPT_RUNTIME_SUFFIX):
                return "already_present"
            merged = dict(stored)
            merged[USER_PROMPT_RUNTIME_SUFFIX] = snapshot
            row.message_metadata = merged
            await db.commit()
    except Exception as exc:
        logger.warning(
            "[RuntimeSuffixPersistence] freezing suffix failed execution=%s session=%s message=%s error=%s",
            execution_id, session_id, message_id, exc,
        )
        return "error"

    emit_execution_trace(
        "conversation.runtime_suffix_persisted",
        execution_id=execution_id,
        session_id=str(session_id),
        message_id=message_id,
        part_count=len(snapshot["parts"]),
    )
    return "written"
