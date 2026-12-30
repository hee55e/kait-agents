from __future__ import annotations

import asyncio
import sys
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.shell_result_semantics import SHELL_FINAL_STATUS_SET
from kait_os_main.services.tools.shell_process_tree import terminate_owned_process_tree

_DEPRECATED_INPUT_ALIASES: dict[str, str] = {
    "Action": "action",
    "CommandLine": "command",
    "CommandId": "command_id",
    "ProcessID": "command_id",
    "process_id": "command_id",
    "WaitDurationSeconds": "wait_ms",
    "wait_duration_seconds": "wait_ms",
    "WaitMsBeforeAsync": "wait_ms_before_async",
    "Cwd": "cwd",
    "working_directory": "cwd",
    "Background": "background",
    "TimeoutSeconds": "timeout",
    "Env": "env",
    "Profile": "profile",
    "Encoding": "encoding",
    "Input": "input",
    "Terminate": "terminate",
    "WaitMs": "wait_ms",
    "OutputCharacterCount": "output_character_count",
    "Cursor": "cursor",
    "Limit": "limit",
    "Wait": "wait",
    "AddNewline": "add_newline",
}


class CommandRunnerActionsMixin:
    """Action handlers for status/logs/kill commands."""

    async def _wait_process_with_budget(self, *, pid: str, proc: Any | None, wait_ms: int) -> None:
        """Block at most wait_ms once for process/monitor settlement."""
        if wait_ms <= 0:
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + (wait_ms / 1000)
        proc_wait_completed = False

        if proc is not None:
            remaining_for_proc = deadline - loop.time()
            if remaining_for_proc > 0:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=remaining_for_proc)
                    proc_wait_completed = True
                except TimeoutError:
                    pass

        remaining_for_monitor = deadline - loop.time()
        if remaining_for_monitor <= 0:
            return

        if proc_wait_completed:
            await self._await_monitor_completion(pid, timeout_seconds=remaining_for_monitor)
            return

        if self._is_command_running(pid):
            return

        await self._await_monitor_completion(pid, timeout_seconds=remaining_for_monitor)

    @staticmethod
    def _deprecated_alias_error(args: dict[str, Any]) -> str | None:
        for alias, canonical in _DEPRECATED_INPUT_ALIASES.items():
            if alias in args and args.get(alias) is not None:
                return f"Deprecated parameter '{alias}' is not supported. Use '{canonical}' only."
        return None

    def _runtime_payload_for_snapshot(self, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(snapshot, dict):
            return None
        return self._snapshot_runtime_payload(snapshot)

    async def _resolve_command_access(self, pid: str) -> tuple[dict[str, Any] | None, bool]:
        """Resolve durable ownership first, then the user-scoped memory fallback."""
        ledger_snapshot: dict[str, Any] | None = None
        if self._should_attempt_ledger(pid):
            ledger_snapshot = await self._get_ledger_snapshot(pid)
        if ledger_snapshot is not None:
            return ledger_snapshot, True
        return None, self._local_command_access_allowed(pid)

    @staticmethod
    def _suppress_status_output_fields(payload: dict[str, Any]) -> None:
        """Keep shell.status metadata-only unless output was explicitly requested."""
        for key in (
            "stdout",
            "stderr",
            "stdout_tail",
            "stderr_tail",
            "stdout_truncated",
            "stderr_truncated",
            "final_output",
            "output_type",
            "image_detected",
            "image_media_type",
            "image_source",
            "terminal_image",
        ):
            payload.pop(key, None)

    async def _command_status(self, args: dict[str, Any], shell_config: Any) -> dict[str, Any]:
        """Check status of a background command."""
        _ = shell_config
        self._cleanup_stale_commands()

        pid, pid_error = self._extract_command_id(args)
        if pid_error:
            return self._status_error(None, pid_error)

        wait_enabled, wait_enabled_error = self._parse_bool_arg(
            self._get_arg(args, "wait", default=False),
            field="wait",
            default=False,
        )
        if wait_enabled_error:
            return self._status_error(pid, wait_enabled_error)
        wait_ms_raw = self._get_arg(args, "wait_ms")
        default_wait_ms = min(60_000, self._MAX_WAIT_MS) if wait_enabled else 0

        wait_ms, wait_ms_error = self._parse_int_arg(
            wait_ms_raw if wait_ms_raw is not None else default_wait_ms,
            field="wait_ms",
            minimum=0,
            maximum=self._MAX_WAIT_MS,
            default=default_wait_ms,
        )
        if wait_ms_error:
            return self._status_error(pid, wait_ms_error)

        output_character_count_raw = self._get_arg(args, "output_character_count")
        output_character_count: int | None = None
        if output_character_count_raw is not None:
            output_character_count, output_character_count_error = self._parse_int_arg(
                output_character_count_raw,
                field="output_character_count",
                minimum=1,
                maximum=200000,
                default=0,
            )
            if output_character_count_error:
                return self._status_error(pid, output_character_count_error)

        cursor_raw = self._get_arg(args, "cursor")
        cursor: int | None = None
        if cursor_raw is not None:
            cursor, cursor_error = self._parse_int_arg(cursor_raw, field="cursor", minimum=0, default=0)
            if cursor_error:
                return self._status_error(pid, cursor_error)

        limit_raw = self._get_arg(args, "limit")
        limit = self._DEFAULT_LOG_LIMIT
        if limit_raw is not None:
            limit, limit_error = self._parse_int_arg(
                limit_raw,
                field="limit",
                minimum=1,
                maximum=self._MAX_LOG_LIMIT,
                default=self._DEFAULT_LOG_LIMIT,
            )
            if limit_error:
                return self._status_error(pid, limit_error)

        ledger_snapshot: dict[str, Any] | None = None
        logs_cursor = cursor
        wait_deadline: float | None = None
        wait_consumed_by_process = False
        if wait_enabled and wait_ms > 0:
            wait_deadline = asyncio.get_running_loop().time() + (wait_ms / 1000)

        def remaining_wait_ms() -> int:
            if wait_deadline is None:
                return 0
            remaining_seconds = wait_deadline - asyncio.get_running_loop().time()
            return max(0, int(remaining_seconds * 1000))

        ledger_snapshot, local_access_allowed = await self._resolve_command_access(pid)
        if ledger_snapshot is not None:
            if self._is_command_running(pid):
                await self._renew_ledger_lease(pid)
                ledger_snapshot = await self._get_ledger_snapshot(pid) or ledger_snapshot
            if logs_cursor is None and wait_enabled and wait_ms > 0:
                logs_cursor = int(ledger_snapshot.get("seq_next") or 0)
            if wait_enabled and wait_ms > 0 and not self._is_command_running(pid):
                monitor_wait_ms = remaining_wait_ms()
                if monitor_wait_ms > 0:
                    await self._await_monitor_completion(pid, timeout_seconds=monitor_wait_ms / 1000)
                ledger_snapshot = await self._get_ledger_snapshot(pid) or ledger_snapshot
            if wait_enabled and wait_ms > 0 and self._is_command_running(pid):
                process_wait_ms = remaining_wait_ms()
                if process_wait_ms > 0:
                    wait_consumed_by_process = True
                    await self._wait_process_with_budget(
                        pid=pid,
                        proc=self._bg_processes.get(pid),
                        wait_ms=process_wait_ms,
                    )
                if self._is_command_running(pid):
                    await self._renew_ledger_lease(pid)
                ledger_snapshot = await self._get_ledger_snapshot(pid) or ledger_snapshot
            status_payload = self._build_status_response_from_snapshot(ledger_snapshot)
            if logs_cursor is not None and status_payload.get("status") != "not_found":
                logs_payload = await self._read_ledger_logs(pid, cursor=logs_cursor, limit=limit)
                if (
                    wait_enabled
                    and wait_ms > 0
                    and not wait_consumed_by_process
                    and logs_payload
                    and not logs_payload["logs"]
                    and self._is_command_running(pid)
                ):
                    log_wait_ms = remaining_wait_ms()
                    if log_wait_ms > 0:
                        await self._wait_for_log_update(pid, logs_cursor, log_wait_ms)
                    if self._is_command_running(pid):
                        await self._renew_ledger_lease(pid)
                    logs_payload = await self._read_ledger_logs(pid, cursor=logs_cursor, limit=limit) or logs_payload
                if logs_payload is not None:
                    status_payload["logs"] = logs_payload["logs"]
                    status_payload["cursor_next"] = logs_payload["cursor_next"]
                    status_payload["truncated"] = logs_payload["truncated"]
                    status_payload["logs_meta"] = logs_payload["logs_meta"]
            status_payload["background_polling"] = True
            status_payload["model_visible_append"] = False
            if output_character_count is None:
                self._suppress_status_output_fields(status_payload)
            if output_character_count is not None and status_payload.get("success"):
                self._apply_output_character_limit(status_payload, output_character_count)
            return self._omit_none_fields(status_payload)

        if not local_access_allowed:
            return self._status_not_found(pid)

        if logs_cursor is None and wait_enabled and wait_ms > 0:
            log_state = self._bg_logs.get(pid, {})
            logs_cursor = int(log_state.get("seq_next", 0))

        if wait_enabled and wait_ms > 0 and self._is_command_running(pid):
            await self._wait_process_with_budget(pid=pid, proc=self._bg_processes.get(pid), wait_ms=wait_ms)

        self._cleanup_stale_commands()
        if not self._command_exists(pid):
            return self._status_not_found(pid)
        status_payload = self._build_status_response(pid)
        if status_payload.get("success") and logs_cursor is not None:
            logs, cursor_next, truncated, logs_meta = self._read_command_logs(pid, logs_cursor, limit)
            status_payload["logs"] = logs
            status_payload["cursor_next"] = cursor_next
            status_payload["truncated"] = truncated
            status_payload["logs_meta"] = logs_meta
        status_payload["background_polling"] = True
        status_payload["model_visible_append"] = False
        if output_character_count is None:
            self._suppress_status_output_fields(status_payload)
        if output_character_count is not None and status_payload.get("success"):
            self._apply_output_character_limit(status_payload, output_character_count)
        return self._omit_none_fields(status_payload)

    async def _command_logs(self, args: dict[str, Any], shell_config: Any) -> dict[str, Any]:
        """Incremental log retrieval for background command."""
        _ = shell_config
        self._cleanup_stale_commands()

        pid, pid_error = self._extract_command_id(args)
        if pid_error:
            return self._logs_error(None, 0, pid_error)

        cursor_raw = self._get_arg(args, "cursor")
        cursor: int | None = None
        if cursor_raw is not None:
            cursor, cursor_error = self._parse_int_arg(cursor_raw, field="cursor", minimum=0, default=0)
            if cursor_error:
                return self._logs_error(pid, 0, cursor_error)

        limit_raw = self._get_arg(args, "limit", default=self._DEFAULT_LOG_LIMIT)
        limit, limit_error = self._parse_int_arg(
            limit_raw,
            field="limit",
            minimum=1,
            maximum=self._MAX_LOG_LIMIT,
            default=self._DEFAULT_LOG_LIMIT,
        )
        if limit_error:
            return self._logs_error(pid, cursor or 0, limit_error)

        wait_enabled, wait_enabled_error = self._parse_bool_arg(
            self._get_arg(args, "wait", default=False),
            field="wait",
            default=False,
        )
        if wait_enabled_error:
            return self._logs_error(pid, cursor or 0, wait_enabled_error)

        wait_ms_raw = self._get_arg(args, "wait_ms")
        default_wait_ms = min(60_000, self._MAX_WAIT_MS) if wait_enabled else 0
        wait_ms, wait_ms_error = self._parse_int_arg(
            wait_ms_raw if wait_ms_raw is not None else default_wait_ms,
            field="wait_ms",
            minimum=0,
            maximum=self._MAX_WAIT_MS,
            default=default_wait_ms,
        )
        if wait_ms_error:
            return self._logs_error(pid, cursor or 0, wait_ms_error)

        snapshot, local_access_allowed = await self._resolve_command_access(pid)
        if snapshot is not None:
            requested_cursor = cursor
            if requested_cursor is None and wait_ms > 0 and self._is_command_running(pid):
                requested_cursor = int(snapshot.get("seq_next") or 0)
            logs_payload = await self._read_ledger_logs(pid, cursor=requested_cursor, limit=limit)
            if wait_ms > 0 and logs_payload is not None and not logs_payload["logs"] and self._is_command_running(pid):
                assert requested_cursor is not None
                await self._wait_for_log_update(pid, requested_cursor, wait_ms)
                if self._is_command_running(pid):
                    await self._renew_ledger_lease(pid)
                snapshot = await self._get_ledger_snapshot(pid) or snapshot
                logs_payload = await self._read_ledger_logs(pid, cursor=requested_cursor, limit=limit) or logs_payload
            status_payload = self._build_status_response_from_snapshot(snapshot)
            runtime_payload = self._runtime_payload_for_snapshot(snapshot)
            return self._logs_payload(
                command_id=pid,
                status=status_payload["status"],
                cursor_next=(logs_payload or {}).get("cursor_next", int(requested_cursor or 0)),
                logs=(logs_payload or {}).get("logs", []),
                truncated=(logs_payload or {}).get("truncated", False),
                logs_meta=(logs_payload or {}).get("logs_meta"),
                exit_code=status_payload.get("exit_code"),
                error=status_payload.get("error"),
                tool_error=status_payload.get("tool_error"),
                process_error=status_payload.get("process_error"),
                success=status_payload.get("success", False),
                command_success=status_payload.get("command_success"),
                runtime_payload=runtime_payload,
            )

        if not local_access_allowed:
            return self._logs_not_found(pid, cursor if cursor is not None else 0)

        if cursor is None and wait_ms > 0 and self._is_command_running(pid):
            log_state = self._bg_logs.get(pid, {})
            cursor = int(log_state.get("seq_next", 0))

        logs, cursor_next, truncated, logs_meta = self._read_command_logs(pid, cursor, limit)
        if wait_ms > 0 and not logs and self._is_command_running(pid):
            assert cursor is not None
            await self._wait_for_log_update(pid, cursor, wait_ms)
            logs, cursor_next, truncated, logs_meta = self._read_command_logs(pid, cursor, limit)

        status = self._command_state(pid)
        if status == "not_found":
            return self._logs_not_found(
                pid,
                cursor_next,
                logs=logs,
                truncated=truncated,
                logs_meta=logs_meta,
            )
        raw_exit_code = self._get_exit_code(pid)
        exit_code = self._public_exit_code_for_status(status, raw_exit_code)
        terminated_by_user = bool((self._bg_meta.get(pid) or {}).get("terminated_by_user"))
        process_error = self._process_error_for_logs(
            status=status,
            exit_code=exit_code,
            logs=logs,
            terminated_by_user=terminated_by_user,
        )

        return self._logs_payload(
            command_id=pid,
            status=status,
            cursor_next=cursor_next,
            logs=logs,
            truncated=truncated,
            logs_meta=logs_meta,
            exit_code=exit_code,
            error=None,
            process_error=process_error,
            success=True,
            command_success=self._resolve_command_success(
                status=status,
                exit_code=exit_code,
                terminated_by_user=terminated_by_user,
            ),
        )

    async def _command_input(self, args: dict[str, Any], shell_config: Any) -> dict[str, Any]:
        """Send stdin input to a background command or terminate it."""
        _ = shell_config
        self._cleanup_stale_commands()

        pid, pid_error = self._extract_command_id(args)
        if pid_error:
            return {"command_id": None, "status": "error", "error": pid_error, "success": False}

        terminate, terminate_error = self._parse_bool_arg(
            self._get_arg(args, "terminate", default=False),
            field="terminate",
            default=False,
        )
        if terminate_error:
            return {"command_id": pid, "status": "error", "error": terminate_error, "success": False}
        input_raw = self._get_arg(args, "input")
        add_newline, add_newline_error = self._parse_bool_arg(
            self._get_arg(args, "add_newline", default=False),
            field="add_newline",
            default=False,
        )
        if add_newline_error:
            return {"command_id": pid, "status": "error", "error": add_newline_error, "success": False}

        wait_ms_raw = self._get_arg(args, "wait_ms", default=0)
        wait_ms, wait_ms_error = self._parse_int_arg(
            wait_ms_raw,
            field="wait_ms",
            minimum=0,
            maximum=self._MAX_WAIT_MS,
            default=0,
        )
        if wait_ms_error:
            return {"command_id": pid, "status": "error", "error": wait_ms_error, "success": False}

        access_snapshot, local_access_allowed = await self._resolve_command_access(pid)
        if access_snapshot is None and not local_access_allowed:
            return {
                "command_id": pid,
                "status": "not_found",
                "error": "Command not found",
                "success": False,
                "durability_mode": "memory_compat",
            }

        if terminate:
            request_payload = {"wait_ms": wait_ms, "source_action": "input"}
            request_snapshot = await self._append_ledger_control_request(
                pid,
                event_type="terminate_requested",
                payload=request_payload,
            )
            killed = await self._kill_command(
                {"command_id": pid, "wait_ms": wait_ms},
                shell_config,
                request_already_audited=request_snapshot is not None,
                request_event_type="terminate_requested",
                request_payload=request_payload,
                applied_event_type="terminate_applied",
            )
            if wait_ms > 0 and killed.get("success"):
                waited = await self._command_status(
                    {"command_id": pid, "wait": True, "wait_ms": wait_ms},
                    shell_config,
                )
                waited["command_id"] = pid
                if killed.get("message"):
                    waited["message"] = killed["message"]
                self._annotate_user_terminated_result(waited)
                waited["success"] = True
                waited["error"] = None
                return waited
            return killed

        if input_raw is None:
            return {
                "command_id": pid,
                "status": "error",
                "error": "stdin_text, input, or terminate is required",
                "success": False,
            }
        if not isinstance(input_raw, str):
            return {
                "command_id": pid,
                "status": "error",
                "error": "Invalid input: must be a string",
                "success": False,
            }

        payload = input_raw
        if add_newline:
            payload += "\n"
        stdin_unavailable_hint = (
            "Call status/logs for the command_id before retrying stdin. "
            "Use shell(action='run', command=..., background=true) for background stdin. "
            "script_text/stdin_text are one-shot inputs; use terminal for interactive PTY sessions."
        )

        stdin_contract = access_snapshot if isinstance(access_snapshot, dict) else {}
        local_meta = self._bg_meta.get(pid) or {}
        local_out = self._bg_outputs.get(pid) or {}
        input_supported = stdin_contract.get("input_supported")
        if input_supported is None:
            input_supported = local_meta.get("input_supported", local_out.get("input_supported"))
        stdin_mode_value = stdin_contract.get("stdin_mode")
        if stdin_mode_value is None:
            stdin_mode_value = local_meta.get("stdin_mode", local_out.get("stdin_mode"))
        stdin_mode = str(stdin_mode_value or "").strip()
        stdin_not_supported = input_supported is False or bool(stdin_mode and stdin_mode != "interactive_pipe")
        if stdin_not_supported:
            if isinstance(access_snapshot, dict):
                unsupported_payload = self._build_status_response_from_snapshot(access_snapshot)
            else:
                unsupported_payload = self._build_status_response(pid)
            mode_label = stdin_mode or "non_interactive"
            unsupported_payload.update(
                {
                    "error": f"Command stdin is not supported for stdin_mode={mode_label}",
                    "error_code": "stdin_not_supported",
                    "hint": (
                        "action=input is available only for a running direct command started with interactive_pipe stdin. "
                        "Background script_text or a command launched with initial stdin closes stdin after launch; "
                        "use terminal for interactive PTY sessions."
                    ),
                    "input_supported": False,
                    "stdin_mode": mode_label,
                    "success": False,
                    "ok": False,
                }
            )
            unsupported_payload.pop("pending", None)
            return self._omit_none_fields(unsupported_payload)

        proc = self._bg_processes.get(pid)
        durable_owner = str(stdin_contract.get("owner_instance_id") or "").strip()
        local_owner = proc is not None and proc.returncode is None
        ledger_routing = isinstance(access_snapshot, dict) and bool(durable_owner)

        if ledger_routing:
            snapshot_status = str(stdin_contract.get("status") or "").strip().lower()
            if snapshot_status in SHELL_FINAL_STATUS_SET:
                snapshot_payload = self._build_status_response_from_snapshot(stdin_contract)
                snapshot_payload.update(
                    {
                        "error": "Command is not running",
                        "error_code": "stdin_not_running",
                        "hint": stdin_unavailable_hint,
                        "success": False,
                    }
                )
                return snapshot_payload

            request_id = str(uuid4())
            request_payload = {
                "request_id": request_id,
                "target_owner_instance_id": durable_owner,
                "input": input_raw,
                "add_newline": add_newline,
                "wait_ms": wait_ms,
            }
            request_snapshot = None
            # The owning monitor may be polling the same durable row. Retry a
            # bounded transient write conflict instead of downgrading an
            # authorized ledger command to a false owner-unavailable result.
            for attempt in range(10):
                request_snapshot = await self._append_ledger_control_request(
                    pid,
                    event_type="stdin_requested",
                    payload=request_payload,
                )
                if request_snapshot is not None:
                    break
                if attempt < 9:
                    await asyncio.sleep(0.05)
            if request_snapshot is None:
                return {
                    "command_id": pid,
                    "status": "error",
                    "error": "Failed to durably route input to the command owner",
                    "error_code": "stdin_route_unavailable",
                    "hint": stdin_unavailable_hint,
                    "success": False,
                    "durability_mode": "ledger",
                }

            route_wait_ms = max(500, min(wait_ms if wait_ms > 0 else 2000, self._MAX_WAIT_MS))
            deadline = asyncio.get_running_loop().time() + (route_wait_ms / 1000)
            request_result = None
            while asyncio.get_running_loop().time() < deadline:
                request_result = await self._get_ledger_stdin_request_result(pid, request_id)
                if request_result is not None:
                    break
                await asyncio.sleep(0.05)
            if request_result is None:
                snapshot_payload = self._build_status_response_from_snapshot(request_snapshot)
                snapshot_payload.update(
                    {
                        "error": "Input request is awaiting the recorded command owner",
                        "error_code": "stdin_owner_pending",
                        "hint": stdin_unavailable_hint,
                        "success": False,
                        "pending": True,
                        "request_id": request_id,
                    }
                )
                return snapshot_payload
            if request_result.get("status") != "applied":
                snapshot_payload = self._build_status_response_from_snapshot(
                    await self._get_ledger_snapshot(pid) or request_snapshot
                )
                snapshot_payload.update(
                    {
                        "error": f"Failed to send input: {request_result.get('error') or 'owner rejected stdin'}",
                        "error_code": "stdin_send_failed",
                        "hint": stdin_unavailable_hint,
                        "success": False,
                        "request_id": request_id,
                    }
                )
                return snapshot_payload

            applied_snapshot = await self._get_ledger_snapshot(pid) or request_snapshot
            if wait_ms > route_wait_ms:
                await asyncio.sleep(min((wait_ms - route_wait_ms) / 1000, 0.25))
            status_payload = self._build_status_response_from_snapshot(applied_snapshot)
            status_payload.update(
                {
                    "message": "Input sent",
                    "success": True,
                    "error": None,
                    "request_id": request_id,
                }
            )
            status_payload.pop("pending", None)
            return status_payload

        if not local_owner:
            return {
                "command_id": pid,
                "status": self._command_state(pid),
                "error": "Command is not running",
                "error_code": "stdin_not_running",
                "hint": stdin_unavailable_hint,
                "success": False,
                "durability_mode": "memory_compat",
            }

        if proc.stdin is None:
            return {
                "command_id": pid,
                "status": "error",
                "error": "Command stdin is not available",
                "error_code": "stdin_unavailable",
                "hint": stdin_unavailable_hint,
                "success": False,
                "durability_mode": self._durability_mode_for_command(pid),
            }

        meta = self._bg_meta.get(pid, {})
        out = self._bg_outputs.get(pid, {})
        encoding_hint = str(out.get("encoding_hint") or meta.get("encoding_hint") or "utf-8")

        try:
            proc.stdin.write(payload.encode(encoding_hint, errors="replace"))
            await proc.stdin.drain()
        except Exception as exc:
            return {
                "command_id": pid,
                "status": "error",
                "error": f"Failed to send input: {exc}",
                "error_code": "stdin_send_failed",
                "hint": stdin_unavailable_hint,
                "success": False,
                "durability_mode": self._durability_mode_for_command(pid),
            }

        applied_snapshot = None

        if wait_ms > 0:
            loop = asyncio.get_running_loop()
            wait_deadline = loop.time() + (wait_ms / 1000)

            def remaining_wait_ms() -> int:
                return max(0, int((wait_deadline - loop.time()) * 1000))

            if self._durability_mode_for_command(pid) == "ledger":
                logs_cursor = int((applied_snapshot or request_snapshot or {}).get("seq_next") or 0)
                await self._wait_for_log_update(pid, logs_cursor, wait_ms)
                settle_wait_ms = remaining_wait_ms()
                status_args: dict[str, Any] = {
                    "command_id": pid,
                    "cursor": logs_cursor,
                    "limit": self._DEFAULT_LOG_LIMIT,
                }
                if settle_wait_ms > 0:
                    status_args["wait"] = True
                    status_args["wait_ms"] = settle_wait_ms
                status_payload = await self._command_status(status_args, shell_config)
                status_payload["message"] = "Input sent"
                return status_payload
            log_state = self._bg_logs.get(pid, {})
            cursor = int(log_state.get("seq_next", 0))
            await self._wait_for_log_update(pid, cursor, wait_ms)
            settle_wait_ms = remaining_wait_ms()
            if settle_wait_ms > 0:
                await self._wait_process_with_budget(
                    pid=pid,
                    proc=self._bg_processes.get(pid),
                    wait_ms=settle_wait_ms,
                )
                self._cleanup_stale_commands()
            logs, cursor_next, truncated, logs_meta = self._read_command_logs(pid, cursor, self._DEFAULT_LOG_LIMIT)
            status_payload = self._build_status_response(pid)
            status_payload["message"] = "Input sent"
            status_payload["logs"] = logs
            status_payload["cursor_next"] = cursor_next
            status_payload["truncated"] = truncated
            status_payload["logs_meta"] = logs_meta
            return status_payload

        return {
            "command_id": pid,
            "status": self._command_state(pid),
            "exit_code": self._get_exit_code(pid),
            "message": "Input sent",
            "success": True,
            "durability_mode": self._durability_mode_for_command(pid),
        }

    async def _kill_command(
        self,
        args: dict[str, Any],
        shell_config: Any,
        *,
        request_already_audited: bool = False,
        request_event_type: str = "terminate_requested",
        request_payload: dict[str, Any] | None = None,
        applied_event_type: str = "terminate_applied",
    ) -> dict[str, Any]:
        """Kill a background command."""
        _ = shell_config
        self._cleanup_stale_commands()

        pid, pid_error = self._extract_command_id(args)
        if pid_error:
            return {"command_id": None, "status": "error", "error": pid_error, "success": False}

        wait_ms_raw = self._get_arg(args, "wait_ms")
        if wait_ms_raw is None:
            wait_ms = 1000
        else:
            wait_ms, wait_ms_error = self._parse_int_arg(
                wait_ms_raw,
                field="wait_ms",
                minimum=0,
                maximum=self._MAX_WAIT_MS,
                default=1000,
            )
            if wait_ms_error:
                return {"command_id": pid, "status": "error", "error": wait_ms_error, "success": False}

        force_raw = self._get_arg(args, "force", default=True)
        force, force_error = self._parse_bool_arg(force_raw, field="force", default=True)
        if force_error:
            return {"command_id": pid, "status": "error", "error": force_error, "success": False}

        access_snapshot, local_access_allowed = await self._resolve_command_access(pid)
        if access_snapshot is None and not local_access_allowed:
            return {
                "command_id": pid,
                "status": "not_found",
                "error": "Command not found",
                "success": False,
                "durability_mode": "memory_compat",
            }

        ledger_snapshot: dict[str, Any] | None = access_snapshot
        if not request_already_audited:
            audited_snapshot = await self._append_ledger_control_request(
                pid,
                event_type=request_event_type,
                payload=request_payload or {"force": force, "wait_ms": wait_ms},
            )
            if audited_snapshot is not None:
                ledger_snapshot = audited_snapshot
            elif not local_access_allowed:
                return {
                    "command_id": pid,
                    "status": "not_found",
                    "error": "Command not found",
                    "success": False,
                    "durability_mode": "memory_compat",
                }

        if pid in self._bg_processes:
            proc = self._bg_processes[pid]
            if proc.returncode is None:
                cleanup_result: dict[str, Any] | None = None
                try:
                    meta = self._bg_meta.setdefault(pid, {})
                    meta["terminated_by_user"] = True
                    terminate_process_tree = getattr(self, "_terminate_process_tree", None)
                    if callable(terminate_process_tree):
                        cleanup_result = await terminate_process_tree(
                            proc,
                            force=force,
                            platform=str(meta.get("platform") or sys.platform),
                            command_id=pid,
                        )
                    elif force:
                        proc.kill()
                    elif hasattr(proc, "terminate"):
                        proc.terminate()
                    else:
                        proc.kill()
                    await self._append_ledger_control_request(
                        pid,
                        event_type=request_event_type,
                        payload=request_payload or {"force": force, "wait_ms": wait_ms},
                        applied_event_type=applied_event_type,
                        applied_payload={"force": force, "tree_cleanup": cleanup_result},
                        renew_lease=True,
                        append_request=False,
                    )
                    if wait_ms > 0:
                        await self._wait_process_with_budget(pid=pid, proc=proc, wait_ms=wait_ms)
                except Exception as e:
                    return {
                        "command_id": pid,
                        "status": "error",
                        "error": f"Failed to kill: {e}",
                        "success": False,
                        "durability_mode": self._durability_mode_for_command(pid),
                    }

                self._cleanup_stale_commands()
                snapshot = await self._get_ledger_snapshot(pid) if self._durability_mode_for_command(pid) == "ledger" else None
                if snapshot is not None:
                    payload = self._build_status_response_from_snapshot(snapshot)
                    payload["message"] = (
                        f"Command {pid} terminated"
                        if payload.get("status") == "terminated"
                        else (f"Kill signal sent to command {pid}" if force else f"Terminate signal sent to command {pid}")
                    )
                    if not force:
                        payload["signal"] = "terminate"
                    if cleanup_result is not None:
                        payload["tree_cleanup"] = cleanup_result
                        payload["cleanup_complete"] = bool(cleanup_result.get("cleanup_complete"))
                    payload["success"] = True
                    return payload
                if self._command_exists(pid):
                    payload = self._build_status_response(pid)
                    payload["message"] = (
                        f"Command {pid} terminated"
                        if payload.get("status") == "terminated"
                        else (f"Kill signal sent to command {pid}" if force else f"Terminate signal sent to command {pid}")
                    )
                    if not force:
                        payload["signal"] = "terminate"
                    if cleanup_result is not None:
                        payload["tree_cleanup"] = cleanup_result
                        payload["cleanup_complete"] = bool(cleanup_result.get("cleanup_complete"))
                    payload["success"] = True
                    return payload
                return {
                    "command_id": pid,
                    "status": "terminated",
                    "message": f"Command {pid} terminated",
                    "signal": "kill" if force else "terminate",
                    "error": None,
                    "success": True,
                    "ok": True,
                    "command_success": True,
                    "terminated": True,
                    "exit_reason": "user_terminate",
                    "durability_mode": self._durability_mode_for_command(pid),
                    "tree_cleanup": cleanup_result,
                    "cleanup_complete": bool((cleanup_result or {}).get("cleanup_complete")),
                }

            snapshot = await self._get_ledger_snapshot(pid) if self._durability_mode_for_command(pid) == "ledger" else None
            if snapshot is not None:
                payload = self._build_status_response_from_snapshot(snapshot)
                payload["message"] = "Command already finished"
                payload["success"] = True
                payload["action_success"] = True
                payload["action_outcome"] = {
                    "action": "kill",
                    "success": True,
                    "status": "already_finished",
                    "message": "Command already finished",
                }
                return payload
            return {
                "command_id": pid,
                "status": self._command_state(pid),
                "message": "Command already finished",
                "error": None,
                "success": True,
                "action_success": True,
                "action_outcome": {
                    "action": "kill",
                    "success": True,
                    "status": "already_finished",
                    "message": "Command already finished",
                },
                "durability_mode": self._durability_mode_for_command(pid),
            }

        if ledger_snapshot is not None:
            finished_status = str(ledger_snapshot.get("status") or "running")
            if finished_status in {"done", "failed", "timeout", "terminated", "lost"}:
                payload = self._build_status_response_from_snapshot(ledger_snapshot)
                payload["message"] = "Command already finished"
                payload["success"] = True
                payload["action_success"] = True
                payload["action_outcome"] = {
                    "action": "kill",
                    "success": True,
                    "status": "already_finished",
                    "message": "Command already finished",
                }
                return payload
            process_identity = ledger_snapshot.get("process_identity") if isinstance(ledger_snapshot, dict) else None
            if isinstance(process_identity, dict) and process_identity:
                cleanup_result = await terminate_owned_process_tree(
                    process=None,
                    identity=process_identity,
                    force=force,
                    platform=str(ledger_snapshot.get("platform") or sys.platform),
                    verify_identity=True,
                )
                await self._append_ledger_control_request(
                    pid,
                    event_type=request_event_type,
                    payload=request_payload or {"force": force, "wait_ms": wait_ms},
                    applied_event_type=applied_event_type,
                    applied_payload={"force": force, "tree_cleanup": cleanup_result, "reattached_via_process_identity": True},
                    renew_lease=True,
                    append_request=False,
                )
                payload = self._build_status_response_from_snapshot(await self._get_ledger_snapshot(pid) or ledger_snapshot)
                payload["tree_cleanup"] = cleanup_result
                payload["cleanup_complete"] = bool(cleanup_result.get("cleanup_complete"))
                payload["success"] = bool(cleanup_result.get("cleanup_complete"))
                if not payload["success"]:
                    payload["error"] = "Terminate attempted via durable process identity but residual processes remain or identity was refused"
                return payload
            payload = self._build_status_response_from_snapshot(ledger_snapshot)
            payload["error"] = "Terminate request recorded but no local owner process is available"
            payload["success"] = False
            payload["pending"] = True
            return payload

        if self._command_exists(pid):
            return {
                "command_id": pid,
                "status": self._command_state(pid),
                "message": "Command already finished",
                "error": None,
                "success": True,
                "action_success": True,
                "action_outcome": {
                    "action": "kill",
                    "success": True,
                    "status": "already_finished",
                    "message": "Command already finished",
                },
                "durability_mode": self._durability_mode_for_command(pid),
            }
        return {
            "command_id": pid,
            "status": "not_found",
            "error": "Command not found",
            "success": False,
            "durability_mode": "memory_compat",
        }

    def _extract_command_id(self, args: dict[str, Any]) -> tuple[str | None, str | None]:
        raw = self._get_arg(args, "command_id")
        if raw is None:
            return None, "command_id is required"
        if not isinstance(raw, str):
            return None, "Invalid command_id: must be a string"

        pid = raw.strip()
        if not pid:
            return None, "command_id is required"
        return pid, None

    @staticmethod
    def _get_arg(args: dict[str, Any], key: str, default: Any = None) -> Any:
        if key in args and args[key] is not None:
            return args[key]
        return default

    @staticmethod
    def _parse_bool_arg(raw: Any, *, field: str, default: bool = False) -> tuple[bool, str | None]:
        if raw is None:
            return default, None
        if isinstance(raw, bool):
            return raw, None
        return default, f"Invalid {field}: must be a boolean"

    @staticmethod
    def _parse_int_arg(
        raw: Any,
        *,
        field: str,
        minimum: int | None = None,
        maximum: int | None = None,
        default: int = 0,
    ) -> tuple[int, str | None]:
        if raw is None:
            value = default
        elif isinstance(raw, bool):
            return default, f"Invalid {field}: must be an integer"
        elif not isinstance(raw, int):
            return default, f"Invalid {field}: must be an integer"
        else:
            value = raw

        if minimum is not None and value < minimum:
            if maximum is not None:
                return default, f"Invalid {field}: must be between {minimum} and {maximum}"
            return default, f"Invalid {field}: must be >= {minimum}"
        if maximum is not None and value > maximum:
            if minimum is not None:
                return default, f"Invalid {field}: must be between {minimum} and {maximum}"
            return default, f"Invalid {field}: must be <= {maximum}"
        return value, None

    def _status_error(self, pid: str | None, error: str) -> dict[str, Any]:
        return self._status_error_payload(pid, error, durability_mode="memory_compat")

    def _status_not_found(self, pid: str) -> dict[str, Any]:
        payload = {
            "command_id": pid,
            "status": "not_found",
            "error": "Command not found",
            "error_code": "command_not_found",
            "hint": "Use the command_id returned by shell(action='run', background=true). The command may also have expired from retention.",
            "tool_error": "Command not found",
            "process_error": None,
            "success": False,
            "ok": False,
            "command_success": False,
            "durability_mode": self._durability_mode_for_command(pid),
        }
        payload.update(self._command_runtime_payload(pid))
        return self._omit_none_fields(payload)

    def _logs_error(self, pid: str | None, cursor_next: int, error: str) -> dict[str, Any]:
        return self._logs_payload(
            command_id=pid,
            status="error",
            cursor_next=cursor_next,
            logs=[],
            truncated=False,
            exit_code=None,
            error=error,
            tool_error=error,
            success=False,
            runtime_payload={"durability_mode": "memory_compat"},
        )

    def _logs_not_found(
        self,
        pid: str,
        cursor_next: int,
        *,
        logs: list[dict[str, Any]] | None = None,
        truncated: bool = False,
        logs_meta: dict[str, Any] | None = None,
        runtime_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._logs_payload(
            command_id=pid,
            status="not_found",
            cursor_next=cursor_next,
            logs=logs or [],
            truncated=truncated,
            logs_meta=logs_meta,
            exit_code=None,
            error="Command not found",
            tool_error="Command not found",
            success=False,
            runtime_payload=runtime_payload,
        )

    def _process_error_for_logs(
        self,
        *,
        status: str,
        exit_code: int | None,
        logs: list[dict[str, Any]],
        terminated_by_user: bool,
    ) -> dict[str, Any] | None:
        if status == "timeout":
            return {
                "kind": "timeout",
                "message": "Command timed out",
            }
        if status == "lost":
            return {
                "kind": "owner_lost",
                "message": "Command owner lease expired with no live process",
                "exit_code": exit_code,
            }
        if status == "failed" and not terminated_by_user:
            stdout_chunks = "".join(str(entry.get("chunk", "")) for entry in logs if str(entry.get("stream", "")) == "stdout")
            stderr_chunks = "".join(str(entry.get("chunk", "")) for entry in logs if str(entry.get("stream", "")) == "stderr")
            return {
                "kind": "non_zero_exit",
                "message": self._summarize_failure_message(stdout_chunks, stderr_chunks, exit_code),
                "exit_code": exit_code,
            }
        return None

    def _logs_payload(
        self,
        *,
        command_id: str | None,
        status: str,
        cursor_next: int,
        logs: list[dict[str, Any]],
        truncated: bool,
        logs_meta: dict[str, Any] | None = None,
        exit_code: int | None,
        error: str | None,
        success: bool,
        tool_error: str | None = None,
        process_error: dict[str, Any] | None = None,
        command_success: bool | None = None,
        runtime_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if command_success is None:
            command_success = self._resolve_command_success(status=status, exit_code=exit_code)
        payload = {
            "command_id": command_id,
            "status": status,
            "cursor_next": cursor_next,
            "logs": logs,
            "truncated": truncated,
            "logs_meta": logs_meta,
            "exit_code": exit_code,
            "error": error,
            "tool_error": tool_error,
            "process_error": process_error,
            "success": success,
            "ok": success,
            "command_success": command_success,
        }
        if runtime_payload is not None:
            payload.update(runtime_payload)
        elif isinstance(command_id, str) and command_id:
            payload.update(self._command_runtime_payload(command_id))
        return self._omit_none_fields(payload)

    def _apply_output_character_limit(self, payload: dict[str, Any], limit: int) -> None:
        for key in ("stdout", "stderr"):
            value = payload.get(key)
            if not isinstance(value, str):
                continue
            payload[key], payload[f"{key}_truncated"] = self._build_text_tail(value, tail_chars=limit)
