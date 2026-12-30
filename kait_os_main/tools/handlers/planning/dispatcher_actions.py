"""Action handlers for unified planning dispatcher."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from .common import (
    _to_text,
    _error,
    _find_next_pending_step_index,
    _is_record,
    _normalize_target_selector,
    _project_summary_view,
    _resolve_current_step_index,
    _resolve_target_index,
    _structured_planning_error,
    _to_int,
    _with_action_metadata,
)
from .goal_ops import apply_goal_action

PlanCallable = Callable[..., Awaitable[dict[str, Any]]]


def _resolve_action_target(
    *,
    target: Any,
    target_id: str | None,
    target_index: int | None,
    allow_index: bool,
    item_name: str,
    required: bool,
) -> tuple[str | None, int | None, str | None]:
    normalized_id, normalized_index, target_error = _normalize_target_selector(
        target=target,
        target_id=target_id,
        target_index=target_index,
        allow_index=allow_index,
        item_name=item_name,
    )
    if target_error:
        return None, None, target_error
    if required and normalized_id is None and normalized_index is None:
        return None, None, f"{item_name} target is required"
    return normalized_id, normalized_index, None


def _wrap(
    payload: dict[str, Any],
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    events: list[str] | None = None,
    changed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _with_action_metadata(
        payload,
        action=action,
        canonical_action=canonical_action,
        events=events,
        changed=changed,
        return_plan=return_plan,
    )


def _pluralize(count: int, singular: str, plural: str | None = None) -> str:
    return singular if count == 1 else (plural or f"{singular}s")


def _build_plan_progress_message(
    payload: dict[str, Any],
    *,
    step_update_count: int = 0,
    todo_update_count: int = 0,
) -> str:
    plan_obj = payload.get("plan") if _is_record(payload.get("plan")) else {}
    steps = plan_obj.get("steps") if isinstance(plan_obj.get("steps"), list) else []
    todos = plan_obj.get("todos") if isinstance(plan_obj.get("todos"), list) else []
    completed_steps = sum(1 for step in steps if _is_record(step) and step.get("status") == "completed")
    in_progress_steps = sum(1 for step in steps if _is_record(step) and step.get("status") == "in_progress")
    skipped_steps = sum(1 for step in steps if _is_record(step) and step.get("status") == "skipped")
    done_todos = sum(1 for todo in todos if _is_record(todo) and todo.get("done") is True)

    update_parts: list[str] = []
    if step_update_count:
        step_state_parts = [f"{completed_steps} completed", f"{in_progress_steps} in progress"]
        if skipped_steps:
            step_state_parts.append(f"{skipped_steps} skipped")
        update_parts.append(
            f"{step_update_count} {_pluralize(step_update_count, 'step')}: "
            f"{', '.join(step_state_parts)}"
        )
    if todo_update_count:
        update_parts.append(f"{todo_update_count} {_pluralize(todo_update_count, 'todo', 'todos')}: {done_todos} done")
    subject = "Plan updated"
    if update_parts:
        subject = f"Updated {' and '.join(update_parts)}"

    progress_parts: list[str] = []
    if steps:
        actionable_steps = sum(
            1
            for step in steps
            if _is_record(step) and step.get("status") not in {"skipped"}
        )
        if skipped_steps:
            progress_parts.append(
                f"Current progress: {completed_steps}/{actionable_steps} actionable complete; {skipped_steps} skipped"
            )
        else:
            progress_parts.append(f"Current progress: {completed_steps}/{len(steps)} complete")
    if todo_update_count and todos:
        progress_parts.append(f"todos: {done_todos}/{len(todos)} done")

    if not progress_parts:
        return f"{subject}."
    return f"{subject}. {'; '.join(progress_parts)}."


def _count_step_statuses(steps: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for step in steps:
        status = _to_text(step.get("status")) if _is_record(step) else None
        status = status or "unknown"
        counts[status] = counts.get(status, 0) + 1
    return counts


def _suggested_completion_next_calls(*, include_retry_by_id: bool = True) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = [
        {
            "tool": "plan",
            "args": {"action": "get", "view": "summary"},
            "reason": "Refresh the active plan and choose the correct next mutation from the returned state.",
        }
    ]
    if include_retry_by_id:
        calls.append(
            {
                "tool": "plan",
                "args_template": {"action": "progress", "mode": "complete", "step_id": "<step_id>"},
                "reason": "If a specific unfinished step should be completed, retry with its stable step_id from plan(action='get').",
            }
        )
    calls.append(
        {
            "tool": "plan",
            "args": {"action": "clear"},
            "condition": "Only when the plan is already finished and should be closed.",
        }
    )
    return calls


def _completion_state_error(
    *,
    action: str,
    code: str,
    message: str,
    steps: list[dict[str, Any]],
    current_step_index: int | None = None,
    current_step_index_source: str | None = None,
    detail: dict[str, Any] | None = None,
    hint: str | None = None,
    include_retry_by_id: bool = True,
) -> dict[str, Any]:
    details: dict[str, Any] = {
        "action": action,
        "step_count": len(steps),
        "status_counts": _count_step_statuses(steps),
    }
    if current_step_index is not None:
        details["current_step_index"] = current_step_index
    if current_step_index_source is not None:
        details["current_step_index_source"] = current_step_index_source
    if detail:
        details.update(detail)

    details["mutation_applied"] = False
    details["suggested_next_calls"] = _suggested_completion_next_calls(include_retry_by_id=include_retry_by_id)
    payload = _structured_planning_error(
        "plan",
        code=code,
        message=message,
        detail=details,
        retryable=False,
        error_type="state_error",
        hint=hint or "Call plan(action='get', view='summary') to refresh state before retrying; target a step by step_id when the current-step cursor may be stale.",
    )
    return payload


def _current_step_pointer(
    *,
    current_step_index: int | None,
    plan_data: dict[str, Any],
) -> tuple[int | None, str | None]:
    requested_idx = _to_int(current_step_index)
    if requested_idx is not None:
        return requested_idx, "request.current_step_index"
    stored_idx = _to_int(plan_data.get("current_step_index"))
    if stored_idx is not None:
        return stored_idx, "plan.current_step_index"
    return None, None


async def _action_goal(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    common_kwargs: dict[str, Any],
    goal_action: str | None,
    objective: str | None,
    goal_id: str | None,
    goal_status: str | None,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | int | str | None,
    notes: str | None,
    goal_metadata: dict[str, Any] | None,
    view: str | None,
    if_version: int | None,
) -> dict[str, Any]:
    resolved_goal_view = view or ("summary" if not return_plan else None)
    result = await apply_goal_action(
        goal_action=goal_action,
        objective=objective,
        goal_id=goal_id,
        goal_status=goal_status,
        token_budget=token_budget,
        tokens_used=tokens_used,
        time_used_seconds=time_used_seconds,
        notes=notes,
        goal_metadata=goal_metadata,
        view=resolved_goal_view,
        if_version=if_version,
        **common_kwargs,
    )

    events: list[str] = []
    changed: dict[str, Any] = {}
    if isinstance(result.get("events"), list):
        events = [str(item) for item in result["events"]]
    if _is_record(result.get("changed")):
        changed = dict(result["changed"])
    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=True,
        events=events or None,
        changed=changed or None,
    )


async def _action_get(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    view: str | None,
    get_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
) -> dict[str, Any]:
    resolved_view = (_to_text(view) or "full").lower()
    if resolved_view not in {"full", "summary"}:
        return _wrap(
            _error("plan", "view must be one of full/summary"),
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    result = await get_plan_fn(**common_kwargs)
    # Reconcile derived lifecycle status while the canonical plan body is still
    # available. Summary/no-body projection removes that body, so projecting
    # first would leave plan_outline.status at the persisted label (often
    # "active") even when every actionable step/todo is complete.
    result = _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=True,
    )
    return _project_summary_view(result, view=resolved_view, return_plan=return_plan)


async def _action_set(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    set_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    steps: list[Any] | str | None,
    plan_text: str | None,
    title: str | None,
    current_step_index: int | None,
    todos: list[Any] | None,
    metadata: dict[str, Any] | None,
    metadata_mode: str | None,
    if_version: int | None,
    chained_goal: dict[str, Any] | None,
    replace: bool,
    event_name: str,
    change_mode: str,
) -> dict[str, Any]:
    if steps is None and not todos:
        message = (
            "set action requires steps or todos"
            if replace
            else "append action requires steps or todos"
        )
        return _wrap(
            _error("plan", message),
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    resolved_title = title

    result = await set_plan_fn(
        steps=steps,
        plan_text=None,
        title=resolved_title,
        replace=replace,
        current_step_index=current_step_index,
        todos=todos,
        metadata=metadata,
        metadata_mode=metadata_mode,
        if_version=if_version,
        **common_kwargs,
    )
    append_receipt = result.get("_append_receipt") if _is_record(result.get("_append_receipt")) else {}

    events = [event_name]
    changed: dict[str, Any] = {"steps_updated": change_mode, "todos_updated": change_mode}
    if result.get("ok") and _is_record(chained_goal):
        goal_result = await apply_goal_action(
            goal_action=chained_goal.get("goal_action"),
            objective=chained_goal.get("objective"),
            goal_id=chained_goal.get("goal_id"),
            goal_status=chained_goal.get("goal_status"),
            token_budget=chained_goal.get("token_budget"),
            tokens_used=chained_goal.get("tokens_used"),
            time_used_seconds=chained_goal.get("time_used_seconds"),
            notes=chained_goal.get("notes"),
            goal_metadata=chained_goal.get("goal_metadata"),
            view="summary",
            if_version=None,
            **common_kwargs,
        )
        if not goal_result.get("ok"):
            failed = dict(goal_result)
            error = failed.get("error") if _is_record(failed.get("error")) else None
            if error is not None:
                details = error.get("details") if _is_record(error.get("details")) else {}
                details = dict(details)
                details["plan_mutation_applied"] = True
                details["failed_chained_action"] = "goal"
                error["details"] = details
                error.setdefault(
                    "hint",
                    "The plan content mutation was applied, but the embedded goal mutation failed. Inspect plan(action='get') and retry plan(action='goal', goal={...}) if needed.",
                )
            failed["plan_mutation_applied"] = True
            return _wrap(
                failed,
                action=action,
                canonical_action=canonical_action,
                return_plan=return_plan,
                events=events,
                changed=changed,
            )

        result = dict(result)
        for key in (
            "goal_action",
            "goal_status",
            "goal_id",
            "goal_included",
            "previous_goal_summary",
            "removed",
            "noop",
        ):
            if key in goal_result:
                result[key] = goal_result[key]
        if isinstance(goal_result.get("events"), list):
            for event in goal_result["events"]:
                event_text = str(event)
                if event_text not in events:
                    events.append(event_text)
        if _is_record(goal_result.get("changed")):
            changed["goal"] = dict(goal_result["changed"])
        result["message"] = "Applied plan content and active goal."

    wrapped = _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )
    if wrapped.get("ok") and not replace and append_receipt:
        refs = dict(wrapped.get("refs")) if _is_record(wrapped.get("refs")) else {}
        for key in ("appended_step_ids", "appended_todo_ids"):
            values = append_receipt.get(key)
            if isinstance(values, list) and values:
                refs[key] = [str(value) for value in values]
        if refs:
            wrapped["refs"] = refs
    return wrapped


async def _action_update_step(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    update_plan_step_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    step_id: str | None,
    step_index: int | None,
    allow_index: bool,
    text: str | None,
    status: str | None,
    notes: str | None,
    refs: list[str] | str | None,
    step_metadata: dict[str, Any] | None,
    if_version: int | None,
) -> dict[str, Any]:
    resolved_step_id, resolved_step_index, target_error = _resolve_action_target(
        target=target,
        target_id=step_id,
        target_index=step_index,
        allow_index=allow_index,
        item_name="step",
        required=True,
    )
    if target_error:
        payload = _error("plan", target_error)
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    result = await update_plan_step_fn(
        step_id=resolved_step_id,
        step_index=resolved_step_index,
        text=text,
        status=status,
        notes=notes,
        refs=refs,
        step_metadata=step_metadata,
        if_version=if_version,
        **common_kwargs,
    )

    events: list[str] = []
    changed: dict[str, Any] = {}
    if result.get("ok"):
        if result.get("noop"):
            events.append("step_update_noop")
        else:
            plan_data = result.get("plan") if _is_record(result.get("plan")) else {}
            steps_data = plan_data.get("steps") if isinstance(plan_data.get("steps"), list) else []
            resolved_idx, _ = _resolve_target_index(
                steps_data,
                target_id=resolved_step_id,
                target_index=resolved_step_index,
                item_name="step",
            )
            if resolved_idx is not None and 0 <= resolved_idx < len(steps_data):
                step_obj = steps_data[resolved_idx]
                step_obj_id = _to_text(step_obj.get("id")) if _is_record(step_obj) else None
                if step_obj_id:
                    events.append(f"step_updated:{step_obj_id}")
                    changed["steps_updated"] = [step_obj_id]
    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )


async def _action_batch_update(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    batch_update_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    step_updates: list[Any] | None,
    todo_updates: list[Any] | None,
    current_step_index: int | None,
    allow_index: bool,
    if_version: int | None,
) -> dict[str, Any]:
    result = await batch_update_plan_fn(
        step_updates=step_updates,
        todo_updates=todo_updates,
        current_step_index=current_step_index,
        allow_index=allow_index,
        if_version=if_version,
        **common_kwargs,
    )

    events: list[str] = []
    changed: dict[str, Any] = {}
    if result.get("ok"):
        if result.get("noop"):
            events.append("plan_batch_noop")
            changed["batch_updated"] = False
        else:
            events.append("plan_batch_updated")
            changed["batch_updated"] = True
            changed["step_updates"] = len(step_updates) if isinstance(step_updates, list) else 0
            changed["todo_updates"] = len(todo_updates) if isinstance(todo_updates, list) else 0
        if not _to_text(result.get("message")):
            result = dict(result)
            result["message"] = _build_plan_progress_message(
                result,
                step_update_count=changed.get("step_updates") if isinstance(changed.get("step_updates"), int) else 0,
                todo_update_count=changed.get("todo_updates") if isinstance(changed.get("todo_updates"), int) else 0,
            )
    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )



def _has_update_payload_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _compact_patch_payload(**values: Any) -> dict[str, Any]:
    return {key: value for key, value in values.items() if _has_update_payload_value(value)}


async def _action_update(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    update_plan_step_fn: PlanCallable,
    batch_update_plan_fn: PlanCallable,
    toggle_todo_item_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    step_id: str | None,
    step_index: int | None,
    todo_id: str | None,
    todo_index: int | None,
    allow_index: bool,
    text: str | None,
    status: str | None,
    notes: str | None,
    refs: list[str] | str | None,
    done: bool | None,
    priority: str | None,
    due_date: str | None,
    step_metadata: dict[str, Any] | None,
    step_updates: list[Any] | None,
    todo_updates: list[Any] | None,
    current_step_index: int | None,
    if_version: int | None,
) -> dict[str, Any]:
    if step_updates or todo_updates:
        return await _action_batch_update(
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            batch_update_plan_fn=batch_update_plan_fn,
            common_kwargs=common_kwargs,
            step_updates=step_updates,
            todo_updates=todo_updates,
            current_step_index=current_step_index,
            allow_index=allow_index,
            if_version=if_version,
        )

    has_step_target = any(_has_update_payload_value(value) for value in (step_id, step_index)) or (
        _is_record(target) and not any(_has_update_payload_value(value) for value in (todo_id, todo_index))
    )
    has_todo_target = any(_has_update_payload_value(value) for value in (todo_id, todo_index))

    if has_step_target and has_todo_target:
        return _wrap(
            _error("plan", "action=update received both step and todo targets; use step_updates/todo_updates for mixed edits"),
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    if has_step_target:
        return await _action_update_step(
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            update_plan_step_fn=update_plan_step_fn,
            common_kwargs=common_kwargs,
            target=target,
            step_id=step_id,
            step_index=step_index,
            allow_index=allow_index,
            text=text,
            status=status,
            notes=notes,
            refs=refs,
            step_metadata=step_metadata,
            if_version=if_version,
        )

    if has_todo_target:
        todo_patch = _compact_patch_payload(
            done=done,
            text=text,
            priority=priority,
            due_date=due_date,
            notes=notes,
        )
        if not todo_patch and action in {"toggle_todo", "todo_toggle"}:
            return await _action_toggle_todo(
                action=action,
                canonical_action=canonical_action,
                return_plan=return_plan,
                toggle_todo_item_fn=toggle_todo_item_fn,
                common_kwargs=common_kwargs,
                target=target,
                todo_id=todo_id,
                todo_index=todo_index,
                allow_index=allow_index,
                done=done,
                if_version=if_version,
            )
        if not todo_patch:
            return _wrap(
                _error("plan", "action=update with a todo target requires one of done, text, priority, due_date, or notes"),
                action=action,
                canonical_action=canonical_action,
                return_plan=return_plan,
            )
        todo_update: dict[str, Any] = dict(todo_patch)
        if _has_update_payload_value(todo_id):
            todo_update["todo_id"] = todo_id
        elif _has_update_payload_value(todo_index):
            todo_update["todo_index"] = todo_index
        return await _action_batch_update(
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            batch_update_plan_fn=batch_update_plan_fn,
            common_kwargs=common_kwargs,
            step_updates=None,
            todo_updates=[todo_update],
            current_step_index=current_step_index,
            allow_index=allow_index,
            if_version=if_version,
        )

    return _wrap(
        _error("plan", "action=update requires step_updates, todo_updates, a step target, or a todo target"),
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
    )


def _no_actionable_step_error(*, action: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    all_completed = bool(steps) and all(
        _is_record(step) and _to_text(step.get("status")) == "completed"
        for step in steps
    )
    code = "plan_already_complete" if all_completed else "plan_no_active_step"
    message = (
        "All plan steps are already completed; no mutation was applied."
        if all_completed
        else "No active or pending plan step is available to complete; no mutation was applied."
    )
    return _completion_state_error(
        action=action,
        code=code,
        message=message,
        steps=steps,
        include_retry_by_id=False,
    )


def _resolve_complete_step_index(
    *,
    action: str,
    current_steps: list[dict[str, Any]],
    has_explicit_target: bool,
    step_id: str | None,
    step_index: int | None,
    current_step_index: int | None,
    current_plan: dict[str, Any],
) -> tuple[int | None, dict[str, Any] | None]:
    if not has_explicit_target:
        resolved_idx, idx_source = _current_step_pointer(
            current_step_index=current_step_index,
            plan_data=current_plan,
        )
        if resolved_idx is not None:
            if resolved_idx < 0 or resolved_idx >= len(current_steps):
                return None, _completion_state_error(
                    action=action,
                    code="plan_current_step_out_of_range",
                    message="The current step cursor is out of range; no mutation was applied.",
                    steps=current_steps,
                    current_step_index=resolved_idx,
                    current_step_index_source=idx_source,
                    detail={"valid_step_index_range": [0, len(current_steps) - 1]},
                )
            current_step = current_steps[resolved_idx]
            current_status = _to_text(current_step.get("status")) if _is_record(current_step) else None
            if current_status not in {"pending", "in_progress"}:
                fallback_idx = _resolve_current_step_index(current_steps)
                if fallback_idx is None:
                    return None, _no_actionable_step_error(action=action, steps=current_steps)
                return None, _completion_state_error(
                    action=action,
                    code="plan_stale_current_step",
                    message="The current step cursor points to a non-actionable step; no mutation was applied.",
                    steps=current_steps,
                    current_step_index=resolved_idx,
                    current_step_index_source=idx_source,
                    detail={
                        "current_step_status": current_status,
                        "next_actionable_step_index": fallback_idx,
                    },
                )
            return resolved_idx, None

        fallback_idx = _resolve_current_step_index(current_steps)
        if fallback_idx is None:
            return None, _no_actionable_step_error(action=action, steps=current_steps)
        return fallback_idx, None

    resolved_idx, target_error = _resolve_target_index(
        current_steps,
        target_id=step_id,
        target_index=step_index,
        item_name="step",
    )
    if target_error:
        return None, _completion_state_error(
            action=action,
            code="plan_step_target_invalid",
            message=f"Invalid step target: {target_error}; no mutation was applied.",
            steps=current_steps,
            detail={"step_id": step_id, "step_index": step_index, "target_error": target_error},
        )
    if resolved_idx is None:
        return None, _completion_state_error(
            action=action,
            code="plan_step_target_invalid",
            message="Step target resolution failed; no mutation was applied.",
            steps=current_steps,
            detail={"step_id": step_id, "step_index": step_index},
        )
    pointed_step = current_steps[resolved_idx]
    pointed_status = _to_text(pointed_step.get("status")) if _is_record(pointed_step) else None
    if pointed_status not in {"pending", "in_progress"}:
        return None, _completion_state_error(
            action=action,
            code="plan_step_not_actionable",
            message="The targeted step is not pending or in progress; no mutation was applied.",
            steps=current_steps,
            current_step_index=resolved_idx,
            current_step_index_source="explicit_target",
            detail={"current_step_status": pointed_status},
        )
    return resolved_idx, None



def _build_complete_step_batch(
    *,
    current_steps: list[dict[str, Any]],
    resolved_idx: int,
    notes: str | None,
    refs: list[str] | str | None,
    auto_next: bool,
) -> tuple[list[dict[str, Any]], int | None, int | None]:
    completed_patch: dict[str, Any] = {"status": "completed", "notes": notes}
    if refs is not None:
        completed_patch["refs"] = refs
    step_updates: list[dict[str, Any]] = [
        {
            "target": {"type": "index", "index": resolved_idx},
            "patch": completed_patch,
        }
    ]

    next_idx = _find_next_pending_step_index(current_steps, resolved_idx)
    if auto_next and next_idx is not None:
        step_updates.append(
            {
                "target": {"type": "index", "index": next_idx},
                "patch": {"status": "in_progress"},
            }
        )
        return step_updates, None, next_idx

    # Completing a step without auto-advance must not persist a cursor to the
    # newly completed item. Let batch_update_plan derive the next actionable
    # step (or None when no work remains) from the patched step states.
    return step_updates, None, None


async def _action_complete_step(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    get_plan_fn: PlanCallable,
    update_plan_step_fn: PlanCallable,
    batch_update_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    step_id: str | None,
    step_index: int | None,
    allow_index: bool,
    current_step_index: int | None,
    notes: str | None,
    refs: list[str] | str | None,
    auto_next: bool,
    if_version: int | None,
) -> dict[str, Any]:
    _ = update_plan_step_fn
    resolved_step_id, resolved_step_index, target_error = _resolve_action_target(
        target=target,
        target_id=step_id,
        target_index=step_index,
        allow_index=allow_index,
        item_name="step",
        required=False,
    )
    if target_error:
        payload = _error("plan", target_error)
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    events: list[str] = []
    changed: dict[str, Any] = {}
    current = await get_plan_fn(**common_kwargs)
    if not current.get("ok"):
        return _wrap(
            current,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )

    current_plan = current.get("plan") if _is_record(current.get("plan")) else {}
    current_steps = current_plan.get("steps") if isinstance(current_plan.get("steps"), list) else []
    if not current_steps:
        payload = _completion_state_error(
            action=action,
            code="plan_no_steps",
            message="Plan has no steps to complete; no mutation was applied.",
            steps=current_steps,
            include_retry_by_id=False,
        )
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )

    resolved_idx, resolve_error = _resolve_complete_step_index(
        action=action,
        current_steps=current_steps,
        has_explicit_target=resolved_step_id is not None or resolved_step_index is not None,
        step_id=resolved_step_id,
        step_index=resolved_step_index,
        current_step_index=current_step_index,
        current_plan=current_plan,
    )
    if resolve_error is not None or resolved_idx is None:
        payload = resolve_error or _completion_state_error(
            action=action,
            code="plan_step_target_invalid",
            message="Step target resolution failed; no mutation was applied.",
            steps=current_steps,
        )
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )

    step_obj = current_steps[resolved_idx]
    step_obj_id = _to_text(step_obj.get("id")) if _is_record(step_obj) else None
    step_updates, requested_current_idx, next_idx = _build_complete_step_batch(
        current_steps=current_steps,
        resolved_idx=resolved_idx,
        notes=notes,
        refs=refs,
        auto_next=auto_next,
    )
    completed = await batch_update_plan_fn(
        step_updates=step_updates,
        current_step_index=next_idx if auto_next and next_idx is not None else requested_current_idx,
        allow_index=True,
        if_version=if_version,
        **common_kwargs,
    )
    if not completed.get("ok"):
        return _wrap(
            completed,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )
    if step_obj_id:
        events.append(f"step_completed:{step_obj_id}")
        changed["steps_updated"] = [step_obj_id]

    completed = dict(completed)
    if next_idx is not None:
        completed_plan = completed.get("plan") if _is_record(completed.get("plan")) else {}
        completed_steps = completed_plan.get("steps") if isinstance(completed_plan.get("steps"), list) else []
        if 0 <= next_idx < len(completed_steps):
            next_step = completed_steps[next_idx]
            next_step_id = _to_text(next_step.get("id")) if _is_record(next_step) else None
            if next_step_id:
                events.append(f"auto_advanced:{next_step_id}")
                changed["current_step_id_changed"] = True
                changed.setdefault("steps_in_progress", []).append(next_step_id)
        completed["message"] = "Completed the current plan step and advanced to the next pending step."
    elif auto_next:
        completed["message"] = "Completed the current plan step. No pending step remains to advance."
    else:
        completed["message"] = "Completed the current plan step."

    return _wrap(
        completed,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )


async def _action_advance(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    get_plan_fn: PlanCallable,
    update_plan_step_fn: PlanCallable,
    batch_update_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    step_id: str | None,
    step_index: int | None,
    allow_index: bool,
    current_step_index: int | None,
    notes: str | None,
    refs: list[str] | str | None,
    if_version: int | None,
) -> dict[str, Any]:
    _ = update_plan_step_fn
    resolved_step_id, resolved_step_index, target_error = _resolve_action_target(
        target=target,
        target_id=step_id,
        target_index=step_index,
        allow_index=allow_index,
        item_name="step",
        required=False,
    )
    if target_error:
        payload = _error("plan", target_error)
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    events: list[str] = []
    changed: dict[str, Any] = {}
    current = await get_plan_fn(**common_kwargs)
    if not current.get("ok"):
        return _wrap(
            current,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )

    plan_data = current.get("plan") if _is_record(current.get("plan")) else {}
    steps_data = plan_data.get("steps") if isinstance(plan_data.get("steps"), list) else []
    if not steps_data:
        payload = _completion_state_error(
            action=action,
            code="plan_no_steps",
            message="Plan has no steps to advance; no mutation was applied.",
            steps=steps_data,
            include_retry_by_id=False,
        )
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )

    has_explicit_target = resolved_step_id is not None or resolved_step_index is not None
    if has_explicit_target:
        idx, target_error = _resolve_target_index(
            steps_data,
            target_id=resolved_step_id,
            target_index=resolved_step_index,
            item_name="step",
        )
        if target_error or idx is None:
            payload = _completion_state_error(
                action=action,
                code="plan_step_target_invalid",
                message=f"Invalid step target: {target_error or 'resolution failed'}; no mutation was applied.",
                steps=steps_data,
                detail={
                    "step_id": resolved_step_id,
                    "step_index": resolved_step_index,
                    "target_error": target_error,
                },
            )
            return _wrap(
                payload,
                action=action,
                canonical_action=canonical_action,
                return_plan=return_plan,
                events=events,
                changed=changed,
            )
        pointed_step = steps_data[idx]
        pointed_status = _to_text(pointed_step.get("status")) if _is_record(pointed_step) else None
        if pointed_status not in {"pending", "in_progress"}:
            payload = _completion_state_error(
                action=action,
                code="plan_step_not_actionable",
                message="The targeted step is not pending or in progress; no mutation was applied.",
                steps=steps_data,
                current_step_index=idx,
                current_step_index_source="explicit_target",
                detail={"current_step_status": pointed_status},
            )
            return _wrap(
                payload,
                action=action,
                canonical_action=canonical_action,
                return_plan=return_plan,
                events=events,
                changed=changed,
            )
    else:
        idx, idx_source = _current_step_pointer(
            current_step_index=current_step_index,
            plan_data=plan_data,
        )
        if idx is not None:
            if idx < 0 or idx >= len(steps_data):
                payload = _completion_state_error(
                    action=action,
                    code="plan_current_step_out_of_range",
                    message="The current step cursor is out of range; no mutation was applied.",
                    steps=steps_data,
                    current_step_index=idx,
                    current_step_index_source=idx_source,
                    detail={"valid_step_index_range": [0, len(steps_data) - 1]},
                )
                return _wrap(
                    payload,
                    action=action,
                    canonical_action=canonical_action,
                    return_plan=return_plan,
                    events=events,
                    changed=changed,
                )
            pointed_step = steps_data[idx]
            pointed_status = _to_text(pointed_step.get("status")) if _is_record(pointed_step) else None
            if pointed_status not in {"pending", "in_progress"}:
                fallback_idx = _resolve_current_step_index(steps_data)
                if fallback_idx is None:
                    payload = _no_actionable_step_error(action=action, steps=steps_data)
                else:
                    payload = _completion_state_error(
                        action=action,
                        code="plan_stale_current_step",
                        message="The current step cursor points to a non-actionable step; no mutation was applied.",
                        steps=steps_data,
                        current_step_index=idx,
                        current_step_index_source=idx_source,
                        detail={
                            "current_step_status": pointed_status,
                            "next_actionable_step_index": fallback_idx,
                        },
                    )
                return _wrap(
                    payload,
                    action=action,
                    canonical_action=canonical_action,
                    return_plan=return_plan,
                    events=events,
                    changed=changed,
                )
        else:
            idx = _resolve_current_step_index(steps_data)
            if idx is None:
                payload = _no_actionable_step_error(action=action, steps=steps_data)
                return _wrap(
                    payload,
                    action=action,
                    canonical_action=canonical_action,
                    return_plan=return_plan,
                    events=events,
                    changed=changed,
                )

    current_step = steps_data[idx]
    current_step_id = _to_text(current_step.get("id")) if _is_record(current_step) else None
    next_idx = _find_next_pending_step_index(steps_data, idx)
    completed_patch: dict[str, Any] = {"status": "completed"}
    resolved_notes = _to_text(notes)
    if resolved_notes is not None:
        completed_patch["notes"] = resolved_notes
    if refs is not None:
        completed_patch["refs"] = refs
    step_updates: list[dict[str, Any]] = [
        {
            "target": {"type": "index", "index": idx},
            "patch": completed_patch,
        }
    ]
    if next_idx is not None:
        step_updates.append(
            {
                "target": {"type": "index", "index": next_idx},
                "patch": {"status": "in_progress"},
            }
        )

    advanced = await batch_update_plan_fn(
        step_updates=step_updates,
        current_step_index=next_idx,
        allow_index=True,
        if_version=if_version,
        **common_kwargs,
    )
    if not advanced.get("ok"):
        return _wrap(
            advanced,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            events=events,
            changed=changed,
        )
    if current_step_id:
        events.append(f"step_completed:{current_step_id}")
        changed["steps_updated"] = [current_step_id]

    if next_idx is not None:
        advanced_plan = advanced.get("plan") if _is_record(advanced.get("plan")) else {}
        advanced_steps = advanced_plan.get("steps") if isinstance(advanced_plan.get("steps"), list) else []
        if 0 <= next_idx < len(advanced_steps):
            next_step = advanced_steps[next_idx]
            next_step_id = _to_text(next_step.get("id")) if _is_record(next_step) else None
            if next_step_id:
                events.append(f"auto_advanced:{next_step_id}")
                changed["current_step_id_changed"] = True
                changed.setdefault("steps_in_progress", []).append(next_step_id)
        advanced = dict(advanced)
        advanced["message"] = "Completed the current step and advanced to the next pending step."
    else:
        advanced = dict(advanced)
        advanced["message"] = "Completed the current step. No pending step remains to advance."

    return _wrap(
        advanced,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )



async def _action_progress(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    get_plan_fn: PlanCallable,
    update_plan_step_fn: PlanCallable,
    batch_update_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    step_id: str | None,
    step_index: int | None,
    allow_index: bool,
    current_step_index: int | None,
    notes: str | None,
    progress_mode: str | None,
    refs: list[str] | str | None,
    if_version: int | None,
) -> dict[str, Any]:
    resolved_mode = (_to_text(progress_mode) or "").lower()
    if not resolved_mode:
        resolved_mode = "advance" if action == "advance" else "complete"
    if resolved_mode in {"advance", "next"}:
        return await _action_advance(
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
            get_plan_fn=get_plan_fn,
            update_plan_step_fn=update_plan_step_fn,
            batch_update_plan_fn=batch_update_plan_fn,
            common_kwargs=common_kwargs,
            target=target,
            step_id=step_id,
            step_index=step_index,
            allow_index=allow_index,
            current_step_index=current_step_index,
            notes=notes,
            refs=refs,
            if_version=if_version,
        )
    return await _action_complete_step(
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        get_plan_fn=get_plan_fn,
        update_plan_step_fn=update_plan_step_fn,
        batch_update_plan_fn=batch_update_plan_fn,
        common_kwargs=common_kwargs,
        target=target,
        step_id=step_id,
        step_index=step_index,
        allow_index=allow_index,
        current_step_index=current_step_index,
        notes=notes,
        refs=refs,
        auto_next=False,
        if_version=if_version,
    )

async def _action_add_todo(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    add_todo_item_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    text: str | None,
    todo_id: str | None,
    done: bool | None,
    priority: str | None,
    due_date: str | None,
    notes: str | None,
    if_version: int | None,
) -> dict[str, Any]:
    result = await add_todo_item_fn(
        text=text,
        todo_id=todo_id,
        done=bool(done) if done is not None else False,
        priority=priority,
        due_date=due_date,
        notes=notes,
        if_version=if_version,
        **common_kwargs,
    )

    events: list[str] = []
    changed: dict[str, Any] = {}
    if result.get("ok"):
        plan_data = result.get("plan") if _is_record(result.get("plan")) else {}
        todos_data = plan_data.get("todos") if isinstance(plan_data.get("todos"), list) else []
        if todos_data:
            last = todos_data[-1]
            last_id = _to_text(last.get("id")) if _is_record(last) else None
            if last_id:
                events.append(f"todo_added:{last_id}")
                changed["todos_updated"] = [last_id]

    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )


async def _action_toggle_todo(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    toggle_todo_item_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    target: Any,
    todo_id: str | None,
    todo_index: int | None,
    allow_index: bool,
    done: bool | None,
    if_version: int | None,
) -> dict[str, Any]:
    resolved_todo_id, resolved_todo_index, target_error = _resolve_action_target(
        target=target,
        target_id=todo_id,
        target_index=todo_index,
        allow_index=allow_index,
        item_name="todo",
        required=True,
    )
    if target_error:
        payload = _error("plan", target_error)
        return _wrap(
            payload,
            action=action,
            canonical_action=canonical_action,
            return_plan=return_plan,
        )

    result = await toggle_todo_item_fn(
        todo_id=resolved_todo_id,
        todo_index=resolved_todo_index,
        done=done,
        if_version=if_version,
        **common_kwargs,
    )

    events: list[str] = []
    changed: dict[str, Any] = {}
    if result.get("ok"):
        if result.get("noop"):
            events.append("todo_toggle_noop")
        else:
            plan_data = result.get("plan") if _is_record(result.get("plan")) else {}
            todos_data = plan_data.get("todos") if isinstance(plan_data.get("todos"), list) else []
            resolved_idx, _ = _resolve_target_index(
                todos_data,
                target_id=resolved_todo_id,
                target_index=resolved_todo_index,
                item_name="todo",
            )
            if resolved_idx is not None and 0 <= resolved_idx < len(todos_data):
                todo = todos_data[resolved_idx]
                todo_id_resolved = _to_text(todo.get("id")) if _is_record(todo) else None
                if todo_id_resolved:
                    todo_done = bool(todo.get("done")) if _is_record(todo) else False
                    status_value = "done" if todo_done else "pending"
                    events.append(f"todo_toggled:{todo_id_resolved}:{status_value}")
                    changed["todos_updated"] = [todo_id_resolved]

    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=events,
        changed=changed,
    )


async def _action_clear(
    *,
    action: str,
    canonical_action: str | None = None,
    return_plan: bool,
    clear_plan_fn: PlanCallable,
    common_kwargs: dict[str, Any],
    if_version: int | None,
) -> dict[str, Any]:
    result = await clear_plan_fn(if_version=if_version, **common_kwargs)
    if result.get("ok"):
        result = dict(result)
        result["message"] = "Closed the current plan." if result.get("removed") else "No active plan was open."
    return _wrap(
        result,
        action=action,
        canonical_action=canonical_action,
        return_plan=return_plan,
        events=["plan_cleared"] if result.get("removed") else None,
        changed={"plan_reset": True} if result.get("removed") else None,
    )
