"""Shell-lane subprocess sandbox owner.

This module owns shell process sandbox preparation for the shell command runner.
It is intentionally separate from the Python/user-code sandbox path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    get_active_capability_profile,
)


from kait_os_main.services.system.config_provider import ShellProcessSandboxConfig, parse_shell_sandbox_config

from .shell_process_sandbox_backends import (
    SHELL_SANDBOX_POLICY_UNSUPPORTED,
    ShellSandboxBackendPolicyProbe,
    ShellSandboxBackendProbe,
    prepare_shell_sandbox_backend_execution,
    probe_shell_sandbox_backend,
    probe_shell_sandbox_backend_policy,
)

_DISABLED_CAPABILITY_STATUS = "disabled"
_UNRESOLVED_CAPABILITY_STATUS = "unresolved"
_ALLOW_UNSANDBOXED_FALLBACK_POLICY = "allow_unsandboxed"
_FALLBACK_REASON_BACKEND_UNAVAILABLE = "backend_unavailable"
_FALLBACK_REASON_POLICY_UNSUPPORTED_BY_BACKEND = "policy_unsupported_by_backend"


@dataclass(frozen=True)
class ShellSandboxPreparedExecution:
    command: str
    cwd: str
    env: dict[str, str]
    shell_sandbox: dict[str, Any]
    argv: list[str] | None = None


@dataclass(frozen=True)
class ShellSandboxDecision:
    allowed: bool
    error_code: str | None
    error_message: str | None
    prepared: ShellSandboxPreparedExecution | None
    shell_sandbox: dict[str, Any]


def describe_shell_sandbox(
    shell_config: Any,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    sandbox_config = _coerce_shell_sandbox_config(getattr(shell_config, "sandbox", None))
    backend_probe: ShellSandboxBackendProbe | None = None
    policy_probe: ShellSandboxBackendPolicyProbe | None = None

    if sandbox_config.enabled and platform is not None:
        backend_probe = probe_shell_sandbox_backend(
            requested_backend=sandbox_config.backend,
            platform=platform,
        )
        if backend_probe.supported:
            policy_probe = probe_shell_sandbox_backend_policy(
                backend_probe=backend_probe,
                sandbox_config=sandbox_config,
            )

    return _build_shell_sandbox_metadata(
        sandbox_config,
        applied=False,
        backend_probe=backend_probe,
        policy_probe=policy_probe,
        fallback_used=False,
        fallback_reason=None,
        read_deny_paths=sandbox_config.read_deny_paths,
        write_allow_paths=sandbox_config.write_allow_paths,
    )


def prepare_shell_sandboxed_execution(
    *,
    command: str,
    cwd: str,
    env: dict[str, str],
    platform: str,
    shell_config: Any,
    project_config: Any = None,
    project_network: str = "none",
    env_overrides: dict[str, str] | None = None,
    timeout_seconds: int = 60,
) -> ShellSandboxDecision:
    sandbox_config = _coerce_shell_sandbox_config(getattr(shell_config, "sandbox", None))
    if project_config is not None:
        from .shell_process_sandbox_backends import prepare_project_docker_execution
        try:
            argv, metadata = prepare_project_docker_execution(
                command=command, cwd=cwd, config=project_config, sandbox_config=sandbox_config,
                env_overrides=env_overrides, timeout_seconds=timeout_seconds, project_network=project_network)
            return ShellSandboxDecision(True, None, None,
                ShellSandboxPreparedExecution(command, cwd, dict(env), metadata, argv=argv), metadata)
        except Exception as exc:
            return ShellSandboxDecision(False, "shell_filesystem_scope.backend_unavailable", str(exc), None,
                {"enabled": True, "applied": False, "resolved_backend": "docker", "fallback_used": False})

    if not sandbox_config.enabled:
        metadata = describe_shell_sandbox(shell_config, platform=platform)
        prepared = ShellSandboxPreparedExecution(
            command=command,
            cwd=cwd,
            env=dict(env),
            shell_sandbox=metadata,
        )
        return ShellSandboxDecision(
            allowed=True,
            error_code=None,
            error_message=None,
            prepared=prepared,
            shell_sandbox=metadata,
        )

    backend_probe = probe_shell_sandbox_backend(
        requested_backend=sandbox_config.backend,
        platform=platform,
    )
    if not backend_probe.supported:
        return _resolve_shell_sandbox_fallback_decision(
            command=command,
            cwd=cwd,
            env=env,
            sandbox_config=sandbox_config,
            backend_probe=backend_probe,
            policy_probe=None,
        )

    policy_probe = probe_shell_sandbox_backend_policy(
        backend_probe=backend_probe,
        sandbox_config=sandbox_config,
    )
    if not policy_probe.supported:
        return _resolve_shell_sandbox_fallback_decision(
            command=command,
            cwd=cwd,
            env=env,
            sandbox_config=sandbox_config,
            backend_probe=backend_probe,
            policy_probe=policy_probe,
        )

    execution_plan = prepare_shell_sandbox_backend_execution(
        backend_probe=backend_probe,
        command=command,
        cwd=cwd,
        env=env,
        sandbox_config=sandbox_config,
    )
    metadata = _build_shell_sandbox_metadata(
        sandbox_config,
        applied=True,
        backend_probe=backend_probe,
        policy_probe=policy_probe,
        fallback_used=False,
        fallback_reason=None,
        read_deny_paths=execution_plan.read_deny_paths,
        write_allow_paths=execution_plan.write_allow_paths,
    )
    prepared = ShellSandboxPreparedExecution(
        command=execution_plan.command,
        cwd=execution_plan.cwd,
        env=dict(execution_plan.env),
        shell_sandbox=metadata,
    )
    return ShellSandboxDecision(
        allowed=True,
        error_code=None,
        error_message=None,
        prepared=prepared,
        shell_sandbox=metadata,
    )


def _resolve_shell_sandbox_fallback_decision(
    *,
    command: str,
    cwd: str,
    env: dict[str, str],
    sandbox_config: ShellProcessSandboxConfig,
    backend_probe: ShellSandboxBackendProbe,
    policy_probe: ShellSandboxBackendPolicyProbe | None,
) -> ShellSandboxDecision:
    capability_status = (
        policy_probe.capability_status if policy_probe is not None else backend_probe.capability_status
    )
    if capability_status == SHELL_SANDBOX_POLICY_UNSUPPORTED:
        error_code = "shell_sandbox_policy_unsupported"
        fallback_reason = _FALLBACK_REASON_POLICY_UNSUPPORTED_BY_BACKEND
        error_message = policy_probe.reason if policy_probe is not None else "Shell sandbox policy is unsupported"
    else:
        error_code = "shell_sandbox_unavailable"
        fallback_reason = _FALLBACK_REASON_BACKEND_UNAVAILABLE
        error_message = backend_probe.reason or "Shell sandbox backend is unavailable"

    fallback_allowed = _fallback_policy_allows_unsandboxed(sandbox_config)
    metadata = _build_shell_sandbox_metadata(
        sandbox_config,
        applied=False,
        backend_probe=backend_probe,
        policy_probe=policy_probe,
        fallback_used=fallback_allowed,
        fallback_reason=fallback_reason if fallback_allowed else None,
        read_deny_paths=sandbox_config.read_deny_paths,
        write_allow_paths=sandbox_config.write_allow_paths,
    )

    if not fallback_allowed:
        return ShellSandboxDecision(
            allowed=False,
            error_code=error_code,
            error_message=error_message,
            prepared=None,
            shell_sandbox=metadata,
        )

    prepared = ShellSandboxPreparedExecution(
        command=command,
        cwd=cwd,
        env=dict(env),
        shell_sandbox=metadata,
    )
    return ShellSandboxDecision(
        allowed=True,
        error_code=None,
        error_message=None,
        prepared=prepared,
        shell_sandbox=metadata,
    )


def _coerce_shell_sandbox_config(value: Any) -> ShellProcessSandboxConfig:
    return parse_shell_sandbox_config(value)


def _build_shell_sandbox_metadata(
    sandbox_config: ShellProcessSandboxConfig,
    *,
    applied: bool,
    backend_probe: ShellSandboxBackendProbe | None,
    policy_probe: ShellSandboxBackendPolicyProbe | None,
    fallback_used: bool,
    fallback_reason: str | None,
    read_deny_paths: list[str],
    write_allow_paths: list[str],
) -> dict[str, Any]:
    requested_backend = str(sandbox_config.backend or "auto").strip().lower() or "auto"
    resolved_backend = None

    if not sandbox_config.enabled:
        capability_status = _DISABLED_CAPABILITY_STATUS
    elif backend_probe is None:
        capability_status = _UNRESOLVED_CAPABILITY_STATUS
    else:
        capability_status = backend_probe.capability_status
        resolved_backend = backend_probe.resolved_backend

    if policy_probe is not None:
        capability_status = policy_probe.capability_status
        resolved_backend = policy_probe.resolved_backend or resolved_backend

    return {
        "enabled": bool(sandbox_config.enabled),
        "applied": bool(applied),
        "backend": requested_backend,
        "resolved_backend": resolved_backend,
        "capability_status": capability_status,
        "fallback_policy": str(sandbox_config.fallback_policy or "deny").strip().lower() or "deny",
        "fallback_used": bool(fallback_used),
        "fallback_reason": fallback_reason,
        "network_mode": str(sandbox_config.network_mode or "inherit").strip().lower() or "inherit",
        "read_deny_paths": list(read_deny_paths),
        "write_allow_paths": list(write_allow_paths),
    }


def _fallback_policy_allows_unsandboxed(sandbox_config: ShellProcessSandboxConfig) -> bool:
    normalized = str(sandbox_config.fallback_policy or "deny").strip().lower() or "deny"
    if normalized != _ALLOW_UNSANDBOXED_FALLBACK_POLICY:
        return False
    return get_active_capability_profile().name == PROFILE_CLIENT_LOCAL
