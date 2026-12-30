"""Approval and connector policy mixin for tool executor."""

from __future__ import annotations

import logging
from threading import Lock
from typing import Any

from kait_os_main.core.common.run_cache_keys import APPROVED_ACTIONS, APPROVED_TOOL_NAMES, RUN_CACHE_KEY
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.runtime import service_ports
from kait_os_main.tools.tool_context import get_tool_execution_context

logger = logging.getLogger(__name__)

_exact_approval_claim_lock = Lock()


class ToolExecutorApprovalsMixin:
    user: Any
    ai_instance_id: Any
    session_id: Any

    def _build_approval_context(self, context: dict[str, Any] | None = None) -> dict[str, Any]:
        approval_context: dict[str, Any] = {}
        tool_context = get_tool_execution_context()
        if tool_context:
            untrusted_authorization_keys = {
                "authorization_document",
                "authorization_snapshot",
                "tool_authorization",
                "trusted_authorization_document",
                "_active_authorization_decision",
            }
            approval_context.update(
                {
                    key: value
                    for key, value in tool_context.items()
                    if key not in untrusted_authorization_keys
                }
            )
        if context:
            approval_context.update(context)

        if not approval_context.get("user_id"):
            resolved_user_id = extract_user_id_candidate(self.user)
            if resolved_user_id is not None:
                approval_context["user_id"] = str(resolved_user_id)
        if self.ai_instance_id:
            approval_context.setdefault("ai_instance_id", str(self.ai_instance_id))
        if self.session_id:
            approval_context.setdefault("session_id", self.session_id)
        return approval_context

    @staticmethod
    def _strip_broad_approval_state(context: dict[str, Any] | None) -> None:
        """Remove broad replay state without disturbing unrelated run-cache entries."""

        if not isinstance(context, dict):
            return
        context.pop("skip_hitl", None)
        context.pop("approved_actions", None)
        context.pop("approved_tool_names", None)

        run_cache = context.get(RUN_CACHE_KEY)
        if isinstance(run_cache, dict):
            sanitized_run_cache = dict(run_cache)
            sanitized_run_cache.pop(APPROVED_ACTIONS, None)
            sanitized_run_cache.pop(APPROVED_TOOL_NAMES, None)
            context[RUN_CACHE_KEY] = sanitized_run_cache

    @staticmethod
    def _consume_token(container: dict[str, Any], key: str, token: str) -> None:
        value = container.get(key)
        if isinstance(value, list):
            value[:] = [item for item in value if item != token]
            return
        if isinstance(value, set):
            value.discard(token)
            return
        if isinstance(value, (tuple, frozenset)):
            container[key] = [item for item in value if item != token]

    def _claim_exact_action_approval(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any] | None,
    ) -> str | None:
        """Atomically consume one exact approval from every request projection.

        The claim happens before the first await so two executions sharing the
        same mutable resume context cannot both inherit the same capability.
        Consumption is final even when later policy checks or dispatch fail.
        """

        if not isinstance(context, dict):
            return None

        from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService

        try:
            fingerprint = ApprovalPolicyService().fingerprint_action(tool_name, tool_args)
        except ValueError:
            return None

        contexts = [context]
        tool_context = get_tool_execution_context()
        if isinstance(tool_context, dict) and tool_context is not context:
            contexts.append(tool_context)

        with _exact_approval_claim_lock:
            found = False
            for candidate in contexts:
                approved_actions = candidate.get("approved_actions")
                run_cache = candidate.get(RUN_CACHE_KEY)
                if fingerprint in set(approved_actions or ()) if isinstance(
                    approved_actions, (list, tuple, set, frozenset)
                ) else False:
                    found = True
                if isinstance(run_cache, dict):
                    cached_actions = run_cache.get(APPROVED_ACTIONS)
                    if fingerprint in set(cached_actions or ()) if isinstance(
                        cached_actions, (list, tuple, set, frozenset)
                    ) else False:
                        found = True
            if not found:
                return None

            for candidate in contexts:
                candidate.pop("skip_hitl", None)
                self._consume_token(candidate, "approved_actions", fingerprint)
                self._consume_token(candidate, "approved_tool_names", tool_name)
                run_cache = candidate.get(RUN_CACHE_KEY)
                if isinstance(run_cache, dict):
                    self._consume_token(run_cache, APPROVED_ACTIONS, fingerprint)
                    self._consume_token(run_cache, APPROVED_TOOL_NAMES, tool_name)
        return fingerprint

    def _claim_shell_policy_fingerprint(
        self,
        *,
        tool_call_id: str,
        expected_fingerprint: str,
        context: dict[str, Any] | None,
    ) -> bool:
        """Atomically consume one resolved-shell approval fingerprint."""

        if not tool_call_id or not expected_fingerprint or not isinstance(context, dict):
            return False

        contexts = [context]
        tool_context = get_tool_execution_context()
        if isinstance(tool_context, dict) and tool_context is not context:
            contexts.append(tool_context)

        with _exact_approval_claim_lock:
            found = any(
                isinstance(candidate.get("_approved_shell_policy_fingerprints"), dict)
                and candidate["_approved_shell_policy_fingerprints"].get(tool_call_id)
                == expected_fingerprint
                for candidate in contexts
            )
            if not found:
                return False

            for candidate in contexts:
                candidate.pop("skip_hitl", None)
                fingerprints = candidate.get("_approved_shell_policy_fingerprints")
                if not isinstance(fingerprints, dict):
                    continue
                remaining = dict(fingerprints)
                remaining.pop(tool_call_id, None)
                if remaining:
                    candidate["_approved_shell_policy_fingerprints"] = remaining
                else:
                    candidate.pop("_approved_shell_policy_fingerprints", None)
        return True

    @staticmethod
    def _clear_active_exact_action_approval(context: dict[str, Any] | None) -> None:
        if not isinstance(context, dict):
            return
        from kait_os_main.core.permissions.approval_policy import (
            ACTIVE_AUTHORIZATION_DECISION_KEY,
            ACTIVE_EXACT_ACTION_APPROVAL_KEY,
        )

        context.pop(ACTIVE_EXACT_ACTION_APPROVAL_KEY, None)
        context.pop(ACTIVE_AUTHORIZATION_DECISION_KEY, None)

    async def _apply_raw_denial_policy(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> None:
        """Fail fast on explicit denials without approving the raw envelope."""

        from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, ApprovalStatus

        permission_level = service_ports.get_permission_level_enum()
        tool_permission_error_type = service_ports.get_tool_permission_error_type()
        approval_context = self._build_approval_context(context)
        connector_policy = await self._resolve_connector_policy(
            manual=manual,
            tool_name=tool_name,
            tool_args=tool_args,
            context=approval_context,
        )
        if connector_policy:
            approval_context["connector_policy"] = connector_policy

        result = ApprovalPolicyService().evaluate_denial(
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
            context=approval_context,
        )
        if result.status == ApprovalStatus.DENY:
            from kait_os_main.tools.tool_executor_parts.core.runtime.codex_inner_approval import (
                discard_codex_inner_approval_grant,
            )

            discard_codex_inner_approval_grant(approval_context)
            raise tool_permission_error_type(
                tool_name=tool_name,
                reason=result.reason or "Tool execution denied by approval policy",
                permission_level=permission_level.DENY,
            )

        from kait_os_main.tools.tool_executor_parts.core.runtime.codex_inner_approval import (
            admit_codex_inner_approval_grant_raw,
        )

        admit_codex_inner_approval_grant_raw(
            context=approval_context,
            tool_name=tool_name,
            raw_tool_args=tool_args,
        )

    async def _apply_approval_policy(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        manual: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> None:
        from kait_os_main.core.permissions.approval_policy import (
            ACTIVE_AUTHORIZATION_DECISION_KEY,
            ACTIVE_EXACT_ACTION_APPROVAL_KEY,
            ApprovalPolicyService,
            ApprovalStatus,
            HITLInterrupt,
        )

        permission_level = service_ports.get_permission_level_enum()
        tool_permission_error_type = service_ports.get_tool_permission_error_type()
        approval_service = ApprovalPolicyService()
        if isinstance(context, dict):
            context.pop(ACTIVE_EXACT_ACTION_APPROVAL_KEY, None)
            context.pop(ACTIVE_AUTHORIZATION_DECISION_KEY, None)

        from kait_os_main.tools.tool_executor_parts.core.runtime.codex_inner_approval import (
            consume_codex_inner_approval_grant_prepared,
        )

        from kait_os_main.tools.handlers.ask.handler import claim_question_completion

        question_completion = claim_question_completion(
            tool_name=tool_name, tool_args=tool_args, manual=manual, context=context,
        )
        prepared_approval = consume_codex_inner_approval_grant_prepared(
            context=context,
            tool_name=tool_name,
            prepared_tool_args=tool_args,
        )
        claimed_approval = None
        if prepared_approval is None and not question_completion:
            claimed_approval = self._claim_exact_action_approval(
                tool_name=tool_name,
                tool_args=tool_args,
                context=context,
            )
        active_exact_approval = prepared_approval or claimed_approval
        if question_completion:
            context.pop("skip_hitl", None)
        elif prepared_approval is not None:
            # A sealed Codex grant is narrower than any request-global replay
            # state. Consume it before the broad skip check, then remove only
            # the broad approval keys from the actual dispatch context.
            self._strip_broad_approval_state(context)
        elif claimed_approval is not None:
            # The exact input token was already consumed atomically. Do not let
            # a paired broad skip/name token become a second authority.
            if isinstance(context, dict):
                context.pop("skip_hitl", None)
        elif context and context.get("skip_hitl"):
            if not isinstance(context.get("authorization_snapshot"), dict):
                logger.debug("[ToolExecutor] Skipping HITL check (legacy pre-approved): %s", tool_name)
                return
            # A broad compatibility flag is not an Owner-policy capability.
            # Keep it only for legacy/no-snapshot execution; authenticated Owner
            # deny/ask/allow must continue through the canonical Gate.
            context.pop("skip_hitl", None)

        approval_context = self._build_approval_context(context)
        if active_exact_approval is not None or question_completion:
            # Request-global tool context is merged again by the approval
            # builder, so clear its broad replay state before evaluating the
            # canonical prepared envelope.
            self._strip_broad_approval_state(approval_context)
        connector_policy = await self._resolve_connector_policy(
            manual=manual,
            tool_name=tool_name,
            tool_args=tool_args,
            context=approval_context,
        )
        if connector_policy:
            approval_context["connector_policy"] = connector_policy

        if active_exact_approval is not None or question_completion:
            # A one-shot exact grant may authorize only after every explicit
            # denial authority has evaluated the canonical prepared envelope.
            denial_result = approval_service.evaluate_denial(
                tool_name=tool_name,
                tool_args=tool_args,
                manual=manual,
                context=approval_context,
            )
            if denial_result.status == ApprovalStatus.DENY:
                raise tool_permission_error_type(
                    tool_name=tool_name,
                    reason=denial_result.reason or "Tool execution denied by approval policy",
                    permission_level=permission_level.DENY,
                )
            if question_completion:
                # This is only the already-answered native ASK response. Do not
                # mint approved_actions or an active authorization for other work.
                return
            approval_context["approved_actions"] = [active_exact_approval]

        result = approval_service.evaluate(
            tool_name=tool_name,
            tool_args=tool_args,
            manual=manual,
            context=approval_context,
        )

        if result.status == ApprovalStatus.DENY:
            raise tool_permission_error_type(
                tool_name=tool_name,
                reason=result.reason or "Tool execution denied by approval policy",
                permission_level=permission_level.DENY,
            )

        if result.status == ApprovalStatus.REQUIRE_APPROVAL:
            from kait_os_main.core.permissions.generation_consent import generation_notice

            from .external_input import restricted_observation

            notice = generation_notice(tool_name, tool_args) if restricted_observation(approval_context) else None
            node_id = approval_context.get("node_id")
            pending_output = approval_context.get("pending_output")
            if pending_output is None:
                pending_output = approval_context.get("current_input")
            raise HITLInterrupt(
                tool_name=tool_name,
                skeleton_args=tool_args,
                reason=notice or result.reason or "Tool execution requires approval",
                risk_level="high" if notice else result.risk_level,
                node_id=node_id,
                continue_node_id=approval_context.get("continue_node_id") or node_id,
                pending_output=pending_output,
            )

        if active_exact_approval is not None and isinstance(context, dict):
            context[ACTIVE_EXACT_ACTION_APPROVAL_KEY] = approval_service.build_active_exact_action_approval(
                tool_name,
                tool_args,
            )


        if isinstance(context, dict) and isinstance(approval_context.get("authorization_snapshot"), dict):
            active_authorization = approval_service.build_active_authorization_decision(
                tool_name,
                tool_args,
                approval_context,
                admission_source=result.source,
            )
            if active_authorization is not None:
                context[ACTIVE_AUTHORIZATION_DECISION_KEY] = active_authorization

        if result.source == "approved_tool_names":
            run_cache = approval_context.get(RUN_CACHE_KEY)
            if isinstance(run_cache, dict):
                approved_tool_names = run_cache.get(APPROVED_TOOL_NAMES)
                if approved_tool_names:
                    run_cache[APPROVED_TOOL_NAMES] = [item for item in approved_tool_names if item != tool_name]

    async def _resolve_connector_policy(
        self,
        *,
        manual: dict[str, Any],
        tool_name: str,
        tool_args: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        policy: dict[str, Any] = {}

        connector_policy = await self._resolve_connector_policy_from_connector(manual=manual, context=context)
        if connector_policy:
            policy.update(connector_policy)

        external_policy = await service_ports.get_tool_permission_service().resolve_tool_policy(
            tool_name=tool_name,
            tool_args=tool_args,
            context=context,
            manual=manual,
        )
        if external_policy:
            policy.update(external_policy)

        return self._normalize_connector_policy(policy)

    @staticmethod
    def _normalize_connector_policy(policy: dict[str, Any]) -> dict[str, Any]:
        """
        connector_policy 충돌 상태를 단일 결정으로 정규화한다.

        우선순위:
        1) deny
        2) allow
        3) require_approval
        """
        if not isinstance(policy, dict) or not policy:
            return {}

        normalized = dict(policy)
        is_deny = normalized.get("deny") is True
        is_allow = normalized.get("allow") is True
        is_require_approval = normalized.get("require_approval") is True

        if is_deny:
            normalized.pop("allow", None)
            normalized.pop("allow_reason", None)
            normalized.pop("require_approval", None)
            normalized.pop("require_reason", None)
            return normalized

        if is_allow:
            normalized.pop("require_approval", None)
            normalized.pop("require_reason", None)
            return normalized

        if is_require_approval:
            normalized.pop("allow", None)
            normalized.pop("allow_reason", None)

        return normalized

    async def _resolve_connector_policy_from_connector(
        self,
        *,
        manual: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        metadata = manual.get("metadata", {}) if isinstance(manual, dict) else {}
        connector_id = metadata.get("connector_id")
        if not connector_id:
            return {}

        connector_type = str(metadata.get("connector_type") or "").strip().lower()
        if connector_type == "native":
            # Native connector policy is owned by runtime config providers and
            # ToolPermissionService. Do not add a per-call UserConnector DB read
            # to this approval hot path for native tools such as file_ops and discovery.
            return {}

        db = context.get("db")
        user_id = context.get("user_id")
        if not db or not user_id:
            return {}

        try:
            from kait_os_main.crud.user import crud_user_connector

            connector = await crud_user_connector.get_connector(db, user_id, connector_id)
            config = connector.config if connector else {}
            if isinstance(config, dict):
                policy = config.get("approval_policy") or {}
                if isinstance(policy, dict):
                    return policy
        except Exception as exc:
            logger.error("[ToolExecutor] Connector policy unavailable: %s", type(exc).__name__)
            return {"deny": True, "deny_reason": "connector_policy_unavailable"}

        return {}
