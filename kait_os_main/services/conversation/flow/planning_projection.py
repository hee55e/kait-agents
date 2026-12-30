from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.context.session_planning_scope_read_model import (
    clone_active_plan as _clone_active_plan,
    goal_from_planning_data as _goal_from_store,
    latest_timestamp_text as _latest_timestamp_text,
    load_session_planning_scope_records,
    planning_scope_freshness_timestamp as _record_freshness_timestamp,
    select_session_planning_scope_records,
)
from kait_os_main.tools.handlers.planning import plan as planning_plan
from kait_os_main.tools.handlers.planning.common import _build_plan_status_projection
from kait_os_main.utils.text_coercion import coerce_optional_text



def _select_session_goal_scope_record(records):
    """Compatibility alias for the shared session planning-scope read model."""

    return select_session_planning_scope_records(records).goal_record


def _is_record(value: Any) -> bool:
    return isinstance(value, dict)


def _is_active_goal(goal: Any) -> bool:
    if not _is_record(goal):
        return False
    status = (coerce_optional_text(goal.get("status")) or "active").lower()
    return status in {"active", "running", "in_progress", "doing", "resume", "resumed"}


# Goal states that mean "work stopped WITHOUT finishing". Collapsing these into
# "complete" tells the Planner strip the plan finished successfully, which erases
# the only surface where the user can see that the AI halted and why. They are
# reported verbatim so the strip can render them as the non-success states they are.
_HALTED_GOAL_STATUSES: frozenset[str] = frozenset(
    {"blocked", "paused", "budget_limited", "failed", "error"}
)


def _session_projection_status(plan_status_projection: Any, goal: Any) -> str:
    if _is_active_goal(goal):
        return "active"
    goal_status = (
        (coerce_optional_text(goal.get("status")) or "").lower() if _is_record(goal) else ""
    )
    if goal_status in _HALTED_GOAL_STATUSES:
        return goal_status
    if _is_record(plan_status_projection):
        plan_status = (coerce_optional_text(plan_status_projection.get("status")) or "active").lower()
        pulse = plan_status_projection.get("pulse") if _is_record(plan_status_projection.get("pulse")) else {}
        pulse_state = (coerce_optional_text(pulse.get("state")) if _is_record(pulse) else None) or ""
        if plan_status in {"complete", "completed", "done"} or pulse_state.lower() == "done":
            return "complete"
        return "active"
    return "empty" if goal is None else "complete"


async def build_session_planning_projection(
    db: AsyncSession,
    user_id: UUID | str,
    session_id: UUID | str,
    *,
    ai_instance_id: UUID | str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Build the session-scoped Studio planning read-model.

    Durable mutation truth stays in ``PlanningScope.plan_data`` via the plan
    tool owner. This helper is only the conversation/session read-model for UI
    sync and reload hydration; it intentionally does not infer from messages.
    """

    session_id_text = str(session_id)
    base_scope_key = f"session:{session_id_text}"
    context: dict[str, Any] = {
        "db": db,
        "user_id": str(user_id),
        "session_id": session_id_text,
    }
    normalized_ai_instance_id = coerce_optional_text(ai_instance_id)
    if normalized_ai_instance_id:
        context["ai_instance_id"] = normalized_ai_instance_id

    records = await load_session_planning_scope_records(
        db,
        user_id=user_id,
        session_id=session_id,
    )
    selection = select_session_planning_scope_records(records)
    selected_record = selection.plan_record
    selected_goal_record = selection.goal_record
    selected_scope_key = coerce_optional_text(getattr(selected_record, "scope_key", None)) if selected_record else None
    selected_goal_scope_key = coerce_optional_text(getattr(selected_goal_record, "scope_key", None)) if selected_goal_record else None
    selected_plan_data = getattr(selected_record, "plan_data", None) if selected_record else None
    selected_goal_data = getattr(selected_goal_record, "plan_data", None) if selected_goal_record else None
    selected_plan = _clone_active_plan(selected_plan_data)
    selected_goal = _goal_from_store(selected_goal_data)

    plan_status_projection = None
    plan_found = selected_plan is not None
    if selected_plan is not None:
        plan_status_projection = _build_plan_status_projection(
            selected_plan,
            scope="session",
            scope_key=selected_scope_key or base_scope_key,
            action="get",
            canonical_action="get",
        )

    # Plan and goal are independent session projections. The newest durable goal may
    # live in a different selector scope than the plan chosen for display. If no
    # scoped goal exists, fall back to the canonical planning goal API for legacy rows.
    goal = selected_goal
    goal_result: dict[str, Any] = {}
    if goal is None:
        goal_result = await planning_plan(
            action="goal",
            scope="session",
            session_id=session_id_text,
            goal_action="get",
            view="full",
            return_plan=False,
            _context=context,
        )
        if not _is_record(goal_result):
            goal_result = {}
        goal = goal_result.get("goal") if _is_record(goal_result.get("goal")) else None

    goal_found = goal is not None
    scope_key = selected_scope_key or selected_goal_scope_key or coerce_optional_text(goal_result.get("scope_key")) or base_scope_key

    status = _session_projection_status(plan_status_projection, goal)
    plan_updated_at = coerce_optional_text(plan_status_projection.get("updated_at")) if _is_record(plan_status_projection) else None
    goal_updated_at = coerce_optional_text(goal.get("updated_at")) if goal is not None else None
    durable_scope_updated_at = _record_freshness_timestamp(selected_record)
    durable_goal_scope_updated_at = _record_freshness_timestamp(selected_goal_record)
    freshness_candidates = [
        candidate
        for candidate in (
            plan_updated_at,
            goal_updated_at,
            durable_scope_updated_at,
            durable_goal_scope_updated_at,
        )
        if candidate
    ]
    updated_at = _latest_timestamp_text(*freshness_candidates)

    projection: dict[str, Any] = {
        "schema": "kait.session_planning_projection.v1",
        "session_id": session_id_text,
        "scope": "session",
        "scope_key": scope_key,
        "status": status,
        "plan_found": plan_found,
        "goal_found": goal_found,
    }

    normalized_source = coerce_optional_text(source)
    if normalized_source:
        projection["source"] = normalized_source
    if selected_scope_key:
        projection["selected_scope_key"] = selected_scope_key
    if selected_goal_scope_key:
        projection["selected_goal_scope_key"] = selected_goal_scope_key
    if updated_at:
        projection["updated_at"] = updated_at
    if plan_status_projection is not None:
        projection["plan_status_projection"] = plan_status_projection
    if goal is not None:
        projection["goal"] = goal
        for source_key, target_key in (
            ("goal_id", "goal_id"),
            ("status", "goal_status"),
            ("objective", "objective"),
            ("version", "goal_version"),
        ):
            value = goal.get(source_key)
            if value is not None:
                projection[target_key] = value
        projection["goal_action"] = "get"
        projection["goal_included"] = True

    return projection
