"""The physical Desktop-main pipe exists only in the exact viewport-owner process.

The transport may hold ephemeral recipient channels, never challenge authority.
ARQ and public ASGI handlers use the same Redis fence and exact-owner proxy.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
from concurrent.futures import Future
from queue import Full, Queue
from typing import TYPE_CHECKING, BinaryIO
from uuid import UUID

if TYPE_CHECKING:
    from .owner_login import DesktopLoginChannel

_PROTOCOL = "kait-owner-login/1"
_MAX_FRAME = 4096
_pipe: DesktopLoginPipe | None = None


class DesktopLoginPipe:
    def __init__(self, reader: BinaryIO, writer: BinaryIO):
        self._reader, self._writer = reader, writer
        self._out: Queue[bytes | None] = Queue(maxsize=8)
        self._lock = threading.Lock()
        self._launch: str | None = None
        self._closed = False
        self._pending: dict[str, Future] = {}
        self._channels: dict[str, tuple[DesktopLoginChannel, asyncio.TimerHandle]] = {}
        threading.Thread(target=self._read, daemon=True, name="desktop-login-rx").start()
        threading.Thread(target=self._write, daemon=True, name="desktop-login-tx").start()

    def _queue_locked(self, op: str, **fields) -> None:
        frame = json.dumps({"protocol": _PROTOCOL, "launchId": self._launch, "op": op, **fields},
                           separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
        if len(frame) > _MAX_FRAME:
            raise ValueError("Protected Desktop frame exceeded limit")
        self._out.put_nowait(frame)

    def _close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for future in self._pending.values():
                if not future.done():
                    future.set_result(None)
            self._pending.clear()
            self._channels.clear()
            try:
                self._out.put_nowait(None)
            except Full:
                pass

    def _write(self) -> None:
        try:
            while (frame := self._out.get()) is not None:
                with self._lock:
                    if self._closed:
                        break
                self._writer.write(frame)
                self._writer.flush()
        except Exception:
            self._close()
        finally:
            self._writer.close()

    def _read(self) -> None:
        try:
            while line := self._reader.readline(_MAX_FRAME + 1):
                if len(line) > _MAX_FRAME or not line.endswith(b"\n"):
                    break
                frame = json.loads(line)
                if type(frame) is not dict or frame.get("protocol") != _PROTOCOL:
                    break
                with self._lock:
                    if self._closed:
                        break
                    launch = frame.get("launchId")
                    if self._launch is None:
                        if (set(frame) != {"protocol", "launchId", "op"} or frame["op"] != "hello"
                                or type(launch) is not str or str(UUID(launch)) != launch):
                            break
                        self._launch = launch
                        self._queue_locked("ready")
                        continue
                    if (launch != self._launch or frame.get("op") != "enrolled"
                            or set(frame) != {"protocol", "launchId", "op", "requestId", "channel"}):
                        break
                    request = frame["requestId"]
                    future = self._pending.get(request)
                    if future is not None and not future.done():
                        payload = frame["channel"]
                        channel = None
                        if type(payload) is dict and set(payload) == {"port", "capability"}:
                            from .owner_login import DesktopLoginChannel

                            channel = DesktopLoginChannel(**payload)
                        future.set_result(channel)
        except Exception:
            pass  # Pipe frames may carry transport capabilities; never log them.
        finally:
            self._close()
            self._reader.close()

    async def enroll(self, admission: dict) -> DesktopLoginChannel | None:
        request = admission["requestId"]
        future: Future = Future()
        queued = False
        try:
            with self._lock:
                if self._closed or self._launch is None or self._pending or self._channels:
                    return None
                self._queue_locked("enroll", admission=admission)
                queued = True
                self._pending[request] = future
            async with asyncio.timeout(2):
                channel = await asyncio.shield(asyncio.wrap_future(future))
            with self._lock:
                if channel is not None and not self._closed and self._pending.get(request) is future:
                    self._pending.pop(request)
                    timer = asyncio.get_running_loop().call_later(90, self.revoke, request)
                    self._channels[request] = (channel, timer)
                    queued = False
                    return channel
        except Exception:
            pass
        finally:
            if queued:
                self.revoke(request)
        return None

    def channel(self, request: str) -> DesktopLoginChannel | None:
        with self._lock:
            item = self._channels.get(request)
            return item[0] if item and not self._closed else None

    def revoke(self, request: str) -> None:
        try:
            with self._lock:
                future = self._pending.pop(request, None)
                if future is not None and not future.done():
                    future.set_result(None)
                channel = self._channels.pop(request, None)
                if channel:
                    channel[1].cancel()
                if not self._closed and self._launch is not None:
                    self._queue_locked("revoke", requestId=request)
        except Full:
            self._close()


def get_desktop_login_pipe() -> DesktopLoginPipe | None:
    return _pipe


def _duplicate_protocol_fds() -> tuple[int, int]:
    if os.name != "nt":
        if any(not stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
            raise RuntimeError("Protected Desktop login requires inherited pipes")
        return os.dup(0), os.dup(1)

    # The windowed Engine may have no Python/CRT stdin or stdout even though
    # Electron supplied Win32 standard handles. Check the actual inherited handles.
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kind = ctypes.WinDLL("kernel32", use_last_error=True).GetFileType
    kind.argtypes, kind.restype = [wintypes.HANDLE], wintypes.DWORD
    handles = [_winapi.GetStdHandle(which) for which in (_winapi.STD_INPUT_HANDLE, _winapi.STD_OUTPUT_HANDLE)]
    if any(handle is None or kind(handle) != _winapi.FILE_TYPE_PIPE for handle in handles):
        raise RuntimeError("Protected Desktop login requires inherited pipes")
    proc = _winapi.GetCurrentProcess()
    fds = []
    try:
        for handle, access in zip(handles, (os.O_RDONLY, os.O_WRONLY), strict=True):
            copy = _winapi.DuplicateHandle(proc, handle, proc, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
            try:
                fds.append(msvcrt.open_osfhandle(copy, access | os.O_BINARY | os.O_NOINHERIT))
            except BaseException:
                _winapi.CloseHandle(copy)
                raise
        # Preserve descriptors 0/1 for ordinary stdio redirection even when a
        # windowed CRT reused either number for the duplicated protocol handles.
        if any(fd < 2 for fd in fds):
            safe = [os.dup(fd) for fd in fds]
            for fd in fds:
                os.close(fd)
            fds = safe
        return fds[0], fds[1]
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def _discard_standard_io() -> None:
    for std, access in ((0, os.O_RDONLY), (1, os.O_WRONLY)):
        fd = os.open(os.devnull, access)
        if fd != std:
            try:
                os.dup2(fd, std, inheritable=False)
            finally:
                os.close(fd)
    if os.name == "nt":
        import _winapi
        import ctypes
        import msvcrt
        from ctypes import wintypes

        update = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
        update.argtypes, update.restype = [wintypes.DWORD, wintypes.HANDLE], wintypes.BOOL
        for which, fd in ((_winapi.STD_INPUT_HANDLE, 0), (_winapi.STD_OUTPUT_HANDLE, 1)):
            if not update(which, msvcrt.get_osfhandle(fd)):
                raise OSError("Protected Desktop standard handle redirection unavailable")


def install_inherited_desktop_login_pipe() -> None:
    """Startup only: reserve inherited anonymous stdio pipes before server logging."""
    global _pipe
    if _pipe is not None:
        raise RuntimeError("Protected Desktop login pipe already reserved")
    rx, tx = _duplicate_protocol_fds()
    reader, writer = os.fdopen(rx, "rb"), os.fdopen(tx, "wb")
    try:
        _discard_standard_io()
        if sys.stdout is not None:
            sys.stdout.flush()
        _pipe = DesktopLoginPipe(reader, writer)
    except BaseException:
        reader.close()
        writer.close()
        raise
