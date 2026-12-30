"""Ephemeral, single-call approval provenance for Codex non-shell inner tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate

CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY = "_codex_inner_approval_grant"
_GRANT_SEAL = object()


@dataclass(slots=True)
class _CodexInnerApprovalGrant:
    outer_tool_name: str
    inner_tool_name: str
    tool_call_id: str
    user_id: str
    ai_instance_id: str
    raw_action_fingerprint: str
    _seal: object
    raw_admitted: bool = False
    consumed: bool = False
    prepared_action_fingerprint: str | None = None


def _normalized(value: Any) -> str:
    return str(value or "").strip()


def _context_user_id(context: dict[str, Any]) -> str:
    direct = _normalized(context.get("user_id"))
    if direct:
        return direct
    candidate = extract_user_id_candidate(context.get("user"))
    return _normalized(candidate)


def _context_ai_instance_id(context: dict[str, Any]) -> str:
    return _normalized(context.get("ai_instance_id") or context.get("current_ai_id"))


def _grant_from_context(context: dict[str, Any] | None) -> _CodexInnerApprovalGrant | None:
    if not isinstance(context, dict):
        return None
    grant = context.get(CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY)
    if not isinstance(grant, _CodexInnerApprovalGrant):
        return None
    if grant._seal is not _GRANT_SEAL:
        return None
    return grant


def _identity_matches(grant: _CodexInnerApprovalGrant, context: dict[str, Any]) -> bool:
    return (
        grant.outer_tool_name == _normalized(context.get("tool_name")).lower()
        and grant.tool_call_id == _normalized(context.get("tool_call_id"))
        and grant.user_id == _context_user_id(context)
        and grant.ai_instance_id == _context_ai_instance_id(context)
    )


def _invalidate(grant: _CodexInnerApprovalGrant | None) -> None:
    if grant is None:
        return
    grant.consumed = True


def issue_codex_inner_approval_grant(
    *,
    outer_tool_name: str,
    inner_tool_name: str,
    tool_call_id: str,
    user_id: str,
    ai_instance_id: str,
    raw_tool_args: dict[str, Any],
) -> object | None:
    """Seal one already-approved outer replay to one raw inner invocation."""

    normalized_outer = _normalized(outer_tool_name).lower()
    normalized_inner = _normalized(inner_tool_name)
    normalized_call_id = _normalized(tool_call_id)
    normalized_user_id = _normalized(user_id)
    normalized_ai_id = _normalized(ai_instance_id)
    if not all(
        (
            normalized_outer,
            normalized_inner,
            normalized_call_id,
            normalized_user_id,
            normalized_ai_id,
        )
    ):
        return None

    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

    try:
        raw_fingerprint = ApprovalPolicyService().fingerprint_action(
            normalized_inner,
            raw_tool_args,
        )
    except ValueError:
        return None

    return _CodexInnerApprovalGrant(
        outer_tool_name=normalized_outer,
        inner_tool_name=normalized_inner,
        tool_call_id=normalized_call_id,
        user_id=normalized_user_id,
        ai_instance_id=normalized_ai_id,
        raw_action_fingerprint=raw_fingerprint,
        _seal=_GRANT_SEAL,
    )


def admit_codex_inner_approval_grant_raw(
    *,
    context: dict[str, Any] | None,
    tool_name: str,
    raw_tool_args: dict[str, Any],
) -> bool:
    """Admit the sealed grant only after raw explicit-denial policy succeeds."""

    grant = _grant_from_context(context)
    if grant is None:
        return False
    if grant.raw_admitted or grant.consumed or not isinstance(context, dict):
        _invalidate(grant)
        return False
    if grant.inner_tool_name != _normalized(tool_name) or not _identity_matches(grant, context):
        _invalidate(grant)
        return False

    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

    try:
        fingerprint = ApprovalPolicyService().fingerprint_action(tool_name, raw_tool_args)
    except ValueError:
        _invalidate(grant)
        return False
    if fingerprint != grant.raw_action_fingerprint:
        _invalidate(grant)
        return False

    grant.raw_admitted = True
    return True


def consume_codex_inner_approval_grant_prepared(
    *,
    context: dict[str, Any] | None,
    tool_name: str,
    prepared_tool_args: dict[str, Any],
) -> str | None:
    """Consume an admitted grant once and return the canonical prepared token."""

    grant = _grant_from_context(context)
    if isinstance(context, dict):
        context.pop(CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY, None)
    if grant is None:
        return None
    if grant.consumed or not grant.raw_admitted or not isinstance(context, dict):
        _invalidate(grant)
        return None
    if grant.inner_tool_name != _normalized(tool_name) or not _identity_matches(grant, context):
        _invalidate(grant)
        return None

    from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

    try:
        fingerprint = ApprovalPolicyService().fingerprint_action(
            tool_name,
            prepared_tool_args,
        )
    except ValueError:
        _invalidate(grant)
        return None

    grant.prepared_action_fingerprint = fingerprint
    grant.consumed = True
    return fingerprint


def discard_codex_inner_approval_grant(context: dict[str, Any] | None) -> None:
    grant = _grant_from_context(context)
    if isinstance(context, dict):
        context.pop(CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY, None)
    _invalidate(grant)


__all__ = [
    "CODEX_INNER_APPROVAL_GRANT_CONTEXT_KEY",
    "admit_codex_inner_approval_grant_raw",
    "consume_codex_inner_approval_grant_prepared",
    "discard_codex_inner_approval_grant",
    "issue_codex_inner_approval_grant",
]
