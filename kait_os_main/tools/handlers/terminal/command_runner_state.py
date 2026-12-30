from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextvars import ContextVar, Token
from typing import Any

from kait_os_main.core.common.shell_result_semantics import (
    SHELL_FINAL_STATUS_SET,
    SHELL_RESULT_STATUS_SET,
    derive_shell_terminal_status,
    interpret_shell_exit,
    resolve_shell_command_success,
)
from kait_os_main.core.common.shell_stderr_semantics import assess_shell_stderr, first_failure_evidence_line
from kait_os_main.services.tools.shell_command_ledger import ShellCommandLedgerService
from kait_os_main.services.tools.shell_process_tree import collect_process_tree_status
from kait_os_main.utils.text_truncation import truncate_text_middle

from .command_runner_profile import _choose_decoding_encoding
from .shell_dependency_recovery import build_python_dependency_recovery
from .shell_diff_evidence import build_shell_diff_evidence

logger = logging.getLogger(__name__)

_CURRENT_COMMAND_RUNNER_CONTEXT: ContextVar[Any | None] = ContextVar("command_runner_context", default=None)

# Rolling-tail cap for the LIVE in-memory background stdout/stderr buffers.
# Without a bound, a chatty/long-running background job (npm run dev, tail -f,
# verbose build) grows the local process RSS without limit, driving the whole
# machine into memory pressure/swap.  Keep the most recent bytes up to this cap
# (aligned with the 64MB persisted-output cap so ordinary command output is never
# truncated) and drop head bytes past it; the rest remains on disk via the
# persisted log / capture_path.
_MAX_BG_OUTPUT_BYTES = 64 * 1024 * 1024


def set_command_runner_context(context: Any | None) -> Token[Any | None]:
    return _CURRENT_COMMAND_RUNNER_CONTEXT.set(context)


def reset_command_runner_context(token: Token[Any | None]) -> None:
    _CURRENT_COMMAND_RUNNER_CONTEXT.reset(token)


class CommandRunnerStateMixin:
    """Shared state operations for background command lifecycle."""

    def _context_allows_ledger(self) -> bool:
        context = _CURRENT_COMMAND_RUNNER_CONTEXT.get()
        return context is not None or bool(getattr(self, "_allow_ledger_without_context", False))

    @staticmethod
    def _context_user_id() -> str | None:
        context = _CURRENT_COMMAND_RUNNER_CONTEXT.get()
        if context is None:
            return None
        user_id = getattr(context, "user_id", None)
        return str(user_id) if user_id not in (None, "") else None

    def _get_ledger_service(self) -> ShellCommandLedgerService | None:
        existing = getattr(self, "_shell_command_ledger", None)
        if existing is not None:
            return existing
        if not self._context_allows_ledger():
            return None
        service = ShellCommandLedgerService(
            owner_instance_id=getattr(self, "_owner_instance_id", "shell-command-ledger"),
            lease_seconds=int(getattr(self, "_ledger_lease_seconds", 30)),
            output_tail_chars=int(getattr(self, "_ledger_output_tail_chars", 200000)),
        )
        self._shell_command_ledger = service
        return service

    def _command_lock(self, command_id: str) -> asyncio.Lock:
        locks = getattr(self, "_command_locks", None)
        if locks is None:
            locks = {}
            self._command_locks = locks
        lock = locks.get(command_id)
        if lock is None:
            lock = asyncio.Lock()
            locks[command_id] = lock
        return lock

    def _remember_durability_mode(self, command_id: str, mode: str) -> None:
        ledger_ids = getattr(self, "_ledger_command_ids", None)
        if ledger_ids is None:
            ledger_ids = set()
            self._ledger_command_ids = ledger_ids
        memory_ids = getattr(self, "_memory_compat_command_ids", None)
        if memory_ids is None:
            memory_ids = set()
            self._memory_compat_command_ids = memory_ids
        if mode == "ledger":
            ledger_ids.add(command_id)
            memory_ids.discard(command_id)
        else:
            memory_ids.add(command_id)
            ledger_ids.discard(command_id)
        meta = self._bg_meta.get(command_id)
        if isinstance(meta, dict):
            meta["durability_mode"] = mode

    def _should_attempt_ledger(self, command_id: str | None = None) -> bool:
        if command_id and command_id in getattr(self, "_ledger_command_ids", set()):
            return True
        return self._context_allows_ledger()

    def _record_ledger_error(self, command_id: str, exc: Exception) -> None:
        errors = getattr(self, "_ledger_errors", None)
        if errors is None:
            errors = {}
            self._ledger_errors = errors
        errors[command_id] = f"{type(exc).__name__}: {exc}"

    def _clear_ledger_error(self, command_id: str) -> None:
        errors = getattr(self, "_ledger_errors", None)
        if isinstance(errors, dict):
            errors.pop(command_id, None)

    def _get_ledger_error(self, command_id: str) -> str | None:
        errors = getattr(self, "_ledger_errors", None)
        if not isinstance(errors, dict):
            return None
        value = errors.get(command_id)
        return value if isinstance(value, str) and value.strip() else None

    @classmethod
    def _omit_none_fields(cls, value: Any) -> Any:
        if isinstance(value, dict):
            cleaned: dict[Any, Any] = {}
            for key, item in value.items():
                if item is None:
                    continue
                cleaned_item = cls._omit_none_fields(item)
                if isinstance(cleaned_item, dict) and not cleaned_item:
                    continue
                cleaned[key] = cleaned_item
            return cleaned
        if isinstance(value, list):
            return [cls._omit_none_fields(item) for item in value]
        return value

    def _status_error_payload(self, command_id: str | None, error: str, *, durability_mode: str) -> dict[str, Any]:
        payload = {
            "command_id": command_id,
            "status": "error",
            "error": error,
            "tool_error": error,
            "process_error": None,
            "success": False,
            "ok": False,
            "command_success": False,
            "durability_mode": durability_mode,
        }
        if isinstance(command_id, str) and command_id:
            payload.update(self._command_runtime_payload(command_id))
        return self._omit_none_fields(payload)

    async def _create_ledger_command(
        self,
        *,
        command_id: str,
        command_text: str,
        requested_cwd: str | None,
        effective_cwd: str | None,
        profile: str | None,
        platform: str | None,
        encoding_hint: str | None,
        command_hint: str | None,
        capture_config: dict[str, Any] | None,
        shell_classification: dict[str, Any] | None,
        shell_validation: dict[str, Any] | None,
        shell_ui: dict[str, Any] | None,
        shell_sandbox: dict[str, Any] | None,
        process_pid: int | None,
        process_identity: dict[str, Any] | None = None,
        process_tree: dict[str, Any] | None = None,
        tool_name: str = "shell",
        action: str = "run",
    ) -> dict[str, Any] | None:
        service = self._get_ledger_service()
        if service is None:
            self._remember_durability_mode(command_id, "memory_compat")
            return None

        context = _CURRENT_COMMAND_RUNNER_CONTEXT.get()
        try:
            snapshot = await service.create_started_command(
                command_id=command_id,
                command_text=command_text,
                requested_cwd=requested_cwd,
                effective_cwd=effective_cwd,
                profile=profile,
                platform=platform,
                encoding_hint=encoding_hint,
                command_hint=command_hint,
                capture_path=(capture_config or {}).get("path") if isinstance(capture_config, dict) else None,
                capture_error=(capture_config or {}).get("error") if isinstance(capture_config, dict) else None,
                shell_classification=shell_classification,
                shell_validation=shell_validation,
                shell_ui=shell_ui,
                shell_sandbox=shell_sandbox,
                user_id=getattr(context, "user_id", None) if context is not None else None,
                session_id=getattr(context, "session_id", None) if context is not None else None,
                ai_instance_id=getattr(context, "ai_instance_id", None) if context is not None else None,
                tool_name=tool_name,
                action=action,
                process_pid=process_pid,
                process_identity=process_identity,
                process_tree=process_tree,
            )
        except Exception as exc:
            logger.warning("Shell command ledger unavailable for %s; using memory compatibility: %s", command_id, exc)
            self._remember_durability_mode(command_id, "memory_compat")
            self._record_ledger_error(command_id, exc)
            return None

        self._remember_durability_mode(command_id, "ledger")
        self._clear_ledger_error(command_id)
        return snapshot

    async def _renew_ledger_lease(self, command_id: str, *, event_type: str | None = None, payload: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if command_id not in getattr(self, "_ledger_command_ids", set()):
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        lock = self._command_lock(command_id)
        async with lock:
            try:
                user_id = self._context_user_id()
                if user_id is None:
                    return None
                snapshot = await service.renew_lease(
                    command_id,
                    user_id=user_id,
                    event_type=event_type,
                    payload=payload,
                )
            except Exception as exc:
                self._record_ledger_error(command_id, exc)
                logger.debug("Shell command lease renewal failed for %s: %s", command_id, exc)
                return None
        if snapshot is not None:
            self._clear_ledger_error(command_id)
        return snapshot

    async def _append_ledger_stream_chunk(self, command_id: str, *, stream: str, chunk: str) -> dict[str, Any] | None:
        if command_id not in getattr(self, "_ledger_command_ids", set()):
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        lock = self._command_lock(command_id)
        async with lock:
            try:
                user_id = self._context_user_id()
                if user_id is None:
                    return None
                snapshot = await service.append_stream_chunk(
                    command_id,
                    user_id=user_id,
                    stream=stream,
                    chunk=chunk,
                )
            except Exception as exc:
                self._record_ledger_error(command_id, exc)
                logger.debug("Shell command chunk persist failed for %s: %s", command_id, exc)
                return None
        if snapshot is not None:
            self._clear_ledger_error(command_id)
        return snapshot

    async def _append_ledger_control_request(
        self,
        command_id: str,
        *,
        event_type: str,
        payload: dict[str, Any] | None = None,
        applied_event_type: str | None = None,
        applied_payload: dict[str, Any] | None = None,
        renew_lease: bool = False,
        append_request: bool = True,
    ) -> dict[str, Any] | None:
        should_attempt = command_id in getattr(self, "_ledger_command_ids", set()) or self._should_attempt_ledger(command_id)
        if not should_attempt:
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        lock = self._command_lock(command_id)
        async with lock:
            try:
                user_id = self._context_user_id()
                if user_id is None:
                    return None
                snapshot = await service.append_control_request(
                    command_id,
                    user_id=user_id,
                    event_type=event_type,
                    payload=payload,
                    applied_event_type=applied_event_type,
                    applied_payload=applied_payload,
                    renew_lease=renew_lease,
                    append_request=append_request,
                )
            except Exception as exc:
                self._record_ledger_error(command_id, exc)
                logger.debug("Shell command control audit persist failed for %s: %s", command_id, exc)
                return None
        if snapshot is not None:
            self._remember_durability_mode(command_id, "ledger")
            self._clear_ledger_error(command_id)
        return snapshot

    async def _claim_pending_ledger_stdin_request(self, command_id: str) -> dict[str, Any] | None:
        if command_id not in getattr(self, "_ledger_command_ids", set()):
            return None
        service = self._get_ledger_service()
        user_id = self._context_user_id()
        if service is None or user_id is None:
            return None
        try:
            return await service.claim_pending_stdin_request(
                command_id,
                user_id=user_id,
                owner_instance_id=getattr(self, "_owner_instance_id", ""),
            )
        except Exception as exc:
            self._record_ledger_error(command_id, exc)
            logger.debug("Shell stdin request claim failed for %s: %s", command_id, exc)
            return None

    async def _complete_ledger_stdin_request(
        self,
        command_id: str,
        *,
        request_id: str,
        applied: bool,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        service = self._get_ledger_service()
        user_id = self._context_user_id()
        if service is None or user_id is None:
            return None
        try:
            return await service.complete_stdin_request(
                command_id,
                user_id=user_id,
                owner_instance_id=getattr(self, "_owner_instance_id", ""),
                request_id=request_id,
                applied=applied,
                error=error,
            )
        except Exception as exc:
            self._record_ledger_error(command_id, exc)
            logger.debug("Shell stdin request completion failed for %s: %s", command_id, exc)
            return None

    async def _get_ledger_stdin_request_result(self, command_id: str, request_id: str) -> dict[str, Any] | None:
        service = self._get_ledger_service()
        user_id = self._context_user_id()
        if service is None or user_id is None:
            return None
        try:
            return await service.get_stdin_request_result(command_id, user_id=user_id, request_id=request_id)
        except Exception as exc:
            self._record_ledger_error(command_id, exc)
            logger.debug("Shell stdin request result read failed for %s: %s", command_id, exc)
            return None

    async def _mark_ledger_command_finished(
        self,
        command_id: str,
        *,
        exit_code: int | None,
        terminated_by_user: bool = False,
        timed_out: bool = False,
        capture_error: str | None = None,
        process_tree: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if command_id not in getattr(self, "_ledger_command_ids", set()):
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        lock = self._command_lock(command_id)
        async with lock:
            try:
                user_id = self._context_user_id()
                if user_id is None:
                    return None
                snapshot = await service.mark_command_finished(
                    command_id,
                    user_id=user_id,
                    exit_code=exit_code,
                    terminated_by_user=terminated_by_user,
                    timed_out=timed_out,
                    capture_error=capture_error,
                    process_tree=process_tree,
                )
            except Exception as exc:
                self._record_ledger_error(command_id, exc)
                logger.debug("Shell command finish persist failed for %s: %s", command_id, exc)
                return None
        if snapshot is not None:
            self._clear_ledger_error(command_id)
        return snapshot

    async def _get_ledger_snapshot(self, command_id: str) -> dict[str, Any] | None:
        if not self._should_attempt_ledger(command_id):
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        try:
            user_id = self._context_user_id()
            if user_id is None:
                return None
            snapshot = await service.get_snapshot(
                command_id,
                user_id=user_id,
                # The local monitor still owns settlement after root exit, while
                # it drains output and before it publishes the terminal ledger row.
                live_process=command_id in self._bg_processes,
            )
        except Exception as exc:
            self._record_ledger_error(command_id, exc)
            logger.debug("Shell command snapshot read failed for %s: %s", command_id, exc)
            return None
        if snapshot is not None:
            self._remember_durability_mode(command_id, "ledger")
            self._clear_ledger_error(command_id)
        return snapshot

    async def _read_ledger_logs(self, command_id: str, *, cursor: int | None, limit: int) -> dict[str, Any] | None:
        if not self._should_attempt_ledger(command_id):
            return None
        service = self._get_ledger_service()
        if service is None:
            return None
        try:
            user_id = self._context_user_id()
            if user_id is None:
                return None
            payload = await service.read_logs(
                command_id,
                user_id=user_id,
                cursor=cursor,
                limit=limit,
            )
        except Exception as exc:
            self._record_ledger_error(command_id, exc)
            logger.debug("Shell command ledger log read failed for %s: %s", command_id, exc)
            return None
        if payload is not None:
            self._remember_durability_mode(command_id, "ledger")
            self._clear_ledger_error(command_id)
        return payload

    @staticmethod
    def _derive_terminal_status(
        *,
        exit_code: int | None,
        command_text: str | None = None,
        platform: str | None = None,
        stderr_text: str | bytes | None = None,
        terminated_by_user: bool = False,
        timed_out: bool = False,
    ) -> str:
        return derive_shell_terminal_status(
            exit_code=exit_code,
            command_text=command_text,
            platform=platform,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
            timed_out=timed_out,
        )

    def _command_runtime_payload(self, pid: str) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        meta = self._bg_meta.get(pid) or {}
        capture = meta.get("capture")
        if isinstance(capture, dict):
            capture_path = capture.get("path")
            capture_error = capture.get("error")
            if isinstance(capture_path, str) and capture_path:
                payload["capture_path"] = capture_path
            if isinstance(capture_error, str) and capture_error.strip():
                payload["capture_error"] = capture_error

        shell_classification = meta.get("shell_classification")
        if isinstance(shell_classification, dict) and shell_classification:
            payload["shell_classification"] = dict(shell_classification)
        shell_validation = meta.get("shell_validation")
        if isinstance(shell_validation, dict) and shell_validation:
            payload["shell_validation"] = {
                "decision": shell_validation.get("decision", "pass"),
                "findings": list(shell_validation.get("findings") or []),
            }
        shell_ui = meta.get("shell_ui")
        if isinstance(shell_ui, dict) and shell_ui:
            payload["shell_ui"] = dict(shell_ui)
        shell_sandbox = meta.get("shell_sandbox")
        if isinstance(shell_sandbox, dict) and shell_sandbox:
            payload["shell_sandbox"] = dict(shell_sandbox)
        if "input_supported" in meta:
            payload["input_supported"] = bool(meta.get("input_supported"))
        stdin_mode = meta.get("stdin_mode")
        if isinstance(stdin_mode, str) and stdin_mode.strip():
            payload["stdin_mode"] = stdin_mode
        process_identity = meta.get("process_identity")
        if isinstance(process_identity, dict) and process_identity:
            payload["process_identity"] = dict(process_identity)
        process_tree = meta.get("process_tree")
        if isinstance(process_tree, dict) and process_tree:
            payload["process_tree"] = dict(process_tree)
        heartbeat = self._build_runtime_heartbeat(pid)
        if heartbeat:
            payload["heartbeat"] = heartbeat

        started_at = meta.get("started_at")
        finished_at = meta.get("finished_at")
        if isinstance(started_at, (int, float)):
            payload["started_at"] = float(started_at)
            end_time = finished_at if isinstance(finished_at, (int, float)) else time.time()
            payload["duration_ms"] = max(0, int((float(end_time) - float(started_at)) * 1000))
        if isinstance(finished_at, (int, float)):
            payload["completed_at"] = float(finished_at)
        status = str(meta.get("status") or (self._bg_outputs.get(pid) or {}).get("status") or "").strip().lower()
        if status in SHELL_FINAL_STATUS_SET:
            out = self._bg_outputs.get(pid) or {}
            stdout_bytes = self._output_bytes(out, "stdout")
            encoding_hint = str(out.get("encoding_hint") or meta.get("encoding_hint") or "utf-8")
            profile = str(out.get("profile") or meta.get("profile") or "posix")
            platform = str(out.get("platform") or meta.get("platform") or sys.platform)
            decode_encoding = _choose_decoding_encoding(stdout_bytes, encoding_hint, profile, platform)
            stdout_text = stdout_bytes.decode(decode_encoding, errors="replace")
            visual_fields = self._detect_visual_output_payload_fields(
                stdout_bytes=stdout_bytes,
                stdout_text=stdout_text,
                effective_cwd=out.get("effective_cwd") or meta.get("effective_cwd"),
            )
            if visual_fields:
                payload.update(visual_fields)
        # Terminal auto-wake is best-effort at completion time. Surface its outcome so a
        # consumer that closed its turn can detect a wake that never happened instead of
        # waiting indefinitely on a command that already finished.
        terminal_notification = meta.get("terminal_notification")
        if isinstance(terminal_notification, dict) and terminal_notification:
            payload["terminal_notification"] = dict(terminal_notification)
        terminal_notification_error = meta.get("terminal_notification_error")
        if isinstance(terminal_notification_error, str) and terminal_notification_error.strip():
            payload["terminal_notification_error"] = terminal_notification_error
        auto_wake_failure_reason = meta.get("auto_wake_failure_reason")
        if isinstance(auto_wake_failure_reason, str) and auto_wake_failure_reason.strip():
            payload["auto_wake_failure_reason"] = auto_wake_failure_reason
        payload["durability_mode"] = str(meta.get("durability_mode") or self._durability_mode_for_command(pid))
        ledger_error = self._get_ledger_error(pid)
        if ledger_error and payload["durability_mode"] == "ledger":
            payload["durability_warning"] = ledger_error
        return payload

    def _snapshot_runtime_payload(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "durability_mode": str(snapshot.get("durability_mode") or "ledger"),
        }
        for key in (
            "capture_path",
            "capture_error",
            "shell_classification",
            "shell_validation",
            "shell_ui",
            "shell_sandbox",
            "command_hint",
            "requested_cwd",
            "effective_cwd",
            "input_supported",
            "stdin_mode",
            "process_identity",
            "process_tree",
        ):
            value = snapshot.get(key)
            if value is not None:
                payload[key] = value
        started_at = snapshot.get("started_at")
        finished_at = snapshot.get("finished_at") or snapshot.get("completed_at")
        if isinstance(started_at, (int, float)):
            payload["started_at"] = float(started_at)
            end_time = finished_at if isinstance(finished_at, (int, float)) else time.time()
            payload["duration_ms"] = max(0, int((float(end_time) - float(started_at)) * 1000))
        if isinstance(finished_at, (int, float)):
            payload["completed_at"] = float(finished_at)
        status = str(snapshot.get("status") or "").strip().lower()
        if status in SHELL_FINAL_STATUS_SET:
            visual_fields = self._detect_visual_output_payload_fields(
                stdout_bytes=None,
                stdout_text=str(snapshot.get("stdout_tail") or ""),
                effective_cwd=snapshot.get("effective_cwd"),
            )
            if visual_fields:
                payload.update(visual_fields)
        heartbeat = self._build_snapshot_heartbeat(snapshot)
        if heartbeat:
            payload["heartbeat"] = heartbeat
        ledger_error = self._get_ledger_error(str(snapshot.get("command_id") or ""))
        if ledger_error and payload["durability_mode"] == "ledger":
            payload["durability_warning"] = ledger_error
        # Terminal auto-wake is best-effort at completion time. The outcome is held in
        # this process's command metadata, so surface it here as well: a consumer that
        # closed its turn can then detect a wake that never happened instead of waiting
        # indefinitely on a command that already finished.
        meta = self._bg_meta.get(str(snapshot.get("command_id") or "")) or {}
        terminal_notification = meta.get("terminal_notification")
        if isinstance(terminal_notification, dict) and terminal_notification:
            payload["terminal_notification"] = dict(terminal_notification)
        terminal_notification_error = meta.get("terminal_notification_error")
        if isinstance(terminal_notification_error, str) and terminal_notification_error.strip():
            payload["terminal_notification_error"] = terminal_notification_error
        auto_wake_failure_reason = meta.get("auto_wake_failure_reason")
        if isinstance(auto_wake_failure_reason, str) and auto_wake_failure_reason.strip():
            payload["auto_wake_failure_reason"] = auto_wake_failure_reason
        return payload

    def _build_runtime_heartbeat(self, pid: str) -> dict[str, Any]:
        meta = self._bg_meta.get(pid) or {}
        out = self._bg_outputs.get(pid) or {}
        started_at = meta.get("started_at") or out.get("started_at")
        updated_at = out.get("updated_at")
        completed_at = out.get("completed_at") or meta.get("finished_at")
        now = time.time()
        stdout_bytes = self._output_bytes(out, "stdout")
        stderr_bytes = self._output_bytes(out, "stderr")
        heartbeat: dict[str, Any] = {
            "sampled_at": now,
            "running": self._is_command_running(pid),
            "stdout_bytes": len(stdout_bytes),
            "stderr_bytes": len(stderr_bytes),
        }
        if isinstance(started_at, (int, float)):
            heartbeat["elapsed_ms"] = max(0, int((now - float(started_at)) * 1000))
        if isinstance(updated_at, (int, float)):
            heartbeat["last_output_at"] = float(updated_at)
            heartbeat["idle_ms"] = max(0, int((now - float(updated_at)) * 1000))
        if isinstance(completed_at, (int, float)):
            heartbeat["completed_at"] = float(completed_at)
        process_identity = meta.get("process_identity")
        if isinstance(process_identity, dict) and process_identity:
            tree_status = collect_process_tree_status(process_identity)
            heartbeat["process_tree"] = {
                key: value
                for key, value in tree_status.items()
                if key
                in {
                    "available",
                    "reason",
                    "root_identity_verification",
                    "root",
                    "descendants",
                    "process_count",
                    "descendant_count",
                    "rss_total_mb",
                    "cpu_total_percent",
                    "sampled_at",
                }
            }
        return self._omit_none_fields(heartbeat)

    def _build_snapshot_heartbeat(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        started_at = snapshot.get("started_at")
        finished_at = snapshot.get("finished_at")
        stdout_tail = str(snapshot.get("stdout_tail") or "")
        stderr_tail = str(snapshot.get("stderr_tail") or "")
        status = str(snapshot.get("status") or "").strip().lower()
        heartbeat: dict[str, Any] = {
            "sampled_at": now,
            "running": status in {"pending", "running"},
            "stdout_bytes": len(stdout_tail.encode("utf-8", errors="replace")),
            "stderr_bytes": len(stderr_tail.encode("utf-8", errors="replace")),
            "stdout_tail_chars": len(stdout_tail),
            "stderr_tail_chars": len(stderr_tail),
        }
        if isinstance(started_at, (int, float)):
            end_time = finished_at if isinstance(finished_at, (int, float)) else now
            heartbeat["elapsed_ms"] = max(0, int((float(end_time) - float(started_at)) * 1000))
            if status in {"pending", "running"}:
                # Durable snapshots do not currently persist last-output timestamps;
                # expose conservative idle duration from start for silent-run supervision.
                heartbeat["idle_ms"] = heartbeat["elapsed_ms"]
        if isinstance(finished_at, (int, float)):
            heartbeat["completed_at"] = float(finished_at)
        process_identity = snapshot.get("process_identity")
        if isinstance(process_identity, dict) and process_identity:
            heartbeat["process_tree"] = collect_process_tree_status(process_identity)
        return self._omit_none_fields(heartbeat)

    def _durability_mode_for_command(self, command_id: str | None) -> str:
        if isinstance(command_id, str) and command_id in getattr(self, "_ledger_command_ids", set()):
            return "ledger"
        return "memory_compat"

    def _append_bg_output_chunk(self, pid: str, stream_name: str, chunk: bytes) -> None:
        out = self._bg_outputs.get(pid)
        if out is None:
            return

        current = out.get(stream_name)
        if isinstance(current, bytes):
            current = bytearray(current)
            out[stream_name] = current
        elif isinstance(current, str):
            current = bytearray(current.encode("utf-8", errors="replace"))
            out[stream_name] = current
        elif current is None:
            current = bytearray()
            out[stream_name] = current

        if isinstance(current, bytearray):
            current.extend(chunk)
            # Bound the live buffer with a rolling tail so an unbounded/long-lived
            # background stream cannot grow RSS without limit.  Ordinary output
            # (< cap) is untouched; only pathological streams get head bytes
            # dropped, tracked so the truncation is honest rather than silent.
            if _MAX_BG_OUTPUT_BYTES > 0 and len(current) > _MAX_BG_OUTPUT_BYTES:
                overflow = len(current) - _MAX_BG_OUTPUT_BYTES
                del current[:overflow]
                dropped_key = f"{stream_name}_dropped_bytes"
                out[dropped_key] = int(out.get(dropped_key) or 0) + overflow
                out["output_truncated"] = True

        out["updated_at"] = time.time()

    def _append_log_entry(self, pid: str, stream: str, chunk: str) -> None:
        state = self._bg_logs.get(pid)
        if state is None:
            return

        entries = state.setdefault("entries", [])
        seq_next = int(state.get("seq_next", 0))
        entries.append({"seq": seq_next, "stream": stream, "chunk": chunk, "ts": time.time()})

        state["seq_next"] = seq_next + 1
        state["version"] = int(state.get("version", 0)) + 1

        overflow = len(entries) - self._max_log_entries_per_command
        if overflow > 0:
            del entries[:overflow]
            state["base_seq"] = int(state.get("base_seq", 0)) + overflow
            state["truncated"] = True

        event = self._bg_events.get(pid)
        if event is not None:
            event.set()

    def _mark_command_finished(self, pid: str, return_code: int | None, *, timed_out: bool = False) -> None:
        finished_at = time.time()
        meta = self._bg_meta.setdefault(pid, {})
        out = self._bg_outputs.setdefault(pid, {})
        terminated_by_user = bool(meta.get("terminated_by_user"))
        status = self._derive_terminal_status(
            exit_code=return_code,
            command_text=str(meta.get("command_text") or ""),
            platform=str(meta.get("platform") or sys.platform),
            stderr_text=self._output_bytes(out, "stderr"),
            terminated_by_user=terminated_by_user,
            timed_out=timed_out,
        )
        meta["finished_at"] = finished_at
        meta["status"] = status
        if timed_out:
            meta["timed_out"] = True

        out["exit_code"] = return_code
        out["completed_at"] = finished_at
        out["updated_at"] = finished_at
        out["status"] = status

        logs = self._bg_logs.get(pid)
        if logs is not None:
            logs["exit_code"] = return_code
            logs["status"] = status
            logs["version"] = int(logs.get("version", 0)) + 1

        event = self._bg_events.get(pid)
        if event is not None:
            event.set()

    def _output_bytes(self, out: dict[str, Any], key: str) -> bytes:
        value = out.get(key)
        if isinstance(value, bytearray):
            return bytes(value)
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            return value.encode("utf-8", errors="replace")
        return b""

    def _command_exists(self, pid: str) -> bool:
        return pid in self._bg_processes or pid in self._bg_outputs or pid in self._bg_meta or pid in self._bg_logs

    def _local_command_access_allowed(self, pid: str) -> bool:
        """Return whether the current caller may use this handler's memory fallback."""
        if not self._command_exists(pid):
            return False

        meta = self._bg_meta.get(pid) or {}
        owner_user_id = meta.get("owner_user_id")
        current_user_id = self._context_user_id()
        if owner_user_id in (None, ""):
            # Preserve handler-local compatibility only for explicitly ownerless,
            # no-context internal calls. An authenticated caller must never inherit
            # an unowned memory command.
            return current_user_id is None
        return current_user_id is not None and str(owner_user_id) == current_user_id

    def _is_command_running(self, pid: str) -> bool:
        proc = self._bg_processes.get(pid)
        return proc is not None and proc.returncode is None

    def _command_state(self, pid: str) -> str:
        if not self._command_exists(pid):
            return "not_found"
        if self._is_command_running(pid):
            return "running"
        meta = self._bg_meta.get(pid, {})
        stored = str(meta.get("status") or "").strip().lower()
        if stored in SHELL_RESULT_STATUS_SET:
            return stored
        terminated_by_user = bool(meta.get("terminated_by_user"))
        timed_out = bool(meta.get("timed_out"))
        return self._derive_terminal_status(
            exit_code=self._get_exit_code(pid),
            command_text=str(meta.get("command_text") or ""),
            platform=str(meta.get("platform") or sys.platform),
            stderr_text=self._output_bytes(self._bg_outputs.get(pid, {}), "stderr"),
            terminated_by_user=terminated_by_user,
            timed_out=timed_out,
        )

    def _get_exit_code(self, pid: str) -> int | None:
        out = self._bg_outputs.get(pid, {})
        exit_code = out.get("exit_code")
        if exit_code is not None:
            return exit_code

        logs = self._bg_logs.get(pid)
        if logs:
            log_exit = logs.get("exit_code")
            if log_exit is not None:
                return log_exit

        proc = self._bg_processes.get(pid)
        if proc is not None and proc.returncode is not None:
            return proc.returncode
        return None

    @staticmethod
    def _summarize_failure_message(stdout_text: str, stderr_text: str, exit_code: int | None) -> str:
        first_line = first_failure_evidence_line(stdout_text=stdout_text, stderr_text=stderr_text)
        if first_line:
            if len(first_line) > 500:
                return " ".join(truncate_text_middle(first_line, max_chars=500).split())
            return first_line
        if exit_code is None:
            return "Command failed"
        return f"Command exited with code {exit_code}"

    @staticmethod
    def _resolve_command_success(
        *,
        status: str,
        exit_code: int | None,
        command_text: str | None = None,
        platform: str | None = None,
        stderr_text: str | bytes | None = None,
        terminated_by_user: bool = False,
    ) -> bool:
        return resolve_shell_command_success(
            status=status,
            exit_code=exit_code,
            command_text=command_text,
            platform=platform,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
        )

    @staticmethod
    def _ensure_failure_stderr_text(
        stderr_text: str,
        *,
        stdout_text: str,
        exit_code: int | None,
    ) -> str:
        """
        Preserve stderr stream ownership for non-zero exits.

        Failure summaries belong in error/process_error fields.  Synthesizing stderr
        from stdout makes stdout-only failures look like they wrote to stderr and
        breaks downstream evidence routing.
        """
        _ = stdout_text
        if exit_code in (None, 0):
            return stderr_text
        return stderr_text if (stderr_text or "").strip() else ""

    @staticmethod
    def _annotate_user_terminated_result(payload: dict[str, Any]) -> dict[str, Any]:
        payload["terminated"] = True
        payload["exit_reason"] = "user_terminate"
        return payload

    @staticmethod
    def _public_exit_code_for_status(status: str, exit_code: int | None) -> int | None:
        """Hide supervisor termination codes that are not subprocess business exits."""
        return None if str(status or "").strip().lower() == "timeout" else exit_code

    def _process_error_for_status(
        self,
        *,
        status: str,
        exit_code: int | None,
        stdout_text: str,
        stderr_text: str,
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
            return {
                "kind": "non_zero_exit",
                "message": self._summarize_failure_message(stdout_text, stderr_text, exit_code),
                "exit_code": exit_code,
            }
        return None

    @staticmethod
    def _dependency_recovery_for_execution(
        *,
        stderr_text: str,
        execution_state: dict[str, Any],
        effective_cwd: str | None,
    ) -> dict[str, Any] | None:
        return build_python_dependency_recovery(
            stderr_text=stderr_text,
            command_exit_code=execution_state.get("exit_code"),
            execution_language=execution_state.get("execution_language"),
            interpreter_reference=execution_state.get("interpreter_reference"),
            interpreter_executable=execution_state.get("interpreter_executable"),
            effective_cwd=effective_cwd,
        )

    def _build_status_response(self, pid: str) -> dict[str, Any]:
        if not self._command_exists(pid):
            return self._omit_none_fields({
                "command_id": pid,
                "status": "not_found",
                "error": "Command not found",
                "error_code": "command_not_found",
                "hint": "Use the command_id returned by shell(action='run', background=true). The command may also have expired from retention.",
                "tool_error": "Command not found",
                "process_error": None,
                "success": False,
                "durability_mode": "memory_compat",
            })

        out = self._bg_outputs.get(pid, {})
        meta = self._bg_meta.get(pid, {})

        stdout_bytes = self._output_bytes(out, "stdout")
        stderr_bytes = self._output_bytes(out, "stderr")

        encoding_hint = str(out.get("encoding_hint") or meta.get("encoding_hint") or "utf-8")
        profile = str(out.get("profile") or meta.get("profile") or "posix")
        platform = str(out.get("platform") or meta.get("platform") or sys.platform)

        decode_encoding = _choose_decoding_encoding(stdout_bytes, encoding_hint, profile, platform)
        stderr_encoding = _choose_decoding_encoding(stderr_bytes, encoding_hint, profile, platform)
        stdout_text = stdout_bytes.decode(decode_encoding, errors="replace")
        stderr_text = stderr_bytes.decode(stderr_encoding, errors="replace")
        stderr_assessment = assess_shell_stderr(stderr_text)
        stderr_text = stderr_assessment.text
        raw_exit_code = self._get_exit_code(pid)
        status = self._command_state(pid)
        exit_code = self._public_exit_code_for_status(status, raw_exit_code)
        terminated_by_user = bool(meta.get("terminated_by_user"))
        command_text = str(out.get("command_text") or meta.get("command_text") or "")
        if status == "failed" and not terminated_by_user:
            stderr_text = self._ensure_failure_stderr_text(
                stderr_text,
                stdout_text=stdout_text,
                exit_code=exit_code,
            )
        process_error = self._process_error_for_status(
            status=status,
            exit_code=exit_code,
            stdout_text=stdout_text,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
        )
        command_success = self._resolve_command_success(
            status=status,
            exit_code=exit_code,
            command_text=command_text,
            platform=platform,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
        )
        semantic_exit = interpret_shell_exit(
            command_text=command_text,
            exit_code=exit_code,
            platform=platform,
            stderr_text=stderr_text,
        )

        result: dict[str, Any] = {
            "command_id": pid,
            "status": status,
            "exit_code": exit_code,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "profile": profile,
            "platform": platform,
            "encoding": decode_encoding,
            "encoding_hint": encoding_hint,
            "encoding_fallback_used": decode_encoding != encoding_hint,
            "requested_cwd": out.get("requested_cwd") or meta.get("requested_cwd"),
            "effective_cwd": out.get("effective_cwd") or meta.get("effective_cwd"),
            "error": None,
            "tool_error": None,
            "process_error": process_error,
            "success": True,
            "ok": True,
            "command_success": command_success,
            "durability_mode": self._durability_mode_for_command(pid),
            "timeout": True if status == "timeout" else None,
            "timeout_seconds": meta.get("timeout_seconds") or out.get("timeout_seconds"),
        }
        if semantic_exit is not None:
            result["return_code_interpretation"] = semantic_exit.interpretation
            result["semantic_exit"] = semantic_exit.as_output_dict()
        if stderr_assessment.noise_filtered:
            result["stderr_noise_filtered"] = True
        if stderr_assessment.error_signal:
            result["stderr_contains_error_signal"] = True
            result["stderr_error_hint"] = stderr_assessment.error_hint
        if status == "failed" and not terminated_by_user:
            execution_state = dict(meta)
            execution_state.update(out)
            dependency_recovery = self._dependency_recovery_for_execution(
                stderr_text=stderr_text,
                execution_state=execution_state,
                effective_cwd=result.get("effective_cwd"),
            )
            if dependency_recovery is not None:
                result["dependency_recovery"] = dependency_recovery
            interpreter_executable = out.get("interpreter_executable") or meta.get("interpreter_executable")
            if isinstance(interpreter_executable, str) and interpreter_executable:
                result["interpreter_executable"] = interpreter_executable

        command_hint = out.get("command_hint") or meta.get("command_hint")
        if command_hint:
            result["command_hint"] = command_hint
        live_watch = self._bg_output_watches.get(pid)
        output_watch = live_watch.summary() if live_watch is not None else meta.get("output_watch")
        if isinstance(output_watch, dict):
            result["output_watch"] = dict(output_watch)
        result.update(self._command_runtime_payload(pid))
        if status in SHELL_FINAL_STATUS_SET:
            result = self._apply_visual_output_payload(
                result,
                stdout_bytes=stdout_bytes,
                stdout_text=stdout_text,
                effective_cwd=result.get("effective_cwd") or out.get("effective_cwd") or meta.get("effective_cwd"),
            )
        shell_ui = result.get("shell_ui") if isinstance(result.get("shell_ui"), dict) else None
        if shell_ui is not None:
            build_shell_diff_evidence(
                command=command_text,
                stdout_text=stdout_text,
                stdout_truncated=False,
                shell_ui=shell_ui,
            )
        if terminated_by_user or status == "terminated":
            self._annotate_user_terminated_result(result)
        return self._omit_none_fields(result)

    def _build_status_response_from_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        command_id = str(snapshot.get("command_id") or "")
        status = str(snapshot.get("status") or "not_found")
        if status == "not_found":
            return self._omit_none_fields({
                "command_id": command_id,
                "status": "not_found",
                "error": "Command not found",
                "error_code": "command_not_found",
                "hint": "Use the command_id returned by shell(action='run', background=true). The command may also have expired from retention.",
                "tool_error": "Command not found",
                "process_error": None,
                "success": False,
                "ok": False,
                "command_success": False,
                "durability_mode": str(snapshot.get("durability_mode") or "ledger"),
            })

        stdout_text = str(snapshot.get("stdout_tail") or "")
        stderr_text = str(snapshot.get("stderr_tail") or "")
        profile = str(snapshot.get("profile") or "posix")
        platform = str(snapshot.get("platform") or sys.platform)
        command_text = str(snapshot.get("command_text") or "")
        encoding_hint = str(snapshot.get("encoding_hint") or "utf-8")
        stderr_assessment = assess_shell_stderr(stderr_text)
        stderr_text = stderr_assessment.text
        raw_exit_code = snapshot.get("exit_code")
        exit_code = self._public_exit_code_for_status(
            status,
            raw_exit_code if isinstance(raw_exit_code, int) else None,
        )
        terminated_by_user = bool(snapshot.get("terminated_by_user"))
        if status == "failed" and not terminated_by_user:
            stderr_text = self._ensure_failure_stderr_text(
                stderr_text,
                stdout_text=stdout_text,
                exit_code=exit_code if isinstance(exit_code, int) else None,
            )
        process_error = self._process_error_for_status(
            status=status,
            exit_code=exit_code if isinstance(exit_code, int) else None,
            stdout_text=stdout_text,
            stderr_text=stderr_text,
            terminated_by_user=terminated_by_user,
        )
        result: dict[str, Any] = {
            "command_id": command_id,
            "status": status,
            "exit_code": exit_code,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "profile": profile,
            "platform": platform,
            "encoding": encoding_hint,
            "encoding_hint": encoding_hint,
            "encoding_fallback_used": False,
            "error": None,
            "tool_error": None,
            "process_error": process_error,
            "success": True,
            "ok": True,
            "command_success": self._resolve_command_success(
                status=status,
                exit_code=exit_code if isinstance(exit_code, int) else None,
                command_text=command_text,
                platform=platform,
                stderr_text=stderr_text,
                terminated_by_user=terminated_by_user,
            ),
            "durability_mode": str(snapshot.get("durability_mode") or "ledger"),
            "timeout": True if status == "timeout" else None,
        }
        semantic_exit = interpret_shell_exit(
            command_text=command_text,
            exit_code=exit_code if isinstance(exit_code, int) else None,
            platform=platform,
            stderr_text=stderr_text,
        )
        if semantic_exit is not None:
            result["return_code_interpretation"] = semantic_exit.interpretation
            result["semantic_exit"] = semantic_exit.as_output_dict()
        if stderr_assessment.noise_filtered:
            result["stderr_noise_filtered"] = True
        if stderr_assessment.error_signal:
            result["stderr_contains_error_signal"] = True
            result["stderr_error_hint"] = stderr_assessment.error_hint
        if status == "failed" and not terminated_by_user:
            dependency_recovery = self._dependency_recovery_for_execution(
                stderr_text=stderr_text,
                execution_state=snapshot,
                effective_cwd=snapshot.get("effective_cwd"),
            )
            if dependency_recovery is not None:
                result["dependency_recovery"] = dependency_recovery
            interpreter_executable = snapshot.get("interpreter_executable")
            if isinstance(interpreter_executable, str) and interpreter_executable:
                result["interpreter_executable"] = interpreter_executable
        result.update(self._snapshot_runtime_payload(snapshot))
        if status in SHELL_FINAL_STATUS_SET:
            result = self._apply_visual_output_payload(
                result,
                stdout_bytes=None,
                stdout_text=stdout_text,
                effective_cwd=result.get("effective_cwd") or snapshot.get("effective_cwd"),
            )
        shell_ui = result.get("shell_ui") if isinstance(result.get("shell_ui"), dict) else None
        if shell_ui is not None:
            build_shell_diff_evidence(
                command=command_text,
                stdout_text=stdout_text,
                stdout_truncated=True,
                shell_ui=shell_ui,
            )
        if terminated_by_user or status == "terminated":
            self._annotate_user_terminated_result(result)
        return self._omit_none_fields(result)

    def _read_command_logs(
        self,
        pid: str,
        cursor: int | None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, bool, dict[str, Any]]:
        state = self._bg_logs.get(pid)
        if state is None:
            return [], cursor or 0, False, {
                "mode": "none",
                "requested_cursor": cursor,
                "available_count": 0,
                "returned_count": 0,
                "start_seq": None,
                "end_seq": None,
                "dropped_head_count": 0,
                "dropped_tail_count": 0,
            }

        entries: list[dict[str, Any]] = state.get("entries", [])
        base_seq = int(state.get("base_seq", 0))
        seq_next = int(state.get("seq_next", 0))

        if cursor is None:
            effective_cursor = max(base_seq, seq_next - limit)
            read_mode = "tail"
        else:
            effective_cursor = max(cursor, base_seq)
            read_mode = "cursor"

        if effective_cursor >= seq_next:
            truncated = bool(
                state.get("truncated", False)
                or (cursor is not None and cursor < base_seq)
                or (cursor is None and state.get("truncated", False))
            )
            return [], effective_cursor, truncated, {
                "mode": read_mode,
                "requested_cursor": cursor,
                "available_count": max(seq_next - base_seq, 0),
                "returned_count": 0,
                "start_seq": None,
                "end_seq": None,
                "dropped_head_count": 0,
                "dropped_tail_count": 0,
            }

        start_idx = effective_cursor - base_seq
        sliced = entries[start_idx : start_idx + limit]
        cursor_next = sliced[-1]["seq"] + 1 if sliced else effective_cursor

        start_seq = sliced[0]["seq"] if sliced else None
        end_seq = sliced[-1]["seq"] if sliced else None
        returned_count = len(sliced)
        dropped_head_count = max(start_idx, 0) if read_mode == "tail" else max(effective_cursor - base_seq, 0)
        dropped_tail_count = max(len(entries) - (start_idx + returned_count), 0)
        truncated = bool(
            state.get("truncated", False)
            or (cursor is not None and cursor < base_seq)
            or returned_count < (seq_next - effective_cursor)
        )

        return sliced, cursor_next, truncated, {
            "mode": read_mode,
            "requested_cursor": cursor,
            "available_count": max(seq_next - base_seq, 0),
            "returned_count": returned_count,
            "start_seq": start_seq,
            "end_seq": end_seq,
            "dropped_head_count": dropped_head_count,
            "dropped_tail_count": dropped_tail_count,
        }

    def _has_logs_since(self, pid: str, cursor: int) -> bool:
        state = self._bg_logs.get(pid)
        if state is None:
            return False
        base_seq = int(state.get("base_seq", 0))
        seq_next = int(state.get("seq_next", 0))
        return seq_next > max(cursor, base_seq)

    async def _wait_for_log_update(self, pid: str, cursor: int, wait_ms: int) -> None:
        if wait_ms <= 0 or not self._is_command_running(pid):
            return

        event = self._bg_events.get(pid)
        if event is None:
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + (wait_ms / 1000)

        while True:
            if self._has_logs_since(pid, cursor) or not self._is_command_running(pid):
                return

            remaining = deadline - loop.time()
            if remaining <= 0:
                return

            event.clear()
            if self._has_logs_since(pid, cursor) or not self._is_command_running(pid):
                return

            try:
                await asyncio.wait_for(event.wait(), timeout=remaining)
            except TimeoutError:
                return

    async def _await_monitor_completion(self, pid: str, timeout_seconds: float) -> None:
        if timeout_seconds <= 0:
            return

        task = self._bg_monitor_tasks.get(pid)
        if task is None or task.done():
            return

        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout_seconds)
        except TimeoutError:
            return
        except Exception:
            return

    def _tracked_command_ids(self) -> set[str]:
        return (
            set(self._bg_processes.keys())
            | set(self._bg_outputs.keys())
            | set(self._bg_meta.keys())
            | set(self._bg_logs.keys())
            | set(self._bg_events.keys())
            | set(self._bg_monitor_tasks.keys())
        )

    def _drop_command(self, pid: str) -> None:
        task = self._bg_monitor_tasks.get(pid)
        if task is not None and not task.done():
            return

        self._bg_processes.pop(pid, None)
        self._bg_outputs.pop(pid, None)
        self._bg_meta.pop(pid, None)
        self._bg_logs.pop(pid, None)
        self._bg_events.pop(pid, None)
        self._bg_monitor_tasks.pop(pid, None)

    def _command_finished_at(self, pid: str) -> float | None:
        meta = self._bg_meta.get(pid, {})
        finished_at = meta.get("finished_at")
        if isinstance(finished_at, (int, float)):
            return float(finished_at)

        out = self._bg_outputs.get(pid, {})
        completed_at = out.get("completed_at")
        if isinstance(completed_at, (int, float)):
            return float(completed_at)

        if not self._is_command_running(pid) and self._command_exists(pid):
            return float(time.time())
        return None

    def _cleanup_stale_commands(self) -> None:
        now = time.time()
        expired: list[str] = []

        for pid in self._tracked_command_ids():
            if self._is_command_running(pid):
                continue

            finished_at = self._command_finished_at(pid)
            if finished_at is None:
                continue

            meta = self._bg_meta.setdefault(pid, {})
            meta.setdefault("finished_at", finished_at)
            if now - finished_at >= self._retention_seconds:
                expired.append(pid)

        for pid in expired:
            self._drop_command(pid)

    def _enforce_memory_limits(self) -> None:
        self._cleanup_stale_commands()
        tracked = list(self._tracked_command_ids())
        if len(tracked) <= self._max_commands_in_memory:
            return

        finished_candidates: list[tuple[float, str]] = []
        for pid in tracked:
            if self._is_command_running(pid):
                continue
            finished_at = self._command_finished_at(pid)
            if finished_at is None:
                continue
            finished_candidates.append((finished_at, pid))

        finished_candidates.sort(key=lambda item: item[0])
        for _, pid in finished_candidates:
            if len(self._tracked_command_ids()) <= self._max_commands_in_memory:
                break
            self._drop_command(pid)
