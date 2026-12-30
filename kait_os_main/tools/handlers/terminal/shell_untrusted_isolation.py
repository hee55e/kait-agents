"""Untrusted shell isolation owner (fail-closed, no host fallback).

This module owns ONE execution boundary: running a shell command that is known
to be untrusted (model-authored, retrieved-content-authored, or otherwise not
owner-authored) inside a disposable runtime that has no host filesystem mount,
no host home directory, no host secrets, and no network.

Invariants this module enforces:

1. The untrusted child never sees a host path. There is no bind mount, no
   volume, no host ``cwd``. Work happens in a container-local ``/tmp`` tmpfs
   that is discarded when the process exits.
2. The untrusted child never sees an inherited environment. The child
   environment is a fixed minimal set; ``KAIT_*``, provider credentials,
   ``DOCKER_*`` and the caller's environment are never forwarded. A caller that
   supplies ``env``/``environment`` is rejected, not silently ignored, because
   silently dropping it would misrepresent what ran.
3. There is no network. Only the Docker backend is admitted automatically;
   a bubblewrap plan alone does not enforce the required resource limits.
4. There is no privilege. ``--cap-drop=ALL``, ``--security-opt=no-new-privileges``,
   an unprivileged numeric uid, pids/memory/cpu/file-descriptor ceilings, a
   read-only root filesystem, and the engine's default seccomp profile.
5. There is no fallback. If no isolation backend is available, the call is
   denied with ``untrusted_isolation_unavailable``. Nothing in this module can
   degrade into a host subprocess. ``_assert_no_host_escape_flags`` re-checks
   every argv before spawn so a future edit cannot quietly reintroduce a host
   mount or a shared namespace.

Deliberately NOT reused: the existing ``bubblewrap`` shell profile in
``shell_process_sandbox_backends`` starts from ``--ro-bind / /`` (whole host
readable) and inherits the caller environment. That profile is appropriate for
confining a trusted-but-risky command; it is not an untrusted boundary. This
module therefore owns its own argv construction.

Connection contract (the tool executor owns routing, this module owns execution):

    from kait_os_main.tools.handlers.terminal.shell_untrusted_isolation import (
        execute_isolated_shell,
        describe_untrusted_isolation,
    )

    result = await execute_isolated_shell({"command": "...", "timeout_seconds": 30})

``execute_isolated_shell`` never raises for a policy/availability denial; it
returns a result dict with ``success: False`` and a stable ``error_code``. It
does propagate ``asyncio.CancelledError`` after cleaning up the container.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

UNTRUSTED_ISOLATION_DOCKER = "docker"
UNTRUSTED_ISOLATION_BUBBLEWRAP = "bubblewrap"

UNTRUSTED_ISOLATION_UNAVAILABLE = "untrusted_isolation_unavailable"
UNTRUSTED_ISOLATION_INVALID_ARGS = "untrusted_isolation_invalid_args"
UNTRUSTED_ISOLATION_ENV_REJECTED = "untrusted_isolation_env_rejected"
UNTRUSTED_ISOLATION_PRIVILEGE_REJECTED = "untrusted_isolation_privilege_rejected"
UNTRUSTED_ISOLATION_HOST_WORKDIR_REJECTED = "untrusted_isolation_host_workdir_rejected"
UNTRUSTED_ISOLATION_TIMEOUT = "untrusted_isolation_timeout"
UNTRUSTED_ISOLATION_COMMAND_FAILED = "untrusted_isolation_command_failed"
UNTRUSTED_ISOLATION_SPAWN_FAILED = "untrusted_isolation_spawn_failed"

DEFAULT_IMAGE = "python:3.12-slim"
IMAGE_ENV = "KAIT_UNTRUSTED_SHELL_IMAGE"
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 300
DEFAULT_MAX_OUTPUT_BYTES = 256 * 1024
MIN_MAX_OUTPUT_BYTES = 1024
MAX_MAX_OUTPUT_BYTES = 1024 * 1024
MAX_COMMAND_CHARS = 64 * 1024
MAX_STDIN_CHARS = 64 * 1024
CONTAINER_WORKDIR = "/tmp"
CONTAINER_USER = "65534:65534"
CONTAINER_PIDS_LIMIT = 128
CONTAINER_MEMORY = "512m"
CONTAINER_CPUS = "1"
CONTAINER_NOFILE = "256:256"
CONTAINER_TMPFS = "rw,nosuid,nodev,size=64m,mode=1777"
CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"
CONTAINER_NAME_PREFIX = "kait-untrusted-"
# Read-only system images tried, most complete first. Nothing outside these
# paths exists inside the sandbox: no host home, /etc, /tmp or workspace.
BUBBLEWRAP_SYSTEM_IMAGE_CANDIDATES: tuple[tuple[str, ...], ...] = (
    ("/usr", "/bin", "/sbin", "/lib", "/lib64"),
    ("/usr", "/bin", "/lib", "/lib64"),
    ("/usr", "/bin", "/lib"),
)
PROBE_TIMEOUT_SECONDS = 15
PROBE_CACHE_TTL_SECONDS = 30.0

# Any of these in a built argv means the boundary was broken.
_FORBIDDEN_ARGV_FLAGS = (
    "--privileged",
    "--network=host",
    "--net=host",
    "--pid=host",
    "--ipc=host",
    "--uts=host",
    "--userns=host",
    "--mount",
    "--volume",
    "-v",
    "--device",
    "--cap-add",
    "--security-opt=seccomp=unconfined",
    "--security-opt=apparmor=unconfined",
)
_FORBIDDEN_ARGV_PREFIXES = ("--volume=", "--device=", "--mount=", "--cap-add=", "--privileged=")

_PRIVILEGE_ARG_KEYS = frozenset(
    {
        "mounts",
        "mount",
        "volumes",
        "volume",
        "binds",
        "bind",
        "privileged",
        "network",
        "network_mode",
        "cap_add",
        "capabilities",
        "devices",
        "user",
        "uid",
        "gid",
        "pid",
        "ipc",
        "host_mounts",
        "host_paths",
    }
)
_ENV_ARG_KEYS = frozenset({"env", "environment", "env_vars", "inherit_env"})
_WORKDIR_ARG_KEYS = ("workdir", "cwd", "working_directory")

_probe_cache: dict[str, Any] = {}
_probe_cache_lock = threading.Lock()


@dataclass(frozen=True)
class UntrustedIsolationBackend:
    """Resolved backend capability for one call."""

    available: bool
    backend: str | None
    reason: str | None
    docker_executable: str | None = None
    docker_endpoint: str | None = None
    image_id: str | None = None
    bwrap_executable: str | None = None
    bwrap_system_image: tuple[str, ...] = ()
    attempted: tuple[str, ...] = ()

    @property
    def identity(self) -> str | None:
        if self.backend == UNTRUSTED_ISOLATION_DOCKER:
            return self.image_id
        if self.backend == UNTRUSTED_ISOLATION_BUBBLEWRAP:
            return self.bwrap_executable
        return None


@dataclass(frozen=True)
class UntrustedIsolationPlan:
    """A fully resolved, spawn-ready untrusted execution."""

    backend: str
    argv: list[str]
    client_env: dict[str, str]
    command: str
    workdir: str
    timeout_seconds: int
    container_name: str
    identity: str | None
    limits: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _ParsedRequest:
    command: str
    workdir: str
    timeout_seconds: int
    max_output_bytes: int
    stdin_text: str | None
    ignored_args: tuple[str, ...]


def _error(
    code: str,
    message: str,
    *,
    isolation: dict[str, Any] | None = None,
    started: float | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "error",
        "success": False,
        "error": message,
        "error_code": code,
        "isolation": isolation or _denied_isolation_metadata(code),
    }
    if started is not None:
        payload["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    if extra:
        payload.update(extra)
    return payload


def _denied_isolation_metadata(code: str) -> dict[str, Any]:
    return {
        "applied": False,
        "backend": None,
        "identity": None,
        "network": "none",
        "host_mounts": [],
        "host_fallback": False,
        "denied_reason": code,
    }


def _parse_request(args: Any) -> tuple[_ParsedRequest | None, dict[str, Any] | None]:
    if not isinstance(args, dict):
        return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "Isolated shell args must be an object")

    for key in args:
        if not isinstance(key, str):
            return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "Isolated shell args keys must be strings")
        normalized = key.strip().lower()
        if normalized in _ENV_ARG_KEYS:
            return None, _error(
                UNTRUSTED_ISOLATION_ENV_REJECTED,
                "Untrusted execution does not accept caller environment; it never receives host secrets",
            )
        if normalized in _PRIVILEGE_ARG_KEYS:
            return None, _error(
                UNTRUSTED_ISOLATION_PRIVILEGE_REJECTED,
                f"Untrusted execution does not accept '{key}'; mounts, devices and namespaces are fixed",
            )

    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "Isolated shell requires a non-empty 'command' string")
    if "\x00" in command:
        return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "Isolated shell command must not contain NUL")
    if len(command) > MAX_COMMAND_CHARS:
        return None, _error(
            UNTRUSTED_ISOLATION_INVALID_ARGS,
            f"Isolated shell command exceeds {MAX_COMMAND_CHARS} characters",
        )

    workdir = CONTAINER_WORKDIR
    for key in _WORKDIR_ARG_KEYS:
        if key not in args:
            continue
        raw_workdir = args.get(key)
        if raw_workdir is None:
            continue
        if not isinstance(raw_workdir, str):
            return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, f"'{key}' must be a string")
        candidate = raw_workdir.strip()
        if not candidate:
            continue
        # Only container-internal paths are addressable; a host path would be a
        # request to mount host state, which this boundary never does.
        if not candidate.startswith("/") or candidate.startswith("//") or ".." in candidate.split("/"):
            return None, _error(
                UNTRUSTED_ISOLATION_HOST_WORKDIR_REJECTED,
                "Untrusted execution has no host workspace; 'cwd'/'workdir' must be a container path under /tmp",
            )
        if candidate != CONTAINER_WORKDIR and not candidate.startswith(CONTAINER_WORKDIR + "/"):
            return None, _error(
                UNTRUSTED_ISOLATION_HOST_WORKDIR_REJECTED,
                "Untrusted execution workdir is restricted to the disposable /tmp tmpfs",
            )
        workdir = candidate

    timeout_seconds, timeout_error = _coerce_timeout(args.get("timeout_seconds"))
    if timeout_error:
        return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, timeout_error)

    max_output_bytes, output_error = _coerce_max_output(args.get("max_output_bytes"))
    if output_error:
        return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, output_error)

    stdin_text = args.get("stdin_text")
    if stdin_text is not None:
        if not isinstance(stdin_text, str):
            return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "'stdin_text' must be a string")
        if "\x00" in stdin_text:
            return None, _error(UNTRUSTED_ISOLATION_INVALID_ARGS, "'stdin_text' must not contain NUL")
        if len(stdin_text) > MAX_STDIN_CHARS:
            return None, _error(
                UNTRUSTED_ISOLATION_INVALID_ARGS,
                f"'stdin_text' exceeds {MAX_STDIN_CHARS} characters",
            )

    known = {
        "command",
        "timeout_seconds",
        "max_output_bytes",
        "stdin_text",
        *(key for key in _WORKDIR_ARG_KEYS),
    }
    ignored = tuple(sorted(key for key in args if key not in known))

    return (
        _ParsedRequest(
            command=command,
            workdir=workdir,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            stdin_text=stdin_text,
            ignored_args=ignored,
        ),
        None,
    )


def _coerce_timeout(raw: Any) -> tuple[int, str | None]:
    if raw is None:
        return DEFAULT_TIMEOUT_SECONDS, None
    if isinstance(raw, bool):
        return 0, "'timeout_seconds' must be a number"
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        try:
            value = float(raw.strip())
        except ValueError:
            return 0, "'timeout_seconds' must be a number"
    else:
        return 0, "'timeout_seconds' must be a number"
    if value != value or value in (float("inf"), float("-inf")):
        return 0, "'timeout_seconds' must be finite"
    if value < 1:
        return 0, "'timeout_seconds' must be at least 1"
    return int(min(MAX_TIMEOUT_SECONDS, value)), None


def _coerce_max_output(raw: Any) -> tuple[int, str | None]:
    if raw is None:
        return DEFAULT_MAX_OUTPUT_BYTES, None
    if isinstance(raw, bool):
        return 0, "'max_output_bytes' must be an integer"
    if isinstance(raw, str):
        try:
            raw = int(raw.strip())
        except ValueError:
            return 0, "'max_output_bytes' must be an integer"
    if not isinstance(raw, int):
        return 0, "'max_output_bytes' must be an integer"
    if raw < MIN_MAX_OUTPUT_BYTES:
        return 0, f"'max_output_bytes' must be at least {MIN_MAX_OUTPUT_BYTES}"
    return int(min(MAX_MAX_OUTPUT_BYTES, raw)), None


def _docker_client_env() -> dict[str, str]:
    """Minimal environment for the Docker CLI itself.

    Only values the CLI needs to start on this host. Notably absent:
    ``DOCKER_HOST``/``DOCKER_CONTEXT``/``DOCKER_TLS_*`` (the endpoint is passed
    explicitly so an inherited override cannot redirect us to a remote daemon)
    and every ``KAIT_*`` value.
    """
    allowed = ("PATH", "SystemRoot", "SystemDrive", "windir", "TEMP", "TMP", "PATHEXT", "COMSPEC")
    env: dict[str, str] = {}
    for key in allowed:
        value = os.environ.get(key)
        if value:
            env[key] = value
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _container_env() -> dict[str, str]:
    return {
        "PATH": CONTAINER_PATH,
        "HOME": CONTAINER_WORKDIR,
        "TMPDIR": CONTAINER_WORKDIR,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def _assert_no_host_escape_flags(argv: list[str]) -> None:
    """Fail closed if a built argv contains a host-escape or privilege flag."""
    for token in argv:
        text = str(token)
        if text in _FORBIDDEN_ARGV_FLAGS:
            raise ValueError(f"untrusted isolation argv contains forbidden flag {text!r}")
        if text.startswith(_FORBIDDEN_ARGV_PREFIXES):
            raise ValueError(f"untrusted isolation argv contains forbidden flag {text!r}")


def build_untrusted_isolation_plan(
    *,
    command: str,
    workdir: str = CONTAINER_WORKDIR,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    backend: str,
    docker_executable: str | None = None,
    docker_endpoint: str | None = None,
    image_id: str | None = None,
    bwrap_executable: str | None = None,
    system_image_paths: tuple[str, ...] | list[str] | None = None,
    container_name: str | None = None,
    stdin_attached: bool = False,
) -> UntrustedIsolationPlan:
    """Build the spawn-ready argv for one untrusted execution.

    Pure function: no probing, no spawning, no filesystem access. Tests assert
    the argv here without needing a container engine.
    """
    if not isinstance(command, str) or not command.strip():
        raise ValueError("untrusted isolation requires a non-empty command")
    resolved_name = container_name or f"{CONTAINER_NAME_PREFIX}{uuid.uuid4().hex}"
    limits = {
        "timeout_seconds": int(timeout_seconds),
        "pids_limit": CONTAINER_PIDS_LIMIT,
        "memory": CONTAINER_MEMORY,
        "cpus": CONTAINER_CPUS,
        "nofile": CONTAINER_NOFILE,
        "tmpfs": CONTAINER_TMPFS,
        "read_only_rootfs": True,
        "cap_drop": "ALL",
        "no_new_privileges": True,
        "user": CONTAINER_USER,
        "network": "none",
        "host_mounts": [],
    }

    if backend == UNTRUSTED_ISOLATION_DOCKER:
        if not docker_executable or not docker_endpoint or not image_id:
            raise ValueError("docker isolation requires executable, endpoint and immutable image id")
        argv = [
            docker_executable,
            "--host",
            docker_endpoint,
            "run",
            "--rm",
            "--pull=never",
            "--log-driver=none",
            "--no-healthcheck",
            "--name",
            resolved_name,
            "--label",
            "kait.untrusted-shell=1",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--user={CONTAINER_USER}",
            f"--pids-limit={CONTAINER_PIDS_LIMIT}",
            f"--memory={CONTAINER_MEMORY}",
            f"--memory-swap={CONTAINER_MEMORY}",
            f"--cpus={CONTAINER_CPUS}",
            f"--ulimit=nofile={CONTAINER_NOFILE}",
            "--ipc=none",
            f"--tmpfs={CONTAINER_WORKDIR}:{CONTAINER_TMPFS}",
            f"--workdir={workdir}",
            "--hostname=sandbox",
            "--stop-timeout=5",
        ]
        if stdin_attached:
            argv.append("--interactive")
        for key, value in _container_env().items():
            argv.append(f"--env={key}={value}")
        argv.extend(
            [
                "--entrypoint=/usr/bin/timeout",
                image_id,
                "--signal=TERM",
                "--kill-after=5s",
                str(int(timeout_seconds)),
                "/bin/sh",
                "-lc",
                command,
            ]
        )
        _assert_no_host_escape_flags(argv)
        return UntrustedIsolationPlan(
            backend=UNTRUSTED_ISOLATION_DOCKER,
            argv=argv,
            client_env=_docker_client_env(),
            command=command,
            workdir=workdir,
            timeout_seconds=int(timeout_seconds),
            container_name=resolved_name,
            identity=image_id,
            limits=limits,
        )

    if backend == UNTRUSTED_ISOLATION_BUBBLEWRAP:
        if not bwrap_executable:
            raise ValueError("bubblewrap isolation requires an executable")
        # The system image must be declared by the caller. Deriving it from
        # ``os.path.isdir`` would inspect the HOST filesystem and silently emit
        # a runtime with no shell when the host layout differs (e.g. building a
        # Linux plan on Windows). Fail closed instead of guessing.
        if not system_image_paths:
            raise ValueError(
                "bubblewrap isolation requires an explicit read-only system image "
                "(e.g. ('/usr', '/bin', '/lib'))"
            )
        argv = [
            bwrap_executable,
            "--die-with-parent",
            "--new-session",
            "--unshare-all",
            "--clearenv",
            "--tmpfs",
            "/",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            CONTAINER_WORKDIR,
        ]
        # Read-only system image only: no host home, no host /etc, no host /tmp,
        # no host workspace. Anything not listed here does not exist inside.
        for system_path in system_image_paths:
            normalized = str(system_path or "").strip()
            if not normalized.startswith("/") or normalized == "/" or ".." in normalized.split("/"):
                raise ValueError(f"bubblewrap system image path must be an absolute non-root path: {system_path!r}")
            argv.extend(["--ro-bind", normalized, normalized])
        for key, value in _container_env().items():
            argv.extend(["--setenv", key, value])
        argv.extend(["--chdir", workdir, "--", "/bin/sh", "-lc", command])
        _assert_no_host_escape_flags(argv)
        limits = dict(limits)
        limits.update(
            {
                "read_only_rootfs": True,
                "user": "userns",
                "system_image": list(system_image_paths),
                "backend_note": "bubblewrap",
            }
        )
        return UntrustedIsolationPlan(
            backend=UNTRUSTED_ISOLATION_BUBBLEWRAP,
            argv=argv,
            client_env=_docker_client_env(),
            command=command,
            workdir=workdir,
            timeout_seconds=int(timeout_seconds),
            container_name=resolved_name,
            identity=bwrap_executable,
            limits=limits,
        )

    raise ValueError(f"Unknown untrusted isolation backend: {backend!r}")


def _probe_docker() -> UntrustedIsolationBackend:
    executable = shutil.which("docker")
    if not executable:
        return UntrustedIsolationBackend(
            available=False,
            backend=None,
            reason="docker CLI is not installed",
            attempted=("docker",),
        )
    client_env = _docker_client_env()

    def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            env=client_env,
            timeout=PROBE_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    try:
        inspected = _run(["context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"])
        if inspected.returncode:
            return UntrustedIsolationBackend(
                available=False,
                backend=None,
                reason=(
                    "docker endpoint could not be inspected: "
                    + (inspected.stderr or "").strip()[:300]
                ),
                attempted=("docker",),
            )
        endpoint = inspected.stdout.strip().strip('"')
        # Host paths must refer to THIS host. A remote daemon would silently
        # move the "sandbox" onto another machine with different mounts.
        if os.name == "nt":
            if not endpoint.replace('\\', '/').lower().startswith('npipe:////./pipe/'):
                return UntrustedIsolationBackend(
                    available=False,
                    backend=None,
                    reason="docker engine must be a local named pipe, not a remote endpoint",
                    attempted=("docker",),
                )
        elif not endpoint.startswith('unix:///'):
            return UntrustedIsolationBackend(
                available=False,
                backend=None,
                reason="docker engine must be a local unix socket, not a remote endpoint",
                attempted=("docker",),
            )

        info = subprocess.run(
            [executable, "--host", endpoint, "info", "--format", "{{.OSType}}"],
            capture_output=True,
            text=True,
            env=client_env,
            timeout=PROBE_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if info.returncode or info.stdout.strip() != "linux":
            return UntrustedIsolationBackend(
                available=False,
                backend=None,
                reason="docker engine is not a running local Linux engine",
                attempted=("docker",),
            )

        image_name = os.environ.get(IMAGE_ENV, DEFAULT_IMAGE).strip() or DEFAULT_IMAGE
        image = subprocess.run(
            [executable, "--host", endpoint, "image", "inspect", image_name, "--format", "{{.Id}}|{{.Os}}"],
            capture_output=True,
            text=True,
            env=client_env,
            timeout=PROBE_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if image.returncode or not image.stdout.strip().endswith("|linux"):
            return UntrustedIsolationBackend(
                available=False,
                backend=None,
                reason=(
                    f"local Linux image {image_name!r} is unavailable; "
                    "preload a trusted image and set "
                    f"{IMAGE_ENV}. No automatic pull."
                ),
                attempted=("docker",),
            )
        image_id = image.stdout.strip().split("|", 1)[0]
        if not image_id.startswith("sha256:"):
            return UntrustedIsolationBackend(
                available=False,
                backend=None,
                reason="docker image did not resolve to an immutable image id",
                attempted=("docker",),
            )
    except (OSError, subprocess.SubprocessError) as exc:
        return UntrustedIsolationBackend(
            available=False,
            backend=None,
            reason=f"docker probe failed: {type(exc).__name__}",
            attempted=("docker",),
        )

    return UntrustedIsolationBackend(
        available=True,
        backend=UNTRUSTED_ISOLATION_DOCKER,
        reason=None,
        docker_executable=executable,
        docker_endpoint=endpoint,
        image_id=image_id,
        attempted=("docker",),
    )


def _probe_bubblewrap() -> UntrustedIsolationBackend:
    executable = shutil.which("bwrap") or shutil.which("bubblewrap")
    if not executable:
        return UntrustedIsolationBackend(
            available=False,
            backend=None,
            reason="bubblewrap executable is not installed",
            attempted=("bubblewrap",),
        )

    # A bubblewrap plan is only real if it can actually start a shell from the
    # declared read-only system image. Probe by running a harmless command
    # through the exact argv builder, so a missing library path or an
    # unsupported kernel namespace is discovered here instead of at first use.
    reasons: list[str] = []
    for candidate_image in BUBBLEWRAP_SYSTEM_IMAGE_CANDIDATES:
        try:
            plan = build_untrusted_isolation_plan(
                command="true",
                backend=UNTRUSTED_ISOLATION_BUBBLEWRAP,
                bwrap_executable=executable,
                system_image_paths=candidate_image,
                timeout_seconds=PROBE_TIMEOUT_SECONDS,
            )
        except ValueError as exc:
            reasons.append(f"{candidate_image}: {exc}")
            continue
        try:
            completed = subprocess.run(
                plan.argv,
                capture_output=True,
                text=True,
                env=plan.client_env,
                timeout=PROBE_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            reasons.append(f"{candidate_image}: {type(exc).__name__}")
            continue
        if completed.returncode == 0:
            return UntrustedIsolationBackend(
                available=True,
                backend=UNTRUSTED_ISOLATION_BUBBLEWRAP,
                reason=None,
                bwrap_executable=executable,
                bwrap_system_image=tuple(candidate_image),
                attempted=("bubblewrap",),
            )
        detail = (completed.stderr or "").strip().splitlines()
        reasons.append(f"{candidate_image}: exit {completed.returncode} {detail[-1][:200] if detail else ''}")

    return UntrustedIsolationBackend(
        available=False,
        backend=None,
        reason="bubblewrap smoke test failed: " + ("; ".join(reasons) or "no candidate system image worked"),
        attempted=("bubblewrap",),
    )


def _resolve_backend_sync() -> UntrustedIsolationBackend:
    """Probe the strongest available isolation, strongest first."""
    attempted: list[str] = []
    reasons: list[str] = []
    # A read-only host /usr plus unshare-all is not the same contract:
    # without a resource controller it must never be chosen as a fallback.
    for probe in (_probe_docker,):
        candidate = probe()
        attempted.extend(candidate.attempted)
        if candidate.available:
            return UntrustedIsolationBackend(
                available=True,
                backend=candidate.backend,
                reason=None,
                docker_executable=candidate.docker_executable,
                docker_endpoint=candidate.docker_endpoint,
                image_id=candidate.image_id,
                bwrap_executable=candidate.bwrap_executable,
                bwrap_system_image=candidate.bwrap_system_image,
                attempted=tuple(attempted),
            )
        if candidate.reason:
            reasons.append(f"{candidate.attempted[0]}: {candidate.reason}")
    return UntrustedIsolationBackend(
        available=False,
        backend=None,
        reason="; ".join(reasons) or "no untrusted isolation backend is available",
        attempted=tuple(attempted),
    )


async def _resolve_backend(*, refresh: bool = False) -> UntrustedIsolationBackend:
    cache_key = "backend"
    now = time.monotonic()
    if not refresh:
        with _probe_cache_lock:
            cached = _probe_cache.get(cache_key)
        if cached is not None and now - cached[0] < PROBE_CACHE_TTL_SECONDS:
            return cached[1]
    resolved = await asyncio.to_thread(_resolve_backend_sync)
    with _probe_cache_lock:
        _probe_cache[cache_key] = (time.monotonic(), resolved)
    return resolved


async def describe_untrusted_isolation(*, refresh: bool = False) -> dict[str, Any]:
    """Report whether the untrusted boundary can be enforced right now.

    Call this before routing a request so the decision is made on observed
    capability rather than on an assumption that a backend exists.
    """
    backend = await _resolve_backend(refresh=refresh)
    return {
        "available": backend.available,
        "backend": backend.backend,
        "identity": backend.identity,
        "reason": backend.reason,
        "attempted": list(backend.attempted),
        "host_fallback": False,
        "network": "none",
        "host_mounts": [],
        "container_workdir": CONTAINER_WORKDIR,
        "limits": {
            "timeout_seconds": {"default": DEFAULT_TIMEOUT_SECONDS, "max": MAX_TIMEOUT_SECONDS},
            "pids_limit": CONTAINER_PIDS_LIMIT,
            "memory": CONTAINER_MEMORY,
            "cpus": CONTAINER_CPUS,
            "nofile": CONTAINER_NOFILE,
            "max_output_bytes": {"default": DEFAULT_MAX_OUTPUT_BYTES, "max": MAX_MAX_OUTPUT_BYTES},
        },
        "accepts": {
            "required": ["command"],
            "optional": ["workdir|cwd (container path under /tmp)", "timeout_seconds", "stdin_text", "max_output_bytes"],
            "rejected": ["env|environment", "mounts|volumes|binds", "privileged", "network", "cap_add", "devices"],
        },
    }


async def _read_bounded(stream: Any, limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes but keep draining until EOF.

    Stopping the read at the limit would leave a full pipe and block the child
    forever, turning an output-size guard into a hang. Excess bytes are read
    and discarded instead.
    """
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    total = 0
    truncated = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        remaining = limit - total
        if remaining <= 0:
            truncated = True
            continue
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            total += remaining
            truncated = True
            continue
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks), truncated


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _redact(text: str) -> tuple[str, bool]:
    if not text:
        return text, False
    try:
        from kait_os_main.utils.logger import redact_sensitive_text

        redacted = redact_sensitive_text(text)
    except Exception:
        return '[isolation output unavailable: redaction failed]', True
    return redacted, redacted != text


async def _force_remove_container(backend: UntrustedIsolationBackend, name: str) -> None:
    if backend.backend != UNTRUSTED_ISOLATION_DOCKER or not backend.docker_executable:
        return
    argv = [
        backend.docker_executable,
        "--host",
        str(backend.docker_endpoint),
        "rm",
        "-f",
        name,
    ]

    def _run() -> None:
        try:
            subprocess.run(
                argv,
                capture_output=True,
                text=True,
                env=_docker_client_env(),
                timeout=PROBE_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            return

    try:
        await asyncio.to_thread(_run)
    except Exception:
        return


async def execute_isolated_tool(args: dict[str, Any]) -> dict[str, Any]:
    """Adapt public shell calls. Refuse options which would change their meaning."""
    import shlex

    request = dict(args)
    if any(request.get(k) for k in ('background', 'interpreter', 'notify_pattern', 'capture_path', 'command_id')):
        return _error(UNTRUSTED_ISOLATION_INVALID_ARGS,
                      'This run has external input. Use a foreground command or Python script without host paths or interpreter.')
    if request.get('profile') not in (None, 'auto', 'posix'):
        return _error(UNTRUSTED_ISOLATION_INVALID_ARGS, 'Only the isolated POSIX profile is available.')
    script = request.pop('script_text', None)
    if script is not None:
        program = {'python': 'python3 -I -c', 'sh': '/bin/sh -c', 'bash': '/bin/bash -c'}.get(
            str(request.get('script_language') or 'python').lower())
        if not program or not isinstance(script, str) or not script.strip() or request.get('command'):
            return _error(UNTRUSTED_ISOLATION_INVALID_ARGS, 'Use one command or one Python/sh/bash script.')
        request['command'] = program + ' ' + shlex.quote(script)
    if 'timeout' in request:
        request['timeout_seconds'] = request.pop('timeout')
    for key in ('action', 'script_language', 'profile', 'background'):
        request.pop(key, None)
    result = await execute_isolated_shell(request)
    result['external_content'] = {'source': 'isolated_shell', 'untrusted': True}
    result['shell_result_kind'] = 'isolated_foreground'
    return result


async def execute_isolated_shell(args: dict[str, Any]) -> dict[str, Any]:
    """Bound the CLI, pipe drains and stdin even if the in-container timer fails."""
    _, error = _parse_request(args)
    if error is not None:
        return error
    timeout, _ = _coerce_timeout(args.get('timeout_seconds'))
    try:
        async with asyncio.timeout(timeout + 15):
            return await _run_isolated_shell(args)
    except TimeoutError:
        return _error(UNTRUSTED_ISOLATION_TIMEOUT, 'Isolation runtime exceeded its wall-clock deadline.')


async def _run_isolated_shell(args: dict[str, Any]) -> dict[str, Any]:
    """Execute one untrusted shell command inside a disposable isolated runtime.

    Returns a result dict. Never falls back to a host subprocess: when no
    isolation backend is available the call is denied.
    """
    started = time.perf_counter()
    request, parse_error = _parse_request(args)
    if parse_error is not None:
        return parse_error

    assert request is not None
    backend = await _resolve_backend()
    if not backend.available or backend.backend is None:
        return _error(
            UNTRUSTED_ISOLATION_UNAVAILABLE,
            "Untrusted execution was refused: no isolation backend is available "
            f"({backend.reason or 'unknown reason'}). The command was not run on the host.",
            isolation={
                "applied": False,
                "backend": None,
                "identity": None,
                "network": "none",
                "host_mounts": [],
                "host_fallback": False,
                "attempted": list(backend.attempted),
                "denied_reason": UNTRUSTED_ISOLATION_UNAVAILABLE,
                "backend_detail": backend.reason,
            },
            started=started,
        )

    try:
        plan = build_untrusted_isolation_plan(
            command=request.command,
            workdir=request.workdir,
            timeout_seconds=request.timeout_seconds,
            backend=backend.backend,
            docker_executable=backend.docker_executable,
            docker_endpoint=backend.docker_endpoint,
            image_id=backend.image_id,
            bwrap_executable=backend.bwrap_executable,
            system_image_paths=backend.bwrap_system_image,
            stdin_attached=request.stdin_text is not None,
        )
    except ValueError as exc:
        return _error(
            UNTRUSTED_ISOLATION_UNAVAILABLE,
            f"Untrusted isolation plan was rejected: {exc}",
            started=started,
        )

    isolation = {
        "applied": True,
        "backend": plan.backend,
        "identity": plan.identity,
        "network": "none",
        "host_mounts": [],
        "host_fallback": False,
        "workdir": plan.workdir,
        "limits": dict(plan.limits),
        "container_env_keys": sorted(_container_env()),
        "ignored_args": list(request.ignored_args),
    }

    process: asyncio.subprocess.Process | None = None
    try:
        process = await asyncio.create_subprocess_exec(
            *plan.argv,
            stdin=asyncio.subprocess.PIPE if request.stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=plan.client_env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError) as exc:
        return _error(
            UNTRUSTED_ISOLATION_SPAWN_FAILED,
            f"Untrusted isolation runtime could not start: {type(exc).__name__}",
            isolation={**isolation, 'applied': False},
            started=started,
        )

    stdout_task = asyncio.ensure_future(_read_bounded(process.stdout, request.max_output_bytes))
    stderr_task = asyncio.ensure_future(_read_bounded(process.stderr, request.max_output_bytes))
    try:
        if request.stdin_text is not None and process.stdin is not None:
            try:
                process.stdin.write(request.stdin_text.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                try:
                    process.stdin.close()
                except Exception:
                    pass
        (stdout_raw, stdout_truncated), (stderr_raw, stderr_truncated) = await asyncio.gather(
            stdout_task, stderr_task
        )
        exit_code = await process.wait()
    except asyncio.CancelledError:
        for task in (stdout_task, stderr_task):
            task.cancel()
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await _force_remove_container(backend, plan.container_name)
        await asyncio.gather(stdout_task, stderr_task, process.wait(), return_exceptions=True)
        raise
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await _force_remove_container(backend, plan.container_name)

    stdout_text, stdout_redacted = _redact(_decode(stdout_raw))
    stderr_text, stderr_redacted = _redact(_decode(stderr_raw))
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    truncated = stdout_truncated or stderr_truncated
    isolation["output_redacted"] = bool(stdout_redacted or stderr_redacted)
    isolation["output_truncated"] = truncated

    if exit_code == 0:
        return {
            "status": "done",
            "success": True,
            "exit_code": 0,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "truncated": truncated,
            "isolation": isolation,
            "duration_ms": duration_ms,
        }

    timed_out = exit_code in (124, 137)
    return {
        "status": "timeout" if timed_out else "error",
        "success": False,
        "exit_code": exit_code,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "truncated": truncated,
        "error": (
            f"Untrusted command exceeded its {plan.timeout_seconds}s isolation timeout"
            if timed_out
            else f"Untrusted command exited with code {exit_code}"
        ),
        "error_code": UNTRUSTED_ISOLATION_TIMEOUT if timed_out else UNTRUSTED_ISOLATION_COMMAND_FAILED,
        "isolation": isolation,
        "duration_ms": duration_ms,
    }


__all__ = [
    "UNTRUSTED_ISOLATION_BUBBLEWRAP",
    "UNTRUSTED_ISOLATION_COMMAND_FAILED",
    "UNTRUSTED_ISOLATION_DOCKER",
    "UNTRUSTED_ISOLATION_ENV_REJECTED",
    "UNTRUSTED_ISOLATION_HOST_WORKDIR_REJECTED",
    "UNTRUSTED_ISOLATION_INVALID_ARGS",
    "UNTRUSTED_ISOLATION_PRIVILEGE_REJECTED",
    "UNTRUSTED_ISOLATION_SPAWN_FAILED",
    "UNTRUSTED_ISOLATION_TIMEOUT",
    "UNTRUSTED_ISOLATION_UNAVAILABLE",
    "UntrustedIsolationBackend",
    "UntrustedIsolationPlan",
    "build_untrusted_isolation_plan",
    "describe_untrusted_isolation",
    "execute_isolated_shell",
]
