from __future__ import annotations

"""Shared goal-harness contract and runtime-control helpers.

Durable goal state remains owned by the planning store / planning goal tool.
This module owns pure normalization for the embedded goal_harness document so
mutation, finalization, and continuation code share one contract shape.
"""

import hashlib
from typing import Any

from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

GOAL_HARNESS_METADATA_KEY = "goal_harness"
GOAL_CONTRACT_VERSION = 1
GOAL_CONTINUATION_CONTROL_STATES = frozenset(
    {
        "runnable",
        "suspended",
        "waiting_for_owner",
        "waiting_for_evidence",
    }
)
GOAL_WAITING_DISPOSITION_STATES = frozenset({"waiting_for_owner", "waiting_for_evidence"})
DEFAULT_GOAL_CLOSURE_POLICY_MODE = "evidence_based"
GOAL_CLOSURE_POLICY_MODES = frozenset(
    {
        "evidence_based",
        "user_ack",
        "diagnostic_wake_test",
        "autonomous",
    }
)


def _to_non_negative_int(value: Any, *, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def goal_objective_fingerprint(objective: Any) -> str:
    normalized = coerce_optional_text(objective) or ""
    return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def normalize_goal_closure_policy(value: Any) -> dict[str, Any]:
    """Return the canonical closure-policy shape."""

    source = value if isinstance(value, dict) else {}
    mode = (coerce_optional_text(source.get("mode")) or DEFAULT_GOAL_CLOSURE_POLICY_MODE).lower()
    if mode not in GOAL_CLOSURE_POLICY_MODES:
        mode = DEFAULT_GOAL_CLOSURE_POLICY_MODE

    criteria_source = source.get("completion_criteria")
    criteria = [
        text
        for item in (criteria_source if isinstance(criteria_source, list) else [])
        if (text := coerce_optional_text(item))
    ]
    requires_ack = bool(source.get("complete_requires_user_ack")) or mode in {
        "user_ack",
        "diagnostic_wake_test",
    }
    visible_receipt = bool(source.get("require_visible_receipt")) or mode in {
        "user_ack",
        "diagnostic_wake_test",
    }
    return {
        "mode": mode,
        "complete_requires_user_ack": requires_ack,
        "require_visible_receipt": visible_receipt,
        "completion_criteria": criteria,
    }


def normalize_goal_contract(
    value: Any,
    *,
    objective: Any,
    acceptance: Any = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Normalize a durable objective/acceptance baseline with stable criterion ids."""

    source = clone_json_value(value) if isinstance(value, dict) else {}
    raw_criteria = source.get("criteria") if isinstance(source.get("criteria"), list) else []
    criteria: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_criteria, start=1):
        if not isinstance(item, dict):
            continue
        text = coerce_optional_text(item.get("text"))
        if not text:
            continue
        criterion_id = coerce_optional_text(item.get("criterion_id")) or f"c{index}"
        if criterion_id in seen_ids:
            continue
        seen_ids.add(criterion_id)
        criterion: dict[str, Any] = {"criterion_id": criterion_id, "text": text}
        if bool(item.get("implicit")):
            criterion["implicit"] = True
        criteria.append(criterion)

    if not criteria:
        explicit = acceptance if isinstance(acceptance, list) else []
        for item in explicit:
            text = coerce_optional_text(item)
            if not text:
                continue
            criterion_id = f"c{len(criteria) + 1}"
            criteria.append({"criterion_id": criterion_id, "text": text})

    objective_text = coerce_optional_text(objective) or ""
    if not criteria:
        criteria = [
            {
                "criterion_id": "objective",
                "text": objective_text or "Satisfy the complete original objective without reducing its scope.",
                "implicit": True,
            }
        ]

    return {
        "contract_version": GOAL_CONTRACT_VERSION,
        "origin": coerce_optional_text(source.get("origin")) or coerce_optional_text(origin) or "explicit_set",
        "objective_fingerprint": goal_objective_fingerprint(objective_text),
        "criteria": criteria,
    }


def normalize_goal_blocked_audit(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    result: dict[str, Any] = {
        "consecutive_count": _to_non_negative_int(source.get("consecutive_count"), default=0),
    }
    blocker_signature = coerce_optional_text(source.get("blocker_signature"))
    if blocker_signature:
        result["blocker_signature"] = blocker_signature
    last_seen_at = coerce_optional_text(source.get("last_seen_at"))
    if last_seen_at:
        result["last_seen_at"] = last_seen_at
    return result


def normalize_goal_continuation_control(value: Any) -> dict[str, Any]:
    """Normalize the scheduling disposition that sits beside the durable goal status.

    The durable goal status stays ``active`` while this separate scheduling field
    decides whether a continuation wake is allowed: ``runnable`` (normal bounded
    continuation), ``suspended`` (runtime limit), or a waiting disposition that
    wakes only on the matching new event (``waiting_for_owner`` for a newer Owner
    input boundary, ``waiting_for_evidence`` for a newer durable evidence event).
    """

    source = value if isinstance(value, dict) else {}
    state = (coerce_optional_text(source.get("state")) or "runnable").lower()
    if state not in GOAL_CONTINUATION_CONTROL_STATES:
        state = "runnable"
    result: dict[str, Any] = {"state": state}
    for key in (
        "reason",
        "resume_condition",
        "suspended_at",
        "disposition_recorded_at",
        "disposition_recorded_execution_id",
        "disposition_evidence_source",
        "last_resume_event_id",
        "resumed_at",
    ):
        text = coerce_optional_text(source.get(key))
        if text:
            result[key] = text
    for key in (
        "last_cycle_index",
        "max_cycles",
        "token_budget",
        "observed_tokens_used",
        "disposition_goal_revision",
        "last_resume_goal_revision",
    ):
        if source.get(key) is not None:
            result[key] = _to_non_negative_int(source.get(key), default=0)
    # Which specific evidence a waiting disposition is waiting for. Kept as a
    # bounded text list so a ledger-sourced wait names its tickets durably.
    raw_waiting = source.get("waiting_ticket_ids")
    if isinstance(raw_waiting, (list, tuple)):
        waiting_ids = [
            text
            for text in (coerce_optional_text(item) for item in raw_waiting)
            if text
        ]
        if waiting_ids:
            result["waiting_ticket_ids"] = waiting_ids[:32]
    return result


def normalize_goal_harness_metadata(value: Any) -> dict[str, Any]:
    """Normalize the canonical goal_harness metadata subdocument."""

    source = clone_json_value(value) if isinstance(value, dict) else {}
    result: dict[str, Any] = {
        "closure_policy": normalize_goal_closure_policy(source.get("closure_policy")),
        "blocked_audit": normalize_goal_blocked_audit(source.get("blocked_audit")),
        "continuation_control": normalize_goal_continuation_control(source.get("continuation_control")),
    }
    if isinstance(source.get("contract"), dict):
        # Objective-aware normalization is performed by goal_contract_from_goal or
        # the planning mutation owner. Preserve the durable document here.
        result["contract"] = clone_json_value(source["contract"])
    for key in ("terminal_receipt", "block_receipt", "limit_receipt", "abandonment_receipt"):
        if isinstance(source.get(key), dict):
            result[key] = clone_json_value(source[key])
    declared_execution_id = coerce_optional_text(source.get("declared_execution_id"))
    if declared_execution_id:
        result["declared_execution_id"] = declared_execution_id
    return result


def normalize_goal_metadata(value: Any) -> dict[str, Any]:
    """Normalize a goal metadata dict and ensure the goal_harness owner exists."""

    metadata = clone_json_value(value) if isinstance(value, dict) else {}
    metadata[GOAL_HARNESS_METADATA_KEY] = normalize_goal_harness_metadata(
        metadata.get(GOAL_HARNESS_METADATA_KEY)
    )
    return metadata


def goal_harness_from_goal(goal: Any) -> dict[str, Any]:
    if not isinstance(goal, dict):
        return normalize_goal_harness_metadata(None)
    metadata = goal.get("metadata") if isinstance(goal.get("metadata"), dict) else {}
    return normalize_goal_harness_metadata(metadata.get(GOAL_HARNESS_METADATA_KEY))


def goal_closure_policy_from_goal(goal: Any) -> dict[str, Any]:
    return goal_harness_from_goal(goal)["closure_policy"]


def goal_contract_from_goal(goal: Any) -> dict[str, Any]:
    source = goal if isinstance(goal, dict) else {}
    harness = goal_harness_from_goal(source)
    policy = harness.get("closure_policy") if isinstance(harness.get("closure_policy"), dict) else {}
    fallback = policy.get("completion_criteria") if isinstance(policy.get("completion_criteria"), list) else []
    contract = harness.get("contract") if isinstance(harness.get("contract"), dict) else None
    return normalize_goal_contract(
        contract,
        objective=source.get("objective"),
        acceptance=fallback,
        origin="legacy_lazy_upgrade" if contract is None else None,
    )


def stable_goal_wake_event_id(
    *,
    reviewed_execution_id: Any,
    goal_id: Any,
    cycle_index: Any,
) -> str:
    reviewed = coerce_optional_text(reviewed_execution_id) or "unknown_execution"
    goal = coerce_optional_text(goal_id) or "active_goal"
    cycle = _to_non_negative_int(cycle_index, default=1) or 1
    return f"goal_continue:{reviewed}:{goal}:{cycle}"


__all__ = [
    "DEFAULT_GOAL_CLOSURE_POLICY_MODE",
    "GOAL_CLOSURE_POLICY_MODES",
    "GOAL_CONTINUATION_CONTROL_STATES",
    "GOAL_CONTRACT_VERSION",
    "GOAL_HARNESS_METADATA_KEY",
    "GOAL_WAITING_DISPOSITION_STATES",
    "goal_closure_policy_from_goal",
    "goal_contract_from_goal",
    "goal_harness_from_goal",
    "goal_objective_fingerprint",
    "normalize_goal_blocked_audit",
    "normalize_goal_closure_policy",
    "normalize_goal_continuation_control",
    "normalize_goal_contract",
    "normalize_goal_harness_metadata",
    "normalize_goal_metadata",
    "stable_goal_wake_event_id",
]
