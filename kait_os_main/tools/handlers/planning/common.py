"""Shared planning helpers and response builders."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

_ALLOWED_SCOPES = {"user", "session", "ai", "execution"}
_ALLOWED_STEP_STATUS = {"pending", "in_progress", "completed", "failed", "skipped"}
_PRIORITY_VALUES = {"low", "medium", "high"}
_DEFAULT_SESSION_FLUSH_RETRY_AFTER_MS = 150


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_record(value: Any) -> bool:
    return isinstance(value, dict)


def _has_plan_state(value: Any) -> bool:
    return _is_record(value) and bool(value)



def _to_text(value: object) -> str | None:
    """Planning-local text normalization façade."""
    return coerce_optional_text(value)


def _build_empty_plan_entry() -> dict[str, Any]:
    return {
        "plan_id": None,
        "title": None,
        "status": "empty",
        "steps": [],
        "todos": [],
        "version": 0,
        "created_at": None,
        "updated_at": None,
        "current_step_index": None,
        "metadata": {},
    }


def _normalize_step_refs(raw_refs: Any, *, allow_none: bool = False) -> tuple[bool, list[str] | None, str | None]:
    """Normalize lightweight step-linked spec/evidence pointers.

    Refs are string pointers (URL, file path, or path#anchor), not embedded spec bodies.
    """
    if raw_refs is None:
        if allow_none:
            return True, None, None
        return True, [], None
    if isinstance(raw_refs, str):
        text = coerce_optional_text(raw_refs)
        return True, [text] if text else [], None
    if not isinstance(raw_refs, list):
        return False, None, "step refs must be a string or an array of strings"
    refs: list[str] = []
    for item in raw_refs:
        text = coerce_optional_text(item)
        if text:
            refs.append(text)
    return True, refs, None


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_id(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return str(value)
    return coerce_optional_text(value)


def _normalize_scope(scope: str | None) -> str:
    raw = (scope or "session").strip().lower()
    if raw in {"ai_instance", "ai_instance_id"}:
        return "ai"
    if raw in {"execution_id"}:
        return "execution"
    if raw not in _ALLOWED_SCOPES:
        return "session"
    return raw


def _normalize_step_status(value: Any) -> str:
    raw = (str(value).strip().lower() if value is not None else "") or "pending"
    if raw in {"done", "complete"}:
        raw = "completed"
    elif raw in {"doing", "active", "running"}:
        raw = "in_progress"
    elif raw in {"fail", "error", "errored"}:
        raw = "failed"
    elif raw in {"skip", "skipped_due_to_condition", "condition_skipped"}:
        raw = "skipped"
    if raw not in _ALLOWED_STEP_STATUS:
        raw = "pending"
    return raw


def _normalize_priority(value: Any) -> str | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    norm = text.lower()
    return norm if norm in _PRIORITY_VALUES else None


def _strip_step_prefix(line: str) -> str:
    # Supports: 1. step, - step, * step, [ ] step
    return re.sub(r"^\s*(?:\d+[.)]|[-*+]|(?:\[\s?[xX]?\s?\]))\s*", "", line).strip()


def _try_parse_json_array(value: str) -> list[Any] | None:
    """Attempt to parse a string as a JSON array. Returns None on failure."""
    stripped = value.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return None



def _normalize_steps(raw_steps: Any) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []

    if isinstance(raw_steps, str):
        # Try JSON array first (UTCP engine may stringify nested arrays)
        json_parsed = _try_parse_json_array(raw_steps)
        if json_parsed is not None:
            raw_steps = json_parsed
        else:
            lines = [_strip_step_prefix(line) for line in raw_steps.splitlines()]
            lines = [line for line in lines if line]
            for line in lines:
                steps.append({"id": str(uuid4()), "text": line, "status": "pending"})
            return steps

    if not isinstance(raw_steps, list):
        return steps

    for item in raw_steps:
        if isinstance(item, str):
            text = _strip_step_prefix(item)
            if not text:
                continue
            steps.append({"id": str(uuid4()), "text": text, "status": "pending"})
            continue

        if not _is_record(item):
            continue

        text = (
            coerce_optional_text(item.get("text"))
            or coerce_optional_text(item.get("title"))
            or coerce_optional_text(item.get("step"))
            or coerce_optional_text(item.get("description"))
        )
        if not text:
            continue

        step: dict[str, Any] = {
            "id": coerce_optional_text(item.get("id")) or str(uuid4()),
            "text": text,
            "status": _normalize_step_status(item.get("status")),
        }
        notes = coerce_optional_text(item.get("notes"))
        if notes:
            step["notes"] = notes
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            step["metadata"] = clone_json_value(metadata)
        refs_ok, refs_value, _refs_error = _normalize_step_refs(item.get("refs"))
        if refs_ok and refs_value:
            step["refs"] = refs_value
        steps.append(step)

    in_progress_indices = [i for i, step in enumerate(steps) if step.get("status") == "in_progress"]
    if len(in_progress_indices) > 1:
        first = in_progress_indices[0]
        for idx in in_progress_indices[1:]:
            steps[idx]["status"] = "pending"
        steps[first]["status"] = "in_progress"

    return steps


def _normalize_todos(raw_todos: Any) -> list[dict[str, Any]]:
    todos: list[dict[str, Any]] = []
    # Handle JSON-stringified arrays from UTCP engine
    if isinstance(raw_todos, str):
        json_parsed = _try_parse_json_array(raw_todos)
        if json_parsed is not None:
            raw_todos = json_parsed
        else:
            return todos
    if not isinstance(raw_todos, list):
        return todos

    now = _now_iso()
    for item in raw_todos:
        if isinstance(item, str):
            text = coerce_optional_text(item)
            if not text:
                continue
            todos.append({"id": str(uuid4()), "text": text, "done": False, "created_at": now})
            continue

        if not _is_record(item):
            continue

        text = coerce_optional_text(item.get("text")) or coerce_optional_text(item.get("title"))
        if not text:
            continue

        todo: dict[str, Any] = {
            "id": coerce_optional_text(item.get("id")) or str(uuid4()),
            "text": text,
            "done": bool(item.get("done", False)),
            "created_at": coerce_optional_text(item.get("created_at")) or now,
        }
        priority = _normalize_priority(item.get("priority"))
        if priority:
            todo["priority"] = priority
        due_date = coerce_optional_text(item.get("due_date"))
        if due_date:
            todo["due_date"] = due_date
        notes = coerce_optional_text(item.get("notes"))
        if notes:
            todo["notes"] = notes

        todos.append(todo)

    return todos


def _resolve_current_step_index(steps: list[dict[str, Any]], requested: int | None = None) -> int | None:
    if not steps:
        return None

    if isinstance(requested, int) and 0 <= requested < len(steps):
        requested_status = _normalize_step_status(steps[requested].get("status") if _is_record(steps[requested]) else None)
        if requested_status in {"pending", "in_progress"}:
            return requested

    for target_status in ("in_progress", "pending"):
        for idx, step in enumerate(steps):
            if _is_record(step) and _normalize_step_status(step.get("status")) == target_status:
                return idx
    return None


def _build_summary(plan_entry: dict[str, Any]) -> str:
    steps = plan_entry.get("steps", [])
    todos = plan_entry.get("todos", [])
    completed_steps = sum(1 for step in steps if _is_record(step) and step.get("status") == "completed")
    done_todos = sum(1 for todo in todos if _is_record(todo) and todo.get("done") is True)
    return f"steps={len(steps)} completed_steps={completed_steps} todos={len(todos)} done_todos={done_todos}"


def _step_status_count(steps: list[Any], status: str) -> int:
    return sum(1 for step in steps if _is_record(step) and _normalize_step_status(step.get("status")) == status)


def _actionable_step_total(steps: list[Any]) -> int:
    """Count steps that still participate in progress completion math.

    ``skipped`` is a closed non-actionable state: it should remain visible in
    the outline, but it must not keep percent/status/pulse active after all
    real work is done.
    """
    return sum(1 for step in steps if _is_record(step) and _normalize_step_status(step.get("status")) != "skipped")


def _check_version_guard(
    operation: str,
    if_version: Any,
    *,
    plan_entry: dict[str, Any] | None,
    scope: str | None = None,
    scope_key: str | None = None,
    missing_as_zero: bool = False,
) -> dict[str, Any] | None:
    expected_version = _to_int(if_version)
    if expected_version is None:
        return None

    if _is_record(plan_entry):
        current_version = _to_int(plan_entry.get("version")) or 0
    elif missing_as_zero:
        current_version = 0
    else:
        return _error(operation, "plan not found for scope", scope=scope, scope_key=scope_key)

    if current_version == expected_version:
        return None

    payload = _error(
        operation,
        f"version mismatch: expected {expected_version}, current {current_version}",
        scope=scope,
        scope_key=scope_key,
    )
    payload["expected_version"] = expected_version
    payload["current_version"] = current_version
    return payload


def _resolve_target_index(
    items: list[dict[str, Any]],
    *,
    target_id: str | None,
    target_index: int | None,
    item_name: str,
) -> tuple[int | None, str | None]:
    """Resolve id/index targeting while validating conflicts."""
    idx_from_id: int | None = None
    idx_from_index: int | None = None

    if target_id:
        for idx, item in enumerate(items):
            if _is_record(item) and coerce_optional_text(item.get("id")) == coerce_optional_text(target_id):
                idx_from_id = idx
                break
        if idx_from_id is None:
            return None, f"{item_name}_id not found"

    if target_index is not None:
        if target_index < 0 or target_index >= len(items):
            return None, f"{item_name}_index out of range"
        idx_from_index = target_index

    if idx_from_id is not None and idx_from_index is not None:
        if idx_from_id != idx_from_index:
            return None, f"{item_name}_id and {item_name}_index target mismatch"
        return idx_from_id, None
    if idx_from_id is not None:
        return idx_from_id, None
    if idx_from_index is not None:
        return idx_from_index, None
    return None, f"{item_name}_id or {item_name}_index is required"


def _normalize_target_selector(
    *,
    target: Any,
    target_id: Any,
    target_index: Any,
    allow_index: bool,
    item_name: str,
) -> tuple[str | None, int | None, str | None]:
    """Normalize structured target selector with legacy id/index fallback."""
    if target is not None:
        if not _is_record(target):
            return None, None, f"{item_name} target must be an object"

        target_type = (coerce_optional_text(target.get("type")) or "").lower()
        if target_type == "id":
            normalized_id = coerce_optional_text(target.get("id"))
            if not normalized_id:
                return None, None, f"{item_name} target.id is required when target.type=id"
            return normalized_id, None, None

        if target_type == "index":
            if not allow_index:
                return None, None, f"index target disabled by default. use {item_name}_id or allow_index=true"
            normalized_index = _to_int(target.get("index"))
            if normalized_index is None or normalized_index < 0:
                return None, None, f"{item_name} target.index must be a non-negative integer"
            return None, normalized_index, None

        return None, None, f"{item_name} target.type must be one of id/index"

    normalized_id = coerce_optional_text(target_id)
    normalized_index = _to_int(target_index)

    if normalized_id is not None:
        # Legacy callers may inject index=0 by default; id wins to avoid false conflicts.
        return normalized_id, None, None

    if normalized_index is None:
        return None, None, None

    if not allow_index:
        return None, None, f"index target disabled by default. use {item_name}_id or allow_index=true"
    if normalized_index < 0:
        return None, None, f"{item_name}_index out of range"
    return None, normalized_index, None


def _find_next_pending_step_index(steps: list[dict[str, Any]], current_index: int) -> int | None:
    for idx in range(current_index + 1, len(steps)):
        step = steps[idx]
        if _is_record(step) and step.get("status") == "pending":
            return idx
    return None


def _project_preserved_plan_index(planning_store: dict[str, Any]) -> list[dict[str, Any]]:
    archived_plans = planning_store.get("archived_plans") if _is_record(planning_store) else None
    if not isinstance(archived_plans, list):
        return []

    preserved_plans: list[dict[str, Any]] = []
    for item in archived_plans:
        if not _is_record(item):
            continue
        projected: dict[str, Any] = {}
        for key in ("archive_id", "plan_id", "title", "status", "summary", "archived_at", "reason"):
            value = coerce_optional_text(item.get(key))
            if value is not None:
                projected[key] = value
        version = _to_int(item.get("version"))
        if version is not None:
            projected["version"] = version
        if projected:
            preserved_plans.append(projected)
    return preserved_plans


def _project_preserved_plan_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload.get("ok"):
        return payload
    planning_store = payload.get("_planning_store") if _is_record(payload.get("_planning_store")) else {}
    if not planning_store:
        return payload

    projected = dict(payload)
    preserved_plan_count = _to_int(planning_store.get("preserved_plan_count")) or 0
    projected["preserved_plan_count"] = preserved_plan_count
    projected["has_preserved_plans"] = bool(preserved_plan_count)
    active_plan_id = coerce_optional_text(planning_store.get("active_plan_id"))
    if active_plan_id is not None:
        projected["active_plan_id"] = active_plan_id
    planning_store_updated_at = coerce_optional_text(planning_store.get("updated_at"))
    if planning_store_updated_at:
        projected["planning_store_updated_at"] = planning_store_updated_at
    preserved_plans = _project_preserved_plan_index(planning_store)
    if preserved_plans:
        projected["preserved_plans"] = preserved_plans
    return projected


def _project_plan_refs(plan_obj: Any) -> dict[str, Any] | None:
    """Compact mutation receipt refs; never echo step/todo bodies."""
    if not _is_record(plan_obj):
        return None

    refs: dict[str, Any] = {}
    for key in ("plan_id", "version", "current_step_index"):
        value = plan_obj.get(key)
        if value is not None:
            refs[key] = clone_json_value(value)

    steps = plan_obj.get("steps") if isinstance(plan_obj.get("steps"), list) else []
    todos = plan_obj.get("todos") if isinstance(plan_obj.get("todos"), list) else []
    refs["step_count"] = len(steps)
    refs["todo_count"] = len(todos)

    current_idx = _to_int(plan_obj.get("current_step_index"))
    if current_idx is not None and 0 <= current_idx < len(steps):
        current_step = steps[current_idx]
        current_step_id = coerce_optional_text(current_step.get("id")) if _is_record(current_step) else None
        if current_step_id:
            refs["current_step_id"] = current_step_id

    return refs or None


def _project_plan_outline(plan_obj: Any) -> dict[str, Any] | None:
    if not _is_record(plan_obj):
        return None

    outline: dict[str, Any] = {}
    for key in ("plan_id", "title", "status", "version", "current_step_index"):
        value = plan_obj.get(key)
        if value is not None:
            outline[key] = clone_json_value(value)

    steps = plan_obj.get("steps") if isinstance(plan_obj.get("steps"), list) else []
    outline_steps: list[dict[str, Any]] = []
    for idx, item in enumerate(steps):
        if not _is_record(item):
            continue
        text = (
            coerce_optional_text(item.get("text"))
            or coerce_optional_text(item.get("title"))
            or coerce_optional_text(item.get("step"))
            or coerce_optional_text(item.get("description"))
        )
        if not text:
            continue
        projected_step: dict[str, Any] = {
            "id": coerce_optional_text(item.get("id")) or f"step_{idx + 1}",
            "text": text,
            "status": _normalize_step_status(item.get("status")),
        }
        notes = coerce_optional_text(item.get("notes"))
        if notes:
            projected_step["notes"] = notes
        outline_steps.append(projected_step)
    outline["steps"] = outline_steps

    todos = plan_obj.get("todos") if isinstance(plan_obj.get("todos"), list) else []
    outline_todos: list[dict[str, Any]] = []
    for idx, item in enumerate(todos):
        if not _is_record(item):
            continue
        text = coerce_optional_text(item.get("text")) or coerce_optional_text(item.get("title"))
        if not text:
            continue
        projected_todo: dict[str, Any] = {
            "id": coerce_optional_text(item.get("id")) or f"todo_{idx + 1}",
            "text": text,
            "done": bool(item.get("done", False)),
        }
        priority = _normalize_priority(item.get("priority"))
        if priority:
            projected_todo["priority"] = priority
        due_date = coerce_optional_text(item.get("due_date"))
        if due_date:
            projected_todo["due_date"] = due_date
        outline_todos.append(projected_todo)
    outline["todos"] = outline_todos

    return outline


def _build_plan_status_projection(
    plan_obj: Any,
    *,
    scope: str | None = None,
    scope_key: str | None = None,
    action: str | None = None,
    canonical_action: str | None = None,
) -> dict[str, Any] | None:
    """Build the durable frontend read-model for composer-adjacent plan status.

    This projection is intentionally separate from tool-call chrome. Planning storage
    owns the counts/current-step truth; Studio can render this object directly
    without re-inferring status from a transient tool segment body.
    """
    if not _is_record(plan_obj):
        return None

    steps = plan_obj.get("steps") if isinstance(plan_obj.get("steps"), list) else []
    todos = plan_obj.get("todos") if isinstance(plan_obj.get("todos"), list) else []
    completed_steps = _step_status_count(steps, "completed")
    skipped_steps = _step_status_count(steps, "skipped")
    failed_steps = _step_status_count(steps, "failed")
    in_progress_steps = _step_status_count(steps, "in_progress")
    pending_steps = _step_status_count(steps, "pending")
    done_todos = sum(1 for todo in todos if _is_record(todo) and todo.get("done") is True)
    raw_step_total = len(steps)
    step_total = _actionable_step_total(steps)
    todo_total = len(todos)
    total = step_total + todo_total
    completed = completed_steps + done_todos
    has_plan_items = raw_step_total > 0 or todo_total > 0

    if not has_plan_items and (coerce_optional_text(plan_obj.get("status")) or "").lower() == "empty":
        return None
    has_open_actionable_work = in_progress_steps > 0 or pending_steps > 0 or failed_steps > 0 or done_todos < todo_total
    all_items_complete = has_plan_items and not has_open_actionable_work
    percent = 100 if all_items_complete else (round((completed / total) * 100) if total > 0 else 0)

    current_step_index = _resolve_current_step_index(steps, _to_int(plan_obj.get("current_step_index")))

    active_step: dict[str, Any] | None = None
    if current_step_index is not None and 0 <= current_step_index < raw_step_total:
        raw_step = steps[current_step_index]
        if _is_record(raw_step):
            active_step = {
                "id": coerce_optional_text(raw_step.get("id")) or f"step_{current_step_index + 1}",
                "index": current_step_index,
                "text": coerce_optional_text(raw_step.get("text")) or coerce_optional_text(raw_step.get("title")) or coerce_optional_text(raw_step.get("step")) or "",
                "status": _normalize_step_status(raw_step.get("status")),
            }
            refs = raw_step.get("refs") if isinstance(raw_step.get("refs"), list) else []
            if refs:
                active_step["refs"] = clone_json_value(refs)

    if all_items_complete:
        active_step = None
    status = "complete" if all_items_complete else (coerce_optional_text(plan_obj.get("status")) or "active")
    pulse_state = "done" if all_items_complete else "running"
    display_outline = _project_plan_outline(plan_obj)

    if _is_record(display_outline):
        if current_step_index is None:
            display_outline.pop("current_step_index", None)
        else:
            display_outline["current_step_index"] = current_step_index
    if all_items_complete and _is_record(display_outline):
        display_outline["status"] = "complete"
        display_outline.pop("current_step_index", None)

    progress: dict[str, Any] = {
        "completed": completed,
        "total": total,
        "percent": percent,
        "step_done": completed_steps,
        "step_total": step_total,
        "todo_done": done_todos,
        "todo_total": todo_total,
    }
    if skipped_steps:
        progress["step_total_raw"] = raw_step_total
        progress["step_skipped"] = skipped_steps

    projection: dict[str, Any] = {
        "schema": "kait.plan_status_projection.v1",
        "title": coerce_optional_text(plan_obj.get("title")) or "Plan",
        "status": status,
        "progress": progress,
        "current_step_index": current_step_index,
        "active_step": active_step,
        "display_outline": display_outline,
        "summary": _build_summary(plan_obj),
        "updated_at": coerce_optional_text(plan_obj.get("updated_at")) or _now_iso(),
        "pulse": {
            "state": pulse_state,
            "version": _to_int(plan_obj.get("version")) or 0,
        },
    }

    for key in ("plan_id", "version"):
        value = plan_obj.get(key)
        if value is not None:
            projection[key] = clone_json_value(value)
    if scope:
        projection["scope"] = scope
    if scope_key:
        projection["scope_key"] = scope_key
    source = {"action": coerce_optional_text(action), "canonical_action": coerce_optional_text(canonical_action)}
    projection["source"] = {key: value for key, value in source.items() if value}
    return {key: value for key, value in projection.items() if value is not None}


_PUBLIC_PLAN_DEFAULT_OMIT_FIELDS = frozenset({"success", "operation", "scope", "scope_key"})
_PUBLIC_PLAN_OUTLINE_DUPLICATE_FIELDS = frozenset({"title", "status", "version", "current_step_index"})


def _project_plan_public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Project planning results into the compact public result surface.

    Raw planning helpers still carry storage/handler facts such as ``operation``
    and resolved scope keys. The model-facing tool result should expose one
    owner for each fact: ``ok`` for success state, ``action`` for the requested
    action, ``refs.version``/``plan.version``/``plan_outline.version`` for plan
    versions, and an explicit ``reason`` when a requested plan body is absent.
    """
    if not isinstance(payload, dict):
        return payload

    projected = dict(payload)
    if projected.get("ok") is False or projected.get("success") is False:
        error_details = dict(projected.get("error_details")) if _is_record(projected.get("error_details")) else {}
        for key in ("scope", "scope_key"):
            value = projected.get(key)
            if value is not None:
                error_details.setdefault(key, value)
        if error_details:
            projected["error_details"] = error_details
    for key in _PUBLIC_PLAN_DEFAULT_OMIT_FIELDS:
        projected.pop(key, None)

    if _is_record(projected.get("plan_outline")):
        for key in _PUBLIC_PLAN_OUTLINE_DUPLICATE_FIELDS:
            projected.pop(key, None)
    else:
        # Top-level version is a legacy echo from the raw plan row. Version is
        # still available under plan/plan_outline for reads and refs for writes.
        projected.pop("version", None)

    if projected.get("found") is False and projected.get("plan_included") is False and "plan" not in projected:
        projected.pop("plan_outline", None)
        is_goal_result = coerce_optional_text(projected.get("goal_action")) or coerce_optional_text(projected.get("goal_status"))
        if not is_goal_result and not coerce_optional_text(projected.get("reason")):
            projected["reason"] = "no_plan_found"

    return {key: value for key, value in projected.items() if not key.startswith("_") and value is not None}


def _project_summary_view(
    payload: dict[str, Any],
    *,
    view: str | None,
    return_plan: bool,
) -> dict[str, Any]:
    resolved_view = (coerce_optional_text(view) or "full").lower()
    if not isinstance(payload, dict) or not payload.get("ok"):
        return payload

    projected = dict(payload)

    if not return_plan:
        plan_data = projected.get("plan") if _is_record(projected.get("plan")) else {}
        existing_outline = projected.get("plan_outline") if _is_record(projected.get("plan_outline")) else None
        plan_outline = _project_plan_outline(plan_data) if plan_data else existing_outline
        if plan_outline is not None:
            projected["plan_outline"] = plan_outline
        projected.pop("plan", None)
        projected["plan_included"] = False
        return _project_plan_public_payload(projected)

    if resolved_view != "summary":
        # Keep internal _planning_store through the dispatcher wrap so preserved
        # backlog metadata can be projected once by _with_action_metadata.
        return payload

    plan_data = projected.get("plan") if _is_record(projected.get("plan")) else {}
    if plan_data:
        title = coerce_optional_text(plan_data.get("title"))
        if title is not None:
            projected["title"] = title
        status = coerce_optional_text(plan_data.get("status"))
        if status is not None:
            projected["status"] = status
        version_value = _to_int(plan_data.get("version"))
        if version_value is not None:
            projected["version"] = version_value
        current_step_index = _to_int(plan_data.get("current_step_index"))
        if current_step_index is not None:
            projected["current_step_index"] = current_step_index
        else:
            projected.pop("current_step_index", None)

    planning_store = projected.get("_planning_store") if _is_record(projected.get("_planning_store")) else {}
    if planning_store:
        active_plan_id = coerce_optional_text(planning_store.get("active_plan_id"))
        if active_plan_id is not None:
            projected["active_plan_id"] = active_plan_id
        else:
            projected.pop("active_plan_id", None)
        projected["preserved_plan_count"] = _to_int(planning_store.get("preserved_plan_count")) or 0
        projected["has_preserved_plans"] = bool(projected["preserved_plan_count"])
        planning_store_updated_at = coerce_optional_text(planning_store.get("updated_at"))
        if planning_store_updated_at:
            projected["planning_store_updated_at"] = planning_store_updated_at

    existing_outline = projected.get("plan_outline") if _is_record(projected.get("plan_outline")) else None
    plan_outline = _project_plan_outline(plan_data) if plan_data else existing_outline
    if plan_outline is not None:
        projected["plan_outline"] = plan_outline
    projected.pop("plan", None)
    projected["plan_included"] = False
    return _project_plan_public_payload(projected)


def _with_action_metadata(
    payload: dict[str, Any],
    *,
    action: str,
    canonical_action: str | None = None,
    events: list[str] | None = None,
    changed: dict[str, Any] | None = None,
    return_plan: bool = True,
) -> dict[str, Any]:
    result = dict(payload or {})
    plan_obj = result.get("plan")
    if _is_record(plan_obj):
        result["summary"] = _build_summary(plan_obj)
        version_value = _to_int(plan_obj.get("version"))
        if version_value is not None:
            result["version"] = version_value
        status_projection = _build_plan_status_projection(
            plan_obj,
            scope=coerce_optional_text(result.get("scope")),
            scope_key=coerce_optional_text(result.get("scope_key")),
            action=action,
            canonical_action=canonical_action,
        )
        if status_projection is not None:
            result["plan_status_projection"] = status_projection
            if status_projection.get("status") == "complete":
                public_plan = clone_json_value(plan_obj)
                public_plan["status"] = "complete"
                public_plan.pop("current_step_index", None)
                result["plan"] = public_plan
                plan_obj = public_plan
    result = _project_preserved_plan_metadata(result)
    result["operation"] = action
    result["action"] = action
    resolved_canonical_action = coerce_optional_text(canonical_action)
    if resolved_canonical_action and resolved_canonical_action != action:
        result["canonical_action"] = resolved_canonical_action
    if events:
        result["events"] = events
    elif events is not None:
        result.pop("events", None)
    if changed:
        result["changed"] = changed
    elif changed is not None:
        result.pop("changed", None)
    if not return_plan:
        is_get_response = (resolved_canonical_action or action) == "get"
        if is_get_response:
            existing_outline = result.get("plan_outline") if _is_record(result.get("plan_outline")) else None
            # The current plan object is the canonical projection owner. An earlier
            # summary-view outline may still carry the persisted lifecycle label
            # (for example status='active') even after item completion derives the
            # public plan/status projection as complete. Prefer the reconciled plan
            # object so one response cannot expose contradictory status facts.
            plan_outline = _project_plan_outline(plan_obj) or existing_outline
            if plan_outline is not None:
                result["plan_outline"] = plan_outline
        else:
            plan_refs = _project_plan_refs(plan_obj)
            if plan_refs is not None:
                result["refs"] = plan_refs
            result.pop("plan_outline", None)
        result.pop("plan", None)
        result["plan_included"] = False
    else:
        result["plan_included"] = "plan" in result
    if (resolved_canonical_action or action) == "get" and result.get("found") is False:
        if not return_plan:
            result.pop("plan", None)
            result.pop("plan_outline", None)
            result["plan_included"] = False
        elif "plan" in result:
            result["plan_included"] = True
    if action == "goal" and "plan" not in result:
        result.pop("plan_included", None)
    if result.get("events") == []:
        result.pop("events", None)
    if result.get("changed") == {}:
        result.pop("changed", None)
    # Strip internal/raw fields from final model-facing response.
    return _project_plan_public_payload(result)


def _strip_internal_fields(plan_dict: dict[str, Any]) -> dict[str, Any]:
    """Remove underscore-prefixed internal fields from plan response payload."""
    return {key: value for key, value in plan_dict.items() if not key.startswith("_")}


def _ok(operation: str, scope: str, scope_key: str, plan_entry: dict[str, Any], found: bool = True) -> dict[str, Any]:
    # Strip bindings and internal underscore-prefixed fields from response payload
    response_plan = _strip_internal_fields(plan_entry)
    response_plan.pop("bindings", None)
    return {
        "success": True,
        "ok": True,
        "found": found,
        "operation": operation,
        "scope": scope,
        "scope_key": scope_key,
        "summary": _build_summary(plan_entry),
        "plan": response_plan,
    }


def _ok_noop(
    operation: str,
    scope: str,
    scope_key: str,
    plan_entry: dict[str, Any],
    *,
    reason: str = "no changes applied",
) -> dict[str, Any]:
    payload = _ok(operation, scope, scope_key, plan_entry, found=True)
    payload["noop"] = True
    payload["message"] = reason
    return payload


def _error(operation: str, message: str, *, scope: str | None = None, scope_key: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": False,
        "ok": False,
        "operation": operation,
        "error": message,
        "error_message": message,
    }
    if scope:
        payload["scope"] = scope
    if scope_key:
        payload["scope_key"] = scope_key
    if message == "plan not found for scope":
        payload.update(
            {
                "error_code": "plan_not_found_for_scope",
                "error_type": "not_found",
                "retryable": False,
                "hint": (
                    "No plan exists in the resolved scope. Call plan(action='get', plan_key=...) "
                    "in the intended session to inspect that scope, or create it with action='set' before updating."
                ),
            }
        )
    return payload


def _iter_exception_chain(exc: Exception) -> list[Exception]:
    queue: list[Exception | None] = [exc]
    visited: set[int] = set()
    chain: list[Exception] = []

    while queue:
        candidate = queue.pop(0)
        if candidate is None:
            continue

        marker = id(candidate)
        if marker in visited:
            continue
        visited.add(marker)
        chain.append(candidate)

        nested = getattr(candidate, "orig", None)
        cause = getattr(candidate, "__cause__", None)
        context = getattr(candidate, "__context__", None)
        if isinstance(nested, Exception):
            queue.append(nested)
        if isinstance(cause, Exception):
            queue.append(cause)
        if isinstance(context, Exception):
            queue.append(context)

    return chain


def _exception_message(exc: Exception | None) -> str | None:
    if exc is None:
        return None
    for candidate in _iter_exception_chain(exc):
        text = str(candidate).strip()
        if text:
            return text
    return exc.__class__.__name__


def _exception_message_contains(exc: Exception, markers: tuple[str, ...]) -> bool:
    lowered_markers = tuple(marker.lower() for marker in markers if marker)
    if not lowered_markers:
        return False

    for candidate in _iter_exception_chain(exc):
        message = str(candidate).strip().lower()
        if not message:
            continue
        if any(marker in message for marker in lowered_markers):
            return True
    return False


def _is_session_flushing_error(exc: Exception) -> bool:
    return _exception_message_contains(exc, ("session is already flushing", "already flushing"))


def _is_connection_initializing_error(exc: Exception) -> bool:
    return _exception_message_contains(
        exc,
        (
            "concurrent operations are not permitted",
            "provisioning a new connection",
            "connection provisioning",
            "another operation is in progress",
        ),
    )


def _is_timeout_error(exc: Exception) -> bool:
    for candidate in _iter_exception_chain(exc):
        if isinstance(candidate, TimeoutError):
            return True
        if candidate.__class__.__name__.lower().endswith("timeouterror"):
            return True
    return _exception_message_contains(exc, ("timed out", "timeout"))


def _is_write_conflict_error(exc: Exception) -> bool:
    return _exception_message_contains(
        exc,
        (
            "database is locked",
            "deadlock detected",
            "could not serialize access",
            "write conflict",
            "could not obtain lock",
            "lock timeout",
        ),
    )


def _is_storage_unavailable_error(exc: Exception) -> bool:
    if _exception_message_contains(
        exc,
        (
            "could not connect to server",
            "connection refused",
            "server closed the connection unexpectedly",
            "connection reset by peer",
            "connection not open",
            "connection is closed",
            "database is unavailable",
            "too many connections",
        ),
    ):
        return True

    for candidate in _iter_exception_chain(exc):
        class_name = candidate.__class__.__name__.lower()
        module_name = candidate.__class__.__module__.lower()
        if class_name.endswith("operationalerror") or class_name.endswith("interfaceerror"):
            return True
        if "sqlalchemy" in module_name and class_name.endswith("disconnectionerror"):
            return True
    return False


def _is_missing_relation_error(exc: Exception, *relation_names: str) -> bool:
    relation_markers = tuple(name.lower() for name in relation_names if name)
    for candidate in _iter_exception_chain(exc):
        class_name = candidate.__class__.__name__.lower()
        if "undefinedtable" not in class_name and "noreferencedtable" not in class_name:
            continue
        message = str(candidate).lower()
        if not relation_markers:
            return True
        if any(marker in message for marker in relation_markers):
            return True
    return _exception_message_contains(exc, relation_markers)


def _structured_planning_error(
    operation: str,
    *,
    code: str,
    message: str,
    detail: Any = None,
    exc: Exception | None = None,
    scope: str | None = None,
    scope_key: str | None = None,
    retryable: bool | None = None,
    retry_after_ms: int | None = None,
    error_type: str | None = None,
    hint: str | None = None,
) -> dict[str, Any]:
    payload = _error(operation, message, scope=scope, scope_key=scope_key)
    payload["error_code"] = code

    details: dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if scope:
        details["scope"] = scope
    if scope_key:
        details["scope_key"] = scope_key
    if detail is not None:
        payload["error_detail"] = detail
        if isinstance(detail, dict):
            details.update(detail)
        else:
            details["detail"] = detail
    exception_message = _exception_message(exc)
    if exception_message:
        details["exception_message"] = exception_message
    if exc is not None:
        details["exception_type"] = exc.__class__.__name__
    if retryable is not None:
        payload["retryable"] = bool(retryable)
    if retry_after_ms is not None:
        payload["retry_after_ms"] = max(int(retry_after_ms), 0)
        details["retry_after_ms"] = payload["retry_after_ms"]
    if error_type:
        payload["error_type"] = error_type
    if hint:
        payload["hint"] = hint
    payload["error_details"] = details
    return payload


def _concurrency_error(
    operation: str,
    *,
    scope: str | None = None,
    scope_key: str | None = None,
    message: str = "Another write is in progress.",
    code: str = "SESSION_FLUSHING",
    retry_after_ms: int = _DEFAULT_SESSION_FLUSH_RETRY_AFTER_MS,
) -> dict[str, Any]:
    return _structured_planning_error(
        operation,
        code=code,
        message=message,
        scope=scope,
        scope_key=scope_key,
        retryable=True,
        retry_after_ms=retry_after_ms,
        error_type="concurrency_error",
    )


def _classify_planning_exception(
    exc: Exception,
    *,
    operation: str,
    scope: str | None = None,
    scope_key: str | None = None,
    retry_after_ms: int = _DEFAULT_SESSION_FLUSH_RETRY_AFTER_MS,
) -> dict[str, Any] | None:
    if _is_session_flushing_error(exc):
        return _concurrency_error(
            operation,
            scope=scope,
            scope_key=scope_key,
            retry_after_ms=retry_after_ms,
        )

    if _is_connection_initializing_error(exc):
        return _structured_planning_error(
            operation,
            code="plan_connection_initializing",
            message="Failed to persist plan mutation.",
            detail="database session provisioning in progress",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=True,
            retry_after_ms=retry_after_ms,
            error_type="storage_initializing",
            hint="Retry serially after connection initialization completes.",
        )

    if _is_timeout_error(exc):
        return _structured_planning_error(
            operation,
            code="plan_storage_timeout",
            message="Planning request timed out while accessing storage; prior write outcome may be ambiguous.",
            detail="plan storage operation timed out; prior mutation outcome may be ambiguous",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=True,
            retry_after_ms=retry_after_ms,
            error_type="storage_timeout",
            hint="Retry serially. If the prior write may have succeeded, call plan(action='get') to confirm current state before retrying again.",
        )

    if _is_write_conflict_error(exc):
        return _structured_planning_error(
            operation,
            code="plan_write_conflict",
            message="Failed to persist plan mutation.",
            detail="plan storage write conflict detected",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=True,
            retry_after_ms=retry_after_ms,
            error_type="concurrency_error",
            hint="Retry serially after the conflicting write completes.",
        )

    if is_failed_transaction_error(exc):
        return _structured_planning_error(
            operation,
            code="plan_storage_unavailable",
            message="Failed to persist plan mutation.",
            detail="database transaction is in failed state",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=False,
            error_type="storage_error",
            hint="Reset the database session before retrying the plan mutation.",
        )

    if _is_missing_relation_error(exc, "planning_scopes"):
        return _structured_planning_error(
            operation,
            code="plan_storage_schema_outdated",
            message="Planning storage schema is missing required tables.",
            detail="missing relation: planning_scopes",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=False,
            error_type="schema_error",
            hint="Run startup database schema bootstrap or `alembic upgrade head`, then retry the planning request.",
        )

    if _is_storage_unavailable_error(exc):
        return _structured_planning_error(
            operation,
            code="plan_storage_unavailable",
            message="Failed to persist plan mutation.",
            detail="plan storage backend unavailable",
            exc=exc,
            scope=scope,
            scope_key=scope_key,
            retryable=True,
            retry_after_ms=retry_after_ms,
            error_type="storage_error",
            hint="Retry after the plan storage backend becomes available.",
        )

    return None


async def _flush_with_concurrency_guard(
    context: dict[str, Any],
    *,
    operation: str,
    scope: str | None = None,
    scope_key: str | None = None,
    retry_after_ms: int = _DEFAULT_SESSION_FLUSH_RETRY_AFTER_MS,
) -> dict[str, Any] | None:
    db = context.get("db") if isinstance(context, dict) else None
    flush = getattr(db, "flush", None)
    if not callable(flush):
        return _structured_planning_error(
            operation,
            code="plan_storage_unavailable",
            message="database session not available",
            detail="database session missing flush() for plan persistence",
            scope=scope,
            scope_key=scope_key,
            retryable=False,
            error_type="storage_error",
        )

    try:
        await flush()
        return None
    except Exception as exc:
        classified = _classify_planning_exception(
            exc,
            operation=operation,
            scope=scope,
            scope_key=scope_key,
            retry_after_ms=retry_after_ms,
        )
        if classified is not None:
            return classified
        raise
