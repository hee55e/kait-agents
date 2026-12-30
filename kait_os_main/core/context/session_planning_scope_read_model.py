"""Authoritative read-model selection across one session's PlanningScope rows.

Planning mutations remain owned by the planning tool. This module only selects
which base or selector-scoped row currently owns the session plan and goal so
ContextBuilder, Studio projection, and active-work awareness cannot diverge.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.planning_scope import PlanningScope
from kait_os_main.utils.text_coercion import coerce_optional_text

_PLANNING_STORE_KEY = "_planning_store"


@dataclass(frozen=True, slots=True)
class SessionPlanningScopeSelection:
    plan_record: PlanningScope | None
    goal_record: PlanningScope | None


def _is_record(value: Any) -> bool:
    return isinstance(value, dict)


def _normalize_step_status(value: Any) -> str:
    raw = (coerce_optional_text(value) or "pending").lower()
    aliases = {
        "done": "completed",
        "complete": "completed",
        "doing": "in_progress",
        "active": "in_progress",
        "running": "in_progress",
        "skip": "skipped",
        "skipped_due_to_condition": "skipped",
        "condition_skipped": "skipped",
    }
    return aliases.get(raw, raw)


def clone_active_plan(plan_data: Any) -> dict[str, Any] | None:
    if not _is_record(plan_data):
        return None
    active_plan = {
        key: value for key, value in plan_data.items() if key != _PLANNING_STORE_KEY
    }
    if not active_plan:
        return None
    steps = active_plan.get("steps")
    todos = active_plan.get("todos")
    has_body = (isinstance(steps, list) and bool(steps)) or (
        isinstance(todos, list) and bool(todos)
    )
    has_identity = any(
        coerce_optional_text(active_plan.get(key)) for key in ("plan_id", "title", "status")
    )
    return active_plan if has_body or has_identity else None


def planning_store_from(plan_data: Any) -> dict[str, Any]:
    if not _is_record(plan_data):
        return {}
    store = plan_data.get(_PLANNING_STORE_KEY)
    return store if _is_record(store) else {}


def goal_from_planning_data(plan_data: Any) -> dict[str, Any] | None:
    goal = planning_store_from(plan_data).get("active_goal")
    if not _is_record(goal):
        return None
    return goal if coerce_optional_text(goal.get("objective")) else None


def _parse_timestamp(value: Any) -> datetime | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _timestamp_score(value: Any) -> float | None:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def latest_timestamp_text(*values: Any) -> str | None:
    candidates: list[tuple[float, str]] = []
    for value in values:
        text = coerce_optional_text(value)
        score = _timestamp_score(text)
        if text is not None and score is not None:
            candidates.append((score, text))
    return max(candidates, key=lambda candidate: candidate[0])[1] if candidates else None


def planning_scope_freshness_timestamp(record: PlanningScope | None) -> str | None:
    if record is None:
        return None
    plan_data = getattr(record, "plan_data", None)
    plan = clone_active_plan(plan_data)
    store = planning_store_from(plan_data)
    row_updated_at = getattr(record, "updated_at", None)
    return latest_timestamp_text(
        plan.get("updated_at") if _is_record(plan) else None,
        store.get("updated_at"),
        row_updated_at.isoformat() if isinstance(row_updated_at, datetime) else None,
    )


def _explicit_plan_tombstone_timestamp(
    plan_data: Any,
    *,
    row_updated_at: datetime | None = None,
) -> str | None:
    if clone_active_plan(plan_data) is not None:
        return None
    store = planning_store_from(plan_data)
    if store.get("active_plan_id") is not None:
        return None
    archived_plans = store.get("archived_plans")
    if not isinstance(archived_plans, list):
        return None
    cleared_archives = [
        archived
        for archived in archived_plans
        if _is_record(archived)
        and (coerce_optional_text(archived.get("reason")) or "").lower() == "cleared"
    ]
    if not cleared_archives:
        return None

    latest_clear = cleared_archives[-1]
    cleared_at = latest_timestamp_text(latest_clear.get("archived_at"))
    if cleared_at:
        return cleared_at
    return latest_timestamp_text(
        store.get("updated_at"),
        row_updated_at.isoformat() if isinstance(row_updated_at, datetime) else None,
    )


def _plan_identity_timestamp(record: PlanningScope) -> str | None:
    plan_data = getattr(record, "plan_data", None)
    plan = clone_active_plan(plan_data)
    if plan is not None:
        plan_updated_at = latest_timestamp_text(plan.get("updated_at"))
        if plan_updated_at:
            return plan_updated_at
        row_updated_at = getattr(record, "updated_at", None)
        return row_updated_at.isoformat() if isinstance(row_updated_at, datetime) else None
    return _explicit_plan_tombstone_timestamp(
        plan_data,
        row_updated_at=getattr(record, "updated_at", None),
    )


def _plan_counts(plan: dict[str, Any] | None) -> tuple[int, int, int]:
    if not _is_record(plan):
        return 0, 0, 0
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    todos = plan.get("todos") if isinstance(plan.get("todos"), list) else []
    completed_steps = sum(
        1
        for step in steps
        if _is_record(step) and _normalize_step_status(step.get("status")) == "completed"
    )
    actionable_steps = sum(
        1
        for step in steps
        if _is_record(step) and _normalize_step_status(step.get("status")) != "skipped"
    )
    done_todos = sum(
        1 for todo in todos if _is_record(todo) and todo.get("done") is True
    )
    return completed_steps + done_todos, actionable_steps + len(todos), len(steps)


def _plan_record_sort_key(record: PlanningScope) -> tuple[Any, ...]:
    plan_data = getattr(record, "plan_data", None)
    plan = clone_active_plan(plan_data)
    goal = goal_from_planning_data(plan_data)
    completed, total, step_total = _plan_counts(plan)
    identity_timestamp = _plan_identity_timestamp(record)
    has_plan_identity = plan is not None or identity_timestamp is not None
    updated_score = _timestamp_score(
        identity_timestamp
        if has_plan_identity
        else planning_scope_freshness_timestamp(record)
    ) or 0.0
    scope_key = coerce_optional_text(getattr(record, "scope_key", None)) or ""
    return (
        1 if has_plan_identity else 0,
        updated_score,
        1 if plan is not None else 0,
        1 if goal is not None else 0,
        completed,
        total,
        step_total,
        scope_key,
    )


def _goal_record_sort_key(record: PlanningScope) -> tuple[Any, ...]:
    plan_data = getattr(record, "plan_data", None)
    goal = goal_from_planning_data(plan_data)
    if goal is None:
        return 0, 0.0, ""
    updated_score = _timestamp_score(goal.get("updated_at"))
    if updated_score is None:
        updated_score = _timestamp_score(goal.get("created_at"))
    if updated_score is None:
        updated_score = _timestamp_score(planning_store_from(plan_data).get("updated_at"))
    if updated_score is None:
        row_updated_at = getattr(record, "updated_at", None)
        updated_score = _timestamp_score(
            row_updated_at.isoformat() if isinstance(row_updated_at, datetime) else None
        )
    return 1, updated_score or 0.0, coerce_optional_text(getattr(record, "scope_key", None)) or ""


def _cohere_goal_and_plan_scope(
    selected_plan_record: PlanningScope | None,
    selected_goal_record: PlanningScope | None,
) -> PlanningScope | None:
    if selected_plan_record is None or selected_goal_record is None:
        return selected_plan_record
    if selected_plan_record is selected_goal_record:
        return selected_plan_record
    selected_plan_data = getattr(selected_plan_record, "plan_data", None)
    if goal_from_planning_data(selected_plan_data) is None:
        return selected_plan_record
    if _plan_identity_timestamp(selected_goal_record) is None:
        return selected_plan_record
    return selected_goal_record


async def load_session_planning_scope_records(
    db: AsyncSession,
    *,
    user_id: UUID | str,
    session_id: UUID | str,
) -> list[PlanningScope]:
    session_id_text = str(session_id)
    base_scope_key = f"session:{session_id_text}"
    stmt = (
        select(PlanningScope)
        .where(PlanningScope.user_id == user_id)
        .where(
            or_(
                PlanningScope.session_id == session_id,
                PlanningScope.scope_key == base_scope_key,
                PlanningScope.scope_key.like(f"{base_scope_key}::%"),
            )
        )
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


def select_session_planning_scope_records(
    records: list[PlanningScope],
) -> SessionPlanningScopeSelection:
    plan_record = max(records, key=_plan_record_sort_key) if records else None
    goal_records = [
        record
        for record in records
        if goal_from_planning_data(getattr(record, "plan_data", None)) is not None
    ]
    goal_record = max(goal_records, key=_goal_record_sort_key) if goal_records else None
    return SessionPlanningScopeSelection(
        plan_record=_cohere_goal_and_plan_scope(plan_record, goal_record),
        goal_record=goal_record,
    )
