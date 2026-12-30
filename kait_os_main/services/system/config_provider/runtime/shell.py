"""
Shell Config Provider

Purpose:
- Parse SHELL_CONFIG (JSON) into ShellConnectorConfig
- Support hot-reloading by resolving config at runtime (no restart required)

Resolution order:
1) request context overrides (shell_config / shell_config_json)
2) user env (DB) key: SHELL_CONFIG
3) process env var: SHELL_CONFIG
4) defaults
"""

from __future__ import annotations

import os
from typing import Any

from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import (
    DEFAULT_SHELL_DANGEROUS_ACTIONS,
    VALID_SHELL_COMMAND_RULE_EFFECTS,
    VALID_SHELL_SANDBOX_FALLBACK_POLICIES,
    VALID_SHELL_SEMANTIC_VALIDATION_MODES,
    ShellCommandRule,
    ShellConnectorConfig,
    ShellProcessSandboxConfig,
)
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
    normalize_paths,
    parse_json_value,
)


def _normalize_shell_sandbox_fallback_policy(
    raw_value: Any,
    *,
    require_supported_backend: bool,
) -> tuple[str, bool]:
    normalized = str(raw_value or "").strip().lower()
    if normalized not in VALID_SHELL_SANDBOX_FALLBACK_POLICIES:
        normalized = "allow_unsandboxed" if not require_supported_backend and raw_value is None else "deny"
    normalized_require_supported_backend = normalized != "allow_unsandboxed"
    return normalized, normalized_require_supported_backend



def normalize_shell_semantic_validation_mode(value: Any) -> str:
    """Normalize shell semantic preflight mode while preserving current enforce-by-default behavior."""
    normalized = str(value or "").strip().lower()
    if normalized in VALID_SHELL_SEMANTIC_VALIDATION_MODES:
        return normalized
    return "enforce"


def parse_shell_sandbox_config(value: Any) -> ShellProcessSandboxConfig:
    """Parse nested shell sandbox config with safe normalization."""
    if value is None:
        return ShellProcessSandboxConfig()

    if isinstance(value, ShellProcessSandboxConfig):
        fallback_policy, normalized_require_supported_backend = _normalize_shell_sandbox_fallback_policy(
            value.fallback_policy,
            require_supported_backend=bool(value.require_supported_backend),
        )
        if (
            fallback_policy == value.fallback_policy
            and normalized_require_supported_backend == value.require_supported_backend
        ):
            return value
        return ShellProcessSandboxConfig(
            enabled=value.enabled,
            backend=value.backend,
            require_supported_backend=normalized_require_supported_backend,
            fallback_policy=fallback_policy,
            read_deny_paths=list(value.read_deny_paths),
            write_allow_paths=list(value.write_allow_paths),
            network_mode=value.network_mode,
        )

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return ShellProcessSandboxConfig()
        value = parse_json_value(value)

    if not isinstance(value, dict):
        return ShellProcessSandboxConfig()

    enabled = bool(value.get("enabled", False))
    backend = str(value.get("backend", "auto")).strip().lower() or "auto"
    require_supported_backend = bool(value.get("require_supported_backend", True))
    fallback_policy, require_supported_backend = _normalize_shell_sandbox_fallback_policy(
        value.get("fallback_policy"),
        require_supported_backend=require_supported_backend,
    )

    raw_read_deny_paths = value.get("read_deny_paths") or []
    if isinstance(raw_read_deny_paths, str):
        raw_read_deny_paths = [raw_read_deny_paths]
    read_deny_paths = normalize_paths(list(raw_read_deny_paths) if isinstance(raw_read_deny_paths, list) else [])

    raw_write_allow_paths = value.get("write_allow_paths") or []
    if isinstance(raw_write_allow_paths, str):
        raw_write_allow_paths = [raw_write_allow_paths]
    write_allow_paths = normalize_paths(list(raw_write_allow_paths) if isinstance(raw_write_allow_paths, list) else [])

    network_mode = str(value.get("network_mode", "inherit")).strip().lower() or "inherit"

    return ShellProcessSandboxConfig(
        enabled=enabled,
        backend=backend,
        require_supported_backend=require_supported_backend,
        fallback_policy=fallback_policy,
        read_deny_paths=read_deny_paths,
        write_allow_paths=write_allow_paths,
        network_mode=network_mode,
    )


MAX_SHELL_COMMAND_RULES = 200
_CLAUDE_CODE_RULE_WRAPPER_PREFIX = "bash("


def normalize_shell_command_rule_pattern(raw_pattern: Any) -> str:
    """Validate one rule pattern: an exact command, or a command prefix ending in ``:*``.

    A Claude Code permission string such as ``Bash(npm run test:*)`` is
    accepted as-is so owners can paste existing rules.
    """
    if not isinstance(raw_pattern, str):
        raise ValueError("shell command rule pattern must be a string")
    pattern = " ".join(raw_pattern.split())
    if pattern.lower().startswith(_CLAUDE_CODE_RULE_WRAPPER_PREFIX) and pattern.endswith(")"):
        pattern = " ".join(pattern[len(_CLAUDE_CODE_RULE_WRAPPER_PREFIX) : -1].split())
    body = pattern[:-2].rstrip() if pattern.endswith(":*") else pattern
    if not body:
        raise ValueError(f"shell command rule pattern is empty: {raw_pattern!r}")
    if "*" in body:
        raise ValueError(f"shell command rule pattern supports only a trailing ':*' wildcard: {raw_pattern!r}")
    return f"{body}:*" if pattern.endswith(":*") else body


def parse_shell_command_rules(value: Any) -> tuple[ShellCommandRule, ...]:
    """Parse ``command_rules`` and fail loudly on malformed input.

    Accepted shapes: a list of ``{"pattern", "effect"}`` objects, or a Claude
    Code style ``{"allow": [...], "ask": [...], "deny": [...]}`` object. A
    malformed rule raises instead of being dropped, because silently losing a
    deny rule would widen what the shell may run.
    """
    if value in (None, "", [], {}):
        return ()
    entries: list[tuple[Any, Any]] = []
    if isinstance(value, dict):
        unknown = sorted(set(value) - VALID_SHELL_COMMAND_RULE_EFFECTS)
        if unknown:
            raise ValueError(f"shell command_rules has unknown effect keys: {unknown}")
        for effect in ("deny", "ask", "allow"):
            patterns = value.get(effect) or []
            if not isinstance(patterns, list):
                raise ValueError(f"shell command_rules.{effect} must be a list")
            entries.extend((pattern, effect) for pattern in patterns)
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("shell command_rules entries must be objects with pattern and effect")
            entries.append((item.get("pattern"), item.get("effect")))
    else:
        raise ValueError("shell command_rules must be a list or an allow/ask/deny object")
    if len(entries) > MAX_SHELL_COMMAND_RULES:
        raise ValueError(f"shell command_rules supports at most {MAX_SHELL_COMMAND_RULES} rules")

    rules: list[ShellCommandRule] = []
    for raw_pattern, raw_effect in entries:
        effect = str(raw_effect or "").strip().lower()
        if effect not in VALID_SHELL_COMMAND_RULE_EFFECTS:
            raise ValueError(f"shell command rule effect must be allow, ask, or deny: {raw_effect!r}")
        rule = ShellCommandRule(pattern=normalize_shell_command_rule_pattern(raw_pattern), effect=effect)
        if rule not in rules:
            rules.append(rule)
    return tuple(rules)


def parse_shell_config(value: Any) -> ShellConnectorConfig:
    """Parse shell config from various formats."""
    if value is None:
        return ShellConnectorConfig()

    if isinstance(value, ShellConnectorConfig):
        return value

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return ShellConnectorConfig()
        value = parse_json_value(value)

    if not isinstance(value, dict):
        return ShellConnectorConfig()

    enabled = bool(value.get("enabled", True))

    raw_dirs = value.get("allowed_working_directories") or value.get("allowed_directories") or []
    if isinstance(raw_dirs, str):
        raw_dirs = [raw_dirs]
    allowed_working_directories = normalize_paths(list(raw_dirs) if isinstance(raw_dirs, list) else [])

    dangerous_actions = normalize_action_policies(
        value.get("dangerous_actions"),
        defaults=DEFAULT_SHELL_DANGEROUS_ACTIONS,
    )

    default_profile = str(value.get("default_profile", "auto")).strip() or "auto"
    default_encoding = str(value.get("default_encoding", "auto")).strip() or "auto"
    raw_semantic_validation_mode = value.get("semantic_validation_mode")
    nested_semantic_validation = value.get("semantic_validation")
    if raw_semantic_validation_mode is None and isinstance(nested_semantic_validation, dict):
        raw_semantic_validation_mode = nested_semantic_validation.get("mode")
    semantic_validation_mode = normalize_shell_semantic_validation_mode(raw_semantic_validation_mode)
    sandbox = parse_shell_sandbox_config(value.get("sandbox"))
    command_rules = parse_shell_command_rules(value.get("command_rules"))

    return ShellConnectorConfig(
        enabled=enabled,
        allowed_working_directories=allowed_working_directories,
        dangerous_actions=dangerous_actions,
        default_profile=default_profile,
        default_encoding=default_encoding,
        semantic_validation_mode=semantic_validation_mode,
        sandbox=sandbox,
        command_rules=command_rules,
    )


async def load_shell_config(context: dict[str, Any] | None = None) -> ShellConnectorConfig:
    """
    Load shell config from context, DB, or environment.

    Resolution order:
    1) Context overrides
    2) User DB env
    3) Process env var
    4) Defaults
    """
    context = context or {}

    if "shell_config" in context:
        return parse_shell_config(context.get("shell_config"))

    if "shell_config_json" in context:
        return parse_shell_config(context.get("shell_config_json"))

    cached_value = get_cached_user_env_value(context, "SHELL_CONFIG")
    if cached_value:
        return parse_shell_config(cached_value)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if db is not None and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            env_service = get_user_env_service()
            raw = await env_service.get_env(db=db, user_id=user_id, key="SHELL_CONFIG")
            if raw:
                return parse_shell_config(raw)
        except Exception:
            # A valid user-scoped DB context is an authority boundary. Falling back
            # to process defaults here could silently broaden a restrictive policy.
            raise

    env_value = os.getenv("SHELL_CONFIG")
    if env_value:
        return parse_shell_config(env_value)

    return ShellConnectorConfig()


def get_shell_policy_for_action(config: ShellConnectorConfig | None, action: str) -> str:
    """Get policy for a specific shell action."""
    if config is None:
        config = ShellConnectorConfig()
    if not config.enabled:
        return "deny"
    return normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=DEFAULT_SHELL_DANGEROUS_ACTIONS,
    ).get(action, "deny")
