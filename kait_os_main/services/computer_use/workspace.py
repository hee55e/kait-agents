"""Task-scoped PAC CLI adapter; never creates a Windows input authority.

PAC owns guest lifecycle, GUI semantics and per-computer writer exclusion. This
adapter owns authenticated selection, bounded transport and managed delivery.
Killing a CLI does not prove cancellation of already accepted guest work.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Mapping
from uuid import UUID, uuid4

from .observation_projection import _content_segments

_PAC_ROOT = Path(
    os.environ.get("PAC_ROOT")
    or (Path(__file__).resolve().parents[3] / ".kait-runtime" / "computer-workspaces" / "pac")
)
_FILES_ROOT = Path(__file__).resolve().parents[3] / ".kait-runtime" / "computer-workspaces"
_OPERATIONS = frozenset({"status", "start", "resume", "observe", "act", "sequence", "get", "put", "suspend", "stop"})
_FIELDS = {
    "status": set(), "start": set(), "resume": set(), "observe": set(),
    "suspend": set(), "stop": set(),
    "act": {"command", "params", "timeout_seconds"},
    "sequence": {"workspace_steps", "capture"},
    "get": {"guest_path", "file_name"}, "put": {"guest_path", "file_name"},
}


def computer_id(context: Mapping[str, Any]) -> str:
    values = []
    for name in ("user_id", "ai_instance_id", "session_id"):
        value = context.get(name)
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("Authenticated user_id, ai_instance_id and session_id must be canonical UUID strings")
        values.append(value)
    return "kait-" + hashlib.sha256(":".join(values).encode()).hexdigest()[:24]


def _step(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {"command", "params", "timeout_seconds"}:
        raise ValueError("Workspace command has unknown fields")
    command = value.get("command")
    if not isinstance(command, str) or not command or len(command) > 120:
        raise ValueError("Workspace command must be a nonempty bounded PAC guest command")
    params = value.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("Workspace params must be an object")
    timeout = value.get("timeout_seconds", 30)
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError("Workspace command timeout must be 1..60 seconds")
    return {"command": command, "params": params, "timeout": timeout}


def _validate(payload: Mapping[str, Any]) -> str:
    operation = payload.get("operation")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise ValueError("Unknown workspace operation")
    if set(payload) - (_FIELDS[operation] | {"operation"}):
        raise ValueError("Unknown fields for this workspace operation")
    if len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()) > 65536:
        raise ValueError("Workspace request exceeds 64 KiB")
    if operation == "act":
        _step({key: payload[key] for key in _FIELDS[operation] if key in payload})
    if operation == "sequence":
        steps = payload.get("workspace_steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            raise ValueError("Workspace sequence needs 1..20 commands")
        if sum(_step(step)["timeout"] for step in steps) > 240:
            raise ValueError("Workspace sequence timeout total exceeds 240 seconds")
        if "capture" in payload and type(payload["capture"]) is not bool:
            raise ValueError("capture must be boolean")
    if operation in {"get", "put"}:
        guest, name = payload.get("guest_path"), payload.get("file_name")
        if (not isinstance(guest, str) or not guest or len(guest) > 4096 or "\x00" in guest
                or not PurePosixPath(guest).is_absolute() or ".." in PurePosixPath(guest).parts):
            raise ValueError("guest_path must be an absolute guest path without traversal")
        if (not isinstance(name, str) or not name or len(name) > 200 or name in {".", ".."}
                or any(c in name for c in '/\\:\x00') or name.endswith((".", " "))):
            raise ValueError("file_name must be one task-local filename")
    return operation


async def _bounded_read(stream: asyncio.StreamReader, maximum: int) -> bytes:
    chunks, size = [], 0
    while chunk := await stream.read(65536):
        size += len(chunk)
        if size > maximum:
            raise ValueError("PAC response exceeded transport budget; outcome unknown")
        chunks.append(chunk)
    return b"".join(chunks)


async def _close_child(process: asyncio.subprocess.Process, identity: Any) -> None:
    """Close only this spawned transport tree, never the container or KAIT."""
    import psutil

    try:
        children = identity.children(recursive=True) if identity is not None and identity.is_running() else []
    except psutil.NoSuchProcess:
        children = []
    for child in reversed(children):
        try:
            child.kill()  # psutil checks creation identity before a signal.
        except psutil.NoSuchProcess:
            pass
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await asyncio.wait_for(process.wait(), 5)


async def _run_cli(request: dict[str, Any], timeout: int = 90) -> dict[str, Any]:
    config_path = _PAC_ROOT / "config" / f"{request['computer_id']}.json"
    if config_path.exists():
        if config_path.resolve() != config_path.absolute():
            raise ValueError("Workspace configuration cannot be an alias")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get("computer_id") != request["computer_id"] or config.get("network_isolation") != "dedicated":
            raise ValueError("Workspace requires dedicated PAC network configuration; no silent migration")
    elif request["action"] != "provision":
        raise ValueError("Workspace not provisioned; explicitly start or resume")
    executable = _PAC_ROOT / ".venv" / ("Scripts/pac.exe" if os.name == "nt" else "bin/pac")
    if not executable.is_file():
        raise ValueError("Installed PAC CLI unavailable; no host fallback")
    process = await asyncio.create_subprocess_exec(
        str(executable), "--request", "-", cwd=str(_PAC_ROOT),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    import psutil

    identity = None
    tasks = []
    try:
        try:
            identity = psutil.Process(process.pid)
            identity.create_time()  # Capture this generation before PID reuse.
        except psutil.NoSuchProcess:
            pass  # Fast exit: asyncio still owns its process handle and pipes.
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None
        process.stdin.write(json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        await process.stdin.drain()
        process.stdin.close()
        tasks = [asyncio.create_task(_bounded_read(process.stdout, 24 * 1024 * 1024)),
                 asyncio.create_task(_bounded_read(process.stderr, 65536)),
                 asyncio.create_task(process.wait())]
        stdout, stderr, code = await asyncio.wait_for(asyncio.gather(*tasks), timeout)
        result = json.loads(stdout.decode("utf-8-sig"))
        if not isinstance(result, dict):
            raise ValueError("PAC returned a non-object response")
        if result.get("computer_id") not in (None, request["computer_id"]):
            raise ValueError("PAC response identity mismatch; no host fallback")
        if code or result.get("success") is False or result.get("error"):
            return {**result, "computer_id": request["computer_id"], "runtime": "isolated",
                    "success": False, "outcome": result.get("outcome", "not_confirmed")}
        if result.get("computer_id") != request["computer_id"] or result.get("runtime") != "isolated":
            raise ValueError("PAC response identity mismatch; no host fallback")
        return result
    except BaseException:
        await asyncio.shield(_close_child(process, identity))
        raise
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _local_file(cid: str, name: str, *, read: bool) -> Path:
    root = _FILES_ROOT / cid / "files"
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    if root.resolve() != root.absolute() or path.resolve() != path.absolute():
        raise ValueError("Task transfer path cannot be a symlink or alias")
    if read and (not path.is_file() or path.stat().st_size > 100 * 1024 * 1024):
        raise ValueError("put requires an existing task file of at most 100 MiB")
    if not read and path.exists():
        raise ValueError("get will not overwrite a task file")
    return path


def _capture_result(result: dict[str, Any], path: Path | None) -> list[dict[str, Any]]:
    data = result.pop("image_data", None)
    if path is not None:
        reported = result.pop("path", None)
        capture = result.get("capture")
        if isinstance(capture, dict):
            result.pop("capture")  # PAC's temporary path is not a public reference.
            reported = reported or capture.get("path")
        if reported is not None:
            if reported != str(path) or path.resolve() != path.absolute():
                raise ValueError("PAC capture path mismatch")
            if path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("PAC capture exceeds 16 MiB")
            data = base64.b64encode(path.read_bytes()).decode("ascii")
    if not data:
        return []
    raw = base64.b64decode(data, validate=True)
    if len(raw) > 16 * 1024 * 1024 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PAC capture must be a bounded PNG")
    # Only inline media is consumed here. A workspace has no native session
    # owner to reclaim a registered session-scoped observation asset.
    result["capture"] = {"mime_type": "image/png", "bytes": len(raw)}
    return _content_segments("image/png", data)


def _failed_workspace_result(
    base: Mapping[str, Any], result: dict[str, Any], *, operation: str,
) -> dict[str, Any]:
    """Expose the failure through the canonical tool error, keeping the receipt.

    A failed isolated request never authorizes host control or an automatic
    replay. In particular, a Docker connection error does not prove that PAC
    provisioned nothing before the failure.
    """
    reason = result.get("error") or result.get("message")
    if isinstance(reason, Mapping):
        reason = reason.get("message") or json.dumps(dict(reason), ensure_ascii=False)
    message = str(reason or "Isolated workspace operation failed.")[:1800]
    lower = message.lower()
    unavailable = "docker" in lower and any(marker in lower for marker in (
        "failed to connect", "cannot connect", "daemon is not running", "is the docker daemon running",
    ))
    hint = (
        "For this Windows PC use computer_use(action='start'), then list_apps and request_access. "
        "Native Windows control does not require Redis or Docker. "
        "Use workspace only for a separate Docker-backed isolated computer. No host action was substituted."
        if unavailable else "Inspect the workspace receipt before another request; no host fallback or automatic replay."
    )
    return {
        **base, "ok": False, "status": "error", "summary": message, "workspace": result,
        "error": {
            "code": "workspace_runtime_unavailable" if unavailable else "workspace_failed",
            "message": message, "hint": hint, "retryable": False,
            "details": {"operation": operation, "runtime": "isolated"},
        },
    }


async def execute_workspace(payload: Mapping[str, Any], *, context: Mapping[str, Any]) -> dict[str, Any]:
    cid, invoked, capture_path = None, False, None
    base = {"action": "workspace", "execution_surface": "kait_utcp", "audit_id": f"cuaudit_{uuid4().hex}"}
    try:
        cid = computer_id(context)  # Before filesystem creation or subprocess.
        operation = _validate(payload)
        if operation == "status" and not (_PAC_ROOT / "config" / f"{cid}.json").is_file():
            return {**base, "ok": True, "status": "not_created", "summary": "Task workspace is not provisioned.",
                    "workspace": {"computer_id": cid, "runtime": "isolated", "state": "not_created"}}
        request: dict[str, Any] = {"computer_id": cid, "action": operation}
        if operation in {"start", "resume"}:
            invoked = True
            provision = await _run_cli({"action": "provision", "computer_id": cid, "template": "team-main"})
            if provision.get("success") is False:
                return _failed_workspace_result(base, provision, operation=operation)
        if operation == "act":
            request.update(_step({key: payload[key] for key in _FIELDS[operation] if key in payload}))
        if operation == "sequence":
            request["steps"] = [_step(step) for step in payload["workspace_steps"]]
            request["capture"] = payload.get("capture", False)
        if operation == "observe" or (operation == "sequence" and request.get("capture")):
            capture_path = _PAC_ROOT / "runtime" / "computers" / cid / "captures" / f"{uuid4().hex}.png"
            if capture_path.parent.resolve() != capture_path.parent.absolute():
                raise ValueError("Capture directory cannot be an alias")
            request["path"] = str(capture_path)
            if operation == "observe":
                request["action"] = "screenshot"
        if operation in {"get", "put"}:
            local = str(_local_file(cid, payload["file_name"], read=operation == "put"))
            request.update(source=payload["guest_path"] if operation == "get" else local,
                           destination=local if operation == "get" else payload["guest_path"])
        invoked = True
        result = await _run_cli(request, timeout=300 if operation == "sequence" else 120)
        final_images: list[dict[str, Any]] = []
        step_images: list[dict[str, Any]] = []
        steps = result.get("results", [])
        failed = result.get("success") is False
        try:
            final_images = _capture_result(result, capture_path)
            for item in steps:
                if isinstance(item, dict) and "image_data" in item:
                    step_images.extend(_capture_result(item, None))
            if capture_path is not None and not final_images and not failed:
                raise ValueError("PAC returned no requested PNG capture")
        except Exception as error:
            # Accepted input receipt survives failed capture; never replay it.
            result["capture_error"] = str(error)[:1000]
            result["observation_state"] = "unavailable"
            if isinstance(steps, list):
                for item in steps:
                    if isinstance(item, dict):
                        item.pop("image_data", None)
        segments = {"output_segments": step_images + final_images} if step_images or final_images else {}
        if failed:
            return {**_failed_workspace_result(base, result, operation=operation), **segments}
        if operation == "observe" and not final_images:
            message = result["capture_error"]
            return {**base, "ok": False, "status": "error", "summary": message, "workspace": result,
                    "error": {"code": "workspace_failed", "message": message, "retryable": False}}
        return {**base, "ok": True, "status": "completed",
                "summary": "Isolated PAC operation returned; verify GUI effect from observation, not transport ACK.",
                "workspace": result, **segments}
    except asyncio.CancelledError:
        raise
    except (ValueError, OSError, TimeoutError, KeyError) as error:
        return {**base, "ok": False, "status": "error", "summary": "Workspace request failed; no host fallback or replay.",
                "workspace": {"computer_id": cid, "runtime": "isolated", "outcome": "unknown" if invoked else "not_dispatched"},
                "error": {"code": "workspace_failed", "message": str(error)[:1800], "retryable": False}}
    finally:
        if capture_path is not None and capture_path.is_file() and capture_path.resolve() == capture_path.absolute():
            try:
                capture_path.unlink()
            except OSError:
                pass  # Never replace a known dispatch receipt with cleanup failure.
