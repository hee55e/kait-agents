from __future__ import annotations

"""Shell process sandbox backend registry and provider dispatch.

This module owns the backend lookup/probe/dispatch contract for shell-lane
subprocess sandboxing. It intentionally exposes explicit unsupported states
instead of pretending unsupported platforms have a native sandbox backend.
"""

import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.services.system.config_provider.contracts import ShellProcessSandboxConfig

AUTO_SHELL_SANDBOX_BACKEND = "auto"
BUBBLEWRAP_SHELL_SANDBOX_BACKEND = "bubblewrap"
SANDBOX_EXEC_SHELL_SANDBOX_BACKEND = "sandbox_exec"

SHELL_SANDBOX_BACKEND_UNAVAILABLE = "backend_unavailable"
SHELL_SANDBOX_POLICY_UNSUPPORTED = "policy_unsupported"
SHELL_SANDBOX_BACKEND_SUPPORTED = "supported"

_SUPPORTED_BUBBLEWRAP_NETWORK_MODES = frozenset({"inherit", "deny_all"})
_AUTO_BACKEND_PRIORITY = (
    BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
    SANDBOX_EXEC_SHELL_SANDBOX_BACKEND,
)


@dataclass(frozen=True)
class ShellSandboxBackendSlot:
    name: str
    experimental: bool = False


@dataclass(frozen=True)
class ShellSandboxBackendProbe:
    requested_backend: str
    resolved_backend: str | None
    capability_status: str
    reason: str | None
    attempted_backends: tuple[str, ...] = ()
    slot: ShellSandboxBackendSlot | None = None
    backend_details: dict[str, Any] = field(default_factory=dict)

    @property
    def supported(self) -> bool:
        return (
            self.capability_status == SHELL_SANDBOX_BACKEND_SUPPORTED
            and self.slot is not None
            and isinstance(self.resolved_backend, str)
            and bool(self.resolved_backend)
        )


@dataclass(frozen=True)
class ShellSandboxBackendPolicyProbe:
    resolved_backend: str
    capability_status: str
    reason: str | None

    @property
    def supported(self) -> bool:
        return self.capability_status == SHELL_SANDBOX_BACKEND_SUPPORTED


@dataclass(frozen=True)
class ShellSandboxBackendExecutionPlan:
    command: str
    cwd: str
    env: dict[str, str]
    read_deny_paths: list[str]
    write_allow_paths: list[str]


_REGISTERED_BACKEND_SLOTS: dict[str, ShellSandboxBackendSlot] = {
    BUBBLEWRAP_SHELL_SANDBOX_BACKEND: ShellSandboxBackendSlot(name=BUBBLEWRAP_SHELL_SANDBOX_BACKEND),
    SANDBOX_EXEC_SHELL_SANDBOX_BACKEND: ShellSandboxBackendSlot(
        name=SANDBOX_EXEC_SHELL_SANDBOX_BACKEND,
        experimental=True,
    ),
}


def get_shell_sandbox_backend_slot(name: str | None) -> ShellSandboxBackendSlot | None:
    normalized = _normalize_backend_name(name)
    if normalized == AUTO_SHELL_SANDBOX_BACKEND:
        return None
    return _REGISTERED_BACKEND_SLOTS.get(normalized)


def list_shell_sandbox_backend_slots() -> list[ShellSandboxBackendSlot]:
    return [
        _REGISTERED_BACKEND_SLOTS[BUBBLEWRAP_SHELL_SANDBOX_BACKEND],
        _REGISTERED_BACKEND_SLOTS[SANDBOX_EXEC_SHELL_SANDBOX_BACKEND],
    ]


def probe_shell_sandbox_backend(
    *,
    requested_backend: str,
    platform: str,
) -> ShellSandboxBackendProbe:
    normalized_backend = _normalize_backend_name(requested_backend)
    normalized_platform = _normalize_platform(platform)

    if normalized_backend == AUTO_SHELL_SANDBOX_BACKEND:
        return _probe_auto_shell_sandbox_backend(platform=normalized_platform)

    return _probe_named_shell_sandbox_backend(
        requested_backend=normalized_backend,
        backend_name=normalized_backend,
        platform=normalized_platform,
    )


def probe_shell_sandbox_backend_policy(
    *,
    backend_probe: ShellSandboxBackendProbe,
    sandbox_config: ShellProcessSandboxConfig,
) -> ShellSandboxBackendPolicyProbe:
    resolved_backend = str(backend_probe.resolved_backend or "").strip().lower()
    if not backend_probe.supported or not resolved_backend:
        return ShellSandboxBackendPolicyProbe(
            resolved_backend=resolved_backend or str(backend_probe.requested_backend or ""),
            capability_status=str(backend_probe.capability_status or SHELL_SANDBOX_BACKEND_UNAVAILABLE),
            reason=backend_probe.reason,
        )

    if resolved_backend == BUBBLEWRAP_SHELL_SANDBOX_BACKEND:
        return _probe_bubblewrap_policy(sandbox_config)

    return ShellSandboxBackendPolicyProbe(
        resolved_backend=resolved_backend,
        capability_status=SHELL_SANDBOX_POLICY_UNSUPPORTED,
        reason=f"Shell sandbox backend '{resolved_backend}' has no registered policy validator",
    )


def prepare_shell_sandbox_backend_execution(
    *,
    backend_probe: ShellSandboxBackendProbe,
    command: str,
    cwd: str,
    env: dict[str, str],
    sandbox_config: ShellProcessSandboxConfig,
) -> ShellSandboxBackendExecutionPlan:
    resolved_backend = str(backend_probe.resolved_backend or "").strip().lower()
    if not backend_probe.supported or not resolved_backend:
        raise ValueError("Shell sandbox backend is unavailable")

    if resolved_backend == BUBBLEWRAP_SHELL_SANDBOX_BACKEND:
        executable = str(backend_probe.backend_details.get("executable") or "").strip()
        if not executable:
            raise ValueError("Shell sandbox backend 'bubblewrap' is missing an executable")
        return _prepare_bubblewrap_execution(
            command=command,
            cwd=cwd,
            env=env,
            bwrap_executable=executable,
            sandbox_config=sandbox_config,
        )

    raise ValueError(f"Shell sandbox backend '{resolved_backend}' has no registered prepare handler")


def _probe_auto_shell_sandbox_backend(*, platform: str) -> ShellSandboxBackendProbe:
    attempted_backends: list[str] = []
    attempted_reasons: list[str] = []

    for backend_name in _AUTO_BACKEND_PRIORITY:
        attempted_backends.append(backend_name)
        candidate_probe = _probe_named_shell_sandbox_backend(
            requested_backend=AUTO_SHELL_SANDBOX_BACKEND,
            backend_name=backend_name,
            platform=platform,
        )
        if candidate_probe.supported:
            return ShellSandboxBackendProbe(
                requested_backend=AUTO_SHELL_SANDBOX_BACKEND,
                resolved_backend=candidate_probe.resolved_backend,
                capability_status=SHELL_SANDBOX_BACKEND_SUPPORTED,
                reason=None,
                attempted_backends=tuple(attempted_backends),
                slot=candidate_probe.slot,
                backend_details=dict(candidate_probe.backend_details),
            )
        if candidate_probe.reason:
            attempted_reasons.append(f"{backend_name}: {candidate_probe.reason}")

    reason_suffix = "; ".join(attempted_reasons)
    message = f"No supported shell sandbox backend is available on platform '{platform}'"
    if reason_suffix:
        message = f"{message}: {reason_suffix}"
    return ShellSandboxBackendProbe(
        requested_backend=AUTO_SHELL_SANDBOX_BACKEND,
        resolved_backend=None,
        capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
        reason=message,
        attempted_backends=tuple(attempted_backends),
        slot=None,
        backend_details={},
    )


def _probe_named_shell_sandbox_backend(
    *,
    requested_backend: str,
    backend_name: str,
    platform: str,
) -> ShellSandboxBackendProbe:
    slot = get_shell_sandbox_backend_slot(backend_name)
    if slot is None:
        return ShellSandboxBackendProbe(
            requested_backend=requested_backend,
            resolved_backend=None,
            capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
            reason=f"Unsupported shell sandbox backend: {backend_name}",
            attempted_backends=(backend_name,),
            slot=None,
            backend_details={},
        )

    if backend_name == BUBBLEWRAP_SHELL_SANDBOX_BACKEND:
        return _probe_bubblewrap_backend(requested_backend=requested_backend, slot=slot, platform=platform)

    if backend_name == SANDBOX_EXEC_SHELL_SANDBOX_BACKEND:
        return _probe_sandbox_exec_backend(requested_backend=requested_backend, slot=slot, platform=platform)

    return ShellSandboxBackendProbe(
        requested_backend=requested_backend,
        resolved_backend=backend_name,
        capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
        reason=f"Shell sandbox backend '{backend_name}' has no registered probe handler",
        attempted_backends=(backend_name,),
        slot=slot,
        backend_details={},
    )


def _probe_bubblewrap_backend(
    *,
    requested_backend: str,
    slot: ShellSandboxBackendSlot,
    platform: str,
) -> ShellSandboxBackendProbe:
    if not platform.startswith("linux"):
        return ShellSandboxBackendProbe(
            requested_backend=requested_backend,
            resolved_backend=BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
            capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
            reason=(
                f"Shell sandbox backend '{BUBBLEWRAP_SHELL_SANDBOX_BACKEND}' is unsupported on platform '{platform}'"
            ),
            attempted_backends=(BUBBLEWRAP_SHELL_SANDBOX_BACKEND,),
            slot=slot,
            backend_details={},
        )

    executable = _resolve_bubblewrap_executable()
    if not executable:
        return ShellSandboxBackendProbe(
            requested_backend=requested_backend,
            resolved_backend=BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
            capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
            reason=(
                "Shell sandbox backend 'bubblewrap' is unavailable because no bubblewrap executable was found"
            ),
            attempted_backends=(BUBBLEWRAP_SHELL_SANDBOX_BACKEND,),
            slot=slot,
            backend_details={},
        )

    return ShellSandboxBackendProbe(
        requested_backend=requested_backend,
        resolved_backend=BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
        capability_status=SHELL_SANDBOX_BACKEND_SUPPORTED,
        reason=None,
        attempted_backends=(BUBBLEWRAP_SHELL_SANDBOX_BACKEND,),
        slot=slot,
        backend_details={"executable": executable},
    )


def _probe_sandbox_exec_backend(
    *,
    requested_backend: str,
    slot: ShellSandboxBackendSlot,
    platform: str,
) -> ShellSandboxBackendProbe:
    return ShellSandboxBackendProbe(
        requested_backend=requested_backend,
        resolved_backend=SANDBOX_EXEC_SHELL_SANDBOX_BACKEND,
        capability_status=SHELL_SANDBOX_BACKEND_UNAVAILABLE,
        reason=(
            "Shell sandbox backend 'sandbox_exec' is registered as an experimental slot "
            f"and is not implemented on platform '{platform}'"
        ),
        attempted_backends=(SANDBOX_EXEC_SHELL_SANDBOX_BACKEND,),
        slot=slot,
        backend_details={},
    )


def _probe_bubblewrap_policy(sandbox_config: ShellProcessSandboxConfig) -> ShellSandboxBackendPolicyProbe:
    network_mode = str(sandbox_config.network_mode or "inherit").strip().lower() or "inherit"
    if network_mode not in _SUPPORTED_BUBBLEWRAP_NETWORK_MODES:
        return ShellSandboxBackendPolicyProbe(
            resolved_backend=BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
            capability_status=SHELL_SANDBOX_POLICY_UNSUPPORTED,
            reason=(
                "Shell sandbox backend 'bubblewrap' does not support "
                f"network_mode '{network_mode}'"
            ),
        )
    return ShellSandboxBackendPolicyProbe(
        resolved_backend=BUBBLEWRAP_SHELL_SANDBOX_BACKEND,
        capability_status=SHELL_SANDBOX_BACKEND_SUPPORTED,
        reason=None,
    )


def _resolve_bubblewrap_executable() -> str | None:
    return shutil.which("bwrap") or shutil.which("bubblewrap")


def _prepare_bubblewrap_execution(
    *,
    command: str,
    cwd: str,
    env: dict[str, str],
    bwrap_executable: str,
    sandbox_config: ShellProcessSandboxConfig,
) -> ShellSandboxBackendExecutionPlan:
    effective_cwd = str(Path(cwd).expanduser().resolve())
    write_allow_paths = _dedupe_paths([effective_cwd, *list(sandbox_config.write_allow_paths)])
    read_deny_paths = _dedupe_paths(list(sandbox_config.read_deny_paths))
    network_mode = str(sandbox_config.network_mode or "inherit").strip().lower() or "inherit"

    bwrap_args: list[str] = [
        bwrap_executable,
        "--die-with-parent",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]

    if network_mode == "deny_all":
        bwrap_args.append("--unshare-net")

    for allowed_path in write_allow_paths:
        bwrap_args.extend(_bubblewrap_bind_args(allowed_path, writable=True))

    for denied_path in read_deny_paths:
        bwrap_args.extend(_bubblewrap_deny_args(denied_path))

    bwrap_args.extend(["--chdir", effective_cwd, "sh", "-lc", command])
    return ShellSandboxBackendExecutionPlan(
        command=shlex.join(bwrap_args),
        cwd=effective_cwd,
        env=dict(env),
        read_deny_paths=read_deny_paths,
        write_allow_paths=write_allow_paths,
    )


def _dedupe_paths(paths: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for path_text in paths:
        normalized = str(path_text or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _bubblewrap_bind_args(path_text: str, *, writable: bool) -> list[str]:
    candidate = Path(path_text)
    if not candidate.exists():
        return []
    flag = "--bind" if writable else "--ro-bind"
    return [flag, str(candidate), str(candidate)]


def _bubblewrap_deny_args(path_text: str) -> list[str]:
    candidate = Path(path_text)
    if not candidate.exists():
        return []
    if candidate.is_dir():
        return ["--tmpfs", str(candidate)]
    return ["--ro-bind", "/dev/null", str(candidate)]


def _normalize_backend_name(value: str | None) -> str:
    normalized = str(value or AUTO_SHELL_SANDBOX_BACKEND).strip().lower() or AUTO_SHELL_SANDBOX_BACKEND
    return normalized


def _normalize_platform(value: str | None) -> str:
    return str(value or "").strip().lower() or "unknown"


def resolve_project_docker_network(sandbox_config: ShellProcessSandboxConfig | None, requested: str) -> str:
    ceiling = str(getattr(sandbox_config, "network_mode", None) or "inherit").strip().lower()
    return "bridge" if requested == "bridge" and ceiling == "inherit" else "none"


# Project confinement uses the existing sandbox execution owner. Unlike the
# legacy ro-bind-/ backend, Docker exposes ONLY explicitly selected host roots.
def prepare_project_docker_execution(*, command: str, cwd: str, config: Any,
                                     sandbox_config: ShellProcessSandboxConfig,
                                     env_overrides: dict[str, str] | None = None,
                                     timeout_seconds: int = 60,
                                     project_network: str = "none") -> tuple[list[str], dict[str, Any]]:
    import json
    import os
    import subprocess
    from kait_os_main.core.interfaces.filesystem import filesystem_policy_allows_path

    executable = shutil.which("docker")
    if not executable:
        raise ValueError("Docker CLI is not installed; install/start a local Linux Docker engine.")

    client_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("DOCKER_")}

    def probe(*args):
        result = subprocess.run([executable, *args], capture_output=True, text=True, env=client_env,
                                timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise ValueError(f"Docker probe failed ({result.returncode}): {result.stderr.strip()[:500]}")
        return result.stdout.strip()

    endpoint = json.loads(probe("context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"))
    # Host paths must refer to THIS host, never a remote daemon or an inherited
    # DOCKER_HOST/DOCKER_CONTEXT override. Endpoint is passed explicitly below.
    if os.name == "nt":
        if not str(endpoint).startswith("npipe://"):
            raise ValueError("Project Docker requires a local named-pipe engine, not a remote endpoint.")
    elif not str(endpoint).startswith("unix://"):
        raise ValueError("Project Docker requires a local Unix-socket engine.")
    prefix = [executable, "--host", endpoint]
    info = subprocess.run([*prefix, "info", "--format", "{{.OSType}}"],
                          capture_output=True, text=True, timeout=15, env=client_env)
    if info.returncode or info.stdout.strip() != "linux":
        raise ValueError("Project Docker requires a running local Linux engine: " + info.stderr.strip()[:500])
    image_name = os.environ.get("KAIT_PROJECT_SHELL_IMAGE", "pac-desktop:0.2.0")
    inspected = subprocess.run([*prefix, "image", "inspect", image_name, "--format", "{{.Id}}|{{.Os}}"],
                               capture_output=True, text=True, timeout=15, env=client_env)
    if inspected.returncode or not inspected.stdout.strip().endswith("|linux"):
        raise ValueError(f"Local Linux image {image_name!r} unavailable; preload a trusted development image and set KAIT_PROJECT_SHELL_IMAGE. No automatic pull.")
    image_id = inspected.stdout.strip().split("|", 1)[0]
    if not image_id.startswith("sha256:"):
        raise ValueError("Docker image did not resolve to an immutable image ID")
    if config.unrestricted or not config.allowed_paths:
        raise ValueError("Project Docker requires explicit nonempty finite roots.")
    if not filesystem_policy_allows_path(Path(cwd), config):
        raise ValueError("Project cwd is outside frozen roots.")
    if any(rule != "allow" for rule in config.dangerous_actions.values()):
        raise ValueError("Individual filesystem action gates cannot be represented by arbitrary subprocess execution.")
    if sandbox_config.enabled and (sandbox_config.read_deny_paths or sandbox_config.write_allow_paths):
        raise ValueError("Existing shell deny/write subpath policy cannot be weakened by project Docker.")
    roots = [Path(root).expanduser().resolve(strict=True) for root in config.allowed_paths]
    network = resolve_project_docker_network(sandbox_config, project_network)
    argv = [*prefix, "run", "--rm", "--pull=never", "--interactive", "--read-only",
            f"--network={network}", "--cap-drop=ALL", "--cap-add=SETUID", "--cap-add=SETGID",
            "--cap-add=SETPCAP", "--cap-add=KILL", "--security-opt=no-new-privileges",
            "--pids-limit=256", "--memory=2g", "--cpus=2",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=256m,mode=1777", "--env=HOME=/tmp",
            "--env=PYTHONDONTWRITEBYTECODE=1"]
    container_cwd = None
    for index, root in enumerate(roots):
        if not root.is_dir() or "," in str(root):
            raise ValueError("Project Docker roots must be existing directories without commas.")
        target = f"/workspace/root{index}"
        mount = f"type=bind,source={root},target={target}"
        if config.read_only:
            mount += ",readonly"
        argv.extend(["--mount", mount])
        try:
            relative = Path(cwd).resolve().relative_to(root)
            container_cwd = target + ("/" + relative.as_posix() if relative.parts else "")
        except ValueError:
            pass
    if container_cwd is None:
        raise ValueError("No project root contains cwd")
    child_environment = []
    for key, value in (env_overrides or {}).items():
        if not isinstance(key, str) or not key or "=" in key or "\x00" in key or not isinstance(value, str) or "\x00" in value:
            raise ValueError("Invalid project container environment")
        child_environment.append(f"{key}={value}")
    # timeout runs INSIDE the container, so killing/disconnecting the client
    # cannot leave an unbounded daemon-side process. Root timeout supervisor
    # drops ALL child capability sets and UID before executing user code; the
    # unprivileged child cannot stop/kill/ptrace its supervisor. No host secrets.
    argv.extend(["--workdir", container_cwd, "--entrypoint=/usr/bin/timeout", image_id,
                 "--signal=KILL", str(max(1, min(86400, timeout_seconds))),
                 "/usr/bin/setpriv", "--reuid=65534", "--regid=65534", "--clear-groups",
                 "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
                 "/usr/bin/env", *child_environment, "/bin/sh", "-c", command])
    return argv, {"enabled": True, "applied": True, "resolved_backend": "docker",
                  "image_id": image_id, "container_cwd": container_cwd,
                  "host_roots": [str(root) for root in roots], "read_only": config.read_only,
                  "network_mode": "deny_all" if network == "none" else "bridge",
                  "network": network, "fallback_used": False}
