"""
TerminalSession - Individual terminal instance with process and output buffer.

Lifecycle:
1. spawn() -> process started, output readers attached
2. send(input) -> write to stdin
3. read(offset) -> get buffered output from offset
4. close() -> graceful termination
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.services.system import app_paths

from .buffer import OutputBuffer
from .cwd_state_store import TerminalCWDStateStore
from .input_normalizer import (
    append_terminal_enter,
    coerce_windows_terminal_text_from_bytes,
    resolve_terminal_key_input,
)
from .session_models import TerminalConfig, TerminalStatus
from .session_spawn import build_spawn_environment, resolve_shell, resolve_shell_candidates, spawn_terminal_backend

logger = logging.getLogger(__name__)


_COMMAND_CHAIN_SPLIT_RE = re.compile(r"(?:&&|\|\||[;&])")
_CD_COMMAND_RE = re.compile(r"^(?:cd|chdir)\b(.*)$", re.IGNORECASE)
_CMD_CD_DRIVE_SWITCH_RE = re.compile(r"^/d\s+(.+)$", re.IGNORECASE)
_SET_LOCATION_COMMAND_RE = re.compile(r"^(?:set-location|sl|pushd)\b\s+(.+)$", re.IGNORECASE)
_WINDOWS_READ_IDLE_SLEEP_SECONDS = 0.01
_TERMINAL_INPUT_CHUNK_BYTES = 4096
_TERMINAL_INPUT_CHUNK_DELAY_SECONDS = 0.001


def _path_is_within(path: str, root: str) -> bool:
    try:
        path_common = os.path.commonpath([path, root])
    except ValueError:
        return False
    if sys.platform == "win32":
        return path_common.casefold() == root.casefold()
    return path_common == root


def _is_allowed_spawn_cwd(path: str, allowed_dirs: list[str]) -> bool:
    if not allowed_dirs:
        return True
    return any(_path_is_within(path, root) for root in allowed_dirs)


class TerminalSession:
    """
    Individual terminal instance with process management.

    Features:
    - Subprocess/PTY management with stdin/stdout
    - Output buffering for reconnection
    - Async output reading
    - Graceful termination
    """

    def __init__(
        self,
        terminal_id: UUID,
        user_id: UUID,
        config: TerminalConfig | None = None,
        buffer_size: int = 2_000_000,
        on_output: Callable[[bytes, bool], Awaitable[None]] | None = None,
        on_exit: Callable[[int, int | None], Awaitable[None]] | None = None,
    ):
        self.terminal_id = terminal_id
        self.user_id = user_id
        self.config = config or TerminalConfig()
        self.output_buffer = OutputBuffer(max_size=buffer_size)

        self._process: asyncio.subprocess.Process | None = None
        self._status = TerminalStatus.PENDING
        self._exit_code: int | None = None
        self._exit_signal: int | None = None
        self.last_error: str | None = None

        self.created_at = time.time()
        self.last_activity = time.time()
        self.started_at: float | None = None
        self.exited_at: float | None = None

        self._connected_clients: set[str] = set()
        self._output_queue: asyncio.Queue = asyncio.Queue()
        self._output_signal = asyncio.Event()

        self._on_output = on_output
        self._on_exit = on_exit
        self._reader_task: asyncio.Task | None = None

        # Unix PTY
        self._master_fd: int | None = None
        # Windows pywinpty.PtyProcess
        self._pty_proc: Any | None = None
        self._use_pipe_io = False
        self._resolved_shell: str | None = None

        self._cwd_state_store = TerminalCWDStateStore()
        self._current_cwd: str | None = None

    @property
    def status(self) -> TerminalStatus:
        return self._status

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def is_alive(self) -> bool:
        if sys.platform == "win32" and self._pty_proc is not None:
            try:
                return bool(self._pty_proc.isalive())
            except Exception:
                return False

        if self._process is not None:
            return self._process.returncode is None

        return False

    @property
    def connected_client_count(self) -> int:
        return len(self._connected_clients)

    def _resolve_spawn_cwd(self) -> str:
        explicit_cwd = str(self.config.working_dir or "").strip()
        sandbox_root = str(self.config.sandbox_root or "").strip()
        default_cwd = sandbox_root or str(app_paths.get_app_data_root())
        allowed_dirs = [
            os.path.abspath(str(entry))
            for entry in (self.config.allowed_working_directories or [])
            if isinstance(entry, str) and entry.strip() and os.path.isdir(str(entry))
        ]
        if allowed_dirs and (not os.path.isdir(default_cwd) or not _is_allowed_spawn_cwd(os.path.abspath(default_cwd), allowed_dirs)):
            default_cwd = allowed_dirs[0]

        if explicit_cwd:
            candidate_cwd = os.path.expanduser(explicit_cwd)
            if not os.path.isabs(candidate_cwd):
                candidate_cwd = os.path.join(default_cwd, candidate_cwd)
            if not os.path.isdir(candidate_cwd):
                raise FileNotFoundError(f"Working directory not found: {candidate_cwd}")
            resolved_cwd = os.path.abspath(candidate_cwd)
            if allowed_dirs and not _is_allowed_spawn_cwd(resolved_cwd, allowed_dirs):
                raise PermissionError(f"Working directory not allowed by sandbox policy: {resolved_cwd}")
            return resolved_cwd

        recovered_cwd = self._cwd_state_store.load_last_cwd(
            user_id=self.user_id,
            terminal_id=self.terminal_id,
        )
        if recovered_cwd and os.path.isdir(recovered_cwd):
            recovered_cwd = os.path.abspath(recovered_cwd)
            if allowed_dirs and not _is_allowed_spawn_cwd(recovered_cwd, allowed_dirs):
                logger.warning(
                    "[TerminalSession] Persisted cwd outside sandbox policy for terminal %s: %s",
                    self.terminal_id,
                    recovered_cwd,
                )
                recovered_cwd = None
        if recovered_cwd and os.path.isdir(recovered_cwd):
            logger.info(
                "[TerminalSession] Recovered persisted cwd for terminal %s: %s",
                self.terminal_id,
                recovered_cwd,
            )
            return os.path.abspath(recovered_cwd)
        if recovered_cwd:
            logger.warning(
                "[TerminalSession] Persisted cwd is invalid for terminal %s: %s",
                self.terminal_id,
                recovered_cwd,
            )

        if not os.path.isdir(default_cwd):
            raise FileNotFoundError(f"Working directory not found: {default_cwd}")
        resolved_default_cwd = os.path.abspath(default_cwd)
        if allowed_dirs and not _is_allowed_spawn_cwd(resolved_default_cwd, allowed_dirs):
            raise PermissionError(f"Working directory not allowed by sandbox policy: {resolved_default_cwd}")
        return resolved_default_cwd

    def _persist_current_cwd(self) -> None:
        if not self._current_cwd:
            return
        try:
            self._cwd_state_store.save_last_cwd(
                user_id=self.user_id,
                terminal_id=self.terminal_id,
                cwd=self._current_cwd,
            )
        except Exception as exc:
            logger.warning(
                "[TerminalSession] Failed to persist cwd (terminal=%s, cwd=%s, error=%s: %s)",
                self.terminal_id,
                self._current_cwd,
                type(exc).__name__,
                exc,
            )

    async def spawn(self) -> bool:
        if self._status != TerminalStatus.PENDING:
            logger.warning("Terminal %s already spawned (status=%s)", self.terminal_id, self._status)
            self.last_error = f"Terminal already spawned (status={self._status})"
            return False

        try:
            shell_candidates = list(self.config.shell_candidates or [])
            if not shell_candidates:
                shell_candidates = resolve_shell_candidates(
                    self.config.shell,
                    shell_mode=self.config.shell_mode,
                    strict=bool(self.config.strict_shell_selection),
                )
            if not shell_candidates:
                raise RuntimeError("No shell candidate resolved")
            cwd = self._resolve_spawn_cwd()
            self._current_cwd = cwd
            self.config.working_dir = cwd
            self._persist_current_cwd()

            env = build_spawn_environment(self.config)
            selected_candidate: str | None = None
            spawn_errors: list[str] = []
            for candidate in shell_candidates:
                try:
                    logger.info("Spawning terminal %s: shell=%s, cwd=%s", self.terminal_id, candidate, cwd)
                    await spawn_terminal_backend(self, shell=candidate, cwd=cwd, env=env)
                    selected_candidate = candidate
                    break
                except Exception as spawn_error:
                    spawn_errors.append(f"{candidate}: {type(spawn_error).__name__}: {spawn_error}")
                    self._process = None
                    self._pty_proc = None
                    self._use_pipe_io = False
                    if self._master_fd is not None:
                        try:
                            os.close(self._master_fd)
                        except OSError:
                            pass
                        self._master_fd = None

            if not selected_candidate:
                detail = " | ".join(spawn_errors) if spawn_errors else "unknown spawn error"
                raise RuntimeError(f"Shell spawn failed for all candidates: {detail}")

            self._resolved_shell = selected_candidate
            self._status = TerminalStatus.RUNNING
            self.last_error = None
            self.started_at = time.time()
            self.last_activity = time.time()

            self._reader_task = asyncio.create_task(self._read_output())

            pid = self._process.pid if self._process else (self._pty_proc.pid if self._pty_proc else "unknown")
            logger.info("Terminal %s started with PID %s", self.terminal_id, pid)
            return True

        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.error("Failed to spawn terminal %s: %s", self.terminal_id, error_msg, exc_info=True)
            self._status = TerminalStatus.ERROR
            self.last_error = error_msg
            return False

    async def _read_master_fd_nonblocking(self, size: int = 4096) -> bytes:
        if self._master_fd is None:
            return b""

        loop = asyncio.get_running_loop()
        future: asyncio.Future[bytes] = loop.create_future()
        fd = self._master_fd

        def _on_readable() -> None:
            if future.done():
                return
            try:
                chunk = os.read(fd, size)
                future.set_result(chunk)
            except OSError as exc:
                future.set_exception(exc)
            finally:
                try:
                    loop.remove_reader(fd)
                except Exception:
                    pass

        loop.add_reader(fd, _on_readable)
        try:
            return await future
        except asyncio.CancelledError:
            try:
                loop.remove_reader(fd)
            except Exception:
                pass
            raise

    async def _read_windows_pty_nonblocking(self) -> bytes:
        if self._pty_proc is None:
            return b""

        try:
            # pywinpty PTY.read(blocking=False): non-blocking named-pipe read
            raw = self._pty_proc.read(blocking=False)
        except Exception as exc:
            if not self.is_alive:
                return b""
            raise RuntimeError(f"pywinpty read failed: {type(exc).__name__}: {exc}") from exc

        if raw is None:
            return b""
        if isinstance(raw, bytes):
            return raw
        return str(raw).encode("utf-8", errors="replace")

    async def _read_output(self) -> None:
        try:
            idle_sleep = _WINDOWS_READ_IDLE_SLEEP_SECONDS
            max_sleep = 0.1  # 100ms

            while True:
                data: bytes | None = None

                if sys.platform == "win32" and self._pty_proc is not None:
                    data = await self._read_windows_pty_nonblocking()
                    if not data:
                        if self.is_alive:
                            await asyncio.sleep(idle_sleep)
                            idle_sleep = min(max_sleep, idle_sleep * 1.5)
                            continue
                        break
                    else:
                        idle_sleep = _WINDOWS_READ_IDLE_SLEEP_SECONDS
                elif self._master_fd is not None:
                    try:
                        data = await self._read_master_fd_nonblocking(4096)
                    except OSError:
                        break
                    if not data:
                        break
                else:
                    break

                self.last_activity = time.time()

                write_offset = await self.output_buffer.write(data)
                await self._output_queue.put((data, False, write_offset))
                self._output_signal.set()

                if self._on_output:
                    try:
                        await self._on_output(data, False)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.error("Terminal %s stream read failed: %s", self.terminal_id, error_msg, exc_info=True)
            self.last_error = f"read_output:{error_msg}"
        finally:
            try:
                self._exit_code = 0
                if self._process:
                    await self._process.wait()
                    self._exit_code = self._process.returncode
                elif sys.platform == "win32" and self._pty_proc is not None:
                    exit_status = None
                    try:
                        exit_status = self._pty_proc.get_exitstatus()
                    except Exception:
                        exit_status = None
                    self._exit_code = exit_status

                if self._status not in (TerminalStatus.TERMINATED, TerminalStatus.ERROR):
                    self._status = TerminalStatus.EXITED
                self.exited_at = time.time()
                logger.info("Terminal %s exited.", self.terminal_id)

                if self._on_exit:
                    await self._on_exit(self._exit_code, self._exit_signal)

                await self._output_queue.put(None)
                self._output_signal.set()
            except Exception as exc:
                logger.error("Terminal %s reader finalization error: %s", self.terminal_id, exc, exc_info=True)

    @staticmethod
    def _strip_wrapping_quotes(value: str) -> str:
        text = value.strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
            return text[1:-1].strip()
        return text

    def _normalize_cwd_candidate(self, raw_path: str) -> str | None:
        value = self._strip_wrapping_quotes(str(raw_path or "").strip())
        if not value:
            return self._current_cwd

        value = os.path.expandvars(os.path.expanduser(value))
        if not os.path.isabs(value):
            base = self._current_cwd or self.config.working_dir or str(app_paths.get_app_data_root())
            value = os.path.join(base, value)
        normalized = os.path.abspath(value)
        if not os.path.isdir(normalized):
            return None
        return normalized

    def _resolve_cwd_from_command(self, command: str) -> str | None:
        statement = str(command or "").strip()
        if not statement:
            return None

        cd_match = _CD_COMMAND_RE.match(statement)
        if cd_match:
            cd_arg = (cd_match.group(1) or "").strip()
            if not cd_arg:
                return self._current_cwd
            drive_match = _CMD_CD_DRIVE_SWITCH_RE.match(cd_arg)
            if drive_match:
                cd_arg = drive_match.group(1).strip()
            return self._normalize_cwd_candidate(cd_arg)

        set_location_match = _SET_LOCATION_COMMAND_RE.match(statement)
        if set_location_match:
            location_arg = set_location_match.group(1).strip()
            lowered = location_arg.lower()
            if lowered.startswith("-path "):
                location_arg = location_arg[6:].strip()
            elif lowered.startswith("-literalpath "):
                location_arg = location_arg[13:].strip()
            return self._normalize_cwd_candidate(location_arg)

        return None

    def _resolve_cwd_from_input(self, data: str) -> str | None:
        if "\n" not in data and "\r" not in data:
            return None

        resolved: str | None = None
        for raw_line in data.splitlines():
            for statement in _COMMAND_CHAIN_SPLIT_RE.split(raw_line):
                maybe_cwd = self._resolve_cwd_from_command(statement)
                if maybe_cwd:
                    resolved = maybe_cwd
        return resolved

    def _allowed_cwd_roots(self) -> list[str]:
        roots = [
            os.path.abspath(str(entry))
            for entry in (self.config.allowed_working_directories or [])
            if isinstance(entry, str) and entry.strip() and os.path.isdir(str(entry))
        ]
        sandbox_root = str(self.config.sandbox_root or "").strip()
        if sandbox_root and os.path.isdir(sandbox_root):
            resolved_root = os.path.abspath(sandbox_root)
            if resolved_root not in roots:
                roots.append(resolved_root)
        return roots

    def _validate_tracked_cwd_input(self, data: str) -> str | None:
        next_cwd = self._resolve_cwd_from_input(data)
        if not next_cwd:
            return None
        allowed_roots = self._allowed_cwd_roots()
        if allowed_roots and not _is_allowed_spawn_cwd(next_cwd, allowed_roots):
            raise PermissionError(f"Working directory not allowed by terminal policy: {next_cwd}")
        return next_cwd

    def _maybe_track_cwd_from_input(self, data: str, *, resolved_cwd: str | None = None) -> None:
        next_cwd = resolved_cwd or self._resolve_cwd_from_input(data)
        if not next_cwd or next_cwd == self._current_cwd:
            return
        self._current_cwd = next_cwd
        self.config.working_dir = next_cwd
        self._persist_current_cwd()

    @staticmethod
    def _normalize_windows_input_payload(data: str) -> str:
        text = str(data or "")
        if not text:
            return text
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        return normalized.replace("\n", "\r\n")

    @staticmethod
    def _encode_text_payload(data: str, *, normalize_newlines: bool) -> tuple[str, bytes]:
        payload_text = str(data or "")
        if normalize_newlines and sys.platform == "win32":
            payload_text = TerminalSession._normalize_windows_input_payload(payload_text)
        payload_bytes = payload_text.encode("utf-8")
        return payload_text, payload_bytes

    @staticmethod
    def _iter_text_chunks(payload_text: str, *, chunk_bytes: int) -> list[str]:
        if not payload_text:
            return [""]
        chunks: list[str] = []
        current_chars: list[str] = []
        current_bytes = 0

        for char in payload_text:
            encoded = char.encode("utf-8")
            encoded_len = len(encoded)
            if current_chars and current_bytes + encoded_len > chunk_bytes:
                chunks.append("".join(current_chars))
                current_chars = [char]
                current_bytes = encoded_len
                continue
            current_chars.append(char)
            current_bytes += encoded_len

        if current_chars:
            chunks.append("".join(current_chars))
        return chunks or [""]

    async def _write_windows_text_payload(self, payload_text: str) -> None:
        assert self._pty_proc is not None
        chunks = self._iter_text_chunks(payload_text, chunk_bytes=_TERMINAL_INPUT_CHUNK_BYTES)
        for index, chunk in enumerate(chunks):
            self._pty_proc.write(chunk)
            if index + 1 < len(chunks):
                await asyncio.sleep(_TERMINAL_INPUT_CHUNK_DELAY_SECONDS)

    async def _write_posix_payload(self, payload_bytes: bytes) -> None:
        assert self._master_fd is not None
        view = memoryview(payload_bytes)
        while view:
            chunk = view[:_TERMINAL_INPUT_CHUNK_BYTES]
            written = os.write(self._master_fd, chunk)
            if written <= 0:
                raise RuntimeError("terminal write returned 0 bytes")
            view = view[written:]
            if view:
                await asyncio.sleep(_TERMINAL_INPUT_CHUNK_DELAY_SECONDS)

    async def _write_text_input(self, data: str, *, normalize_newlines: bool, track_cwd: bool) -> bool:
        payload_text, payload_bytes = self._encode_text_payload(data, normalize_newlines=normalize_newlines)
        return await self._write_payload(payload_text=payload_text, payload_bytes=payload_bytes, track_cwd=track_cwd)

    async def _write_bytes_input(self, payload: bytes, *, track_cwd: bool) -> bool:
        raw_payload = bytes(payload or b"")
        return await self._write_payload(payload_text=None, payload_bytes=raw_payload, track_cwd=track_cwd)

    async def _write_payload(self, *, payload_text: str | None, payload_bytes: bytes, track_cwd: bool) -> bool:
        if not self.is_alive:
            logger.warning("Cannot send to terminal %s: process not alive", self.terminal_id)
            return False

        try:
            tracked_cwd: str | None = None
            if track_cwd and payload_text is not None:
                tracked_cwd = self._validate_tracked_cwd_input(payload_text)

            if sys.platform == "win32" and self._pty_proc is not None:
                text_payload = payload_text if payload_text is not None else coerce_windows_terminal_text_from_bytes(payload_bytes)
                if track_cwd and payload_text is None:
                    tracked_cwd = self._validate_tracked_cwd_input(text_payload)
                await self._write_windows_text_payload(text_payload)
                self.last_activity = time.time()
                if track_cwd:
                    self._maybe_track_cwd_from_input(text_payload, resolved_cwd=tracked_cwd)
                return True

            if self._master_fd is not None:
                await self._write_posix_payload(payload_bytes)
                self.last_activity = time.time()
                if track_cwd and payload_text is not None:
                    self._maybe_track_cwd_from_input(payload_text, resolved_cwd=tracked_cwd)
                return True

            return False
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.error("Failed to send to terminal %s: %s", self.terminal_id, error_msg, exc_info=True)
            self.last_error = f"send:{error_msg}"
            return False

    async def send(self, data: str) -> bool:
        return await self._write_text_input(data, normalize_newlines=True, track_cwd=True)

    async def send_raw(self, data: str) -> bool:
        return await self._write_text_input(data, normalize_newlines=False, track_cwd=False)

    async def send_bytes(self, payload: bytes) -> bool:
        return await self._write_bytes_input(payload, track_cwd=False)

    async def send_key(self, key: str, *, repeat: int = 1) -> bool:
        payload = resolve_terminal_key_input(key, repeat=repeat)
        return await self._write_text_input(payload, normalize_newlines=False, track_cwd=False)

    async def send_line(self, line: str) -> bool:
        return await self.send(append_terminal_enter(line, add_newline=True))

    async def get_output_event(self, timeout: float | None = None) -> tuple | None:
        if timeout:
            return await asyncio.wait_for(self._output_queue.get(), timeout)
        return await self._output_queue.get()

    async def read_from(self, offset: int) -> tuple:
        return await self.output_buffer.read_from(offset)

    async def wait_for_output_since(self, offset: int, wait_ms: int) -> None:
        if wait_ms <= 0:
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + (wait_ms / 1000)

        while True:
            if self.output_buffer.total_bytes_written > offset or not self.is_alive:
                return

            remaining = deadline - loop.time()
            if remaining <= 0:
                return

            self._output_signal.clear()
            if self.output_buffer.total_bytes_written > offset or not self.is_alive:
                return

            try:
                await asyncio.wait_for(self._output_signal.wait(), timeout=remaining)
            except TimeoutError:
                return

    async def close(self, force: bool = False, timeout: float = 5.0) -> None:
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await asyncio.wait_for(self._reader_task, timeout=1.0)
            except (TimeoutError, asyncio.CancelledError):
                pass

        if self.is_alive:
            try:
                if sys.platform == "win32" and self._pty_proc is not None:
                    pid = getattr(self._pty_proc, "pid", None)
                    if not force:
                        try:
                            self._pty_proc.write("exit\r\n")
                        except Exception:
                            pass

                        deadline = time.time() + max(0.1, timeout)
                        while self._pty_proc.isalive() and time.time() < deadline:
                            await asyncio.sleep(0.02)

                    if force or self._pty_proc.isalive():
                        if pid:
                            try:
                                subprocess.run(
                                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    check=False,
                                )
                            except Exception:
                                pass

                    try:
                        if hasattr(self._pty_proc, "cancel_io"):
                            self._pty_proc.cancel_io()
                    except Exception:
                        pass
                elif self._process:
                    if force:
                        self._process.kill()
                    else:
                        self._process.terminate()
                    try:
                        await asyncio.wait_for(self._process.wait(), timeout=timeout)
                    except TimeoutError:
                        self._process.kill()
                        await self._process.wait()

                self._status = TerminalStatus.TERMINATED
                self.exited_at = time.time()
            except Exception as exc:
                logger.error("Error closing terminal %s: %s", self.terminal_id, exc, exc_info=True)

        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None

        self._output_signal.set()
        logger.info("Terminal %s closed", self.terminal_id)

    def add_client(self, client_id: str) -> None:
        self._connected_clients.add(client_id)
        self.last_activity = time.time()

    def remove_client(self, client_id: str) -> None:
        self._connected_clients.discard(client_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "terminal_id": str(self.terminal_id),
            "user_id": str(self.user_id),
            "status": self._status.value,
            "shell": self._resolved_shell or self.config.shell or resolve_shell(""),
            "shell_mode": self.config.shell_mode,
            "working_dir": self.config.working_dir,
            "sandbox_root": self.config.sandbox_root,
            "cols": self.config.cols,
            "rows": self.config.rows,
            "ansi_mode": self.config.ansi_mode.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "exited_at": self.exited_at,
            "last_activity": self.last_activity,
            "exit_code": self._exit_code,
            "is_alive": self.is_alive,
            "connected_clients": len(self._connected_clients),
            "buffer_size": self.output_buffer.current_size,
            "buffer_offset": self.output_buffer.total_bytes_written,
        }

    def __repr__(self) -> str:
        return f"TerminalSession(id={self.terminal_id}, status={self._status.value})"
