"""Goal state/control operations for planning scopes.

Phase 1 intentionally stores and mutates goal state only. It does not wake the
runtime, schedule continuation, or decide turn finality. Those are Layer 2
GoalFinalizationGate / RuntimeWakeFact responsibilities.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select

from kait_os_main.db_models.planning_scope import PlanningScope

from kait_os_main.services.execution.goal_automatic_work_admission import (
    cancel_goal_bound_automatic_work,
)

from kait_os_main.core.runtime.goal_harness import (
    GOAL_HARNESS_METADATA_KEY,
    goal_closure_policy_from_goal,
    goal_contract_from_goal,
    normalize_goal_contract,
    normalize_goal_metadata,
)
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import (
    _error,
    _flush_with_concurrency_guard,
    _is_record,
    _normalize_step_refs,
    _now_iso,
    _structured_planning_error,
    _to_int,
)
from .scope import _get_planning_store, _load_scope_entry, _merge_context, _write_planning_store

GOAL_STATUS_VALUES = ("active", "paused", "blocked", "budget_limited", "complete")
GOAL_CONTROL_ACTIONS = ("get", "set", "pause", "resume", "defer", "block", "complete", "budget_limited", "clear")
# Scheduling disposition recorded beside the durable goal status. The status stays
# ``active``; only the continuation wake gate reads this separate field.
GOAL_DISPOSITION_VALUES = (
    "waiting_for_owner",
    "waiting_for_evidence",
    "paused",
    "runnable",
)


_GOAL_ALLOWED_TRANSITIONS = {
    "active": frozenset({"pause", "defer", "block", "complete", "budget_limited", "clear"}),
    "paused": frozenset({"resume", "block", "complete", "budget_limited", "clear"}),
    "blocked": frozenset({"resume", "clear"}),
    "budget_limited": frozenset({"resume", "clear"}),
    "complete": frozenset({"clear"}),
}

_GOAL_ACTION_ALIASES = {
    "status": "get",
    "show": "get",
    "create": "set",
    "replace": "set",
    "declare": "set",
    "done": "complete",
    "finish": "complete",
    "finished": "complete",
    "unpause": "resume",
    "continue": "resume",
    "blocked": "block",
    "stuck": "block",
    "waiting": "block",
    "limit": "budget_limited",
    "budget_limit": "budget_limited",
    "budget-limited": "budget_limited",
    "unset": "clear",
    "remove": "clear",
    "delete": "clear",
}


def normalize_goal_control_action(value: Any) -> str:
    requested = (coerce_optional_text(value) or "get").lower()
    return _GOAL_ACTION_ALIASES.get(requested, requested)


def normalize_goal_status(value: Any, *, default: str = "active") -> str:
    raw = (coerce_optional_text(value) or default).lower()
    if raw in {"done", "completed", "finished", "finish"}:
        raw = "complete"
    if raw in {"running", "in_progress", "doing"}:
        raw = "active"
    if raw in {"limited", "budget-limit", "budget_limit"}:
        raw = "budget_limited"
    if raw in {"block", "blocked", "stuck", "waiting"}:
        raw = "blocked"
    return raw if raw in GOAL_STATUS_VALUES else default


def _to_non_negative_int(value: Any, *, field_name: str) -> tuple[int | None, dict[str, Any] | None]:
    if value is None:
        return None, None
    parsed = _to_int(value)
    if parsed is None or parsed < 0:
        return None, _structured_planning_error(
            "goal",
            code=f"invalid_{field_name}",
            message=f"{field_name} must be a non-negative integer.",
            detail={field_name: value},
            retryable=False,
            error_type="validation_error",
        )
    return parsed, None


def _to_non_negative_float(value: Any, *, field_name: str) -> tuple[float | None, dict[str, Any] | None]:
    if value is None:
        return None, None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = -1.0
    if parsed < 0:
        return None, _structured_planning_error(
            "goal",
            code=f"invalid_{field_name}",
            message=f"{field_name} must be a non-negative number.",
            detail={field_name: value},
            retryable=False,
            error_type="validation_error",
        )
    return parsed, None


def _goal_objective(value: Any) -> str | None:
    return coerce_optional_text(value)


def _normalize_goal_refs(value: Any) -> list[str]:
    ok, refs, _error_message = _normalize_step_refs(value)
    if not ok or not refs:
        return []
    return refs


def _normalize_text_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := coerce_optional_text(item))]


def _goal_harness(goal: dict[str, Any]) -> dict[str, Any]:
    metadata = goal.get("metadata") if _is_record(goal.get("metadata")) else {}
    harness = metadata.get(GOAL_HARNESS_METADATA_KEY) if _is_record(metadata.get(GOAL_HARNESS_METADATA_KEY)) else {}
    return clone_json_value(harness)


def _with_goal_harness(goal: dict[str, Any], harness: dict[str, Any]) -> dict[str, Any]:
    mutated = clone_json_value(goal)
    metadata = clone_json_value(mutated.get("metadata")) if _is_record(mutated.get("metadata")) else {}
    metadata[GOAL_HARNESS_METADATA_KEY] = harness
    mutated["metadata"] = normalize_goal_metadata(metadata)
    return mutated


def _current_goal_execution_id(
    context: dict[str, Any] | None,
    *,
    explicit_execution_id: str | None = None,
) -> str | None:
    return coerce_optional_text(_merge_context(context).get("execution_id")) or coerce_optional_text(explicit_execution_id)


def _goal_contract_from_inputs(*, objective: str, goal_metadata: dict[str, Any] | None, acceptance: list[str] | None) -> dict[str, Any]:
    metadata = goal_metadata if _is_record(goal_metadata) else {}
    harness = metadata.get(GOAL_HARNESS_METADATA_KEY) if _is_record(metadata.get(GOAL_HARNESS_METADATA_KEY)) else {}
    policy = harness.get("closure_policy") if _is_record(harness.get("closure_policy")) else {}
    fallback = policy.get("completion_criteria") if isinstance(policy.get("completion_criteria"), list) else []
    resolved_acceptance = acceptance or fallback
    return normalize_goal_contract(
        harness.get("contract"),
        objective=objective,
        acceptance=resolved_acceptance,
        origin="explicit_set" if resolved_acceptance else "objective_implicit",
    )


def _normalize_terminal_criteria(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not _is_record(item):
            continue
        normalized.append(
            {
                "criterion_id": coerce_optional_text(item.get("criterion_id")),
                "status": (coerce_optional_text(item.get("status")) or "").lower(),
                "summary": coerce_optional_text(item.get("summary")),
                "refs": _normalize_goal_refs(item.get("refs")),
            }
        )
    return normalized


def _validate_goal_closure(goal: dict[str, Any], closure: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    contract = goal_contract_from_goal(goal)
    criteria_contract = contract.get("criteria") if isinstance(contract.get("criteria"), list) else []
    required_ids = [item.get("criterion_id") for item in criteria_contract if _is_record(item) and coerce_optional_text(item.get("criterion_id"))]
    if not _is_record(closure):
        return None, _structured_planning_error(
            "complete_goal",
            code="goal_closure_evidence_required",
            message="goal complete requires structured closure evidence for every acceptance criterion.",
            detail={"goal_id": goal.get("goal_id"), "required_criteria": criteria_contract},
            retryable=True,
            error_type="validation_error",
            hint="Retry complete with closure={summary, criteria:[{criterion_id,status:'satisfied',summary,refs:[...]}]}.",
        )
    summary = coerce_optional_text(closure.get("summary"))
    submitted = _normalize_terminal_criteria(closure.get("criteria"))
    submitted_by_id = {item["criterion_id"]: item for item in submitted if item.get("criterion_id")}
    missing = [criterion_id for criterion_id in required_ids if criterion_id not in submitted_by_id]
    unknown = [criterion_id for criterion_id in submitted_by_id if criterion_id not in required_ids]
    invalid = [
        criterion_id
        for criterion_id in required_ids
        if criterion_id in submitted_by_id
        and (
            submitted_by_id[criterion_id].get("status") != "satisfied"
            or not submitted_by_id[criterion_id].get("summary")
            or not submitted_by_id[criterion_id].get("refs")
        )
    ]
    policy = goal_closure_policy_from_goal(goal)
    user_ack_ref = coerce_optional_text(closure.get("user_ack_ref"))
    visible_receipt_ref = coerce_optional_text(closure.get("visible_receipt_ref"))
    policy_errors: list[str] = []
    if policy.get("complete_requires_user_ack") and not user_ack_ref:
        policy_errors.append("user_ack_ref")
    if policy.get("require_visible_receipt") and not visible_receipt_ref:
        policy_errors.append("visible_receipt_ref")
    duplicate_ids = len(submitted) != len(submitted_by_id)
    if not summary or missing or unknown or invalid or policy_errors or duplicate_ids:
        return None, _structured_planning_error(
            "complete_goal",
            code="goal_closure_incomplete",
            message="goal closure evidence does not prove the full persisted objective contract.",
            detail={
                "goal_id": goal.get("goal_id"),
                "required_criteria": criteria_contract,
                "missing_criteria": missing,
                "unknown_criteria": unknown,
                "invalid_criteria": invalid,
                "duplicate_criteria": duplicate_ids,
                "missing_policy_evidence": policy_errors,
                "summary_required": not bool(summary),
            },
            retryable=True,
            error_type="validation_error",
        )
    return {
        "schema": "kait.goal_terminal_receipt.v1",
        "objective_fingerprint": contract.get("objective_fingerprint"),
        "contract_version": contract.get("contract_version"),
        "criteria": submitted,
        "summary": summary,
        **({"user_ack_ref": user_ack_ref} if user_ack_ref else {}),
        **({"visible_receipt_ref": visible_receipt_ref} if visible_receipt_ref else {}),
    }, None


def _validate_goal_block(blocker: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not _is_record(blocker):
        return None, _structured_planning_error(
            "block_goal",
            code="goal_blocker_evidence_required",
            message="goal block requires external-owner evidence and an exhausted self-recovery path.",
            detail={"required_fields": ["owner", "summary", "refs", "self_recovery_exhausted", "resume_condition"]},
            retryable=True,
            error_type="validation_error",
        )
    receipt = {
        "schema": "kait.goal_block_receipt.v1",
        "owner": coerce_optional_text(blocker.get("owner")),
        "summary": coerce_optional_text(blocker.get("summary")),
        "refs": _normalize_goal_refs(blocker.get("refs")),
        "self_recovery_exhausted": blocker.get("self_recovery_exhausted") is True,
        "resume_condition": coerce_optional_text(blocker.get("resume_condition")),
    }
    if not receipt["owner"] or not receipt["summary"] or not receipt["refs"] or not receipt["self_recovery_exhausted"] or not receipt["resume_condition"]:
        return None, _structured_planning_error(
            "block_goal",
            code="goal_blocker_incomplete",
            message="goal blocker evidence is incomplete; uncertainty or convenience is not a blocker.",
            detail={"required_fields": ["owner", "summary", "refs", "self_recovery_exhausted", "resume_condition"]},
            retryable=True,
            error_type="validation_error",
        )
    return receipt, None


def _validate_goal_limit(limit: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not _is_record(limit):
        return None, _structured_planning_error(
            "budget_limited_goal",
            code="goal_limit_evidence_required",
            message="budget_limited requires observed limit evidence, remaining work, refs, and a resume condition.",
            detail={"required_fields": ["kind", "configured", "observed", "remaining_work", "refs", "resume_condition"]},
            retryable=True,
            error_type="validation_error",
        )
    configured = _to_int(limit.get("configured"))
    observed = _to_int(limit.get("observed"))
    receipt = {
        "schema": "kait.goal_limit_receipt.v1",
        "kind": coerce_optional_text(limit.get("kind")),
        "configured": configured,
        "observed": observed,
        "remaining_work": _normalize_text_list(limit.get("remaining_work")),
        "refs": _normalize_goal_refs(limit.get("refs")),
        "resume_condition": coerce_optional_text(limit.get("resume_condition")),
    }
    valid_observation = configured is not None and configured >= 0 and observed is not None and observed >= configured
    if not receipt["kind"] or not valid_observation or not receipt["remaining_work"] or not receipt["refs"] or not receipt["resume_condition"]:
        return None, _structured_planning_error(
            "budget_limited_goal",
            code="goal_limit_evidence_incomplete",
            message="budget_limited evidence does not prove a reached limit with work remaining.",
            detail={"configured": configured, "observed": observed},
            retryable=True,
            error_type="validation_error",
        )
    return receipt, None


def _validate_goal_abandonment(abandonment: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not _is_record(abandonment):
        return None, _structured_planning_error(
            "clear_goal",
            code="goal_abandonment_authorization_required",
            message="clearing an unfinished goal requires explicit abandonment authorization and reason.",
            detail={"required_fields": ["authorized_by", "reason"]},
            retryable=True,
            error_type="validation_error",
        )
    authorized_by = coerce_optional_text(abandonment.get("authorized_by"))
    reason = coerce_optional_text(abandonment.get("reason"))
    if not authorized_by or not reason:
        return None, _structured_planning_error(
            "clear_goal",
            code="goal_abandonment_incomplete",
            message="goal abandonment authorization is incomplete.",
            detail={"required_fields": ["authorized_by", "reason"]},
            retryable=True,
            error_type="validation_error",
        )
    receipt: dict[str, Any] = {"schema": "kait.goal_abandonment_receipt.v1", "authorized_by": authorized_by, "reason": reason}
    refs = _normalize_goal_refs(abandonment.get("refs"))
    if refs:
        receipt["refs"] = refs
    return receipt, None


def _public_goal_body(goal: dict[str, Any]) -> dict[str, Any]:
    contract = goal_contract_from_goal(goal)
    criteria = contract.get("criteria") if isinstance(contract.get("criteria"), list) else []
    harness = _goal_harness(goal)
    body: dict[str, Any] = {
        "goal_id": coerce_optional_text(goal.get("goal_id")),
        "objective": coerce_optional_text(goal.get("objective")),
        "status": normalize_goal_status(goal.get("status")),
        "token_budget": _to_int(goal.get("token_budget")),
        "notes": coerce_optional_text(goal.get("notes")),
        "refs": clone_json_value(goal.get("refs")) if isinstance(goal.get("refs"), list) else None,
        "acceptance": [
            {
                "criterion_id": coerce_optional_text(item.get("criterion_id")),
                "text": coerce_optional_text(item.get("text")),
                **({"implicit": True} if item.get("implicit") is True else {}),
            }
            for item in criteria
            if _is_record(item) and coerce_optional_text(item.get("criterion_id")) and coerce_optional_text(item.get("text"))
        ],
    }
    current_status = body["status"]
    current_receipt = {
        "blocked": ("block_receipt", "blocker"),
        "budget_limited": ("limit_receipt", "limit"),
        "complete": ("terminal_receipt", "closure"),
    }.get(current_status)
    if current_receipt is not None:
        stored_key, public_key = current_receipt
        if _is_record(harness.get(stored_key)):
            body[public_key] = clone_json_value(harness[stored_key])
    continuation = harness.get("continuation_control") if _is_record(harness.get("continuation_control")) else {}
    if continuation.get("state") in {"suspended", "waiting_for_owner", "waiting_for_evidence"}:
        body["continuation"] = {
            key: clone_json_value(continuation[key])
            for key in ("state", "reason", "resume_condition")
            if continuation.get(key) not in (None, "")
        }
    return {key: value for key, value in body.items() if value is not None}


def _goal_summary(goal: dict[str, Any] | None) -> str:
    if not _is_record(goal):
        return "goal=none"
    status = coerce_optional_text(goal.get("status")) or "active"
    goal_id = coerce_optional_text(goal.get("goal_id"))
    return f"goal={status}" + (f" id={goal_id}" if goal_id else "")


def _copy_goal(goal: Any) -> dict[str, Any] | None:
    if not _is_record(goal):
        return None
    objective = coerce_optional_text(goal.get("objective"))
    if not objective:
        return None
    copied = clone_json_value(goal)
    copied["goal_id"] = coerce_optional_text(copied.get("goal_id")) or str(uuid4())
    copied["objective"] = objective
    copied["status"] = normalize_goal_status(copied.get("status"))
    copied["version"] = _to_int(copied.get("version")) or 1
    copied["created_at"] = coerce_optional_text(copied.get("created_at")) or _now_iso()
    copied["updated_at"] = coerce_optional_text(copied.get("updated_at")) or copied["created_at"]
    copied["metadata"] = normalize_goal_metadata(copied.get("metadata"))
    refs = _normalize_goal_refs(copied.get("refs"))
    if refs:
        copied["refs"] = refs
    else:
        copied.pop("refs", None)
    return copied


def _archive_goal(store: dict[str, Any], goal: dict[str, Any] | None, *, reason: str) -> None:
    copied = _copy_goal(goal)
    if copied is None:
        return
    archive_entry = {
        "archive_id": str(uuid4()),
        "reason": reason,
        "archived_at": _now_iso(),
        "goal_id": copied.get("goal_id"),
        "status": copied.get("status"),
        "objective": copied.get("objective"),
        "summary": _goal_summary(copied),
        "goal": copied,
    }
    archived = store.get("archived_goals") if isinstance(store.get("archived_goals"), list) else []
    archived = clone_json_value(archived)
    archived.append(archive_entry)
    store["archived_goals"] = archived
    store["preserved_goal_count"] = len(archived)


def _build_goal_entry(
    *,
    objective: str,
    goal_status: Any,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | None,
    notes: str | None,
    goal_metadata: dict[str, Any] | None,
    refs: list[str] | None = None,
    acceptance: list[str] | None = None,
) -> dict[str, Any]:
    now = _now_iso()
    status = normalize_goal_status(goal_status, default="active")
    entry: dict[str, Any] = {
        "goal_id": str(uuid4()),
        "objective": objective,
        "status": status,
        "version": 1,
        "token_budget": token_budget,
        "tokens_used": tokens_used if tokens_used is not None else 0,
        "time_used_seconds": time_used_seconds if time_used_seconds is not None else 0,
        "created_at": now,
        "updated_at": now,
        "metadata": normalize_goal_metadata(goal_metadata),
    }
    if refs:
        entry["refs"] = clone_json_value(refs)
    harness = _goal_harness(entry)
    harness["contract"] = _goal_contract_from_inputs(
        objective=objective,
        goal_metadata=goal_metadata,
        acceptance=acceptance,
    )
    harness["continuation_control"] = {"state": "runnable"}
    entry = _with_goal_harness(entry, harness)
    if notes_text := coerce_optional_text(notes):
        entry["notes"] = notes_text
    if status == "paused":
        entry["paused_at"] = now
    elif status == "blocked":
        entry["blocked_at"] = now
    elif status == "budget_limited":
        entry["budget_limited_at"] = now
    elif status == "complete":
        entry["completed_at"] = now
    return entry


def _mutate_goal_status(
    goal: dict[str, Any],
    *,
    status: str,
    notes: str | None,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | None,
    goal_metadata: dict[str, Any] | None,
    refs: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    now = _now_iso()
    mutated = clone_json_value(goal)
    changed = False

    if normalize_goal_status(mutated.get("status")) != status:
        mutated["status"] = status
        changed = True
        if status == "paused":
            mutated["paused_at"] = now
        elif status == "active":
            mutated["resumed_at"] = now
        elif status == "blocked":
            mutated["blocked_at"] = now
        elif status == "budget_limited":
            mutated["budget_limited_at"] = now
        elif status == "complete":
            mutated["completed_at"] = now

    notes_text = coerce_optional_text(notes)
    if notes_text is not None and coerce_optional_text(mutated.get("notes")) != notes_text:
        mutated["notes"] = notes_text
        changed = True
    if token_budget is not None and mutated.get("token_budget") != token_budget:
        mutated["token_budget"] = token_budget
        changed = True
    if tokens_used is not None and mutated.get("tokens_used") != tokens_used:
        mutated["tokens_used"] = tokens_used
        changed = True
    if time_used_seconds is not None and mutated.get("time_used_seconds") != time_used_seconds:
        mutated["time_used_seconds"] = time_used_seconds
        changed = True
    metadata = clone_json_value(mutated.get("metadata")) if _is_record(mutated.get("metadata")) else {}
    if _is_record(goal_metadata):
        for key, value in goal_metadata.items():
            if value is None:
                continue
            if metadata.get(key) != value:
                metadata[key] = clone_json_value(value)
                changed = True
    normalized_metadata = normalize_goal_metadata(metadata)
    if normalized_metadata != mutated.get("metadata"):
        changed = True
    mutated["metadata"] = normalized_metadata
    if refs is not None:
        current_refs = mutated.get("refs") if isinstance(mutated.get("refs"), list) else []
        if current_refs != refs:
            if refs:
                mutated["refs"] = clone_json_value(refs)
            else:
                mutated.pop("refs", None)
            changed = True

    if changed:
        mutated["version"] = (_to_int(mutated.get("version")) or 0) + 1
        mutated["updated_at"] = now
    return mutated, changed


def _goal_id_guard(goal: dict[str, Any] | None, requested_goal_id: str | None) -> dict[str, Any] | None:
    normalized_requested = coerce_optional_text(requested_goal_id)
    if not normalized_requested or not _is_record(goal):
        return None
    current_goal_id = coerce_optional_text(goal.get("goal_id"))
    if current_goal_id == normalized_requested:
        return None
    return _structured_planning_error(
        "goal",
        code="goal_id_mismatch",
        message=f"goal_id not found: {normalized_requested}",
        detail={"requested_goal_id": normalized_requested, "active_goal_id": current_goal_id},
        retryable=False,
        error_type="validation_error",
        hint="Call goal(action='get') to inspect the active goal before retrying.",
    )


def _parse_uuid_value(value: Any) -> UUID | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    try:
        return UUID(text)
    except ValueError:
        return None


def _rows_from_execute_result(result: Any) -> list[Any]:
    scalar_rows = getattr(result, "scalars", None)
    if callable(scalar_rows):
        scalars = scalar_rows()
        all_scalars = getattr(scalars, "all", None)
        if callable(all_scalars):
            values = all_scalars()
            return list(values) if values is not None else []

    all_rows = getattr(result, "all", None)
    if not callable(all_rows):
        return []
    rows: list[Any] = []
    for value in all_rows() or []:
        if isinstance(value, tuple):
            rows.append(value[0] if value else None)
        else:
            rows.append(value)
    return [row for row in rows if row is not None]


async def _resolve_session_goal_scope_by_goal_id(
    *,
    context: dict[str, Any] | None,
    base_scope_key: str | None,
    requested_goal_id: str | None,
    session_id: str | None = None,
) -> tuple[Any, str, dict[str, Any]] | None:
    """Find an explicit active goal id in sibling session selector scopes.

    GoalFinalizationGate already treats selector-scoped ``PlanningScope`` rows as
    session-level runtime goal candidates. Terminal goal actions must therefore be
    able to address the same explicit goal id even when the caller does not know
    the selector/plan_key that currently stores it.
    """

    normalized_goal_id = coerce_optional_text(requested_goal_id)
    if not normalized_goal_id:
        return None
    normalized_base_scope_key = coerce_optional_text(base_scope_key)
    if not normalized_base_scope_key or not normalized_base_scope_key.startswith("session:"):
        return None

    merged_context = _merge_context(context)
    db = merged_context.get("db")
    execute = getattr(db, "execute", None)
    if not callable(execute):
        return None

    user_uuid = _parse_uuid_value(merged_context.get("user_id"))
    session_text = coerce_optional_text(session_id) or coerce_optional_text(merged_context.get("session_id")) or normalized_base_scope_key.removeprefix("session:")
    session_uuid = _parse_uuid_value(session_text)
    if user_uuid is None or session_uuid is None:
        return None

    try:
        result = await execute(
            select(PlanningScope)
            .where(PlanningScope.user_id == user_uuid)
            .where(
                or_(
                    PlanningScope.session_id == session_uuid,
                    PlanningScope.scope_key == normalized_base_scope_key,
                    PlanningScope.scope_key.like(f"{normalized_base_scope_key}::%"),
                )
            )
        )
    except Exception:
        return None

    for row in _rows_from_execute_result(result):
        store = _get_planning_store(row, coerce_optional_text(getattr(row, "scope_key", None)))
        candidate = store.get("active_goal") if _is_record(store.get("active_goal")) else None
        if not _is_record(candidate):
            continue
        if coerce_optional_text(candidate.get("goal_id")) != normalized_goal_id:
            continue
        row_scope_key = coerce_optional_text(getattr(row, "scope_key", None)) or normalized_base_scope_key
        return row, row_scope_key, candidate
    return None


def _goal_candidate_sort_key(row: Any, goal: dict[str, Any]) -> tuple[str, str]:
    plan_data = getattr(row, "plan_data", None)
    plan_updated_at = plan_data.get("updated_at") if _is_record(plan_data) else None
    timestamp = (
        coerce_optional_text(goal.get("updated_at"))
        or coerce_optional_text(goal.get("created_at"))
        or coerce_optional_text(plan_updated_at)
        or coerce_optional_text(getattr(row, "updated_at", None))
        or ""
    )
    return timestamp, coerce_optional_text(getattr(row, "scope_key", None)) or ""


async def _resolve_session_active_goal_scope(
    *,
    context: dict[str, Any] | None,
    base_scope_key: str | None,
    session_id: str | None = None,
) -> tuple[Any, str, dict[str, Any]] | None:
    """Find the session-level active goal using the same selector-sibling scope model as the runtime gate."""

    normalized_base_scope_key = coerce_optional_text(base_scope_key)
    if not normalized_base_scope_key or not normalized_base_scope_key.startswith("session:"):
        return None

    merged_context = _merge_context(context)
    db = merged_context.get("db")
    execute = getattr(db, "execute", None)
    if not callable(execute):
        return None

    user_uuid = _parse_uuid_value(merged_context.get("user_id"))
    session_text = coerce_optional_text(session_id) or coerce_optional_text(merged_context.get("session_id")) or normalized_base_scope_key.removeprefix("session:")
    session_uuid = _parse_uuid_value(session_text)
    if user_uuid is None or session_uuid is None:
        return None

    try:
        result = await execute(
            select(PlanningScope)
            .where(PlanningScope.user_id == user_uuid)
            .where(
                or_(
                    PlanningScope.session_id == session_uuid,
                    PlanningScope.scope_key == normalized_base_scope_key,
                    PlanningScope.scope_key.like(f"{normalized_base_scope_key}::%"),
                )
            )
        )
    except Exception:
        return None

    candidates: list[tuple[Any, str, dict[str, Any]]] = []
    for row in _rows_from_execute_result(result):
        row_scope_key = coerce_optional_text(getattr(row, "scope_key", None)) or normalized_base_scope_key
        store = _get_planning_store(row, row_scope_key)
        candidate = store.get("active_goal") if _is_record(store.get("active_goal")) else None
        if not _is_record(candidate):
            continue
        if normalize_goal_status(candidate.get("status")) != "active":
            continue
        candidates.append((row, row_scope_key, candidate))

    if not candidates:
        return None
    return max(candidates, key=lambda item: _goal_candidate_sort_key(item[0], item[2]))


async def _deactivate_other_active_session_goals(
    *,
    context: dict[str, Any] | None,
    base_scope_key: str | None,
    current_scope_key: str | None,
    session_id: str | None = None,
) -> None:
    """Enforce the single-active-goal invariant: only the newest goal may stay active.

    GoalFinalizationGate.load_session_active_goal treats any sibling selector-scoped
    PlanningScope row with status=='active' as the session's live goal for continuation
    purposes. If declaring a new active goal leaves an older goal active in a different
    scope, continuation can keep reviving that stale goal even after the goal the caller
    actually closed shows complete. Activating a new goal therefore supersedes (archives)
    every other active goal already present anywhere else in the same session.
    """

    normalized_base_scope_key = coerce_optional_text(base_scope_key)
    if not normalized_base_scope_key or not normalized_base_scope_key.startswith("session:"):
        return

    merged_context = _merge_context(context)
    db = merged_context.get("db")
    execute = getattr(db, "execute", None)
    if not callable(execute):
        return

    user_uuid = _parse_uuid_value(merged_context.get("user_id"))
    session_text = coerce_optional_text(session_id) or coerce_optional_text(merged_context.get("session_id")) or normalized_base_scope_key.removeprefix("session:")
    session_uuid = _parse_uuid_value(session_text)
    if user_uuid is None or session_uuid is None:
        return

    try:
        result = await execute(
            select(PlanningScope)
            .where(PlanningScope.user_id == user_uuid)
            .where(
                or_(
                    PlanningScope.session_id == session_uuid,
                    PlanningScope.scope_key == normalized_base_scope_key,
                    PlanningScope.scope_key.like(f"{normalized_base_scope_key}::%"),
                )
            )
        )
    except Exception:
        return

    normalized_current_scope_key = coerce_optional_text(current_scope_key)
    for row in _rows_from_execute_result(result):
        row_scope_key = coerce_optional_text(getattr(row, "scope_key", None)) or normalized_base_scope_key
        if row_scope_key == normalized_current_scope_key:
            continue
        store = _get_planning_store(row, row_scope_key)
        candidate = store.get("active_goal") if _is_record(store.get("active_goal")) else None
        if not _is_record(candidate) or normalize_goal_status(candidate.get("status")) != "active":
            continue
        _archive_goal(store, candidate, reason="superseded_by_new_active_goal")
        store.pop("active_goal", None)
        store["updated_at"] = _now_iso()
        _write_planning_store(row, store)


def _goal_response(
    *,
    operation: str,
    scope: str | None,
    scope_key: str | None,
    goal: dict[str, Any] | None,
    goal_action: str,
    message: str,
    found: bool,
    goal_included: bool,
    events: list[str] | None = None,
    changed: dict[str, Any] | None = None,
    removed: bool | None = None,
    previous_goal: dict[str, Any] | None = None,
    noop: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": True,
        "ok": True,
        "operation": operation,
        "scope": scope,
        "scope_key": scope_key,
        "found": found,
        "goal_action": goal_action,
        "goal_status": coerce_optional_text(goal.get("status")) if _is_record(goal) else None,
        "goal_id": coerce_optional_text(goal.get("goal_id")) if _is_record(goal) else None,
        "objective": coerce_optional_text(goal.get("objective")) if _is_record(goal) and (goal_included or goal_action == "get") else None,
        "refs": clone_json_value(goal.get("refs")) if _is_record(goal) and isinstance(goal.get("refs"), list) and goal.get("refs") else None,
        "summary": _goal_summary(goal),
        "message": message,
        "goal_included": goal_included and _is_record(goal),
    }
    if events:
        payload["events"] = events
    if changed:
        payload["changed"] = changed
    if goal_included and _is_record(goal):
        payload["goal"] = clone_json_value(goal)
    if removed is not None:
        payload["removed"] = removed
    if previous_goal is not None:
        payload["previous_goal_summary"] = _goal_summary(previous_goal)
    if noop:
        payload["noop"] = True
    return {key: value for key, value in payload.items() if value is not None}


async def apply_goal_action(
    *,
    goal_action: str | None,
    objective: str | None,
    goal_id: str | None,
    goal_status: str | None,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | int | str | None,
    notes: str | None,
    goal_metadata: dict[str, Any] | None,
    acceptance: list[str] | None = None,
    closure: dict[str, Any] | None = None,
    blocker: dict[str, Any] | None = None,
    limit: dict[str, Any] | None = None,
    abandonment: dict[str, Any] | None = None,
    disposition: str | None = None,
    view: str | None = None,
    if_version: int | None = None,
    scope: str = "session",
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    selector: str | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    control_action = normalize_goal_control_action(goal_action)
    if control_action not in GOAL_CONTROL_ACTIONS:
        return _structured_planning_error(
            "goal",
            code="unsupported_goal_action",
            message=f"unsupported goal_action: {goal_action}",
            detail={"allowed_goal_actions": list(GOAL_CONTROL_ACTIONS)},
            retryable=False,
            error_type="validation_error",
            hint="Use goal_action='get', 'set', 'pause', 'resume', 'block', 'complete', 'budget_limited', or 'clear'.",
        )

    resolved_view = (coerce_optional_text(view) or "full").lower()
    goal_included = resolved_view != "summary"
    operation = "get_goal" if control_action == "get" else f"{control_action}_goal"

    scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        operation,
        _context,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
    )
    _ = scope_entry
    if load_error:
        return load_error
    if scope_name is None or scope_key is None:
        return _error(operation, "failed to resolve scope")

    if config is None:
        if control_action == "get" and goal_id:
            resolved = await _resolve_session_goal_scope_by_goal_id(
                context=_context,
                base_scope_key=scope_key,
                requested_goal_id=goal_id,
                session_id=session_id,
            )
            if resolved is not None:
                config, scope_key, _resolved_goal = resolved
            else:
                return _goal_response(
                    operation=operation,
                    scope=scope_name,
                    scope_key=scope_key,
                    goal=None,
                    goal_action=control_action,
                    message="No active goal matches the requested id in this session.",
                    found=False,
                    goal_included=False,
                )
        elif control_action == "get":
            return _goal_response(
                operation=operation,
                scope=scope_name,
                scope_key=scope_key,
                goal=None,
                goal_action=control_action,
                message="No active goal is declared for this scope.",
                found=False,
                goal_included=False,
            )
        else:
            return _error(operation, "failed to initialize planning scope", scope=scope_name, scope_key=scope_key)

    store = _get_planning_store(config, scope_key)
    active_goal = store.get("active_goal") if _is_record(store.get("active_goal")) else None

    if control_action != "set" and goal_id:
        requested_goal_id = coerce_optional_text(goal_id)
        current_goal_id = coerce_optional_text(active_goal.get("goal_id")) if _is_record(active_goal) else None
        if requested_goal_id and current_goal_id != requested_goal_id:
            resolved = await _resolve_session_goal_scope_by_goal_id(
                context=_context,
                base_scope_key=scope_key,
                requested_goal_id=requested_goal_id,
                session_id=session_id,
            )
            if resolved is not None:
                config, scope_key, active_goal = resolved
                store = _get_planning_store(config, scope_key)

    current_goal_status = normalize_goal_status(active_goal.get("status")) if _is_record(active_goal) else ""
    # Terminal/control mutations (pause/resume/block/complete/budget_limited/clear) must resolve the
    # same session-wide active goal that GoalFinalizationGate.load_session_active_goal picks up for
    # continuation, not just this call's own selector scope. Without this, closing/completing a goal
    # while the session's actual active goal lives in a sibling selector-scoped row silently no-ops on
    # the wrong scope and continuation keeps reviving the untouched goal ("closing" never sticks).
    if control_action != "set" and not goal_id and current_goal_status != "active" and selector is None:
        resolved = await _resolve_session_active_goal_scope(
            context=_context,
            base_scope_key=scope_key,
            session_id=session_id,
        )
        if resolved is not None:
            config, scope_key, active_goal = resolved
            store = _get_planning_store(config, scope_key)

    guard_error = _goal_id_guard(active_goal, goal_id)
    if guard_error:
        return guard_error

    if control_action == "get":
        return _goal_response(
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
            goal=active_goal,
            goal_action=control_action,
            message="Fetched the active goal." if active_goal else "No active goal is declared for this scope.",
            found=bool(active_goal),
            goal_included=goal_included,
        )

    budget, budget_error = _to_non_negative_int(token_budget, field_name="token_budget")
    if budget_error:
        return budget_error
    used, used_error = _to_non_negative_int(tokens_used, field_name="tokens_used")
    if used_error:
        return used_error
    elapsed, elapsed_error = _to_non_negative_float(time_used_seconds, field_name="time_used_seconds")
    if elapsed_error:
        return elapsed_error

    if if_version is not None and _is_record(active_goal):
        expected_version = _to_int(if_version)
        current_version = _to_int(active_goal.get("version")) or 0
        if expected_version is not None and expected_version != current_version:
            return _error(
                operation,
                f"goal version mismatch: expected {expected_version}, current {current_version}",
                scope=scope_name,
                scope_key=scope_key,
            )

    request_metadata = clone_json_value(goal_metadata) if _is_record(goal_metadata) else {}
    if acceptance is None:
        acceptance = request_metadata.pop("_acceptance_request", None)
    else:
        request_metadata.pop("_acceptance_request", None)
    if closure is None:
        closure = request_metadata.pop("_closure_request", None)
    else:
        request_metadata.pop("_closure_request", None)
    if blocker is None:
        blocker = request_metadata.pop("_blocker_request", None)
    else:
        request_metadata.pop("_blocker_request", None)
    if limit is None:
        limit = request_metadata.pop("_limit_request", None)
    else:
        request_metadata.pop("_limit_request", None)
    if abandonment is None:
        abandonment = request_metadata.pop("_abandonment_request", None)
    else:
        request_metadata.pop("_abandonment_request", None)
    if disposition is None:
        disposition = request_metadata.pop("_disposition_request", None)
    else:
        request_metadata.pop("_disposition_request", None)
    goal_metadata = request_metadata or None

    metadata_refs = goal_metadata.get("refs") if _is_record(goal_metadata) else None
    resolved_goal_refs = _normalize_goal_refs(metadata_refs)

    resolved_acceptance = _normalize_text_list(acceptance)

    current_execution_id = _current_goal_execution_id(_context, explicit_execution_id=execution_id)

    merged_context = _merge_context(_context)
    resolved_session_id = (
        coerce_optional_text(session_id)
        or coerce_optional_text(merged_context.get("session_id"))
        or (scope_key.split("::", 1)[0].removeprefix("session:") if scope_name == "session" else None)
    )

    if control_action == "set":
        resolved_objective = _goal_objective(objective)
        if not resolved_objective:
            return _structured_planning_error(
                operation,
                code="goal_missing_objective",
                message="goal_action=set requires objective.",
                detail={"required_fields": ["objective"]},
                retryable=False,
                error_type="validation_error",
                hint="Example: goal(action='set', objective='Finish the migration', acceptance=['Migration applied', 'Targeted tests pass']).",
            )

        if not resolved_acceptance:
            return _structured_planning_error(
                operation,
                code="goal_missing_acceptance",
                message="goal_action=set requires explicit objective-level acceptance criteria.",
                detail={"required_fields": ["objective", "acceptance"]},
                retryable=False,
                error_type="validation_error",
                hint=(
                    "Retry with acceptance=['Observable final outcome', 'Verification evidence required']. "
                    "Use plan steps for implementation milestones; acceptance must describe terminal outcomes."
                ),
            )

        requested_initial_status = normalize_goal_status(goal_status, default="active")
        if requested_initial_status == "complete":
            return _structured_planning_error(
                operation,
                code="goal_set_complete_forbidden",
                message="goal_action=set cannot create a completed goal; use complete with structured closure evidence.",
                detail={"requested_status": requested_initial_status},
                retryable=False,
                error_type="validation_error",
            )

        if requested_initial_status in {"blocked", "budget_limited"}:
            return _structured_planning_error(
                operation,
                code="goal_set_classification_requires_action",
                message=(
                    "goal_action=set cannot bypass evidence-gated terminal classification; "
                    f"use action={requested_initial_status!r} with its structured receipt."
                ),
                detail={
                    "requested_status": requested_initial_status,
                    "required_action": requested_initial_status,
                },
                retryable=False,
                error_type="validation_error",
            )
        if _is_record(active_goal) and normalize_goal_status(active_goal.get("status")) == "active":
            current_objective = coerce_optional_text(active_goal.get("objective"))
            if current_objective != resolved_objective:
                return _structured_planning_error(
                    operation,
                    code="goal_active_replacement_requires_classification",
                    message="An active durable objective cannot be replaced or scope-reduced before terminal classification.",
                    detail={"active_goal_id": active_goal.get("goal_id"), "active_objective": current_objective},
                    retryable=False,
                    error_type="validation_error",
                )
            requested_contract = _goal_contract_from_inputs(
                objective=resolved_objective,
                goal_metadata=goal_metadata,
                acceptance=resolved_acceptance,
            )
            current_contract = goal_contract_from_goal(active_goal)
            if requested_contract != current_contract:
                return _structured_planning_error(
                    operation,
                    code="goal_active_contract_immutable",
                    message="An active goal's objective and acceptance contract are immutable until terminal classification.",
                    detail={
                        "active_goal_id": active_goal.get("goal_id"),
                        "current_criteria": current_contract.get("criteria"),
                    },
                    retryable=False,
                    error_type="validation_error",
                )
            requested_changes = {
                "status": requested_initial_status != normalize_goal_status(active_goal.get("status")),
                "token_budget": budget is not None and budget != active_goal.get("token_budget"),
                "notes": coerce_optional_text(notes) is not None and coerce_optional_text(notes) != coerce_optional_text(active_goal.get("notes")),
                "refs": metadata_refs is not None and resolved_goal_refs != (active_goal.get("refs") or []),
            }
            if any(requested_changes.values()):
                return _structured_planning_error(
                    operation,
                    code="goal_active_redeclaration_requires_control_action",
                    message="Use the dedicated lifecycle action instead of redeclaring an active goal.",
                    detail={"active_goal_id": active_goal.get("goal_id"), "changed_fields": [key for key, changed in requested_changes.items() if changed]},
                    retryable=False,
                    error_type="validation_error",
                )
            return _goal_response(
                operation=operation,
                scope=scope_name,
                scope_key=scope_key,
                goal=active_goal,
                goal_action=control_action,
                message="Requested goal declaration is already active.",
                found=True,
                goal_included=goal_included,
                noop=True,
            )
        next_goal = _build_goal_entry(
            objective=resolved_objective,
            goal_status=requested_initial_status,
            token_budget=budget,
            tokens_used=used,
            time_used_seconds=elapsed,
            notes=notes,
            goal_metadata=goal_metadata,
            refs=resolved_goal_refs,
            acceptance=resolved_acceptance,
        )
        if current_execution_id:
            harness = _goal_harness(next_goal)
            harness["declared_execution_id"] = current_execution_id
            next_goal = _with_goal_harness(next_goal, harness)
        if _is_record(active_goal):
            semantic_current = {key: active_goal.get(key) for key in ("objective", "status", "token_budget", "tokens_used", "time_used_seconds", "notes", "metadata", "refs")}
            semantic_next = {key: next_goal.get(key) for key in semantic_current.keys()}
            if semantic_current == semantic_next:
                return _goal_response(
                    operation=operation,
                    scope=scope_name,
                    scope_key=scope_key,
                    goal=active_goal,
                    goal_action=control_action,
                    message="Requested goal state is already applied.",
                    found=True,
                    goal_included=goal_included,
                    noop=True,
                )
            _archive_goal(store, active_goal, reason="replaced")
        store["active_goal"] = next_goal
        store["updated_at"] = next_goal["updated_at"]
        _write_planning_store(config, store)
        if scope_name == "session":
            await _deactivate_other_active_session_goals(
                context=_context,
                base_scope_key=scope_key,
                current_scope_key=scope_key,
                session_id=session_id,
            )
        flush_error = await _flush_with_concurrency_guard(_merge_context(_context), operation=operation, scope=scope_name, scope_key=scope_key)
        if flush_error:
            return flush_error
        return _goal_response(
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
            goal=next_goal,
            goal_action=control_action,
            message="Declared the active goal.",
            found=True,
            goal_included=goal_included,
            events=["goal_set"],
            changed={"goal_status": next_goal["status"], "goal_id_changed": True},
            previous_goal=active_goal if _is_record(active_goal) else None,
        )

    if not _is_record(active_goal):
        return _structured_planning_error(
            operation,
            code="goal_not_found",
            message="No active goal is declared for this scope.",
            detail={"goal_action": control_action},
            scope=scope_name,
            scope_key=scope_key,
            retryable=False,
            error_type="validation_error",
            hint="Declare one first with goal(action='set', objective='...').",
        )


    current_status = normalize_goal_status(active_goal.get("status"))
    allowed_transitions = _GOAL_ALLOWED_TRANSITIONS.get(current_status, frozenset())
    if control_action not in allowed_transitions:
        return _structured_planning_error(
            operation,
            code="goal_terminal_transition_forbidden",
            message=f"goal action {control_action!r} is not valid from status {current_status!r}.",
            detail={
                "goal_id": active_goal.get("goal_id"),
                "current_status": current_status,
                "allowed_actions": sorted(allowed_transitions),
            },
            retryable=False,
            error_type="validation_error",
            hint=(
                "Resume a paused/blocked/budget-limited goal before active work, or clear a terminal goal."
                if current_status != "active"
                else None
            ),
        )

    terminal_receipt: dict[str, Any] | None = None
    harness_receipt_key: str | None = None
    if control_action == "complete":
        terminal_receipt, validation_error = _validate_goal_closure(active_goal, closure)
        harness_receipt_key = "terminal_receipt"
    elif control_action == "block":
        terminal_receipt, validation_error = _validate_goal_block(blocker)
        harness_receipt_key = "block_receipt"
    elif control_action == "budget_limited":
        terminal_receipt, validation_error = _validate_goal_limit(limit)
        harness_receipt_key = "limit_receipt"
    else:
        validation_error = None
    if validation_error:
        return validation_error

    if control_action in {"pause", "block", "complete", "budget_limited"}:
        cancellation_status = {
            "pause": "paused",
            "block": "blocked",
            "complete": "complete",
            "budget_limited": "budget_limited",
        }[control_action]
        await cancel_goal_bound_automatic_work(
            merged_context.get("db"),
            user_id=merged_context.get("user_id"),
            session_id=resolved_session_id,
            goal_id=active_goal.get("goal_id"),
            goal_status=cancellation_status,
            # The AI declares pause/block/complete from inside its own turn.
            # Withdrawing automatic-work authorization must not cancel that turn,
            # or the response explaining the decision dies with it.
            acting_execution_id=current_execution_id,
        )

    if control_action == "clear":

        current_status = normalize_goal_status(active_goal.get("status"))
        if current_status not in {"complete", "blocked", "budget_limited"}:
            abandonment_receipt, abandonment_error = _validate_goal_abandonment(abandonment)
            if abandonment_error:
                return abandonment_error
            harness = _goal_harness(active_goal)
            harness["abandonment_receipt"] = abandonment_receipt
            active_goal = _with_goal_harness(active_goal, harness)
        if coerce_optional_text(notes) is not None:
            active_goal, _ = _mutate_goal_status(
                active_goal,
                status=current_status,
                notes=notes,
                token_budget=None,
                tokens_used=None,
                time_used_seconds=None,
                goal_metadata=None,
            )
        await cancel_goal_bound_automatic_work(
            merged_context.get("db"),
            user_id=merged_context.get("user_id"),
            session_id=resolved_session_id,
            goal_id=active_goal.get("goal_id"),
            goal_status="cleared",
        )
        _archive_goal(store, active_goal, reason="cleared")
        store.pop("active_goal", None)
        store["updated_at"] = _now_iso()
        _write_planning_store(config, store)
        flush_error = await _flush_with_concurrency_guard(_merge_context(_context), operation=operation, scope=scope_name, scope_key=scope_key)
        if flush_error:
            return flush_error
        return _goal_response(
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
            goal=None,
            goal_action=control_action,
            message="Cleared the active goal.",
            found=False,
            goal_included=False,
            events=["goal_cleared"],
            changed={"goal_reset": True},
            removed=True,
            previous_goal=active_goal,
        )

    if control_action == "defer":
        # Scheduling disposition only: the durable goal status stays ``active``.
        # Recording it here (not inside the finalization gate) keeps the gate a
        # pure reader and gives the wake gate one durable boundary to compare
        # new Owner input or evidence events against.
        requested_disposition = (coerce_optional_text(disposition) or "").lower()
        if requested_disposition not in GOAL_DISPOSITION_VALUES:
            return _structured_planning_error(
                operation,
                code="goal_invalid_disposition",
                message="goal_action=defer requires disposition=waiting_for_owner, waiting_for_evidence, paused, or runnable.",
                detail={"disposition": disposition, "allowed_values": list(GOAL_DISPOSITION_VALUES)},
                retryable=False,
                error_type="validation_error",
                hint=(
                    "Record why the next continuation wake must wait: the durable goal status stays active "
                    "and continuation resumes only on the matching new Owner input or evidence event."
                ),
            )
        harness = _goal_harness(active_goal)
        recorded_at = _now_iso()
        if requested_disposition == "runnable":
            control: dict[str, Any] = {"state": "runnable", "resumed_at": recorded_at}
        elif requested_disposition == "paused":
            control = {
                "state": "suspended",
                "reason": coerce_optional_text(notes) or "paused",
                "resume_condition": coerce_optional_text(notes) or "explicit resume or new evidence",
                "suspended_at": recorded_at,
            }
        else:
            control = {
                "state": requested_disposition,
                "reason": coerce_optional_text(notes) or requested_disposition,
                "disposition_recorded_at": recorded_at,
                "disposition_goal_revision": _to_int(active_goal.get("version")) or 0,
            }
            if current_execution_id:
                control["disposition_recorded_execution_id"] = current_execution_id
        if harness.get("continuation_control") == control:
            return _goal_response(
                operation=operation,
                scope=scope_name,
                scope_key=scope_key,
                goal=active_goal,
                goal_action=control_action,
                message="Requested continuation disposition is already recorded.",
                found=True,
                goal_included=goal_included,
                noop=True,
            )
        harness["continuation_control"] = control
        mutated = _with_goal_harness(active_goal, harness)
        mutated["version"] = (_to_int(active_goal.get("version")) or 0) + 1
        mutated["updated_at"] = recorded_at
        store["active_goal"] = mutated
        store["updated_at"] = recorded_at
        _write_planning_store(config, store)
        flush_error = await _flush_with_concurrency_guard(
            merged_context,
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
        )
        if flush_error:
            return flush_error
        return _goal_response(
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
            goal=mutated,
            goal_action=control_action,
            message=f"Recorded continuation disposition {requested_disposition} while the goal stays active.",
            found=True,
            goal_included=goal_included,
            events=["goal_defer"],
            changed={"continuation_control_state": control["state"], "goal_id": mutated.get("goal_id")},
        )

    target_status = {
        "pause": "paused",
        "resume": "active",
        "block": "blocked",
        "complete": "complete",
        "budget_limited": "budget_limited",
    }[control_action]
    next_goal, changed = _mutate_goal_status(
        active_goal,
        status=target_status,
        notes=notes,
        token_budget=budget,
        tokens_used=used,
        time_used_seconds=elapsed,
        goal_metadata=goal_metadata,
        refs=resolved_goal_refs if metadata_refs is not None else None,
    )
    if terminal_receipt is not None and harness_receipt_key is not None:
        harness = _goal_harness(next_goal)
        harness["contract"] = goal_contract_from_goal(active_goal)
        harness[harness_receipt_key] = terminal_receipt
        next_goal = _with_goal_harness(next_goal, harness)
        changed = True
    if control_action == "resume":
        harness = _goal_harness(next_goal)
        harness["continuation_control"] = {"state": "runnable"}
        next_goal = _with_goal_harness(next_goal, harness)
        changed = True
    if not changed:
        return _goal_response(
            operation=operation,
            scope=scope_name,
            scope_key=scope_key,
            goal=active_goal,
            goal_action=control_action,
            message="Requested goal state is already applied.",
            found=True,
            goal_included=goal_included,
            noop=True,
        )

    store["active_goal"] = next_goal
    store["updated_at"] = next_goal["updated_at"]
    _write_planning_store(config, store)
    flush_error = await _flush_with_concurrency_guard(merged_context, operation=operation, scope=scope_name, scope_key=scope_key)
    if flush_error:
        return flush_error

    message_by_action = {
        "pause": "Paused the active goal.",
        "resume": "Resumed the active goal.",
        "block": "Marked the active goal blocked.",
        "complete": "Marked the active goal complete.",
        "budget_limited": "Marked the active goal budget-limited.",
    }
    return _goal_response(
        operation=operation,
        scope=scope_name,
        scope_key=scope_key,
        goal=next_goal,
        goal_action=control_action,
        message=message_by_action[control_action],
        found=True,
        goal_included=goal_included,
        events=[f"goal_{control_action}"],
        changed={"goal_status": target_status, "goal_id": next_goal.get("goal_id")},
    )


async def suspend_goal_continuation_control(
    *,
    goal_id: str,
    reason: str,
    resume_condition: str,
    details: dict[str, Any] | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    _context: dict[str, Any] | None = None,
) -> bool:
    """Persist runtime suspension without changing the durable goal lifecycle status."""

    _scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        "suspend_goal_continuation",
        _context,
        scope="session",
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=None,
        selector=None,
    )
    if load_error or config is None or scope_key is None:
        return False
    store = _get_planning_store(config, scope_key)
    active_goal = store.get("active_goal") if _is_record(store.get("active_goal")) else None
    if not _is_record(active_goal) or coerce_optional_text(active_goal.get("goal_id")) != coerce_optional_text(goal_id):
        resolved = await _resolve_session_goal_scope_by_goal_id(
            context=_context,
            base_scope_key=scope_key,
            requested_goal_id=goal_id,
            session_id=session_id,
        )
        if resolved is None:
            return False
        config, scope_key, active_goal = resolved
        store = _get_planning_store(config, scope_key)
    if not _is_record(active_goal) or normalize_goal_status(active_goal.get("status")) != "active":
        return False

    harness = _goal_harness(active_goal)
    control: dict[str, Any] = {
        "state": "suspended",
        "reason": coerce_optional_text(reason) or "runtime_limit",
        "resume_condition": coerce_optional_text(resume_condition) or "explicit resume",
        "suspended_at": _now_iso(),
    }
    for key, value in (details or {}).items():
        if value is not None:
            control[str(key)] = clone_json_value(value)
    if harness.get("continuation_control") == control:
        return True
    harness["continuation_control"] = control
    mutated = _with_goal_harness(active_goal, harness)
    mutated["version"] = (_to_int(active_goal.get("version")) or 0) + 1
    mutated["updated_at"] = _now_iso()
    store["active_goal"] = mutated
    store["updated_at"] = mutated["updated_at"]
    _write_planning_store(config, store)
    flush_error = await _flush_with_concurrency_guard(
        _merge_context(_context),
        operation="suspend_goal_continuation",
        scope=scope_name,
        scope_key=scope_key,
    )
    return flush_error is None


async def record_goal_dependent_worker_wait(
    *,
    goal_id: str,
    hold: dict[str, Any] | None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    _context: dict[str, Any] | None = None,
) -> bool:
    """Record that continuation waits for a required worker's registered wake.

    The finalization gate stays a pure reader. This durable disposition keeps the
    goal status ``active`` while naming the exact evidence the next wake must
    carry, so the gate re-reads the delegated-work ledger instead of emitting a
    generic same-session continuation that can only report the same wait again.
    """

    if not _is_record(hold):
        return False
    waiting_ticket_ids = [
        text
        for text in (
            coerce_optional_text(item) for item in (hold.get("ticket_ids") or ())
        )
        if text
    ]
    auto_wake_processing = _to_int(hold.get("auto_wake_processing")) or 0
    if auto_wake_processing <= 0 and not waiting_ticket_ids:
        return False
    _scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        "record_goal_dependent_worker_wait",
        _context,
        scope="session",
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=None,
        selector=None,
    )
    if load_error or config is None or scope_key is None:
        return False
    store = _get_planning_store(config, scope_key)
    active_goal = store.get("active_goal") if _is_record(store.get("active_goal")) else None
    if not _is_record(active_goal) or coerce_optional_text(active_goal.get("goal_id")) != coerce_optional_text(goal_id):
        resolved = await _resolve_session_goal_scope_by_goal_id(
            context=_context,
            base_scope_key=scope_key,
            requested_goal_id=goal_id,
            session_id=session_id,
        )
        if resolved is None:
            return False
        config, scope_key, active_goal = resolved
        store = _get_planning_store(config, scope_key)
    if not _is_record(active_goal) or normalize_goal_status(active_goal.get("status")) != "active":
        return False

    harness = _goal_harness(active_goal)
    current_control = harness.get("continuation_control") if _is_record(harness.get("continuation_control")) else {}
    recorded_at = _now_iso()
    control: dict[str, Any] = {
        "state": "waiting_for_evidence",
        "reason": "required delegated worker already holds a registered terminal wake",
        "disposition_recorded_at": current_control.get("disposition_recorded_at") or recorded_at,
        "disposition_goal_revision": _to_int(active_goal.get("version")) or 0,
        "disposition_evidence_source": "delegated_work_ledger",
    }
    if waiting_ticket_ids:
        control["waiting_ticket_ids"] = waiting_ticket_ids
    if current_control.get("disposition_recorded_execution_id"):
        control["disposition_recorded_execution_id"] = current_control["disposition_recorded_execution_id"]
    # Re-recording the same wait must not churn the goal revision: the gate reads
    # this disposition on every terminal turn while the worker is still running.
    comparable = {
        key: value
        for key, value in current_control.items()
        if key not in {"disposition_recorded_at", "disposition_goal_revision"}
    }
    if comparable == {
        key: value
        for key, value in control.items()
        if key not in {"disposition_recorded_at", "disposition_goal_revision"}
    }:
        return True
    harness["continuation_control"] = control
    mutated = _with_goal_harness(active_goal, harness)
    mutated["version"] = (_to_int(active_goal.get("version")) or 0) + 1
    mutated["updated_at"] = recorded_at
    store["active_goal"] = mutated
    store["updated_at"] = recorded_at
    _write_planning_store(config, store)
    flush_error = await _flush_with_concurrency_guard(
        _merge_context(_context),
        operation="record_goal_dependent_worker_wait",
        scope=scope_name,
        scope_key=scope_key,
    )
    return flush_error is None


async def record_goal_continuation_resume(
    *,
    goal_id: str,
    resume_event_id: str,
    goal_revision: int | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    _context: dict[str, Any] | None = None,
) -> bool:
    """Record the event that authorized one waiting-disposition resume.

    The finalization gate stays read-only; this durable marker is what stops the
    same Owner input or evidence event from waking the same goal twice.
    """

    event_id = coerce_optional_text(resume_event_id)
    if not event_id:
        return False
    _scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        "record_goal_continuation_resume",
        _context,
        scope="session",
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=None,
        selector=None,
    )
    if load_error or config is None or scope_key is None:
        return False
    store = _get_planning_store(config, scope_key)
    active_goal = store.get("active_goal") if _is_record(store.get("active_goal")) else None
    if not _is_record(active_goal) or coerce_optional_text(active_goal.get("goal_id")) != coerce_optional_text(goal_id):
        resolved = await _resolve_session_goal_scope_by_goal_id(
            context=_context,
            base_scope_key=scope_key,
            requested_goal_id=goal_id,
            session_id=session_id,
        )
        if resolved is None:
            return False
        config, scope_key, active_goal = resolved
        store = _get_planning_store(config, scope_key)
    if not _is_record(active_goal) or normalize_goal_status(active_goal.get("status")) != "active":
        return False

    harness = _goal_harness(active_goal)
    current_control = harness.get("continuation_control") if _is_record(harness.get("continuation_control")) else {}
    if current_control.get("state") not in {"waiting_for_owner", "waiting_for_evidence"}:
        # runnable/suspended dispositions do not deduplicate by event.
        return True
    control = clone_json_value(current_control)
    control["last_resume_event_id"] = event_id
    control["last_resume_goal_revision"] = (
        _to_int(goal_revision)
        if goal_revision is not None
        else (_to_int(current_control.get("disposition_goal_revision")) or 0)
    )
    control["resumed_at"] = _now_iso()
    harness["continuation_control"] = control
    mutated = _with_goal_harness(active_goal, harness)
    mutated["version"] = (_to_int(active_goal.get("version")) or 0) + 1
    mutated["updated_at"] = control["resumed_at"]
    store["active_goal"] = mutated
    store["updated_at"] = mutated["updated_at"]
    _write_planning_store(config, store)
    flush_error = await _flush_with_concurrency_guard(
        _merge_context(_context),
        operation="record_goal_continuation_resume",
        scope=scope_name,
        scope_key=scope_key,
    )
    return flush_error is None


__all__ = [
    "GOAL_CONTROL_ACTIONS",
    "GOAL_DISPOSITION_VALUES",
    "GOAL_STATUS_VALUES",
    "apply_goal_action",
    "normalize_goal_control_action",
    "record_goal_continuation_resume",
    "record_goal_dependent_worker_wait",
    "suspend_goal_continuation_control",
    "normalize_goal_status",
]
