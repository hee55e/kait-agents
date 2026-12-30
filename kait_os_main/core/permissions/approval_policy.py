"""
Approval Policy Service

중앙 집중형 승인(HITL) 정책 결정 레이어.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import secrets
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.interrupts import InterruptInfo
from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES, RUN_CACHE_KEY
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    get_active_capability_profile,
)

logger = logging.getLogger(__name__)


def _validate_approval_json_value(
    value: Any,
    *,
    path: str = "$",
    active: set[int] | None = None,
) -> None:
    """Require an unambiguous JSON value for approval identity."""

    if active is None:
        active = set()
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Approval input at {path} contains a non-finite number")
        return
    if isinstance(value, list):
        value_id = id(value)
        if value_id in active:
            raise ValueError(f"Approval input at {path} contains a circular reference")
        active.add(value_id)
        try:
            for index, item in enumerate(value):
                _validate_approval_json_value(item, path=f"{path}[{index}]", active=active)
        finally:
            active.remove(value_id)
        return
    if isinstance(value, dict):
        value_id = id(value)
        if value_id in active:
            raise ValueError(f"Approval input at {path} contains a circular reference")
        active.add(value_id)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ValueError(f"Approval input at {path} contains a non-string object key")
                _validate_approval_json_value(item, path=f"{path}.{key}", active=active)
        finally:
            active.remove(value_id)
        return
    raise ValueError(f"Approval input at {path} contains unsupported type {type(value).__name__}")


def native_connector_stop_reason(
    *,
    tool_name: str | None,
    tool_args: dict[str, Any] | None,
    manual: dict[str, Any] | None,
) -> str | None:
    """Admission reason when this exact request is a native connector stop.

    A stop (computer_use ``status``/``cancel``/``end``/``release_inputs``/
    ``mouse_up``/``key_up``) only ends or releases the caller's own session, so
    no approval layer may hold it: not an Owner/user deny or ask, a worker
    permission mode, a connector config that hides the tool, a failed Owner
    policy hydration or a PreToolUse hook. The rule is the contracts' exact
    one (``kait_os_main.contracts.computer_use.stop``, shared with the Tool
    Gate): an exact stop string in ``action`` on the manual's own name, no
    argument wrapper, and only the native handler manual qualifies. Any
    failure to decide means "not a stop" (the ordinary gate then applies).
    """

    try:
        from kait_os_main.contracts.computer_use.stop import resolve_computer_use_stop_action

        action = resolve_computer_use_stop_action(
            tool_name=tool_name,
            tool_args=tool_args if isinstance(tool_args, dict) else {},
            manual=manual,
        )
    except Exception as exc:
        logger.warning("[ApprovalPolicy] Native stop resolution failed: %s", type(exc).__name__)
        return None
    if not action:
        return None
    return f"{str(tool_name or '').strip().lower()}.{action}=stop_always_allowed"


def _approval_token_set(value: Any) -> set[str]:
    """Normalize persisted approval tokens without treating strings as iterables."""

    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {token for token in value if isinstance(token, str) and token}


class ApprovalStatus(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


ACTIVE_EXACT_ACTION_APPROVAL_KEY = "_active_exact_action_approval"
_ACTIVE_EXACT_ACTION_APPROVAL_SCHEMA = "kait.approval.active-exact.v1"
ACTIVE_AUTHORIZATION_DECISION_KEY = "_active_authorization_decision"
_ACTIVE_AUTHORIZATION_DECISION_SCHEMA = "kait.tool-authorization.active-decision.v1"
_ACTIVE_AUTHORIZATION_SEAL_KEY = secrets.token_bytes(32)


@dataclass(frozen=True)
class ApprovalResult:
    status: ApprovalStatus
    reason: str = ""
    risk_level: str = "safe"
    modified_args: dict[str, Any] | None = None
    source: str | None = None


class HITLInterrupt(Exception):
    """승인 필요 시 실행을 중단하는 특수 예외"""

    def __init__(
        self,
        *,
        tool_name: str,
        skeleton_args: dict[str, Any],
        reason: str,
        risk_level: str,
        resume_token: str | None = None,
        node_id: str | None = None,
        continue_node_id: str | None = None,
        pending_output: Any | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.skeleton_args = skeleton_args
        self.reason = reason
        self.risk_level = risk_level
        self.resume_token = resume_token or f"resume_{uuid4().hex}"
        self.node_id = node_id
        self.continue_node_id = continue_node_id or node_id
        self.pending_output = pending_output
        super().__init__(f"HITL required for tool '{tool_name}': {reason}")

    def to_interrupt_info(self) -> InterruptInfo:
        info: InterruptInfo = {
            "interrupt_type": "approval",
            "message": self.reason or "승인이 필요합니다.",
            "reason": self.reason,
            "tool_name": self.tool_name,
            "skeleton_args": self.skeleton_args,
            "risk_level": self.risk_level,
            "resume_token": self.resume_token,
            "continue_node_id": self.continue_node_id,
        }
        if self.node_id:
            info["node_id"] = self.node_id
            info["source_node_id"] = self.node_id
        if self.pending_output is not None:
            info["pending_output"] = self.pending_output
        return info


class ApprovalPolicyService:
    """
    승인 정책 결정 서비스 (Gatekeeper).

    우선순위:
    1) node_config
    2) user_policy
    3) runtime_profile/connector
    4) tool_metadata (risk_level)
    """

    def evaluate(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> ApprovalResult:
        context = context or {}
        manual = manual or {}
        manual_risk_level = self._resolve_risk_level(manual)
        connector_policy = context.get("connector_policy") or {}
        risk_level = self._resolve_effective_risk_level(manual_risk_level, connector_policy)
        stop_reason = native_connector_stop_reason(tool_name=tool_name, tool_args=tool_args, manual=manual)
        if stop_reason is not None:
            return self._admit_native_stop(
                tool_name=tool_name,
                tool_args=tool_args,
                manual=manual,
                risk_level=risk_level,
                reason=stop_reason,
            )
        owner_authorization = self._evaluate_owner_authorization_snapshot(
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
            context=context,
            risk_level=risk_level,
        )
        user_policy = context.get("user_approval_policy") or {}
        user_decision = self._decision_from_user_policy(user_policy, tool_name)
        # Not a stop (handled above), so the hidden-manual rule applies as is.
        runtime_decision = self._evaluate_runtime_profile(tool_name, manual)
        tool_permission_decision = self._evaluate_tool_permission_service(
            tool_name=tool_name,
            manual=manual,
            context=context,
        )
        if isinstance(tool_permission_decision, tuple):
            tool_permission_status, tool_permission_reason = tool_permission_decision
        else:
            tool_permission_status = tool_permission_decision
            tool_permission_reason = "tool_permission_service"

        # Non-overridable denials evaluate before any exact or broad grant.
        if connector_policy.get("deny") is True:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=connector_policy.get("deny_detail") or connector_policy.get("deny_reason", "connector_policy.deny"),
                risk_level=risk_level,
                source="connector_policy",
            )
        if owner_authorization and owner_authorization.status == ApprovalStatus.DENY:
            return owner_authorization
        if user_decision == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason="user_policy",
                risk_level=risk_level,
                source="user_policy",
            )
        if runtime_decision and runtime_decision[0] == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=runtime_decision[1],
                risk_level=risk_level,
                source="runtime_profile",
            )
        if tool_permission_status == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=tool_permission_reason,
                risk_level=risk_level,
                source="tool_permission_service",
            )

        # A claimed exact-action capability may satisfy Owner ``ask`` and all
        # approval floors, but it never reverses a denial above.
        pre_approval_source = self._get_pre_approval_source(tool_name, tool_args, context)
        if pre_approval_source and pre_approval_source != "approved_tool_names":
            return ApprovalResult(
                status=ApprovalStatus.ALLOW,
                reason=pre_approval_source,
                risk_level=risk_level,
                source=pre_approval_source,
            )

        # Approval floors only strengthen allow -> ask.  False/allow values do
        # not weaken an Owner ask or any other floor.
        node_config = context.get("node_config") or {}
        if bool(node_config.get("require_approval")):
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason="node_config.require_approval",
                risk_level=risk_level,
                source="node_config",
            )
        if owner_authorization and owner_authorization.status == ApprovalStatus.REQUIRE_APPROVAL:
            return owner_authorization
        if pre_approval_source:
            # Broad tool-name approval is a legacy generic floor bypass, never
            # an Owner-policy capability. The Owner ``ask`` above therefore wins.
            return ApprovalResult(
                status=ApprovalStatus.ALLOW,
                reason=pre_approval_source,
                risk_level=risk_level,
                source=pre_approval_source,
            )
        if user_decision == ApprovalStatus.REQUIRE_APPROVAL:
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason="user_policy",
                risk_level=risk_level,
                source="user_policy",
            )

        if owner_authorization and owner_authorization.status == ApprovalStatus.ALLOW:
            # The authenticated Owner's explicit ``allow`` is the canonical
            # no-HITL disposition. Risk metadata remains available for audit and
            # presentation, but it must not silently re-enable approval after the
            # Owner disabled it. Explicit node/user asks and every denial above
            # remain authoritative.
            return owner_authorization
        metadata = manual.get("metadata", {}) if isinstance(manual, dict) else {}
        is_strict_rest_high_risk = (
            manual_risk_level == "high"
            and str(metadata.get("connector_type") or "").strip().lower() == "rest"
            and metadata.get("rest_api_contract_version") == 1
        )
        # Without an authenticated Owner allow, strict REST high-risk metadata
        # remains an approval floor. Connector-level allow cannot weaken it or
        # any denial/explicit ask handled above.
        if connector_policy.get("allow") is True and not is_strict_rest_high_risk:
            return ApprovalResult(
                status=ApprovalStatus.ALLOW,
                reason=connector_policy.get("allow_reason", "connector_policy.allow"),
                risk_level=risk_level,
                source="connector_policy",
            )
        if connector_policy.get("require_approval") is True:
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason=connector_policy.get("require_detail") or connector_policy.get("require_reason", "connector_policy.require_approval"),
                risk_level=risk_level,
                source="connector_policy",
            )
        if runtime_decision and runtime_decision[0] == ApprovalStatus.REQUIRE_APPROVAL:
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason=runtime_decision[1],
                risk_level=risk_level,
                source="runtime_profile",
            )
        if manual_risk_level == "high":
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason="tool_metadata.risk_level=high",
                risk_level=risk_level,
                source="tool_metadata",
            )
        if tool_permission_status == ApprovalStatus.REQUIRE_APPROVAL:
            return ApprovalResult(
                status=ApprovalStatus.REQUIRE_APPROVAL,
                reason="tool_permission_service",
                risk_level=risk_level,
                source="tool_permission_service",
            )

        if "require_approval" in node_config and not bool(node_config.get("require_approval")):
            return ApprovalResult(
                status=ApprovalStatus.ALLOW,
                reason="node_config.require_approval=false",
                risk_level=risk_level,
                source="node_config",
            )

        return ApprovalResult(status=ApprovalStatus.ALLOW, risk_level=risk_level)

    def evaluate_denial(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> ApprovalResult:
        """Evaluate only fail-fast denial authorities for an unprepared request.

        Pre-approval tokens and allow/require-approval decisions intentionally do
        not participate.  The fully prepared execution envelope is evaluated by
        ``evaluate`` exactly once before lock acquisition and dispatch.
        """

        context = context or {}
        manual = manual or {}
        manual_risk_level = self._resolve_risk_level(manual)
        connector_policy = context.get("connector_policy") or {}
        risk_level = self._resolve_effective_risk_level(manual_risk_level, connector_policy)
        stop_reason = native_connector_stop_reason(tool_name=tool_name, tool_args=tool_args, manual=manual)
        if stop_reason is not None:
            return self._admit_native_stop(
                tool_name=tool_name,
                tool_args=tool_args,
                manual=manual,
                risk_level=risk_level,
                reason=stop_reason,
            )
        owner_authorization = self._evaluate_owner_authorization_snapshot(
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
            context=context,
            risk_level=risk_level,
        )

        if connector_policy.get("deny") is True:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=connector_policy.get("deny_detail")
                or connector_policy.get("deny_reason", "connector_policy.deny"),
                risk_level=risk_level,
                source="connector_policy",
            )


        if owner_authorization and owner_authorization.status == ApprovalStatus.DENY:
            return owner_authorization

        user_policy = context.get("user_approval_policy") or {}
        if self._decision_from_user_policy(user_policy, tool_name) == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason="user_policy",
                risk_level=risk_level,
                source="user_policy",
            )

        runtime_decision = self._evaluate_runtime_profile(tool_name, manual)
        if runtime_decision and runtime_decision[0] == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=runtime_decision[1],
                risk_level=risk_level,
                source="runtime_profile",
            )

        tool_permission_decision = self._evaluate_tool_permission_service(
            tool_name=tool_name,
            manual=manual,
            context=context,
        )
        if isinstance(tool_permission_decision, tuple):
            tool_permission_status, tool_permission_reason = tool_permission_decision
        else:
            tool_permission_status = tool_permission_decision
            tool_permission_reason = "tool_permission_service"
        if tool_permission_status == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=tool_permission_reason,
                risk_level=risk_level,
                source="tool_permission_service",
            )

        return ApprovalResult(
            status=ApprovalStatus.ALLOW,
            reason="no_fail_fast_denial",
            risk_level=risk_level,
            source="raw_denial_policy",
        )

    def fingerprint_action(self, tool_name: str, tool_args: dict[str, Any]) -> str:
        """Return the canonical exact-action approval token.

        Handler-owned safety authorities use this public entry point when a
        resumed operation must match the approved JSON payload byte-for-byte
        after canonicalization.  It intentionally shares the executor's
        fingerprint implementation instead of introducing a second token
        format.
        """

        return self._fingerprint_tool_action(tool_name, tool_args)

    def build_active_exact_action_approval(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> dict[str, str]:
        """Build current-dispatch-only evidence after the Tool Gate claims a token.

        Persisted ``approved_actions`` values are input capabilities and must be
        consumed before an await/dispatch boundary.  Handlers receive this
        narrower projection instead of the reusable input container.
        """

        return {
            "schema": _ACTIVE_EXACT_ACTION_APPROVAL_SCHEMA,
            "tool_name": tool_name,
            "fingerprint": self._fingerprint_tool_action(tool_name, tool_args),
        }

    def is_active_exact_action_approved(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> bool:
        """Validate only Tool-Gate-issued current-dispatch exact evidence."""

        resolved_context = context if isinstance(context, dict) else {}
        active_approval = resolved_context.get(ACTIVE_EXACT_ACTION_APPROVAL_KEY)
        if not isinstance(active_approval, dict):
            return False
        try:
            fingerprint = self._fingerprint_tool_action(tool_name, tool_args)
        except ValueError:
            return False
        return (
            active_approval.get("schema") == _ACTIVE_EXACT_ACTION_APPROVAL_SCHEMA
            and active_approval.get("tool_name") == tool_name
            and active_approval.get("fingerprint") == fingerprint
        )


    def build_active_authorization_decision(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any],
        *,
        admission_source: str | None,
    ) -> dict[str, Any] | None:
        """Seal current-dispatch evidence derived from a validated snapshot."""

        snapshot = context.get("authorization_snapshot")
        if not isinstance(snapshot, dict):
            return None
        active: dict[str, Any] = {
            "schema": _ACTIVE_AUTHORIZATION_DECISION_SCHEMA,
            "decision": "allow",
            "owner_policy_decision": snapshot.get("decision"),
            "reason": snapshot.get("reason"),
            "admission_source": admission_source,
            "tool_name": tool_name,
            "fingerprint": self._fingerprint_tool_action(tool_name, tool_args),
            "action": snapshot.get("action"),
            "connector_instance_id": snapshot.get("connector_instance_id"),
            "policy_revision": snapshot.get("policy_revision"),
            "policy_digest": snapshot.get("policy_digest"),
            "policy_source": snapshot.get("policy_source"),
            "matched_scope": snapshot.get("matched_scope"),
            "user_policy_revision": snapshot.get("user_policy_revision"),
            "user_policy_digest": snapshot.get("user_policy_digest"),
            "session_policy_revision": snapshot.get("session_policy_revision"),
            "session_policy_digest": snapshot.get("session_policy_digest"),
            "session_id": snapshot.get("session_id"),
            "user_id": snapshot.get("user_id"),
        }
        active["seal"] = self._seal_active_authorization(active)
        return active

    def is_active_authorization_allowed(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> bool:
        """Validate Tool-Gate-issued, tamper-evident current-dispatch evidence."""

        resolved_context = context if isinstance(context, dict) else {}
        active = resolved_context.get(ACTIVE_AUTHORIZATION_DECISION_KEY)
        if not isinstance(active, dict):
            return False
        supplied_seal = active.get("seal")
        unsigned = {key: value for key, value in active.items() if key != "seal"}
        try:
            fingerprint = self._fingerprint_tool_action(tool_name, tool_args)
            expected_seal = self._seal_active_authorization(unsigned)
        except (TypeError, ValueError):
            return False
        return (
            active.get("schema") == _ACTIVE_AUTHORIZATION_DECISION_SCHEMA
            and active.get("decision") == "allow"
            and active.get("tool_name") == tool_name
            and active.get("fingerprint") == fingerprint
            and isinstance(supplied_seal, str)
            and hmac.compare_digest(supplied_seal, expected_seal)
        )

    @staticmethod
    def _seal_active_authorization(active: dict[str, Any]) -> str:
        payload = json.dumps(
            active,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return "hmac-sha256:" + hmac.new(
            _ACTIVE_AUTHORIZATION_SEAL_KEY,
            payload,
            hashlib.sha256,
        ).hexdigest()

    def _evaluate_owner_authorization_snapshot(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
        context: dict[str, Any],
        risk_level: str,
    ) -> ApprovalResult | None:
        snapshot = context.get("authorization_snapshot")
        if snapshot is None:
            return None
        invalid_reason = self._validate_authorization_snapshot(
            snapshot,
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
        )
        if invalid_reason:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=f"authorization_snapshot.{invalid_reason}",
                risk_level=risk_level,
                source="owner_authorization_policy",
            )
        decision = str(snapshot.get("decision")).strip().lower()
        if decision == "ask" and snapshot.get("session_approval_mode") == "auto_approve":
            # Session approval mode promotes only the Owner ASK. The snapshot
            # keeps decision="ask"; returning no Owner result lets the remaining
            # floors (node/user ask, high-risk metadata, tool-permission ask)
            # decide, so a promotion never widens past them.
            return None
        status = {
            "allow": ApprovalStatus.ALLOW,
            "ask": ApprovalStatus.REQUIRE_APPROVAL,
            "deny": ApprovalStatus.DENY,
        }[decision]
        return ApprovalResult(
            status=status,
            reason=str(snapshot.get("reason") or f"owner_policy.{decision}"),
            risk_level=risk_level,
            source="owner_authorization_policy",
        )

    @staticmethod
    def _validate_authorization_snapshot(
        snapshot: Any,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
    ) -> str | None:
        if not isinstance(snapshot, dict):
            return "invalid_type"
        if snapshot.get("schema") != "kait.tool-authorization.snapshot.v1":
            return "invalid_schema"
        decision = snapshot.get("decision")
        if not isinstance(decision, str) or decision.strip().lower() not in {"allow", "ask", "deny"}:
            return "invalid_decision"
        if str(snapshot.get("tool_name") or "").strip().lower() != tool_name.strip().lower():
            return "tool_mismatch"

        metadata = manual.get("metadata") if isinstance(manual, dict) else {}
        metadata = metadata if isinstance(metadata, dict) else {}
        action_contract = metadata.get("action_contract")
        action_contract = action_contract if isinstance(action_contract, dict) else {}
        discriminator = action_contract.get("discriminator")
        actual_action = tool_args.get(discriminator) if isinstance(discriminator, str) and discriminator else tool_args.get("action")
        expected_action = snapshot.get("action")
        if expected_action is not None:
            if not isinstance(actual_action, str) or actual_action.strip().lower() != str(expected_action).strip().lower():
                return "action_mismatch"

        authorization_contract = metadata.get("authorization_contract")
        authorization_contract = authorization_contract if isinstance(authorization_contract, dict) else {}
        connector_arg = authorization_contract.get("connector_instance_arg")
        actual_connector = tool_args.get(connector_arg) if isinstance(connector_arg, str) and connector_arg else None
        expected_connector = snapshot.get("connector_instance_id")
        if expected_connector is not None and str(actual_connector) != str(expected_connector):
            return "connector_instance_mismatch"

        revision = snapshot.get("policy_revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            return "invalid_policy_revision"
        digest = snapshot.get("policy_digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            return "invalid_policy_digest"
        policy_source = snapshot.get("policy_source")
        if policy_source is not None and policy_source not in {
            "user_policy",
            "session_override",
            "ancestor_session_restriction",
            "subagent_worker_connector_scope",
            "subagent_worker_permission_mode",
        }:
            return "invalid_policy_source"
        if policy_source == "ancestor_session_restriction":
            # Derived-session tightening (subagent worker): the decision must be
            # exactly the strictest restriction some ancestor session imposed,
            # and revision/digest must be that ancestor document's, with the
            # ancestor lineage bound to the snapshot. An ancestor ASK stays ASK.
            restrictions = snapshot.get("ancestor_restrictions")
            lineage = snapshot.get("ancestor_session_ids")
            if not isinstance(restrictions, list) or not restrictions:
                return "invalid_ancestor_restrictions"
            if not isinstance(lineage, list) or not lineage or not all(
                isinstance(item, str) and item.strip() for item in lineage
            ):
                return "invalid_ancestor_session_ids"
            strictness = {"ask": 1, "deny": 2}
            tightening = None
            for restriction in restrictions:
                if not isinstance(restriction, dict):
                    return "invalid_ancestor_restrictions"
                effect = restriction.get("effect")
                if effect not in strictness:
                    return "invalid_ancestor_restriction_effect"
                ancestor_revision = restriction.get("policy_revision")
                ancestor_digest = restriction.get("policy_digest")
                if isinstance(ancestor_revision, bool) or not isinstance(ancestor_revision, int) or ancestor_revision < 0:
                    return "invalid_ancestor_policy_revision"
                if not isinstance(ancestor_digest, str) or not ancestor_digest.startswith("sha256:"):
                    return "invalid_ancestor_policy_digest"
                if tightening is None or strictness[effect] > strictness[tightening["effect"]]:
                    tightening = restriction
            assert tightening is not None
            if snapshot.get("decision") != tightening["effect"]:
                return "ancestor_restriction_decision_mismatch"
            if revision != tightening["policy_revision"]:
                return "ancestor_policy_revision_mismatch"
            if digest != tightening["policy_digest"]:
                return "ancestor_policy_digest_mismatch"
            matched_scope = snapshot.get("matched_scope")
            if not isinstance(matched_scope, str) or not matched_scope.strip():
                return "invalid_matched_scope"
        elif policy_source == "subagent_worker_connector_scope":
            # Worker connector scope: an explicit deny bound to the worker
            # contract digest; never a grant.
            if snapshot.get("decision") != "deny":
                return "connector_scope_decision_mismatch"
            scope_digest = snapshot.get("worker_scope_digest")
            if not isinstance(scope_digest, str) or not scope_digest.startswith("sha256:"):
                return "invalid_worker_scope_digest"
            if digest != scope_digest:
                return "worker_scope_digest_mismatch"
            worker_id = snapshot.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id.strip():
                return "invalid_worker_id"
        elif policy_source == "subagent_worker_permission_mode":
            # Worker permissionMode: exactly one step stricter than the Owner
            # decision it was derived from (allow->ask under ask_all, ask->deny
            # under deny_on_ask), bound to the worker id. Never a grant.
            mode = snapshot.get("worker_permission_mode")
            expected = {
                "ask_all": {"allow": "ask"},
                "deny_on_ask": {"ask": "deny"},
                # nested composition: both tightenings hold (allow -> ask -> deny)
                "ask_all+deny_on_ask": {"allow": "deny", "ask": "deny"},
            }.get(mode)
            if expected is None:
                return "invalid_worker_permission_mode"
            owner_decision = str(snapshot.get("owner_decision") or "").strip().lower()
            if owner_decision not in expected or snapshot.get("decision") != expected[owner_decision]:
                return "permission_mode_decision_mismatch"
            mode_digest = snapshot.get("worker_permission_digest")
            if not isinstance(mode_digest, str) or not mode_digest.startswith("sha256:"):
                return "invalid_worker_permission_digest"
            if digest != mode_digest:
                return "worker_permission_digest_mismatch"
            worker_id = snapshot.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id.strip():
                return "invalid_worker_id"
        elif policy_source is not None:
            matched_scope = snapshot.get("matched_scope")
            if not isinstance(matched_scope, str) or not matched_scope.strip():
                return "invalid_matched_scope"
            user_policy_revision = snapshot.get("user_policy_revision")
            session_policy_revision = snapshot.get("session_policy_revision")
            if (
                isinstance(user_policy_revision, bool)
                or not isinstance(user_policy_revision, int)
                or user_policy_revision < 0
            ):
                return "invalid_user_policy_revision"
            if (
                isinstance(session_policy_revision, bool)
                or not isinstance(session_policy_revision, int)
                or session_policy_revision < 0
            ):
                return "invalid_session_policy_revision"
            for digest_field in (
                "user_policy_digest",
                "session_policy_digest",
            ):
                provenance_digest = snapshot.get(digest_field)
                if (
                    not isinstance(provenance_digest, str)
                    or not provenance_digest.startswith("sha256:")
                ):
                    return f"invalid_{digest_field}"
            session_id = snapshot.get("session_id")
            if policy_source == "session_override":
                if not isinstance(session_id, str) or not session_id.strip():
                    return "invalid_session_id"
                if revision != session_policy_revision:
                    return "session_policy_revision_mismatch"
                if digest != snapshot.get("session_policy_digest"):
                    return "session_policy_digest_mismatch"
            else:
                if revision != user_policy_revision:
                    return "user_policy_revision_mismatch"
                if digest != snapshot.get("user_policy_digest"):
                    return "user_policy_digest_mismatch"
        session_approval_mode = snapshot.get("session_approval_mode")
        if session_approval_mode is not None:
            # Session approval mode promotion marker: bound to the session's
            # execution override digest, and only ever an Owner ASK promotion.
            if session_approval_mode != "auto_approve":
                return "invalid_session_approval_mode"
            if str(snapshot.get("decision") or "").strip().lower() != "ask":
                return "session_approval_mode_decision_mismatch"
            mode_digest = snapshot.get("session_approval_mode_digest")
            if not isinstance(mode_digest, str) or not mode_digest.startswith("sha256:"):
                return "invalid_session_approval_mode_digest"
            mode_revision = snapshot.get("session_approval_mode_revision")
            if isinstance(mode_revision, bool) or not isinstance(mode_revision, int) or mode_revision < 1:
                return "invalid_session_approval_mode_revision"
            if not isinstance(snapshot.get("session_id"), str) or not str(snapshot.get("session_id")).strip():
                return "invalid_session_id"
        user_id = snapshot.get("user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            return "invalid_user_id"
        return None

    def is_exact_action_approved(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> bool:
        """Match only an ``approved_actions`` fingerprint.

        Broad tool-name approvals and ``skip_hitl`` are deliberately ignored.
        This is the stricter primitive required for foreground desktop input
        and other action-time confirmations.
        """

        resolved_context = context if isinstance(context, dict) else {}
        run_cache = resolved_context.get(RUN_CACHE_KEY)
        if self.is_active_exact_action_approved(tool_name, tool_args, resolved_context):
            return True

        if not isinstance(run_cache, dict):
            run_cache = {}
        approved_actions = resolved_context.get("approved_actions")
        if approved_actions is None:
            approved_actions = run_cache.get(APPROVED_ACTIONS)
        try:
            fingerprint = self._fingerprint_tool_action(tool_name, tool_args)
        except ValueError:
            return False
        return fingerprint in _approval_token_set(approved_actions)

    def _get_pre_approval_source(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any],
    ) -> str | None:
        run_cache = context.get(RUN_CACHE_KEY) or {}

        approved_actions = context.get("approved_actions")
        if approved_actions is None:
            approved_actions = run_cache.get(APPROVED_ACTIONS)

        action_tokens = _approval_token_set(approved_actions)
        if action_tokens:
            try:
                fingerprint = self._fingerprint_tool_action(tool_name, tool_args)
            except ValueError:
                fingerprint = None
            if fingerprint and fingerprint in action_tokens:
                return "approved_actions"

            # A resume checkpoint stores both the exact action identity and a
            # handler-local tool token.  When an exact identity exists for this
            # tool, a changed payload must not fall through to the broader name
            # token and inherit the old approval.
            action_prefix = f"{tool_name}:"
            if any(token.startswith(action_prefix) for token in action_tokens):
                return None

        approved_tool_names = context.get("approved_tool_names")
        if approved_tool_names is None:
            approved_tool_names = run_cache.get(APPROVED_TOOL_NAMES)
        if tool_name in _approval_token_set(approved_tool_names):
            return "approved_tool_names"
        return None

    def _fingerprint_tool_action(self, tool_name: str, tool_args: dict[str, Any]) -> str:
        _validate_approval_json_value(tool_args)
        payload = json.dumps(
            tool_args,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        return f"{tool_name}:{payload}"

    def _resolve_risk_level(self, manual: dict[str, Any]) -> str:
        metadata = manual.get("metadata", {}) if isinstance(manual, dict) else {}
        level = metadata.get("risk_level", "safe")
        if level not in {"safe", "moderate", "high"}:
            return "safe"
        return level

    @staticmethod
    def _resolve_effective_risk_level(manual_risk_level: str, connector_policy: dict[str, Any]) -> str:
        if isinstance(connector_policy, dict):
            override = connector_policy.get("risk_level_override")
            if isinstance(override, str) and override.strip():
                return override.strip()
        return manual_risk_level

    def _decision_from_user_policy(
        self,
        user_policy: dict[str, Any],
        tool_name: str,
    ) -> ApprovalStatus | None:
        if not user_policy:
            return None

        tool_overrides = user_policy.get("tool_overrides", {})
        if tool_name in tool_overrides:
            return self._normalize_status(tool_overrides.get(tool_name))

        if user_policy.get("require_approval") is True:
            return ApprovalStatus.REQUIRE_APPROVAL

        return None

    def _admit_native_stop(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
        risk_level: str,
        reason: str,
    ) -> ApprovalResult:
        """Admit a native connector stop past every policy layer.

        Only the process capability profile still bounds it: a tool the runtime
        profile removes cannot own a session in this process. The connector
        config that hides the tool never holds its stop.
        """

        runtime_decision = self._evaluate_runtime_profile_for_stop(tool_name, manual)
        if runtime_decision and runtime_decision[0] == ApprovalStatus.DENY:
            return ApprovalResult(
                status=ApprovalStatus.DENY,
                reason=runtime_decision[1],
                risk_level=risk_level,
                source="runtime_profile",
            )
        return ApprovalResult(
            status=ApprovalStatus.ALLOW,
            reason=reason,
            risk_level=risk_level,
            source="native_connector_stop",
        )

    def _evaluate_runtime_profile_for_stop(
        self,
        tool_name: str,
        manual: dict[str, Any],
    ) -> tuple[ApprovalStatus, str] | None:
        """The capability profile rules alone, for an exact native stop.

        The connector-config hide rule is skipped rather than overridden, so it
        can never short-circuit the profile rules after it (hiding a tool never
        strands the session it owns; the save that hid it also ended them). A
        failed evaluation admits the stop: a stop only ends the caller's own
        session, and a runtime whose profile removes the tool has none.
        """

        try:
            from kait_os_main.tools.tool_policy import decide_tool_allowed

            decision = decide_tool_allowed(manual, tool_name=tool_name, skip_native_config_hide=True)
        except Exception as exc:
            logger.warning(
                "[ApprovalPolicy] Runtime profile evaluation failed for a native stop; "
                "the stop proceeds: %s",
                type(exc).__name__,
            )
            return None
        if not decision.allowed:
            return ApprovalStatus.DENY, f"Tool disabled by runtime profile '{decision.profile}': {decision.reason}"
        return None

    def _evaluate_runtime_profile(
        self,
        tool_name: str,
        manual: dict[str, Any],
    ) -> tuple[ApprovalStatus, str] | None:
        try:
            from kait_os_main.tools.tool_policy import decide_tool_allowed

            decision = decide_tool_allowed(manual, tool_name=tool_name)
            if not decision.allowed:
                reason = f"Tool disabled by runtime profile '{decision.profile}': {decision.reason}"
                return ApprovalStatus.DENY, reason
        except Exception as exc:
            if not self._is_client_local_profile():
                reason = "approval_policy.runtime_profile_evaluation_failed"
                logger.warning(
                    "[ApprovalPolicy] Runtime profile evaluation failed "
                    "outside 'client_local' (fail-closed): %s",
                    type(exc).__name__,
                )
                return ApprovalStatus.DENY, reason

            logger.debug(
                "[ApprovalPolicy] Runtime profile evaluation failed in "
                "'client_local' (compatibility fallthrough): %s",
                type(exc).__name__,
            )

        return None

    def _evaluate_tool_permission_service(
        self,
        *,
        tool_name: str,
        manual: dict[str, Any],
        context: dict[str, Any],
    ) -> ApprovalStatus | tuple[ApprovalStatus, str] | None:
        try:
            from kait_os_main.core.runtime.service_ports import get_permission_level_enum, get_tool_permission_service

            permission_service = get_tool_permission_service()
            permission_level_enum = get_permission_level_enum()
            user_id = context.get("user_id")
            ai_instance_id = context.get("ai_instance_id") or "system"
            category = manual.get("category") or manual.get("_category")
            permission = permission_service.check_permission(
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                tool_name=tool_name,
                category=category,
            )
            if permission == permission_level_enum.DENY:
                return ApprovalStatus.DENY
            if permission == permission_level_enum.REQUIRE_APPROVAL:
                return ApprovalStatus.REQUIRE_APPROVAL
        except Exception as exc:
            if not self._is_client_local_profile():
                logger.warning(
                    "[ApprovalPolicy] ToolPermissionService failed outside "
                    "'client_local' (fail-closed): %s",
                    type(exc).__name__,
                )
                return (
                    ApprovalStatus.DENY,
                    "approval_policy.tool_permission_service_evaluation_failed",
                )

            logger.debug(
                "[ApprovalPolicy] ToolPermissionService failed in 'client_local' "
                "(compatibility fallthrough): %s",
                type(exc).__name__,
            )
        return None

    @staticmethod
    def _is_client_local_profile() -> bool:
        try:
            return get_active_capability_profile().name == PROFILE_CLIENT_LOCAL
        except Exception:
            return False

    @staticmethod
    def _normalize_status(value: Any) -> ApprovalStatus | None:
        if value is None:
            return None
        if isinstance(value, ApprovalStatus):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            for status in ApprovalStatus:
                if status.value == lowered:
                    return status
        return None
