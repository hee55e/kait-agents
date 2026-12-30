"""Canonical per-session tool-authorization overlay.

A session document is sparse: no matching rule means inherit the authenticated
Owner's account policy.  It never bypasses runtime, tenant, identity, ownership,
schema, or handler-local hard-deny authorities enforced by the Tool Execution Gate.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from kait_os_main.core.permissions.authorization_policy_document import (
    AUTHORIZATION_EFFECTS,
    AuthorizationPolicyDocumentError,
    build_authorization_snapshot,
    normalize_authorization_document,
    policy_rule_scope_name,
    resolve_authorization_rule,
)

SESSION_AUTHORIZATION_DOCUMENT_SCHEMA = "kait.session-tool-authorization.v1"
SESSION_AUTHORIZATION_DOCUMENT_VERSION = 1

_DOCUMENT_KEYS = frozenset(
    {
        "schema",
        "schema_version",
        "revision",
        "rules",
        "digest",
        "updated_at",
        "updated_by_user_id",
    }
)
_RULE_KEYS = frozenset({"connector_instance_id", "tool_name", "action", "effect"})


def _canonical_text(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthorizationPolicyDocumentError(f"invalid_{field}", f"{field} must be a non-empty string")
    return value.strip().lower()


def _canonical_uuid(value: Any, *, field: str) -> str:
    try:
        return str(UUID(str(value).strip()))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AuthorizationPolicyDocumentError(f"invalid_{field}", f"{field} must be a UUID string") from exc


def _canonical_effect(value: Any) -> str:
    effect = _canonical_text(value, field="effect")
    if effect not in AUTHORIZATION_EFFECTS:
        raise AuthorizationPolicyDocumentError("invalid_effect", "effect must be one of allow, ask, deny")
    return effect


def _normalize_rule(raw_rule: Any) -> dict[str, Any]:
    if not isinstance(raw_rule, dict):
        raise AuthorizationPolicyDocumentError("invalid_rule", "each rule must be an object")
    unknown = sorted(set(raw_rule) - _RULE_KEYS)
    if unknown:
        raise AuthorizationPolicyDocumentError("unknown_rule_field", ",".join(unknown))

    normalized: dict[str, Any] = {}
    if raw_rule.get("connector_instance_id") is not None:
        normalized["connector_instance_id"] = _canonical_uuid(
            raw_rule.get("connector_instance_id"),
            field="connector_instance_id",
        )
    if raw_rule.get("tool_name") is not None:
        normalized["tool_name"] = _canonical_text(raw_rule.get("tool_name"), field="tool_name")
    if raw_rule.get("action") is not None:
        normalized["action"] = _canonical_text(raw_rule.get("action"), field="action")
    if "effect" not in raw_rule:
        raise AuthorizationPolicyDocumentError("missing_effect", "rule.effect is required")
    normalized["effect"] = _canonical_effect(raw_rule.get("effect"))

    if "action" in normalized and "tool_name" not in normalized:
        raise AuthorizationPolicyDocumentError("action_without_tool", "action scope requires tool_name")
    policy_rule_scope_name(normalized)
    return normalized


def _scope_identity(rule: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    return (
        rule.get("connector_instance_id"),
        rule.get("tool_name"),
        rule.get("action"),
    )


def _sort_key(rule: dict[str, Any]) -> tuple[int, str, str, str]:
    order = {
        "tool": 0,
        "tool+action": 1,
        "connector_instance": 2,
        "connector_instance+tool": 3,
        "connector_instance+tool+action": 4,
    }
    return (
        order[policy_rule_scope_name(rule)],
        str(rule.get("connector_instance_id") or ""),
        str(rule.get("tool_name") or ""),
        str(rule.get("action") or ""),
    )


def _digest(document_without_digest: dict[str, Any]) -> str:
    payload = json.dumps(
        document_without_digest,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def normalize_session_authorization_document(
    raw_document: Any,
    *,
    require_digest: bool = True,
) -> dict[str, Any]:
    if not isinstance(raw_document, dict):
        raise AuthorizationPolicyDocumentError("invalid_document", "session authorization document must be an object")
    unknown = sorted(set(raw_document) - _DOCUMENT_KEYS)
    if unknown:
        raise AuthorizationPolicyDocumentError("unknown_document_field", ",".join(unknown))
    if raw_document.get("schema") != SESSION_AUTHORIZATION_DOCUMENT_SCHEMA:
        raise AuthorizationPolicyDocumentError("invalid_schema", SESSION_AUTHORIZATION_DOCUMENT_SCHEMA)
    version = raw_document.get("schema_version")
    if isinstance(version, bool) or version != SESSION_AUTHORIZATION_DOCUMENT_VERSION:
        raise AuthorizationPolicyDocumentError("invalid_schema_version", str(version))
    revision = raw_document.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise AuthorizationPolicyDocumentError("invalid_revision", "revision must be a non-negative integer")
    raw_rules = raw_document.get("rules")
    if not isinstance(raw_rules, list):
        raise AuthorizationPolicyDocumentError("invalid_rules", "rules must be an array")

    rules = [_normalize_rule(rule) for rule in raw_rules]
    seen: set[tuple[str | None, str | None, str | None]] = set()
    for rule in rules:
        identity = _scope_identity(rule)
        if identity in seen:
            raise AuthorizationPolicyDocumentError("duplicate_scope", repr(identity))
        seen.add(identity)
    rules.sort(key=_sort_key)

    normalized: dict[str, Any] = {
        "schema": SESSION_AUTHORIZATION_DOCUMENT_SCHEMA,
        "schema_version": SESSION_AUTHORIZATION_DOCUMENT_VERSION,
        "revision": revision,
        "rules": rules,
    }
    if "updated_at" in raw_document:
        updated_at = raw_document.get("updated_at")
        if updated_at is not None and (not isinstance(updated_at, str) or not updated_at.strip()):
            raise AuthorizationPolicyDocumentError("invalid_updated_at", "updated_at must be a non-empty string or null")
        normalized["updated_at"] = updated_at.strip() if isinstance(updated_at, str) else None
    if "updated_by_user_id" in raw_document:
        updated_by = raw_document.get("updated_by_user_id")
        normalized["updated_by_user_id"] = (
            _canonical_uuid(updated_by, field="updated_by_user_id") if updated_by is not None else None
        )

    expected_digest = _digest(normalized)
    supplied_digest = raw_document.get("digest")
    if require_digest and supplied_digest != expected_digest:
        raise AuthorizationPolicyDocumentError("digest_mismatch", "document digest does not match canonical content")
    normalized["digest"] = expected_digest
    return normalized


def build_empty_session_authorization_document() -> dict[str, Any]:
    return normalize_session_authorization_document(
        {
            "schema": SESSION_AUTHORIZATION_DOCUMENT_SCHEMA,
            "schema_version": SESSION_AUTHORIZATION_DOCUMENT_VERSION,
            "revision": 0,
            "rules": [],
            "updated_at": None,
            "updated_by_user_id": None,
        },
        require_digest=False,
    )


_EFFECT_STRICTNESS = {"allow": 0, "ask": 1, "deny": 2}


def _stricter_effect(left: str, right: str) -> str:
    return left if _EFFECT_STRICTNESS[left] >= _EFFECT_STRICTNESS[right] else right


def resolve_session_authorization_rule(
    document: dict[str, Any],
    *,
    tool_name: str,
    action: str | None,
    connector_instance_id: str | None,
) -> dict[str, Any] | None:
    normalized = normalize_session_authorization_document(document, require_digest=True)
    canonical_tool = _canonical_text(tool_name, field="tool_name")
    canonical_action = _canonical_text(action, field="action") if action is not None else None
    canonical_connector = (
        _canonical_uuid(connector_instance_id, field="connector_instance_id")
        if connector_instance_id is not None
        else None
    )
    candidates = (
        ("connector_instance+tool+action", canonical_connector, canonical_tool, canonical_action),
        ("connector_instance+tool", canonical_connector, canonical_tool, None),
        ("connector_instance", canonical_connector, None, None),
        ("tool+action", None, canonical_tool, canonical_action),
        ("tool", None, canonical_tool, None),
    )
    rules_by_scope = {_scope_identity(rule): rule for rule in normalized["rules"]}
    for matched_scope, connector, tool, resolved_action in candidates:
        if matched_scope.endswith("+action") and resolved_action is None:
            continue
        if matched_scope.startswith("connector_instance") and connector is None:
            continue
        rule = rules_by_scope.get((connector, tool, resolved_action))
        if rule is not None:
            return {
                "effect": rule["effect"],
                "matched_scope": matched_scope,
                "rule": dict(rule),
                "policy_revision": normalized["revision"],
                "policy_digest": normalized["digest"],
            }
    return None


def _authorization_equivalent_targets(tool_name: str, action: str | None) -> tuple[tuple[str, str | None], ...]:
    # L1 alias SSOT (tools/tool_aliases.py). Lazy import keeps the core module
    # free of tool-registry import side effects (precedent: approval_policy).
    from kait_os_main.tools.tool_aliases import authorization_equivalent_targets

    return authorization_equivalent_targets(tool_name, action)


def _equivalent_target_payload(target: tuple[str, str | None]) -> dict[str, Any]:
    return {"tool_name": target[0], "action": target[1]}


def resolve_effective_owner_authorization(
    user_document: dict[str, Any],
    session_document: dict[str, Any] | None,
    *,
    tool_name: str,
    action: str | None,
    connector_instance_id: str | None,
    ancestor_session_documents: tuple[dict[str, Any] | None, ...] | list[dict[str, Any] | None] = (),
) -> dict[str, Any]:
    """Compose the Owner decision for one execution target.

    Order (the single owner for execution snapshots and both preview APIs):

    1. the called target: session override, else user rule, else baseline;
    2. equivalent names of the same capability (``tools/tool_aliases.py``:
       ai_network action <-> primitive tool pairs): their session-or-user
       non-baseline ``ask``/``deny`` rules tighten the decision; an equivalent
       ``allow`` never grants (aliases cannot widen authority);
    3. ancestor session restrictions (derived subagent sessions) for the
       called target and its equivalents, tightening only when strictly stricter.

    ``matched_scope`` keeps the rule-scope vocabulary; equivalence provenance is
    reported separately in ``equivalent_target`` / ``equivalent_restrictions``.
    """

    normalized_user = normalize_authorization_document(user_document, require_digest=True)
    normalized_session = (
        normalize_session_authorization_document(session_document, require_digest=True)
        if session_document is not None
        else build_empty_session_authorization_document()
    )
    session_match = resolve_session_authorization_rule(
        normalized_session,
        tool_name=tool_name,
        action=action,
        connector_instance_id=connector_instance_id,
    )
    user_match = resolve_authorization_rule(
        normalized_user,
        tool_name=tool_name,
        action=action,
        connector_instance_id=connector_instance_id,
    )
    selected = session_match or user_match
    resolved: dict[str, Any] = {
        **selected,
        "policy_source": "session_override" if session_match else "user_policy",
        "user_policy_revision": normalized_user["revision"],
        "user_policy_digest": normalized_user["digest"],
        "session_policy_revision": normalized_session["revision"],
        "session_policy_digest": normalized_session["digest"],
        "session_matched_scope": session_match["matched_scope"] if session_match else None,
        "session_rule": dict(session_match["rule"]) if session_match else None,
        "equivalent_target": None,
        "equivalent_restrictions": [],
    }

    equivalent_targets = _authorization_equivalent_targets(tool_name, action)
    equivalent_restrictions: list[dict[str, Any]] = []
    for equivalent_target in equivalent_targets:
        equivalent_tool, equivalent_action = equivalent_target
        equivalent_session_match = resolve_session_authorization_rule(
            normalized_session,
            tool_name=equivalent_tool,
            action=equivalent_action,
            connector_instance_id=connector_instance_id,
        )
        equivalent_match: dict[str, Any] | None
        equivalent_source: str
        if equivalent_session_match is not None:
            equivalent_match = equivalent_session_match
            equivalent_source = "session_override"
        else:
            equivalent_match = resolve_authorization_rule(
                normalized_user,
                tool_name=equivalent_tool,
                action=equivalent_action,
                connector_instance_id=connector_instance_id,
            )
            equivalent_source = "user_policy"
            if equivalent_match["matched_scope"] == "baseline":
                # The baseline belongs to the called target only.
                equivalent_match = None
        if equivalent_match is None or equivalent_match["effect"] == "allow":
            continue
        equivalent_restrictions.append(
            {
                "equivalent_target": _equivalent_target_payload(equivalent_target),
                "effect": equivalent_match["effect"],
                "matched_scope": equivalent_match["matched_scope"],
                "rule": dict(equivalent_match["rule"]) if equivalent_match.get("rule") else None,
                "policy_source": equivalent_source,
                "policy_revision": equivalent_match["policy_revision"],
                "policy_digest": equivalent_match["policy_digest"],
            }
        )
    resolved["equivalent_restrictions"] = equivalent_restrictions
    if equivalent_restrictions:
        tightening = max(
            equivalent_restrictions,
            key=lambda item: _EFFECT_STRICTNESS[item["effect"]],
        )
        if _EFFECT_STRICTNESS[tightening["effect"]] > _EFFECT_STRICTNESS[resolved["effect"]]:
            resolved["effect"] = tightening["effect"]
            resolved["policy_source"] = tightening["policy_source"]
            resolved["matched_scope"] = tightening["matched_scope"]
            resolved["rule"] = dict(tightening["rule"]) if tightening["rule"] else None
            resolved["policy_revision"] = tightening["policy_revision"]
            resolved["policy_digest"] = tightening["policy_digest"]
            resolved["equivalent_target"] = dict(tightening["equivalent_target"])

    if not ancestor_session_documents:
        return resolved

    # Derived session (subagent worker): every ancestor session document is
    # evaluated independently against the same prepared target (and its
    # equivalent names), each with its own specificity resolution, and only its
    # deny/ask outcome can tighten the child's effective decision. Order of
    # ancestors is irrelevant; an ancestor allow never grants through another
    # ancestor's or the user's restriction.
    ancestor_restrictions: list[dict[str, Any]] = []
    effective = resolved["effect"]
    evaluated_targets: tuple[tuple[tuple[str, str | None], bool], ...] = (
        ((tool_name, action), False),
        *((target, True) for target in equivalent_targets),
    )
    for ancestor_document in ancestor_session_documents:
        if ancestor_document is None:
            continue
        normalized_ancestor = normalize_session_authorization_document(ancestor_document, require_digest=True)
        for (target_tool, target_action), is_equivalent in evaluated_targets:
            ancestor_match = resolve_session_authorization_rule(
                normalized_ancestor,
                tool_name=target_tool,
                action=target_action,
                connector_instance_id=connector_instance_id,
            )
            if ancestor_match is None or ancestor_match["effect"] == "allow":
                continue
            restriction: dict[str, Any] = {
                "effect": ancestor_match["effect"],
                "matched_scope": ancestor_match["matched_scope"],
                "rule": dict(ancestor_match["rule"]),
                "policy_revision": normalized_ancestor["revision"],
                "policy_digest": normalized_ancestor["digest"],
            }
            if is_equivalent:
                restriction["equivalent_target"] = _equivalent_target_payload((target_tool, target_action))
            ancestor_restrictions.append(restriction)
            effective = _stricter_effect(effective, ancestor_match["effect"])
    resolved["ancestor_restrictions"] = ancestor_restrictions
    if effective != resolved["effect"]:
        tightening = max(ancestor_restrictions, key=lambda item: _EFFECT_STRICTNESS[item["effect"]])
        resolved["effect"] = effective
        resolved["policy_source"] = "ancestor_session_restriction"
        resolved["matched_scope"] = tightening["matched_scope"]
        resolved["rule"] = dict(tightening["rule"])
        resolved["policy_revision"] = tightening["policy_revision"]
        resolved["policy_digest"] = tightening["policy_digest"]
        equivalent_payload = tightening.get("equivalent_target")
        resolved["equivalent_target"] = dict(equivalent_payload) if isinstance(equivalent_payload, dict) else None
    return resolved


def build_effective_authorization_snapshot(
    user_document: dict[str, Any],
    session_document: dict[str, Any] | None,
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    manual: dict[str, Any],
    user_id: str,
    session_id: str | None,
    ancestor_session_documents: tuple[dict[str, Any] | None, ...] | list[dict[str, Any] | None] = (),
    ancestor_session_ids: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Build one trusted request-target snapshot from the composed Owner policy."""

    user_snapshot = build_authorization_snapshot(
        user_document,
        tool_name=tool_name,
        tool_args=tool_args,
        manual=manual,
        user_id=user_id,
    )
    resolved = resolve_effective_owner_authorization(
        user_document,
        session_document,
        tool_name=user_snapshot["tool_name"],
        action=user_snapshot.get("action"),
        connector_instance_id=user_snapshot.get("connector_instance_id"),
        ancestor_session_documents=ancestor_session_documents,
    )
    source_is_session = resolved["policy_source"] == "session_override"
    policy_revision = (
        resolved["session_policy_revision"]
        if source_is_session
        else resolved["user_policy_revision"]
    )
    policy_digest = (
        resolved["session_policy_digest"]
        if source_is_session
        else resolved["user_policy_digest"]
    )
    canonical_session_id = (
        _canonical_uuid(session_id, field="session_id") if session_id is not None else None
    )
    snapshot_policy_revision = policy_revision
    snapshot_policy_digest = policy_digest
    if resolved["policy_source"] == "ancestor_session_restriction":
        snapshot_policy_revision = resolved["policy_revision"]
        snapshot_policy_digest = resolved["policy_digest"]
    return {
        "schema": "kait.tool-authorization.snapshot.v1",
        "decision": resolved["effect"],
        "ancestor_restrictions": list(resolved.get("ancestor_restrictions") or []),
        "ancestor_session_ids": [str(item) for item in ancestor_session_ids],
        "equivalent_target": resolved.get("equivalent_target"),
        "equivalent_restrictions": list(resolved.get("equivalent_restrictions") or []),
        "reason": f"owner_policy.{resolved['matched_scope']}",
        "tool_name": user_snapshot["tool_name"],
        "action": user_snapshot.get("action"),
        "connector_instance_id": user_snapshot.get("connector_instance_id"),
        "policy_revision": snapshot_policy_revision,
        "policy_digest": snapshot_policy_digest,
        "policy_source": resolved["policy_source"],
        "matched_scope": resolved["matched_scope"],
        "user_policy_revision": resolved["user_policy_revision"],
        "user_policy_digest": resolved["user_policy_digest"],
        "session_policy_revision": resolved["session_policy_revision"],
        "session_policy_digest": resolved["session_policy_digest"],
        "session_id": canonical_session_id,
        "user_id": user_snapshot["user_id"],
    }


__all__ = [
    "SESSION_AUTHORIZATION_DOCUMENT_SCHEMA",
    "SESSION_AUTHORIZATION_DOCUMENT_VERSION",
    "build_effective_authorization_snapshot",
    "build_empty_session_authorization_document",
    "normalize_session_authorization_document",
    "resolve_effective_owner_authorization",
    "resolve_session_authorization_rule",
]
