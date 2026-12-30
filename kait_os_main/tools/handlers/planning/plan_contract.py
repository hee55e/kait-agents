"""Runtime semantics for the unified planning tool."""

from __future__ import annotations

from typing import Any

PLAN_ACTION_ALIASES: dict[str, str] = {
    "replace": "set",
    "show": "get",
    "status": "get",
    "create": "set",
    "add": "append",
    "add_steps": "append",
    # Non-public legacy/shortcut action compatibility. These names used to be
    # public actions, but the canonical plan surface now keeps one owner per
    # state-transition family: append for additive content, update for step/todo
    # patches, and progress for current-step completion/advancement.
    "add_todo": "append",
    "todo_add": "append",
    "step": "update",
    "update_step": "update",
    "batch": "update",
    "batch_update": "update",
    "bulk_update": "update",
    "patch": "update",
    "edit": "update",
    "modify": "update",
    "todo_toggle": "update",
    "toggle_todo": "update",
    "complete_step": "progress",
    "advance": "progress",
    "goal_status": "goal",
    "reset": "clear",
}

PLAN_VISIBLE_ACTIONS: tuple[str, ...] = (
    "get",
    "set",
    "append",
    "update",
    "progress",
    "clear",
)

# The unified handler keeps this canonical action for direct-call compatibility,
# but the public UTCP plan surface is intentionally owned by PLAN_VISIBLE_ACTIONS.
PLAN_LEGACY_CANONICAL_ACTIONS: tuple[str, ...] = ("goal",)
PLAN_RUNTIME_ALIAS_ACTIONS: tuple[str, ...] = tuple(PLAN_ACTION_ALIASES.keys())
PLAN_ACCEPTED_ACTIONS: tuple[str, ...] = (
    PLAN_VISIBLE_ACTIONS + PLAN_LEGACY_CANONICAL_ACTIONS + PLAN_RUNTIME_ALIAS_ACTIONS
)

# Internal runtime/binding controls that remain intentionally outside the public UTCP surface.
PLAN_INTERNAL_PASSTHROUGH_FIELDS = frozenset(
    {
        "scope",
        "session_id",
        "ai_instance_id",
        "execution_id",
        "selector",
        "scope_variant",
        "allow_index",
        "if_version",
        "_context",
        "metadata",
        "metadata_mode",
        "step_metadata",
        "current_step_index",
        "target",
        "_chained_goal",
        # hidden legacy aliases still accepted through direct Python call paths
        "plan",
        "items",
        "updates",
    }
)

PLAN_ACTION_HINTS: dict[str, str] = {
    "get": "Use action='get' to inspect the current plan. Add plan_key for a sibling backlog and view='summary' when you only need the action snapshot.",
    "set": "Use action='set' only when stateful planning is useful; steps should be checkable work boundaries kept in sync with actual progress.",
    "append": "Use action='append' to extend a meaningful plan with checkable steps or todos. Update status when appended work actually happens.",
    "goal": "Legacy direct-call compatibility only. Use the dedicated goal(action=...) tool for public goal lifecycle control.",
    "update": "Use action='update' for step/todo patches. For one step, pass step_id or step_index plus text/status/notes. For one todo, pass todo_id or todo_index plus done/text/priority/due_date/notes. For multiple edits, pass step_updates and/or todo_updates.",
    "progress": "Use action='progress' with mode='complete' or mode='advance'. mode='complete' completes the targeted/current step; mode='advance' completes it and moves to the next pending step.",
    "clear": "Use one action='clear' call when the active plan is no longer the current state object; sibling backlog history is preserved for the scope.",
}


def normalize_plan_action(raw_action: Any) -> tuple[str | None, str | None]:
    requested = str(raw_action).strip().lower() if raw_action is not None else ""
    if not requested:
        return None, None
    return requested, PLAN_ACTION_ALIASES.get(requested, requested)


def build_plan_action_hint(action: str | None) -> str | None:
    if not action:
        return None
    return PLAN_ACTION_HINTS.get(action)


def is_plan_action_declared(raw_action: Any) -> bool:
    requested, normalized = normalize_plan_action(raw_action)
    return bool(
        requested
        and normalized
        and (requested in PLAN_ACCEPTED_ACTIONS or normalized in PLAN_VISIBLE_ACTIONS)
    )


__all__ = [
    "PLAN_ACCEPTED_ACTIONS",
    "PLAN_ACTION_ALIASES",
    "PLAN_ACTION_HINTS",
    "PLAN_INTERNAL_PASSTHROUGH_FIELDS",
    "PLAN_LEGACY_CANONICAL_ACTIONS",
    "PLAN_RUNTIME_ALIAS_ACTIONS",
    "PLAN_VISIBLE_ACTIONS",
    "build_plan_action_hint",
    "is_plan_action_declared",
    "normalize_plan_action",
]
