"""Bounded planning-finality guard for ContextBuilder user-prompt tail.

This module is a compact read/projection boundary only. Durable planning truth
stays in ``PlanningScope.plan_data`` and the planning tool remains the mutation
owner. The projected block intentionally exposes only anti-footgun state needed
for final-answer consistency and goal-continuation awareness.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.runtime.goal_harness import goal_contract_from_goal
from kait_os_main.core.context.session_planning_scope_read_model import (
    load_session_planning_scope_records,
    select_session_planning_scope_records,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text
from kait_os_main.utils.text_truncation import truncate_text_middle

PLANNING_STATE_KEY = "runtime_planning_state"
PLANNING_STATE_XML_TAG = "runtime_planning_state"


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_record(value: Any) -> bool:
    return isinstance(value, dict)


def _normalize_status(value: Any, *, default: str = "unknown") -> str:
    text = (coerce_optional_text(value) or default).lower()
    aliases = {
        "done": "completed",
        "complete": "completed",
        "doing": "in_progress",
        "running": "in_progress",
        "resume": "active",
        "resumed": "active",
    }
    return aliases.get(text, text)


def _summarize_steps(steps: Any) -> tuple[dict[str, int], dict[str, Any] | None]:
    items = steps if isinstance(steps, list) else []
    counts = {
        "total": len(items),
        "completed": 0,
        "in_progress": 0,
        "pending": 0,
        "failed": 0,
        "skipped": 0,
    }
    current: dict[str, Any] | None = None
    for index, item in enumerate(items):
        if not _is_record(item):
            continue
        status = _normalize_status(item.get("status"), default="pending")
        if status in counts:
            counts[status] += 1
        else:
            counts["pending"] += 1
        if current is None and status == "in_progress":
            current = {
                "index": index,
                "status": status,
                "text": coerce_optional_text(item.get("text")),
                "notes": coerce_optional_text(item.get("notes")),
            }
    if current is None:
        for index, item in enumerate(items):
            if not _is_record(item):
                continue
            status = _normalize_status(item.get("status"), default="pending")
            if status == "pending":
                current = {
                    "index": index,
                    "status": status,
                    "text": coerce_optional_text(item.get("text")),
                    "notes": coerce_optional_text(item.get("notes")),
                }
                break
    return counts, current


def _summarize_todos(todos: Any) -> dict[str, int]:
    items = todos if isinstance(todos, list) else []
    done = sum(1 for item in items if _is_record(item) and item.get("done") is True)
    return {"total": len(items), "done": done, "open": max(0, len(items) - done)}


def _plan_needs_finality_guard(plan: dict[str, Any]) -> bool:
    steps = plan.get("steps") if _is_record(plan.get("steps")) else {}
    todos = plan.get("todos") if _is_record(plan.get("todos")) else {}
    status = _normalize_status(plan.get("status"), default="active")
    return (
        status not in {"completed", "complete", "cleared", "empty"}
        and (
            _to_int(steps.get("in_progress")) or 0
            or _to_int(steps.get("pending")) or 0
            or _to_int(todos.get("open")) or 0
        )
    )


_TERMINAL_PLAN_STATUSES = frozenset({"completed", "cleared", "empty"})
_TERMINAL_GOAL_STATUSES = frozenset({"complete", "completed", "cleared"})
_PROJECTED_STEP_COUNT_KEYS = ("completed", "in_progress", "pending", "failed", "skipped")


def _normalize_non_negative_int(value: Any) -> int | None:
    parsed = _to_int(value)
    if parsed is None or parsed < 0:
        return None
    return parsed


def _normalize_projected_active_plan(value: Any) -> dict[str, Any] | None:
    if not _is_record(value):
        return None
    status = _normalize_status(value.get("status"), default="active")
    if status in _TERMINAL_PLAN_STATUSES:
        return None

    raw_steps = value.get("steps") if _is_record(value.get("steps")) else None
    raw_todos = value.get("todos") if _is_record(value.get("todos")) else None
    if raw_steps is None or raw_todos is None:
        return None

    total_steps = _normalize_non_negative_int(raw_steps.get("total"))
    step_counts = {key: _normalize_non_negative_int(raw_steps.get(key)) for key in _PROJECTED_STEP_COUNT_KEYS}
    total_todos = _normalize_non_negative_int(raw_todos.get("total"))
    done_todos = _normalize_non_negative_int(raw_todos.get("done"))
    open_todos = _normalize_non_negative_int(raw_todos.get("open"))
    if (
        total_steps is None
        or any(count is None for count in step_counts.values())
        or total_todos is None
        or done_todos is None
        or open_todos is None
    ):
        return None
    if total_steps != sum(int(count) for count in step_counts.values()):
        return None
    if total_todos != done_todos + open_todos:
        return None

    in_progress = int(step_counts["in_progress"])
    pending = int(step_counts["pending"])
    current = value.get("current_step")
    normalized_current: dict[str, Any] | None = None
    if in_progress or pending:
        if not _is_record(current):
            return None
        current_index = _normalize_non_negative_int(current.get("index"))
        current_status = _normalize_status(current.get("status"), default="pending")
        current_text = coerce_optional_text(current.get("text"))
        if (
            current_index is None
            or current_index >= total_steps
            or current_status not in {"in_progress", "pending"}
            or int(step_counts[current_status]) <= 0
            or current_text is None
        ):
            return None
        normalized_current = {
            "index": current_index,
            "status": current_status,
            "text": current_text,
            "notes": coerce_optional_text(current.get("notes")),
        }
    elif current is not None:
        return None

    normalized = {
        "title": coerce_optional_text(value.get("title")),
        "status": status,
        "steps": {"total": total_steps, **{key: int(step_counts[key]) for key in _PROJECTED_STEP_COUNT_KEYS}},
        "todos": {"total": total_todos, "done": done_todos, "open": open_todos},
        "current_step": normalized_current,
    }
    return normalized if _plan_needs_finality_guard(normalized) else None


def _normalize_projected_active_goal(value: Any) -> dict[str, Any] | None:
    if not _is_record(value):
        return None
    status = _normalize_status(value.get("status"), default="active")
    if status in _TERMINAL_GOAL_STATUSES:
        return None
    goal_id = coerce_optional_text(value.get("goal_id"))
    objective = coerce_optional_text(value.get("objective"))
    if goal_id is None and objective is None:
        return None
    normalized = {
        "goal_id": goal_id,
        "objective": objective,
        "status": status,
        "auto_continue": status == "active",
    }
    acceptance = _normalize_projected_goal_acceptance(value.get("acceptance"))
    if acceptance:
        normalized["acceptance"] = acceptance
    return normalized


_DECISION_EPISTEMIC_STATES = frozenset({"supported", "challenged", "refuted"})
_DECISION_GOVERNANCE_STATES = frozenset({"proposed", "approved", "deferred", "vetoed"})
_MAX_PROJECTED_DECISIONS = 4
_MAX_PROJECTED_GOAL_CRITERIA = 6


def _normalize_projected_goal_acceptance(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(value, start=1):
        if not _is_record(item):
            continue
        text = coerce_optional_text(item.get("text"))
        if not text:
            continue
        criterion_id = coerce_optional_text(item.get("criterion_id")) or f"c{index}"
        if criterion_id in seen_ids:
            continue
        seen_ids.add(criterion_id)
        normalized.append({"criterion_id": criterion_id, "text": text})
    return normalized


def _normalize_projected_active_decisions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in value:
        if not _is_record(item):
            continue
        decision_id = coerce_optional_text(item.get("decision_id"))
        claim = coerce_optional_text(item.get("claim"))
        conclusion = coerce_optional_text(item.get("conclusion"))
        epistemic_state = (coerce_optional_text(item.get("epistemic_state")) or "").lower()
        governance_state = (coerce_optional_text(item.get("governance_state")) or "").lower()
        version = _normalize_non_negative_int(item.get("version"))
        if (
            not decision_id
            or decision_id in seen_ids
            or not claim
            or not conclusion
            or epistemic_state not in _DECISION_EPISTEMIC_STATES
            or governance_state not in _DECISION_GOVERNANCE_STATES
            or version is None
            or version < 1
        ):
            continue
        seen_ids.add(decision_id)
        normalized.append(
            {
                "decision_id": decision_id,
                "claim": claim,
                "conclusion": conclusion,
                "epistemic_state": epistemic_state,
                "governance_state": governance_state,
                "version": version,
                "updated_at": coerce_optional_text(item.get("updated_at")),
            }
        )

    normalized.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return normalized[:_MAX_PROJECTED_DECISIONS]


def normalize_runtime_planning_state_for_compaction(value: Any) -> dict[str, Any] | None:
    """Normalize raw or projected planning state for a compaction handoff.

    Projected dictionaries are untrusted read models: terminal or internally
    inconsistent cursors must not be revived merely because they already expose
    ``active_plan``/``active_goal`` keys. Raw PlanningScope data is first
    projected through ``build_runtime_planning_state`` and then subjected to the
    same validation path.
    """
    if not _is_record(value):
        return None
    projected = value
    if not any(key in value for key in ("active_plan", "active_goal", "active_decisions")):
        projected = build_runtime_planning_state(value)
    if not _is_record(projected):
        return None

    active_plan = _normalize_projected_active_plan(projected.get("active_plan"))
    active_goal = _normalize_projected_active_goal(projected.get("active_goal"))
    active_decisions = _normalize_projected_active_decisions(projected.get("active_decisions"))
    if active_plan is None and active_goal is None and not active_decisions:
        return None
    return {
        "source": coerce_optional_text(projected.get("source")) or "planning_scope",
        "authority": "finality_guard_projection",
        "active_plan": active_plan,
        "active_goal": active_goal,
        "active_decisions": active_decisions,
    }


def build_runtime_planning_state(plan_data: Any) -> dict[str, Any] | None:
    if not _is_record(plan_data):
        return None

    active_plan: dict[str, Any] | None = None
    if any(key in plan_data for key in ("steps", "todos", "plan_id", "title")):
        step_counts, current_step = _summarize_steps(plan_data.get("steps"))
        todo_counts = _summarize_todos(plan_data.get("todos"))
        if step_counts["total"] > 0 or todo_counts["total"] > 0:
            candidate_plan = {
                "title": coerce_optional_text(plan_data.get("title")),
                "status": _normalize_status(plan_data.get("status"), default="active"),
                "steps": step_counts,
                "todos": todo_counts,
                "current_step": current_step,
            }
            if _plan_needs_finality_guard(candidate_plan):
                active_plan = candidate_plan

    store = plan_data.get("_planning_store") if _is_record(plan_data.get("_planning_store")) else {}
    active_goal = None
    if _is_record(store.get("active_goal")):
        goal = clone_json_value(store["active_goal"])
        status = _normalize_status(goal.get("status"), default="active")
        goal_contract = goal_contract_from_goal(goal)
        active_goal = {
            "goal_id": coerce_optional_text(goal.get("goal_id")),
            "objective": coerce_optional_text(goal.get("objective")),
            "status": status,
            "auto_continue": status == "active",
        }
        if status not in _TERMINAL_GOAL_STATUSES and goal_contract.get("origin") != "legacy_lazy_upgrade":
            acceptance = _normalize_projected_goal_acceptance(goal_contract.get("criteria"))
            if acceptance:
                active_goal["acceptance"] = acceptance
    active_decisions = _normalize_projected_active_decisions(store.get("active_decisions"))

    if active_plan is None and active_goal is None and not active_decisions:
        return None

    return {
        "source": "planning_scope",
        "authority": "finality_guard_projection",
        "active_plan": active_plan,
        "active_goal": active_goal,
        "active_decisions": active_decisions,
    }


async def load_runtime_planning_state_for_session(
    *,
    db: AsyncSession,
    user_id: UUID,
    session_id: UUID,
) -> dict[str, Any] | None:
    records = await load_session_planning_scope_records(
        db,
        user_id=user_id,
        session_id=session_id,
    )
    selection = select_session_planning_scope_records(records)
    plan_state = build_runtime_planning_state(
        getattr(selection.plan_record, "plan_data", None)
        if selection.plan_record is not None
        else None
    )
    goal_state = build_runtime_planning_state(
        getattr(selection.goal_record, "plan_data", None)
        if selection.goal_record is not None
        else None
    )
    if plan_state is None and goal_state is None:
        return None

    plan_state = plan_state or {}
    goal_state = goal_state or {}
    return {
        "source": "planning_scope",
        "authority": "finality_guard_projection",
        "active_plan": plan_state.get("active_plan"),
        "active_goal": goal_state.get("active_goal") or plan_state.get("active_goal"),
        "active_decisions": (
            plan_state.get("active_decisions")
            or goal_state.get("active_decisions")
            or []
        ),
    }


def _attrs(**values: Any) -> str:
    rendered: list[str] = []
    for key, value in values.items():
        if value in (None, ""):
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        rendered.append(f"{key}={quoteattr(str(value))}")
    return " ".join(rendered)


def _shorten_cursor_text(value: Any, *, limit: int = 180) -> str | None:
    text = coerce_optional_text(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return " ".join(truncate_text_middle(text, max_chars=limit).split())


def render_runtime_planning_state_compact_cursor(state: Any) -> list[str]:
    """Render active planning state as a compact handoff cursor.

    This is deliberately smaller than ``render_runtime_planning_state_prompt_block``:
    it carries only continuation/finality information that should survive a
    compact boundary, not raw plan JSON or completed step history.
    """
    normalized_state = normalize_runtime_planning_state_for_compaction(state)
    if normalized_state is None:
        return []

    lines: list[str] = []
    plan = normalized_state.get("active_plan") if _is_record(normalized_state.get("active_plan")) else None
    if plan:
        title = _shorten_cursor_text(plan.get("title"), limit=120) or "active plan"
        lines.append(f"- Plan: {title}")

        steps = plan.get("steps") if _is_record(plan.get("steps")) else {}
        todos = plan.get("todos") if _is_record(plan.get("todos")) else {}
        total_steps = _to_int(steps.get("total")) or 0
        completed_steps = _to_int(steps.get("completed")) or 0
        progress_parts: list[str] = []
        if total_steps:
            progress_parts.append(f"{completed_steps}/{total_steps} steps completed")
        for key, label in (
            ("in_progress", "in progress"),
            ("pending", "pending"),
            ("failed", "failed"),
            ("skipped", "skipped"),
        ):
            count = _to_int(steps.get(key)) or 0
            if count:
                progress_parts.append(f"{count} {label}")
        todos_open = _to_int(todos.get("open")) or 0
        if todos_open:
            progress_parts.append(f"{todos_open} open todos")
        if progress_parts:
            lines.append(f"- Progress: {'; '.join(progress_parts)}")

        current = plan.get("current_step") if _is_record(plan.get("current_step")) else None
        current_text = _shorten_cursor_text(current.get("text") if current else None, limit=180)
        if current_text:
            status = _normalize_status(current.get("status"), default="pending") if current else "pending"
            index = _to_int(current.get("index")) if current else None
            suffix = f" (index {index}, {status})" if index is not None else f" ({status})"
            lines.append(f"- Current plan item: {current_text}{suffix}")
        current_notes = _shorten_cursor_text(current.get("notes") if current else None, limit=220)
        if current_notes:
            lines.append(f"- Current plan constraints: {current_notes}")

        lines.append(
            "- Plan handoff: before final, update/complete/block the current plan item if this turn changed progress."
        )

    goal = normalized_state.get("active_goal") if _is_record(normalized_state.get("active_goal")) else None
    if goal:
        status = _normalize_status(goal.get("status"), default="active")
        auto_continue = bool(goal.get("auto_continue"))
        # Unlike the live prompt block (which hides objective/goal_id because the
        # live conversation already carries them), the compact cursor is read
        # after compaction when that context is gone: the next execution needs
        # the objective to know what "done" means and the goal_id to terminally
        # classify it with the goal tool.
        objective = _shorten_cursor_text(goal.get("objective"), limit=140)
        goal_id = coerce_optional_text(goal.get("goal_id"))
        meta_parts = [f"goal_id={goal_id}"] if goal_id else []
        meta_parts.append(f"status={status}")
        meta_parts.append(f"auto_continue={str(auto_continue).lower()}")
        meta = "; ".join(meta_parts)
        if status == "active" or auto_continue:
            if objective:
                lines.append(f"- Active goal: {objective} ({meta})")
            else:
                lines.append(f"- Active goal: {meta}")
            lines.append(
                "- Goal stop check: active means nonterminal; wanting to finish this response or pause is a cue to recall the unfinished objective, not a disposition. "
                "Continue now if meaningful self-directed work remains; otherwise use complete, block, or budget_limited with evidence before stopping."
            )
        elif not lines:
            lines.append(f"- Goal state: {meta}; no automatic continuation")

        acceptance = goal.get("acceptance") if isinstance(goal.get("acceptance"), list) else []
        if len(acceptance) > _MAX_PROJECTED_GOAL_CRITERIA:
            lines.append(
                f"- Goal acceptance preview: {_MAX_PROJECTED_GOAL_CRITERIA} of {len(acceptance)}; "
                f"read the full fixed completion contract with goal.get(id={goal_id!r}) before closure."
            )
        for criterion in acceptance[:_MAX_PROJECTED_GOAL_CRITERIA]:
            if not _is_record(criterion):
                continue
            criterion_text = _shorten_cursor_text(criterion.get("text"), limit=180)
            if criterion_text:
                lines.append(f"- Goal acceptance [{criterion.get('criterion_id') or 'criterion'}]: {criterion_text}")

    decisions = normalized_state.get("active_decisions") if isinstance(normalized_state.get("active_decisions"), list) else []
    for decision in decisions:
        if not _is_record(decision):
            continue
        claim = _shorten_cursor_text(decision.get("claim"), limit=140)
        conclusion = _shorten_cursor_text(decision.get("conclusion"), limit=180)
        if claim:
            lines.append(f"- Decision: {claim}")
        lines.append(
            "- Decision state: "
            f"decision_id={decision.get('decision_id')}; "
            f"epistemic={decision.get('epistemic_state')}; "
            f"governance={decision.get('governance_state')}; "
            f"version={decision.get('version')}"
        )
        if conclusion:
            lines.append(f"- Conclusion: {conclusion}")
    if decisions:
        lines.append(
            "- Decision continuity: pressure alone is not counterevidence; Owner veto changes execution governance, not technical truth. Revise only with new evidence and invalidated prior basis."
        )

    return lines[:28]


def render_runtime_planning_state_prompt_block(state: Any) -> str | None:
    if not _is_record(state):
        return None
    guard_attrs = _attrs(
        source=state.get("source") or "planning_scope",
        authority=state.get("authority") or "finality_guard_projection",
        visibility="model_context",
        purpose="finality_guard",
    )
    lines = [f"<{PLANNING_STATE_XML_TAG} {guard_attrs}>"]

    plan = state.get("active_plan") if _is_record(state.get("active_plan")) else None
    if plan:
        steps = plan.get("steps") if _is_record(plan.get("steps")) else {}
        todos = plan.get("todos") if _is_record(plan.get("todos")) else {}
        lines.append(
            "  <plan_finality_guard "
            + _attrs(
                status=plan.get("status"),
                steps_in_progress=steps.get("in_progress"),
                steps_pending=steps.get("pending"),
                todos_open=todos.get("open"),
                title=plan.get("title"),
            )
            + " />"
        )
        current = plan.get("current_step") if _is_record(plan.get("current_step")) else None
        if current and current.get("text"):
            lines.append(
                "  <current_plan_item "
                + _attrs(index=current.get("index"), status=current.get("status"))
                + f">{escape(str(current.get('text')))}</current_plan_item>"
            )
            current_notes = _shorten_cursor_text(current.get("notes"), limit=240)
            if current_notes:
                lines.append(f"  <current_plan_notes>{escape(current_notes)}</current_plan_notes>")

    goal = state.get("active_goal") if _is_record(state.get("active_goal")) else None
    if goal:
        lines.append(
            "  <goal_finality_guard "
            + _attrs(
                status=goal.get("status"),
                auto_continue=goal.get("auto_continue"),
            )
            + " />"
        )
        if goal.get("status") != "active":
            lines.append("  <goal_note>Non-active goals do not auto-continue; resume only if closure was accidental.</goal_note>")
        acceptance = goal.get("acceptance") if isinstance(goal.get("acceptance"), list) else []
        if acceptance:
            lines.append(
                "  <goal_acceptance " + _attrs(
                    criteria_count=len(acceptance),
                    returned_count=min(len(acceptance), _MAX_PROJECTED_GOAL_CRITERIA),
                    truncated=len(acceptance) > _MAX_PROJECTED_GOAL_CRITERIA,
                    goal_id=goal.get("goal_id"),
                ) + ">"
            )
            for criterion in acceptance[:_MAX_PROJECTED_GOAL_CRITERIA]:
                if not _is_record(criterion):
                    continue
                criterion_text = _shorten_cursor_text(criterion.get("text"), limit=200)
                if criterion_text:
                    lines.append(
                        "    <criterion "
                        + _attrs(criterion_id=criterion.get("criterion_id"))
                        + f">{escape(criterion_text)}</criterion>"
                    )
            lines.append("  </goal_acceptance>")

    decisions = state.get("active_decisions") if isinstance(state.get("active_decisions"), list) else []
    for decision in decisions[:_MAX_PROJECTED_DECISIONS]:
        if not _is_record(decision):
            continue
        lines.append(
            "  <active_decision "
            + _attrs(
                decision_id=decision.get("decision_id"),
                epistemic_state=decision.get("epistemic_state"),
                governance_state=decision.get("governance_state"),
                version=decision.get("version"),
                claim=_shorten_cursor_text(decision.get("claim"), limit=140),
            )
            + f">{escape(_shorten_cursor_text(decision.get('conclusion'), limit=180) or '')}</active_decision>"
        )

    lines.append("  <guard_rules>")
    if plan:
        lines.extend(
            [
                "    <rule>Before final, update/complete/block the plan if this turn changed task progress.</rule>",
                "    <rule>For requested implementation, execute the next material authorized action while the plan is open. Reporting unfinished work is not a substitute for acting.</rule>",
                "    <rule>Do not claim all work is complete while plan_finality_guard shows open items.</rule>",
                "    <rule>Treat current_plan_notes as active constraints and evidence boundaries for the current item.</rule>",
            ]
        )
    lines.append("    <rule>An open plan does not schedule another execution. If implementation must span executions, verify an active Goal or an actual continuation before yielding; otherwise continue now, or state the concrete dependency that prevents progress.</rule>")

    if goal and isinstance(goal.get("acceptance"), list) and goal.get("acceptance"):
        lines.append(
            "    <rule>goal_acceptance is a bounded preview; use goal.get with its goal_id for the full fixed completion contract before closure. Do not shrink, replace, or omit criteria.</rule>"
        )

    if decisions:
        lines.extend(
            [
                "    <rule>Keep each active_decision conclusion stable while its evidence basis is unchanged.</rule>",
                "    <rule>A question, dissatisfaction, sarcasm, anger, or pressure alone is not counterevidence and must not change epistemic state.</rule>",
                "    <rule>Owner approval, deferral, or veto changes execution governance only; it does not by itself refute the technical conclusion.</rule>",
                "    <rule>Revise an active_decision only through the decision tool with new evidence and explicit invalidated prior basis.</rule>",
            ]
        )
    if goal and (_normalize_status(goal.get("status"), default="active") == "active" or bool(goal.get("auto_continue"))):
        lines.extend(
            [
                "    <rule>If goal_finality_guard is active, this response is nonterminal and runtime will wake again.</rule>",
                "    <rule>Treat the impulse to finish this response, pause, or continue later as a metacognitive cue to recall the unfinished objective; it is not evidence that the goal is complete or blocked.</rule>",
                "    <rule>Before stopping, distinguish turn completion from objective disposition: continue and act now if meaningful self-directed work remains; otherwise use complete, block, or budget_limited with evidence.</rule>",
                "    <rule>Block only for a genuine external owner, permission, input, or environment dependency after self-recovery is exhausted; convenience, fatigue, or having no more prose is not a blocker.</rule>",
            ]
        )
    lines.extend(["  </guard_rules>", f"</{PLANNING_STATE_XML_TAG}>"])
    return "\n".join(lines)


__all__ = [
    "PLANNING_STATE_KEY",
    "PLANNING_STATE_XML_TAG",
    "build_runtime_planning_state",
    "load_runtime_planning_state_for_session",
    "normalize_runtime_planning_state_for_compaction",
    "render_runtime_planning_state_compact_cursor",
    "render_runtime_planning_state_prompt_block",
]
