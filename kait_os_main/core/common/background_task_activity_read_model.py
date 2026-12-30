"""Dedicated read model for detached background tool task settlement.

The display history read model drops model-context-only user rows, and the
runtime's terminal wake notification is exactly such a row. Studio therefore
sees the `background_running` ack in visible history but never the wake that
settled it, so a finished detached task stays counted as running forever.

This read model resolves only the task ids already shown as pending acks,
against the execution journal's terminal background-task facts. It returns no
payload, writes no read marker and has no recovery side effects.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

BACKGROUND_TASK_TERMINAL_FACT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "tool_background_task",
        "shell_background_task",
        # Receipt-only cancellations deliberately produce no wake message.
        "tool_background_task_receipt",
    }
)

BACKGROUND_TASK_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "completed",
        "complete",
        "done",
        "succeeded",
        "success",
        "failed",
        "failure",
        "error",
        "cancelled",
        "canceled",
        "killed",
        "aborted",
        "expired",
        "timeout",
        "timed_out",
    }
)

MAX_BACKGROUND_TASK_ACTIVITY_IDS = 50


def _normalize_task_ids(task_ids: Iterable[object]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in task_ids:
        if not isinstance(value, str):
            continue
        task_id = value.strip()
        if not 1 <= len(task_id) <= 128 or task_id in seen:
            continue
        seen.add(task_id)
        normalized.append(task_id)
        if len(normalized) >= MAX_BACKGROUND_TASK_ACTIVITY_IDS:
            break
    return normalized


async def get_session_background_task_activity(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    task_ids: Iterable[str],
) -> dict[str, str]:
    """Report only proven settlements; a missing id is not proof of liveness."""

    normalized_ids = _normalize_task_ids(task_ids)
    if not normalized_ids:
        return {}
    # Project only the identity, never the (potentially large) tool result.
    # A canonical id wins over conflicting fields in a legacy envelope.
    data = ExecutionEventJournal.payload["data"]
    task_id = func.coalesce(
        func.nullif(data["result_ssot"]["tool_task_id"].as_string(), ""),
        func.nullif(data["tool_task_id"].as_string(), ""),
        data["command_id"].as_string(),
    )
    result = await db.execute(
        select(task_id).distinct().where(
            ExecutionEventJournal.user_id == user_id,
            ExecutionEventJournal.session_id == session_id,
            ExecutionEventJournal.event_type.in_(BACKGROUND_TASK_TERMINAL_FACT_EVENT_TYPES),
            func.lower(func.trim(data["status"].as_string())).in_(BACKGROUND_TASK_TERMINAL_STATUSES),
            task_id.in_(normalized_ids),
        )
    )
    return {value: "terminal" for value in result.scalars() if value in normalized_ids}


__all__ = [
    "BACKGROUND_TASK_TERMINAL_FACT_EVENT_TYPES",
    "BACKGROUND_TASK_TERMINAL_STATUSES",
    "MAX_BACKGROUND_TASK_ACTIVITY_IDS",
    "get_session_background_task_activity",
]
