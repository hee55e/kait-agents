from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from typing import Any, Mapping

from kait_os_main.services.tools.shell_process_identity import (
    capture_process_identity,
    compact_process_identity,
    psutil_available,
    verify_process_identity,
)

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - optional defensive fallback
    psutil = None  # type: ignore[assignment]


_TERMINATE_GRACE_SECONDS = 1.0
_FORCE_GRACE_SECONDS = 2.0
_CREATE_TIME_TOLERANCE_SECONDS = 0.25
SHELL_OWNERSHIP_ENV_KEY = "KAIT_SHELL_OWNERSHIP_TOKEN"


def _is_windows(platform: str | None = None) -> bool:
    return str(platform or sys.platform).lower().startswith("win")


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


def _safe_process_summary(proc: Any) -> dict[str, Any]:
    try:
        with proc.oneshot():
            pid = int(proc.pid)
            name = None
            exe = None
            cmdline: list[str] = []
            status = None
            create_time = None
            cpu_percent = None
            rss_mb = None
            try:
                name = proc.name()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                exe = proc.exe()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                raw_cmdline = proc.cmdline()
                if raw_cmdline:
                    cmdline = [str(item) for item in raw_cmdline]
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                status = proc.status()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                create_time = float(proc.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                cpu_percent = float(proc.cpu_percent(interval=None))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            try:
                memory = proc.memory_info()
                rss_mb = round(float(getattr(memory, "rss", 0)) / (1024 * 1024), 3)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                pass
            return {
                key: value
                for key, value in {
                    "pid": pid,
                    "name": name,
                    "exe": exe,
                    "cmdline": cmdline,
                    "status": status,
                    "create_time": create_time,
                    "cpu_percent": cpu_percent,
                    "rss_mb": rss_mb,
                }.items()
                if value is not None
            }
    except Exception:
        return {"pid": getattr(proc, "pid", None), "status": "unreadable"}


def collect_process_tree_status(identity: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return heartbeat/status for the owned process tree without mutating it."""

    # NOTE: keep this function tree-scoped. Escaped/detached children whose
    # root process already exited are handled by collect_potential_escaped_processes().

    if psutil is None:
        return {
            "available": False,
            "reason": "psutil_unavailable",
            "root_identity_verification": verify_process_identity(identity),
        }

    verification = verify_process_identity(identity)
    if not verification.get("matched"):
        return {
            "available": False,
            "reason": verification.get("reason") or "identity_not_matched",
            "root_identity_verification": verification,
        }

    root = _process_from_pid(identity.get("pid") if isinstance(identity, Mapping) else None)
    if root is None:
        return {
            "available": False,
            "reason": "process_not_found",
            "root_identity_verification": verification,
        }

    descendants: list[Any] = []
    try:
        descendants = list(root.children(recursive=True))
    except Exception:
        descendants = []
    processes = [root, *descendants]
    summaries = [_safe_process_summary(proc) for proc in processes]
    rss_total_mb = round(sum(float(item.get("rss_mb") or 0.0) for item in summaries), 3)
    cpu_total_percent = round(sum(float(item.get("cpu_percent") or 0.0) for item in summaries), 3)
    return {
        "available": True,
        "root_identity_verification": verification,
        "root": summaries[0] if summaries else None,
        "descendants": summaries[1:],
        "process_count": len(summaries),
        "descendant_count": max(0, len(summaries) - 1),
        "rss_total_mb": rss_total_mb,
        "cpu_total_percent": cpu_total_percent,
        "sampled_at": time.time(),
    }


def collect_potential_escaped_processes(
    identity: Mapping[str, Any] | None,
    *,
    command_text: str | None = None,
    limit: int = 20,
    settle_seconds: float = 0.0,
) -> dict[str, Any]:
    """Best-effort scan for processes that escaped the owned tree.

    Normal tree status follows live parent/child relationships from the verified
    root.  Some build tools intentionally detach children into a new process
    group/session; once the root exits those children may no longer be reachable
    via ``root.children(recursive=True)``.  On Windows, psutil commonly retains
    the original parent PID for such detached children, so scan for durable
    candidates by captured root PID plus create-time guard.  This is an
    observability/reporting surface; kill paths still require identity checks.
    A per-launch inherited environment token also identifies detached grandchildren
    after an intermediate parent exits. Command-text similarity is never ownership.
    """

    if psutil is None:
        return {"available": False, "reason": "psutil_unavailable", "escaped_count": 0}
    if not isinstance(identity, Mapping):
        return {"available": False, "reason": "missing_process_identity", "escaped_count": 0}
    try:
        root_pid = int(identity.get("pid"))
    except Exception:
        return {"available": False, "reason": "missing_root_pid", "escaped_count": 0}
    if root_pid <= 0:
        return {"available": False, "reason": "missing_root_pid", "escaped_count": 0}

    root_create_time = identity.get("create_time")
    if not isinstance(root_create_time, (int, float)) or isinstance(root_create_time, bool):
        return {"available": False, "reason": "missing_root_create_time", "escaped_count": 0}
    min_create_time = float(root_create_time) - _CREATE_TIME_TOLERANCE_SECONDS
    ownership_token = identity.get("ownership_token")
    candidates: list[dict[str, Any]] = []
    scanned = 0

    def scan_once() -> None:
        nonlocal candidates, scanned
        candidates = []
        scanned = 0
        # Snapshot cheap attrs first so PID reuse is checked independently of
        # iteration order. Read environment only for recent non-direct children.
        processes = list(psutil.process_iter(["pid", "ppid", "name", "create_time"]))
        root_reused = any(
            proc.info.get("pid") == root_pid
            and (not isinstance(proc.info.get("create_time"), (int, float))
                 or abs(float(proc.info["create_time"]) - float(root_create_time)) > _CREATE_TIME_TOLERANCE_SECONDS)
            for proc in processes
        )
        for proc in processes:
            scanned += 1
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid <= 0 or pid == root_pid:
                    continue
                create_time = info.get("create_time")
                if not isinstance(create_time, (int, float)) or isinstance(create_time, bool) or float(create_time) < min_create_time:
                    continue
                parent_match = not root_reused and int(info.get("ppid") or 0) == root_pid
                ownership_match = False
                if not parent_match and isinstance(ownership_token, str) and ownership_token:
                    try:
                        ownership_match = proc.environ().get(SHELL_OWNERSHIP_ENV_KEY) == ownership_token
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                        pass
                if not parent_match and not ownership_match:
                    continue
                summary = _safe_process_summary(proc)
                if ownership_match:
                    summary["ownership_token_match"] = True
                if parent_match:
                    summary["parent_pid_match"] = True
                candidates.append(summary)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):  # type: ignore[union-attr]
                continue
            except Exception:
                continue

    scan_once()
    if not candidates and settle_seconds > 0:
        time.sleep(min(max(float(settle_seconds), 0.0), 1.0))
        scan_once()

    escaped = candidates[: max(0, int(limit))]
    return {
        "available": True,
        "reason": "scan_complete",
        "scan_strategy": "ppid_or_inherited_ownership_create_time_guard",
        "root_pid": root_pid,
        "root_create_time": root_create_time,
        "scanned_process_count": scanned,
        "escaped_count": len(candidates),
        "escaped_processes": escaped,
        "truncated": len(candidates) > len(escaped),
        "sampled_at": time.time(),
        "settle_seconds": min(max(float(settle_seconds), 0.0), 1.0),
    }


async def _run_taskkill(pid: int, *, force: bool) -> dict[str, Any]:
    args = ["taskkill", "/PID", str(pid), "/T"]
    if force:
        args.append("/F")
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        return {
            "method": "taskkill_tree",
            "returncode": proc.returncode,
            "stdout": stdout.decode("utf-8", errors="replace")[-1000:],
            "stderr": stderr.decode("utf-8", errors="replace")[-1000:],
        }
    except Exception as exc:
        return {"method": "taskkill_tree", "error": f"{type(exc).__name__}: {exc}"}


def _signal_posix_group(pid: int, *, force: bool) -> dict[str, Any]:
    sig = getattr(signal, "SIGKILL", signal.SIGTERM) if force else signal.SIGTERM
    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, sig)
        return {"method": "process_group", "signal": sig.name, "process_group_id": pgid}
    except Exception as exc:
        try:
            os.kill(pid, sig)
            return {"method": "process", "signal": sig.name, "fallback_from_group_error": f"{type(exc).__name__}: {exc}"}
        except Exception as fallback_exc:
            return {
                "method": "process_group",
                "signal": sig.name,
                "error": f"{type(exc).__name__}: {exc}",
                "fallback_error": f"{type(fallback_exc).__name__}: {fallback_exc}",
            }


def _signal_psutil_tree(pid: int, *, force: bool) -> dict[str, Any]:
    if psutil is None:
        return {"method": "psutil_tree", "error": "psutil_unavailable"}
    root = _process_from_pid(pid)
    if root is None:
        return {"method": "psutil_tree", "error": "process_not_found"}
    try:
        children = list(root.children(recursive=True))
    except Exception:
        children = []
    processes = [*children, root]
    signaled: list[int] = []
    errors: list[dict[str, Any]] = []
    for proc in processes:
        try:
            if force:
                proc.kill()
            else:
                proc.terminate()
            signaled.append(int(proc.pid))
        except psutil.NoSuchProcess:  # type: ignore[union-attr]
            continue
        except Exception as exc:
            errors.append({"pid": getattr(proc, "pid", None), "error": f"{type(exc).__name__}: {exc}"})
    return {"method": "psutil_tree", "force": force, "signaled_pids": signaled, "errors": errors}


def _signal_process_handle(process: Any | None, *, force: bool) -> dict[str, Any] | None:
    if process is None:
        return None
    try:
        if force or not hasattr(process, "terminate"):
            process.kill()
            method = "process_handle_kill"
        else:
            process.terminate()
            method = "process_handle_terminate"
        return {"method": method, "pid": getattr(process, "pid", None)}
    except Exception as exc:
        return {"method": "process_handle", "pid": getattr(process, "pid", None), "error": f"{type(exc).__name__}: {exc}"}


async def terminate_owned_process_tree(
    *,
    process: Any | None,
    identity: Mapping[str, Any] | None,
    force: bool,
    platform: str | None = None,
    verify_identity: bool = True,
) -> dict[str, Any]:
    """Terminate an owned process tree with stale-PID protection.

    This is the single process-tree cleanup contract used by timeout, kill, and
    monitor cleanup paths.  It refuses to target a PID when the durable identity
    no longer matches, preventing PID-reuse accidents.
    """

    pid = None
    if isinstance(identity, Mapping):
        pid = identity.get("pid")
    if pid is None and process is not None:
        pid = getattr(process, "pid", None)
    try:
        parsed_pid = int(pid)
    except Exception:
        parsed_pid = 0

    if parsed_pid <= 0:
        return {
            "cleanup_complete": False,
            "status": "no_pid",
            "error": "No process PID available for tree termination",
            "root_identity_verification": {"matched": False, "kill_allowed": False, "reason": "missing_pid"},
        }

    if not isinstance(identity, Mapping):
        identity = capture_process_identity(parsed_pid)

    identity_verification = verify_process_identity(identity) if verify_identity else {"matched": True, "kill_allowed": True, "reason": "not_required"}
    if verify_identity and not identity_verification.get("kill_allowed"):
        return {
            "cleanup_complete": False,
            "status": "identity_mismatch_refused",
            "error": "Refused to kill process because durable identity did not match current PID",
            "root_identity_verification": identity_verification,
            "residual_tree": collect_process_tree_status(identity),
        }

    before = collect_process_tree_status(identity) if isinstance(identity, Mapping) else {}
    signal_results: list[dict[str, Any]] = []

    if _is_windows(platform):
        signal_results.append(await _run_taskkill(parsed_pid, force=force))
        # taskkill may fail for permission/race reasons; direct psutil fallback is
        # still tree-scoped from the verified root.
        signal_results.append(_signal_psutil_tree(parsed_pid, force=force))
    else:
        signal_results.append(_signal_posix_group(parsed_pid, force=force))
        signal_results.append(_signal_psutil_tree(parsed_pid, force=force))
    process_handle_signal = _signal_process_handle(process, force=force)
    if process_handle_signal is not None:
        signal_results.append(process_handle_signal)

    if not force:
        await asyncio.sleep(_TERMINATE_GRACE_SECONDS)
    else:
        await asyncio.sleep(min(_FORCE_GRACE_SECONDS, 0.2))

    after = collect_process_tree_status(identity) if isinstance(identity, Mapping) else {}
    residual = after if after.get("available") else None
    residual_count = int(residual.get("process_count") or 0) if isinstance(residual, Mapping) else 0
    cleanup_complete = residual_count == 0
    return {
        "cleanup_complete": cleanup_complete,
        "status": "tree_terminated" if cleanup_complete else "tree_residual",
        "signal": "kill" if force else "terminate",
        "root_identity_verification": identity_verification,
        "before": before,
        "after": after,
        "residual_count": residual_count,
        "residual": residual,
        "signal_results": signal_results,
    }


def make_process_tree_identity(
    *,
    pid: Any,
    command_id: str,
    supervisor_token: str,
    owner_instance_id: str | None = None,
    ownership_token: str | None = None,
) -> dict[str, Any]:
    root_identity = capture_process_identity(
        pid,
        command_id=command_id,
        supervisor_token=supervisor_token,
        owner_instance_id=owner_instance_id,
    )
    root = compact_process_identity(root_identity) if root_identity is not None else {"pid": pid}
    if ownership_token:
        root["ownership_token"] = ownership_token
    return {
        "ownership_version": 1,
        "command_id": command_id,
        "supervisor_token": supervisor_token,
        "owner_instance_id": owner_instance_id,
        "root": root,
        "created_at": time.time(),
        "backend": "process_tree",
        "psutil_available": psutil_available(),
    }
