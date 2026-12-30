"""Dedicated evidence-gated decision-continuity tool surface."""

from __future__ import annotations

from functools import wraps
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload
from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import (
    _error,
    _flush_with_concurrency_guard,
    _is_record,
    _now_iso,
    _structured_planning_error,
    _to_int,
)
from .decision_contract import (
    DECISION_ACTIONS,
    DECISION_CHALLENGE_TYPES,
    DECISION_GOVERNANCE_STATES,
    DECISION_MAX_ACTIVE,
    DECISION_MAX_ARCHIVED,
    DECISION_MAX_EVENTS_PER_STREAM,
    DECISION_RECORD_SCHEMA,
    build_decision_basis,
    normalize_decision_refs,
    normalize_decision_text_list,
)
from .scope import _extract_bindings, _get_planning_store, _load_scope_entry, _merge_context, _write_planning_store

_MAX_ACTIVE_DECISIONS = DECISION_MAX_ACTIVE
_MAX_ARCHIVED_DECISIONS = DECISION_MAX_ARCHIVED
_MAX_DECISION_EVENTS_PER_STREAM = DECISION_MAX_EVENTS_PER_STREAM

_ACTION_FIELDS: dict[str, frozenset[str]] = {
    "get": frozenset({"action", "id", "view", "include_archived"}),
    "declare": frozenset({"action", "claim", "conclusion", "basis", "falsifiers", "evidence_refs"}),
    "challenge": frozenset(
        {"action", "id", "challenge_type", "summary", "evidence", "epistemic_outcome", "refs", "if_version"}
    ),
    "revise": frozenset(
        {
            "action",
            "id",
            "new_conclusion",
            "new_evidence",
            "invalidated_basis_ids",
            "replacement_basis",
            "falsifiers",
            "evidence_refs",
            "if_version",
        }
    ),
    "govern": frozenset({"action", "id", "governance_state", "reason", "refs", "if_version"}),
    "archive": frozenset({"action", "id", "reason", "refs", "if_version"}),
}


def _decision_validation_error(
    action: str,
    *,
    code: str,
    message: str,
    detail: Any = None,
    hint: str | None = None,
) -> dict[str, Any]:
    payload = _structured_planning_error(
        "decision",
        code=code,
        message=message,
        detail=detail,
        retryable=False,
        error_type="validation_error",
        hint=hint,
    )
    payload["action"] = action
    payload["canonical_action"] = action
    return payload


def _normalize_action(value: Any) -> str:
    return (coerce_optional_text(value) or "get").lower()


def _validate_public_request(action: str, params: dict[str, Any]) -> dict[str, Any] | None:
    if action not in DECISION_ACTIONS:
        return _decision_validation_error(
            action,
            code="decision_unsupported_action",
            message=f"unsupported decision action: {action}",
            detail={"allowed_actions": list(DECISION_ACTIONS)},
        )
    allowed = _ACTION_FIELDS[action]
    unexpected = sorted(key for key, value in params.items() if key not in allowed and value is not None)
    if unexpected:
        return _decision_validation_error(
            action,
            code="decision_invalid_action_params",
            message=f"action={action} received unsupported field(s): {', '.join(unexpected)}.",
            detail={"unexpected_fields": unexpected, "allowed_fields": sorted(allowed - {"action"})},
        )
    view = coerce_optional_text(params.get("view"))
    if view and view not in {"full", "summary"}:
        return _decision_validation_error(
            action,
            code="decision_invalid_view",
            message="view must be one of full or summary.",
            detail={"view": view, "allowed_values": ["full", "summary"]},
        )
    return None


def _append_event(decision: dict[str, Any], stream: str, event: dict[str, Any]) -> None:
    history = decision.get(stream) if isinstance(decision.get(stream), list) else []
    history = clone_json_value(history)
    history.append(event)
    decision[stream] = history[-_MAX_DECISION_EVENTS_PER_STREAM:]


def _find_active_decision(
    active_decisions: list[dict[str, Any]],
    decision_id: Any,
) -> tuple[int | None, dict[str, Any] | None]:
    requested_id = coerce_optional_text(decision_id)
    if not requested_id:
        return None, None
    for index, item in enumerate(active_decisions):
        if coerce_optional_text(item.get("decision_id")) == requested_id:
            return index, item
    return None, None


def _version_guard(action: str, decision: dict[str, Any], if_version: Any) -> dict[str, Any] | None:
    if if_version is None:
        return None
    expected = _to_int(if_version)
    current = _to_int(decision.get("version")) or 1
    if expected is None or expected != current:
        return _decision_validation_error(
            action,
            code="decision_version_mismatch",
            message=f"decision version mismatch: expected {expected}, current {current}",
            detail={"expected_version": expected, "current_version": current},
            hint="Fetch the active decision and retry against its current version.",
        )
    return None


def _decision_summary(decision: dict[str, Any] | None) -> str:
    if not _is_record(decision):
        return "decision=none"
    return (
        f"decision={decision.get('decision_id')} "
        f"epistemic={decision.get('epistemic_state')} "
        f"governance={decision.get('governance_state')} "
        f"version={decision.get('version')} claim={decision.get('claim')}"
    )


def _decision_response(
    *,
    action: str,
    scope_key: str | None,
    decision: dict[str, Any] | None,
    found: bool,
    message: str,
    include_body: bool,
    events: list[str] | None = None,
    changed: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    archived_decisions: list[dict[str, Any]] | None = None,
    noop: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "success": True,
        "operation": f"{action}_decision",
        "action": action,
        "canonical_action": action,
        "scope": "session",
        "scope_key": scope_key,
        "found": found,
        "decision_id": coerce_optional_text(decision.get("decision_id")) if _is_record(decision) else None,
        "epistemic_state": coerce_optional_text(decision.get("epistemic_state")) if _is_record(decision) else None,
        "governance_state": coerce_optional_text(decision.get("governance_state")) if _is_record(decision) else None,
        "version": _to_int(decision.get("version")) if _is_record(decision) else None,
        "summary": _decision_summary(decision),
        "message": message,
        "decision_included": bool(include_body and _is_record(decision)),
    }
    if include_body and _is_record(decision):
        payload["decision"] = clone_json_value(decision)
    if decisions is not None:
        payload["decisions"] = clone_json_value(decisions)
        payload["decision_count"] = len(decisions)
    if archived_decisions is not None:
        payload["archived_decisions"] = clone_json_value(archived_decisions)
        payload["archived_decision_count"] = len(archived_decisions)
    if events:
        payload["events"] = events
    if changed:
        payload["changed"] = changed
    if noop:
        payload["noop"] = True
    return {key: value for key, value in payload.items() if value is not None}


def _archive_snapshot(decision: dict[str, Any], *, reason: str, refs: list[str]) -> dict[str, Any]:
    archived_at = _now_iso()
    snapshot: dict[str, Any] = {
        "archive_id": str(uuid4()),
        "archived_at": archived_at,
        "reason": reason,
        "decision_id": decision["decision_id"],
        "claim": decision["claim"],
        "conclusion": decision["conclusion"],
        "decision": clone_json_value(decision),
    }
    if refs:
        snapshot["refs"] = refs
    return snapshot


def _project_public_decision_result(func):
    @wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = await func(*args, **kwargs)
        if not isinstance(result, dict):
            return result
        if result.get("success") is False or result.get("ok") is False:
            projected = project_tool_result_public_payload(result)
            return projected if isinstance(projected, dict) else result
        return result

    return wrapper


@_project_public_decision_result
async def decision(
    action: str | None = None,
    id: str | None = None,
    claim: str | None = None,
    conclusion: str | None = None,
    basis: list[str] | None = None,
    falsifiers: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    challenge_type: str | None = None,
    summary: str | None = None,
    evidence: list[str] | None = None,
    epistemic_outcome: str | None = None,
    refs: list[str] | None = None,
    new_conclusion: str | None = None,
    new_evidence: list[str] | None = None,
    invalidated_basis_ids: list[str] | None = None,
    replacement_basis: list[str] | None = None,
    governance_state: str | None = None,
    reason: str | None = None,
    view: str | None = None,
    include_archived: bool | None = None,
    if_version: int | None = None,
    session_id: str | None = None,
    ai_instance_id: str | None = None,
    execution_id: str | None = None,
    _context: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Persist and gate evidence-backed technical decisions in base session scope."""

    resolved_action = _normalize_action(action)
    params = {
        "action": resolved_action,
        "id": id,
        "claim": claim,
        "conclusion": conclusion,
        "basis": basis,
        "falsifiers": falsifiers,
        "evidence_refs": evidence_refs,
        "challenge_type": challenge_type,
        "summary": summary,
        "evidence": evidence,
        "epistemic_outcome": epistemic_outcome,
        "refs": refs,
        "new_conclusion": new_conclusion,
        "new_evidence": new_evidence,
        "invalidated_basis_ids": invalidated_basis_ids,
        "replacement_basis": replacement_basis,
        "governance_state": governance_state,
        "reason": reason,
        "view": view,
        "include_archived": include_archived,
        "if_version": if_version,
        **kwargs,
    }
    validation_error = _validate_public_request(resolved_action, params)
    if validation_error:
        return validation_error

    operation = "get_decision" if resolved_action == "get" else f"{resolved_action}_decision"
    _scope_entry, config, load_error, scope_name, scope_key = await _load_scope_entry(
        operation,
        _context,
        scope="session",
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=None,
    )
    if load_error:
        return load_error
    if scope_name != "session" or scope_key is None:
        return _error(operation, "failed to resolve base session scope")
    if config is None:
        return _decision_response(
            action=resolved_action,
            scope_key=scope_key,
            decision=None,
            found=False,
            message="No active decision is declared for this session.",
            include_body=False,
            decisions=[] if resolved_action == "get" and not id else None,
            archived_decisions=[] if resolved_action == "get" and include_archived else None,
        )

    store = _get_planning_store(config, scope_key)
    active_decisions = store.get("active_decisions") if isinstance(store.get("active_decisions"), list) else []
    active_decisions = clone_json_value(active_decisions)
    archived_decisions = store.get("archived_decisions") if isinstance(store.get("archived_decisions"), list) else []
    archived_decisions = clone_json_value(archived_decisions)
    resolved_view = (coerce_optional_text(view) or ("full" if resolved_action == "get" else "summary")).lower()

    if resolved_action == "get":
        if id:
            _index, selected = _find_active_decision(active_decisions, id)
            if selected is None and include_archived:
                for archive in reversed(archived_decisions):
                    archived = archive.get("decision") if _is_record(archive.get("decision")) else None
                    if _is_record(archived) and coerce_optional_text(archived.get("decision_id")) == coerce_optional_text(id):
                        selected = archived
                        break
            return _decision_response(
                action=resolved_action,
                scope_key=scope_key,
                decision=selected,
                found=selected is not None,
                message="Fetched the requested decision." if selected else "No decision matches the requested id.",
                include_body=resolved_view == "full",
            )
        summaries = [
            {
                "decision_id": item.get("decision_id"),
                "claim": item.get("claim"),
                "conclusion": item.get("conclusion"),
                "epistemic_state": item.get("epistemic_state"),
                "governance_state": item.get("governance_state"),
                "version": item.get("version"),
                "updated_at": item.get("updated_at"),
            }
            for item in active_decisions
        ]
        return _decision_response(
            action=resolved_action,
            scope_key=scope_key,
            decision=active_decisions[-1] if active_decisions else None,
            found=bool(active_decisions),
            message="Fetched active session decisions." if active_decisions else "No active decision is declared for this session.",
            include_body=False,
            decisions=active_decisions if resolved_view == "full" else summaries,
            archived_decisions=archived_decisions if include_archived and resolved_view == "full" else (
                [
                    {
                        "archive_id": item.get("archive_id"),
                        "decision_id": item.get("decision_id"),
                        "claim": item.get("claim"),
                        "conclusion": item.get("conclusion"),
                        "reason": item.get("reason"),
                        "archived_at": item.get("archived_at"),
                    }
                    for item in archived_decisions
                ]
                if include_archived
                else None
            ),
        )

    merged_context = _merge_context(_context)
    bindings = _extract_bindings(merged_context, ai_instance_id=ai_instance_id)
    actor_ai_id = bindings.get("ai_instance_id")
    now = _now_iso()

    if resolved_action == "declare":
        resolved_claim = coerce_optional_text(claim)
        resolved_conclusion = coerce_optional_text(conclusion)
        resolved_basis = normalize_decision_text_list(basis)
        resolved_falsifiers = normalize_decision_text_list(falsifiers)
        if not resolved_claim or not resolved_conclusion or not resolved_basis or not resolved_falsifiers:
            return _decision_validation_error(
                resolved_action,
                code="decision_missing_declaration_contract",
                message="declare requires claim, conclusion, non-empty basis, and non-empty falsifiers.",
                detail={"required_fields": ["claim", "conclusion", "basis", "falsifiers"]},
            )
        for active in active_decisions:
            if coerce_optional_text(active.get("claim")) == resolved_claim:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_claim_already_active",
                    message="An active decision already owns this claim; use challenge, revise, govern, or archive instead of overwriting it.",
                    detail={"decision_id": active.get("decision_id"), "version": active.get("version")},
                )
        if len(active_decisions) >= _MAX_ACTIVE_DECISIONS:
            return _decision_validation_error(
                resolved_action,
                code="decision_active_limit_reached",
                message="Active decision limit reached; archive an inactive judgment before declaring another.",
                detail={"limit": _MAX_ACTIVE_DECISIONS},
            )
        next_decision: dict[str, Any] = {
            "schema": DECISION_RECORD_SCHEMA,
            "decision_id": str(uuid4()),
            "claim": resolved_claim,
            "conclusion": resolved_conclusion,
            "basis": build_decision_basis(resolved_basis),
            "evidence_refs": normalize_decision_refs(evidence_refs),
            "falsifiers": resolved_falsifiers,
            "epistemic_state": "supported",
            "governance_state": "proposed",
            "version": 1,
            "created_at": now,
            "updated_at": now,
            "challenge_history": [],
            "revision_history": [],
            "governance_history": [],
        }
        if actor_ai_id:
            next_decision["declared_by_ai_instance_id"] = actor_ai_id
            next_decision["last_updated_by_ai_instance_id"] = actor_ai_id
        active_decisions.append(next_decision)
        store["active_decisions"] = active_decisions
        store["updated_at"] = now
        _write_planning_store(config, store)
        flush_error = await _flush_with_concurrency_guard(
            merged_context, operation=operation, scope="session", scope_key=scope_key
        )
        if flush_error:
            return flush_error
        return _decision_response(
            action=resolved_action,
            scope_key=scope_key,
            decision=next_decision,
            found=True,
            message="Declared an evidence-backed technical decision.",
            include_body=False,
            events=["decision_declared"],
            changed={"decision_id_changed": True, "epistemic_state": "supported", "governance_state": "proposed"},
        )

    decision_index, active_decision = _find_active_decision(active_decisions, id)
    if active_decision is None or decision_index is None:
        return _decision_validation_error(
            resolved_action,
            code="decision_not_found",
            message="No active decision matches the requested id.",
            detail={"decision_id": coerce_optional_text(id)},
            hint="Fetch active decisions first with decision(action='get').",
        )
    guard_error = _version_guard(resolved_action, active_decision, if_version)
    if guard_error:
        return guard_error

    current = clone_json_value(active_decision)
    next_decision = clone_json_value(active_decision)

    if resolved_action == "challenge":
        resolved_type = (coerce_optional_text(challenge_type) or "").lower()
        resolved_summary = coerce_optional_text(summary)
        resolved_evidence = normalize_decision_text_list(evidence)
        resolved_refs = normalize_decision_refs(refs)
        if resolved_type not in DECISION_CHALLENGE_TYPES or not resolved_summary:
            return _decision_validation_error(
                resolved_action,
                code="decision_invalid_challenge",
                message="challenge requires challenge_type and summary.",
                detail={"allowed_challenge_types": sorted(DECISION_CHALLENGE_TYPES)},
            )
        previous_epistemic = next_decision["epistemic_state"]
        previous_governance = next_decision["governance_state"]
        outcome = (coerce_optional_text(epistemic_outcome) or "challenged").lower()
        if resolved_type == "pressure_only":
            if resolved_evidence or epistemic_outcome is not None:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_pressure_cannot_change_epistemic_state",
                    message="pressure_only may record wording or disagreement, but cannot submit evidence or change epistemic state.",
                    detail={"epistemic_state": previous_epistemic, "governance_state": previous_governance},
                )
        elif resolved_type == "priority_change":
            if epistemic_outcome is not None:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_priority_change_is_governance_only",
                    message="priority_change cannot change epistemic state; use govern to record the Owner's execution disposition.",
                )
        else:
            if not resolved_evidence:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_challenge_requires_evidence",
                    message=f"challenge_type={resolved_type} requires non-empty evidence.",
                    detail={"required_fields": ["evidence"]},
                )
            if outcome not in {"challenged", "refuted"}:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_invalid_epistemic_outcome",
                    message="Evidence-bearing challenges may set epistemic_outcome to challenged or refuted.",
                    detail={"allowed_values": ["challenged", "refuted"]},
                )
            next_decision["epistemic_state"] = outcome
        event = {
            "event_id": str(uuid4()),
            "at": now,
            "challenge_type": resolved_type,
            "summary": resolved_summary,
            "evidence": resolved_evidence,
            "refs": resolved_refs,
            "previous_epistemic_state": previous_epistemic,
            "next_epistemic_state": next_decision["epistemic_state"],
            "governance_state_unchanged": previous_governance,
        }
        _append_event(next_decision, "challenge_history", event)
        event_name = "decision_pressure_recorded" if resolved_type == "pressure_only" else "decision_challenged"
        changed = {
            "challenge_recorded": True,
            "conclusion_unchanged": True,
            "governance_state_unchanged": True,
            "epistemic_state": next_decision["epistemic_state"],
        }
        message = (
            "Recorded pressure without changing the technical conclusion or either state."
            if resolved_type == "pressure_only"
            else "Recorded the challenge without silently revising the conclusion."
        )

    elif resolved_action == "revise":
        resolved_conclusion = coerce_optional_text(new_conclusion)
        resolved_evidence = normalize_decision_text_list(new_evidence)
        invalidated_ids = normalize_decision_text_list(invalidated_basis_ids)
        if not resolved_conclusion or not resolved_evidence or not invalidated_ids:
            return _decision_validation_error(
                resolved_action,
                code="decision_revision_delta_required",
                message="revise requires new_conclusion, non-empty new_evidence, and non-empty invalidated_basis_ids.",
                detail={"required_fields": ["new_conclusion", "new_evidence", "invalidated_basis_ids"]},
            )

        if resolved_conclusion == coerce_optional_text(current.get("conclusion")):
            return _decision_validation_error(
                resolved_action,
                code="decision_revision_conclusion_unchanged",
                message="revise requires a conclusion that differs from the currently recorded conclusion.",
                detail={"current_conclusion": current.get("conclusion")},
                hint="Use challenge to record evidence or pressure that does not yet justify changing the conclusion.",
            )
        current_basis = next_decision.get("basis") if isinstance(next_decision.get("basis"), list) else []
        current_basis_ids = {coerce_optional_text(item.get("basis_id")) for item in current_basis if _is_record(item)}
        unknown_ids = sorted(basis_id for basis_id in invalidated_ids if basis_id not in current_basis_ids)
        if unknown_ids:
            return _decision_validation_error(
                resolved_action,
                code="decision_invalidated_basis_not_found",
                message="Every invalidated_basis_id must identify a currently active basis item.",
                detail={"unknown_basis_ids": unknown_ids, "available_basis_ids": sorted(item for item in current_basis_ids if item)},
            )
        retained_basis = [item for item in current_basis if coerce_optional_text(item.get("basis_id")) not in set(invalidated_ids)]
        replacement_text = normalize_decision_text_list(replacement_basis) or resolved_evidence
        next_basis = [*retained_basis, *build_decision_basis(replacement_text)]
        if not next_basis:
            return _decision_validation_error(
                resolved_action,
                code="decision_revision_basis_empty",
                message="A revised decision must retain or introduce at least one active basis item.",
            )
        revision_event = {
            "event_id": str(uuid4()),
            "at": now,
            "previous_conclusion": current["conclusion"],
            "new_conclusion": resolved_conclusion,
            "previous_epistemic_state": current["epistemic_state"],
            "new_epistemic_state": "supported",
            "new_evidence": resolved_evidence,
            "invalidated_basis_ids": invalidated_ids,
            "invalidated_basis": [item for item in current_basis if coerce_optional_text(item.get("basis_id")) in set(invalidated_ids)],
            "evidence_refs": normalize_decision_refs(evidence_refs),
        }
        next_decision["conclusion"] = resolved_conclusion
        next_decision["basis"] = next_basis
        next_decision["epistemic_state"] = "supported"
        if falsifiers is not None:
            resolved_falsifiers = normalize_decision_text_list(falsifiers)
            if not resolved_falsifiers:
                return _decision_validation_error(
                    resolved_action,
                    code="decision_revision_falsifiers_empty",
                    message="When provided, falsifiers must contain at least one reconsideration condition.",
                )
            next_decision["falsifiers"] = resolved_falsifiers
        next_decision["evidence_refs"] = list(
            dict.fromkeys([*normalize_decision_refs(next_decision.get("evidence_refs")), *normalize_decision_refs(evidence_refs)])
        )
        _append_event(next_decision, "revision_history", revision_event)
        event_name = "decision_revised"
        changed = {
            "conclusion_changed": current["conclusion"] != resolved_conclusion,
            "invalidated_basis_count": len(invalidated_ids),
            "new_evidence_count": len(resolved_evidence),
            "epistemic_state": "supported",
            "governance_state_unchanged": True,
        }
        message = "Revised the conclusion with an explicit evidence delta and invalidated prior basis."

    elif resolved_action == "govern":
        next_governance = (coerce_optional_text(governance_state) or "").lower()
        resolved_reason = coerce_optional_text(reason)
        if next_governance not in DECISION_GOVERNANCE_STATES or not resolved_reason:
            return _decision_validation_error(
                resolved_action,
                code="decision_invalid_governance_transition",
                message="govern requires governance_state and reason.",
                detail={"allowed_governance_states": sorted(DECISION_GOVERNANCE_STATES)},
            )
        previous_governance = next_decision["governance_state"]
        event = {
            "event_id": str(uuid4()),
            "at": now,
            "previous_governance_state": previous_governance,
            "new_governance_state": next_governance,
            "reason": resolved_reason,
            "refs": normalize_decision_refs(refs),
            "epistemic_state_unchanged": next_decision["epistemic_state"],
            "conclusion_unchanged": next_decision["conclusion"],
        }
        if previous_governance == next_governance:
            return _decision_response(
                action=resolved_action,
                scope_key=scope_key,
                decision=next_decision,
                found=True,
                message="Requested governance state is already applied.",
                include_body=False,
                noop=True,
            )
        next_decision["governance_state"] = next_governance
        _append_event(next_decision, "governance_history", event)
        event_name = "decision_governance_changed"
        changed = {
            "governance_state": next_governance,
            "epistemic_state_unchanged": True,
            "conclusion_unchanged": True,
        }
        message = "Recorded the Owner execution disposition without changing the technical judgment."

    elif resolved_action == "archive":
        resolved_reason = coerce_optional_text(reason)
        if not resolved_reason:
            return _decision_validation_error(
                resolved_action,
                code="decision_archive_reason_required",
                message="archive requires reason.",
            )
        snapshot = _archive_snapshot(current, reason=resolved_reason, refs=normalize_decision_refs(refs))
        archived_decisions.append(snapshot)
        archived_decisions = archived_decisions[-_MAX_ARCHIVED_DECISIONS:]
        del active_decisions[decision_index]
        store["active_decisions"] = active_decisions
        store["archived_decisions"] = archived_decisions
        store["updated_at"] = now
        _write_planning_store(config, store)
        flush_error = await _flush_with_concurrency_guard(
            merged_context, operation=operation, scope="session", scope_key=scope_key
        )
        if flush_error:
            return flush_error
        return _decision_response(
            action=resolved_action,
            scope_key=scope_key,
            decision=current,
            found=False,
            message="Archived the decision with its complete continuity history.",
            include_body=False,
            events=["decision_archived"],
            changed={"active_decision_removed": True, "archived_decision_count": len(archived_decisions)},
        )
    else:
        return _decision_validation_error(
            resolved_action,
            code="decision_unsupported_action",
            message=f"unsupported decision action: {resolved_action}",
        )

    next_decision["version"] = (_to_int(current.get("version")) or 1) + 1
    next_decision["updated_at"] = now
    if actor_ai_id:
        next_decision["last_updated_by_ai_instance_id"] = actor_ai_id
    active_decisions[decision_index] = next_decision
    store["active_decisions"] = active_decisions
    store["updated_at"] = now
    _write_planning_store(config, store)
    flush_error = await _flush_with_concurrency_guard(
        merged_context, operation=operation, scope="session", scope_key=scope_key
    )
    if flush_error:
        return flush_error
    return _decision_response(
        action=resolved_action,
        scope_key=scope_key,
        decision=next_decision,
        found=True,
        message=message,
        include_body=False,
        events=[event_name],
        changed=changed,
    )


__all__ = ["decision"]
