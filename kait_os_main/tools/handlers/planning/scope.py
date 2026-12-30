"""Scope resolution, ownership validation, and storage plumbing."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY
from kait_os_main.db_models.planning_scope import PlanningScope
from kait_os_main.tools.tool_context import get_tool_execution_context
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import (
    _build_plan_status_projection,
    _build_summary,
    _classify_planning_exception,
    _error,
    _has_plan_state,
    _is_connection_initializing_error,
    _is_record,
    _is_timeout_error,
    _normalize_id,
    _normalize_scope,
    _now_iso,
    _structured_planning_error,
    _to_int,
)
from .decision_contract import (
    DECISION_MAX_ACTIVE,
    normalize_archived_decisions,
    normalize_decision_entry,
)

_PLANNING_STORE_KEY = "_planning_store"
_PLANNING_STORE_SCHEMA_VERSION = 3
PLANNING_SCOPE_BINDING_CONTRACT_VERSION = 2


def _merge_context(context: dict[str, Any] | None) -> dict[str, Any]:
    base = get_tool_execution_context() or {}
    if not context:
        return dict(base)

    merged = dict(base)
    for key, value in context.items():
        if value is not None:
            merged[key] = value
    return merged


def _extract_bindings(
    context: dict[str, Any],
    *,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
) -> dict[str, str | None]:
    execution_id_value = (
        execution_id
        or context.get("execution_id")
        or context.get("current_execution_id")
        or _extract_execution_id_from_context(context.get("_execution_context"))
        or _extract_execution_id_from_context(context.get("execution_context"))
        or _extract_execution_id_from_run_cache(context.get(RUN_CACHE_KEY))
    )
    return {
        "user_id": _normalize_id(context.get("user_id")),
        "session_id": _normalize_id(session_id or context.get("session_id")),
        "ai_instance_id": _normalize_id(
            ai_instance_id or context.get("ai_instance_id") or context.get("current_ai_id")
        ),
        "execution_id": _normalize_id(execution_id_value),
    }


def _extract_execution_id_from_context(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return _normalize_id(value.get("execution_id"))
    return _normalize_id(getattr(value, "execution_id", None))


def _extract_execution_id_from_run_cache(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    return _normalize_id(value.get("execution_id"))


def _normalize_scope_selector(selector: Any) -> str | None:
    if selector is None:
        return None
    raw = str(selector).strip()
    if not raw:
        return None
    return quote(raw, safe="._-")


# The binding that names a scope is its identity; every other binding column is
# provenance (the latest writer) and must follow the current turn. A session scope
# therefore rejects a different session_id but accepts a new execution_id on every
# turn, exactly as the JSON-level binding validation always has.
_SCOPE_IDENTITY_BINDINGS: dict[str, tuple[str, ...]] = {
    "session": ("session_id",),
    "ai": ("ai_instance_id",),
    "execution": ("execution_id",),
}


def _build_scope_key(scope: str, bindings: dict[str, str | None], selector: Any = None) -> str | None:
    base_key: str | None
    if scope == "user":
        user_id = bindings.get("user_id")
        base_key = f"user:{user_id}" if user_id else None
    elif scope == "session":
        session_id = bindings.get("session_id")
        base_key = f"session:{session_id}" if session_id else None
    elif scope == "ai":
        ai_instance_id = bindings.get("ai_instance_id")
        base_key = f"ai:{ai_instance_id}" if ai_instance_id else None
    elif scope == "execution":
        execution_id = bindings.get("execution_id")
        base_key = f"execution:{execution_id}" if execution_id else None
    else:
        base_key = None
    normalized_selector = _normalize_scope_selector(selector)
    if base_key and normalized_selector:
        return f"{base_key}::{normalized_selector}"
    return base_key


def _parse_uuid(value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _parse_user_uuid(user_id: str | None) -> UUID | None:
    return _parse_uuid(user_id)


async def _resolve_scope_binding_foreign_keys(*, db: Any, bindings: dict[str, str | None]) -> dict[str, UUID | None]:
    from kait_os_main.db_models.chat_session import ChatSession
    from kait_os_main.db_models.cognitive_architecture import AIInstance
    from kait_os_main.db_models.execution_state import ExecutionState

    resolved: dict[str, UUID | None] = {
        "session_id": None,
        "ai_instance_id": None,
        "execution_id": None,
    }

    session_uuid = _parse_uuid(bindings.get("session_id"))
    session_row = await db.get(ChatSession, session_uuid) if session_uuid is not None else None
    binding_user_uuid = _parse_uuid(bindings.get("user_id"))
    if (
        session_row is not None
        and binding_user_uuid is not None
        and getattr(session_row, "user_id", None) == binding_user_uuid
    ):
        resolved["session_id"] = session_uuid
    else:
        session_row = None

    requested_ai_instance_uuid = _parse_uuid(bindings.get("ai_instance_id"))
    if session_row is not None:
        session_ai_instance_uuid = _parse_uuid(str(getattr(session_row, "ai_instance_id", "") or ""))
        if (
            requested_ai_instance_uuid is not None
            and session_ai_instance_uuid is not None
            and requested_ai_instance_uuid != session_ai_instance_uuid
        ):
            raise ValueError(
                "PlanningScope session AI binding mismatch: "
                f"session={session_ai_instance_uuid} incoming={requested_ai_instance_uuid}"
            )
        ai_instance_uuid = session_ai_instance_uuid
    else:
        ai_instance_uuid = requested_ai_instance_uuid
    if ai_instance_uuid is not None and await db.get(AIInstance, ai_instance_uuid) is not None:
        resolved["ai_instance_id"] = ai_instance_uuid

    execution_uuid = _parse_uuid(bindings.get("execution_id"))
    if execution_uuid is not None and await db.get(ExecutionState, execution_uuid) is not None:
        resolved["execution_id"] = execution_uuid

    return resolved


async def _hydrate_scope_record_binding_columns(
    *,
    scope_record: Any,
    db: Any,
    bindings: dict[str, str | None],
    scope_name: str,
) -> None:
    resolved = await _resolve_scope_binding_foreign_keys(db=db, bindings=bindings)
    identity_fields = _SCOPE_IDENTITY_BINDINGS.get(scope_name, ())
    for field_name, field_value in resolved.items():
        if field_value is None:
            continue
        stored_value = getattr(scope_record, field_name, None)
        if stored_value == field_value:
            continue
        if stored_value is not None and field_name in identity_fields:
            raise ValueError(
                f"PlanningScope typed binding mismatch for {field_name}: "
                f"stored={stored_value} incoming={field_value}"
            )
        setattr(scope_record, field_name, field_value)


def _clone_active_scope_entry(plan_data: Any) -> dict[str, Any] | None:
    if not _is_record(plan_data):
        return None

    active_entry = {
        key: clone_json_value(value)
        for key, value in plan_data.items()
        if key != _PLANNING_STORE_KEY
    }
    return active_entry if _has_plan_state(active_entry) else None


def _normalize_archived_plans(raw_archived_plans: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_archived_plans, list):
        return []

    archived_plans: list[dict[str, Any]] = []
    for item in raw_archived_plans:
        if not _is_record(item):
            continue

        archived_plan = _clone_active_scope_entry(item.get("plan"))
        archived_entry: dict[str, Any] = {
            "archive_id": coerce_optional_text(item.get("archive_id")) or str(uuid4()),
            "reason": coerce_optional_text(item.get("reason")) or "superseded",
            "archived_at": coerce_optional_text(item.get("archived_at")) or _now_iso(),
            "summary": coerce_optional_text(item.get("summary"))
            or (_build_summary(archived_plan) if _has_plan_state(archived_plan) else "steps=0 completed_steps=0 todos=0 done_todos=0"),
        }

        plan_id = coerce_optional_text(item.get("plan_id")) or (
            coerce_optional_text(archived_plan.get("plan_id")) if _is_record(archived_plan) else None
        )
        if plan_id:
            archived_entry["plan_id"] = plan_id

        version = _to_int(item.get("version"))
        if version is None and _is_record(archived_plan):
            version = _to_int(archived_plan.get("version"))
        if version is not None:
            archived_entry["version"] = version

        title = coerce_optional_text(item.get("title")) or (
            coerce_optional_text(archived_plan.get("title")) if _is_record(archived_plan) else None
        )
        if title:
            archived_entry["title"] = title

        status = coerce_optional_text(item.get("status")) or (
            coerce_optional_text(archived_plan.get("status")) if _is_record(archived_plan) else None
        )
        if status:
            archived_entry["status"] = status

        if _has_plan_state(archived_plan):
            archived_entry["plan"] = archived_plan

        archived_plans.append(archived_entry)

    return archived_plans


def _clone_goal_entry(raw_goal: Any) -> dict[str, Any] | None:
    if not _is_record(raw_goal):
        return None
    objective = coerce_optional_text(raw_goal.get("objective"))
    if not objective:
        return None
    goal = clone_json_value(raw_goal)
    goal["objective"] = objective
    status = (coerce_optional_text(goal.get("status")) or "active").lower()
    if status in {"done", "completed", "finished"}:
        status = "complete"
    elif status in {"running", "in_progress", "doing"}:
        status = "active"
    elif status in {"limited", "budget_limit", "budget-limit"}:
        status = "budget_limited"
    elif status in {"block", "blocked", "stuck", "waiting"}:
        status = "blocked"
    if status not in {"active", "paused", "blocked", "budget_limited", "complete"}:
        status = "active"
    goal["status"] = status
    return goal


def _normalize_archived_goals(raw_archived_goals: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_archived_goals, list):
        return []

    archived_goals: list[dict[str, Any]] = []
    for item in raw_archived_goals:
        if not _is_record(item):
            continue
        goal = _clone_goal_entry(item.get("goal")) or _clone_goal_entry(item)
        if goal is None:
            continue
        archived_entry: dict[str, Any] = {
            "archive_id": coerce_optional_text(item.get("archive_id")) or str(uuid4()),
            "reason": coerce_optional_text(item.get("reason")) or "superseded",
            "archived_at": coerce_optional_text(item.get("archived_at")) or _now_iso(),
            "summary": coerce_optional_text(item.get("summary")) or f"goal={goal.get('status')} objective={goal.get('objective')}",
            "goal": goal,
        }
        for key in ("goal_id", "status", "objective"):
            value = coerce_optional_text(item.get(key)) or coerce_optional_text(goal.get(key))
            if value:
                archived_entry[key] = value
        archived_goals.append(archived_entry)
    return archived_goals


def _normalize_active_decisions(
    raw_active_decisions: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(raw_active_decisions, list):
        return [], []

    active_decisions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_active_decisions:
        decision = normalize_decision_entry(item)
        if decision is None:
            continue
        decision_id = decision["decision_id"]
        if decision_id in seen_ids:
            continue
        seen_ids.add(decision_id)
        active_decisions.append(decision)

    if len(active_decisions) <= DECISION_MAX_ACTIVE:
        return active_decisions, []

    # The mutation path appends declarations, so stored order is the durable
    # recency fallback when imported legacy entries lack updated_at. Preserve the
    # newest tail as active and quarantine the older prefix into archive form.
    split_at = len(active_decisions) - DECISION_MAX_ACTIVE
    return active_decisions[split_at:], active_decisions[:split_at]


def _normalize_planning_store(raw_store: Any, active_entry: dict[str, Any] | None) -> dict[str, Any]:
    store = clone_json_value(raw_store) if _is_record(raw_store) else {}
    archived_plans = _normalize_archived_plans(store.get("archived_plans"))
    active_goal = _clone_goal_entry(store.get("active_goal"))
    archived_goals = _normalize_archived_goals(store.get("archived_goals"))
    active_decisions, overflow_decisions = _normalize_active_decisions(store.get("active_decisions"))
    raw_archived_decisions = store.get("archived_decisions") if isinstance(store.get("archived_decisions"), list) else []
    overflow_archives = [
        {
            "decision": decision,
            "decision_id": decision.get("decision_id"),
            "reason": "legacy_active_overflow_quarantined",
            "archived_at": decision.get("updated_at") or decision.get("created_at"),
        }
        for decision in overflow_decisions
    ]
    archived_decisions = normalize_archived_decisions([*raw_archived_decisions, *overflow_archives])

    normalized_store: dict[str, Any] = {
        "schema_version": _PLANNING_STORE_SCHEMA_VERSION,
        "active_plan_id": coerce_optional_text(store.get("active_plan_id"))
        or (coerce_optional_text(active_entry.get("plan_id")) if _is_record(active_entry) else None),
        "preserved_plan_count": len(archived_plans),
        "archived_plans": archived_plans,
        "preserved_goal_count": len(archived_goals),
        "archived_goals": archived_goals,
        "active_decision_count": len(active_decisions),
        "active_decisions": active_decisions,
        "preserved_decision_count": len(archived_decisions),
        "archived_decisions": archived_decisions,
    }
    if active_goal is not None:
        normalized_store["active_goal"] = active_goal
        active_goal_id = coerce_optional_text(active_goal.get("goal_id"))
        if active_goal_id:
            normalized_store["active_goal_id"] = active_goal_id

    updated_at = coerce_optional_text(store.get("updated_at")) or (
        coerce_optional_text(active_goal.get("updated_at")) if _is_record(active_goal) else None
    ) or (
        coerce_optional_text(active_decisions[-1].get("updated_at")) if active_decisions else None
    ) or (
        coerce_optional_text(active_entry.get("updated_at")) if _is_record(active_entry) else None
    )
    if updated_at:
        normalized_store["updated_at"] = updated_at

    return normalized_store


def _get_planning_store(scope_record: Any, scope_key: str | None = None) -> dict[str, Any]:
    _ = scope_key
    plan_data = scope_record.plan_data if _is_record(getattr(scope_record, "plan_data", None)) else {}
    active_entry = _clone_active_scope_entry(plan_data)
    raw_store = plan_data.get(_PLANNING_STORE_KEY) if _is_record(plan_data.get(_PLANNING_STORE_KEY)) else None
    return _normalize_planning_store(raw_store, active_entry)


def _build_preserved_plan_snapshot(scope_entry: dict[str, Any], *, reason: str) -> dict[str, Any] | None:
    archived_plan = _clone_active_scope_entry(scope_entry)
    if not _has_plan_state(archived_plan):
        return None

    status_projection = _build_plan_status_projection(archived_plan)
    if _is_record(status_projection) and status_projection.get("status") == "complete":
        archived_plan["status"] = "complete"
        archived_plan.pop("current_step_index", None)

    archived_at = _now_iso()
    snapshot: dict[str, Any] = {
        "archive_id": str(uuid4()),
        "reason": coerce_optional_text(reason) or "superseded",
        "archived_at": archived_at,
        "summary": _build_summary(archived_plan),
        "plan": archived_plan,
    }

    plan_id = coerce_optional_text(archived_plan.get("plan_id"))
    if plan_id:
        snapshot["plan_id"] = plan_id

    version = _to_int(archived_plan.get("version"))
    if version is not None:
        snapshot["version"] = version

    title = coerce_optional_text(archived_plan.get("title"))
    if title:
        snapshot["title"] = title

    status = coerce_optional_text(archived_plan.get("status"))
    if status:
        snapshot["status"] = status

    return snapshot


def _append_preserved_plan_snapshot(
    store: dict[str, Any],
    scope_entry: dict[str, Any] | None,
    *,
    reason: str,
) -> dict[str, Any]:
    snapshot = _build_preserved_plan_snapshot(scope_entry or {}, reason=reason)
    if snapshot is None:
        return store

    archived_plans = store.get("archived_plans") if isinstance(store.get("archived_plans"), list) else []
    archived_plans = clone_json_value(archived_plans)
    archived_plans.append(snapshot)
    store["archived_plans"] = archived_plans
    store["updated_at"] = snapshot["archived_at"]
    return store


def _compose_scope_document(active_entry: dict[str, Any] | None, store: dict[str, Any]) -> dict[str, Any]:
    sanitized_active = _clone_active_scope_entry(active_entry)
    normalized_store = _normalize_planning_store(store, sanitized_active)
    normalized_store["active_plan_id"] = coerce_optional_text(sanitized_active.get("plan_id")) if _is_record(sanitized_active) else None
    normalized_store["preserved_plan_count"] = len(normalized_store.get("archived_plans", []))
    normalized_store["preserved_goal_count"] = len(normalized_store.get("archived_goals", []))
    normalized_store["active_decision_count"] = len(normalized_store.get("active_decisions", []))
    normalized_store["preserved_decision_count"] = len(normalized_store.get("archived_decisions", []))

    document = clone_json_value(sanitized_active) if _has_plan_state(sanitized_active) else {}
    has_goal_state = _is_record(normalized_store.get("active_goal")) or normalized_store["preserved_goal_count"] > 0
    has_decision_state = normalized_store["active_decision_count"] > 0 or normalized_store["preserved_decision_count"] > 0
    if _has_plan_state(sanitized_active) or normalized_store["preserved_plan_count"] > 0 or has_goal_state or has_decision_state:
        document[_PLANNING_STORE_KEY] = normalized_store
    return document


def _mark_planning_store_dirty(scope_record: Any) -> None:
    if scope_record is None or not hasattr(scope_record, "plan_data"):
        return
    if getattr(scope_record, "_sa_instance_state", None) is None:
        setattr(scope_record, "_planning_store_dirty", True)
        return
    try:
        flag_modified(scope_record, "plan_data")
    except Exception:
        setattr(scope_record, "_planning_store_dirty", True)


def _write_scope_entry(
    scope_record: Any,
    scope_entry: dict[str, Any],
    *,
    preserve_previous: bool = False,
    archive_reason: str = "superseded",
) -> None:
    previous_active = _clone_active_scope_entry(getattr(scope_record, "plan_data", None))
    next_active = _clone_active_scope_entry(scope_entry)
    store = _get_planning_store(scope_record)

    if preserve_previous and _has_plan_state(previous_active) and previous_active != next_active:
        store = _append_preserved_plan_snapshot(store, previous_active, reason=archive_reason)

    scope_record.plan_data = _compose_scope_document(next_active, store)
    _mark_planning_store_dirty(scope_record)


def _write_planning_store(scope_record: Any, store: dict[str, Any]) -> None:
    active_entry = _clone_active_scope_entry(getattr(scope_record, "plan_data", None))
    scope_record.plan_data = _compose_scope_document(active_entry, store)
    _mark_planning_store_dirty(scope_record)


def _clear_scope_entry(
    scope_record: Any,
    *,
    preserve_previous: bool = True,
    archive_reason: str = "cleared",
) -> dict[str, Any] | None:
    removed = _clone_active_scope_entry(getattr(scope_record, "plan_data", None))
    store = _get_planning_store(scope_record)

    if preserve_previous and _has_plan_state(removed):
        store = _append_preserved_plan_snapshot(store, removed, reason=archive_reason)

    scope_record.plan_data = _compose_scope_document(None, store)
    _mark_planning_store_dirty(scope_record)
    return removed


def _requires_persistent_planning_scope(operation: str) -> bool:
    return operation not in {"get_plan", "get_goal", "get_decision"}


_LOAD_SCOPE_ENTRY_RETRY_DELAY_SECONDS = 0.2
_LOAD_SCOPE_ENTRY_MAX_ATTEMPTS = 2


async def _get_planning_scope_record_with_retry(
    *,
    db: Any,
    user_uuid: UUID,
    bindings: dict[str, str | None],
    operation: str,
    scope_name: str,
    scope_key: str,
    persistent_scope: bool,
) -> tuple[Any | None, dict[str, Any] | None]:
    last_exc: Exception | None = None
    for attempt in range(1, _LOAD_SCOPE_ENTRY_MAX_ATTEMPTS + 1):
        try:
            result = await db.execute(select(PlanningScope).where(PlanningScope.scope_key == scope_key))
            scope_record = result.scalar_one_or_none()
            if scope_record is None and persistent_scope:
                resolved_fk_bindings = await _resolve_scope_binding_foreign_keys(db=db, bindings=bindings)
                scope_record = PlanningScope(
                    scope_key=scope_key,
                    user_id=user_uuid,
                    session_id=resolved_fk_bindings.get("session_id"),
                    ai_instance_id=resolved_fk_bindings.get("ai_instance_id"),
                    execution_id=resolved_fk_bindings.get("execution_id"),
                    plan_data={},
                )
                db.add(scope_record)
                if isinstance(db, AsyncSession):
                    await db.flush()
                    await db.refresh(scope_record)
            elif scope_record is not None and persistent_scope:
                if isinstance(db, AsyncSession):
                    await db.refresh(scope_record)
                await _hydrate_scope_record_binding_columns(
                    scope_record=scope_record,
                    db=db,
                    bindings=bindings,
                    scope_name=scope_name,
                )
                if isinstance(db, AsyncSession) and hasattr(db, "flush"):
                    await db.flush()
            return scope_record, None
        except Exception as exc:
            last_exc = exc
            is_retryable_bootstrap_error = persistent_scope and attempt < _LOAD_SCOPE_ENTRY_MAX_ATTEMPTS and (
                _is_connection_initializing_error(exc) or _is_timeout_error(exc)
            )
            if is_retryable_bootstrap_error:
                await asyncio.sleep(_LOAD_SCOPE_ENTRY_RETRY_DELAY_SECONDS)
                continue

            classified = _classify_planning_exception(
                exc,
                operation=operation,
                scope=scope_name,
                scope_key=scope_key,
            )
            if classified is not None:
                return None, classified
            raise

    if last_exc is not None:
        classified = _classify_planning_exception(
            last_exc,
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
        )
        if classified is not None:
            return None, classified
        raise last_exc
    return None, None


def _validate_binding(scope_entry: dict[str, Any], bindings: dict[str, str | None], scope: str) -> str | None:
    if not _is_record(scope_entry):
        return None
    stored = scope_entry.get("bindings")
    if not _is_record(stored):
        return None

    stored_user = _normalize_id(stored.get("user_id"))
    if stored_user and stored_user != bindings.get("user_id"):
        return "scope is owned by another user"

    for key in _SCOPE_IDENTITY_BINDINGS.get(scope, ()):
        stored_val = _normalize_id(stored.get(key))
        incoming_val = bindings.get(key)
        if stored_val and incoming_val and stored_val != incoming_val:
            return f"binding mismatch for {key}"
    return None


async def _load_scope_entry(
    operation: str,
    _context: dict[str, Any] | None,
    *,
    scope: str | None,
    session_id: str | None,
    ai_instance_id: str | None,
    execution_id: str | None,
    selector: str | None = None,
) -> tuple[dict[str, Any] | None, Any | None, dict[str, Any] | None, str | None, str | None]:
    context = _merge_context(_context)
    db = context.get("db")
    if db is None:
        return (
            None,
            None,
            _structured_planning_error(
                operation,
                code="plan_storage_unavailable",
                message="database session not available",
                detail="database session missing from planning context",
                retryable=False,
                error_type="storage_error",
            ),
            None,
            None,
        )

    bindings = _extract_bindings(
        context,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
    )
    user_uuid = _parse_user_uuid(bindings.get("user_id"))
    if user_uuid is None:
        return None, None, _error(operation, "valid user_id is required"), None, None

    scope_name = _normalize_scope(scope)
    scope_key = _build_scope_key(scope_name, bindings, selector)
    if scope_key is None:
        required_map = {
            "session": "session_id",
            "ai": "ai_instance_id",
            "execution": "execution_id",
            "user": "user_id",
        }
        hint_map = {
            "session": "Pass session_id explicitly, or call the tool inside a request context where session_id is already bound.",
            "ai": "Pass ai_instance_id explicitly, or use scope='session' if session-local planning is sufficient.",
            "execution": "Pass execution_id explicitly, or call the tool inside an active execution context where execution_id is already bound. If execution-local state is not required, use scope='session' or scope='ai' instead.",
            "user": "Call the tool with an authenticated user context so user_id can be resolved.",
        }
        required_field = required_map.get(scope_name, "scope id")
        if scope_name == "execution":
            message = "execution_id is required for scope=execution. Use scope=session for normal planning."
        else:
            message = f"{required_field} is required for scope={scope_name}"
        error = _structured_planning_error(
            operation,
            code="plan_missing_scope_binding",
            message=message,
            detail=f"unable to resolve {required_field} from the provided arguments or runtime context",
            scope=scope_name,
            retryable=False,
            error_type="validation_error",
            hint=hint_map.get(scope_name),
        )
        return None, None, error, scope_name, None

    persistent_scope = _requires_persistent_planning_scope(operation)
    scope_record, load_error = await _get_planning_scope_record_with_retry(
        db=db,
        user_uuid=user_uuid,
        bindings=bindings,
        operation=operation,
        scope_name=scope_name,
        scope_key=scope_key,
        persistent_scope=persistent_scope,
    )
    if load_error is not None:
        return None, None, load_error, scope_name, scope_key
    if scope_record is None:
        return None, None, None, scope_name, scope_key

    plan_data = scope_record.plan_data if _is_record(getattr(scope_record, "plan_data", None)) else None
    scope_entry = _clone_active_scope_entry(plan_data)

    if _is_record(scope_entry):
        binding_error = _validate_binding(scope_entry, bindings, scope_name)
        if binding_error:
            error = _error(operation, binding_error, scope=scope_name, scope_key=scope_key)
            return None, None, error, scope_name, scope_key

    return scope_entry, scope_record, None, scope_name, scope_key
