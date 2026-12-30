"""
Terminal Config Provider

Purpose:
- Parse TERMINAL_CONFIG (JSON) into TerminalConnectorConfig
- Support hot-reloading by resolving config at runtime (no restart required)

Resolution order:
1) request context overrides (terminal_config / terminal_config_json)
2) user env (DB) key: TERMINAL_CONFIG
3) process env var: TERMINAL_CONFIG
4) defaults
"""

from __future__ import annotations

import os
from typing import Any

from kait_os_main.services.terminal.session_spawn import normalize_terminal_shell_mode
from kait_os_main.utils.db_session_state import is_db_session_usable

from ..contracts import DEFAULT_TERMINAL_DANGEROUS_ACTIONS, TerminalConnectorConfig
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
    normalize_paths,
    parse_json_value,
)


def _normalize_terminal_dangerous_actions(raw_value: Any) -> dict[str, str]:
    raw_actions = raw_value if isinstance(raw_value, dict) else {}
    normalized_keys: dict[str, Any] = {}
    for raw_key, raw_policy in raw_actions.items():
        action = str(raw_key).strip().lower()
        if not action:
            continue
        normalized_keys[action] = raw_policy

    # Legacy Studio compatibility:
    # older Console connector UI persisted spawn/send_command/close only,
    # so export_buffer silently fell back to the backend default ask.
    # When that exact legacy shape is detected, inherit export_buffer from
    # send_command so saved "all allowed" console policies stay consistent.
    if (
        "export_buffer" not in normalized_keys
        and {"spawn", "send_command", "close"}.issubset(normalized_keys)
    ):
        raw_actions = {**raw_actions, "export_buffer": normalized_keys["send_command"]}

    return normalize_action_policies(
        raw_actions,
        defaults=DEFAULT_TERMINAL_DANGEROUS_ACTIONS,
    )


def parse_terminal_config(value: Any) -> TerminalConnectorConfig:
    """Parse terminal config from various formats."""
    if value is None:
        return TerminalConnectorConfig()

    if isinstance(value, TerminalConnectorConfig):
        return value

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return TerminalConnectorConfig()
        value = parse_json_value(value)

    if not isinstance(value, dict):
        return TerminalConnectorConfig()

    enabled = bool(value.get("enabled", True))

    max_terminals = int(value.get("max_terminals", 5))
    if max_terminals < 1:
        max_terminals = 1
    if max_terminals > 10:
        max_terminals = 10

    raw_shell_modes = value.get("allowed_shell_modes") or value.get("allowed_modes") or []
    if isinstance(raw_shell_modes, str):
        raw_shell_modes = [raw_shell_modes]
    allowed_shell_modes: list[str] = []
    for item in raw_shell_modes if isinstance(raw_shell_modes, list) else []:
        if not isinstance(item, str) or not item.strip():
            continue
        normalized_mode, _ = normalize_terminal_shell_mode(item)
        if normalized_mode and normalized_mode not in allowed_shell_modes:
            allowed_shell_modes.append(normalized_mode)

    raw_shells = value.get("allowed_shells") or []
    if isinstance(raw_shells, str):
        raw_shells = [raw_shells]
    allowed_shells = [str(s).strip() for s in raw_shells if s and isinstance(s, str)]

    raw_dirs = value.get("allowed_working_directories") or value.get("allowed_directories") or []
    if isinstance(raw_dirs, str):
        raw_dirs = [raw_dirs]
    allowed_working_directories = normalize_paths(list(raw_dirs) if isinstance(raw_dirs, list) else [])
    sandbox_root = ""
    raw_sandbox_root = value.get("sandbox_root")
    if isinstance(raw_sandbox_root, str) and raw_sandbox_root.strip():
        normalized_roots = normalize_paths([raw_sandbox_root.strip()])
        if normalized_roots:
            sandbox_root = normalized_roots[0]
            if sandbox_root not in allowed_working_directories:
                allowed_working_directories.insert(0, sandbox_root)

    dangerous_actions = _normalize_terminal_dangerous_actions(value.get("dangerous_actions"))

    default_shell_mode, _ = normalize_terminal_shell_mode(value.get("default_shell_mode", "auto"))
    if not default_shell_mode:
        default_shell_mode = "auto"
    default_shell = str(value.get("default_shell", "")).strip()

    terminal_ttl_seconds = int(value.get("terminal_ttl_seconds", 3600))
    if terminal_ttl_seconds < 60:
        terminal_ttl_seconds = 60
    if terminal_ttl_seconds > 86400:
        terminal_ttl_seconds = 86400

    ansi_mode = str(value.get("ansi_mode", "interpreted")).strip()
    if ansi_mode not in {"raw", "interpreted", "plain_text", "semantic"}:
        ansi_mode = "interpreted"

    return TerminalConnectorConfig(
        enabled=enabled,
        max_terminals=max_terminals,
        allowed_shell_modes=allowed_shell_modes,
        allowed_shells=allowed_shells,
        allowed_working_directories=allowed_working_directories,
        dangerous_actions=dangerous_actions,
        default_shell_mode=default_shell_mode,
        default_shell=default_shell,
        sandbox_root=sandbox_root,
        terminal_ttl_seconds=terminal_ttl_seconds,
        ansi_mode=ansi_mode,
    )


async def load_terminal_config(context: dict[str, Any] | None = None) -> TerminalConnectorConfig:
    """
    Load terminal config from context, DB, or environment.

    Resolution order:
    1) request context overrides
    2) user env (DB)
    3) process env var
    4) defaults
    """
    context = context or {}

    if "terminal_config" in context:
        return parse_terminal_config(context.get("terminal_config"))

    if "terminal_config_json" in context:
        return parse_terminal_config(context.get("terminal_config_json"))

    cached_value = get_cached_user_env_value(context, "TERMINAL_CONFIG")
    if cached_value:
        return parse_terminal_config(cached_value)

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if db is not None and user_id is not None and is_db_session_usable(db):
        try:
            from kait_os_main.services.system.user_env_service import get_user_env_service

            env_service = get_user_env_service()
            raw = await env_service.get_env(db=db, user_id=user_id, key="TERMINAL_CONFIG")
            if raw:
                return parse_terminal_config(raw)
        except Exception:
            # A valid user-scoped DB context is an authority boundary. Falling back
            # to process defaults here could silently broaden a restrictive policy.
            raise

    env_value = os.getenv("TERMINAL_CONFIG")
    if env_value:
        return parse_terminal_config(env_value)

    return TerminalConnectorConfig()


def get_terminal_policy_for_action(config: TerminalConnectorConfig | None, action: str) -> str:
    """
    Get policy for a specific terminal action.

    Returns: "allow", "ask", or "deny"
    """
    if config is None:
        config = TerminalConnectorConfig()
    if not config.enabled:
        return "deny"

    return normalize_action_policies(
        getattr(config, "dangerous_actions", None),
        defaults=DEFAULT_TERMINAL_DANGEROUS_ACTIONS,
    ).get(action, "deny")
