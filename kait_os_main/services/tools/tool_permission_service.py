"""
Tool Permission Service

도구 실행 전 사용자의 권한 설정을 확인하는 안전장치.
권한 계층: Tool Level > Category Level > Default Policy
"""

import logging
import sys
from enum import Enum
from uuid import UUID

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.runtime import service_ports
from kait_os_main.tools.handlers.filesystem.file_ops_contract import (
    is_file_ops_action_declared,
    resolve_file_ops_filesystem_action,
)
from kait_os_main.tools.handlers.terminal.shell_args import (
    normalize_shell_action_command_args,
    normalize_shell_action_value,
)
from kait_os_main.tools.handlers.terminal.shell_command_rules import evaluate_shell_command_rules
from kait_os_main.tools.handlers.terminal.shell_semantic_preflight import analyze_shell_execution_input

logger = logging.getLogger(__name__)

SHELL_POLICY_ACTION_BY_ACTION = {
    "info": "info",
    "run": "run",
    "run_and_wait": "run_and_wait",
    "status": "status",
    "logs": "logs",
    "input": "input",
    "kill": "kill",
}
SHELL_FIXED_ACTION_BY_TOOL_NAME = {
    "bash": "run",
    "bash_executor": "run",
    "run_command": "run",
    "run_and_wait": "run_and_wait",
    "command_status": "status",
    "send_command_input": "input",
    "read_terminal": "logs",
}
TERMINAL_ACTION_SET = frozenset({"spawn", "send", "send_key", "read", "close", "list", "resize", "export_buffer"})
TERMINAL_POLICY_ACTION_BY_ACTION = {
    "spawn": "spawn",
    "send": "send_command",
    "send_key": "send_command",
    "export_buffer": "export_buffer",
    "close": "close",
}
TERMINAL_SAFE_ACTION_SET = frozenset({"read", "list", "resize"})
FILESYSTEM_POLICY_DOMAIN_SET = frozenset({"filesystem", "file"})
_ACTION_NAMESPACED_POLICY_TOOLS = frozenset({"shell", "terminal"})


def _split_namespaced_policy_tool_name(normalized_tool_name: str) -> tuple[str, str | None]:
    """Return connector base name plus dotted action suffix for action-scoped tool names.

    Some runtime/read-model surfaces address action-union tools as `shell.run` or
    `shell.run_and_wait`, while the connector policy owner is still the unified
    `shell` tool.  Keep the policy decision at the connector owner instead of
    falling through to the broad `system` category HITL fallback.
    """
    base_name, separator, action_suffix = normalized_tool_name.partition(".")
    if separator and base_name in _ACTION_NAMESPACED_POLICY_TOOLS:
        normalized_action = action_suffix.strip().lower().replace("-", "_")
        if normalized_action:
            return base_name, normalized_action
    return normalized_tool_name, None


def _normalize_action_policy(value: object) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"allow", "ask", "deny"}:
        return normalized
    return "deny"


def _resolve_connector_action_policy(config: object, action: str) -> str:
    if not bool(getattr(config, "enabled", True)):
        return "deny"
    dangerous_actions = getattr(config, "dangerous_actions", None)
    normalized_actions = dangerous_actions if isinstance(dangerous_actions, dict) else {}
    try:
        default_actions = getattr(type(config)(), "dangerous_actions", None)
    except Exception:
        default_actions = None
    if isinstance(default_actions, dict):
        normalized_actions = {**default_actions, **normalized_actions}
    return _normalize_action_policy(normalized_actions.get(action, "deny"))


class PermissionLevel(str, Enum):
    """도구 권한 레벨"""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ToolPermissionError(PermissionError):
    """도구 권한 거부 예외"""

    def __init__(self, tool_name: str, reason: str, permission_level: PermissionLevel):
        self.tool_name = tool_name
        self.reason = reason
        self.permission_level = permission_level
        super().__init__(f"Tool '{tool_name}' access denied: {reason}")


# 하위 호환성을 위한 도구 매핑 (이전 ToolExecutor의 DEFAULT_FS_ACTIONS)
FALLBACK_FS_ACTIONS = {
    "delete_file": "delete",
    "write_file": "overwrite",
    "edit_file": "overwrite",
    "move_file": "overwrite",
    "copy_file": "copy",
    "create_directory": "mkdir",
}
FILE_OPS_UNMAPPED_DENY_REASON_PREFIX = "filesystem_config.file_ops_action_unmapped"


def _policy_to_decision(policy_value: object, *, reason_prefix: str) -> dict[str, object]:
    policy = str(policy_value or "").strip().lower()
    if not policy:
        return {}
    if policy == "deny":
        return {
            "deny": True,
            "deny_reason": reason_prefix,
        }
    if policy == "ask":
        return {
            "require_approval": True,
            "require_reason": reason_prefix,
        }
    if policy == "allow":
        return {
            "allow": True,
            "allow_reason": f"{reason_prefix}=allow",
        }
    return {}


def _resolve_shell_policy_action(normalized_tool_name: str, tool_args: dict[str, object]) -> str | None:
    fixed_shell_action = SHELL_FIXED_ACTION_BY_TOOL_NAME.get(normalized_tool_name)
    if fixed_shell_action:
        return fixed_shell_action

    policy_tool_name, tool_name_action = _split_namespaced_policy_tool_name(normalized_tool_name)
    if policy_tool_name != "shell":
        return None

    action_raw = tool_args.get("action")
    if action_raw is None:
        action_raw = tool_name_action
    if action_raw is None:
        return "run"
    if not isinstance(action_raw, str):
        return None
    normalized_action = normalize_shell_action_value(action_raw)
    if normalized_action:
        return SHELL_POLICY_ACTION_BY_ACTION.get(normalized_action)
    if not action_raw.strip():
        return "run"
    return None


def _resolve_terminal_action(normalized_tool_name: str, tool_args: dict[str, object]) -> str | None:
    policy_tool_name, tool_name_action = _split_namespaced_policy_tool_name(normalized_tool_name)
    if policy_tool_name != "terminal":
        return None
    action_raw = tool_args.get("action")
    if action_raw is None:
        action_raw = tool_name_action
    if action_raw is None:
        return "spawn"
    if not isinstance(action_raw, str):
        return None
    action_value = action_raw.strip().lower()
    if action_value in TERMINAL_ACTION_SET:
        return action_value
    return None


def _shell_semantic_risk_override(shell_classification: dict[str, object]) -> str | None:
    risk_class = str(shell_classification.get("risk_class") or "").strip().lower()
    if risk_class == "safe":
        return "safe"
    if risk_class in {"review", "high"}:
        return "high"
    if risk_class == "destructive":
        return "destructive"
    return None


def _shell_semantic_context(shell_semantic: object) -> dict[str, object]:
    return {
        "shell_semantic_context": {
            "shell_validation": dict(shell_semantic.shell_validation or {}),
            "shell_classification": dict(shell_semantic.shell_classification or {}),
        },
        "shell_ui_context": dict(shell_semantic.shell_ui or {}),
    }


def _normalize_shell_semantic_validation_mode(value: object) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"enforce", "warn", "off"}:
        return normalized
    return "enforce"


def _shell_validation_policy_detail(shell_validation: dict[str, object], *, prefix: str) -> str:
    findings = shell_validation.get("findings") if isinstance(shell_validation, dict) else None
    details: list[str] = []
    if isinstance(findings, list):
        for item in findings:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            reason = str(item.get("reason") or "").strip()
            if code and reason:
                details.append(f"{code}: {reason}")
            elif code:
                details.append(code)
            elif reason:
                details.append(reason)
    if not details:
        return prefix
    return f"{prefix}: {'; '.join(details[:3])}"


def _build_shell_semantic_policy(shell_semantic: object, *, validation_mode: str = "enforce") -> dict[str, object]:
    if not getattr(shell_semantic, "active", False):
        return {}
    if getattr(shell_semantic, "plan_error", None):
        return {}

    semantic_validation_mode = _normalize_shell_semantic_validation_mode(validation_mode)
    payload = _shell_semantic_context(shell_semantic)
    payload["shell_semantic_validation_mode"] = semantic_validation_mode
    shell_validation = shell_semantic.shell_validation or {}
    shell_classification = shell_semantic.shell_classification or {}
    validation_decision = str(shell_validation.get("decision") or "pass").strip().lower()
    effect_class = str(shell_classification.get("effect_class") or "unknown").strip().lower()
    risk_level_override = _shell_semantic_risk_override(shell_classification)

    def with_risk_level_override(policy: dict[str, object]) -> dict[str, object]:
        if risk_level_override:
            policy["risk_level_override"] = risk_level_override
        return policy

    if validation_decision == "deny":
        detail = _shell_validation_policy_detail(shell_validation, prefix="shell_semantic.validation.deny")
        if semantic_validation_mode == "enforce":
            return with_risk_level_override(
                {
                    **payload,
                    "deny": True,
                    "deny_reason": "shell_semantic.validation.deny",
                    "deny_detail": detail,
                }
            )
        if semantic_validation_mode == "warn":
            payload["shell_semantic_warning"] = detail
        return payload

    if validation_decision == "require_approval":
        detail = _shell_validation_policy_detail(shell_validation, prefix="shell_semantic.validation.require_approval")
        if semantic_validation_mode == "enforce":
            return with_risk_level_override(
                {
                    **payload,
                    "require_approval": True,
                    "require_reason": "shell_semantic.validation.require_approval",
                    "require_detail": detail,
                }
            )
        if semantic_validation_mode == "warn":
            payload["shell_semantic_warning"] = detail
        return payload

    if effect_class in {"read", "search", "list"}:
        return with_risk_level_override(
            {
                **payload,
                "allow": True,
                "allow_reason": f"shell_semantic.effect.{effect_class}",
            }
        )

    if effect_class in {"edit_in_place", "delete_fs", "move_copy_fs", "create_fs", "process_control"}:
        return with_risk_level_override(
            {
                **payload,
                "require_approval": True,
                "require_reason": f"shell_semantic.effect.{effect_class}",
            }
        )

    return payload


_POLICY_DECISION_KEYS = frozenset(
    {
        "allow",
        "allow_reason",
        "require_approval",
        "require_reason",
        "require_detail",
        "deny",
        "deny_reason",
        "deny_detail",
    }
)


def _apply_shell_command_rules(
    policy: dict[str, object],
    *,
    shell_config: object,
    shell_semantic: object,
    tool_args: dict[str, object] | None,
) -> dict[str, object]:
    """Layer owner ``command_rules`` over the merged config/semantic decision.

    deny rules always win; ask rules require approval unless something already
    denies; allow rules only waive approval, and never waive a deny or a
    structural validation finding (substitution, redirection, ...) that a
    prefix match cannot see through.
    """
    rules = getattr(shell_config, "command_rules", ())
    if not rules:
        return policy
    plan = getattr(shell_semantic, "plan", None)
    command = getattr(plan, "command", None) if plan is not None else (tool_args or {}).get("command")
    verdict = evaluate_shell_command_rules(str(command or ""), rules)
    if verdict.effect is None:
        return policy
    if verdict.effect != "deny" and policy.get("deny") is True:
        return policy
    if verdict.effect == "allow":
        shell_validation = getattr(shell_semantic, "shell_validation", None) or {}
        if str(shell_validation.get("decision") or "pass").strip().lower() != "pass":
            return policy

    merged = {key: value for key, value in policy.items() if key not in _POLICY_DECISION_KEYS}
    merged["shell_command_rule"] = {
        "effect": verdict.effect,
        "pattern": verdict.pattern,
        "matched_command": verdict.matched_command,
    }
    if verdict.effect == "deny":
        merged.update({"deny": True, "deny_reason": verdict.reason})
    elif verdict.effect == "ask":
        merged.update({"require_approval": True, "require_reason": verdict.reason})
    else:
        merged.update({"allow": True, "allow_reason": verdict.reason})
    return merged


def _merge_shell_config_and_semantic_policy(
    config_decision: dict[str, object],
    semantic_decision: dict[str, object],
) -> dict[str, object]:
    if not semantic_decision:
        return config_decision
    if semantic_decision.get("deny") is True:
        return semantic_decision

    config_has_decision = any(
        config_decision.get(key) is True for key in ("allow", "require_approval", "deny")
    )
    if not config_has_decision:
        return semantic_decision

    merged = dict(config_decision)

    semantic_metadata = {
        key: value
        for key, value in semantic_decision.items()
        if key
        not in {
            "allow",
            "allow_reason",
            "require_approval",
            "require_reason",
            "deny",
            "deny_reason",
        }
    }
    merged.update(semantic_metadata)

    if config_decision.get("allow") is True and semantic_decision.get("allow") is True:
        allow_reason = semantic_decision.get("allow_reason")
        if isinstance(allow_reason, str) and allow_reason.strip():
            merged["allow_reason"] = allow_reason

    return merged


def _resolve_dynamic_filesystem_action(
    *,
    tool_name: str,
    tool_args: dict[str, object],
    manual: dict[str, object] | None,
) -> tuple[str | None, dict[str, object] | None]:
    manual_name = str((manual or {}).get("name") or "").strip().lower()
    if manual_name != "file_ops" and tool_name != "file_ops":
        return None, None

    action_raw = tool_args.get("action")
    resolved_action = resolve_file_ops_filesystem_action(action_raw)
    if resolved_action:
        return resolved_action, None

    if is_file_ops_action_declared(action_raw):
        return None, {
            "deny": True,
            "deny_reason": f"{FILE_OPS_UNMAPPED_DENY_REASON_PREFIX}.{str(action_raw).strip().lower()}",
        }

    if isinstance(action_raw, str) and action_raw.strip():
        return None, {
            "deny": True,
            "deny_reason": f"{FILE_OPS_UNMAPPED_DENY_REASON_PREFIX}.{action_raw.strip().lower()}",
        }

    return None, None


async def resolve_tool_policy(
    *,
    tool_name: str,
    tool_args: dict[str, object],
    context: dict[str, object],
    manual: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    도구별 실행 정책을 결정합니다. (Executor에서 분리된 정책 엔진)
    
    이 함수는 파일시스템, 네트워크 등 도구별 특성에 따른 
    추가적인 승인 정책(policy)을 반환합니다.
    """
    action = None
    normalized_tool_name = str(tool_name or "").strip().lower()
    policy_tool_name, _tool_name_action = _split_namespaced_policy_tool_name(normalized_tool_name)
    tool_args = normalize_shell_action_command_args(policy_tool_name, tool_args)
    manual_category = ""
    is_filesystem_manual = False

    # 1. Manifest 우선 확인
    if manual:
        policy = manual.get("policy", {}) if isinstance(manual.get("policy"), dict) else {}
        policy_action = policy.get("filesystem_action")
        manual_category = str(manual.get("category") or manual.get("_category") or "").strip().lower()
        is_filesystem_manual = manual_category == "filesystem" or manual_category.startswith("filesystem_")
        policy_domain = str(policy.get("policy_domain") or "").strip().lower()
        use_filesystem_policy = coerce_bool_value(policy.get("use_filesystem_policy"), default=False) or policy_domain in FILESYSTEM_POLICY_DOMAIN_SET
        if normalized_tool_name == 'workspace_snapshot' and is_filesystem_manual:
            from kait_os_main.core.filesystem.recovery import RECOVERY_ACTIONS

            policy_action = RECOVERY_ACTIONS.get(str(tool_args.get('action') or '').strip().lower(), policy_action)
        if policy_action and (is_filesystem_manual or use_filesystem_policy):
            action = str(policy_action).strip().lower()
        elif is_filesystem_manual or use_filesystem_policy:
            action, fail_closed = _resolve_dynamic_filesystem_action(
                tool_name=normalized_tool_name,
                tool_args=tool_args,
                manual=manual,
            )
            if fail_closed:
                return fail_closed
        elif policy_action:
            logger.warning(
                "[PermissionService] Ignoring filesystem_action policy for non-filesystem tool: %s (%s)",
                tool_name,
                manual_category or "unknown",
            )

    # 2. Fallback 확인 (레거시 호출 + filesystem manual 무정책 케이스만 허용)
    allow_legacy_fs_fallback = manual is None or is_filesystem_manual
    if not action and allow_legacy_fs_fallback:
        action = FALLBACK_FS_ACTIONS.get(normalized_tool_name)
    if not action and allow_legacy_fs_fallback and normalized_tool_name == "file_ops":
        action, fail_closed = _resolve_dynamic_filesystem_action(
            tool_name=normalized_tool_name,
            tool_args=tool_args,
            manual=manual,
        )
        if fail_closed:
            return fail_closed

    if not action:
        native_connector_policy = await service_ports.resolve_native_connector_tool_policy(
            tool_name=tool_name,
            tool_args=tool_args,
            context=context,
            manual=manual,
        )
        if native_connector_policy:
            return native_connector_policy

        # Shell/command-runner policy
        shell_action = _resolve_shell_policy_action(normalized_tool_name, tool_args)
        if shell_action:
            try:
                shell_config = await service_ports.load_shell_config(context)
                if not shell_config.enabled:
                    return {
                        "deny": True,
                        "deny_reason": "shell_config.enabled=false",
                    }

                config_decision = _policy_to_decision(
                    _resolve_connector_action_policy(shell_config, shell_action),
                    reason_prefix=f"shell_config.dangerous_actions.{shell_action}",
                )
                shell_semantic = analyze_shell_execution_input(
                    tool_name=normalized_tool_name,
                    tool_args=tool_args,
                    platform=sys.platform,
                )
                semantic_decision = _build_shell_semantic_policy(
                    shell_semantic,
                    validation_mode=getattr(shell_config, "semantic_validation_mode", "enforce"),
                )
                return _apply_shell_command_rules(
                    _merge_shell_config_and_semantic_policy(config_decision, semantic_decision),
                    shell_config=shell_config,
                    shell_semantic=shell_semantic,
                    tool_args=tool_args if isinstance(tool_args, dict) else None,
                )
            except Exception as exc:
                logger.error(
                    "[PermissionService] Failed to resolve shell policy (fail-closed): exception_type=%s",
                    type(exc).__name__,
                )
                return {
                    "deny": True,
                    "deny_reason": "shell_policy.resolution_failed",
                    "deny_detail": f"shell_policy.resolution_failed: {type(exc).__name__}",
                }

        # Stateful PTY terminal policy
        terminal_action = _resolve_terminal_action(normalized_tool_name, tool_args)
        if terminal_action:
            try:
                terminal_config = await service_ports.load_terminal_config(context)
                if not terminal_config.enabled:
                    return {
                        "deny": True,
                        "deny_reason": "terminal_config.enabled=false",
                    }

                mapped_action = TERMINAL_POLICY_ACTION_BY_ACTION.get(terminal_action)
                if mapped_action:
                    return _policy_to_decision(
                        _resolve_connector_action_policy(terminal_config, mapped_action),
                        reason_prefix=f"terminal_config.dangerous_actions.{mapped_action}",
                    )

                if terminal_action in TERMINAL_SAFE_ACTION_SET:
                    return {
                        "allow": True,
                        "allow_reason": f"terminal_config.action.{terminal_action}=allow",
                    }
            except Exception as exc:
                logger.error(
                    "[PermissionService] Failed to resolve terminal policy (fail-closed): exception_type=%s",
                    type(exc).__name__,
                )
                return {
                    "deny": True,
                    "deny_reason": "terminal_policy.resolution_failed",
                    "deny_detail": f"terminal_policy.resolution_failed: {type(exc).__name__}",
                }

        return {}

    # 3. 파일시스템 특수 로직 (승격/차단)
    try:
        fs_config = await service_ports.load_filesystem_config(context)

        # delete_file의 recursive=True -> rmtree로 승격
        if action == "delete" and bool(tool_args.get("recursive")):
            action = "rmtree"
        # copy_file에서 overwrite=true면 overwrite 정책으로 승격
        if action == "copy" and bool(tool_args.get("overwrite")):
            action = "overwrite"

        return _policy_to_decision(
            (fs_config.dangerous_actions or {}).get(action),
            reason_prefix=f"filesystem_config.dangerous_actions.{action}",
        )
    except Exception as exc:
        logger.error(
            "[PermissionService] Failed to resolve filesystem policy (fail-closed): exception_type=%s",
            type(exc).__name__,
        )
        return {
            "deny": True,
            "deny_reason": "filesystem_policy.resolution_failed",
            "deny_detail": f"filesystem_policy.resolution_failed: {type(exc).__name__}",
        }


class ToolPermissionService:
    """
    도구 권한 관리 서비스.

    권한 확인 우선순위:
    1. Tool Level (특정 도구에 대한 명시적 권한)
    2. Category Level (도구 카테고리에 대한 권한)
    3. Default Policy (기본 정책)
    """

    # 기본 권한 정책 (Category -> Permission)
    DEFAULT_CATEGORY_PERMISSIONS: dict[str, PermissionLevel] = {
        "ai_builder": PermissionLevel.REQUIRE_APPROVAL,
        # admin 도구는 handler 내부 is_admin/confirm 검증을 SSOT로 사용한다.
        # 카테고리 레벨에서 추가 HITL을 강제하지 않아 tool_permission_service 이중 게이트를 제거한다.
        "admin": PermissionLevel.ALLOW,
        "system": PermissionLevel.REQUIRE_APPROVAL,
        "search": PermissionLevel.ALLOW,
        "filesystem": PermissionLevel.ALLOW,
        "code": PermissionLevel.ALLOW,
        "utility": PermissionLevel.ALLOW,
        "mcp": PermissionLevel.ALLOW,
        "world": PermissionLevel.ALLOW,
        "meta": PermissionLevel.ALLOW,
        "media": PermissionLevel.ALLOW,
        "communication": PermissionLevel.ALLOW,
        "agent": PermissionLevel.ALLOW,
        "file_search": PermissionLevel.ALLOW,
    }

    DEFAULT_TOOL_PERMISSIONS: dict[str, PermissionLevel] = {}
    DEFAULT_POLICY = PermissionLevel.ALLOW

    def __init__(self):
        pass

    def check_permission(
        self,
        user_id: str | UUID,
        ai_instance_id: str | UUID,
        tool_name: str,
        category: str | None = None,
    ) -> PermissionLevel:
        # 1. Tool Level 체크
        if tool_name in self.DEFAULT_TOOL_PERMISSIONS:
            return self.DEFAULT_TOOL_PERMISSIONS[tool_name]

        # 2. Category Level 체크
        if not category:
            category = self._extract_category(tool_name)

        if category and category in self.DEFAULT_CATEGORY_PERMISSIONS:
            return self.DEFAULT_CATEGORY_PERMISSIONS[category]

        # 3. Default Policy
        return self.DEFAULT_POLICY

    async def resolve_tool_policy(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, object],
        context: dict[str, object],
        manual: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return await resolve_tool_policy(
            tool_name=tool_name,
            tool_args=tool_args,
            context=context,
            manual=manual,
        )

    def enforce_permission(
        self,
        user_id: str | UUID,
        ai_instance_id: str | UUID,
        tool_name: str,
        category: str | None = None,
    ) -> None:
        permission = self.check_permission(
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            tool_name=tool_name,
            category=category,
        )

        if permission == PermissionLevel.DENY:
            raise ToolPermissionError(
                tool_name=tool_name,
                reason="This tool is not allowed for use",
                permission_level=permission,
            )

        if permission == PermissionLevel.REQUIRE_APPROVAL:
            raise ToolPermissionError(
                tool_name=tool_name,
                reason="This tool requires explicit approval before use",
                permission_level=permission,
            )

    def _extract_category(self, tool_name: str) -> str | None:
        if not tool_name:
            return None
        parts = tool_name.split("_")
        if parts[0] == "custom" and len(parts) >= 3:
            return parts[1]
        if len(parts) >= 2:
            return parts[0]
        return None


# 싱글톤 인스턴스
_service_instance: ToolPermissionService | None = None


def get_tool_permission_service() -> ToolPermissionService:
    global _service_instance
    if _service_instance is None:
        _service_instance = ToolPermissionService()
    return _service_instance
