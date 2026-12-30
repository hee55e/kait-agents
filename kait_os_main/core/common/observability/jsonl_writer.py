"""Bounded, process-safe append primitive for non-authoritative JSONL telemetry."""

from __future__ import annotations

import atexit
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

AppendStatus = Literal["written", "capped", "rotate_required", "lock_timeout", "io_error"]


@dataclass(frozen=True, slots=True)
class JsonlAppendResult:
    status: AppendStatus
    observed_file_bytes: int | None = None
    error_type: str | None = None
    records_written: int = 0


class _PathAppender:
    """Process-local descriptor owner with a cross-process byte-range lock."""

    def __init__(self, file_path: str) -> None:
        self.file_path = os.path.abspath(file_path)
        self.lock_path = f"{self.file_path}.lock"
        self.thread_lock = threading.Lock()
        self.data_fd: int | None = None
        self.lock_fd: int | None = None
        self.data_identity: tuple[int, int] | None = None

    def _ensure_open(self) -> None:
        if self.data_fd is None or self.lock_fd is None:
            Path(self.file_path).parent.mkdir(parents=True, exist_ok=True)
        append_flags = os.O_APPEND | os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
        if self.data_fd is not None and self.data_identity is not None:
            try:
                path_stat = os.stat(self.file_path)
                path_identity = (path_stat.st_dev, path_stat.st_ino)
            except FileNotFoundError:
                path_identity = None
            if path_identity != self.data_identity:
                self._close_data_fd()
        if self.data_fd is None:
            self.data_fd = os.open(self.file_path, append_flags, 0o600)
            opened_stat = os.fstat(self.data_fd)
            self.data_identity = (opened_stat.st_dev, opened_stat.st_ino)
        if self.lock_fd is None:
            lock_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
            self.lock_fd = os.open(self.lock_path, lock_flags, 0o600)
            if os.fstat(self.lock_fd).st_size == 0:
                os.write(self.lock_fd, b"\0")

    def _acquire_process_lock(self, timeout_seconds: float) -> bool:
        assert self.lock_fd is not None
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    os.lseek(self.lock_fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.lock_fd, msvcrt.LK_NBLCK, 1)
                    return True
                except OSError:
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.001)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.001)

    def _release_process_lock(self) -> None:
        assert self.lock_fd is not None
        if os.name == "nt":
            import msvcrt

            os.lseek(self.lock_fd, 0, os.SEEK_SET)
            msvcrt.locking(self.lock_fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.lock_fd, fcntl.LOCK_UN)

    def append(
        self,
        records: tuple[bytes, ...],
        *,
        max_file_bytes: int | None,
        cap_marker: bytes | None,
        lock_timeout_seconds: float,
        rotate_on_cap: bool = False,
        close_after_write: bool = False,
    ) -> JsonlAppendResult:
        with self.thread_lock:
            acquired = False
            try:
                self._ensure_open()
                if not self._acquire_process_lock(lock_timeout_seconds):
                    return JsonlAppendResult("lock_timeout")
                acquired = True
                current_size = os.fstat(self.data_fd).st_size
                if current_size:
                    # Preserve a torn record as evidence, but separate it from
                    # the next append after a crash or partial filesystem write.
                    os.lseek(self.data_fd, -1, os.SEEK_END)
                    if os.read(self.data_fd, 1) != b"\n":
                        if rotate_on_cap and max_file_bytes is not None and current_size >= max_file_bytes:
                            return JsonlAppendResult("rotate_required", observed_file_bytes=current_size)
                        _write_all(self.data_fd, b"\n")
                        current_size += 1
                writable: list[bytes] = []
                next_size = current_size
                capped = False
                for record in records:
                    if max_file_bytes is not None and next_size + len(record) > max_file_bytes:
                        capped = True
                        break
                    writable.append(record)
                    next_size += len(record)
                if writable:
                    _write_all(self.data_fd, b"".join(writable))
                if capped:
                    if rotate_on_cap:
                        return JsonlAppendResult("rotate_required", observed_file_bytes=next_size, records_written=len(writable))
                    if next_size <= max_file_bytes and cap_marker:
                        _write_all(self.data_fd, cap_marker)
                    return JsonlAppendResult("capped", observed_file_bytes=next_size)
                return JsonlAppendResult("written", observed_file_bytes=next_size, records_written=len(writable))
            except OSError as exc:
                self._close_data_fd()
                return JsonlAppendResult("io_error", error_type=type(exc).__name__)
            finally:
                if acquired:
                    try:
                        self._release_process_lock()
                    except OSError:
                        self._close_unlocked()
                if close_after_write:
                    self._close_unlocked()

    def _close_data_fd(self) -> None:
        if self.data_fd is not None:
            try:
                os.close(self.data_fd)
            except OSError:
                pass
            self.data_fd = None
            self.data_identity = None

    def _close_unlocked(self) -> None:
        self._close_data_fd()
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def close(self) -> None:
        with self.thread_lock:
            self._close_unlocked()


_APPENDERS_LOCK = threading.Lock()
_APPENDERS: dict[str, _PathAppender] = {}


def _write_all(descriptor: int | None, payload: bytes) -> None:
    if descriptor is None:
        raise OSError("JSONL append descriptor is unavailable")
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("JSONL append made no progress")
        view = view[written:]


def _get_appender(file_path: str) -> _PathAppender:
    key = os.path.normcase(os.path.abspath(file_path))
    with _APPENDERS_LOCK:
        appender = _APPENDERS.get(key)
        if appender is None:
            appender = _PathAppender(file_path)
            _APPENDERS[key] = appender
        return appender


def append_jsonl_records(
    file_path: str,
    lines: tuple[str, ...],
    *,
    max_file_bytes: int | None = None,
    cap_marker: str | None = None,
    lock_timeout_seconds: float = 0.25,
    rotate_on_cap: bool = False,
    close_after_write: bool = False,
) -> JsonlAppendResult:
    """Append a bounded ordered batch under one process lock."""
    records = tuple(f"{line.rstrip(chr(10)).rstrip(chr(13))}\n".encode("utf-8") for line in lines)
    marker = None if cap_marker is None else f"{cap_marker.rstrip(chr(10)).rstrip(chr(13))}\n".encode("utf-8")
    # Transient segmented files must not accumulate process-local cache entries.
    appender = _PathAppender(file_path) if close_after_write else _get_appender(file_path)
    return appender.append(
        records,
        max_file_bytes=max_file_bytes,
        cap_marker=marker,
        lock_timeout_seconds=lock_timeout_seconds,
        rotate_on_cap=rotate_on_cap,
        close_after_write=close_after_write,
    )


def append_jsonl_record(
    file_path: str,
    line: str,
    *,
    max_file_bytes: int | None = None,
    cap_marker: str | None = None,
    lock_timeout_seconds: float = 0.25,
    rotate_on_cap: bool = False,
    close_after_write: bool = False,
) -> JsonlAppendResult:
    """Append one pre-serialized record under a bounded process lock."""
    return append_jsonl_records(
        file_path,
        (line,),
        max_file_bytes=max_file_bytes,
        cap_marker=cap_marker,
        lock_timeout_seconds=lock_timeout_seconds,
        rotate_on_cap=rotate_on_cap,
        close_after_write=close_after_write,
    )



@contextmanager
def jsonl_process_lock(file_path: str, *, timeout_seconds: float = 0.25):
    """Serialize a multi-file JSONL maintenance decision across processes."""
    appender = _PathAppender(file_path)
    acquired = False
    try:
        appender._ensure_open()
        if not appender._acquire_process_lock(timeout_seconds):
            yield False
            return
        acquired = True
        yield True
    finally:
        if acquired:
            try:
                appender._release_process_lock()
            except OSError:
                pass
        appender.close()


def close_jsonl_appender(file_path: str) -> None:
    key = os.path.normcase(os.path.abspath(file_path))
    with _APPENDERS_LOCK:
        appender = _APPENDERS.pop(key, None)
    if appender is not None:
        appender.close()

def close_jsonl_appenders() -> None:
    with _APPENDERS_LOCK:
        appenders = list(_APPENDERS.values())
        _APPENDERS.clear()
    for appender in appenders:
        appender.close()


atexit.register(close_jsonl_appenders)

__all__ = ["JsonlAppendResult", "append_jsonl_record", "append_jsonl_records", "close_jsonl_appenders", "close_jsonl_appender", "jsonl_process_lock"]
