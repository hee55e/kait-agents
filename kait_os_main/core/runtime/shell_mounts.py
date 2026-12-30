"""Shell/terminal mount resolution helpers.

Phase 3 keeps this as a narrow adapter over Runtime Mount Registry. It does not
change shell execution semantics by itself; shell/terminal handlers opt in by
calling these helpers before spawning a process.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
import shlex
from typing import Any

from kait_os_main.core.runtime.mounts import resolve_mount_path, runtime_mounts_from_context


_COMMAND_LOGICAL_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9+.-])(?:skill|project|workspace)://[^\s'"`<>|&;]+"""
)
_EXECUTE_LAUNCHERS = frozenset(
    {
        "bash",
        "cmd",
        "deno",
        "node",
        "perl",
        "powershell",
        "pwsh",
        "py",
        "python",
        "python3",
        "ruby",
        "sh",
        "tsx",
        "ts-node",
        "uv",
        "zsh",
    }
)


def _iter_command_logical_paths(command: str) -> list[str]:
    seen: set[str] = set()
    paths: list[str] = []
    for match in _COMMAND_LOGICAL_PATH_RE.finditer(str(command or "")):
        value = match.group(0).rstrip(",.)]")
        if value and value not in seen:
            seen.add(value)
            paths.append(value)
    return paths


def _quote_shell_path_argument(path: str) -> str:
    """Return a shell-token-safe mounted physical path.

    The command runner receives a single command string. Mounted paths are host
    paths, so an unquoted Windows path with a space must not be spliced into
    that string as-is. POSIX uses ``shlex.quote``;
    Windows/cmd/PowerShell-safe minimum is double quotes around whitespace or
    shell metacharacter paths.
    """
    text = str(path)
    if os.name == "nt":
        if re.search(r"[\s<>&|()^]", text):
            return '"' + text.replace('"', r'\"') + '"'
        return text
    return shlex.quote(text)


def _command_occurrence_is_quoted(command: str, start: int, end: int) -> bool:
    if start <= 0 or end >= len(command):
        return False
    quote = command[start - 1]
    return quote in {"'", '"', "`"} and command[end] == quote


def _replace_first_command_path(command: str, raw_path: str, resolved_path: str) -> str:
    start = command.find(raw_path)
    if start < 0:
        return command
    end = start + len(raw_path)
    replacement = (
        str(resolved_path)
        if _command_occurrence_is_quoted(command, start, end)
        else _quote_shell_path_argument(str(resolved_path))
    )
    return command[:start] + replacement + command[end:]


def _last_shell_token_before(command: str, index: int) -> str:
    prefix = str(command or "")[:index].rstrip()
    if not prefix:
        return ""
    parts = re.split(r"[\s;&|()]+", prefix)
    return parts[-1] if parts else ""


def _logical_path_is_cd_target(command: str, raw_path: str) -> bool:
    start = str(command or "").find(raw_path)
    if start < 0:
        return False
    return _last_shell_token_before(command, start).strip().strip("'\"`").lower() == "cd"


def _is_execute_launcher(token: str) -> bool:
    normalized = str(token or "").strip().strip("'\"`")
    if not normalized:
        return False
    base = re.split(r"[\\/]", normalized)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base in _EXECUTE_LAUNCHERS or base.startswith("python")


def _infer_command_path_capability(command: str, raw_path: str) -> str:
    """Infer whether an auto-discovered command path is executed or read.

    In `node skill://x/scripts/run.mjs`, the executable is `node`; the Skill
    script is a readable script argument. Shell permission policy owns whether
    `node` may run. Mount `execute` is required only when the mounted path is
    itself the command token (for example `skill://x/scripts/run.sh`).
    """
    start = str(command or "").find(raw_path)
    if start < 0:
        return "read"
    return "execute" if not str(command or "")[:start].strip() else "read"


@dataclass(frozen=True)
class ShellMountResolution:
    command: str
    cwd: str | None
    metadata: dict[str, Any]


def resolve_shell_cwd(raw_cwd: str | None, context: dict[str, Any] | None) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve logical cwd such as project://current into a physical cwd.

    Legacy cwd values are returned unchanged. Mounted cwd requires the mount to
    allow the `cwd` capability.
    """
    if not raw_cwd:
        return raw_cwd, None
    mounted = resolve_mount_path(raw_cwd, runtime_mounts_from_context(context), capability="cwd")
    if mounted is None:
        return raw_cwd, None
    return str(mounted.physical_path), mounted.as_metadata()


def resolve_shell_script_path(
    raw_path: str,
    context: dict[str, Any] | None,
    *,
    capability: str = "execute",
) -> tuple[str, dict[str, Any] | None]:
    """Resolve mounted executable script path such as skill://demo/scripts/run.py.

    Explicit script execution requires the `execute` capability by default.
    Legacy paths are returned unchanged.
    """
    mounted = resolve_mount_path(raw_path, runtime_mounts_from_context(context), capability=capability)
    if mounted is None:
        return raw_path, None
    return str(mounted.physical_path), mounted.as_metadata()


def resolve_shell_command_path(
    raw_path: str,
    context: dict[str, Any] | None,
    *,
    capability: str = "read",
) -> tuple[str, dict[str, Any] | None]:
    """Resolve a mounted command argument path.

    Command arguments default to `read`; callers may pass `execute` after
    determining that the path is the target of an interpreter/launcher.
    """
    mounted = resolve_mount_path(raw_path, runtime_mounts_from_context(context), capability=capability)
    if mounted is None:
        return raw_path, None
    return str(mounted.physical_path), mounted.as_metadata()


def prepare_shell_mount_resolution(
    *,
    command: str,
    cwd: str | None,
    script_path: str | None = None,
    context: dict[str, Any] | None = None,
) -> ShellMountResolution:
    """Resolve cwd and optional script path before shell/terminal spawn.

    If `script_path` is provided and appears in `command`, only the first exact
    occurrence is replaced with the resolved physical path. Auto-discovered
    command paths are resolved as read file arguments unless the command context
    shows the path is being executed by a known interpreter/launcher.
    """
    metadata: dict[str, Any] = {"mount_resolution": {}}
    resolved_cwd, cwd_meta = resolve_shell_cwd(cwd, context)
    if cwd_meta:
        metadata["mount_resolution"]["cwd"] = cwd_meta
    resolved_command = command
    if script_path:
        resolved_script, script_meta = resolve_shell_script_path(script_path, context)
        if script_meta:
            metadata["mount_resolution"]["script_path"] = script_meta
        if resolved_script != script_path:
            resolved_command = _replace_first_command_path(resolved_command, script_path, resolved_script)
    else:
        command_path_meta: list[dict[str, Any]] = []
        for raw_path in _iter_command_logical_paths(command):
            capability = "cwd" if _logical_path_is_cd_target(resolved_command, raw_path) else _infer_command_path_capability(resolved_command, raw_path)
            resolved_path, path_meta = resolve_shell_command_path(raw_path, context, capability=capability)
            if not path_meta or resolved_path == raw_path:
                continue
            command_path_meta.append(path_meta)
            resolved_command = _replace_first_command_path(resolved_command, raw_path, resolved_path)
        if command_path_meta:
            metadata["mount_resolution"]["command_paths"] = command_path_meta
    if not metadata["mount_resolution"]:
        metadata = {}
    return ShellMountResolution(command=resolved_command, cwd=resolved_cwd, metadata=metadata)


__all__ = [
    "ShellMountResolution",
    "prepare_shell_mount_resolution",
    "resolve_shell_command_path",
    "resolve_shell_cwd",
    "resolve_shell_script_path",
]
