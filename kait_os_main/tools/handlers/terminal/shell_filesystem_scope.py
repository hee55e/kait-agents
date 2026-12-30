"""Frozen project admission; physical enforcement belongs to sandbox backends.

Never reinterpret filesystem empty roots as shell's unrestricted []. Only the
Docker-backed shell lane may execute finite scopes; native host PTYs cannot.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from kait_os_main.core.interfaces.filesystem import filesystem_policy_allows_path
from kait_os_main.services.system.config_provider.runtime.filesystem import parse_filesystem_config


def _error(kind: str, message: str) -> dict[str, Any]:
    return {"success": False, "status": "error", "error_code": f"shell_filesystem_scope.{kind}",
            "error": message}


def prepare_project_shell_args(
    args: dict[str, Any], *, action: str, context: Any,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    from kait_os_main.tools.tool_context import get_tool_execution_context

    runtime = get_tool_execution_context()
    scope = dict(runtime) if isinstance(runtime, dict) else {}
    ambient_frozen = scope.get("_category_filesystem_scope_snapshot")
    extras = context if isinstance(context, dict) else getattr(context, "extras", None)
    if isinstance(extras, dict):
        scope.update(extras)
    if isinstance(ambient_frozen, dict):
        scope["_category_filesystem_scope_snapshot"] = ambient_frozen
    # The frozen server marker, when present, always owns the mirrors.
    frozen = scope.get("_category_filesystem_scope_snapshot")
    if isinstance(frozen, dict):
        # The server snapshot, not handler-local mutable config mirrors, owns policy.
        scope["filesystem_config"] = frozen.get("filesystem_config")
        scope["project_working_directory"] = frozen.get("project_working_directory")
    if "project_working_directory" not in scope:
        return args, None
    if action in {"info", "kill"}:
        return args, None
    payload = scope.get("filesystem_config")
    if not isinstance(payload, dict):
        return args, _error("denied", "Frozen project filesystem config is missing or invalid.")
    if (not isinstance(payload.get("allowed_paths"), list)
            or not isinstance(payload.get("unrestricted", False), bool)
            or not isinstance(payload.get("read_only", False), bool)
            or any(not isinstance(path, str) or not Path(path).expanduser().is_absolute()
                   for path in payload["allowed_paths"])):
        return args, _error("denied", "Frozen project filesystem config is invalid.")
    policies = payload.get("dangerous_actions", {})
    if not isinstance(policies, dict) or any(rule not in ("allow", "ask", "deny") for rule in policies.values()):
        return args, _error("denied", "Frozen project filesystem action policy is invalid.")
    config = parse_filesystem_config(payload)
    if config.unrestricted or not config.allowed_paths:
        return args, _error("denied", "Project execution requires finite, nonempty filesystem roots.")
    prepared = dict(args)
    default_cwd = scope.get("project_working_directory")
    if default_cwd is not None and not isinstance(default_cwd, str):
        return args, _error("denied", "Project working directory must be a string or null.")
    if prepared.get("cwd") is None and default_cwd:
        prepared["cwd"] = default_cwd
    cwd = prepared.get("cwd", ".")
    try:
        candidate = Path(cwd).expanduser()
        if not candidate.is_absolute() and default_cwd:
            candidate = Path(default_cwd) / candidate
        candidate = candidate.resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return args, _error("denied", "Invalid project shell working directory.")
    if not filesystem_policy_allows_path(candidate, config):
        return args, _error("denied", "Shell cwd is outside the project filesystem scope.")
    if "cwd" in prepared or default_cwd:
        prepared["cwd"] = str(candidate)
    if prepared.get("background") and uses_local_project_workspace(context):
        return args, _error("unsupported", "Project workspace shell supports foreground only until background commands can be followed within their original scope.")
    if config.read_only and uses_local_project_workspace(context):
        return args, _error("unsupported", "Local workspace shell cannot enforce read-only access. Use isolated shell or filesystem tools.")
    if any(rule != "allow" for rule in config.dangerous_actions.values()):
        return args, _error("unsupported", "Arbitrary shell cannot enforce individual filesystem action gates; authorize a project shell policy explicitly or use filesystem tools.")
    if action not in {"run", "run_and_wait"}:
        if action == "spawn":
            # A fresh terminal is not an existing shell; say what project scope
            # actually supports instead of blaming missing provenance.
            return args, _error(
                "unsupported",
                "Project scope supports foreground run/run_and_wait only; a new interactive "
                "terminal cannot be bound to the frozen project scope. Use run with background=false.",
            )
        return args, _error("unsupported", "Project scope cannot authorize an existing shell process without its frozen scope provenance.")
    return prepared, None


def project_filesystem_config(context: Any = None):
    """Resolve only execution-frozen policy; never obtain policy from tool args."""
    from kait_os_main.tools.tool_context import get_tool_execution_context
    runtime = get_tool_execution_context()
    scope = dict(runtime) if isinstance(runtime, dict) else {}
    ambient_frozen = scope.get("_category_filesystem_scope_snapshot")
    extras = context if isinstance(context, dict) else getattr(context, "extras", None)
    if isinstance(extras, dict):
        scope.update(extras)
    if isinstance(ambient_frozen, dict):
        scope["_category_filesystem_scope_snapshot"] = ambient_frozen
    frozen = scope.get("_category_filesystem_scope_snapshot")
    if isinstance(frozen, dict):
        scope = frozen
    if "project_working_directory" not in scope or uses_local_project_workspace(context):
        return None
    value = scope.get("filesystem_config")
    if not isinstance(value, dict):
        raise ValueError("Missing frozen project filesystem policy")
    return parse_filesystem_config(value)


def _frozen_project_shell_policy(context: Any = None) -> dict:
    """Never grant execution permissions from mutable mirrors or tool arguments."""
    from kait_os_main.tools.tool_context import get_tool_execution_context

    ambient = get_tool_execution_context() or {}
    extras = context if isinstance(context, dict) else getattr(context, "extras", None)
    frozen = ambient.get("_category_filesystem_scope_snapshot")
    if not isinstance(frozen, dict) and isinstance(extras, dict):
        frozen = extras.get("_category_filesystem_scope_snapshot")
    return frozen if isinstance(frozen, dict) and frozen.get("source_category") else {}


def uses_local_project_workspace(context: Any = None) -> bool:
    return _frozen_project_shell_policy(context).get("project_shell_execution") == "local_workspace"


def project_shell_network(context: Any = None) -> str:
    return "bridge" if _frozen_project_shell_policy(context).get("project_shell_network") == "bridge" else "none"
