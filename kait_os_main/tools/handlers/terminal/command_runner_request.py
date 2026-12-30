from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from .command_runner_profile import _apply_profile_env, _build_cwd_policy_hint, _is_path_allowed

CAPTURE_STREAMS = frozenset({"combined", "stdout", "stderr"})


def resolve_capture_config(
    *,
    capture_path_text: str,
    capture_streams: str,
    overwrite_capture: bool,
    effective_cwd: str,
    allowed_working_directories: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        candidate = Path(capture_path_text).expanduser()
        if not candidate.is_absolute():
            candidate = Path(effective_cwd) / candidate
        resolved_path = candidate.resolve()
    except Exception:
        return None, {
            "error": f"Invalid capture_path: {capture_path_text}",
            "status": "error",
            "success": False,
        }

    if resolved_path.exists() and resolved_path.is_dir():
        return None, {
            "error": "capture_path must resolve to a file",
            "capture_path": str(resolved_path),
            "status": "error",
            "success": False,
        }

    if not _is_path_allowed(resolved_path, allowed_working_directories):
        return None, {
            "error": "capture_path not allowed by policy",
            "allowed_working_directories": allowed_working_directories,
            "capture_path": str(resolved_path),
            "status": "error",
            "success": False,
        }

    if capture_streams not in CAPTURE_STREAMS:
        return None, {
            "error": f"Invalid capture_streams: must be one of {sorted(CAPTURE_STREAMS)}",
            "status": "error",
            "success": False,
        }

    try:
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        if overwrite_capture:
            resolved_path.write_bytes(b"")
        else:
            resolved_path.touch(exist_ok=True)
    except OSError as exc:
        return None, {
            "error": f"Failed to initialize capture_path: {type(exc).__name__}: {exc}",
            "capture_path": str(resolved_path),
            "status": "error",
            "success": False,
        }

    return {
        "path": str(resolved_path),
        "streams": capture_streams,
        "overwrite": overwrite_capture,
        "error": None,
    }, None


def resolve_working_directory(
    cwd_input: Any,
    *,
    allowed_working_directories: list[str],
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    try:
        cwd_path = Path(cwd_input).expanduser().resolve()
    except Exception:
        return None, None, {
            "error": f"Invalid working directory: {cwd_input}",
            "requested_cwd": str(cwd_input),
            "status": "error",
            "success": False,
        }

    requested_cwd = str(cwd_input)
    effective_cwd = str(cwd_path)

    if not cwd_path.exists() or not cwd_path.is_dir():
        return None, None, {
            "error": "Working directory does not exist or is not a directory.",
            "error_code": "invalid_cwd",
            "requested_cwd": requested_cwd,
            "resolved_cwd": effective_cwd,
            "hint": "Use an existing directory as cwd, or omit cwd to use the default working directory.",
            "status": "error",
            "success": False,
        }

    if _is_path_allowed(cwd_path, allowed_working_directories):
        return requested_cwd, effective_cwd, None

    return None, None, {
        "error": "Working directory not allowed by policy",
        "allowed_working_directories": allowed_working_directories,
        "requested_cwd": requested_cwd,
        "resolved_cwd": effective_cwd,
        "cwd_policy_hint": _build_cwd_policy_hint(allowed_working_directories),
        "status": "error",
        "success": False,
    }


def build_execution_env(
    env_vars: Any,
    *,
    profile: str,
    platform: str,
    inherit_env: bool,
    expand_env_placeholders: Callable[[str, dict[str, str], str], str],
) -> dict[str, str]:
    env = os.environ.copy() if inherit_env else {}
    if isinstance(env_vars, dict):
        for key, value in env_vars.items():
            key_text = str(key)
            value_text = expand_env_placeholders(str(value), env, platform)
            env[key_text] = value_text
    _apply_profile_env(env, profile, platform)
    return env


def resolve_env_policy(raw_env_policy: Any) -> tuple[bool, bool, dict[str, Any] | None]:
    if raw_env_policy is None:
        return True, False, None
    if not isinstance(raw_env_policy, dict):
        return True, False, {
            "error": "Invalid env_policy: must be an object",
            "status": "error",
            "success": False,
        }

    reject_empty_path = raw_env_policy.get("reject_empty_path", True)
    allow_explicit_env_reset = raw_env_policy.get("allow_explicit_env_reset", False)
    if not isinstance(reject_empty_path, bool):
        return True, False, {
            "error": "Invalid env_policy.reject_empty_path: must be a boolean",
            "status": "error",
            "success": False,
        }
    if not isinstance(allow_explicit_env_reset, bool):
        return True, False, {
            "error": "Invalid env_policy.allow_explicit_env_reset: must be a boolean",
            "status": "error",
            "success": False,
        }
    return reject_empty_path, allow_explicit_env_reset, None
