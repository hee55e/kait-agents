"""
Spawn helpers for terminal sessions.
"""

from __future__ import annotations

import base64
import asyncio
import logging
import os
import shlex
import shutil
import subprocess
import sys
from typing import Any

from .session_models import TerminalConfig

if sys.platform == "win32":
    try:
        from winpty import PTY

        HAS_WINPTY = True
    except Exception:  # pragma: no cover - import error path
        PTY = None
        HAS_WINPTY = False
else:
    import pty

    HAS_WINPTY = False

logger = logging.getLogger(__name__)


_PLACEHOLDER_SHELL_VALUES = {"auto", "default", "shell"}
_STANDARD_SHELL_MODES = {"auto", "powershell", "command_prompt", "git_bash", "wsl", "posix"}
_STANDARD_SHELL_MODE_ALIASES = {
    "auto": "auto",
    "default": "auto",
    "powershell": "powershell",
    "power_shell": "powershell",
    "pwsh": "powershell",
    "command_prompt": "command_prompt",
    "commandprompt": "command_prompt",
    "cmd": "command_prompt",
    "cmd.exe": "command_prompt",
    "git_bash": "git_bash",
    "gitbash": "git_bash",
    "git-bash": "git_bash",
    "bash": "git_bash",
    "wsl": "wsl",
    "windows_subsystem_for_linux": "wsl",
    "posix": "posix",
    "sh": "posix",
    "shell": "posix",
}
_TERMINAL_SHELL_BOOT_WAIT_MS = {
    "auto": 120,
    "powershell": 120,
    "command_prompt": 40,
    "git_bash": 80,
    "wsl": 180,
    "posix": 50,
}
_POWERSHELL_UTF8_PRELUDE = (
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "$OutputEncoding = [Console]::OutputEncoding; "
    "chcp 65001 > $null"
)


def _resolve_terminal_spawn_timeout_ms() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_SPAWN_TIMEOUT_MS", "15000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 15000
    return max(1000, min(parsed, 120000))


def _encode_powershell_command(command: str) -> str:
    script = str(command or "")
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _shell_command_token(command: str) -> str:
    text = str(command or "").strip()
    if not text:
        return ""
    try:
        argv = shlex.split(text, posix=sys.platform != "win32")
    except ValueError:
        stripped = text.strip()
        if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
            return stripped[1:-1]
        return stripped
    return argv[0] if argv else text


def _is_explicit_path(command: str) -> bool:
    return "/" in command or "\\" in command or (len(command) >= 2 and command[1] == ":")


def _shell_candidate_exists(command: str) -> bool:
    executable = _shell_command_token(command)
    if not executable:
        return False
    if _is_explicit_path(executable):
        return os.path.exists(executable)
    return shutil.which(executable) is not None


def normalize_terminal_shell_mode(value: str | None, *, platform: str | None = None) -> tuple[str | None, str | None]:
    raw = str(value or "auto").strip().lower()
    raw = raw.replace("-", "_").replace(" ", "_")
    normalized = _STANDARD_SHELL_MODE_ALIASES.get(raw, raw)
    if normalized not in _STANDARD_SHELL_MODES:
        return None, (
            "Invalid shell_mode. "
            f"Allowed: {', '.join(sorted(_STANDARD_SHELL_MODES))}"
        )
    if platform is not None and normalized == "wsl" and str(platform) != "win32":
        return None, "shell_mode 'wsl' is only supported on Windows hosts"
    return normalized, None


def terminal_shell_mode_default_boot_wait_ms(shell_mode: str | None, *, platform: str | None = None) -> int:
    normalized, _ = normalize_terminal_shell_mode(shell_mode, platform=platform)
    if not normalized:
        normalized = "auto"
    return _TERMINAL_SHELL_BOOT_WAIT_MS.get(normalized, _TERMINAL_SHELL_BOOT_WAIT_MS["auto"])


def _windows_git_bash_candidates() -> list[str]:
    candidates: list[str] = []
    roots = [
        os.getenv("ProgramW6432"),
        os.getenv("ProgramFiles"),
        os.getenv("ProgramFiles(x86)"),
        r"C:\Program Files",
        r"C:\Program Files (x86)",
    ]
    suffixes = [
        os.path.join("Git", "bin", "bash.exe"),
        os.path.join("Git", "usr", "bin", "bash.exe"),
    ]
    seen: set[str] = set()
    for root in roots:
        if not root:
            continue
        for suffix in suffixes:
            path = os.path.join(root, suffix)
            if path in seen:
                continue
            seen.add(path)
            candidates.append(f'"{path}" --login -i')
    return candidates


def _shell_mode_candidates(shell_mode: str, *, platform: str | None = None) -> list[str]:
    selected_platform = str(platform or sys.platform)
    normalized, _ = normalize_terminal_shell_mode(shell_mode, platform=selected_platform)
    if not normalized:
        return []
    if normalized == "auto":
        return []
    if selected_platform == "win32":
        if normalized == "powershell":
            return ["powershell.exe", "pwsh.exe"]
        if normalized == "command_prompt":
            return ["cmd.exe"]
        if normalized == "git_bash":
            return _windows_git_bash_candidates()
        if normalized == "wsl":
            return ["wsl.exe"]
        if normalized == "posix":
            return ["wsl.exe", "bash.exe"]
        return []

    if normalized == "powershell":
        return ["pwsh", "powershell"]
    if normalized == "command_prompt":
        return ["/bin/sh"]
    if normalized in {"git_bash", "posix"}:
        return ["/bin/bash", "/bin/sh", "/bin/zsh"]
    return []


def _default_shell_candidates() -> list[str]:
    if sys.platform == "win32":
        return ["cmd.exe", "powershell.exe"]
    return ["/bin/bash", "/bin/sh", "/bin/zsh"]


def resolve_shell_candidates(
    configured_shell: str,
    *,
    shell_mode: str | None = None,
    strict: bool = False,
) -> list[str]:
    """Build ordered shell candidates (configured first, then OS defaults)."""
    normalized = str(configured_shell or "").strip()
    candidates: list[str] = []
    explicit_candidates = _shell_mode_candidates(shell_mode or "auto")

    if normalized and normalized.lower() not in _PLACEHOLDER_SHELL_VALUES:
        if not (_is_explicit_path(normalized) and not _shell_candidate_exists(normalized)):
            candidates.append(normalized)

    for candidate in explicit_candidates:
        if candidate in candidates:
            continue
        if _shell_candidate_exists(candidate):
            candidates.append(candidate)

    if strict:
        return candidates

    for candidate in _default_shell_candidates():
        if candidate in candidates:
            continue
        if _shell_candidate_exists(candidate):
            candidates.append(candidate)

    if not candidates:
        defaults = _default_shell_candidates()
        if defaults:
            candidates.append(defaults[0])

    return candidates


def resolve_shell(configured_shell: str) -> str:
    """Resolve primary shell path/command based on OS."""
    normalized = str(configured_shell or "").strip()
    if normalized and normalized.lower() not in _PLACEHOLDER_SHELL_VALUES:
        return normalized
    return resolve_shell_candidates(configured_shell)[0]


def build_spawn_environment(config: TerminalConfig) -> dict[str, str]:
    """Build process environment with terminal hints."""
    env = os.environ.copy()
    env.update(config.env_vars)
    env["COLUMNS"] = str(config.cols)
    env["LINES"] = str(config.rows)
    env["TERM"] = "xterm-256color"
    if sys.platform == "win32":
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


async def spawn_terminal_backend(session: Any, shell: str, cwd: str, env: dict[str, str]) -> None:
    """Spawn terminal process and assign session backend fields."""
    if sys.platform == "win32":
        await _spawn_windows_backend(session, shell, cwd, env)
        return
    await _spawn_unix_backend(session, shell, cwd, env)


def _windows_spawn_argv(shell: str) -> list[str]:
    """Build Windows spawn argv and normalize interactive defaults."""
    try:
        argv = shlex.split(shell, posix=False)
    except ValueError:
        argv = [shell]
    if not argv:
        argv = [shell]

    executable = os.path.basename(argv[0]).lower()
    if executable in {"powershell.exe", "powershell", "pwsh.exe", "pwsh"}:
        lowered = {part.lower() for part in argv[1:]}
        if "-nologo" not in lowered:
            argv.append("-NoLogo")
        if "-noprofile" not in lowered:
            argv.append("-NoProfile")
        has_explicit_command = any(flag in lowered for flag in {"-command", "-c", "-file", "-encodedcommand", "-ec"})
        if not has_explicit_command:
            if "-noexit" not in lowered:
                argv.append("-NoExit")
            argv.extend(["-EncodedCommand", _encode_powershell_command(_POWERSHELL_UTF8_PRELUDE)])
    elif executable in {"cmd.exe", "cmd"}:
        lowered = {part.lower() for part in argv[1:]}
        if "/d" not in lowered:
            argv.insert(1, "/d")
        if "/q" not in lowered:
            argv.insert(2, "/q")

    return argv


async def _spawn_windows_backend(session: Any, shell: str, cwd: str, env: dict[str, str]) -> None:
    """
    Spawn Windows terminal using ConPTY-backed pywinpty path only.

    No subprocess-pipe fallback is allowed by architecture contract.
    """
    if not HAS_WINPTY or PTY is None:
        raise RuntimeError(
            "pywinpty is required for Windows terminal backend. "
            "Install with '.\\\\kait_os_main\\\\venv\\\\Scripts\\\\python.exe -m pip install pywinpty'."
        )

    session._master_fd = None
    session._use_pipe_io = False
    session._process = None
    argv = _windows_spawn_argv(shell)
    if not argv:
        raise RuntimeError(f"Resolved empty shell argv for shell={shell!r}")

    try:
        timeout_seconds = _resolve_terminal_spawn_timeout_ms() / 1000

        def _spawn_sync() -> Any:
            pty = PTY(session.config.cols, session.config.rows)
            appname = argv[0]
            cmdline = subprocess.list2cmdline(argv)
            # pywinpty PTY.spawn in this runtime accepts env as optional string payload.
            # Keep inherited environment to avoid fragile casting differences.
            pty.spawn(appname, cmdline, cwd)
            return pty

        pty = await asyncio.wait_for(asyncio.to_thread(_spawn_sync), timeout=timeout_seconds)
        session._pty_proc = pty
    except asyncio.TimeoutError as exc:
        raise RuntimeError(
            f"ConPTY spawn timed out after {int(timeout_seconds * 1000)}ms: shell={shell!r}, cwd={cwd!r}"
        ) from exc
    except Exception as exc:
        raise RuntimeError(
            f"ConPTY spawn failed: shell={shell!r}, cwd={cwd!r}, lib=pywinpty, error={type(exc).__name__}: {exc}"
        ) from exc


async def _spawn_unix_backend(session: Any, shell: str, cwd: str, env: dict[str, str]) -> None:
    """
    Spawn Unix terminal using PTY path only.

    No pipe fallback is allowed by architecture contract.
    """
    master_fd, slave_fd = pty.openpty()
    session._master_fd = master_fd
    session._use_pipe_io = False
    try:
        session._process = await asyncio.create_subprocess_exec(
            shell,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    finally:
        os.close(slave_fd)
