"""
TerminalHandler - Native handler for persistent terminal sessions.

Provides UTCP tool interface to TerminalRuntimeService.
Actions: spawn, send, send_key, read, close, list, resize, export_buffer
"""

import asyncio
import json
import logging
import os
import re
import shlex
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.runtime import service_ports
from kait_os_main.services.terminal import (
    TerminalConfig,
    TerminalRuntimeService,
    get_terminal_runtime,
    TerminalCapacityError,
    TerminalSpawnError,
)
from kait_os_main.services.terminal.ansi_parser import ANSIParser, ANSIMode
from kait_os_main.services.terminal.input_normalizer import normalize_terminal_send_request, resolve_terminal_key_input
from kait_os_main.services.terminal.session_spawn import (
    normalize_terminal_shell_mode,
    resolve_shell_candidates,
    terminal_shell_mode_default_boot_wait_ms,
)

from ..base import BaseHandler, HandlerContext
from .command_runner_profile import _is_path_allowed
from .shell_validation import detect_external_gui_surface_launch

logger = logging.getLogger(__name__)


def _resolve_max_wait_ms() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_MAX_WAIT_MS", "300000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 300000
    return max(1000, min(parsed, 300000))


def _hide_ps_continuation_prompt_enabled() -> bool:
    raw_value = str(os.getenv("KAIT_TERMINAL_HIDE_PS_CONTINUATION_PROMPT", "1")).strip().lower()
    return raw_value in {"1", "true", "yes", "on"}


def _powershell_heredoc_guard_enabled() -> bool:
    raw_value = str(os.getenv("KAIT_TERMINAL_GUARD_POWERSHELL_HEREDOC", "1")).strip().lower()
    return raw_value in {"1", "true", "yes", "on"}


def _resolve_max_read_lines() -> int:
    raw_value = os.getenv("KAIT_TERMINAL_MAX_READ_LINES", "10000")
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return 10000
    return max(0, min(parsed, 100000))


class TerminalHandler(BaseHandler):
    """
    Handler for persistent terminal sessions.

    Unlike CLI handler which runs single commands, this provides:
    - Persistent shell sessions
    - Real-time output streaming
    - Reconnection support
    - Multiple terminal management
    """

    PROVIDER_TYPES = {"terminal"}
    CATEGORY = "simple"  # Stateless handler, uses singleton service
    _MAX_WAIT_MS = _resolve_max_wait_ms()
    _MAX_READ_LINES = _resolve_max_read_lines()
    _DEFAULT_COLS = 120
    _DEFAULT_ROWS = 40
    _MIN_COLS = 10
    _MAX_COLS = 500
    _MIN_ROWS = 5
    _MAX_ROWS = 200
    _SPAWN_BOOT_DRAIN_WAIT_MS = 3000
    _READ_AFTER_SEND_MAX_POLLS = 256
    _READ_AFTER_SEND_FOLLOWUP_WAIT_MS = 250
    _READ_AFTER_SEND_IDLE_GRACE_MS = 1500
    _TERMINAL_STATE_CACHE_MAX = 2048
    _TUI_MODE_MARKERS = (
        ("insert", re.compile(r"(?i)\b(insert|--\s*insert\s*--|INSERT)\b")),
        ("normal", re.compile(r"(?i)\b(normal|--\s*normal\s*--|NORMAL)\b")),
        ("shell", re.compile(r"(?i)\b(shell mode|shell command|command mode|powershell|cmd\.exe|not recognized as)\b")),
        ("chat", re.compile(r"(?i)\b(chat|message|prompt|gemini|claude)\b")),
    )
    _TUI_APP_MARKERS = (
        ("gemini_cli", re.compile(r"(?i)\bgemini\b")),
        ("claude_code", re.compile(r"(?i)\bclaude\b")),
        ("vim_like_tui", re.compile(r"(?i)\b(insert|normal|vim)\b")),
    )
    _ACTION_ALLOWED_FIELDS: dict[str, set[str]] = {
        "spawn": {
            "action",
            "shell",
            "shell_mode",
            "working_directory",
            "cols",
            "rows",
            "ansi_mode",
            "drain_spawn_output",
            "boot_wait_ms",
            "response_mode",
        },
        "send": {
            "action",
            "terminal_id",
            "input",
            "hex_input",
            "raw_mode",
            "add_newline",
            "read_after_send",
            "offset",
            "reset_cursor",
            "wait_ms",
            "ansi_mode",
            "collect_until",
            "response_mode",
        },
        "send_key": {
            "action",
            "terminal_id",
            "key",
            "repeat",
            "read_after_send",
            "offset",
            "reset_cursor",
            "wait_ms",
            "ansi_mode",
            "collect_until",
            "response_mode",
        },
        "read": {"action", "terminal_id", "offset", "reset_cursor", "wait_ms", "ansi_mode", "response_mode"},
        "close": {"action", "terminal_id", "force"},
        "list": {"action", "view"},
        "resize": {"action", "terminal_id", "cols", "rows"},
        "export_buffer": {"action", "terminal_id", "capture_path", "overwrite_capture", "ansi_mode", "response_mode"},
    }
    _ACTION_REQUIRED_FIELDS: dict[str, set[str]] = {
        "send": {"terminal_id"},
        "send_key": {"terminal_id", "key"},
        "read": {"terminal_id"},
        "close": {"terminal_id"},
        "resize": {"terminal_id"},
        "export_buffer": {"terminal_id", "capture_path"},
    }
    _COLLECT_UNTIL_MODES = {"timeout", "prompt_or_timeout"}
    _GENERIC_SHELL_IDENTITIES = frozenset({"cmd", "powershell", "bash", "sh", "zsh", "wsl"})
    _POWERSHELL_BASH_HEREDOC_PATTERN = re.compile(
        r"(?m)(?:^|[\s;|&()])<<-?\s*(?:'[^'\r\n]+'|\"[^\"\r\n]+\"|[A-Za-z_][A-Za-z0-9_]*)"
    )

    def __init__(self, timeout_seconds: int = 120):
        super().__init__(timeout_seconds=timeout_seconds)
        self._MAX_WAIT_MS = _resolve_max_wait_ms()
        self._MAX_READ_LINES = _resolve_max_read_lines()
        self._runtime: TerminalRuntimeService | None = None
        self._ansi_parser = ANSIParser()
        self._terminal_offsets: dict[str, int] = {}
        self._terminal_send_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._list_snapshot_cache: dict[str, str] = {}
        self._terminal_state_cache: dict[str, dict[str, Any]] = {}
        self._terminal_interaction_state: dict[str, dict[str, Any]] = {}

    @property
    def runtime(self) -> TerminalRuntimeService:
        """Get terminal runtime service (lazy init)."""
        if self._runtime is None:
            self._runtime = get_terminal_runtime()
        return self._runtime

    @staticmethod
    def _terminal_cursor_key(user_id: UUID, terminal_id: UUID) -> str:
        return f"{user_id}:{terminal_id}"

    def _remember_offset(self, user_id: UUID, terminal_id: UUID, offset: int) -> None:
        self._terminal_offsets[self._terminal_cursor_key(user_id, terminal_id)] = max(0, int(offset))

    def _clear_offset(self, user_id: UUID, terminal_id: UUID) -> None:
        self._terminal_offsets.pop(self._terminal_cursor_key(user_id, terminal_id), None)

    def _clear_offset_by_terminal(self, terminal_id: UUID) -> None:
        suffix = f":{terminal_id}"
        delete_keys = [key for key in self._terminal_offsets if key.endswith(suffix)]
        for key in delete_keys:
            self._terminal_offsets.pop(key, None)

    def _terminal_send_lock(self, terminal_id: UUID) -> asyncio.Lock:
        return self._terminal_send_locks[str(terminal_id)]

    @staticmethod
    def _terminal_state_key(user_id: UUID, terminal_id: UUID) -> str:
        return f"{user_id}:{terminal_id}"

    @staticmethod
    def _has_non_ascii_text(value: str) -> bool:
        return any(ord(char) > 0x7F for char in str(value or ""))

    @staticmethod
    def _looks_like_shell_command_text(value: str) -> bool:
        text = str(value or "").strip()
        if not text:
            return False
        first = text.split()[0].lower() if text.split() else ""
        if first in {"cd", "dir", "ls", "pwd", "echo", "set", "python", "py", "node", "npm", "npx", "git", "where", "which", "type", "cat"}:
            return True
        if re.search(r"[;&|<>]", text):
            return True
        if re.match(r"^[A-Za-z]:[\\/]", text):
            return True
        return False

    def _detect_interaction_state_from_text(self, text: str) -> dict[str, Any] | None:
        source = str(text or "")
        if not source.strip():
            return None
        active_app = "unknown"
        for app, pattern in self._TUI_APP_MARKERS:
            if pattern.search(source):
                active_app = app
                break
        interaction_mode = "unknown"
        mode_confidence = "low"
        for mode, pattern in self._TUI_MODE_MARKERS:
            if pattern.search(source):
                interaction_mode = mode
                mode_confidence = "medium" if mode in {"chat", "shell"} else "high"
                break
        if active_app == "unknown" and interaction_mode == "unknown":
            return None
        return {
            "active_app": active_app,
            "interaction_mode": interaction_mode,
            "mode_confidence": mode_confidence,
        }

    def _remember_interaction_state(
        self,
        user_id: UUID,
        terminal_id: UUID,
        *,
        output: str | None = None,
        explicit: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = self._terminal_state_key(user_id, terminal_id)
        state = dict(self._terminal_interaction_state.get(key) or {})
        if explicit:
            state.update({k: v for k, v in explicit.items() if v is not None})
        detected = self._detect_interaction_state_from_text(output or "")
        if detected:
            state.update(detected)
        if not state:
            state = {"active_app": "unknown", "interaction_mode": "unknown", "mode_confidence": "low"}
        state.setdefault("active_app", "unknown")
        state.setdefault("interaction_mode", "unknown")
        state.setdefault("mode_confidence", "low")
        state["updated_at"] = time.time()
        self._terminal_interaction_state[key] = state
        return dict(state)

    def _current_interaction_state(self, user_id: UUID, terminal_id: UUID) -> dict[str, Any]:
        key = self._terminal_state_key(user_id, terminal_id)
        state = dict(self._terminal_interaction_state.get(key) or {})
        if not state:
            return {"active_app": "unknown", "interaction_mode": "unknown", "mode_confidence": "low"}
        state.setdefault("active_app", "unknown")
        state.setdefault("interaction_mode", "unknown")
        state.setdefault("mode_confidence", "low")
        return state

    def _preflight_terminal_text_input(
        self,
        *,
        user_id: UUID,
        terminal_id: UUID,
        text: str,
        raw_mode: bool,
    ) -> dict[str, Any] | None:
        if raw_mode or not self._has_non_ascii_text(text):
            return None
        if self._looks_like_shell_command_text(text):
            return None
        state = self._current_interaction_state(user_id, terminal_id)
        mode = str(state.get("interaction_mode") or "unknown")
        if mode in {"chat", "insert"}:
            return None
        message = (
            "Non-ASCII terminal text input is blocked because the current terminal interaction mode "
            f"is {mode!r}; this may execute chat text as a shell/TUI command. "
            "Confirm/switch the TUI to chat or insert mode, or use raw_mode=true only when raw PTY input is intended."
        )
        return self._terminal_error_payload(
            message,
            error_code="terminal_text_mode_uncertain",
            action="send",
            terminal_id=terminal_id,
            interaction_state=state,
            hint="Send Esc/i or the app-specific mode switch first, then retry the text input when interaction_mode is chat/insert.",
        )

    def _remember_terminal_state(
        self,
        user_id: UUID,
        terminal_id: UUID,
        *,
        status: Any | None = None,
        is_alive: Any | None = None,
        session_ttl_ms: Any | None = None,
        expires_in_ms: Any | None = None,
        possible_reason: str | None = None,
    ) -> None:
        key = self._terminal_state_key(user_id, terminal_id)
        entry = dict(self._terminal_state_cache.get(key) or {})
        entry["terminal_id"] = str(terminal_id)
        entry["last_seen_at"] = time.time()
        status_value = self._coerce_terminal_status_value(status, fallback="")
        if status_value:
            entry["last_known_status"] = status_value
        if isinstance(is_alive, bool):
            entry["last_known_is_alive"] = is_alive
        if isinstance(session_ttl_ms, int) and not isinstance(session_ttl_ms, bool):
            entry["session_ttl_ms"] = max(0, session_ttl_ms)
        if isinstance(expires_in_ms, int) and not isinstance(expires_in_ms, bool):
            entry["expires_in_ms"] = max(0, expires_in_ms)
        if isinstance(possible_reason, str) and possible_reason.strip():
            entry["possible_reason"] = possible_reason.strip().lower()
        self._terminal_state_cache[key] = entry
        if len(self._terminal_state_cache) > self._TERMINAL_STATE_CACHE_MAX:
            oldest_key = min(
                self._terminal_state_cache,
                key=lambda item: float(self._terminal_state_cache[item].get("last_seen_at", 0.0) or 0.0),
            )
            self._terminal_state_cache.pop(oldest_key, None)

    def _remember_terminal_session(self, user_id: UUID, terminal_id: UUID, session: Any | None) -> None:
        if session is None:
            return
        self._remember_terminal_state(
            user_id,
            terminal_id,
            status=self._derive_running_status(session),
            is_alive=bool(getattr(session, "is_alive", False)),
            session_ttl_ms=self._runtime_terminal_ttl_ms(),
            expires_in_ms=self._runtime_expires_in_ms(last_activity=getattr(session, "last_activity", None)),
        )

    def _remember_terminal_listing(self, user_id: UUID, terminals: list[dict[str, Any]]) -> None:
        for item in terminals:
            terminal_id_raw = item.get("terminal_id")
            try:
                terminal_id = UUID(str(terminal_id_raw))
            except (TypeError, ValueError):
                continue
            possible_reason = None
            if self._coerce_terminal_status_value(item.get("status"), fallback="") == "expired":
                possible_reason = "expired_or_evicted"
            self._remember_terminal_state(
                user_id,
                terminal_id,
                status=item.get("status"),
                is_alive=item.get("is_alive"),
                session_ttl_ms=item.get("session_ttl_ms"),
                expires_in_ms=item.get("expires_in_ms"),
                possible_reason=possible_reason,
            )

    @staticmethod
    def _terminal_error_payload(
        message: str,
        *,
        error_code: str,
        action: str | None = None,
        terminal_id: UUID | str | None = None,
        hint: str | None = None,
        retry_guidance: list[str] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": message,
            "error_code": error_code,
            "error_message": message,
            "success": False,
        }
        if action:
            payload["action"] = action
        if terminal_id is not None:
            payload["terminal_id"] = str(terminal_id)
        if hint:
            payload["hint"] = hint
        if retry_guidance:
            payload["retry_guidance"] = retry_guidance
        for key, value in extra.items():
            if value is not None:
                payload[key] = value
        return payload

    def _terminal_not_found_payload(self, *, action: str, user_id: UUID, terminal_id: UUID) -> dict[str, Any]:
        cached = dict(self._terminal_state_cache.get(self._terminal_state_key(user_id, terminal_id)) or {})
        last_known_status = self._coerce_terminal_status_value(cached.get("last_known_status"), fallback="")
        possible_reason = str(cached.get("possible_reason") or "").strip().lower()
        if not possible_reason:
            if last_known_status in {"running", "pending", "expired"}:
                possible_reason = "expired_or_evicted"
            elif last_known_status in {"completed", "terminated"}:
                possible_reason = "closed_or_completed"
            else:
                possible_reason = "expired_or_evicted"

        payload: dict[str, Any] = {
            "error": "Terminal session no longer exists",
            "error_code": "terminal_not_found",
            "error_message": "Terminal session no longer exists",
            "terminal_id": str(terminal_id),
            "action": action,
            "possible_reason": possible_reason,
            "retry_guidance": [
                "Call action=list to inspect active terminal sessions.",
                "Respawn a terminal if the session has expired or was evicted.",
            ],
            "success": False,
        }
        if last_known_status:
            payload["last_known_status"] = last_known_status
        if isinstance(cached.get("last_known_is_alive"), bool):
            payload["last_known_is_alive"] = bool(cached["last_known_is_alive"])
        if isinstance(cached.get("session_ttl_ms"), int) and not isinstance(cached.get("session_ttl_ms"), bool):
            payload["session_ttl_ms"] = int(cached["session_ttl_ms"])
        if isinstance(cached.get("expires_in_ms"), int) and not isinstance(cached.get("expires_in_ms"), bool):
            payload["expires_in_ms"] = int(cached["expires_in_ms"])
        return payload

    def _resolve_effective_offset(
        self,
        args: dict[str, Any],
        *,
        user_id: UUID,
        terminal_id: UUID,
    ) -> tuple[int, str | None]:
        cursor_offset = self._terminal_offsets.get(self._terminal_cursor_key(user_id, terminal_id), 0)
        reset_cursor, reset_cursor_error = self._coerce_bool(
            args.get("reset_cursor", False),
            field="reset_cursor",
            default=False,
        )
        if reset_cursor_error:
            return 0, reset_cursor_error

        raw_offset = args.get("offset")
        if raw_offset is None:
            return (0 if reset_cursor else cursor_offset), None
        if isinstance(raw_offset, bool) or not isinstance(raw_offset, int):
            return 0, "offset must be an integer"
        if raw_offset < 0:
            return 0, "offset must be >= 0"
        if raw_offset < cursor_offset and not reset_cursor:
            return cursor_offset, None
        return raw_offset, None

    async def _resolve_send_snapshot_offset(
        self,
        args: dict[str, Any],
        *,
        user_id: UUID,
        terminal_id: UUID,
    ) -> tuple[int, int, str | None]:
        """Resolve send snapshot offset from the live tail unless replay is explicit."""
        reset_cursor, reset_cursor_error = self._coerce_bool(
            args.get("reset_cursor", False),
            field="reset_cursor",
            default=False,
        )
        if reset_cursor_error:
            return 0, 0, reset_cursor_error

        raw_offset = args.get("offset")
        if raw_offset is not None:
            if isinstance(raw_offset, bool) or not isinstance(raw_offset, int):
                return 0, 0, "offset must be an integer"
            if raw_offset < 0:
                return 0, 0, "offset must be >= 0"
        session = await self.runtime.get_terminal(terminal_id, user_id)
        cursor_offset = self._terminal_offsets.get(self._terminal_cursor_key(user_id, terminal_id), 0)
        live_tail_offset = max(
            cursor_offset,
            int(getattr(getattr(session, "output_buffer", None), "total_bytes_written", 0) or 0),
        )

        if raw_offset is None:
            return live_tail_offset, live_tail_offset, None
        if raw_offset < live_tail_offset and not reset_cursor:
            return live_tail_offset, live_tail_offset, None
        return raw_offset, live_tail_offset, None

    @staticmethod
    def _should_defer_prompt_match(*, current_offset: int, prompt_guard_offset: int) -> bool:
        """Ignore prompt matches that are fully contained in replayed historical bytes."""
        return current_offset <= prompt_guard_offset

    def _parse_wait_ms(self, args: dict[str, Any], *, default: int = 0) -> tuple[int, str | None]:
        raw_wait_ms = args.get("wait_ms", default)
        if raw_wait_ms is None:
            raw_wait_ms = default
        if isinstance(raw_wait_ms, bool) or not isinstance(raw_wait_ms, int):
            return 0, "wait_ms must be an integer"
        if raw_wait_ms < 0 or raw_wait_ms > self._MAX_WAIT_MS:
            return 0, f"wait_ms must be between 0 and {self._MAX_WAIT_MS}"
        return raw_wait_ms, None

    @staticmethod
    def _coerce_bool(
        value: Any,
        *,
        field: str,
        default: bool = False,
    ) -> tuple[bool, str | None]:
        if isinstance(value, bool):
            return value, None
        if value is None:
            return default, None
        return False, f"{field} must be a boolean"

    @staticmethod
    def _coerce_optional_int(
        value: Any,
        *,
        field: str,
        minimum: int,
        maximum: int,
        default: int,
    ) -> tuple[int, str | None]:
        if value is None:
            return default, None
        if isinstance(value, bool) or not isinstance(value, int):
            return default, f"{field} must be an integer"
        if value < minimum or value > maximum:
            return default, f"{field} must be between {minimum} and {maximum}"
        return value, None

    @staticmethod
    def _resolve_ansi_mode(value: Any) -> ANSIMode:
        candidate = str(value or ANSIMode.PLAIN_TEXT.value).strip().lower()
        if candidate == "plain":
            candidate = ANSIMode.PLAIN_TEXT.value
        try:
            return ANSIMode(candidate)
        except ValueError:
            return ANSIMode.PLAIN_TEXT

    def _build_action_validation_error(
        self,
        *,
        action: str,
        error_code: str,
        message: str,
        allowed_args: list[str] | None = None,
        unsupported_args: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "success": False,
            "error": message,
            "error_code": error_code,
            "action": action,
            "message": message,
        }
        if unsupported_args:
            payload["unsupported_args"] = unsupported_args
        if allowed_args:
            payload["allowed_args"] = allowed_args
        if error_code == "unsupported_arguments":
            payload["hint"] = "Send only allowed_args for this action."
            if allowed_args:
                allowed_str = ", ".join(allowed_args)
                message_with_allowed = f"{message} | allowed_args=[{allowed_str}]"
                payload["message"] = message_with_allowed
                payload["error"] = message_with_allowed
        return payload

    def _normalize_action_args(
        self,
        action: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        allowed = self._ACTION_ALLOWED_FIELDS.get(action)
        if allowed is None:
            return None, self._build_action_validation_error(
                action=action,
                error_code="unknown_action",
                message=f"Unknown action: {action}",
            )

        normalized_args = dict(args)

        extra_fields = sorted(set(normalized_args.keys()) - allowed)
        if extra_fields:
            logger.warning(
                "[TerminalHandler] rejected unsupported action fields action=%s unsupported_fields=%s",
                action,
                extra_fields,
            )
            return None, self._build_action_validation_error(
                action=action,
                error_code="unsupported_arguments",
                message=f"Unsupported arguments for action '{action}': {extra_fields}",
                allowed_args=sorted(allowed),
                unsupported_args=extra_fields,
            )

        required = self._ACTION_REQUIRED_FIELDS.get(action, set())
        missing = sorted(field for field in required if field not in normalized_args)
        if missing:
            return None, self._build_action_validation_error(
                action=action,
                error_code="missing_required_arguments",
                message=f"Missing required arguments for action '{action}': {missing}",
                allowed_args=sorted(allowed),
            )

        return normalized_args, None

    def _parse_collect_until(
        self,
        args: dict[str, Any],
        *,
        wait_ms: int,
    ) -> tuple[dict[str, Any], str | None]:
        raw_collect_until = args.get("collect_until")
        if raw_collect_until is None:
            return {
                "mode": "timeout",
                "timeout_ms": wait_ms,
                "prompt_regex": None,
            }, None

        if not isinstance(raw_collect_until, dict):
            return {}, "collect_until must be an object"

        allowed_keys = {"mode", "prompt_regex", "timeout_ms"}
        unknown_keys = sorted(set(raw_collect_until.keys()) - allowed_keys)
        if unknown_keys:
            return {}, f"collect_until has unsupported fields: {unknown_keys}"

        mode = str(raw_collect_until.get("mode", "prompt_or_timeout")).strip().lower()
        if mode not in self._COLLECT_UNTIL_MODES:
            return {}, f"collect_until.mode must be one of {sorted(self._COLLECT_UNTIL_MODES)}"

        timeout_raw = raw_collect_until.get("timeout_ms", wait_ms)
        if timeout_raw is None:
            timeout_raw = wait_ms
        if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, int):
            return {}, "collect_until.timeout_ms must be an integer"
        if timeout_raw < 0 or timeout_raw > self._MAX_WAIT_MS:
            return {}, f"collect_until.timeout_ms must be between 0 and {self._MAX_WAIT_MS}"

        prompt_regex = raw_collect_until.get("prompt_regex")
        if prompt_regex is not None and not isinstance(prompt_regex, str):
            return {}, "collect_until.prompt_regex must be a string"
        if mode == "prompt_or_timeout":
            prompt_regex = (prompt_regex or r"[^\r\n]*[>$#]\s*$").strip()
            if not prompt_regex:
                return {}, "collect_until.prompt_regex must not be empty for mode=prompt_or_timeout"
            try:
                re.compile(prompt_regex)
            except re.error:
                return {}, "collect_until.prompt_regex is invalid"
        else:
            prompt_regex = None

        return {
            "mode": mode,
            "timeout_ms": timeout_raw,
            "prompt_regex": prompt_regex,
        }, None

    @staticmethod
    def _decode_terminal_output_fallback(raw_data: bytes | str) -> str:
        if isinstance(raw_data, bytes):
            return TerminalHandler._strip_unsafe_control_chars(raw_data.decode("utf-8", errors="replace"))
        return TerminalHandler._strip_unsafe_control_chars(str(raw_data))

    @staticmethod
    def _strip_unsafe_control_chars(text: str) -> str:
        if not text:
            return ""
        allowed_controls = {"\r", "\n", "\t"}
        return "".join(
            char
            for char in str(text)
            if char in allowed_controls or unicodedata.category(char) != "Cc"
        )

    @staticmethod
    def _count_nonempty_lines(text: str) -> int:
        if not text:
            return 0
        return sum(1 for line in str(text).splitlines() if line.strip())

    def _build_render_projection_overflow(
        self,
        *,
        raw_data: bytes | str,
        rendered_output: str,
        parser_rows: int | None = None,
        reason: str = "rendered_viewport",
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        raw_text = self._decode_terminal_output_fallback(raw_data)
        raw_line_count = self._count_nonempty_lines(raw_text)
        rendered_line_count = self._count_nonempty_lines(rendered_output)
        if raw_line_count <= 0 or rendered_line_count <= 0:
            return None, None
        if raw_line_count <= rendered_line_count:
            return None, None

        projection_meta = {
            "reason": reason,
            "raw_line_count": raw_line_count,
            "rendered_line_count": rendered_line_count,
            "dropped_head_lines": raw_line_count - rendered_line_count,
            "dropped_tail_lines": 0,
        }
        viewport_rows = parser_rows if isinstance(parser_rows, int) and not isinstance(parser_rows, bool) else None
        if viewport_rows is None or raw_line_count <= max(0, viewport_rows):
            return None, projection_meta
        # Treat render projection as destructive overflow only when the rendered
        # result is actually viewport-bounded. Large outputs can differ by a
        # prompt/control/blank line while still returning the full meaningful
        # transcript; those differences belong in meta.render_projection, not
        # public overflow.truncated.
        if rendered_line_count > max(0, viewport_rows):
            return None, projection_meta

        overflow = {
            "truncated": True,
            "strategy": "tail",
            "reason": reason,
            "raw_line_count": raw_line_count,
            "rendered_line_count": rendered_line_count,
            "returned_lines": rendered_line_count,
            "dropped_head_lines": raw_line_count - rendered_line_count,
            "dropped_tail_lines": 0,
        }
        return overflow, projection_meta

    def _format_terminal_transcript(
        self,
        raw_data: bytes | str,
        ansi_mode: ANSIMode,
        *,
        session: Any | None = None,
    ) -> str:
        if ansi_mode != ANSIMode.PLAIN_TEXT:
            output, _ = self._format_terminal_output(raw_data, ansi_mode)
            return output

        if isinstance(raw_data, bytes):
            source_bytes = raw_data
        else:
            source_bytes = str(raw_data).encode("utf-8", errors="replace")

        try:
            parsed = self._ansi_parser.parse(source_bytes, ANSIMode.INTERPRETED)
        except Exception:
            logger.debug("Terminal transcript ANSI token parse failed; using decoded fallback", exc_info=True)
            output = self._decode_terminal_output_fallback(raw_data)
        else:
            if isinstance(parsed, list):
                text_parts: list[str] = []
                for token in parsed:
                    token_type = getattr(token, "type", "text")
                    content = getattr(token, "content", "")
                    if token_type == "text" and content:
                        text_parts.append(self._coerce_text(content))
                output = "".join(text_parts)
            elif isinstance(parsed, bytes):
                output = self._strip_unsafe_control_chars(parsed.decode("utf-8", errors="replace"))
            else:
                output = self._strip_unsafe_control_chars(str(parsed))

        output = output.replace("\r\n", "\n").replace("\r", "\n")
        if session is not None:
            output, _ = self._clean_plain_text_output(output, session=session)
        return output

    def _format_terminal_output(
        self,
        raw_data: bytes | str,
        ansi_mode: ANSIMode,
        *,
        parser_context_key: str | None = None,
        parser_offset: int | None = None,
        parser_columns: int | None = None,
        parser_rows: int | None = None,
    ) -> tuple[str, list[dict[str, Any]] | None]:
        if isinstance(raw_data, bytes):
            source_bytes = raw_data
        else:
            source_bytes = str(raw_data).encode("utf-8", errors="replace")

        try:
            parsed = self._ansi_parser.parse(
                source_bytes,
                ansi_mode,
                context_key=parser_context_key,
                columns=parser_columns,
                rows=parser_rows,
                offset=parser_offset,
            )
        except Exception as exc:
            if parser_context_key and ansi_mode == ANSIMode.PLAIN_TEXT:
                try:
                    self._ansi_parser.clear_plain_text_state(parser_context_key)
                except Exception:
                    logger.debug(
                        "Failed to clear terminal ANSI plain-text parser state after parse error",
                        exc_info=True,
                    )
            logger.warning(
                "Terminal ANSI parse failed; falling back to decoded text "
                "(mode=%s, context=%s, error=%s: %s)",
                ansi_mode.value,
                parser_context_key,
                type(exc).__name__,
                exc,
            )
            return self._decode_terminal_output_fallback(raw_data), None

        if isinstance(parsed, bytes):
            return self._strip_unsafe_control_chars(parsed.decode("utf-8", errors="replace")), None
        if isinstance(parsed, str):
            return self._strip_unsafe_control_chars(parsed), None

        tokens: list[dict[str, Any]] = []
        text_parts: list[str] = []
        for token in parsed:
            content = getattr(token, "content", "")
            token_type = getattr(token, "type", "text")
            attributes = getattr(token, "attributes", {}) or {}
            if isinstance(token_type, str):
                token_type_text = token_type
            else:
                token_type_value = getattr(token_type, "value", None)
                token_type_text = token_type_value if isinstance(token_type_value, str) else "text"
            content_text = self._coerce_text(content)
            tokens.append(
                {
                    "type": token_type_text,
                    "content": content_text,
                    "attributes": dict(attributes) if isinstance(attributes, dict) else {},
                }
            )
            if token_type_text == "text" and content_text:
                text_parts.append(content_text)
        return "".join(text_parts), tokens

    @staticmethod
    def _extract_prompt_line(output: str) -> str | None:
        if not output:
            return None
        lines = [line for line in output.splitlines() if line.strip()]
        if not lines:
            return None
        candidate = lines[-1]
        if re.search(r"[>$#]\s*$", candidate):
            return candidate
        return None

    @staticmethod
    def _build_shell_hints_from_output(output: str) -> list[str]:
        hints: list[str] = []
        lowered = output.lower()
        if "&&" in output and "not a valid statement separator" in lowered:
            hints.append("Windows PowerShell에서는 '&&' 대신 ';'를 사용하세요.")
        return hints

    @staticmethod
    def _session_shell_name(session: Any | None) -> str:
        if session is None:
            return ""
        shell = str(getattr(getattr(session, "config", None), "shell", "") or "").strip()
        if shell:
            return shell
        try:
            fallback = session.to_dict().get("shell")
            if isinstance(fallback, str):
                return fallback
        except Exception:
            pass
        return ""

    @staticmethod
    def _strip_powershell_continuation_prompt(output: str) -> str:
        if not output:
            return output
        return re.sub(r"(?m)^[ \t]*>>[ \t]*(?:\r?\n)?", "", output)

    @classmethod
    def _detect_powershell_incompatible_bash_heredoc(cls, input_text: str) -> str | None:
        if not isinstance(input_text, str) or "<<" not in input_text:
            return None
        match = cls._POWERSHELL_BASH_HEREDOC_PATTERN.search(input_text)
        if not match:
            return None
        token = match.group(0).strip()
        return token or "<<"

    @classmethod
    def _powershell_heredoc_error(cls, input_text: str) -> str | None:
        if not _powershell_heredoc_guard_enabled():
            return None
        token = cls._detect_powershell_incompatible_bash_heredoc(input_text)
        if not token:
            return None
        return (
            "Input appears to use Bash heredoc syntax "
            f"({token!r}), which PowerShell does not support. "
            "Use a PowerShell here-string (@' ... '@ or @\" ... \"@) or write the script to a temporary file before running it."
        )

    @staticmethod
    def _terminal_gui_surface_denied_payload(input_text: str, terminal_id: UUID) -> dict[str, Any] | None:
        finding = detect_external_gui_surface_launch(input_text)
        if finding is None:
            return None
        reason = finding.reason
        return {
            "error": reason,
            "error_code": "terminal_external_gui_surface_denied",
            "error_message": reason,
            "hint": "Use the browser/viewport tool surface instead of launching browser or GUI processes from terminal input.",
            "success": False,
            "terminal_id": str(terminal_id),
            "terminal_validation": {
                "decision": "deny",
                "findings": [finding.to_dict()],
            },
        }

    def _clean_plain_text_output(
        self,
        output: str,
        *,
        session: Any | None,
        input_echo_hint: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        meta: dict[str, Any] = {}
        cleaned = self._strip_unsafe_control_chars(output)

        if input_echo_hint:
            stripped = self._strip_leading_input_echo(cleaned, input_echo_hint)
            meta["echo_suppressed"] = stripped != cleaned
            cleaned = stripped

        if _hide_ps_continuation_prompt_enabled():
            shell_name = self._session_shell_name(session).lower()
            if "powershell" in shell_name or "pwsh" in shell_name:
                stripped = self._strip_powershell_continuation_prompt(cleaned)
                if stripped != cleaned:
                    meta["powershell_continuation_prompt_suppressed"] = True
                cleaned = stripped

        return cleaned, meta

    @staticmethod
    def _coerce_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return TerminalHandler._strip_unsafe_control_chars(value)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return TerminalHandler._strip_unsafe_control_chars(bytes(value).decode("utf-8", errors="replace"))
        if isinstance(value, (int, float, bool)):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, dict):
            for key in ("output", "text", "content", "message"):
                candidate = value.get(key)
                if isinstance(candidate, str):
                    return TerminalHandler._strip_unsafe_control_chars(candidate)
            return ""
        if isinstance(value, list):
            chunks: list[str] = []
            for item in value:
                text = TerminalHandler._coerce_text(item)
                if text:
                    chunks.append(text)
            return TerminalHandler._strip_unsafe_control_chars("\n".join(chunks))
        return ""

    @staticmethod
    def _build_overflow_payload(
        output: str,
        max_lines: int,
    ) -> tuple[str, dict[str, Any] | None]:
        if max_lines <= 0:
            return output, None

        lines = output.splitlines(keepends=True)
        if len(lines) <= max_lines:
            return output, None

        returned_lines = lines[-max_lines:]
        dropped_head_lines = len(lines) - len(returned_lines)
        return (
            "".join(returned_lines),
            {
                "truncated": True,
                "strategy": "tail",
                "returned_lines": len(returned_lines),
                "dropped_head_lines": dropped_head_lines,
                "dropped_tail_lines": 0,
            },
        )

    @staticmethod
    def _coerce_terminal_status_value(value: Any, fallback: str = "unknown") -> str:
        text = str(value or "").strip().lower()
        if text:
            return text
        return fallback

    def _runtime_terminal_ttl_ms(self) -> int:
        ttl_seconds = int(getattr(getattr(self.runtime, "config", None), "terminal_ttl_seconds", 3600) or 0)
        return max(0, ttl_seconds * 1000)

    def _runtime_expires_in_ms(self, *, last_activity: float | None) -> int:
        ttl_ms = self._runtime_terminal_ttl_ms()
        if ttl_ms <= 0 or not isinstance(last_activity, (int, float)):
            return 0
        elapsed_ms = int(max(0.0, time.time() - float(last_activity)) * 1000)
        return max(0, ttl_ms - elapsed_ms)

    @staticmethod
    def _is_terminal_expired(last_activity: Any | None, *, now: float | None = None, ttl_ms: int = 0) -> bool:
        if ttl_ms <= 0 or not isinstance(last_activity, (int, float)):
            return False
        current = time.time() if now is None else now
        return int(max(0.0, current - float(last_activity)) * 1000) >= ttl_ms

    @staticmethod
    def _payload_action_mode(payload: dict[str, Any]) -> str:
        mode = str(payload.get("_response_mode", "compact")).strip().lower()
        return mode if mode in {"full", "compact"} else "compact"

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

    def _derive_running_status(self, session: Any | None) -> str:
        if session is None:
            return "unknown"

        if getattr(session, "is_alive", False):
            return "running"

        raw_status = getattr(getattr(session, "status", None), "value", getattr(session, "status", None))
        status_value = self._coerce_terminal_status_value(raw_status, fallback="unknown")
        if status_value in {"exited", "terminated", "error", "timeout"}:
            return "completed"
        if status_value in {"pending"}:
            return "pending"
        if status_value:
            return "completed"
        return "unknown"

    def _list_terminal_state(self, item: dict[str, Any], *, now: float) -> str:
        raw_status = self._coerce_terminal_status_value(item.get("status"), fallback="unknown")
        is_alive = bool(item.get("is_alive"))
        is_expired = self._is_terminal_expired(
            item.get("last_activity"),
            now=now,
            ttl_ms=self._runtime_terminal_ttl_ms(),
        )
        if is_expired:
            item["is_alive"] = False
            return "expired"

        if not is_alive and raw_status in {"terminated", "exited", "error", "timeout"}:
            return "completed"

        ttl_ms = self._runtime_terminal_ttl_ms()
        last_activity = item.get("last_activity")
        if isinstance(last_activity, (int, float)) and ttl_ms > 0:
            if (now - float(last_activity)) * 1000 >= ttl_ms:
                return "expired"

        if is_alive:
            return "running"
        if raw_status in {"pending"}:
            return "pending"
        if raw_status:
            return "completed"
        return "unknown"

    def _normalize_list_signature(self, terminals: list[dict[str, Any]]) -> str:
        compact_items = []
        for item in terminals:
            compact_items.append(
                {
                    "terminal_id": item.get("terminal_id"),
                    "status": item.get("status"),
                    "is_alive": item.get("is_alive"),
                    "last_activity": item.get("last_activity"),
                    "buffer_offset": item.get("buffer_offset"),
                }
            )
        compact_items.sort(key=lambda entry: str(entry.get("terminal_id")))
        return json.dumps(compact_items, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _resolve_capture_path(
        capture_path: str,
        *,
        base_dir: str,
        allowed_dirs: list[str],
    ) -> tuple[str | None, str | None]:
        try:
            candidate = Path(capture_path).expanduser()
            if not candidate.is_absolute():
                candidate = Path(base_dir) / candidate
            resolved = candidate.resolve()
        except Exception:
            return None, f"Invalid capture_path: {capture_path}"

        if not _is_path_allowed(resolved, allowed_dirs):
            return None, "capture_path not allowed by policy"
        return str(resolved), None

    @classmethod
    def _canonicalize_terminal_failure_response(cls, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        result = dict(payload)
        message = result.get("error_message") or result.get("message") or result.get("error") or "Terminal action failed"
        if isinstance(message, dict):
            message = message.get("message") or json.dumps(message, ensure_ascii=False, sort_keys=True)
        message = str(message)
        result.setdefault("error", message)
        result.setdefault("error_message", message)
        result.setdefault("error_code", "terminal_action_failed")
        result.setdefault("action", action)
        result["success"] = False
        return cls._omit_none_fields(result)

    def _minimize_terminal_success_response(self, action: str, payload: Any) -> Any:
        """
        Keep terminal UX text-first for successful responses to reduce token noise.
        Error payloads keep existing structured fields.
        """
        if not isinstance(payload, dict):
            return payload
        response_mode = self._payload_action_mode(payload)
        payload = dict(payload)
        payload.pop("_response_mode", None)
        if payload.get("success") is not True:
            return self._canonicalize_terminal_failure_response(action, payload)

        def _finalize_success(result_payload: dict[str, Any]) -> dict[str, Any]:
            return self._omit_none_fields(result_payload)

        if action == "spawn":
            result: dict[str, Any] = {}
            terminal_id = payload.get("terminal_id")
            if terminal_id is not None:
                result["terminal_id"] = terminal_id
            detected_shell = payload.get("detected_shell")
            if isinstance(detected_shell, str) and detected_shell.strip():
                result["detected_shell"] = detected_shell
            hints = payload.get("hints")
            if isinstance(hints, list) and hints:
                result["hints"] = hints
            if response_mode == "full":
                if "status" in payload:
                    result["status"] = payload.get("status")
                if "session_ttl_ms" in payload:
                    result["session_ttl_ms"] = payload.get("session_ttl_ms")
                if "expires_in_ms" in payload:
                    result["expires_in_ms"] = payload.get("expires_in_ms")
                if isinstance(payload.get("shell_mode"), str) and payload.get("shell_mode"):
                    result["shell_mode"] = payload.get("shell_mode")
                if isinstance(payload.get("working_directory"), str) and payload.get("working_directory"):
                    result["working_directory"] = payload.get("working_directory")
                if isinstance(payload.get("sandbox_root"), str) and payload.get("sandbox_root"):
                    result["sandbox_root"] = payload.get("sandbox_root")
            return _finalize_success(result)

        if action in {"send", "send_key", "read"}:
            result = {"output": self._coerce_text(payload.get("output"))}
            overflow = payload.get("overflow")
            if isinstance(overflow, dict) and overflow:
                result["overflow"] = overflow
            if response_mode == "full" and "lifecycle_reminder" in payload:
                result["lifecycle_reminder"] = payload["lifecycle_reminder"]
            if response_mode != "full":
                return _finalize_success(result)

            prompt = payload.get("prompt")
            if isinstance(prompt, str) and prompt.strip():
                result["prompt"] = prompt
            status = payload.get("status")
            if isinstance(status, str) and status.strip():
                result["status"] = status
            cursor = payload.get("cursor")
            if isinstance(cursor, int) and not isinstance(cursor, bool):
                result["cursor"] = cursor
            if isinstance(payload.get("is_alive"), bool):
                result["is_alive"] = payload["is_alive"]
            if response_mode == "full":
                hints = payload.get("hints")
                if isinstance(hints, list) and hints:
                    result["hints"] = hints
                ansi_mode = str(payload.get("ansi_mode", "")).strip().lower()
                tokens = payload.get("tokens")
                if (
                    ansi_mode in {ANSIMode.INTERPRETED.value, ANSIMode.SEMANTIC.value}
                    and isinstance(tokens, list)
                    and tokens
                ):
                    result["tokens"] = tokens
                meta = payload.get("meta")
                if isinstance(meta, dict) and meta:
                    result["meta"] = meta
                interaction_state = payload.get("interaction_state")
                if isinstance(interaction_state, dict) and interaction_state:
                    result["interaction_state"] = interaction_state
                if action == "read":
                    result["offset"] = payload.get("offset")
                    result["effective_offset"] = payload.get("effective_offset")
                    result["wait_ms"] = payload.get("wait_ms")
            if action in {"send", "send_key"}:
                read_error = payload.get("read_error")
                if isinstance(read_error, str) and read_error.strip():
                    result["read_error"] = read_error
                input_sent = payload.get("input_sent")
                if isinstance(input_sent, bool):
                    result["input_sent"] = input_sent
                if isinstance(payload.get("offset"), int) and not isinstance(payload.get("offset"), bool):
                    result["offset"] = payload.get("offset")
            return _finalize_success(result)

        if action == "close":
            result: dict[str, Any] = {}
            terminal_id = payload.get("terminal_id")
            if terminal_id is not None:
                result["terminal_id"] = terminal_id
            exit_code = payload.get("exit_code")
            if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                result["exit_code"] = exit_code
            return _finalize_success(result)

        if action == "resize":
            result: dict[str, Any] = {}
            cols = payload.get("cols")
            rows = payload.get("rows")
            if isinstance(cols, int) and not isinstance(cols, bool):
                result["cols"] = cols
            if isinstance(rows, int) and not isinstance(rows, bool):
                result["rows"] = rows
            return _finalize_success(result)

        if action == "export_buffer":
            result: dict[str, Any] = {}
            capture_path = payload.get("capture_path")
            if isinstance(capture_path, str) and capture_path.strip():
                result["capture_path"] = capture_path
            bytes_written = payload.get("bytes_written")
            if isinstance(bytes_written, int) and not isinstance(bytes_written, bool):
                result["bytes_written"] = bytes_written
            truncated = payload.get("truncated")
            if isinstance(truncated, bool):
                result["truncated"] = truncated
            if response_mode == "full":
                for key in ("status", "buffer_start_offset", "cursor", "ansi_mode", "is_alive"):
                    value = payload.get(key)
                    if value is not None:
                        result[key] = value
            return _finalize_success(result)

        if action == "list":
            terminals = payload.get("terminals")
            if isinstance(terminals, list):
                # `list` owns its detail level with the public `view` argument.
                # Do not route it through response_mode: the list branch does not
                # expose response_mode, and doing so silently collapses view=full
                # into the default compact projection.
                list_view = str(payload.get("view", "full")).strip().lower() or "full"
                if list_view != "full":
                    compact_items = [
                        {
                            "terminal_id": item.get("terminal_id"),
                            "status": item.get("status"),
                            "is_alive": item.get("is_alive"),
                        }
                        for item in terminals
                    ]
                    return _finalize_success({"terminals": compact_items, "count": len(compact_items)})

                result = {"terminals": terminals, "count": payload.get("count")}
                if "cached" in payload:
                    result["cached"] = bool(payload["cached"])
                if payload.get("view") is not None:
                    result["view"] = payload.get("view")
                if "session_ttl_ms" in payload:
                    result["session_ttl_ms"] = payload.get("session_ttl_ms")
                return _finalize_success(result)
            return self._omit_none_fields(payload)

        return self._omit_none_fields(payload)

    @staticmethod
    def _shell_identity(shell_name: str) -> str:
        normalized = str(shell_name or "").strip()
        if not normalized:
            return ""
        try:
            argv = shlex.split(normalized, posix=os.name != "nt")
        except ValueError:
            argv = [normalized.strip("\"'")]
        token = str(argv[0] if argv else normalized).strip("\"'")
        basename = os.path.basename(token).lower()
        stem, ext = os.path.splitext(basename)
        if stem and ext in {".exe", ".cmd", ".bat", ".ps1"}:
            basename = stem
        alias_map = {
            "pwsh": "powershell",
            "powershell": "powershell",
            "cmd": "cmd",
        }
        return alias_map.get(basename, basename)

    @staticmethod
    def _shell_looks_explicit_path(shell_name: str) -> bool:
        normalized = str(shell_name or "").strip()
        if not normalized:
            return False
        try:
            argv = shlex.split(normalized, posix=os.name != "nt")
        except ValueError:
            argv = [normalized.strip("\"'")]
        token = str(argv[0] if argv else normalized).strip("\"'")
        return "/" in token or "\\" in token or (len(token) >= 2 and token[1] == ":")

    @staticmethod
    def _strip_leading_input_echo(output: str, input_data: str) -> str:
        command = str(input_data or "").rstrip("\r\n")
        if not command or not output:
            return output

        lines = output.splitlines(keepends=True)
        if not lines:
            return output

        stripped_command = command.strip()
        if not stripped_command:
            return output
        for index, line in enumerate(lines[:4]):
            candidate = line.rstrip("\r\n")
            if candidate == command:
                remaining = lines[:index] + lines[index + 1 :]
                return "".join(remaining)

            stripped_first = candidate.strip()
            if not stripped_first.endswith(stripped_command):
                continue
            prefix = stripped_first[: len(stripped_first) - len(stripped_command)]
            if prefix and any(prompt_hint in prefix for prompt_hint in (">", "$")):
                remaining = lines[:index] + lines[index + 1 :]
                return "".join(remaining)

        return output

    async def _build_read_payload(
        self,
        *,
        terminal_id: UUID,
        user_id: UUID,
        data: bytes | str,
        next_offset: int,
        effective_offset: int,
        wait_ms: int,
        ansi_mode: ANSIMode,
        input_echo_hint: str | None = None,
        isolate_snapshot: bool = False,
    ) -> dict[str, Any]:
        session = await self.runtime.get_terminal(terminal_id, user_id)
        self._remember_offset(user_id, terminal_id, next_offset)
        self._remember_terminal_session(user_id, terminal_id, session)
        parser_context_key = self._terminal_cursor_key(user_id, terminal_id)
        parser_columns = int(session.config.cols) if session and getattr(session, "config", None) else None
        parser_rows = int(session.config.rows) if session and getattr(session, "config", None) else None
        use_stateful_plain_projection = ansi_mode == ANSIMode.PLAIN_TEXT and not isolate_snapshot
        output, tokens = self._format_terminal_output(
            data,
            ansi_mode,
            parser_context_key=parser_context_key if use_stateful_plain_projection else None,
            parser_offset=effective_offset if use_stateful_plain_projection else None,
            parser_columns=parser_columns if use_stateful_plain_projection else None,
            parser_rows=parser_rows if use_stateful_plain_projection else None,
        )
        rendered_output_before_cleanup = output
        plain_text_meta: dict[str, Any] = {}
        if ansi_mode == ANSIMode.PLAIN_TEXT:
            output, plain_text_meta = self._clean_plain_text_output(
                output,
                session=session,
                input_echo_hint=input_echo_hint,
            )

        buffer_start_offset = (
            int(getattr(session.output_buffer, "buffer_start_offset", 0))
            if session and hasattr(session, "output_buffer")
            else 0
        )
        offset_outdated = effective_offset < buffer_start_offset

        render_overflow = None
        render_projection_meta = None
        if ansi_mode == ANSIMode.PLAIN_TEXT:
            render_overflow, render_projection_meta = self._build_render_projection_overflow(
                raw_data=data,
                rendered_output=rendered_output_before_cleanup,
                parser_rows=parser_rows,
            )

        output, overflow = self._build_overflow_payload(output, self._MAX_READ_LINES)
        if overflow is None:
            overflow = {}
        if render_overflow:
            merged_overflow = dict(render_overflow)
            merged_overflow.update(overflow)
            overflow = merged_overflow
        if offset_outdated:
            overflow = dict(overflow)
            overflow["truncated"] = True
            overflow["strategy"] = "tail"
            overflow["buffer_start_offset"] = buffer_start_offset
            output_lines = output.splitlines() if output else []
            overflow["returned_lines"] = len(output_lines)
            overflow.setdefault("dropped_head_lines", 0)
            overflow.setdefault("dropped_tail_lines", 0)

        payload: dict[str, Any] = {
            "terminal_id": str(terminal_id),
            "output": output,
            "offset": next_offset,
            "cursor": next_offset,
            "effective_offset": effective_offset,
            "wait_ms": wait_ms,
            "ansi_mode": ansi_mode.value,
            "status": self._derive_running_status(session),
            "raw_status": (
                session.status.value if session and getattr(session, "status", None) is not None else "unknown"
            ),
            "is_alive": session.is_alive if session else False,
            "success": True,
        }
        if session and getattr(session, "is_alive", False):
            payload["lifecycle_reminder"] = (
                "Terminal is still alive. If you expect more output, you MUST stay in a recursive loop "
                "to keep reading. Ending your turn now will prevent you from seeing the rest of the output."
            )
        if overflow:
            payload["overflow"] = overflow
        prompt_line = self._extract_prompt_line(output)
        if prompt_line is not None:
            payload["prompt"] = prompt_line
        output_hints = self._build_shell_hints_from_output(output)
        if output_hints:
            payload["hints"] = output_hints
        interaction_state = self._remember_interaction_state(user_id, terminal_id, output=output)
        if interaction_state:
            payload["interaction_state"] = interaction_state
        if plain_text_meta:
            meta = dict(payload.get("meta") or {})
            meta.update(plain_text_meta)
            payload["meta"] = meta
        if render_projection_meta:
            meta = dict(payload.get("meta") or {})
            meta["render_projection"] = render_projection_meta
            payload["meta"] = meta
        if offset_outdated:
            payload["offset_outdated"] = True
            payload["buffer_start_offset"] = buffer_start_offset
        if tokens is not None and ansi_mode in {ANSIMode.INTERPRETED, ANSIMode.SEMANTIC}:
            payload["tokens"] = tokens
        return payload

    async def _read_after_send_snapshot(
        self,
        *,
        terminal_id: UUID,
        user_id: UUID,
        effective_offset: int,
        prompt_guard_offset: int,
        wait_ms: int,
        ansi_mode: ANSIMode,
        input_echo_hint: str | None,
        collect_until: dict[str, Any],
    ) -> dict[str, Any]:
        collect_timeout_ms = int(collect_until.get("timeout_ms", wait_ms))
        collect_mode = str(collect_until.get("mode", "timeout"))
        prompt_regex = collect_until.get("prompt_regex")
        prompt_pattern = re.compile(prompt_regex) if isinstance(prompt_regex, str) and prompt_regex else None

        deadline = time.monotonic() + (max(0, collect_timeout_ms) / 1000.0)
        current_offset = effective_offset
        chunks: list[bytes] = []
        poll_count = 0
        last_data_at: float | None = None

        while poll_count < self._READ_AFTER_SEND_MAX_POLLS:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if remaining_ms <= 0 and poll_count > 0:
                break
            if poll_count == 0:
                poll_wait_ms = remaining_ms if remaining_ms > 0 else 0
            else:
                poll_wait_ms = min(remaining_ms, self._READ_AFTER_SEND_FOLLOWUP_WAIT_MS)

            result = await self.runtime.read_output(
                terminal_id=terminal_id,
                offset=current_offset,
                wait_ms=poll_wait_ms,
                user_id=user_id,
            )
            if result is None:
                return self._terminal_not_found_payload(action="send", user_id=user_id, terminal_id=terminal_id)

            data, next_offset = result
            current_offset = next_offset
            poll_count += 1

            if not data:
                if collect_mode == "prompt_or_timeout":
                    continue
                if last_data_at is None:
                    continue
                idle_ms = int((time.monotonic() - last_data_at) * 1000)
                if idle_ms >= self._READ_AFTER_SEND_IDLE_GRACE_MS:
                    break
                continue

            chunks.append(data)
            last_data_at = time.monotonic()

            if prompt_pattern is not None:
                if self._should_defer_prompt_match(
                    current_offset=current_offset,
                    prompt_guard_offset=prompt_guard_offset,
                ):
                    continue
                output_preview, _ = self._format_terminal_output(b"".join(chunks), ansi_mode)
                if input_echo_hint and ansi_mode == ANSIMode.PLAIN_TEXT:
                    output_preview = self._strip_leading_input_echo(output_preview, input_echo_hint)

                tail_lines = output_preview.splitlines()[-3:]
                if any(prompt_pattern.search(line) for line in tail_lines):
                    break

        merged = b"".join(chunks)
        payload = await self._build_read_payload(
            terminal_id=terminal_id,
            user_id=user_id,
            data=merged,
            next_offset=current_offset,
            effective_offset=effective_offset,
            wait_ms=wait_ms,
            ansi_mode=ansi_mode,
            input_echo_hint=input_echo_hint,
            isolate_snapshot=True,
        )
        if collect_mode == "prompt_or_timeout" and isinstance(payload, dict):
            raw_text = merged.decode("utf-8", errors="replace")
            trailing_ws = re.search(r"([ \t]+)$", raw_text.rstrip("\r\n"))
            if trailing_ws:
                suffix = trailing_ws.group(1)
                output_text = payload.get("output")
                if isinstance(output_text, str) and not output_text.endswith(suffix):
                    payload["output"] = output_text + suffix
        return payload

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> Any:
        """
        Execute terminal action.

        Args:
            provider: UTCP tool_provider configuration
            args: Action arguments (action, terminal_id, input, etc.)
            manual: Full UTCP manual (optional)
            context: Handler execution context (contains user, db, etc.)

        Returns:
            action result payload
        """
        # Legacy terminal action dispatch
        action = args.get("action", "spawn")
        user_id = self._get_user_id(context)

        logger.info(f"Terminal action: {action}, user: {user_id}")

        try:
            normalized_args, action_validation_error = self._normalize_action_args(action, args)
            if action_validation_error:
                return action_validation_error
            if normalized_args is None:
                return self._build_action_validation_error(
                    action=str(action),
                    error_code="invalid_arguments",
                    message="Invalid arguments for action",
                )
            args = normalized_args
            # Interactive PTYs/CLI processes cannot enforce a restricted project
            # filesystem ACL either. Preserve observation/cleanup, deny delegation.
            from .shell_filesystem_scope import prepare_project_shell_args
            scope_action = "info" if action in {"read", "list", "export_buffer"} else "kill" if action == "close" else str(action)
            _, scope_error = prepare_project_shell_args(args, action=scope_action, context=context)
            if scope_error is not None:
                return scope_error
            response_mode = str(args.get("response_mode", "compact")).strip().lower() or "compact"

            if action == "spawn":
                result = await self._spawn(args, user_id, context)
            elif action == "send":
                result = await self._send(args, user_id)
            elif action == "send_key":
                result = await self._send_key(args, user_id)
            elif action == "read":
                result = await self._read(args, user_id)
            elif action == "close":
                result = await self._close(args, user_id)
            elif action == "list":
                result = await self._list(user_id, args)
            elif action == "resize":
                result = await self._resize(args, user_id)
            elif action == "export_buffer":
                result = await self._export_buffer(args, user_id, context)
            else:
                result = {"error": f"Unknown action: {action}", "success": False}

            if isinstance(result, dict):
                result = dict(result)
                result["_response_mode"] = response_mode

            return self._minimize_terminal_success_response(action, result)

        except Exception as e:
            logger.error(f"Terminal action failed: {e}")
            return {"error": str(e), "success": False}

    def _get_user_id(self, context: HandlerContext | None) -> UUID:
        """Extract user ID from HandlerContext."""
        if context:
            # HandlerContext has user_id property that extracts from user object
            user_id_str = context.user_id
            if user_id_str:
                return UUID(user_id_str)
            # Fallback: check extras
            if "user_id" in context.extras:
                uid = context.extras["user_id"]
                if isinstance(uid, UUID):
                    return uid
                return UUID(str(uid))
        # Default user for testing/development
        return UUID("00000000-0000-0000-0000-000000000001")

    async def _load_terminal_config(self, context: HandlerContext | None) -> Any:
        try:
            ctx: dict[str, Any] = {}
            if context:
                ctx["db"] = context.db
                ctx["user_id"] = context.user_id
                for cache_key in ("_user_env_cache", "_user_env_cache_loaded"):
                    if cache_key in context.extras:
                        ctx[cache_key] = context.extras[cache_key]
                if context.extras.get("terminal_config") is not None:
                    ctx["terminal_config"] = context.extras.get("terminal_config")
                if context.extras.get("terminal_config_json") is not None:
                    ctx["terminal_config_json"] = context.extras.get("terminal_config_json")
            return await service_ports.load_terminal_config(ctx)
        except Exception as exc:
            logger.debug("Terminal config load failed, using defaults: %s", exc)
            return None

    def _resolve_spawn_working_directory(
        self,
        requested_working_directory: Any,
        *,
        terminal_config: Any,
    ) -> tuple[str | None, list[str], str | None, str | None]:
        allowed_dirs_raw = getattr(terminal_config, "allowed_working_directories", []) or []
        allowed_dirs: list[str] = []
        for entry in allowed_dirs_raw:
            if not isinstance(entry, str) or not entry.strip():
                continue
            try:
                resolved = str(Path(entry).expanduser().resolve())
            except Exception:
                continue
            if resolved not in allowed_dirs:
                allowed_dirs.append(resolved)

        sandbox_root = str(getattr(terminal_config, "sandbox_root", "") or "").strip() or None
        if sandbox_root:
            try:
                sandbox_root = str(Path(sandbox_root).expanduser().resolve())
            except Exception:
                return None, allowed_dirs, None, f"Invalid sandbox_root: {sandbox_root}"
            if sandbox_root not in allowed_dirs:
                allowed_dirs.insert(0, sandbox_root)

        default_dir = sandbox_root or (allowed_dirs[0] if allowed_dirs else None)
        if default_dir and not Path(default_dir).is_dir():
            return None, allowed_dirs, sandbox_root, f"Working directory not found: {default_dir}"

        raw_value = str(requested_working_directory or "").strip()
        if not raw_value:
            return default_dir, allowed_dirs, sandbox_root, None

        try:
            candidate = Path(raw_value).expanduser()
            if not candidate.is_absolute():
                candidate = Path(default_dir or os.getcwd()) / candidate
            resolved_candidate = candidate.resolve()
        except Exception:
            return None, allowed_dirs, sandbox_root, f"Invalid working_directory: {requested_working_directory}"

        if not resolved_candidate.is_dir():
            return None, allowed_dirs, sandbox_root, f"Working directory not found: {resolved_candidate}"
        if allowed_dirs and not _is_path_allowed(resolved_candidate, allowed_dirs):
            return None, allowed_dirs, sandbox_root, "working_directory not allowed by terminal sandbox policy"
        return str(resolved_candidate), allowed_dirs, sandbox_root, None

    def _resolve_spawn_shell_policy(
        self,
        args: dict[str, Any],
        *,
        terminal_config: Any,
    ) -> tuple[dict[str, Any] | None, str | None]:
        requested_shell = str(args.get("shell", "") or "").strip()
        requested_shell_mode_raw = args.get("shell_mode")
        requested_shell_mode = str(requested_shell_mode_raw or "").strip().lower()

        default_shell = str(getattr(terminal_config, "default_shell", "") or "").strip()
        default_shell_mode_raw = getattr(terminal_config, "default_shell_mode", "auto")

        mode_source = None
        policy_hints: list[str] = []
        requested_shell_applied = bool(requested_shell)

        if requested_shell_mode and requested_shell_mode != "auto":
            effective_shell_mode_raw = requested_shell_mode_raw
            mode_source = "request"
            effective_shell = requested_shell
        elif requested_shell:
            effective_shell_mode_raw = "auto"
            effective_shell = requested_shell
        elif default_shell:
            effective_shell_mode_raw = "auto"
            effective_shell = default_shell
        elif str(default_shell_mode_raw or "").strip():
            effective_shell_mode_raw = default_shell_mode_raw
            mode_source = "config"
            effective_shell = ""
        else:
            effective_shell_mode_raw = "auto"
            effective_shell = ""

        shell_mode, shell_mode_error = normalize_terminal_shell_mode(effective_shell_mode_raw)
        if shell_mode_error:
            return None, shell_mode_error
        if not shell_mode:
            shell_mode = "auto"

        if requested_shell and requested_shell_mode and requested_shell_mode != "auto":
            requested_shell_identity = self._shell_identity(requested_shell)
            compatible_shell_candidates = resolve_shell_candidates("", shell_mode=shell_mode, strict=True)
            candidate_identities = {
                self._shell_identity(candidate)
                for candidate in compatible_shell_candidates
                if self._shell_identity(candidate)
            }
            if requested_shell_identity and requested_shell_identity in candidate_identities:
                pass
            elif (
                requested_shell_identity in self._GENERIC_SHELL_IDENTITIES
                and not self._shell_looks_explicit_path(requested_shell)
            ):
                effective_shell = ""
                requested_shell_applied = False
                policy_hints.append(
                    f"Ignored generic shell '{requested_shell}' because requested shell_mode '{shell_mode}' takes precedence."
                )
            else:
                allowed_preview = ", ".join(compatible_shell_candidates) or shell_mode
                return None, (
                    "Provide either shell or shell_mode, not both, when using a custom shell path. "
                    f"Got shell='{requested_shell}' and shell_mode='{requested_shell_mode}'. "
                    f"If you intend to force the mode, omit shell and use shell_mode only. "
                    f"Compatible shell candidates for mode '{shell_mode}': {allowed_preview}"
                )

        allowed_shell_modes = getattr(terminal_config, "allowed_shell_modes", []) or []
        if effective_shell and allowed_shell_modes and not mode_source:
            shell_identity = self._shell_identity(effective_shell)
            allowed_mode_identities = {
                "command_prompt" if str(mode).strip().lower() in {"cmd", "command_prompt"} else str(mode).strip().lower()
                for mode in allowed_shell_modes
                if str(mode).strip()
            }
            normalized_identity = "command_prompt" if shell_identity == "cmd" else shell_identity
            if normalized_identity not in allowed_mode_identities:
                return None, f"shell '{effective_shell}' not allowed by terminal policy (allowed_shell_modes)"
        if mode_source and allowed_shell_modes and shell_mode not in allowed_shell_modes:
            return None, f"shell_mode '{shell_mode}' not allowed by terminal policy"

        allowed_shells = getattr(terminal_config, "allowed_shells", []) or []
        if effective_shell and allowed_shells:
            shell_identity = self._shell_identity(effective_shell)
            allowed = False
            for item in allowed_shells:
                candidate = str(item or "").strip()
                if not candidate:
                    continue
                if candidate == effective_shell or self._shell_identity(candidate) == shell_identity:
                    allowed = True
                    break
            if not allowed:
                return None, f"shell '{effective_shell}' not allowed by terminal policy"

        strict_shell_selection = bool(mode_source and shell_mode != "auto" and not effective_shell)
        if effective_shell:
            shell_candidates = resolve_shell_candidates(effective_shell, shell_mode=shell_mode, strict=False)
        else:
            shell_candidates = resolve_shell_candidates("", shell_mode=shell_mode, strict=strict_shell_selection)

        if strict_shell_selection and not shell_candidates:
            return None, f"Requested shell_mode '{shell_mode}' is unavailable on this host"

        return {
            "requested_shell": requested_shell,
            "requested_shell_applied": requested_shell_applied,
            "effective_shell": effective_shell,
            "shell_mode": shell_mode,
            "shell_candidates": shell_candidates,
            "strict_shell_selection": strict_shell_selection,
            "policy_hints": list(policy_hints),
        }, None

    @staticmethod
    def _spawn_policy_error_payload(error_message: str, *, terminal_config: Any | None = None) -> dict[str, Any]:
        text = str(error_message or "").strip() or "Terminal spawn policy rejected the request"
        payload: dict[str, Any] = {
            "error": text,
            "error_message": text,
            "success": False,
        }
        if "not allowed by terminal policy" in text:
            payload["error_code"] = "terminal_policy_denied"
            allowed_shell_modes = getattr(terminal_config, "allowed_shell_modes", None)
            if isinstance(allowed_shell_modes, list) and allowed_shell_modes:
                payload["allowed_shell_modes"] = [str(item) for item in allowed_shell_modes]
                payload["retry_guidance"] = [
                    "Use shell_mode:auto or one of allowed_shell_modes.",
                    "Update TERMINAL_CONFIG.allowed_shell_modes if an explicit shell mode should be permitted.",
                ]
            else:
                payload["retry_guidance"] = [
                    "Use shell_mode:auto or omit shell_mode to let the terminal choose the configured default.",
                    "Check TERMINAL_CONFIG.allowed_shell_modes and allowed_shells for this connector.",
                ]
        elif "unavailable on this host" in text:
            payload["error_code"] = "terminal_shell_mode_unavailable"
            payload["retry_guidance"] = [
                "Use shell_mode:auto or install/enable the requested shell on this host.",
                "Use shell with an explicit executable path only when it is allowed by terminal policy.",
            ]
        elif "Provide either shell or shell_mode" in text:
            payload["error_code"] = "terminal_shell_selection_conflict"
            payload["retry_guidance"] = [
                "Provide shell_mode for standard shells, or shell for a custom executable path, not both.",
            ]
        return payload

    async def _spawn(self, args: dict[str, Any], user_id: UUID, context: HandlerContext | None) -> dict[str, Any]:
        """Spawn new terminal."""
        terminal_config = await self._load_terminal_config(context)
        default_ansi_mode = str(
            getattr(terminal_config, "ansi_mode", ANSIMode.PLAIN_TEXT.value) or ANSIMode.PLAIN_TEXT.value
        )
        ansi_mode = self._resolve_ansi_mode(args.get("ansi_mode", default_ansi_mode))

        shell_policy, shell_policy_error = self._resolve_spawn_shell_policy(args, terminal_config=terminal_config)
        if shell_policy_error:
            return self._spawn_policy_error_payload(shell_policy_error, terminal_config=terminal_config)
        assert shell_policy is not None

        resolved_working_dir, allowed_dirs, sandbox_root, cwd_error = self._resolve_spawn_working_directory(
            args.get("working_directory"),
            terminal_config=terminal_config,
        )
        if cwd_error:
            return {"error": cwd_error, "success": False}

        cols, cols_error = self._coerce_optional_int(
            args.get("cols"),
            field="cols",
            minimum=self._MIN_COLS,
            maximum=self._MAX_COLS,
            default=self._DEFAULT_COLS,
        )
        if cols_error:
            return {"error": cols_error, "success": False}
        rows, rows_error = self._coerce_optional_int(
            args.get("rows"),
            field="rows",
            minimum=self._MIN_ROWS,
            maximum=self._MAX_ROWS,
            default=self._DEFAULT_ROWS,
        )
        if rows_error:
            return {"error": rows_error, "success": False}

        config = TerminalConfig(
            shell=shell_policy["effective_shell"],
            shell_mode=shell_policy["shell_mode"],
            shell_candidates=list(shell_policy["shell_candidates"]),
            strict_shell_selection=bool(shell_policy["strict_shell_selection"]),
            working_dir=resolved_working_dir,
            allowed_working_directories=list(allowed_dirs),
            sandbox_root=sandbox_root,
            cols=cols,
            rows=rows,
            ansi_mode=ansi_mode,
        )

        try:
            session = await self.runtime.spawn_terminal(user_id=user_id, config=config)
        except TerminalCapacityError as e:
            # Auto-cleanup: Try to close the oldest terminal to free up space
            try:
                terminals = await self.runtime.list_terminals(user_id)
                if terminals:
                    # Assuming the list is ordered or just picking one to sacrifice
                    # Ideally we should sort by created_at, but we'll take the first one for now
                    oldest = terminals[0]
                    oldest_id = UUID(oldest["terminal_id"])
                    logger.info(f"Auto-closing terminal {oldest_id} to free up slot for new spawn")
                    await self.runtime.close_terminal(terminal_id=oldest_id, user_id=user_id, force=True)
                    self._clear_offset_by_terminal(oldest_id)
                    # Retry spawn
                    session = await self.runtime.spawn_terminal(user_id=user_id, config=config)
                else:
                    return {"error": str(e), "success": False}
            except TerminalCapacityError as retry_error:
                return {"error": str(retry_error), "success": False}
            except TerminalSpawnError as retry_error:
                return {"error": str(retry_error), "success": False}
            except Exception as cleanup_error:
                logger.warning(f"Failed to auto-cleanup terminal: {cleanup_error}")
                return {"error": str(e), "success": False}
        except TerminalSpawnError as e:
            return {"error": str(e), "success": False}

        detected_shell = ""
        try:
            detected_shell = str(session.to_dict().get("shell", "")).strip()
        except Exception:
            detected_shell = str(config.shell or "").strip()
        bootstrap_offset = 0
        drain_spawn_output, drain_spawn_output_error = self._coerce_bool(
            args.get("drain_spawn_output", True),
            field="drain_spawn_output",
            default=True,
        )
        if drain_spawn_output_error:
            return {"error": drain_spawn_output_error, "success": False}
        default_boot_wait_ms = terminal_shell_mode_default_boot_wait_ms(shell_policy["shell_mode"])
        boot_wait_ms, boot_wait_error = self._coerce_optional_int(
            args.get("boot_wait_ms"),
            field="boot_wait_ms",
            minimum=0,
            maximum=self._MAX_WAIT_MS,
            default=default_boot_wait_ms,
        )
        if boot_wait_error:
            return {"error": boot_wait_error, "success": False}

        if drain_spawn_output:
            runtime = self.runtime
            if hasattr(runtime, "read_output"):
                try:
                    boot_read = await runtime.read_output(
                        terminal_id=session.terminal_id,
                        offset=0,
                        wait_ms=boot_wait_ms,
                        user_id=user_id,
                    )
                    if boot_read is not None:
                        _, bootstrap_offset = boot_read
                except Exception as runtime_error:
                    logger.warning(
                        "Failed to drain terminal spawn output for %s: %s",
                        session.terminal_id,
                        runtime_error,
                    )
                    bootstrap_offset = 0

        self._remember_offset(user_id, session.terminal_id, bootstrap_offset)
        shell_hints: list[str] = list(shell_policy.get("policy_hints") or [])
        lowered_shell = detected_shell.lower()
        if "powershell" in lowered_shell or "pwsh" in lowered_shell:
            shell_hints.append("Windows PowerShell에서는 명령 연결 시 '&&' 대신 ';'를 사용하세요.")
        requested_shell = shell_policy["requested_shell"]
        if requested_shell and detected_shell and shell_policy.get("requested_shell_applied", True):
            requested_identity = self._shell_identity(requested_shell)
            detected_identity = self._shell_identity(detected_shell)
            if requested_identity and detected_identity and requested_identity != detected_identity:
                shell_hints.append(
                    f"요청한 shell '{requested_shell}' 실행 실패로 '{detected_shell}'로 자동 fallback 되었습니다."
                )

        response: dict[str, Any] = {
            "terminal_id": str(session.terminal_id),
            "status": session.status.value,
            "stream_url": f"/api/terminal/{session.terminal_id}/stream?ansi_mode=raw",
            "offset": bootstrap_offset,
            "cursor": bootstrap_offset,
            "ansi_mode": ansi_mode.value,
            "message": "Terminal spawned successfully",
            "success": True,
        }
        session_ttl_ms = self._runtime_terminal_ttl_ms()
        response["session_ttl_ms"] = session_ttl_ms
        response["expires_in_ms"] = self._runtime_expires_in_ms(last_activity=getattr(session, "last_activity", None))
        if detected_shell:
            response["detected_shell"] = detected_shell
        if shell_hints:
            response["hints"] = shell_hints
        response["shell_mode"] = shell_policy["shell_mode"]
        if resolved_working_dir:
            response["working_directory"] = resolved_working_dir
        if sandbox_root:
            response["sandbox_root"] = sandbox_root
        response["status"] = self._derive_running_status(session)
        self._remember_terminal_session(user_id, session.terminal_id, session)
        return response

    async def _send(self, args: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        """Send input to terminal."""
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}

        async with self._terminal_send_lock(terminal_id):
            return await self._send_serialized(
                args=args,
                user_id=user_id,
                terminal_id=terminal_id,
            )

    async def _send_key(self, args: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        """Send a named keyboard key/chord to terminal without line-mode normalization."""
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}

        async with self._terminal_send_lock(terminal_id):
            return await self._send_serialized(
                args=args,
                user_id=user_id,
                terminal_id=terminal_id,
                key_mode=True,
            )

    async def _send_serialized(
        self,
        *,
        args: dict[str, Any],
        user_id: UUID,
        terminal_id: UUID,
        key_mode: bool = False,
    ) -> dict[str, Any]:
        wait_ms, wait_ms_error = self._parse_wait_ms(args)
        action_name = "send_key" if key_mode else "send"
        if wait_ms_error:
            return self._terminal_error_payload(
                wait_ms_error,
                error_code="invalid_wait_ms",
                action=action_name,
                terminal_id=terminal_id,
            )

        input_raw = args.get("input", "")
        if key_mode:
            key_raw = args.get("key")
            if not isinstance(key_raw, str) or not key_raw.strip():
                return self._terminal_error_payload(
                    "key must be a non-empty string",
                    error_code="invalid_key",
                    action=action_name,
                    terminal_id=terminal_id,
                )
            repeat_raw = args.get("repeat", 1)
            if isinstance(repeat_raw, bool) or not isinstance(repeat_raw, int):
                return self._terminal_error_payload(
                    "repeat must be an integer",
                    error_code="invalid_repeat",
                    action=action_name,
                    terminal_id=terminal_id,
                )
            try:
                resolve_terminal_key_input(key_raw, repeat=repeat_raw)
            except ValueError as exc:
                return self._terminal_error_payload(
                    str(exc),
                    error_code="unsupported_key",
                    action=action_name,
                    terminal_id=terminal_id,
                )
            send_request = None
        else:
            try:
                send_request = normalize_terminal_send_request(
                    has_input="input" in args,
                    input_value=args.get("input"),
                    has_hex_input="hex_input" in args,
                    hex_input_value=args.get("hex_input"),
                    raw_mode_value=args.get("raw_mode", False),
                    add_newline_value=args.get("add_newline") if "add_newline" in args else None,
                )
            except ValueError as exc:
                return self._terminal_error_payload(
                    str(exc),
                    error_code="invalid_send_input",
                    action=action_name,
                    terminal_id=terminal_id,
                )

        session = await self.runtime.get_terminal(terminal_id, user_id)
        if not session:
            return self._terminal_not_found_payload(action="send", user_id=user_id, terminal_id=terminal_id)
        self._remember_terminal_session(user_id, terminal_id, session)
        if self._is_terminal_expired(
            getattr(session, "last_activity", None),
            ttl_ms=self._runtime_terminal_ttl_ms(),
        ):
            error_message = "This terminal session has expired. Spawn a new terminal session."
            self._remember_terminal_state(
                user_id,
                terminal_id,
                status="expired",
                is_alive=False,
                session_ttl_ms=self._runtime_terminal_ttl_ms(),
                expires_in_ms=0,
                possible_reason="expired_or_evicted",
            )
            return {
                "error": error_message,
                "error_code": "SESSION_EXPIRED",
                "error_message": error_message,
                "success": False,
            }

        if not key_mode and send_request is not None and send_request.mode == "text":
            preflight_error = self._preflight_terminal_text_input(
                user_id=user_id,
                terminal_id=terminal_id,
                text=send_request.text_payload or "",
                raw_mode=False,
            )
            if preflight_error is not None:
                return preflight_error

        shell_name = self._session_shell_name(session).lower()
        if (
            not key_mode
            and send_request is not None
            and send_request.mode in {"text", "raw"}
            and send_request.text_payload is not None
        ):
            gui_surface_denied = self._terminal_gui_surface_denied_payload(
                send_request.text_payload,
                terminal_id,
            )
            if gui_surface_denied is not None:
                return gui_surface_denied

        if not key_mode and send_request is not None and send_request.mode in {"text", "raw"} and ("powershell" in shell_name or "pwsh" in shell_name):
            heredoc_error = self._powershell_heredoc_error(input_raw)
            if heredoc_error:
                return {
                    "error": heredoc_error,
                    "error_code": "POWERSHELL_BASH_HEREDOC_UNSUPPORTED",
                    "error_message": heredoc_error,
                    "success": False,
                }

        read_after_send = args.get("read_after_send")
        if read_after_send is None:
            read_after_send = wait_ms > 0 or "collect_until" in args
        elif not isinstance(read_after_send, bool):
            return {
                "error": "read_after_send must be a boolean",
                "error_code": "invalid_read_after_send",
                "hint": "Set read_after_send to true or false.",
                "success": False,
            }
        if not read_after_send and "collect_until" in args:
            return {
                "error": "collect_until requires read_after_send=true",
                "error_code": "invalid_send_mode",
                "hint": "Remove collect_until or set read_after_send=true.",
                "success": False,
            }

        ansi_mode = self._resolve_ansi_mode(args.get("ansi_mode", ANSIMode.PLAIN_TEXT.value))

        effective_offset = 0
        prompt_guard_offset = 0
        collect_until: dict[str, Any] = {
            "mode": "timeout",
            "timeout_ms": wait_ms,
            "prompt_regex": None,
        }
        if read_after_send:
            collect_until, collect_until_error = self._parse_collect_until(args, wait_ms=wait_ms)
            if collect_until_error:
                return self._terminal_error_payload(
                    collect_until_error,
                    error_code="invalid_collect_until",
                    action=action_name,
                    terminal_id=terminal_id,
                )
            effective_offset, prompt_guard_offset, offset_error = await self._resolve_send_snapshot_offset(
                args,
                user_id=user_id,
                terminal_id=terminal_id,
            )
            if offset_error:
                return self._terminal_error_payload(
                    offset_error,
                    error_code="invalid_offset",
                    action=action_name,
                    terminal_id=terminal_id,
                )

        try:
            if key_mode:
                success = await self.runtime.send_key(
                    terminal_id=terminal_id,
                    key=args.get("key", ""),
                    repeat=args.get("repeat", 1),
                    user_id=user_id,
                )
            elif send_request is not None and send_request.mode == "raw":
                success = await self.runtime.send_raw_input(
                    terminal_id=terminal_id,
                    data=send_request.text_payload or "",
                    user_id=user_id,
                )
            elif send_request is not None and send_request.mode == "bytes":
                success = await self.runtime.send_bytes(
                    terminal_id=terminal_id,
                    payload=send_request.bytes_payload or b"",
                    user_id=user_id,
                )
            else:
                success = await self.runtime.send_input(
                    terminal_id=terminal_id,
                    data=send_request.text_payload if send_request is not None else "",
                    user_id=user_id,
                )
        except ValueError as exc:
            return self._terminal_error_payload(
                str(exc),
                error_code="terminal_input_rejected",
                action=action_name,
                terminal_id=terminal_id,
            )

        if not success:
            current_session = await self.runtime.get_terminal(terminal_id, user_id)
            if current_session is not None:
                self._remember_terminal_session(user_id, terminal_id, current_session)
                last_error = str(getattr(current_session, "last_error", "") or "")
                if last_error.startswith("send:PermissionError:"):
                    return self._terminal_error_payload(
                        last_error.split(":", 2)[-1].strip(),
                        error_code="terminal_policy_denied",
                        action="send",
                        terminal_id=terminal_id,
                    )
            return self._terminal_not_found_payload(action="send", user_id=user_id, terminal_id=terminal_id)

        if not read_after_send:
            result = {
                "terminal_id": str(terminal_id),
                "message": "Input sent",
                "status": self._derive_running_status(session),
                "is_alive": session.is_alive if session else False,
                "success": True,
            }
            return result

        read_result = await self._read_after_send_snapshot(
            terminal_id=terminal_id,
            user_id=user_id,
            effective_offset=effective_offset,
            prompt_guard_offset=prompt_guard_offset,
            wait_ms=wait_ms,
            ansi_mode=ansi_mode,
            input_echo_hint=None if key_mode or send_request is None else send_request.input_echo_hint,
            collect_until=collect_until,
        )
        if not read_result.get("success"):
            result = {
                "terminal_id": str(terminal_id),
                "message": "Input sent",
                "read_error": read_result.get("error"),
                "status": self._derive_running_status(session),
                "is_alive": session.is_alive if session else False,
                "success": True,
            }
            return result

        read_result["message"] = "Input sent"
        read_result["input_sent"] = True
        return read_result

    async def _read(self, args: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        """Read buffered output."""
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}

        wait_ms, wait_ms_error = self._parse_wait_ms(args)
        if wait_ms_error:
            return {"error": wait_ms_error, "success": False}

        effective_offset, offset_error = self._resolve_effective_offset(
            args,
            user_id=user_id,
            terminal_id=terminal_id,
        )
        if offset_error:
            return {"error": offset_error, "success": False}

        ansi_mode = self._resolve_ansi_mode(args.get("ansi_mode", ANSIMode.PLAIN_TEXT.value))

        result = await self.runtime.read_output(
            terminal_id=terminal_id,
            offset=effective_offset,
            wait_ms=wait_ms,
            user_id=user_id,
        )

        if result is None:
            return self._terminal_not_found_payload(action="read", user_id=user_id, terminal_id=terminal_id)

        data, next_offset = result
        return await self._build_read_payload(
            terminal_id=terminal_id,
            user_id=user_id,
            data=data,
            next_offset=next_offset,
            effective_offset=effective_offset,
            wait_ms=wait_ms,
            ansi_mode=ansi_mode,
        )

    async def _close(self, args: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        """Close terminal."""
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}
        force = args.get("force", False)
        session = await self.runtime.get_terminal(terminal_id, user_id)
        if session is not None:
            self._remember_terminal_session(user_id, terminal_id, session)

        success = await self.runtime.close_terminal(
            terminal_id=terminal_id,
            user_id=user_id,
            force=force,
        )

        if not success:
            return self._terminal_not_found_payload(action="close", user_id=user_id, terminal_id=terminal_id)

        self._remember_terminal_state(
            user_id,
            terminal_id,
            status="completed",
            is_alive=False,
            session_ttl_ms=self._runtime_terminal_ttl_ms(),
            expires_in_ms=0,
            possible_reason="closed_by_user",
        )

        self._clear_offset(user_id, terminal_id)
        self._terminal_send_locks.pop(str(terminal_id), None)
        try:
            self._ansi_parser.clear_plain_text_state(self._terminal_cursor_key(user_id, terminal_id))
        except Exception:
            pass
        self._list_snapshot_cache.pop(str(user_id), None)

        return {
            "message": "Terminal closed",
            "terminal_id": str(terminal_id),
            "success": True,
        }

    async def _list(self, user_id: UUID, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """List user's terminals."""
        view = "full"
        if isinstance(args, dict):
            raw_view = args.get("view", "full")
            if not isinstance(raw_view, str):
                return {"error": "view must be a string", "success": False}
            view = raw_view.strip().lower() or "full"
        if view not in {"full", "compact"}:
            return {"error": "view must be either 'full' or 'compact'", "success": False}

        terminals = await self.runtime.list_terminals(user_id)
        now = time.time()
        terminal_ttl_ms = self._runtime_terminal_ttl_ms()
        normalized = []
        for item in terminals:
            item = dict(item)
            item["status"] = self._list_terminal_state(item, now=now)
            item["session_ttl_ms"] = terminal_ttl_ms
            item["expires_in_ms"] = self._runtime_expires_in_ms(last_activity=item.get("last_activity"))
            normalized.append(item)
        self._remember_terminal_listing(user_id, normalized)

        cache_key = self._normalize_list_signature(normalized)
        user_key = str(user_id)
        cached = self._list_snapshot_cache.get(user_key) == cache_key
        self._list_snapshot_cache[user_key] = cache_key

        if view == "compact":
            compact_items = [
                {
                    "terminal_id": item.get("terminal_id"),
                    "status": item.get("status"),
                    "is_alive": item.get("is_alive"),
                    "expires_in_ms": item.get("expires_in_ms"),
                }
                for item in normalized
            ]
            return {
                "terminals": compact_items,
                "count": len(compact_items),
                "view": "compact",
                "session_ttl_ms": terminal_ttl_ms,
                "cached": cached,
                "success": True,
            }

        return {
            "terminals": normalized,
            "count": len(normalized),
            "view": "full",
            "session_ttl_ms": terminal_ttl_ms,
            "cached": cached,
            "success": True,
        }

    async def _resize(self, args: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        """Resize terminal."""
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}
        cols, cols_error = self._coerce_optional_int(
            args.get("cols"),
            field="cols",
            minimum=self._MIN_COLS,
            maximum=self._MAX_COLS,
            default=self._DEFAULT_COLS,
        )
        if cols_error:
            return {"error": cols_error, "success": False}
        rows, rows_error = self._coerce_optional_int(
            args.get("rows"),
            field="rows",
            minimum=self._MIN_ROWS,
            maximum=self._MAX_ROWS,
            default=self._DEFAULT_ROWS,
        )
        if rows_error:
            return {"error": rows_error, "success": False}
        session = await self.runtime.get_terminal(terminal_id, user_id)
        if session is not None:
            self._remember_terminal_session(user_id, terminal_id, session)

        success = await self.runtime.resize_terminal(
            terminal_id=terminal_id,
            cols=cols,
            rows=rows,
            user_id=user_id,
        )

        if not success:
            return self._terminal_not_found_payload(action="resize", user_id=user_id, terminal_id=terminal_id)

        updated_session = await self.runtime.get_terminal(terminal_id, user_id)
        if updated_session is not None:
            self._remember_terminal_session(user_id, terminal_id, updated_session)

        return {
            "message": "Terminal resized",
            "cols": cols,
            "rows": rows,
            "success": True,
        }

    async def _export_buffer(
        self,
        args: dict[str, Any],
        user_id: UUID,
        context: HandlerContext | None,
    ) -> dict[str, Any]:
        terminal_id_str = args.get("terminal_id")
        if not terminal_id_str:
            return {"error": "terminal_id required", "success": False}

        try:
            terminal_id = UUID(str(terminal_id_str))
        except ValueError:
            return {"error": "invalid terminal_id", "success": False}

        capture_path_raw = args.get("capture_path")
        if not isinstance(capture_path_raw, str) or not capture_path_raw.strip():
            return {"error": "capture_path required", "success": False}

        overwrite_capture, overwrite_capture_error = self._coerce_bool(
            args.get("overwrite_capture", True),
            field="overwrite_capture",
            default=True,
        )
        if overwrite_capture_error:
            return {"error": overwrite_capture_error, "success": False}

        ansi_mode = self._resolve_ansi_mode(args.get("ansi_mode", ANSIMode.PLAIN_TEXT.value))
        session = await self.runtime.get_terminal(terminal_id, user_id)
        if session is None:
            return self._terminal_not_found_payload(action="export_buffer", user_id=user_id, terminal_id=terminal_id)
        self._remember_terminal_session(user_id, terminal_id, session)

        terminal_config = await self._load_terminal_config(context)
        allowed_dirs = getattr(terminal_config, "allowed_working_directories", []) or []
        base_dir = str(getattr(getattr(session, "config", None), "working_dir", "") or os.getcwd())
        resolved_capture_path, capture_path_error = self._resolve_capture_path(
            capture_path_raw.strip(),
            base_dir=base_dir,
            allowed_dirs=allowed_dirs,
        )
        if capture_path_error:
            return {"error": capture_path_error, "success": False}
        assert resolved_capture_path is not None

        try:
            capture_file = Path(resolved_capture_path)
            capture_file.parent.mkdir(parents=True, exist_ok=True)
            data, next_offset = await session.output_buffer.read_all()
            output = self._format_terminal_transcript(data, ansi_mode, session=session)
            raw_text = bytes(data).decode("utf-8", errors="replace")
            trailing_ws = re.search(r"([ \t\r\n]+)$", raw_text)
            if trailing_ws:
                suffix = trailing_ws.group(1).replace("\r\n", "\n").replace("\r", "\n")
                if suffix and not output.endswith(suffix):
                    output += suffix
            # Preserve transcript bytes on Windows too: text-mode newline
            # translation otherwise changes the evidence and byte receipt.
            encoded_output = output.encode("utf-8")
            if overwrite_capture:
                capture_file.write_bytes(encoded_output)
            else:
                with capture_file.open("ab") as handle:
                    handle.write(encoded_output)
        except OSError as exc:
            return {"error": f"{type(exc).__name__}: {exc}", "success": False}

        buffer_start_offset = int(getattr(session.output_buffer, "buffer_start_offset", 0))
        return {
            "terminal_id": str(terminal_id),
            "capture_path": resolved_capture_path,
            "bytes_written": len(encoded_output),
            "truncated": buffer_start_offset > 0,
            "buffer_start_offset": buffer_start_offset,
            "cursor": next_offset,
            "ansi_mode": ansi_mode.value,
            "status": self._derive_running_status(session),
            "is_alive": bool(getattr(session, "is_alive", False)),
            "message": "Terminal buffer exported",
            "success": True,
        }
