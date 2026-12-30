"""Canonical decision-continuity record normalization.

Decision records share PlanningScope durability with plans/goals, but remain a
separate semantic surface.  They preserve an AI's evidence-backed technical
judgment while keeping Owner governance state independent from epistemic state.
"""

from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from kait_os_main.utils.json_utils import clone_json_value
from kait_os_main.utils.text_coercion import coerce_optional_text

from .common import _is_record, _to_int

DECISION_RECORD_SCHEMA = "kait.decision_record.v1"
DECISION_EPISTEMIC_STATES = frozenset({"supported", "challenged", "refuted"})
DECISION_GOVERNANCE_STATES = frozenset({"proposed", "approved", "deferred", "vetoed"})
DECISION_CHALLENGE_TYPES = frozenset({"pressure_only", "counterevidence", "new_risk", "priority_change"})
DECISION_ACTIONS = ("get", "declare", "challenge", "revise", "govern", "archive")

DECISION_MAX_ACTIVE = 32
DECISION_MAX_ARCHIVED = 100
DECISION_MAX_EVENTS_PER_STREAM = 50


def _stable_decision_uuid(kind: str, *parts: Any) -> str:
    normalized_parts = [(coerce_optional_text(part) or "") for part in parts]
    name = "\x1f".join([DECISION_RECORD_SCHEMA, kind, *normalized_parts])
    return str(uuid5(NAMESPACE_URL, name))


def normalize_decision_text_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    normalized: list[str] = []
    for item in value:
        text = coerce_optional_text(item)
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def normalize_decision_refs(value: Any) -> list[str]:
    return normalize_decision_text_list(value)


def build_decision_basis(value: Any) -> list[dict[str, str]]:
    items = normalize_decision_text_list(value)
    return [{"basis_id": str(uuid4()), "text": item} for item in items]


def normalize_decision_basis(value: Any, *, decision_id: str | None = None) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    stable_owner = coerce_optional_text(decision_id) or "legacy-decision"
    for index, item in enumerate(value):
        if isinstance(item, str):
            text = coerce_optional_text(item)
            basis_id = None
        elif _is_record(item):
            text = coerce_optional_text(item.get("text")) or coerce_optional_text(item.get("basis"))
            basis_id = coerce_optional_text(item.get("basis_id"))
        else:
            continue
        if not text:
            continue
        if not basis_id or basis_id in seen_ids:
            basis_id = _stable_decision_uuid("basis", stable_owner, index, text)
            collision_index = 0
            while basis_id in seen_ids:
                collision_index += 1
                basis_id = _stable_decision_uuid("basis", stable_owner, index, collision_index, text)
        seen_ids.add(basis_id)
        normalized.append({"basis_id": basis_id, "text": text})
    return normalized


def _normalize_event_history(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not _is_record(item):
            continue
        event = clone_json_value(item)
        event_id = coerce_optional_text(event.get("event_id"))
        if event_id:
            event["event_id"] = event_id
        normalized.append(event)
    return normalized[-DECISION_MAX_EVENTS_PER_STREAM:]


def normalize_decision_entry(value: Any) -> dict[str, Any] | None:
    if not _is_record(value):
        return None
    claim = coerce_optional_text(value.get("claim"))
    conclusion = coerce_optional_text(value.get("conclusion"))
    if not claim or not conclusion:
        return None

    epistemic_state = (coerce_optional_text(value.get("epistemic_state")) or "supported").lower()
    if epistemic_state not in DECISION_EPISTEMIC_STATES:
        epistemic_state = "supported"
    governance_state = (coerce_optional_text(value.get("governance_state")) or "proposed").lower()
    if governance_state not in DECISION_GOVERNANCE_STATES:
        governance_state = "proposed"

    decision_id = coerce_optional_text(value.get("decision_id")) or _stable_decision_uuid("decision", claim)
    normalized: dict[str, Any] = {
        "schema": DECISION_RECORD_SCHEMA,
        "decision_id": decision_id,
        "claim": claim,
        "conclusion": conclusion,
        "basis": normalize_decision_basis(value.get("basis"), decision_id=decision_id),
        "evidence_refs": normalize_decision_refs(value.get("evidence_refs")),
        "falsifiers": normalize_decision_text_list(value.get("falsifiers")),
        "epistemic_state": epistemic_state,
        "governance_state": governance_state,
        "version": max(1, _to_int(value.get("version")) or 1),
        "created_at": coerce_optional_text(value.get("created_at")),
        "updated_at": coerce_optional_text(value.get("updated_at")),
        "challenge_history": _normalize_event_history(value.get("challenge_history")),
        "revision_history": _normalize_event_history(value.get("revision_history")),
        "governance_history": _normalize_event_history(value.get("governance_history")),
    }
    for field in ("declared_by_ai_instance_id", "last_updated_by_ai_instance_id"):
        text = coerce_optional_text(value.get(field))
        if text:
            normalized[field] = text
    return normalized


def normalize_archived_decisions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    archived: list[dict[str, Any]] = []
    for item in value:
        if not _is_record(item):
            continue
        decision = normalize_decision_entry(item.get("decision")) or normalize_decision_entry(item)
        if decision is None:
            continue
        archived_at = coerce_optional_text(item.get("archived_at"))
        reason = coerce_optional_text(item.get("reason")) or "archived"
        entry: dict[str, Any] = {
            "archive_id": coerce_optional_text(item.get("archive_id"))
            or _stable_decision_uuid("archive", decision["decision_id"], archived_at, reason),
            "archived_at": archived_at,
            "reason": reason,
            "decision_id": decision["decision_id"],
            "claim": decision["claim"],
            "conclusion": decision["conclusion"],
            "decision": decision,
        }
        refs = normalize_decision_refs(item.get("refs"))
        if refs:
            entry["refs"] = refs
        archived.append(entry)
    return archived[-DECISION_MAX_ARCHIVED:]


__all__ = [
    "DECISION_ACTIONS",
    "DECISION_CHALLENGE_TYPES",
    "DECISION_EPISTEMIC_STATES",
    "DECISION_GOVERNANCE_STATES",

    "DECISION_MAX_ACTIVE",
    "DECISION_MAX_ARCHIVED",
    "DECISION_MAX_EVENTS_PER_STREAM",
    "DECISION_RECORD_SCHEMA",
    "build_decision_basis",
    "normalize_archived_decisions",
    "normalize_decision_basis",
    "normalize_decision_entry",
    "normalize_decision_refs",
    "normalize_decision_text_list",
]
