"""Private, bounded Windows release-only watchdog; never dispatches a DOWN.

Arm is an acknowledged write-ahead obligation, NOT evidence of injection. Caller
must reject physical pre-held input before arm, must not DOWN on a missed ACK,
and may disarm only after its checked matching UP succeeded. The child retains
failed releases (including secure-desktop deferral) independently of the caller.
No Job termination, process termination, or failSafe wrapper is a release method.
"""
from __future__ import annotations

import ctypes
import importlib.metadata
import json
import math
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from ctypes import wintypes

MAX_ENTRIES = 64
MAX_LINE = 1024
ACK_TIMEOUT = 3.0
RGX_VERSION = "2.1.3.1"
_STARTUP_REJECTIONS = frozenset({
    "release_child_parent_identity_unverified",
    "release_child_job_query_failed",
    "release_child_job_isolation_unavailable",
})


class ReleaseSupervisorError(RuntimeError):
    """No acknowledged release obligation: caller MUST NOT dispatch DOWN."""

    def __init__(self, message: str, *, startup_cause: str | None = None):
        super().__init__(message)
        self.startup_cause = startup_cause if startup_cause in _STARTUP_REJECTIONS else None


def _load_rgx():
    if importlib.metadata.version("pydirectinput-rgx") != RGX_VERSION:
        raise ReleaseSupervisorError(f"pydirectinput-rgx must be exactly {RGX_VERSION}")
    import pydirectinput
    return pydirectinput


def _validate(kind, code, flags, mouse_data=0):
    if any(type(v) is not int for v in (code, flags, mouse_data)):
        raise ReleaseSupervisorError("release fields must be integers")
    if kind == "key":
        # code is a VK without SCANCODE, otherwise a 16-bit scan code.
        if flags not in (0, 1, 8, 9) or not 1 <= code <= (65535 if flags & 8 else 254) or mouse_data:
            raise ReleaseSupervisorError("invalid key release identity")
    elif kind == "unicode":
        if flags != 4 or not 0 <= code <= 65535 or mouse_data:
            raise ReleaseSupervisorError("invalid UTF-16 release identity")
    elif kind == "mouse":
        # flags identifies the intended DOWN; convert using a CLOSED map.
        if code != 0 or flags not in (2, 8, 32, 128):
            raise ReleaseSupervisorError("invalid mouse release identity")
        if mouse_data not in ((1, 2) if flags == 128 else (0,)):
            raise ReleaseSupervisorError("invalid mouse button data")
    else:
        raise ReleaseSupervisorError("unknown release kind")
    return kind, code, flags, mouse_data


def _default_desktop():
    # Script-mode child intentionally avoids importing services/__init__.
    if __package__:
        from .windows_desktop_guard import assert_default_input_desktop
    else:
        from windows_desktop_guard import assert_default_input_desktop
    assert_default_input_desktop()


def send_emergency_up(kind, code, flags, mouse_data=0, *, _rgx=None, _desktop=None) -> bool:
    """Checked independent UP using RGX builders, bypassing RGX failSafe only.

    Accepts exactly the same DOWN identity as arm(); never accepts arbitrary
    INPUT structures. Desktop policy still applies. False means cleanup pending.
    """
    _validate(kind, code, flags, mouse_data)
    try:
        (_desktop or _default_desktop)()
        rgx = _rgx if _rgx is not None else _load_rgx()
        if kind == "mouse":
            event = rgx._create_mouse_input(mouseData=mouse_data, dwFlags={2: 4, 8: 16, 32: 64, 128: 256}[flags])
        elif kind == "unicode" or flags & 8:
            event = rgx._create_keyboard_input(wVk=0, wScan=code, dwFlags=flags | 2)
        else:
            event = rgx._create_keyboard_input(wVk=code, wScan=0, dwFlags=flags | 2)
        return rgx._send_input([event]) == 1
    except Exception:
        # The ledger, not an exception handler, owns retry obligations.
        return False


@dataclass(frozen=True)
class _Entry:
    identity: tuple
    deadline: float


class _Ledger:
    def __init__(self, send=send_emergency_up, clock=time.monotonic):
        self.entries: dict[str, _Entry] = {}
        self.send, self.clock = send, clock

    def arm(self, kind, code, flags, mouse_data=0, ttl_seconds=120):
        identity = _validate(kind, code, flags, mouse_data)
        if type(ttl_seconds) not in (float, int) or not math.isfinite(ttl_seconds) or not 0 < ttl_seconds <= 300:
            raise ReleaseSupervisorError("hold lease must be positive and at most 300 seconds")
        if len(self.entries) >= MAX_ENTRIES or any(e.identity == identity for e in self.entries.values()):
            raise ReleaseSupervisorError("release ledger full or identity already armed")
        token = secrets.token_hex(16)
        self.entries[token] = _Entry(identity, self.clock() + ttl_seconds)
        return token

    def release(self, *, all_entries=False):
        now = self.clock()
        for token, entry in reversed(list(self.entries.items())):
            if all_entries or entry.deadline <= now:
                try:
                    released = self.send(*entry.identity)
                except Exception:
                    released = False
                if released:
                    del self.entries[token]
        return not self.entries


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        "GetProcessId": ([wintypes.HANDLE], wintypes.DWORD),
        "GetCurrentProcess": ([], wintypes.HANDLE),
        "GetProcessTimes": ([wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4, wintypes.BOOL),
        "WaitForSingleObject": ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        "IsProcessInJob": ([wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)], wintypes.BOOL),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        f = getattr(k, name)
        f.argtypes, f.restype = args, result
    return k


def _creation(k, handle):
    times = [wintypes.FILETIME() for _ in range(4)]
    if not k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        raise ReleaseSupervisorError("parent creation identity unavailable")
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def _read_messages(stream, target, ended):
    try:
        while not ended.is_set():
            line = stream.readline(MAX_LINE + 1)
            if not line or len(line) > MAX_LINE or not line.endswith(b"\n"):
                break
            message = json.loads(line)
            if not isinstance(message, dict):
                break
            target.put(message, timeout=ACK_TIMEOUT)
    except (ValueError, OSError, queue.Full):
        pass  # ended is the fail-closed signal, never a successful ACK.
    finally:
        ended.set()


def _write_message(stream, payload):
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
    if len(data) > MAX_LINE:
        raise ReleaseSupervisorError("oversized supervisor message")
    stream.write(data)
    stream.flush()


def _child_command(handle, pid, creation):
    # CPython's Windows venv redirector creates a new kill-on-close job even
    # after the caller requests breakaway (PC/launcher.c, run_child). Launch the
    # same installation's real interpreter, not that redirector. Keep isolation
    # and explicitly admit only this module and the pinned distribution path.
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    if not executable.is_file():
        raise ReleaseSupervisorError("base Python interpreter is unavailable")
    distribution = importlib.metadata.distribution("pydirectinput-rgx")
    if distribution.version != RGX_VERSION:
        raise ReleaseSupervisorError(f"pydirectinput-rgx must be exactly {RGX_VERSION}")
    dependencies = str(Path(distribution.locate_file("")).resolve())
    source = str(Path(__file__).resolve())
    bootstrap = ("import sys,runpy;sys.path[:0]=" + repr([str(Path(source).parent), dependencies])
                 + ";sys.argv=[" + repr(source) + "]+sys.argv[1:];runpy.run_path("
                 + repr(source) + ",run_name='__main__')")
    return [str(executable), "-I", "-S", "-u", "-c", bootstrap,
            "--release-child", str(int(handle)), str(pid), str(creation)]


def _supervisor_identity(pid: int | None) -> dict | None:
    """Parent side only: the child's durable process identity (pid, creation
    time, executable, command line) for the owner record, else None."""
    try:
        from kait_os_main.services.tools.shell_process_identity import capture_process_identity

        return capture_process_identity(pid)
    except Exception:
        return None


def _supervisor_privilege(pid: int | None) -> str:
    """Parent side only: ``ordinary``, ``elevated`` or ``unknown`` for the child.

    Imported on use: this file also runs as the isolated child script, which
    has no ``kait_os_main`` package.
    """
    try:
        from kait_os_main.services.computer_use.windows_classifier import (
            controller_privilege,
            default_probe,
        )

        return controller_privilege(pid, default_probe())
    except Exception:
        return "unknown"


class ReleaseSupervisor:
    """Lazy private-pipe child. No host mutation occurs merely on construction."""
    def __init__(self):
        self._process = None
        self._lock = threading.Lock()
        self._responses = queue.Queue(maxsize=2)
        self._ended = threading.Event()
        self._sequence = 0
        self._closed = False
        self._failed = False
        self._tokens = set()
        self._startup_rejection = None
        self._rejected_cleanup_complete = False
        self._identity = None

    @property
    def state(self):
        return {"armed": len(self._tokens), "failed": self._failed, "closed": self._closed,
                "cleanup_pending": bool(self._tokens)}

    def _start(self):
        if self._process is not None:
            return
        if sys.platform != "win32":
            raise ReleaseSupervisorError("Windows release supervisor required")
        k = _kernel()
        handle = k.OpenProcess(0x100000 | 0x1000, True, os.getpid())
        if not handle:
            raise ReleaseSupervisorError("cannot bind parent process handle")
        try:
            creation = _creation(k, handle)
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": [int(handle)]}
            self._process = subprocess.Popen(
                _child_command(handle, os.getpid(), creation),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, startupinfo=startup,
                creationflags=0x01000000 | 0x08000000,  # BREAKAWAY_FROM_JOB | NO_WINDOW
                bufsize=0,
            )
        except Exception as exc:
            self._failed = True
            raise ReleaseSupervisorError("release supervisor breakaway startup unavailable") from exc
        finally:
            k.CloseHandle(handle)
        threading.Thread(target=_read_messages, args=(self._process.stdout, self._responses, self._ended), daemon=True).start()
        try:
            ready = self._responses.get(timeout=ACK_TIMEOUT)
            if ready != {"ready": 1}:
                if (isinstance(ready, dict) and ready.get("ready") == 0
                        and isinstance(ready.get("cause"), str)
                        and ready.get("cause") in _STARTUP_REJECTIONS
                        and set(ready) == {"ready", "cause"}
                        and type(ready["ready"]) is int):
                    self._startup_rejection = ready["cause"]
                    raise ReleaseSupervisorError(str(ready["cause"]), startup_cause=ready["cause"])
                raise ReleaseSupervisorError("release supervisor did not verify startup")
            # Mandatory: a supervisor with administrator rights or UI access
            # could release input into elevated windows past UIPI. It inherits
            # the backend's token, so this only fails if something is wrong.
            if _supervisor_privilege(getattr(self._process, "pid", None)) != "ordinary":
                raise ReleaseSupervisorError(
                    "release supervisor privilege is elevated or unmeasured; do not dispatch"
                )
        except queue.Empty as exc:
            self._poison()
            raise ReleaseSupervisorError("release supervisor startup ACK missing; do not dispatch") from exc
        except ReleaseSupervisorError:
            self._poison()
            raise

    def _poison(self):
        self._failed = True
        if self._process is not None and self._process.stdin:
            self._process.stdin.close()  # EOF requests release, never kill the child.

    def _rpc(self, op, **fields):
        if self._closed or self._failed:
            raise ReleaseSupervisorError("supervisor unavailable; do not dispatch")
        self._start()
        self._sequence += 1
        try:
            _write_message(self._process.stdin, {"seq": self._sequence, "op": op, **fields})
            result = self._responses.get(timeout=ACK_TIMEOUT)
            if result.get("seq") != self._sequence or result.get("ok") is not True:
                raise ReleaseSupervisorError("supervisor rejected request")
            return result
        except (OSError, ValueError, queue.Empty, ReleaseSupervisorError) as exc:
            self._poison()
            raise ReleaseSupervisorError("supervisor ACK unavailable; do not dispatch") from exc

    def process_identity(self) -> dict:
        """Start the child now, before any Down, and return its process identity.

        The authority publishes it in the session's ownership record: the child
        outlives a crashed owner on purpose, so crash recovery must see it exit
        before the session's host is released. Raises ReleaseSupervisorError
        (caller MUST NOT dispatch) when the child cannot start or be identified.
        """
        with self._lock:
            if self._closed or self._failed:
                raise ReleaseSupervisorError("supervisor unavailable; do not dispatch")
            self._start()
            if self._identity is None:
                identity = _supervisor_identity(getattr(self._process, "pid", None))
                if not identity or not identity.get("create_time"):
                    raise ReleaseSupervisorError("release supervisor identity unavailable; do not dispatch")
                self._identity = dict(identity)
            return dict(self._identity)

    def arm(self, kind: str, code: int, flags: int, mouse_data: int = 0, *, ttl_seconds: float = 120) -> str:
        _validate(kind, code, flags, mouse_data)
        with self._lock:
            result = self._rpc("arm", kind=kind, code=code, flags=flags, mouse_data=mouse_data, ttl_seconds=ttl_seconds)
            token = result.get("token")
            if not isinstance(token, str) or len(token) != 32:
                self._poison()
                raise ReleaseSupervisorError("invalid arm ACK; do not dispatch")
            self._tokens.add(token)
            return token

    def disarm(self, token: str):
        with self._lock:
            if token not in self._tokens:
                raise ReleaseSupervisorError("unknown matching release token")
            self._rpc("disarm", token=token)
            self._tokens.remove(token)

    def _close_rejected_startup(self) -> bool:
        """Close only a proven pre-ledger child rejection; never restore input.

        Caller holds _lock. An empty local token set alone is not proof: the
        exact ready:0 receipt, no sent RPC, expected child exit and closed pipes
        are all required. Missed ACKs and post-arm failures remain fail closed.
        """
        if self._rejected_cleanup_complete:
            return True
        if (self._startup_rejection not in _STARTUP_REJECTIONS
                or not self._failed or self._sequence != 0 or self._tokens
                or self._process is None):
            return False
        try:
            if self._process.stdin:
                self._process.stdin.close()
            if self._process.wait(timeout=ACK_TIMEOUT) != 2:
                return False
            if self._process.stdout:
                self._process.stdout.close()
            if any(stream is not None and not stream.closed
                   for stream in (self._process.stdin, self._process.stdout)):
                return False
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return False
        self._closed = True
        self._rejected_cleanup_complete = True
        return True

    def release_all(self) -> bool:
        with self._lock:
            if self._close_rejected_startup():
                return True
            if self._process is None and not self._tokens:
                return not self._failed
            try:
                clean = self._rpc("release_all").get("released") is True
                if clean:
                    self._tokens.clear()
                return clean
            except ReleaseSupervisorError:
                return False

    def close(self) -> bool:
        with self._lock:
            if self._close_rejected_startup():
                return True
            if self._closed:
                return not self._tokens and not self._failed
            clean = not self._tokens and not self._failed
            if self._process is not None:
                try:
                    clean = self._rpc("close").get("released") is True
                    if clean:
                        self._tokens.clear()
                except ReleaseSupervisorError:
                    clean = False
                finally:
                    if self._process.stdin:
                        self._process.stdin.close()
                try:
                    clean = self._process.wait(timeout=ACK_TIMEOUT) == 0 and clean
                    if self._process.stdout:
                        self._process.stdout.close()
                except (subprocess.TimeoutExpired, OSError):
                    clean = False
            self._closed = True
            return clean


def _command(ledger, message):
    """Closed schema, no passthrough INPUT or executable payloads."""
    op, seq = message.get("op"), message.get("seq")
    schemas = {"arm": {"seq", "op", "kind", "code", "flags", "mouse_data", "ttl_seconds"},
               "disarm": {"seq", "op", "token"}, "release_all": {"seq", "op"}, "close": {"seq", "op"}}
    if type(seq) is not int or seq <= 0 or op not in schemas or set(message) != schemas[op]:
        raise ReleaseSupervisorError("invalid private protocol")
    result = {"seq": seq, "ok": True}
    if op == "arm":
        result["token"] = ledger.arm(**{k: v for k, v in message.items() if k not in ("op", "seq")})
    elif op == "disarm":
        token = message["token"]
        if not isinstance(token, str) or token not in ledger.entries:
            raise ReleaseSupervisorError("unknown or expired release obligation")
        del ledger.entries[token]
    else:
        result["released"] = ledger.release(all_entries=True)
    return result


def _child(handle, pid, creation):
    k = _kernel()
    in_job = wintypes.BOOL()
    ledger = None
    try:
        rejection = None
        if (k.GetProcessId(handle) != pid or _creation(k, handle) != creation
                or k.WaitForSingleObject(handle, 0) != 258):
            rejection = "release_child_parent_identity_unverified"
        elif not k.IsProcessInJob(k.GetCurrentProcess(), None, ctypes.byref(in_job)):
            rejection = "release_child_job_query_failed"
        elif in_job.value:
            rejection = "release_child_job_isolation_unavailable"
        if rejection is not None:
            _write_message(sys.stdout.buffer, {"ready": 0, "cause": rejection})
            return 2  # No ACK, no ledger: fail closed when breakaway is unavailable.
        rgx = _load_rgx()  # Validation only: no self-test input is sent.
        ledger = _Ledger(send=lambda *args: send_emergency_up(*args, _rgx=rgx))
        incoming, ended = queue.Queue(maxsize=2), threading.Event()
        # Raw FileIO has no buffered-reader lock held across blocking reads at
        # interpreter shutdown. Parent closes the private pipe after close ACK.
        reader = threading.Thread(target=_read_messages, args=(sys.stdin.buffer.raw, incoming, ended), daemon=True)
        reader.start()
        _write_message(sys.stdout.buffer, {"ready": 1})
        closing = False
        previous_sequence = 0
        while True:
            closing = closing or ended.is_set() or k.WaitForSingleObject(handle, 0) != 258
            ledger.release(all_entries=closing)
            if closing and not ledger.entries:
                reader.join(timeout=0.25)
                return 0
            if closing:
                time.sleep(0.1)  # cleanup_pending: no secure desktop crossing.
                continue
            try:
                message = incoming.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                if type(message.get("seq")) is not int or message["seq"] <= previous_sequence:
                    raise ReleaseSupervisorError("replayed supervisor command")
                previous_sequence = message["seq"]
                response = _command(ledger, message)
                closing = message["op"] == "close"
                _write_message(sys.stdout.buffer, response)
            except Exception:
                # Includes lost ACK: retain possibly-injected ledger and release.
                closing = True
    finally:
        # Even an unexpected loop/transport exception retains release ownership.
        # Secure desktop or failed SendInput keeps this release-only child alive.
        if ledger is not None:
            while not ledger.release(all_entries=True):
                time.sleep(0.1)
        k.CloseHandle(handle)


if __name__ == "__main__":
    if len(sys.argv) != 5 or sys.argv[1] != "--release-child" or sys.platform != "win32":
        raise SystemExit(2)
    raise SystemExit(_child(*(int(value) for value in sys.argv[2:])))
