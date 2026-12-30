"""Todo and clear operations for planning scopes."""

from __future__ import annotations

import copy
from typing import Any
from uuid import uuid4

from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import (
    _build_empty_plan_entry,
    _build_summary,
    _check_version_guard,
    _error,
    _flush_with_concurrency_guard,
    _has_plan_state,
    _is_record,
    _normalize_priority,
    _now_iso,
    _ok,
    _ok_noop,
    _resolve_target_index,
    _structured_planning_error,
    _to_int,
)
from .scope import _clear_scope_entry, _extract_bindings, _load_scope_entry, _merge_context, _write_scope_entry


async def add_todo_item(
    text: str | None = None,
    todo_id: str | None = None,
    done: bool = False,
    priority: str | None = None,
    due_date: str | None = None,
    notes: str | None = None,
    if_version: int | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "add_todo_item"
    todo_text = coerce_optional_text(text) or coerce_optional_text(kwargs.get("title"))
    if not todo_text:
        return _error(operation, "text is required")

    scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        operation,
        _context,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
    )
    if load_error:
        return load_error
    if scope_name is None or scope_key is None:
        return _error(operation, "failed to resolve scope")

    guard_error = _check_version_guard(
        operation,
        if_version,
        plan_entry=scope_entry if _has_plan_state(scope_entry) else None,
        scope=scope_name,
        scope_key=scope_key,
        missing_as_zero=True,
    )
    if guard_error:
        return guard_error

    now = _now_iso()
    if not _has_plan_state(scope_entry):
        context = _merge_context(_context)
        bindings = _extract_bindings(
            context,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            execution_id=execution_id,
        )
        working_entry = _new_empty_plan_entry(now, bindings)
    else:
        working_entry = copy.deepcopy(scope_entry)

    todos = working_entry.get("todos")
    if not isinstance(todos, list):
        todos = []
        working_entry["todos"] = todos

    desired_todo_id = coerce_optional_text(todo_id) or coerce_optional_text(kwargs.get("todo_id"))
    if desired_todo_id and _todo_exists(todos, desired_todo_id):
        return _error(operation, "todo_id already exists", scope=scope_name, scope_key=scope_key)

    todo = _build_todo_payload(
        todo_id=desired_todo_id,
        text=todo_text,
        done=done,
        now=now,
        priority=priority,
        due_date=due_date,
        notes=notes,
    )
    todos.append(todo)

    working_entry["version"] = (_to_int(working_entry.get("version")) or 0) + 1
    working_entry["updated_at"] = now

    _write_scope_entry(config, working_entry)
    context = _merge_context(_context)
    flush_error = await _flush_with_concurrency_guard(
        context,
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
    )
    if flush_error:
        return flush_error
    return _ok(operation, scope_name, scope_key, working_entry)


def _new_empty_plan_entry(now: str, bindings: dict[str, str | None]) -> dict[str, Any]:
    return {
        "plan_id": str(uuid4()),
        "title": "Execution Plan",
        "status": "active",
        "steps": [],
        "todos": [],
        "version": 0,
        "created_at": now,
        "updated_at": now,
        "current_step_index": None,
        "bindings": {
            "user_id": bindings.get("user_id"),
            "session_id": bindings.get("session_id"),
            "ai_instance_id": bindings.get("ai_instance_id"),
            "execution_id": bindings.get("execution_id"),
        },
        "metadata": {},
    }


def _todo_exists(todos: list[dict[str, Any]], todo_id: str) -> bool:
    for item in todos:
        if _is_record(item) and coerce_optional_text(item.get("id")) == todo_id:
            return True
    return False


def _collect_todo_ids(todos: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for item in todos:
        if not _is_record(item):
            continue
        item_id = coerce_optional_text(item.get("id"))
        if item_id:
            ids.append(item_id)
    return ids


def _todo_target_error_code(target_error: str) -> str:
    if target_error == "todo_index out of range":
        return "todo_index_out_of_range"
    if target_error == "todo_id not found":
        return "todo_id_not_found"
    if target_error == "todo_id and todo_index target mismatch":
        return "todo_target_mismatch"
    if target_error in {"todo_id or todo_index is required", "todo target is required"}:
        return "missing_todo_target"
    return "invalid_todo_target"


def _todo_target_error_hint(target_error: str, todos: list[dict[str, Any]]) -> str:
    max_index = len(todos) - 1
    if target_error == "todo_index out of range":
        if max_index >= 0:
            return f"Use a valid todo_index from 0 to {max_index}, or provide todo_id instead."
        return "No todos are available yet. Create or fetch the latest plan state before retrying."
    if target_error == "todo_id not found":
        if max_index >= 0:
            return f"Use a valid todo_id from the latest plan response, or provide todo_index from 0 to {max_index}."
        return "No todos are available yet. Create or fetch the latest plan state before retrying."
    if target_error == "todo_id and todo_index target mismatch":
        return "Provide either todo_id or todo_index for the same todo."
    return "Provide todo_id or todo_index from the latest plan response."


def _todo_target_resolution_error(
    operation: str,
    *,
    target_error: str,
    todos: list[dict[str, Any]],
    scope: str | None,
    scope_key: str | None,
    todo_id: Any = None,
    todo_index: Any = None,
) -> dict[str, Any]:
    requested_target = {
        key: value
        for key, value in {
            "id": coerce_optional_text(todo_id),
            "index": _to_int(todo_index),
        }.items()
        if value is not None
    }
    detail: dict[str, Any] = {
        "item_name": "todo",
        "reason": target_error,
        "requested_target": requested_target,
        "available_ids": _collect_todo_ids(todos),
        "available_count": len(todos),
    }
    if todos:
        detail["valid_range"] = {"min": 0, "max": len(todos) - 1}

    message = target_error
    if target_error == "todo_index out of range" and _to_int(todo_index) is not None:
        message = f"{target_error}: {_to_int(todo_index)}"
    elif target_error == "todo_id not found" and coerce_optional_text(todo_id):
        message = f"{target_error}: {coerce_optional_text(todo_id)}"

    return _structured_planning_error(
        operation,
        code=_todo_target_error_code(target_error),
        message=message,
        detail=detail,
        scope=scope,
        scope_key=scope_key,
        retryable=False,
        error_type="validation_error",
        hint=_todo_target_error_hint(target_error, todos),
    )


def _build_todo_payload(
    *,
    todo_id: str | None,
    text: str,
    done: bool,
    now: str,
    priority: str | None,
    due_date: str | None,
    notes: str | None,
) -> dict[str, Any]:
    todo: dict[str, Any] = {
        "id": todo_id or str(uuid4()),
        "text": text,
        "done": bool(done),
        "created_at": now,
    }
    normalized_priority = _normalize_priority(priority)
    if normalized_priority:
        todo["priority"] = normalized_priority
    if coerce_optional_text(due_date):
        todo["due_date"] = coerce_optional_text(due_date)
    if coerce_optional_text(notes):
        todo["notes"] = coerce_optional_text(notes)
    return todo


async def toggle_todo_item(
    todo_id: str | None = None,
    todo_index: int | None = None,
    done: bool | None = None,
    if_version: int | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "toggle_todo_item"
    scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        operation,
        _context,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
    )
    if load_error:
        return load_error
    if not _has_plan_state(scope_entry):
        return _error(operation, "plan not found for scope", scope=scope_name, scope_key=scope_key)

    guard_error = _check_version_guard(
        operation,
        if_version,
        plan_entry=scope_entry,
        scope=scope_name,
        scope_key=scope_key,
    )
    if guard_error:
        return guard_error

    working_entry = copy.deepcopy(scope_entry)
    todos = working_entry.get("todos")
    if not isinstance(todos, list) or not todos:
        return _error(operation, "todo list is empty", scope=scope_name, scope_key=scope_key)

    requested_todo_id = coerce_optional_text(todo_id)
    requested_todo_index = _to_int(todo_index)
    target_index, target_error = _resolve_target_index(
        todos,
        target_id=requested_todo_id,
        target_index=requested_todo_index,
        item_name="todo",
    )
    if target_error:
        return _todo_target_resolution_error(
            operation,
            target_error=target_error,
            todos=todos,
            scope=scope_name,
            scope_key=scope_key,
            todo_id=requested_todo_id,
            todo_index=requested_todo_index,
        )
    if target_index is None:
        return _error(operation, "todo target resolution failed", scope=scope_name, scope_key=scope_key)

    target_todo = todos[target_index]
    if not _is_record(target_todo):
        return _error(operation, "target todo is invalid", scope=scope_name, scope_key=scope_key)

    current_done = bool(target_todo.get("done"))
    next_done = (not current_done) if done is None else bool(done)
    if next_done == current_done:
        return _ok_noop(
            operation,
            scope_name,
            scope_key,
            scope_entry,
            reason="requested todo state is already applied",
        )
    target_todo["done"] = next_done
    target_todo["updated_at"] = _now_iso()

    working_entry["version"] = (_to_int(working_entry.get("version")) or 0) + 1
    working_entry["updated_at"] = _now_iso()

    _write_scope_entry(config, working_entry)
    context = _merge_context(_context)
    flush_error = await _flush_with_concurrency_guard(
        context,
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
    )
    if flush_error:
        return flush_error
    return _ok(operation, scope_name, scope_key, working_entry)


async def clear_plan(
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    if_version: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "clear_plan"
    scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        operation,
        _context,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
    )
    if load_error:
        return load_error
    if scope_name is None or scope_key is None:
        return _error(operation, "failed to resolve scope")

    guard_error = _check_version_guard(
        operation,
        if_version,
        plan_entry=scope_entry if _has_plan_state(scope_entry) else None,
        scope=scope_name,
        scope_key=scope_key,
        missing_as_zero=True,
    )
    if guard_error:
        return guard_error

    removed = _clear_scope_entry(config)

    context = _merge_context(_context)
    flush_error = await _flush_with_concurrency_guard(
        context,
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
    )
    if flush_error:
        return flush_error

    if _has_plan_state(removed):
        empty_plan = _build_empty_plan_entry()
        return {
            "success": True,
            "ok": True,
            "operation": operation,
            "scope": scope_name,
            "scope_key": scope_key,
            "removed": True,
            "summary": _build_summary(empty_plan),
            "previous_summary": _build_summary(removed),
            "plan": empty_plan,
        }

    return {
        "success": True,
        "ok": True,
        "operation": operation,
        "scope": scope_name,
        "scope_key": scope_key,
        "removed": False,
        "summary": "steps=0 completed_steps=0 todos=0 done_todos=0",
        "plan": _build_empty_plan_entry(),
    }
