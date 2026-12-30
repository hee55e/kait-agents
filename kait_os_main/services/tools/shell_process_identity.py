from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

try:  # psutil is a runtime dependency in KAIT, but keep shell import tolerant.
    import psutil  # type: ignore
except Exception:  # pragma: no cover - exercised only when optional dependency is absent
    psutil = None  # type: ignore[assignment]


_IDENTITY_VERSION = 1
_CREATE_TIME_TOLERANCE_SECONDS = 0.25


def psutil_available() -> bool:
    return psutil is not None


def _safe_call(default: Any, fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception:
        return default


def _normalize_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return str(Path(text).expanduser()).casefold()
    except Exception:
        return text.casefold()


def _cmdline_hash(cmdline: list[str] | tuple[str, ...] | None) -> str | None:
    if not cmdline:
        return None
    try:
        payload = json.dumps([str(item) for item in cmdline], ensure_ascii=False, separators=(",", ":"))
    except Exception:
        payload = "\u0000".join(str(item) for item in cmdline)
    # Process identity is a kill-authority guardrail.  Preserve lone surrogates
    # instead of replacing them, or distinct command lines can share a hash.
    return hashlib.sha256(payload.encode("utf-8", errors="surrogatepass")).hexdigest()


def _process_group_id(pid: int) -> int | None:
    getpgid = getattr(os, "getpgid", None)
    if not callable(getpgid):
        return None
    try:
        return int(getpgid(pid))
    except Exception:
        return None


def _session_id(pid: int) -> int | None:
    getsid = getattr(os, "getsid", None)
    if not callable(getsid):
        return None
    try:
        return int(getsid(pid))
    except Exception:
        return None


def _process_from_pid(pid: Any) -> Any | None:
    if psutil is None:
        return None
    try:
        parsed = int(pid)
    except Exception:
        return None
    if parsed <= 0:
        return None
    try:
        return psutil.Process(parsed)
    except Exception:
        return None


def capture_process_identity(
    pid: Any,
    *,
    command_id: str | None = None,
    supervisor_token: str | None = None,
    owner_instance_id: str | None = None,
) -> dict[str, Any] | None:
    """Capture a stale-PID-resistant identity for a live process.

    The result is intentionally serializable and durable-safe.  PID alone is not
    sufficient ownership evidence because PIDs can be reused; create_time plus
    executable/cmdline fingerprints are the primary guardrails.
    """

    proc = _process_from_pid(pid)
    if proc is None:
        return None

    try:
        with proc.oneshot():
            parsed_pid = int(proc.pid)
            cmdline = _safe_call([], proc.cmdline)
            if cmdline is None:
                cmdline = []
            cmdline = [str(item) for item in cmdline]
            exe = _safe_call(None, proc.exe)
            cwd = _safe_call(None, proc.cwd)
            name = _safe_call(None, proc.name)
            status = _safe_call(None, proc.status)
            ppid = _safe_call(None, proc.ppid)
            create_time = _safe_call(None, proc.create_time)
    except Exception:
        return None

    identity: dict[str, Any] = {
        "identity_version": _IDENTITY_VERSION,
        "pid": parsed_pid,
        "create_time": float(create_time) if isinstance(create_time, (int, float)) else None,
        "exe": str(exe) if isinstance(exe, str) and exe else None,
        "name": str(name) if isinstance(name, str) and name else None,
        "cmdline": cmdline,
        "cmdline_hash": _cmdline_hash(cmdline),
        "cwd": str(cwd) if isinstance(cwd, str) and cwd else None,
        "ppid": int(ppid) if isinstance(ppid, int) and not isinstance(ppid, bool) else None,
        "status": str(status) if isinstance(status, str) and status else None,
        "process_group_id": _process_group_id(parsed_pid),
        "session_id": _session_id(parsed_pid),
        "captured_at": time.time(),
    }
    if command_id:
        identity["command_id"] = str(command_id)
    if supervisor_token:
        identity["supervisor_token"] = str(supervisor_token)
    if owner_instance_id:
        identity["owner_instance_id"] = str(owner_instance_id)
    return {key: value for key, value in identity.items() if value is not None}


def compact_process_identity(identity: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(identity, Mapping):
        return None
    compact: dict[str, Any] = {}
    for key in (
        "identity_version",
        "pid",
        "create_time",
        "name",
        "exe",
        "cmdline",
        "cmdline_hash",
        "cwd",
        "ppid",
        "process_group_id",
        "session_id",
        "command_id",
        "supervisor_token",
        "owner_instance_id",
    ):
        value = identity.get(key)
        if value is not None:
            compact[key] = value
    return compact or None


def verify_process_identity(identity: Mapping[str, Any] | None) -> dict[str, Any]:
    """Verify that a durable process identity still refers to the same process.

    Returns a structured verdict suitable for both status projection and safe
    kill refusal.  `kill_allowed` is deliberately false when create_time is
    missing, because a raw PID without creation-time evidence is stale-PID prone.
    """

    if not isinstance(identity, Mapping):
        return {
            "matched": False,
            "kill_allowed": False,
            "reason": "missing_process_identity",
            "checks": {},
        }
    pid = identity.get("pid")
    proc = _process_from_pid(pid)
    if psutil is None:
        return {
            "pid": pid,
            "matched": False,
            "kill_allowed": False,
            "reason": "psutil_unavailable",
            "checks": {},
        }
    if proc is None:
        return {
            "pid": pid,
            "matched": False,
            "kill_allowed": False,
            "reason": "process_not_found",
            "checks": {"pid": "not_found"},
        }

    current = capture_process_identity(pid)
    if current is None:
        return {
            "pid": pid,
            "matched": False,
            "kill_allowed": False,
            "reason": "process_unreadable",
            "checks": {"pid": "unreadable"},
        }

    checks: dict[str, str] = {"pid": "match"}
    expected_create_time = identity.get("create_time")
    current_create_time = current.get("create_time")
    if isinstance(expected_create_time, (int, float)) and isinstance(current_create_time, (int, float)):
        if abs(float(expected_create_time) - float(current_create_time)) <= _CREATE_TIME_TOLERANCE_SECONDS:
            checks["create_time"] = "match"
        else:
            checks["create_time"] = "mismatch"
            return {
                "pid": pid,
                "matched": False,
                "kill_allowed": False,
                "reason": "create_time_mismatch",
                "checks": checks,
                "current": compact_process_identity(current),
            }
    else:
        checks["create_time"] = "missing"
        return {
            "pid": pid,
            "matched": False,
            "kill_allowed": False,
            "reason": "create_time_missing",
            "checks": checks,
            "current": compact_process_identity(current),
        }

    expected_exe = _normalize_path(identity.get("exe"))
    current_exe = _normalize_path(current.get("exe"))
    if expected_exe and current_exe:
        if expected_exe == current_exe:
            checks["exe"] = "match"
        else:
            checks["exe"] = "mismatch"
            return {
                "pid": pid,
                "matched": False,
                "kill_allowed": False,
                "reason": "exe_mismatch",
                "checks": checks,
                "current": compact_process_identity(current),
            }
    else:
        checks["exe"] = "unavailable"

    expected_hash = identity.get("cmdline_hash") or _cmdline_hash(identity.get("cmdline"))  # type: ignore[arg-type]
    current_hash = current.get("cmdline_hash")
    if expected_hash and current_hash:
        if expected_hash == current_hash:
            checks["cmdline_hash"] = "match"
        else:
            checks["cmdline_hash"] = "mismatch"
            return {
                "pid": pid,
                "matched": False,
                "kill_allowed": False,
                "reason": "cmdline_mismatch",
                "checks": checks,
                "current": compact_process_identity(current),
            }
    else:
        checks["cmdline_hash"] = "unavailable"

    expected_cwd = _normalize_path(identity.get("cwd"))
    current_cwd = _normalize_path(current.get("cwd"))
    if expected_cwd and current_cwd:
        checks["cwd"] = "match" if expected_cwd == current_cwd else "changed"
    else:
        checks["cwd"] = "unavailable"

    return {
        "pid": pid,
        "matched": True,
        "kill_allowed": True,
        "reason": "matched",
        "checks": checks,
        "current": compact_process_identity(current),
    }


def process_identity_alive(identity: Mapping[str, Any] | None) -> bool:
    verdict = verify_process_identity(identity)
    return bool(verdict.get("matched") and verdict.get("kill_allowed"))
