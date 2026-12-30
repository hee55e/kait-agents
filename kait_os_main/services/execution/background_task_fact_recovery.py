"""Recover terminal background-task facts whose parent execution ended before the fact landed."""

# quality-gate: allow-any because=pure relocation from services/execution/startup_recovery.py (2026-09-03); journal payload boundary is untyped upstream

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import load_only

from kait_os_main.core.execution.session_continuation_contract import get_session_continuation_admission
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution import (
    shell_background_task_continuation_scheduler,
    tool_background_task_continuation_scheduler,
)
from kait_os_main.services.execution.restart_recovery_classification import event_data, normalize_text

logger = logging.getLogger(__name__)


BACKGROUND_TASK_FACT_SCAN_PAGE_SIZE = 1000


_BACKGROUND_TASK_TERMINAL_FACT_EVENT_TYPES = frozenset(
    {"tool_background_task", "shell_background_task"}
)


SessionFactory = Callable[[], Any]


def _as_utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _background_fact_landed_after_parent_terminal(row: Any, parent_state: Any) -> bool:
    """True only for facts that arrived at/after their parent's terminal time.

    A background result that landed while the parent execution was still running
    was already consumable in-loop through the wake path. Recreating it at startup
    re-delivers consumed results as new turns; once a hard kill terminalizes
    fact-heavy parents in bulk, that reservoir becomes a restart flood. Missing
    parents and parents without a terminal timestamp fail closed.
    """
    if parent_state is None:
        return False
    completed_at = _as_utc_datetime(getattr(parent_state, "completed_at", None))
    fact_at = _as_utc_datetime(getattr(row, "created_at", None))
    if completed_at is None or fact_at is None:
        return False
    return fact_at >= completed_at


def _background_task_terminal_fact_continuation_id(row: Any, parent_state: ExecutionState) -> UUID | None:
    """Derive the scheduler-owned continuation id without mutating durable state."""

    data = event_data(row)
    event_type = normalize_text(getattr(row, "event_type", None))
    if event_type == "tool_background_task":
        if normalize_text(data.get("event_type")) != "tool_background_terminal":
            return None
        if tool_background_task_continuation_scheduler.is_replaced_parent_cancellation(parent_state, data):
            return None
        parent_execution_id = normalize_text(data.get("parent_execution_id"))
        tool_name = normalize_text(data.get("tool_name"))
        tool_task_id = normalize_text(data.get("tool_task_id"))
        status = normalize_text(data.get("status"))
        if not all((parent_execution_id, tool_name, tool_task_id, status)):
            return None

        return tool_background_task_continuation_scheduler.build_tool_background_task_continuation_execution_id(
            parent_execution_id=parent_execution_id,
            tool_name=tool_name,
            tool_task_id=tool_task_id,
            status=status,
        )
    if event_type == "shell_background_task":
        if normalize_text(data.get("event_type")) != "shell_background_terminal":
            return None
        parent_execution_id = normalize_text(data.get("parent_execution_id"))
        command_id = normalize_text(data.get("command_id"))
        status = normalize_text(data.get("status"))
        if not all((parent_execution_id, command_id, status)):
            return None

        return shell_background_task_continuation_scheduler.build_shell_background_task_continuation_execution_id(
            parent_execution_id=parent_execution_id,
            command_id=command_id,
            status=status,
        )
    return None


async def list_recoverable_background_task_terminal_facts(
    db: Any,
    *,
    limit: int,
) -> list[ExecutionEventJournal]:
    """List missing deterministic candidates without scanning consumed history.

    The parent terminal-time predicate is applied in SQL before keyset pagination.
    Facts that landed while the parent was still running were already consumable
    in-loop and must neither be recreated nor force every startup actor to walk the
    full historical fact population. Returned candidate count remains bounded by
    ``limit``; pagination continues only through potentially recoverable facts.
    """

    normalized_limit = max(1, int(limit))
    # The page size is a scan-efficiency knob, not the caller's result bound.
    # Coupling it to ``limit`` forced a 100-row page over a 900-row historical
    # population: ten keyset round trips, each re-walking the same index span.
    # The returned candidate list is still bounded by ``normalized_limit``.
    page_size = max(1, BACKGROUND_TASK_FACT_SCAN_PAGE_SIZE)
    candidates: list[ExecutionEventJournal] = []
    selected_ids: set[UUID] = set()
    filtered_consumed_count = 0
    cursor_created_at: datetime | None = None
    cursor_journal_id: UUID | None = None

    while len(candidates) < normalized_limit:
        conditions: list[Any] = [
            ExecutionEventJournal.event_type.in_(_BACKGROUND_TASK_TERMINAL_FACT_EVENT_TYPES)
        ]
        if cursor_created_at is not None and cursor_journal_id is not None:
            conditions.append(
                or_(
                    ExecutionEventJournal.created_at < cursor_created_at,
                    and_(
                        ExecutionEventJournal.created_at == cursor_created_at,
                        ExecutionEventJournal.journal_id < cursor_journal_id,
                    ),
                )
            )
        result = await db.execute(
            select(ExecutionEventJournal, ExecutionState)
            .options(
                # The scan walks the whole historical fact population every pass;
                # hydrating full ORM objects (large payloads, run_cache, final_output)
                # dominated the cost. Only these columns are read below.
                load_only(
                    ExecutionEventJournal.journal_id,
                    ExecutionEventJournal.execution_id,
                    ExecutionEventJournal.event_type,
                    ExecutionEventJournal.payload,
                    ExecutionEventJournal.created_at,
                ),
                load_only(
                    ExecutionState.execution_id,
                    ExecutionState.status,
                    ExecutionState.recovery_disposition,
                    ExecutionState.completed_at,
                ),
            )
            .join(
                ExecutionState,
                ExecutionState.execution_id == ExecutionEventJournal.execution_id,
            )
            .where(
                *conditions,
                ExecutionState.completed_at.is_not(None),
                ExecutionEventJournal.created_at >= ExecutionState.completed_at,
            )
            .order_by(
                ExecutionEventJournal.created_at.desc(),
                ExecutionEventJournal.journal_id.desc(),
            )
            .limit(page_size)
        )
        page_rows = list(result.all())
        if not page_rows:
            break

        derived: list[tuple[ExecutionEventJournal, UUID, ExecutionState]] = []
        for row, parent_state in page_rows:
            continuation_id = _background_task_terminal_fact_continuation_id(row, parent_state)
            if continuation_id is None or continuation_id in selected_ids:
                continue
            derived.append((row, continuation_id, parent_state))

        existing_by_id: dict[UUID, ExecutionState] = {}
        if derived:
            existing_result = await db.execute(
                select(ExecutionState)
                .options(
                    load_only(
                        ExecutionState.execution_id,
                        ExecutionState.status,
                        ExecutionState.input_data,
                    )
                )
                .where(
                    ExecutionState.execution_id.in_(
                        tuple(continuation_id for _, continuation_id, _ in derived)
                    )
                )
            )
            existing_by_id = {
                UUID(str(state.execution_id)): state
                for state in existing_result.scalars().all()
            }

        for row, continuation_id, parent_state in derived:
            existing_state = existing_by_id.get(continuation_id)
            if existing_state is not None:
                existing_status = str(getattr(existing_state, "status", "") or "").strip().lower()
                if existing_status != ExecutionStatus.PENDING:
                    continue
                if get_session_continuation_admission(existing_state):
                    continue
            if not _background_fact_landed_after_parent_terminal(row, parent_state):
                filtered_consumed_count += 1
                continue
            candidates.append(row)
            selected_ids.add(continuation_id)
            if len(candidates) >= normalized_limit:
                break

        rows = [row for row, _ in page_rows]
        last_row = rows[-1]
        cursor_created_at = getattr(last_row, "created_at", None)
        cursor_journal_id = UUID(str(getattr(last_row, "journal_id", "")))
        if len(rows) < page_size or cursor_created_at is None:
            break

    if filtered_consumed_count:
        logger.info(
            "[StartupRecovery] background fact scan filtered %d already-consumed facts "
            "(landed before parent terminal or parent missing)",
            filtered_consumed_count,
        )
    return candidates


async def reconcile_background_task_terminal_fact_continuations(
    *,
    session_factory: SessionFactory,
    batch_limit: int,
) -> dict[str, Any]:
    """Rebuild candidate rows from committed tool/shell facts; never append or enqueue."""

    report: dict[str, Any] = {
        "candidate_count": 0,
        "created_count": 0,
        "repaired_count": 0,
        "existing_count": 0,
        "skipped_user_stop_count": 0,
        "skipped_parent_not_terminal_count": 0,
        "candidate_execution_ids": [],
        "errors": [],
    }
    async with session_factory() as db:
        facts = await list_recoverable_background_task_terminal_facts(
            db,
            limit=max(1, int(batch_limit)),
        )
    report["candidate_count"] = len(facts)

    for row in facts:
        event_type = normalize_text(getattr(row, "event_type", None))
        journal_id = str(getattr(row, "journal_id", "") or "")
        parent_execution_id = UUID(str(getattr(row, "execution_id", "")))
        fact_data = event_data(row)
        try:
            async with session_factory() as db:
                parent_state = await db.get(ExecutionState, parent_execution_id)
                if parent_state is None:
                    report["errors"].append(
                        {
                            "journal_id": journal_id,
                            "execution_id": str(parent_execution_id),
                            "error": "parent_execution_not_found",
                        }
                    )
                    continue
                if event_type == "tool_background_task":

                    outcome = await tool_background_task_continuation_scheduler.create_tool_background_task_continuation_candidate_from_committed_fact(
                        db=db,
                        parent_state=parent_state,
                        task_fact_data=fact_data,
                    )
                elif event_type == "shell_background_task":

                    outcome = await shell_background_task_continuation_scheduler.create_shell_background_task_continuation_candidate_from_committed_fact(
                        db=db,
                        parent_state=parent_state,
                        shell_fact_data=fact_data,
                    )
                else:
                    outcome = {
                        "candidate_ready": False,
                        "created": False,
                        "reason": "unsupported_background_fact_event_type",
                    }
                await db.commit()
        except Exception as exc:
            logger.exception(
                "[StartupRecovery] Background task fact reconciliation failed for journal %s",
                journal_id,
            )
            report["errors"].append(
                {
                    "journal_id": journal_id,
                    "execution_id": str(parent_execution_id),
                    "error": str(exc) or exc.__class__.__name__,
                }
            )
            continue

        reason = str(outcome.get("reason") or "")
        if reason == "cancelled_after_parent_handoff":
            # Handoff raced the scan. This fact is now journal-only.
            continue
        if reason == "parent_stopped_by_user":
            report["skipped_user_stop_count"] += 1
            continue
        if reason == "parent_not_terminal":
            report["skipped_parent_not_terminal_count"] += 1
            continue
        if not outcome.get("candidate_ready"):
            report["errors"].append(
                {
                    "journal_id": journal_id,
                    "execution_id": str(parent_execution_id),
                    "error": reason or "candidate_not_created",
                }
            )
            continue
        continuation_id = UUID(str(outcome["execution_id"]))
        if outcome.get("created"):
            report["created_count"] += 1
        elif outcome.get("repaired"):
            report["repaired_count"] += 1
        else:
            report["existing_count"] += 1
        report["candidate_execution_ids"].append(str(continuation_id))

    return report
