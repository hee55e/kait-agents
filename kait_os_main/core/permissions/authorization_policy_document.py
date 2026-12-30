"""Typed owner authorization policy document and specificity resolver.

The persisted document is an authenticated user's policy input.  It never
replaces runtime/tenant/identity/ownership/schema hard-deny authorities; the
central Tool Execution Gate composes the resolved owner decision with those
floors before dispatch.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

AUTHORIZATION_DOCUMENT_SCHEMA = "kait.tool-authorization.v1"
AUTHORIZATION_DOCUMENT_VERSION = 1
AUTHORIZATION_EFFECTS = frozenset({"allow", "ask", "deny"})

_DOCUMENT_KEYS = frozenset(
    {
        "schema",
        "schema_version",
        "revision",
        "baseline",
        "rules",
        "digest",
        "updated_at",
        "updated_by_user_id",
    }
)
_RULE_KEYS = frozenset({"connector_instance_id", "tool_name", "action", "effect"})


class AuthorizationPolicyDocumentError(ValueError):
    """Raised when a policy document is malformed or fails integrity checks."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        self.code = code
        self.detail = detail or code
        super().__init__(f"{code}: {self.detail}")


def _canonical_name(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthorizationPolicyDocumentError(f"invalid_{field}", f"{field} must be a non-empty string")
    return value.strip().lower()


def _canonical_uuid(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthorizationPolicyDocumentError(f"invalid_{field}", f"{field} must be a UUID string")
    try:
        return str(UUID(value.strip()))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AuthorizationPolicyDocumentError(f"invalid_{field}", f"{field} must be a UUID string") from exc


def _canonical_effect(value: Any, *, field: str) -> str:
    effect = _canonical_name(value, field=field)
    if effect not in AUTHORIZATION_EFFECTS:
        raise AuthorizationPolicyDocumentError(
            f"invalid_{field}",
            f"{field} must be one of allow, ask, deny",
        )
    return effect


def policy_rule_scope_name(rule: dict[str, Any]) -> str:
    has_connector = bool(rule.get("connector_instance_id"))
    has_tool = bool(rule.get("tool_name"))
    has_action = bool(rule.get("action"))
    if has_connector and has_tool and has_action:
        return "connector_instance+tool+action"
    if has_connector and has_tool:
        return "connector_instance+tool"
    if has_connector:
        return "connector_instance"
    if has_tool and has_action:
        return "tool+action"
    if has_tool:
        return "tool"
    raise AuthorizationPolicyDocumentError("empty_scope", "rules must select a connector instance or tool")


def _normalize_rule(raw_rule: Any) -> dict[str, Any]:
    if not isinstance(raw_rule, dict):
        raise AuthorizationPolicyDocumentError("invalid_rule", "each rule must be an object")
    unknown = sorted(set(raw_rule) - _RULE_KEYS)
    if unknown:
        raise AuthorizationPolicyDocumentError("unknown_rule_field", ",".join(unknown))

    connector_instance_id = raw_rule.get("connector_instance_id")
    tool_name = raw_rule.get("tool_name")
    action = raw_rule.get("action")

    normalized: dict[str, Any] = {}
    if connector_instance_id is not None:
        normalized["connector_instance_id"] = _canonical_uuid(
            connector_instance_id,
            field="connector_instance_id",
        )
    if tool_name is not None:
        normalized["tool_name"] = _canonical_name(tool_name, field="tool_name")
    if action is not None:
        normalized["action"] = _canonical_name(action, field="action")
    if "effect" not in raw_rule:
        raise AuthorizationPolicyDocumentError("missing_effect", "rule.effect is required")
    normalized["effect"] = _canonical_effect(raw_rule.get("effect"), field="effect")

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


def _canonical_rule_sort_key(rule: dict[str, Any]) -> tuple[int, str, str, str]:
    broad_to_specific = {
        "tool": 0,
        "tool+action": 1,
        "connector_instance": 2,
        "connector_instance+tool": 3,
        "connector_instance+tool+action": 4,
    }
    return (
        broad_to_specific[policy_rule_scope_name(rule)],
        str(rule.get("connector_instance_id") or ""),
        str(rule.get("tool_name") or ""),
        str(rule.get("action") or ""),
    )


def _document_digest(document_without_digest: dict[str, Any]) -> str:
    payload = json.dumps(
        document_without_digest,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def normalize_authorization_document(
    raw_document: Any,
    *,
    require_digest: bool = True,
) -> dict[str, Any]:
    """Validate and canonicalize one revisioned authorization document."""

    if not isinstance(raw_document, dict):
        raise AuthorizationPolicyDocumentError("invalid_document", "authorization document must be an object")
    unknown = sorted(set(raw_document) - _DOCUMENT_KEYS)
    if unknown:
        raise AuthorizationPolicyDocumentError("unknown_document_field", ",".join(unknown))
    if raw_document.get("schema") != AUTHORIZATION_DOCUMENT_SCHEMA:
        raise AuthorizationPolicyDocumentError("invalid_schema", AUTHORIZATION_DOCUMENT_SCHEMA)
    version = raw_document.get("schema_version")
    if isinstance(version, bool) or version != AUTHORIZATION_DOCUMENT_VERSION:
        raise AuthorizationPolicyDocumentError("invalid_schema_version", str(version))
    revision = raw_document.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise AuthorizationPolicyDocumentError("invalid_revision", "revision must be a non-negative integer")

    baseline = _canonical_effect(raw_document.get("baseline"), field="baseline")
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
    rules.sort(key=_canonical_rule_sort_key)

    normalized: dict[str, Any] = {
        "schema": AUTHORIZATION_DOCUMENT_SCHEMA,
        "schema_version": AUTHORIZATION_DOCUMENT_VERSION,
        "revision": revision,
        "baseline": baseline,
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

    expected_digest = _document_digest(normalized)
    supplied_digest = raw_document.get("digest")
    if require_digest:
        if not isinstance(supplied_digest, str) or supplied_digest != expected_digest:
            raise AuthorizationPolicyDocumentError("digest_mismatch", "document digest does not match canonical content")
    normalized["digest"] = expected_digest
    return normalized


def build_default_authorization_document(*, baseline: str = "ask") -> dict[str, Any]:
    """Build the initial active policy revision.

    ``ask`` is deliberately conservative while remaining configurable; callers
    may persist a different baseline through the authenticated revisioned API.
    """

    return normalize_authorization_document(
        {
            "schema": AUTHORIZATION_DOCUMENT_SCHEMA,
            "schema_version": AUTHORIZATION_DOCUMENT_VERSION,
            "revision": 0,
            "baseline": baseline,
            "rules": [],
            "updated_at": None,
            "updated_by_user_id": None,
        },
        require_digest=False,
    )


def resolve_authorization_rule(
    document: dict[str, Any],
    *,
    tool_name: str,
    action: str | None,
    connector_instance_id: str | None,
) -> dict[str, Any]:
    """Resolve the most specific owner rule for a canonical execution target."""

    normalized_document = normalize_authorization_document(document, require_digest=True)
    canonical_tool = _canonical_name(tool_name, field="tool_name")
    canonical_action = _canonical_name(action, field="action") if action is not None else None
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
    rules_by_scope = {_scope_identity(rule): rule for rule in normalized_document["rules"]}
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
                "policy_revision": normalized_document["revision"],
                "policy_digest": normalized_document["digest"],
            }

    return {
        "effect": normalized_document["baseline"],
        "matched_scope": "baseline",
        "rule": None,
        "policy_revision": normalized_document["revision"],
        "policy_digest": normalized_document["digest"],
    }


def build_authorization_snapshot(
    document: dict[str, Any],
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    manual: dict[str, Any],
    user_id: str,
) -> dict[str, Any]:
    """Resolve one request-target snapshot from a trusted Owner document."""

    normalized_document = normalize_authorization_document(document, require_digest=True)
    canonical_tool = _canonical_name(tool_name, field="tool_name")
    canonical_user_id = _canonical_uuid(user_id, field="user_id")
    metadata = manual.get("metadata") if isinstance(manual, dict) else {}
    metadata = metadata if isinstance(metadata, dict) else {}

    action_contract = metadata.get("action_contract")
    action_contract = action_contract if isinstance(action_contract, dict) else {}
    discriminator = action_contract.get("discriminator")
    raw_action = (
        tool_args.get(discriminator)
        if isinstance(discriminator, str) and discriminator
        else tool_args.get("action")
    )
    canonical_action = (
        _canonical_name(raw_action, field="action") if raw_action is not None else None
    )

    authorization_contract = metadata.get("authorization_contract")
    authorization_contract = authorization_contract if isinstance(authorization_contract, dict) else {}
    connector_arg = authorization_contract.get("connector_instance_arg")
    raw_connector = (
        tool_args.get(connector_arg)
        if isinstance(connector_arg, str) and connector_arg
        else None
    )
    canonical_connector = (
        _canonical_uuid(raw_connector, field="connector_instance_id")
        if raw_connector is not None
        else None
    )

    resolved = resolve_authorization_rule(
        normalized_document,
        tool_name=canonical_tool,
        action=canonical_action,
        connector_instance_id=canonical_connector,
    )
    return {
        "schema": "kait.tool-authorization.snapshot.v1",
        "decision": resolved["effect"],
        "reason": f"owner_policy.{resolved['matched_scope']}",
        "tool_name": canonical_tool,
        "action": canonical_action,
        "connector_instance_id": canonical_connector,
        "policy_revision": resolved["policy_revision"],
        "policy_digest": resolved["policy_digest"],
        "user_id": canonical_user_id,
    }


__all__ = [
    "AUTHORIZATION_DOCUMENT_SCHEMA",
    "AUTHORIZATION_DOCUMENT_VERSION",
    "AUTHORIZATION_EFFECTS",
    "AuthorizationPolicyDocumentError",
    "build_authorization_snapshot",
    "build_default_authorization_document",
    "normalize_authorization_document",
    "resolve_authorization_rule",
]
