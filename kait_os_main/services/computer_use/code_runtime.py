"""Session-bound persistent JS desktop SDK; all desktop effects re-enter authority.

The integration supplies ``dispatch(payload, *, context)`` through the existing
shared Tool Gate, including request_access ASK. NEVER call run under the desktop
user lock: each nested authority execution takes that lock independently. This
module does not register a public tool, replace policy, or start a CU session.
"""
from __future__ import annotations

import asyncio
import copy
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Awaitable, Callable
from uuid import uuid4

from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.contracts.computer_use.actions import ACTION_TRAITS
from kait_os_main.contracts.computer_use.models import ComputerUseAction

Dispatch = Callable[..., Awaitable[dict[str, Any]]]
# Process-local metadata only: never add a deadline to public action arguments
# or serialize a local monotonic timestamp through owner RPC.
app_discovery_script_deadline: ContextVar[float | None] = ContextVar(
    "app_discovery_script_deadline", default=None,
)
_METHODS = {
    "observe": "observe", "screenshot": "observe", "screen": "screen", "clickScreen": "click_screen", "click": "click",
    "doubleClick": "double_click", "rightClick": "right_click", "type": "type",
    "key": "keypress", "hotkey": "hotkey", "scroll": "scroll", "drag": "drag",
    "move": "mouse_move", "moveRelative": "mouse_move_relative", "mouseDown": "mouse_down", "mouseUp": "mouse_up",
    "mouseHold": "mouse_hold", "keyDown": "key_down", "keyUp": "key_up",
    "hold": "hold_key", "release": "release_inputs", "wait": "wait",
    "apps": "list_apps", "windows": "list_windows", "use": "activate_window",
    "activate": "activate_window", "launch": "launch", "requestAccess": "request_access",
    "setValue": "set_value", "zoom": "zoom", "sequence": "sequence", "cursorPosition": "cursor_position",
}
_TARGET_ACTIONS = frozenset(_METHODS.values()) - {
    "list_apps", "list_windows", "request_access", "launch", "release_inputs", "screen", "click_screen",
}
_ACCESS_FIELDS = ("app_ref", "display_name", "category", "tier", "has_launch_args", "image_path")


class DesktopCodeError(RuntimeError):
    pass


class DesktopCodeRuntime:
    """One local authority generation/AI owns one Node transport + QuickJS heap."""

    def __init__(self, authority: Any, *, dispatch: Dispatch | None = None,
                 node_executable: str | None = None) -> None:
        self.authority = authority
        self.dispatch = dispatch
        self.node_executable = node_executable or shutil.which("node")
        self.process: subprocess.Popen | None = None
        self._job: Any = None
        self._lock = asyncio.Lock()
        self._closing_lock = asyncio.Lock()
        self._binding: tuple | None = None
        self._session: Any = None
        self._target: str | None = None
        self._target_handle: str | None = None
        self._screen_frame: str | None = None
        self._screen_frame_info: dict[str, Any] = {}
        self._window_handles: dict[str, tuple] = {}
        self._run_token: str | None = None
        self._closed = False
        self._active_task: asyncio.Task | None = None
        self._active_dispatch: Dispatch | None = None
        self._checkpoints: dict[tuple, dict[str, Any]] = {}
        self._last_payload: dict[str, Any] | None = None

    def _resolve_session(self, context: dict[str, Any]) -> tuple[Any, tuple]:
        identities = tuple(context.get(k) for k in ("user_id", "session_id", "ai_instance_id"))
        if any(not isinstance(x, str) or not x.strip() or len(x) > 256 for x in identities):
            raise DesktopCodeError("authenticated_user_session_ai_required")
        user, kait, ai = identities
        session = self.authority._sessions.get(user)
        if (session is None or session.kait_session_id != kait or not session.active
                or session.cancelled or session.ai_instance_id != ai):
            raise DesktopCodeError("local_session_owner_required")
        binding = (*identities, session.public_session_id, session.owner_generation, session.generation)
        return session, binding

    def _assert_binding(self, context: dict[str, Any]) -> None:
        session, binding = self._resolve_session(context)
        if session is not self._session or binding != self._binding or self._closed:
            raise DesktopCodeError("code_session_generation_changed")

    async def _start(self) -> None:
        if not self.node_executable:
            raise DesktopCodeError("node_runtime_unavailable")
        root = Path(__file__).resolve().parent
        if not (root / "js_runtime/node_modules/quickjs-emscripten/package.json").is_file():
            raise DesktopCodeError("desktop_js_dependencies_missing_run_npm_ci")
        # No environment-based Node code injection, preload, inspector or loader.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("NODE_")}
        flags = 0
        if sys.platform == "win32":
            from kait_os_main.services.tools.windows_job_object import (
                WindowsJobOwnership, windows_suspended_creation_flags,
            )
            self._job = WindowsJobOwnership.create()
            flags = windows_suspended_creation_flags(base_flags=subprocess.CREATE_NO_WINDOW)
        try:
            self.process = subprocess.Popen(
                [self.node_executable, "--max-old-space-size=160", str(root / "desktop_kernel.cjs")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=root, env=env, creationflags=flags,
            )
            if self._job is not None:
                await asyncio.to_thread(self._job.assign_and_resume, self.process)
            ready = await asyncio.wait_for(self._read(), 10)
            if ready.get("type") != "ready" or ready.get("protocol") != 1:
                raise DesktopCodeError("desktop_kernel_protocol_error")
        except BaseException:
            await self._stop_kernel()
            raise

    async def _read(self) -> dict[str, Any]:
        process = self.process
        if process is None or process.stdout is None:
            raise DesktopCodeError("desktop_kernel_closed")
        line = await asyncio.to_thread(process.stdout.readline, 1_048_577)
        if not line or len(line) > 1_048_576:
            raise DesktopCodeError("desktop_kernel_output_invalid")
        value = json.loads(line)
        if not isinstance(value, dict):
            raise DesktopCodeError("desktop_kernel_protocol_error")
        return value

    async def _write(self, payload: dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None or self.process.poll() is not None:
            raise DesktopCodeError("desktop_kernel_closed")
        data = json.dumps(payload, ensure_ascii=True).encode() + b"\n"
        if len(data) > 1_048_576:
            raise DesktopCodeError("desktop_kernel_input_limit")
        pipe = self.process.stdin
        def write() -> None:
            pipe.write(data)
            pipe.flush()
        # Never block the event loop on a busy/malicious child pipe.
        await asyncio.to_thread(write)

    async def _stop_kernel(self) -> None:
        # Revocation precedes awaits: an in-flight reader can no longer dispatch.
        self._run_token = None
        self._screen_frame = None
        self._screen_frame_info = {}
        async with self._closing_lock:
            process = self.process
            if self._job is not None:
                self._job.close()  # KILL_ON_JOB_CLOSE, exact owned child only.
                self._job = None
            if process is not None:
                if process.poll() is None:
                    process.kill()
                await asyncio.to_thread(process.wait, 5)
                for pipe in (process.stdin, process.stdout):
                    if pipe is not None:
                        pipe.close()
                # Retain the exact obligation if kill/wait/close raises.
                if self.process is process:
                    self.process = None

    async def close(self) -> bool:
        """Lifecycle hook: no authority calls or locks, safe inside CU cleanup."""
        self._closed = True
        await self._stop_kernel()
        return True

    async def reset(self) -> bool:
        """Revoke current execution, discard heap. An active run releases input."""
        self._run_token = None
        task = self._active_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), 10)
            except asyncio.CancelledError:
                # The run has finished its cancellation/finally cleanup.
                if not task.done():
                    raise
            except Exception:
                if not task.done():
                    raise DesktopCodeError("code_reset_cleanup_pending") from None
        await self._stop_kernel()
        self._target = None
        self._target_handle = None
        self._window_handles.clear()
        return True

    @staticmethod
    def _window_identity(window: Any) -> tuple | None:
        instance = getattr(window, "process_instance_id", None)
        window_instance = getattr(window, "window_instance_id", None)
        identity = getattr(window, "identity", None)
        if (not isinstance(instance, str) or not instance
                or not isinstance(window_instance, str) or not window_instance
                or identity is None or not identity.app_id):
            return None
        return (window.pid, window.window_id, instance, window_instance, identity.decision_key())

    def _window_handle(self, public: dict[str, Any]) -> dict[str, Any]:
        window = getattr(self._session, "windows", {}).get(public.get("window_ref"))
        key = self._window_identity(window) if window is not None else None
        if key is None:
            return public
        token = next((token for token, value in self._window_handles.items() if value == key), None)
        if token is None:
            if len(self._window_handles) >= 256:
                raise DesktopCodeError("window_handle_limit")
            token = "window_" + uuid4().hex
            self._window_handles[token] = key
        return {**public, "sdk_handle": token}

    def _resolve_window_handle(self, token: str) -> str:
        key = self._window_handles.get(token)
        if key is None:
            raise DesktopCodeError("unknown_window_handle")
        # Use only the currently admitted catalog. Never widen an app-filtered
        # listing or turn a missing selection into another discovery or action.
        candidates = [w for w in getattr(self._session, "windows", {}).values()
                      if (w.pid, w.window_id) == key[:2]]
        if len(candidates) != 1 or self._window_identity(candidates[0]) != key:
            raise DesktopCodeError("window_handle_stale_or_ambiguous")
        return candidates[0].window_ref

    async def _call(self, method: str, args: Any, *, context: dict[str, Any],
                    diagnostics: list, images: list, logs: list,
                    deadline: float | None) -> Any:
        self._assert_binding(context)
        if method == "console":
            if not isinstance(args, dict):
                raise DesktopCodeError("invalid_console")
            if len(logs) < 50:
                logs.append({"level": str(args.get("level", "log"))[:10], "text": str(args.get("text", ""))[:2000]})
            return None
        generic = method == "call"
        if generic:
            # ``desktop.call({action})`` must accept the same documented names as
            # the direct ``desktop.<method>()`` form: both the canonical action
            # names and their documented aliases ('screenshot', 'apps', 'use').
            # Validating the raw string rejected aliases while the direct call
            # worked; resolving only through _METHODS keys rejected canonical
            # names. Accept either, then validate the canonical result.
            raw_action = args.get("action") if isinstance(args, dict) else None
            if isinstance(raw_action, str) and raw_action in _METHODS.values():
                action = raw_action
            else:
                action = _METHODS.get(raw_action) if isinstance(raw_action, str) else None
        else:
            action = _METHODS.get(method)
        if action not in _METHODS.values() or not isinstance(args, dict):
            raise DesktopCodeError("unsupported_desktop_method")
        dispatcher = self._active_dispatch or self.dispatch
        if dispatcher is None:
            raise DesktopCodeError("shared_gate_dispatch_required")
        args = copy.deepcopy(args)
        if generic:
            args.pop("action", None)
        elif "action" in args:
            raise DesktopCodeError("reserved_desktop_argument")
        if action == "list_windows":
            app = args.pop("app", None)
            if app is not None:
                args["app_ref"] = app.get("app_ref") if isinstance(app, dict) else app
        if action in _TARGET_ACTIONS:
            window = args.pop("window", None)
            if window is not None:
                if isinstance(window, dict) and isinstance(window.get("sdk_handle"), str):
                    args["window_ref"] = self._resolve_window_handle(window["sdk_handle"])
                else:
                    args["window_ref"] = window.get("window_ref") if isinstance(window, dict) else window
        if action == "click_screen" and "frame_id" not in args:
            if not self._screen_frame:
                raise DesktopCodeError("desktop_screen_frame_required")
            args["frame_id"] = self._screen_frame
        if action == "click_screen" and args.get("coordinate_space") == "physical_screen_px":
            frame = self._screen_frame_info
            if frame.get("frame_id") != args.get("frame_id"):
                raise DesktopCodeError("desktop_screen_frame_required")
            if any(type(value) is not int for value in (args.get("x"), args.get("y"), frame.get("origin_x"), frame.get("origin_y"))):
                raise DesktopCodeError("desktop_screen_coordinate_invalid")
            args["x"] -= frame["origin_x"]
            args["y"] -= frame["origin_y"]
            args["coordinate_space"] = "image_pixel"
        if action == "launch" and "app_ref" not in args and "executable_path" not in args:
            raise DesktopCodeError("launch_requires_app_ref_or_executable_path")
        if action == "request_access":
            apps = args.get("apps")
            if not isinstance(apps, list):
                raise DesktopCodeError("access_apps_required")
            args["apps"] = [{k: app[k] for k in _ACCESS_FIELDS if k in app} for app in apps if isinstance(app, dict)]
            if args.get("reason") is None:
                args.pop("reason", None)
        # No model ref reconstruction. Current implicit authority is still
        # measured afresh by authority.execute before EVERY operation.
        if action in _TARGET_ACTIONS and "window_ref" not in args:
            if self._target_handle:
                args["window_ref"] = self._resolve_window_handle(self._target_handle)
            elif self._target:
                args["window_ref"] = self._target
        payload = {**args, "action": action}
        self._last_payload = copy.deepcopy(payload)
        if action == "list_apps":
            deadline_token = app_discovery_script_deadline.set(deadline)
            try:
                result = await dispatcher(payload, context=context)
            finally:
                app_discovery_script_deadline.reset(deadline_token)
        else:
            result = await dispatcher(payload, context=context)
        if not isinstance(result, dict):
            raise DesktopCodeError("desktop_dispatch_invalid")
        if len(diagnostics) < 100:
            diagnostic = {k: result[k] for k in ("action", "ok", "status", "audit_id", "error") if k in result}
            diagnostic.setdefault("action", action)
            error = result.get("error") or {}
            if (action == "launch" and not result.get("ok")
                    and isinstance(error, dict)
                    and isinstance(error.get("details"), dict)
                    and error["details"].get("cause") == "app_not_granted"
                    and isinstance(result.get("apps"), list)):
                # The native denial is the only producer of portable approval
                # proposals. Keep its exact access fields across the JS error
                # boundary; never refresh the catalog or continue after denial.
                diagnostic["apps"] = [
                    {k: app[k] for k in _ACCESS_FIELDS if k in app}
                    for app in result["apps"][:1] if isinstance(app, dict)
                ]
            for key in ("dispatch_state", "input_state", "effect_state", "observation_state"):
                if key in result:
                    diagnostic[key] = result[key]
            verification = result.get("verification", {})
            if isinstance(verification, dict):
                receipt = {k: verification[k] for k in (
                    "inserted_events", "foreground_verified", "release_complete",
                    "observation_failure", "restore_state", "activation_method") if k in verification}
                if receipt:
                    diagnostic["verification"] = receipt
            diagnostics.append(diagnostic)
        self._assert_binding(context)
        for segment in result.get("output_segments", []):
            if isinstance(segment, dict) and segment.get("type") == "image_url":
                # Latest four actual media segments, not text references.
                images.append(copy.deepcopy(segment))
                del images[:-4]
        target = result.get("target") or {}
        observation = result.get("observation") or {}
        current = target.get("window_ref") or observation.get("window_ref")
        if result.get("ok") and isinstance(current, str) and action not in {"list_apps", "list_windows"}:
            self._target = current
            self._target_handle = self._window_handle({"window_ref": current}).get("sdk_handle")
        # Retain the SDK selection on catalog refresh. Without a continuity
        # handle its old raw ref must fail natively, not default to a new window.
        if action == "screen" and result.get("ok"):
            self._screen_frame_info = copy.deepcopy(result.get("screen_frame") or {})
            self._screen_frame = self._screen_frame_info.get("frame_id")
        elif ACTION_TRAITS[ComputerUseAction(action)].mutating:
            self._screen_frame = None
            self._screen_frame_info = {}
        if not result.get("ok"):
            error = result.get("error") or {}
            if (action == "list_apps" and error.get("code") == "backend_error"
                    and (error.get("details") or {}).get("cause") == "app_discovery_timeout"):
                raise DesktopCodeError("app_discovery_timeout")
            raise DesktopCodeError(str(error.get("code", "desktop_action_failed")))
        if generic:
            return {k: v for k, v in result.items() if k not in {"output_segments", "driver", "session", "summary", "execution_surface"}}
        if action == "list_apps":
            return result.get("apps", [])
        if action == "list_windows":
            return [self._window_handle(row) for row in result.get("windows", [])]
        # Keep useful UIA/target data for JS, omit repeated media/frame aliases.
        return {k: v for k, v in result.items() if k not in {"output_segments", "driver", "session", "summary", "execution_surface"}}

    async def run(self, code: str, *, context: dict[str, Any], timeout_ms: int = 30_000,
                  dispatch: Dispatch | None = None) -> dict[str, Any]:
        if not isinstance(code, str) or not code.strip() or len(code.encode()) > 65_536:
            return self._result(False, error="invalid_code", reset=False)
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 100 <= timeout_ms <= 300_000:
            return self._result(False, error="invalid_timeout_ms", reset=False)
        context = dict(context)
        try:
            session, binding = self._resolve_session(context)
            attached = getattr(session, "code_runtime", None)
            if attached is not None and attached is not self and not getattr(attached, "_closed", False):
                raise DesktopCodeError("code_runtime_already_attached")
        except DesktopCodeError as exc:
            return self._result(False, error=str(exc), reset=False)
        # Separate kernel lock, NEVER the authority user lock. Bound queue wait.
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout_ms / 1000)
        except TimeoutError:
            return self._result(False, error="code_runtime_busy", reset=False)
        self._active_task = asyncio.current_task()
        self._active_dispatch = dispatch or self.dispatch
        code_hash = hashlib.sha256(code.encode()).hexdigest()
        checkpoint_key = (binding, code_hash)
        checkpoint = self._checkpoints.get(checkpoint_key)
        diagnostics: list = copy.deepcopy(checkpoint.get("actions", [])) if checkpoint else []
        images: list = []
        logs: list = []
        cleanup_receipt: dict[str, Any] = {"owner_cleanup": "not_required"}
        failure = None
        value = None
        reset = False
        stage = "kernel_start"
        pending_action = None
        timeout_diagnostic = None
        catalog_only = checkpoint is None
        try:
            if self._binding != binding:
                await self._stop_kernel()
                self._target = None
                self._target_handle = None
                self._window_handles.clear()
            self._session, self._binding = session, binding
            session.code_runtime = self
            self._closed = False
            self._assert_binding(context)
            async with asyncio.timeout(timeout_ms / 1000) as script_timer:
                if checkpoint is not None:
                    # Approval replay never reevaluates JS or any completed
                    # prefix. Only its exact undispatched operation may cross
                    # the gate once; remaining code must be a new submission.
                    if checkpoint["state"] == "pending":
                        checkpoint["state"] = "attempting"
                        pending_action = checkpoint["pending_action"].get("action")
                        pending_action = pending_action if pending_action in _METHODS.values() else None
                        stage = "host_dispatch" if pending_action else "kernel_execution"
                        await self._call("call", checkpoint["pending_action"], context=context,
                                         diagnostics=diagnostics, images=images, logs=logs,
                                         deadline=script_timer.when())
                        stage, pending_action = "kernel_execution", None
                        checkpoint["state"] = "completed"
                    failure = "code_partial_requires_remaining_commands"
                    reset = True
                elif _native_approval_replay(context):
                    failure = "code_approval_checkpoint_missing"
                    reset = True
                elif len(self._checkpoints) >= 32:
                    failure = "code_checkpoint_capacity_reached_end_session"
                    reset = True
                else:
                    if self.process is None:
                        await self._start()
                    stage = "kernel_execution"
                    token = uuid4().hex
                    self._run_token = token
                    await self._write({"type": "run", "run": token, "code": code, "timeout_ms": timeout_ms})
                    count = 0
                    while True:
                        message = await self._read()
                        self._assert_binding(context)
                        if self._run_token != token or message.get("run", token) != token:
                            raise DesktopCodeError("expired_code_execution")
                        if message.get("type") == "done":
                            if not message.get("ok"):
                                raise DesktopCodeError(str(message.get("error", "javascript_error")))
                            text = message.get("value_json")
                            value = json.loads(text) if isinstance(text, str) else None
                            break
                        if message.get("type") == "fatal":
                            raise DesktopCodeError(str(message.get("error", "desktop_kernel_failure"))[:1000])
                        if message.get("type") != "call" or count >= 1000:
                            raise DesktopCodeError("desktop_kernel_protocol_error")
                        count += 1
                        method, args = message.get("method"), message.get("args")
                        native_action = args.get("action") if method == "call" and isinstance(args, dict) else _METHODS.get(method)
                        # Fixed vocabulary only: no queries, code, paths, refs or
                        # application contents in timeout diagnostics.
                        pending_action = native_action if native_action in _METHODS.values() else None
                        stage = "host_dispatch" if pending_action else "kernel_execution"
                        # Track the prefix independently of the bounded receipt list.
                        # Only console and list_apps qualify; never infer safety from zero receipts.
                        if method != "console" and pending_action != "list_apps":
                            catalog_only = False
                        try:
                            reply = await self._call(method, args, context=context,
                                                     diagnostics=diagnostics, images=images, logs=logs,
                                                     deadline=script_timer.when())
                        except DesktopCodeError as exc:
                            # A rejected desktop operation poisons this execution,
                            # even if JS catches it; no continued effects after denial.
                            raise DesktopCodeError(str(exc)) from None
                        stage, pending_action = "kernel_execution", None
                        await self._write({"type": "reply", "run": token, "id": message["id"], "ok": True, "value": reply})
        except asyncio.CancelledError:
            reset = True
            await asyncio.shield(self._stop_kernel())
            raise
        except HITLInterrupt as exc:
            # Preserve the exact approval and stop all native input. The JS heap
            # is discarded, but a receipt checkpoint forbids prefix replay.
            reset = True
            if checkpoint is None:
                checkpoint = {"script_sha256": code_hash, "state": "pending",
                              "pending_action": copy.deepcopy(self._last_payload),
                              "actions": copy.deepcopy(diagnostics)}
                self._checkpoints[checkpoint_key] = checkpoint
            else:
                checkpoint["state"] = "pending"
            partial = {"script_sha256": code_hash, "completed_actions": len(diagnostics),
                       "pending_action": checkpoint["pending_action"],
                       "requires_remaining_code": True, "script_replay_safe": False}
            checkpoint["interrupt_progress"] = partial
            existing = exc.pending_output
            exc.pending_output = ({**existing, "computer_use_code": partial} if isinstance(existing, dict)
                                  else {"previous_pending_output": existing, "computer_use_code": partial})
            await asyncio.shield(self._stop_kernel())
            raise
        except Exception as exc:
            if checkpoint is not None and checkpoint.get("state") == "attempting":
                checkpoint["state"] = "outcome_unknown"
            reset = True
            failure = "code_timeout" if isinstance(exc, TimeoutError) else (str(exc)[:1000] if isinstance(exc, DesktopCodeError) else type(exc).__name__)
            if isinstance(exc, TimeoutError):
                timeout_diagnostic = {"stage": stage, "action": pending_action,
                                      "completed_actions": len(diagnostics)}
            await self._stop_kernel()
        finally:
            self._run_token = None
            # Every script scope releases owned keys/buttons, including successful
            # gameplay. Multi-step hold belongs inside a run, never across runs.
            try:
                if (self._session is session
                        and self.authority._sessions.get(session.user_id) is session
                        and (session.public_session_id, session.owner_generation, session.generation) == binding[-3:]
                        and session.active and not session.cancelled):
                    released = await asyncio.wait_for(self.authority.execute({"action": "release_inputs"}, context=context), 6)
                    cleanup_receipt = {k:released[k] for k in ("ok", "input_state", "error", "audit_id") if k in released}
                    if not released.get("ok"):
                        if checkpoint is not None:
                            checkpoint["state"] = "input_cleanup_pending"
                        failure = "code_input_cleanup_incomplete"
                        reset = True
                        await self._stop_kernel()
            except Exception:
                cleanup_receipt = {"ok": False, "cause": "code_input_cleanup_incomplete"}
                if checkpoint is not None:
                    checkpoint["state"] = "input_cleanup_pending"
                failure = "code_input_cleanup_incomplete"
                reset = True
                await self._stop_kernel()
            if checkpoint is not None and "interrupt_progress" in checkpoint:
                checkpoint["interrupt_progress"]["input_cleanup"] = cleanup_receipt
            self._active_task = None
            self._active_dispatch = None
            self._lock.release()
        result = self._result(failure is None, value=value, error=failure, reset=reset,
                              diagnostics=diagnostics, images=images, logs=logs)
        result["code_result"]["input_cleanup"] = cleanup_receipt
        if timeout_diagnostic is not None:
            result["code_result"]["timeout_diagnostic"] = timeout_diagnostic
        if (failure == "code_timeout" and timeout_diagnostic is not None
                and timeout_diagnostic["action"] == "list_apps" and catalog_only):
            result["error"]["hint"] = (
                "App discovery timed out without returning the pending catalog result. "
                "Do not replay this script. Check computer_use(action=status); if inactive, "
                "start a new session through the ordinary gate before trying discovery. "
                "When active, use a fresh computer_use(action=list_apps) call for just the lookup."
            )
        if failure and any(item.get("apps") for item in diagnostics):
            result["error"]["hint"] = (
                "The denied launch sent no launch input. Copy the exact access fields from "
                "code_result.actions' launch entry apps[0] into desktop.requestAccess in a NEW run. "
                "Do not refresh the catalog first or replay the stopped script; launch with the "
                "approved app_ref only if a new instance is intended."
            )
        if checkpoint is not None:
            checkpoint["actions"] = copy.deepcopy(diagnostics)
            result["code_result"]["partial_progress"] = {
                "script_sha256": code_hash, "completed_actions": len(diagnostics),
                "pending_action": checkpoint["pending_action"], "pending_state": checkpoint["state"],
                "requires_remaining_code": True, "script_replay_safe": False}
            result["summary"] = "The completed script prefix was NOT replayed. Inspect the pending-operation receipt and submit only remaining code."
        return result

    @staticmethod
    def _result(ok: bool, *, value: Any = None, error: str | None = None, reset: bool,
                diagnostics: list | None = None, images: list | None = None, logs: list | None = None) -> dict[str, Any]:
        result = {"ok": ok, "action": "run", "status": "dispatched" if ok else "error",
                  "execution_surface": "kait_utcp", "audit_id": f"cuaudit_{uuid4().hex}",
                  "summary": "Desktop code completed; inspect observations for application effect." if ok else "Desktop code stopped; never automatically replay effects.",
                  "code_result": {"value": value, "console": logs or [], "actions": diagnostics or [], "kernel_reset": reset}}
        if images:
            result["output_segments"] = images
        if error:
            result["error"] = {"code": "backend_error", "message": error, "retryable": False,
                               "details": {"cause": error, "input_replay_safe": False}}
        return result


def create_desktop_code_runtime(authority: Any, *, dispatch: Dispatch | None = None,
                                node_executable: str | None = None) -> DesktopCodeRuntime:
    """Integration factory. Caller owns routing to the exact local CU owner."""
    return DesktopCodeRuntime(authority, dispatch=dispatch, node_executable=node_executable)


def get_desktop_code_runtime(authority: Any, *, context: dict[str, Any],
                             dispatch: Dispatch | None = None,
                             node_executable: str | None = None) -> DesktopCodeRuntime:
    """Reuse the exact session-owned heap; no process starts until run is admitted.

    The public handler must first route to the native session owner and pass its
    authenticated context. Do not keep a process-global user-independent kernel.
    """
    probe = DesktopCodeRuntime(authority, dispatch=dispatch, node_executable=node_executable)
    session, _ = probe._resolve_session(context)
    runtime = getattr(session, "code_runtime", None)
    if isinstance(runtime, DesktopCodeRuntime) and runtime.authority is authority and not runtime._closed:
        return runtime
    session.code_runtime = probe
    return probe


# Public-handler integration. These entrypoints do not hold the native user lock.
# Existing signed owner RPC is the only cross-process routing mechanism.
_CODE_CONTEXT_FIELDS = (
    "user_id", "session_id", "ai_instance_id", "execution_id", "processor_id",
    "root_execution_id", "tool_call_id", "node_id", "continue_node_id",
)


def _wire_context(context: dict[str, Any]) -> dict[str, Any]:
    result = {k: context[k] for k in _CODE_CONTEXT_FIELDS if isinstance(context.get(k), str)}
    if isinstance(context.get("computer_use_config"), dict):
        result["computer_use_config"] = copy.deepcopy(context["computer_use_config"])
    tokens = _exact_approval_tokens(context)
    if tokens:
        result["approved_actions"] = tokens
    return result


def _exact_approval_tokens(context: dict[str, Any]) -> list[str]:
    from kait_os_main.core.common.run_cache_keys import RUN_CACHE_KEY, APPROVED_ACTIONS
    cache = context.get(RUN_CACHE_KEY)
    values = [context.get("approved_actions", [])]
    if isinstance(cache, dict):
        values.append(cache.get(APPROVED_ACTIONS, []))
    return list(dict.fromkeys(token for items in values if isinstance(items, (list, tuple, set, frozenset))
                             for token in items if isinstance(token, str) and len(token) <= 131072))[:128]


def _native_approval_replay(context: dict[str, Any]) -> bool:
    for token in _exact_approval_tokens(context):
        if not token.startswith("computer_use:"):
            continue
        try:
            payload = json.loads(token.partition(":")[2])
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("action") not in {"run", "reset", "start"}:
            return True
    return False


def _restore_hitl(result: dict[str, Any]) -> dict[str, Any]:
    info = result.get("_computer_use_code_hitl")
    if isinstance(info, dict):
        raise HITLInterrupt(**{k: info[k] for k in (
            "tool_name", "skeleton_args", "reason", "risk_level", "resume_token",
            "node_id", "continue_node_id", "pending_output") if k in info})
    return result


def _hitl_wire(exc: HITLInterrupt) -> dict[str, Any]:
    info = {k: getattr(exc, k) for k in (
        "tool_name", "skeleton_args", "reason", "risk_level", "resume_token",
        "node_id", "continue_node_id", "pending_output")}
    # The existing signed RPC carries the exact approval DTO, never a Python
    # exception/pickle, DB handle or broad approval flag. Unserializable payload
    # fails closed rather than converting an approval into script success.
    if len(json.dumps(info).encode()) > 1_000_000:
        raise DesktopCodeError("code_hitl_payload_limit")
    return {"_computer_use_code_hitl": info}


def _owner_dispatch(context: dict[str, Any]):
    from kait_os_main.tools.handlers.computer_use.windows_native.code_dispatch import build_dispatch_action
    async def dispatch(payload: dict[str, Any]) -> dict[str, Any]:
        # Signed owner RPC intentionally excludes live request DB/UoW handles.
        # Rehydrate fresh authority at the owner for EACH nested gate operation.
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context
        async with AsyncSessionLocal() as db:
            ambient = get_tool_execution_context()
            set_tool_execution_context({})
            try:
                result = await build_dispatch_action({**context, "db": db})(payload)
                try:
                    await db.commit()
                except Exception:
                    # A storage failure after native dispatch is NOT a reason
                    # to erase its receipt or replay the operation.
                    return {**result, "ok": False, "status": "outcome_unknown",
                            "error": {"code": "outcome_unknown", "retryable": False,
                                      "message": "Native dispatch returned but its gate transaction could not be committed; do not replay.",
                                      "details": {"cause": "code_gate_commit_failed", "input_replay_safe": False}}}
                return result
            finally:
                set_tool_execution_context(ambient)
    return dispatch


async def execute_authority_code_action(authority: Any, payload: dict[str, Any], *,
                                         context: dict[str, Any], dispatch_action=None) -> dict[str, Any]:
    """Owner RPC entry before the native user lock; never a second authority."""
    from kait_os_main.contracts.computer_use.validation import validate_request
    from kait_os_main.contracts.computer_use.errors import ComputerUseContractError, ComputerUsePolicyError
    from kait_os_main.services.computer_use.authority_results import error_envelope
    try:
        request = validate_request(payload.get("action"), {k:v for k,v in payload.items() if k != "action"})
        try:
            authority._policy_snapshot(request, context)
        except ComputerUsePolicyError as refused:
            if (refused.error.details or {}).get("cause") == "connector_disabled":
                raise await authority._end_session_disabled_by_snapshot(refused, context) from None
            raise
        user, kait = authority._context_identity(context)
    except (ComputerUseContractError, ComputerUsePolicyError) as exc:
        return error_envelope(action=str(payload.get("action", "run")), error=exc.error)
    session = authority._sessions.get(user)
    if session is None or session.kait_session_id != kait:
        if context.get("_computer_use_owner_forwarded"):
            return DesktopCodeRuntime._result(False, error="code_owner_generation_unavailable", reset=False)
        result = await authority._dispatch_nonlocal(payload=payload, request=request,
            user_id=user, kait_session_id=kait, context=_wire_context(context))
        return _restore_hitl(result)
    if session.ai_instance_id != context.get("ai_instance_id") or not session.active or session.cancelled:
        return DesktopCodeRuntime._result(False, error="local_session_owner_required", reset=False)
    admitted = await authority._admit_local_session(session)
    if not admitted:
        return DesktopCodeRuntime._result(False, error="code_owner_generation_unavailable", reset=False)
    callback = dispatch_action or _owner_dispatch(_wire_context(context))
    async def gated(payload, *, context):
        return await callback(payload)
    runtime = get_desktop_code_runtime(authority, context=context, dispatch=gated)
    # The per-operation dispatcher is captured only after the JS runtime lock.
    try:
        if payload["action"] == "reset":
            await runtime.reset()
            result = runtime._result(True, reset=True)
            return {**result, "action": "reset", "summary": "Desktop JavaScript heap reset; no app was restarted."}
        return await runtime.run(request.code, context=context,
                                 timeout_ms=request.timeout_ms or 30_000, dispatch=gated)
    except HITLInterrupt as exc:
        if context.get("_computer_use_owner_forwarded"):
            return _hitl_wire(exc)
        raise


async def _entry_context(context: dict[str, Any]) -> dict[str, Any]:
    from dataclasses import asdict
    from kait_os_main.services.system.config_provider import load_computer_use_config
    result = dict(context)
    from kait_os_main.tools.tool_context import get_tool_execution_context
    ambient = get_tool_execution_context()
    tokens = list(dict.fromkeys(_exact_approval_tokens(dict(ambient or {})) + _exact_approval_tokens(result)))
    if tokens:
        result["approved_actions"] = tokens
    # Same authoritative loader and policy snapshot as native handler calls.
    config = await load_computer_use_config(result, require_usable_user_store=True)
    result["computer_use_config"] = asdict(config)
    return result


async def run(code: str, *, context: dict[str, Any], dispatch_action,
              timeout_ms: int | None = None, authority=None) -> dict[str, Any]:
    """Public run entry: ordinary-gated bootstrap, exact native-owner routing."""
    if authority is None:
        from kait_os_main.tools.handlers.computer_use.windows_native.manager import _get_authority
        authority = _get_authority()
    context = await _entry_context(context)
    user, kait = authority._context_identity(context)
    session = authority._sessions.get(user)
    if session is None or session.kait_session_id != kait or not session.active or session.cancelled:
        # An authoritative absent/verified-ended record permits a single gated
        # start. Unknown/active records are routed, never replaced or stolen.
        from kait_os_main.services.runtime import computer_use_owner_runtime as owners
        record, complete = await owners.await_owner_step(
            authority._owner_registry.lookup_with_durable_proof(user,kait),
            timeout=owners.stop_redis_step_seconds(), label="code bootstrap owner lookup")
        if complete and (record is None or (record.state == "ended" and record.cleanup_complete is True)):
            if _native_approval_replay(context):
                return DesktopCodeRuntime._result(False, error="code_approval_checkpoint_missing", reset=True)
            started = await dispatch_action({"action":"start"})
            if not isinstance(started, dict) or not started.get("ok"):
                return {**(started if isinstance(started,dict) else {}), "ok":False, "action":"run"}
    return await execute_authority_code_action(authority,
        {"action":"run", "code":code, "timeout_ms":timeout_ms or 30_000},
        context=context, dispatch_action=dispatch_action)


async def reset(*, context: dict[str, Any], authority=None) -> dict[str, Any]:
    """Reset never bootstraps a new native session."""
    if authority is None:
        from kait_os_main.tools.handlers.computer_use.windows_native.manager import _get_authority
        authority = _get_authority()
    context = await _entry_context(context)
    return await execute_authority_code_action(authority, {"action":"reset"}, context=context)
