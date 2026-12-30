"""Plan and step operations."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import (
    _build_empty_plan_entry,
    _build_summary,
    _check_version_guard,
    _error,
    _flush_with_concurrency_guard,
    _has_plan_state,
    _is_record,
    _normalize_target_selector,
    _normalize_step_refs,
    _normalize_step_status,
    _normalize_steps,
    _normalize_todos,
    _now_iso,
    _ok,
    _ok_noop,
    _resolve_current_step_index,
    _resolve_target_index,
    _structured_planning_error,
    _to_int,
    _try_parse_json_array,
)
from .scope import (
    _extract_bindings,
    _get_planning_store,
    _load_scope_entry,
    _merge_context,
    _parse_uuid,
    _write_scope_entry,
)


async def _sibling_session_plan_keys(
    _context: dict[str, Any] | None,
    *,
    scope_name: str,
    scope_key: str,
    session_id: str | None,
    ai_instance_id: str | None,
) -> list[str]:
    """List sibling plans stored under a ``plan_key`` selector for this session.

    A plan created with ``plan_key`` lives at ``session:<id>::<plan_key>``. A later
    call without that selector resolves the bare ``session:<id>`` scope and sees no
    plan, while the finality guard reads the whole session namespace and does show
    the active plan. Disclose the sibling keys so the caller can name one instead of
    being told an active plan does not exist.
    """
    if scope_name != "session":
        return []
    context = _merge_context(_context)
    db = context.get("db")
    if db is None:
        return []
    bindings = _extract_bindings(
        context, session_id=session_id, ai_instance_id=ai_instance_id
    )
    user_uuid = _parse_uuid(bindings.get("user_id"))
    if user_uuid is None:
        return []

    from sqlalchemy import select

    from kait_os_main.db_models.planning_scope import PlanningScope

    # The session identity is already encoded in scope_key. Do not also require the
    # typed session_id column: it is populated by FK resolution and stays NULL when
    # the session row is absent, which would hide real siblings.
    prefix = f"{scope_key}::"
    stmt = (
        select(PlanningScope.scope_key)
        .where(
            PlanningScope.user_id == user_uuid,
            PlanningScope.scope_key.like(f"{prefix}%"),
        )
        .order_by(PlanningScope.updated_at.desc())
        .limit(6)
    )
    keys = list((await db.execute(stmt)).scalars().all())
    return [key[len(prefix):] for key in keys if isinstance(key, str) and key.startswith(prefix)]


def _build_plan_entry(
    existing: dict[str, Any] | None,
    *,
    title: str | None,
    steps: list[dict[str, Any]],
    todos: list[dict[str, Any]],
    metadata: dict[str, Any] | None,
    metadata_mode: str | None,
    bindings: dict[str, str | None],
    current_step_index: int | None,
    replace: bool,
) -> dict[str, Any]:
    now = _now_iso()
    base = existing if _is_record(existing) else {}

    if replace:
        merged_steps = steps
        merged_todos = todos
    else:
        prev_steps = base.get("steps") if isinstance(base.get("steps"), list) else []
        prev_todos = base.get("todos") if isinstance(base.get("todos"), list) else []
        merged_steps = [*prev_steps, *steps]
        merged_todos = [*prev_todos, *todos]

    if replace and not todos and _is_record(existing):
        merged_todos = []

    plan_meta = {}
    if _is_record(base.get("metadata")):
        plan_meta = clone_json_value(base["metadata"])

    incoming_metadata = metadata if _is_record(metadata) else None
    resolved_metadata_mode = (coerce_optional_text(metadata_mode) or "merge").lower()
    if incoming_metadata is not None:
        if resolved_metadata_mode == "replace":
            plan_meta = clone_json_value(incoming_metadata)
        else:
            for key, value in incoming_metadata.items():
                if value is None:
                    continue
                if isinstance(value, str) and not value.strip():
                    continue
                plan_meta[key] = clone_json_value(value)

    return {
        "plan_id": coerce_optional_text(base.get("plan_id")) or str(uuid4()),
        "title": title or coerce_optional_text(base.get("title")) or "Execution Plan",
        "status": coerce_optional_text(base.get("status")) or "active",
        "steps": merged_steps,
        "todos": merged_todos,
        "version": (_to_int(base.get("version")) or 0) + 1,
        "created_at": coerce_optional_text(base.get("created_at")) or now,
        "updated_at": now,
        "current_step_index": _resolve_current_step_index(merged_steps, current_step_index),
        "bindings": {
            "user_id": bindings.get("user_id"),
            "session_id": bindings.get("session_id"),
            "ai_instance_id": bindings.get("ai_instance_id"),
            "execution_id": bindings.get("execution_id"),
        },
        "metadata": plan_meta,
    }


def _semantic_step(step: Any) -> dict[str, Any] | None:
    if not _is_record(step):
        return None

    text = coerce_optional_text(step.get("text"))
    if not text:
        return None

    normalized: dict[str, Any] = {
        "text": text,
        "status": _normalize_step_status(step.get("status")),
    }
    notes = coerce_optional_text(step.get("notes"))
    if notes:
        normalized["notes"] = notes
    metadata = step.get("metadata")
    if isinstance(metadata, dict):
        normalized["metadata"] = clone_json_value(metadata)
    return normalized


def _semantic_todo(todo: Any) -> dict[str, Any] | None:
    if not _is_record(todo):
        return None

    text = coerce_optional_text(todo.get("text"))
    if not text:
        return None

    normalized: dict[str, Any] = {
        "text": text,
        "done": bool(todo.get("done", False)),
    }
    from .common import _normalize_priority

    priority = _normalize_priority(todo.get("priority"))
    if priority:
        normalized["priority"] = priority
    due_date = coerce_optional_text(todo.get("due_date"))
    if due_date:
        normalized["due_date"] = due_date
    notes = coerce_optional_text(todo.get("notes"))
    if notes:
        normalized["notes"] = notes
    return normalized


def _semantic_plan_state(plan_entry: dict[str, Any]) -> dict[str, Any]:
    steps = [normalized for item in plan_entry.get("steps", []) if (normalized := _semantic_step(item)) is not None]
    todos = [normalized for item in plan_entry.get("todos", []) if (normalized := _semantic_todo(item)) is not None]
    return {
        "title": coerce_optional_text(plan_entry.get("title")) or "Execution Plan",
        "status": coerce_optional_text(plan_entry.get("status")) or "active",
        "steps": steps,
        "todos": todos,
        "metadata": clone_json_value(plan_entry.get("metadata")) if isinstance(plan_entry.get("metadata"), dict) else {},
        "current_step_index": _resolve_current_step_index(steps, _to_int(plan_entry.get("current_step_index"))),
    }


def _plans_are_semantically_equal(existing: dict[str, Any], candidate: dict[str, Any]) -> bool:
    return _semantic_plan_state(existing) == _semantic_plan_state(candidate)



def _coerce_step_metadata(raw: Any, *, allow_none: bool) -> tuple[bool, dict[str, Any] | None, str | None]:
    if raw is None:
        if allow_none:
            return True, None, None
        return False, None, "step metadata must be an object"
    if not isinstance(raw, dict):
        return False, None, "step metadata must be an object"
    return True, clone_json_value(raw), None


def _coerce_step_update_payload(step_update: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    has_text = "text" in step_update
    has_notes = "notes" in step_update
    has_status = "status" in step_update
    has_metadata = "metadata" in step_update
    has_refs = "refs" in step_update
    if not (has_text or has_notes or has_status or has_metadata or has_refs):
        return None, "step update must include at least one of text/status/notes/metadata/refs"

    payload: dict[str, Any] = {}
    blank_text_requested = False
    if has_text:
        next_text = coerce_optional_text(step_update.get("text"))
        if not next_text:
            blank_text_requested = True
        else:
            payload["text"] = next_text
    if has_notes:
        payload["notes"] = coerce_optional_text(step_update.get("notes"))
    if has_status:
        raw_status = coerce_optional_text(step_update.get("status"))
        if raw_status:
            payload["status"] = _normalize_step_status(raw_status)
    if has_metadata:
        ok, metadata_value, metadata_error = _coerce_step_metadata(step_update.get("metadata"), allow_none=True)
        if not ok:
            return None, metadata_error
        payload["metadata"] = metadata_value
    if has_refs:
        refs_ok, refs_value, refs_error = _normalize_step_refs(step_update.get("refs"), allow_none=True)
        if not refs_ok:
            return None, refs_error
        payload["refs"] = refs_value
    if blank_text_requested and not any(key in payload for key in ("status", "notes", "metadata", "refs")):
        return None, "text must be non-empty"
    if not payload:
        return None, "step update must include at least one of text/status/notes/metadata/refs"
    return payload, None


def _apply_step_payload(
    *,
    steps: list[dict[str, Any]],
    target_index: int,
    payload: dict[str, Any],
) -> bool:
    target_step = steps[target_index]
    if not _is_record(target_step):
        return False

    changed = False
    if "text" in payload:
        next_text = payload["text"]
        current_text = coerce_optional_text(target_step.get("text"))
        if current_text != next_text:
            target_step["text"] = next_text
            changed = True
    if "notes" in payload:
        next_notes = payload["notes"]
        current_notes = coerce_optional_text(target_step.get("notes"))
        if current_notes != next_notes:
            if next_notes:
                target_step["notes"] = next_notes
            else:
                target_step.pop("notes", None)
            changed = True
    if "metadata" in payload:
        next_metadata = payload["metadata"]
        current_metadata = target_step.get("metadata") if _is_record(target_step.get("metadata")) else None
        if current_metadata != next_metadata:
            if isinstance(next_metadata, dict):
                target_step["metadata"] = clone_json_value(next_metadata)
            else:
                target_step.pop("metadata", None)
            changed = True
    if "refs" in payload:
        next_refs = payload["refs"]
        current_refs = target_step.get("refs") if isinstance(target_step.get("refs"), list) else []
        if current_refs != next_refs:
            if isinstance(next_refs, list) and next_refs:
                target_step["refs"] = clone_json_value(next_refs)
            else:
                target_step.pop("refs", None)
            changed = True
    if "status" in payload:
        normalized_status = payload["status"]
        current_status = _normalize_step_status(target_step.get("status"))
        has_other_in_progress = normalized_status == "in_progress" and _has_other_in_progress_steps(steps, target_index)
        if current_status != normalized_status or has_other_in_progress:
            target_step["status"] = normalized_status
            if normalized_status == "in_progress":
                _clear_other_in_progress_steps(steps, target_index)
            changed = True

    return changed


def _resolve_step_target(
    *,
    steps: list[dict[str, Any]],
    target: Any,
    step_id: Any,
    step_index: Any,
    allow_index: bool,
) -> tuple[int | None, str | None]:
    normalized_id, normalized_index, target_error = _normalize_target_selector(
        target=target,
        target_id=step_id,
        target_index=step_index,
        allow_index=allow_index,
        item_name="step",
    )
    if target_error:
        return None, target_error
    if normalized_id is None and normalized_index is None:
        return None, "step target is required"
    return _resolve_target_index(
        steps,
        target_id=normalized_id,
        target_index=normalized_index,
        item_name="step",
    )


def _coerce_todo_update_payload(todo_update: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    editable_keys = {"done", "text", "priority", "due_date", "notes"}
    provided = editable_keys.intersection(todo_update.keys())
    if not provided:
        return None, "todo update must include at least one editable field"

    payload: dict[str, Any] = {}
    if "done" in todo_update:
        payload["done"] = bool(todo_update.get("done"))
    if "text" in todo_update:
        next_text = coerce_optional_text(todo_update.get("text"))
        if not next_text:
            return None, "todo text must be non-empty"
        payload["text"] = next_text
    if "priority" in todo_update:
        from .common import _normalize_priority

        raw_priority = todo_update.get("priority")
        if raw_priority is None:
            payload["priority"] = None
        else:
            normalized_priority = _normalize_priority(raw_priority)
            if normalized_priority is None:
                return None, "priority must be one of low/medium/high"
            payload["priority"] = normalized_priority
    if "due_date" in todo_update:
        payload["due_date"] = coerce_optional_text(todo_update.get("due_date"))
    if "notes" in todo_update:
        payload["notes"] = coerce_optional_text(todo_update.get("notes"))
    return payload, None


def _coerce_patch_object(raw_patch: Any, *, item_name: str, index: int) -> tuple[dict[str, Any] | None, str | None]:
    if raw_patch is None:
        return None, None
    if _is_record(raw_patch):
        return clone_json_value(raw_patch), None
    if isinstance(raw_patch, str):
        text = raw_patch.strip()
        if not text:
            return None, f"{item_name}[{index}]: patch must be an object"
        try:
            loaded = json.loads(text)
        except ValueError:
            return None, f"{item_name}[{index}]: patch must be an object"
        if _is_record(loaded):
            return loaded, None
    return None, f"{item_name}[{index}]: patch must be an object"


def _sanitize_patch_text_noise(payload_input: dict[str, Any]) -> dict[str, Any]:
    sanitized = clone_json_value(payload_input)
    if "text" in sanitized and coerce_optional_text(sanitized.get("text")) is None:
        sanitized.pop("text", None)
    return sanitized


def _apply_todo_payload(*, todos: list[dict[str, Any]], target_index: int, payload: dict[str, Any]) -> bool:
    target_todo = todos[target_index]
    if not _is_record(target_todo):
        return False

    changed = False
    if "done" in payload:
        current_done = bool(target_todo.get("done"))
        next_done = bool(payload["done"])
        if current_done != next_done:
            target_todo["done"] = next_done
            changed = True
    if "text" in payload:
        current_text = coerce_optional_text(target_todo.get("text"))
        next_text = payload["text"]
        if current_text != next_text:
            target_todo["text"] = next_text
            changed = True
    if "priority" in payload:
        current_priority = coerce_optional_text(target_todo.get("priority"))
        next_priority = payload["priority"]
        if current_priority != next_priority:
            if next_priority:
                target_todo["priority"] = next_priority
            else:
                target_todo.pop("priority", None)
            changed = True
    if "due_date" in payload:
        current_due_date = coerce_optional_text(target_todo.get("due_date"))
        next_due_date = payload["due_date"]
        if current_due_date != next_due_date:
            if next_due_date:
                target_todo["due_date"] = next_due_date
            else:
                target_todo.pop("due_date", None)
            changed = True
    if "notes" in payload:
        current_notes = coerce_optional_text(target_todo.get("notes"))
        next_notes = payload["notes"]
        if current_notes != next_notes:
            if next_notes:
                target_todo["notes"] = next_notes
            else:
                target_todo.pop("notes", None)
            changed = True
    if changed:
        target_todo["updated_at"] = _now_iso()
    return changed


def _resolve_todo_target(
    *,
    todos: list[dict[str, Any]],
    target: Any,
    todo_id: Any,
    todo_index: Any,
    allow_index: bool,
) -> tuple[int | None, str | None]:
    normalized_id, normalized_index, target_error = _normalize_target_selector(
        target=target,
        target_id=todo_id,
        target_index=todo_index,
        allow_index=allow_index,
        item_name="todo",
    )
    if target_error:
        return None, target_error
    if normalized_id is None and normalized_index is None:
        return None, "todo target is required"
    return _resolve_target_index(
        todos,
        target_id=normalized_id,
        target_index=normalized_index,
        item_name="todo",
    )


def _extract_requested_target(
    *,
    target: Any,
    target_id: Any,
    target_index: Any,
) -> tuple[Any, Any]:
    if _is_record(target):
        target_type = (coerce_optional_text(target.get("type")) or "").lower()
        if target_type == "id" and target.get("id") is not None:
            return target.get("id"), None
        if target_type == "index" and target.get("index") is not None:
            return None, target.get("index")
    return target_id, target_index


def _collect_targetable_ids(items: list[dict[str, Any]]) -> list[str]:
    targetable_ids: list[str] = []
    for item in items:
        if not _is_record(item):
            continue
        item_id = coerce_optional_text(item.get("id"))
        if item_id:
            targetable_ids.append(item_id)
    return targetable_ids


def _format_target_resolution_error(
    *,
    item_name: str,
    target_error: str,
    target_id: Any,
    target_index: Any,
) -> str:
    normalized_target_id = coerce_optional_text(target_id)
    normalized_target_index = _to_int(target_index)
    if target_error == f"{item_name}_id not found" and normalized_target_id:
        return f"{target_error}: {normalized_target_id}"
    if target_error == f"{item_name}_index out of range" and normalized_target_index is not None:
        return f"{target_error}: {normalized_target_index}"
    return target_error


def _build_target_resolution_hint(
    *,
    item_name: str,
    target_error: str,
    items: list[dict[str, Any]],
) -> str | None:
    max_index = len(items) - 1
    if target_error == f"{item_name}_index out of range":
        if max_index >= 0:
            return f"Use a valid {item_name}_index from 0 to {max_index}, or provide {item_name}_id instead."
        return f"No {item_name}s are available yet. Create or fetch the latest plan state before retrying."
    if target_error == f"{item_name}_id not found":
        if max_index >= 0:
            return f"Use a valid {item_name}_id from the latest plan response, or provide {item_name}_index from 0 to {max_index}."
        return f"No {item_name}s are available yet. Create or fetch the latest plan state before retrying."
    if target_error in {f"{item_name}_id or {item_name}_index is required", f"{item_name} target is required"}:
        return f"Provide {item_name}_id or {item_name}_index."
    if target_error == f"{item_name}_id and {item_name}_index target mismatch":
        return f"Provide either {item_name}_id or {item_name}_index for the same {item_name}."
    if item_name == "step":
        return "Use a step_id returned by the latest plan response or refresh with action=get before retrying."
    return None


def _build_target_resolution_code(*, item_name: str, target_error: str) -> str:
    if target_error == f"{item_name}_index out of range":
        return f"{item_name}_index_out_of_range"
    if target_error == f"{item_name}_id not found":
        return f"{item_name}_id_not_found"
    if target_error == f"{item_name}_id and {item_name}_index target mismatch":
        return f"{item_name}_target_mismatch"
    if target_error in {f"{item_name}_id or {item_name}_index is required", f"{item_name} target is required"}:
        return f"missing_{item_name}_target"
    return f"invalid_{item_name}_target"


def _target_resolution_error(
    operation: str,
    *,
    item_name: str,
    target_error: str,
    items: list[dict[str, Any]],
    scope: str | None,
    scope_key: str | None,
    target_id: Any = None,
    target_index: Any = None,
    update_index: int | None = None,
) -> dict[str, Any]:
    prefix = f"{item_name}_updates[{update_index}]: " if update_index is not None else ""
    detail = {
        "item_name": item_name,
        "reason": target_error,
        "requested_target": {
            key: value
            for key, value in {
                "id": coerce_optional_text(target_id),
                "index": _to_int(target_index),
            }.items()
            if value is not None
        },
        "available_ids": _collect_targetable_ids(items),
        "available_count": len(items),
    }
    if items:
        detail["valid_range"] = {"min": 0, "max": len(items) - 1}
    if update_index is not None:
        detail["update_index"] = update_index
    payload = _structured_planning_error(
        operation,
        code=_build_target_resolution_code(item_name=item_name, target_error=target_error),
        message=f"{prefix}{_format_target_resolution_error(item_name=item_name, target_error=target_error, target_id=target_id, target_index=target_index)}",
        detail=detail,
        scope=scope,
        scope_key=scope_key,
        retryable=False,
        error_type="validation_error",
        hint=_build_target_resolution_hint(item_name=item_name, target_error=target_error, items=items),
    )
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    flattened_details = dict(error.get("details") or {})
    flattened_details.update(detail)
    if isinstance(error, dict):
        error["details"] = flattened_details
    return payload


def _step_update_validation_error(
    operation: str,
    *,
    code: str,
    message: str,
    scope: str | None,
    scope_key: str | None,
    detail: Any = None,
    hint: str | None = None,
) -> dict[str, Any]:
    return _structured_planning_error(
        operation,
        code=code,
        message=message,
        detail=detail,
        scope=scope,
        scope_key=scope_key,
        retryable=False,
        error_type="validation_error",
        hint=hint,
    )


async def set_plan(
    steps: list[Any] | str | None = None,
    plan: list[Any] | str | None = None,
    plan_text: str | None = None,
    title: str | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    replace: bool = True,
    current_step_index: int | None = None,
    todos: list[Any] | None = None,
    metadata: dict[str, Any] | None = None,
    metadata_mode: str | None = None,
    if_version: int | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "set_plan"
    raw_steps = steps if steps is not None else plan
    if raw_steps is None:
        raw_steps = kwargs.get("items")

    normalized_steps = _normalize_steps(raw_steps)
    # `steps` is the canonical step input owner. The former plan_text public
    # surface is intentionally not merged here; direct legacy callers must pass
    # text-line plans through `steps` instead of preserving a second owner.
    normalized_todos = _normalize_todos(todos or [])
    if not normalized_steps and not normalized_todos and replace:
        return _error(operation, "steps or todos is required")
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
    if config is None or scope_name is None or scope_key is None:
        return _error(operation, "failed to initialize planning scope")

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

    context = _merge_context(_context)
    bindings = _extract_bindings(
        context,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
    )
    plan_entry = _build_plan_entry(
        scope_entry if _has_plan_state(scope_entry) else None,
        title=title,
        steps=normalized_steps,
        todos=normalized_todos,
        metadata=metadata,
        metadata_mode=metadata_mode,
        bindings=bindings,
        current_step_index=current_step_index,
        replace=replace,
    )
    if replace and _has_plan_state(scope_entry) and _plans_are_semantically_equal(scope_entry, plan_entry):
        return _ok_noop(
            operation,
            scope_name,
            scope_key,
            scope_entry,
            reason="requested plan state is already applied",
        )

    _write_scope_entry(
        config,
        plan_entry,
        preserve_previous=replace,
        archive_reason="replaced",
    )
    flush_error = await _flush_with_concurrency_guard(
        context,
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
    )
    if flush_error:
        return flush_error
    result = _ok(operation, scope_name, scope_key, plan_entry)
    if not replace:
        result["_append_receipt"] = {
            "appended_step_ids": [step["id"] for step in normalized_steps],
            "appended_todo_ids": [todo["id"] for todo in normalized_todos],
        }
    return result


async def get_plan(
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "get_plan"
    scope_entry, _, load_error, scope_name, scope_key = await _load_scope_entry(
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

    planning_store = _get_planning_store(_, scope_key) if _ is not None else {}

    if _has_plan_state(scope_entry):
        visible_plan = clone_json_value(scope_entry)
        result = _ok(operation, scope_name, scope_key, visible_plan, found=True)
        if planning_store.get("preserved_plan_count"):
            result["_planning_store"] = planning_store
        return result

    empty_plan = _build_empty_plan_entry()
    result = {
        "success": True,
        "ok": True,
        "found": False,
        "operation": operation,
        "scope": scope_name,
        "scope_key": scope_key,
        "summary": _build_summary(empty_plan),
        "plan": empty_plan,
    }
    if planning_store.get("preserved_plan_count"):
        result["_planning_store"] = planning_store
    sibling_keys = await _sibling_session_plan_keys(
        _context,
        scope_name=scope_name,
        scope_key=scope_key,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
    )
    if sibling_keys:
        # An active plan exists here, just under a plan_key selector. Saying only
        # found=False contradicts the finality guard and invites a duplicate plan.
        result["sibling_plan_keys"] = sibling_keys
        result["hint"] = (
            "This session has plans stored under plan_key selectors: "
            + ", ".join(sibling_keys)
            + ". Call plan(action='get', plan_key=<one of these>) to inspect it "
            "instead of creating a new plan."
        )
    return result


async def update_plan_step(
    step_id: str | None = None,
    step_index: int | None = None,
    text: str | None = None,
    status: str | None = None,
    notes: str | None = None,
    refs: list[str] | str | None = None,
    step_metadata: dict[str, Any] | None = None,
    current_step_index: int | None = None,
    if_version: int | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    operation = "update_plan_step"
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

    steps = scope_entry.get("steps")
    if not isinstance(steps, list) or not steps:
        return _error(operation, "plan has no steps", scope=scope_name, scope_key=scope_key)

    requested_step_id, requested_step_index = _extract_requested_target(
        target=None,
        target_id=step_id,
        target_index=step_index,
    )
    target_index, target_error = _resolve_target_index(
        steps,
        target_id=coerce_optional_text(requested_step_id),
        target_index=_to_int(requested_step_index),
        item_name="step",
    )
    if target_error:
        return _target_resolution_error(
            operation,
            item_name="step",
            target_error=target_error,
            items=steps,
            scope=scope_name,
            scope_key=scope_key,
            target_id=requested_step_id,
            target_index=requested_step_index,
        )
    if target_index is None:
        return _error(operation, "step target resolution failed", scope=scope_name, scope_key=scope_key)

    target_step = steps[target_index]
    if not _is_record(target_step):
        return _error(operation, "target step is invalid", scope=scope_name, scope_key=scope_key)

    text_provided = text is not None
    status_provided = status is not None
    notes_provided = notes is not None
    refs_provided = refs is not None
    metadata_provided = step_metadata is not None
    if not (text_provided or status_provided or notes_provided or refs_provided or metadata_provided):
        return _step_update_validation_error(
            operation,
            code="missing_step_update_fields",
            message="No valid step update content was provided.",
            scope=scope_name,
            scope_key=scope_key,
            detail={"required_any_of": ["text", "status", "notes", "step_metadata", "refs"]},
            hint="Provide at least one of: text, status, notes, step_metadata, or refs.",
        )

    payload: dict[str, Any] = {}
    if text_provided:
        payload["text"] = text
    if status_provided:
        payload["status"] = status
    if notes_provided:
        payload["notes"] = notes
    if refs_provided:
        payload["refs"] = refs
    if metadata_provided:
        payload["metadata"] = step_metadata

    normalized_payload, payload_error = _coerce_step_update_payload(payload)
    if payload_error:
        error_map = {
            "text must be non-empty": (
                "invalid_step_text",
                "Step text must be non-empty.",
                "Provide a non-empty text value, or update status/notes instead.",
            ),
            "step metadata must be an object": (
                "invalid_step_metadata",
                "step_metadata must be an object.",
                "Provide step_metadata as an object, or omit it.",
            ),
        }
        error_code, error_message, hint = error_map.get(
            payload_error,
            (
                "invalid_step_update_payload",
                payload_error,
                "Provide at least one valid step patch field: text, status, notes, step_metadata, or refs.",
            ),
        )
        return _step_update_validation_error(
            operation,
            code=error_code,
            message=error_message,
            scope=scope_name,
            scope_key=scope_key,
            detail={"reason": payload_error, "allowed_fields": ["text", "status", "notes", "step_metadata", "refs"]},
            hint=hint,
        )
    if not isinstance(normalized_payload, dict):
        return _error(operation, "step update normalization failed", scope=scope_name, scope_key=scope_key)

    requested_current_idx = _to_int(current_step_index)
    if requested_current_idx is not None and (requested_current_idx < 0 or requested_current_idx >= len(steps)):
        return _structured_planning_error(
            operation,
            code="current_step_index_out_of_range",
            message=f"current_step_index {requested_current_idx} is out of range",
            detail={
                "requested_current_step_index": requested_current_idx,
                "valid_range": {"min": 0, "max": len(steps) - 1},
            },
            scope=scope_name,
            scope_key=scope_key,
            retryable=False,
            error_type="validation_error",
            hint=f"Use a valid current_step_index from 0 to {len(steps) - 1}.",
        )

    updated = _apply_step_payload(
        steps=steps,
        target_index=target_index,
        payload=normalized_payload,
    )

    if not updated:
        return _ok_noop(
            operation,
            scope_name,
            scope_key,
            scope_entry,
            reason="requested step state is already applied",
        )

    _touch_scope_entry(scope_entry, steps, requested_current_index=requested_current_idx)
    _write_scope_entry(config, scope_entry)
    context = _merge_context(_context)
    flush_error = await _flush_with_concurrency_guard(
        context,
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
    )
    if flush_error:
        return flush_error
    return _ok(operation, scope_name, scope_key, scope_entry)


async def batch_update_plan(
    step_updates: list[dict[str, Any]] | None = None,
    todo_updates: list[dict[str, Any]] | None = None,
    current_step_index: int | None = None,
    allow_index: bool = False,
    if_version: int | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    _ = kwargs
    operation = "batch_update_plan"
    # Handle JSON-stringified arrays from UTCP engine
    if isinstance(step_updates, str):
        step_updates = _try_parse_json_array(step_updates) or step_updates
    if isinstance(todo_updates, str):
        todo_updates = _try_parse_json_array(todo_updates) or todo_updates
    raw_step_updates = step_updates if isinstance(step_updates, list) else []
    raw_todo_updates = todo_updates if isinstance(todo_updates, list) else []
    if not raw_step_updates and not raw_todo_updates:
        return _error(operation, "step_updates or todo_updates is required")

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

    working_entry = clone_json_value(scope_entry)
    steps = working_entry.get("steps")
    todos = working_entry.get("todos")
    if not isinstance(steps, list):
        steps = []
        working_entry["steps"] = steps
    if not isinstance(todos, list):
        todos = []
        working_entry["todos"] = todos

    changed = False

    for index, raw_update in enumerate(raw_step_updates):
        if not _is_record(raw_update):
            return _error(
                operation,
                f"step_updates[{index}] must be an object",
                scope=scope_name,
                scope_key=scope_key,
            )

        requested_step_id, requested_step_index = _extract_requested_target(
            target=raw_update.get("target"),
            target_id=raw_update.get("step_id") or raw_update.get("id"),
            target_index=raw_update.get("step_index"),
        )
        target_index, target_error = _resolve_step_target(
            steps=steps,
            target=raw_update.get("target"),
            step_id=raw_update.get("step_id") or raw_update.get("id"),
            step_index=raw_update.get("step_index"),
            allow_index=allow_index,
        )
        if target_error:
            return _target_resolution_error(
                operation,
                item_name="step",
                target_error=target_error,
                items=steps,
                scope=scope_name,
                scope_key=scope_key,
                target_id=requested_step_id,
                target_index=requested_step_index,
                update_index=index,
            )
        if target_index is None:
            return _error(
                operation,
                f"step_updates[{index}]: step target resolution failed",
                scope=scope_name,
                scope_key=scope_key,
            )

        patch_payload, patch_error = _coerce_patch_object(raw_update.get("patch"), item_name="step_updates", index=index)
        if patch_error:
            return _error(
                operation,
                patch_error,
                scope=scope_name,
                scope_key=scope_key,
            )

        payload_input = patch_payload if _is_record(patch_payload) else raw_update
        payload_input = _sanitize_patch_text_noise(payload_input)
        payload, payload_error = _coerce_step_update_payload(payload_input)
        if payload_error:
            return _step_update_validation_error(
                operation,
                code="invalid_step_update_payload",
                message=f"step_updates[{index}]: {payload_error}",
                scope=scope_name,
                scope_key=scope_key,
                detail={"update_index": index, "reason": payload_error, "allowed_fields": ["text", "status", "notes", "metadata", "refs"]},
                hint="Each step update must include a valid patch with at least one of: text, status, notes, metadata, or refs.",
            )
        if not isinstance(payload, dict):
            return _error(
                operation,
                f"step_updates[{index}]: payload normalization failed",
                scope=scope_name,
                scope_key=scope_key,
            )
        if _apply_step_payload(
            steps=steps,
            target_index=target_index,
            payload=payload,
        ):
            changed = True

    for index, raw_update in enumerate(raw_todo_updates):
        if not _is_record(raw_update):
            return _error(
                operation,
                f"todo_updates[{index}] must be an object",
                scope=scope_name,
                scope_key=scope_key,
            )

        requested_todo_id, requested_todo_index = _extract_requested_target(
            target=raw_update.get("target"),
            target_id=raw_update.get("todo_id") or raw_update.get("id"),
            target_index=raw_update.get("todo_index"),
        )
        target_index, target_error = _resolve_todo_target(
            todos=todos,
            target=raw_update.get("target"),
            todo_id=raw_update.get("todo_id") or raw_update.get("id"),
            todo_index=raw_update.get("todo_index"),
            allow_index=allow_index,
        )
        if target_error:
            return _target_resolution_error(
                operation,
                item_name="todo",
                target_error=target_error,
                items=todos,
                scope=scope_name,
                scope_key=scope_key,
                target_id=requested_todo_id,
                target_index=requested_todo_index,
                update_index=index,
            )
        if target_index is None:
            return _error(
                operation,
                f"todo_updates[{index}]: todo target resolution failed",
                scope=scope_name,
                scope_key=scope_key,
            )

        patch_payload, patch_error = _coerce_patch_object(raw_update.get("patch"), item_name="todo_updates", index=index)
        if patch_error:
            return _error(
                operation,
                patch_error,
                scope=scope_name,
                scope_key=scope_key,
            )

        payload_input = patch_payload if _is_record(patch_payload) else raw_update
        payload_input = _sanitize_patch_text_noise(payload_input)
        payload, payload_error = _coerce_todo_update_payload(payload_input)
        if payload_error:
            return _structured_planning_error(
                operation,
                code="invalid_todo_update_payload",
                message=f"todo_updates[{index}]: {payload_error}",
                detail={"update_index": index, "reason": payload_error, "allowed_fields": ["done", "text", "priority", "due_date", "notes"]},
                scope=scope_name,
                scope_key=scope_key,
                retryable=False,
                error_type="validation_error",
                hint="Each todo update must include a valid patch with at least one of: done, text, priority, due_date, or notes.",
            )
        if not isinstance(payload, dict):
            return _error(
                operation,
                f"todo_updates[{index}]: payload normalization failed",
                scope=scope_name,
                scope_key=scope_key,
            )
        if _apply_todo_payload(
            todos=todos,
            target_index=target_index,
            payload=payload,
        ):
            changed = True

    if not changed:
        return _ok_noop(
            operation,
            scope_name,
            scope_key,
            scope_entry,
            reason="requested batch updates are already applied",
        )

    requested_current_idx = _to_int(current_step_index)
    if requested_current_idx is not None:
        if requested_current_idx < 0 or requested_current_idx >= len(steps):
            return _structured_planning_error(
                operation,
                code="current_step_index_out_of_range",
                message=f"current_step_index {requested_current_idx} is out of range",
                detail={
                    "requested_current_step_index": requested_current_idx,
                    "valid_range": {"min": 0, "max": len(steps) - 1},
                },
                scope=scope_name,
                scope_key=scope_key,
                retryable=False,
                error_type="validation_error",
                hint=f"Use a valid current_step_index from 0 to {len(steps) - 1}.",
            )
        working_entry["current_step_index"] = requested_current_idx
    else:
        working_entry["current_step_index"] = _resolve_current_step_index(steps)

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


def _clear_other_in_progress_steps(steps: list[dict[str, Any]], target_index: int) -> None:
    for idx, step in enumerate(steps):
        if idx != target_index and _is_record(step) and step.get("status") == "in_progress":
            step["status"] = "pending"


def _has_other_in_progress_steps(steps: list[dict[str, Any]], target_index: int) -> bool:
    for idx, step in enumerate(steps):
        if idx == target_index:
            continue
        if _is_record(step) and step.get("status") == "in_progress":
            return True
    return False


def _touch_scope_entry(
    scope_entry: dict[str, Any],
    steps: list[dict[str, Any]] | None = None,
    *,
    requested_current_index: int | None = None,
) -> None:
    if steps is not None:
        if requested_current_index is not None and 0 <= requested_current_index < len(steps):
            scope_entry["current_step_index"] = requested_current_index
        else:
            scope_entry["current_step_index"] = _resolve_current_step_index(steps)
    scope_entry["version"] = (_to_int(scope_entry.get("version")) or 0) + 1
    scope_entry["updated_at"] = _now_iso()
