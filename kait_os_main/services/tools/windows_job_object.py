"""Exact Windows subprocess ownership using a named Job Object.

The live Job handle is process-local. Only ``durable_metadata()`` may cross a
worker boundary; it contains a random kernel object name and no process handle,
command line, credential, or PID authorization.
"""

from __future__ import annotations

import ctypes
import logging
import re
import sys
import time
from ctypes import wintypes
from typing import Any, Mapping
from uuid import uuid4

_JOB_NAME_PATTERN = re.compile(r"^Local\\KAIT\.CUA\.[0-9a-f]{32}$")
_JOB_METADATA_VERSION = 1
_CREATE_SUSPENDED = 0x00000004
_TH32CS_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
logger = logging.getLogger(__name__)


class WindowsJobOwnershipError(RuntimeError):
    """Raised when exact Job ownership cannot be established or verified."""


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    ]


def _require_windows() -> None:
    if sys.platform != "win32":
        raise WindowsJobOwnershipError("Windows Job ownership requires Windows")


def _load_win32() -> tuple[Any, Any, Any, Any]:
    _require_windows()
    try:
        import pywintypes
        import win32api
        import win32job
        import win32process
    except ImportError as exc:  # pragma: no cover - Windows packaging contract
        raise WindowsJobOwnershipError("pywin32 is required for Windows Job ownership") from exc
    return pywintypes, win32api, win32job, win32process


def _validated_job_name(value: Any) -> str:
    name = str(value or "")
    if not _JOB_NAME_PATTERN.fullmatch(name):
        raise WindowsJobOwnershipError("invalid Windows Job authority name")
    return name


def _thread_ids_for_pid(pid: int) -> list[int]:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_snapshot = kernel32.CreateToolhelp32Snapshot
    create_snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    create_snapshot.restype = wintypes.HANDLE
    thread_first = kernel32.Thread32First
    thread_first.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    thread_first.restype = wintypes.BOOL
    thread_next = kernel32.Thread32Next
    thread_next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    thread_next.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    snapshot = create_snapshot(_TH32CS_SNAPTHREAD, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        raise WindowsJobOwnershipError(
            f"thread snapshot failed: winerror={ctypes.get_last_error()}"
        )
    try:
        entry = _THREADENTRY32()
        entry.dwSize = ctypes.sizeof(_THREADENTRY32)
        found = thread_first(snapshot, ctypes.byref(entry))
        result: list[int] = []
        while found:
            if int(entry.th32OwnerProcessID) == pid:
                result.append(int(entry.th32ThreadID))
            entry.dwSize = ctypes.sizeof(_THREADENTRY32)
            found = thread_next(snapshot, ctypes.byref(entry))
        return result
    finally:
        close_handle(snapshot)


def windows_suspended_creation_flags(*, base_flags: int = 0) -> int:
    """Return creation flags that keep the root from executing before assignment."""
    _require_windows()
    return int(base_flags) | _CREATE_SUSPENDED


def project_windows_job_authority(value: Any) -> dict[str, Any] | None:
    """Return the only durable-safe Job authority fields, or fail closed."""
    if not isinstance(value, Mapping) or value.get("version") != _JOB_METADATA_VERSION:
        return None
    try:
        name = _validated_job_name(value.get("name"))
    except WindowsJobOwnershipError:
        return None
    return {"version": _JOB_METADATA_VERSION, "name": name}


class WindowsJobOwnership:
    """Process-local live authority for one unguessable named Job Object."""

    def __init__(self, *, name: str, handle: Any) -> None:
        self._name = _validated_job_name(name)
        self._handle = handle
        self._closed = False

    @classmethod
    def create(cls) -> "WindowsJobOwnership":
        _, _, win32job, _ = _load_win32()
        name = f"Local\\KAIT.CUA.{uuid4().hex}"
        handle = win32job.CreateJobObject(None, name)
        try:
            limits = win32job.QueryInformationJobObject(
                handle,
                win32job.JobObjectExtendedLimitInformation,
            )
            basic = dict(limits.get("BasicLimitInformation") or {})
            basic["LimitFlags"] = int(basic.get("LimitFlags", 0)) | int(
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            limits["BasicLimitInformation"] = basic
            win32job.SetInformationJobObject(
                handle,
                win32job.JobObjectExtendedLimitInformation,
                limits,
            )
            return cls(name=name, handle=handle)
        except BaseException:
            handle.Close()
            raise

    @classmethod
    def open(cls, metadata: Mapping[str, Any]) -> "WindowsJobOwnership":
        if not isinstance(metadata, Mapping):
            raise WindowsJobOwnershipError("Windows Job authority metadata is required")
        if metadata.get("version") != _JOB_METADATA_VERSION:
            raise WindowsJobOwnershipError("unsupported Windows Job authority version")
        name = _validated_job_name(metadata.get("name"))
        _, _, win32job, _ = _load_win32()
        try:
            handle = win32job.OpenJobObject(win32job.JOB_OBJECT_ALL_ACCESS, False, name)
        except Exception as exc:
            raise WindowsJobOwnershipError("Windows Job authority could not be opened") from exc
        return cls(name=name, handle=handle)

    @classmethod
    def try_open(cls, metadata: Mapping[str, Any]) -> "WindowsJobOwnership | None":
        try:
            return cls.open(metadata)
        except WindowsJobOwnershipError as exc:
            cause = exc.__cause__
            winerror = getattr(cause, "winerror", None)
            if winerror in {2, 6}:
                return None
            raise

    @property
    def name(self) -> str:
        return self._name

    def durable_metadata(self) -> dict[str, Any]:
        return {"version": _JOB_METADATA_VERSION, "name": self._name}

    def _require_open(self) -> Any:
        if self._closed or self._handle is None:
            raise WindowsJobOwnershipError("Windows Job authority is closed")
        return self._handle

    def active_process_count(self) -> int:
        _, _, win32job, _ = _load_win32()
        accounting = win32job.QueryInformationJobObject(
            self._require_open(),
            win32job.JobObjectBasicAccountingInformation,
        )
        return max(0, int(accounting.get("ActiveProcesses", 0) or 0))

    def assign_and_resume(self, process: Any, *, timeout_seconds: float = 5.0) -> None:
        """Assign a CREATE_SUSPENDED Popen root before its primary thread runs."""
        _, win32api, win32job, win32process = _load_win32()
        pid = int(getattr(process, "pid", 0) or 0)
        if pid <= 0 or getattr(process, "poll", lambda: 1)() is not None:
            raise WindowsJobOwnershipError("suspended root process is unavailable")

        process_handle = None
        thread_handle = None
        assigned = False
        try:
            process_handle = win32api.OpenProcess(
                0x0001 | 0x0100 | 0x1000,
                False,
                pid,
            )
            win32job.AssignProcessToJobObject(self._require_open(), process_handle)
            assigned = True

            deadline = time.monotonic() + max(0.05, float(timeout_seconds))
            thread_ids: list[int] = []
            while time.monotonic() < deadline:
                thread_ids = _thread_ids_for_pid(pid)
                if len(thread_ids) == 1:
                    break
                if len(thread_ids) > 1:
                    raise WindowsJobOwnershipError(
                        "suspended root has multiple threads before resume"
                    )
                time.sleep(0.01)
            if len(thread_ids) != 1:
                raise WindowsJobOwnershipError("primary thread could not be identified")

            thread_handle = win32api.OpenThread(
                _THREAD_SUSPEND_RESUME,
                False,
                thread_ids[0],
            )
            previous_suspend_count = int(win32process.ResumeThread(thread_handle))
            if previous_suspend_count != 1:
                raise WindowsJobOwnershipError(
                    "primary thread was not suspended exactly once"
                )
        except BaseException:
            if assigned:
                try:
                    win32job.TerminateJobObject(self._require_open(), 1)
                except Exception:
                    logger.warning(
                        "Failed to terminate partially assigned Windows Job Object",
                        exc_info=True,
                    )
            else:
                try:
                    process.kill()
                except Exception:
                    logger.warning(
                        "Failed to kill unassigned suspended Windows process",
                        exc_info=True,
                    )
            self.close()
            raise
        finally:
            if thread_handle is not None:
                thread_handle.Close()
            if process_handle is not None:
                process_handle.Close()

    def terminate(
        self,
        *,
        exit_code: int = 1,
        timeout_seconds: float = 10.0,
    ) -> dict[str, Any]:
        _, _, win32job, _ = _load_win32()
        try:
            win32job.TerminateJobObject(self._require_open(), int(exit_code))
        except Exception as exc:
            return {
                "cleanup_complete": False,
                "active_processes": self.active_process_count(),
                "status": f"job_termination_failed:{type(exc).__name__}",
            }

        deadline = time.monotonic() + max(0.05, float(timeout_seconds))
        active = self.active_process_count()
        while active and time.monotonic() < deadline:
            time.sleep(0.02)
            active = self.active_process_count()
        return {
            "cleanup_complete": active == 0,
            "active_processes": active,
            "status": "terminated" if active == 0 else "job_processes_remained_alive",
        }

    def close(self) -> None:
        if self._closed:
            return
        handle = self._handle
        self._handle = None
        self._closed = True
        if handle is not None:
            handle.Close()

    def __enter__(self) -> "WindowsJobOwnership":
        self._require_open()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()
