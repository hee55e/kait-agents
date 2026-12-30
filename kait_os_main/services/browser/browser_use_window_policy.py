from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from importlib import import_module
from types import ModuleType
from typing import Any, Callable

logger = logging.getLogger(__name__)
BROWSER_USE_NONACTIVATING_WINDOW_PATCH_VERSION = 12
BROWSER_USE_WINDOWS_SHOW_NO_ACTIVATE = 4
BROWSER_USE_WINDOWS_EVENT_SYSTEM_FOREGROUND = 0x0003

BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE = 0x8000
BROWSER_USE_WINDOWS_EVENT_OBJECT_DESTROY = 0x8001
BROWSER_USE_WINDOWS_EVENT_OBJECT_SHOW = 0x8002
_BROWSER_USE_WINDOW_INITIAL_PROTECTION_SECONDS = 35.0
_BROWSER_USE_WINDOW_STARTUP_QUIET_SECONDS = 10.0
_BROWSER_USE_WINDOW_ABSOLUTE_MAX_SECONDS = 60.0
_BROWSER_USE_WINDOW_GUARD_POLL_SECONDS = 0.025
_BROWSER_USE_WINDOW_INITIAL_ACTIVATION_GRACE_SECONDS = 2.0
_BROWSER_USE_WINDOW_USER_ACTIVATION_CONFIRM_SECONDS = 1.0
_BROWSER_USE_WINDOW_CLEANUP_RETRY_SECONDS = 0.05
_BROWSER_USE_WINDOWS_POSITION_NO_SIZE = 0x0001
_BROWSER_USE_WINDOWS_POSITION_NO_MOVE = 0x0002
_BROWSER_USE_WINDOWS_POSITION_NO_ZORDER = 0x0004
_BROWSER_USE_WINDOWS_POSITION_NO_ACTIVATE = 0x0010
_BROWSER_USE_WINDOWS_POSITION_FRAME_CHANGED = 0x0020
_BROWSER_USE_WINDOWS_POSITION_SHOW_WINDOW = 0x0040
_BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE = -20
_BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE = 0x08000000
_BROWSER_USE_CHROMIUM_ACTIVATABLE_WINDOW_CLASS = "Chrome_WidgetWin_1"
_BROWSER_USE_WINDOWS_WINDOW_CLASS_BUFFER_CHARS = 256
_BROWSER_USE_WINDOWS_GET_ANCESTOR_ROOT = 2
_BROWSER_USE_WINDOWS_OBJECT_WINDOW = 0
_BROWSER_USE_WINDOWS_CHILD_SELF = 0
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_LEFT_MOUSE = 0x01
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_RIGHT_MOUSE = 0x02
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_MIDDLE_MOUSE = 0x04
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_X1_MOUSE = 0x05
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_X2_MOUSE = 0x06
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_TAB = 0x09
_BROWSER_USE_WINDOWS_VIRTUAL_KEY_ALT = 0x12
_BROWSER_USE_WINDOWS_EVENT_OUT_OF_CONTEXT = 0x0000
_BROWSER_USE_WINDOWS_MESSAGE_TIMER = 0x0113
_BROWSER_USE_WINDOWS_HOOK_KEYBOARD_LL = 13
_BROWSER_USE_WINDOWS_HOOK_MOUSE_LL = 14
_BROWSER_USE_WINDOWS_MESSAGE_KEY_DOWN = 0x0100
_BROWSER_USE_WINDOWS_MESSAGE_SYS_KEY_DOWN = 0x0104
_BROWSER_USE_WINDOWS_MESSAGE_LEFT_BUTTON_DOWN = 0x0201
_BROWSER_USE_WINDOWS_MESSAGE_RIGHT_BUTTON_DOWN = 0x0204
_BROWSER_USE_WINDOWS_MESSAGE_MIDDLE_BUTTON_DOWN = 0x0207
_BROWSER_USE_WINDOWS_MESSAGE_X_BUTTON_DOWN = 0x020B
_BROWSER_USE_WINDOWS_LOW_LEVEL_MOUSE_INJECTED = 0x00000001
_BROWSER_USE_WINDOWS_LOW_LEVEL_MOUSE_LOWER_IL_INJECTED = 0x00000002
_BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_LOWER_IL_INJECTED = 0x00000002
_BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_INJECTED = 0x00000010
_BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_ALT_DOWN = 0x00000020
_BROWSER_USE_WINDOW_IDENTITY_PROPERTY_PREFIX = "KAIT_BROWSER_USE_WINDOW_INSTANCE"
_BROWSER_USE_NOACTIVATE_CLEAR_RELEASED = "released"
_BROWSER_USE_NOACTIVATE_CLEAR_NOT_OWNED = "not_owned"
_BROWSER_USE_NOACTIVATE_CLEAR_RETRY = "retry"
_BROWSER_USE_WINDOWS_EVENT_CALLBACK_TYPE: Any | None = None
_BROWSER_USE_WINDOWS_MOUSE_CALLBACK_TYPE: Any | None = None
_BROWSER_USE_WINDOWS_KEYBOARD_CALLBACK_TYPE: Any | None = None


class _BrowserUseLowLevelMouseEvent(ctypes.Structure):
    _fields_ = (
        ("pt", wintypes.POINT),
        ("mouse_data", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra_info", ctypes.c_size_t),
    )


class _BrowserUseLowLevelKeyboardEvent(ctypes.Structure):
    _fields_ = (
        ("virtual_key", wintypes.DWORD),
        ("scan_code", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra_info", ctypes.c_size_t),
    )


def _windows_callback_type(result_type: Any, *argument_types: Any) -> Any:
    callback_factory = getattr(ctypes, "WINFUNCTYPE", None)
    if callback_factory is None:
        raise RuntimeError("Windows callback types are unavailable on this platform")
    return callback_factory(result_type, *argument_types)


def _browser_use_windows_event_callback_type() -> Any:
    global _BROWSER_USE_WINDOWS_EVENT_CALLBACK_TYPE  # noqa: PLW0603
    callback_type = _BROWSER_USE_WINDOWS_EVENT_CALLBACK_TYPE
    if callback_type is None:
        callback_type = _windows_callback_type(
            None,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.HWND,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )
        _BROWSER_USE_WINDOWS_EVENT_CALLBACK_TYPE = callback_type
    return callback_type


def _browser_use_windows_mouse_callback_type() -> Any:
    global _BROWSER_USE_WINDOWS_MOUSE_CALLBACK_TYPE  # noqa: PLW0603
    callback_type = _BROWSER_USE_WINDOWS_MOUSE_CALLBACK_TYPE
    if callback_type is None:
        callback_type = _windows_callback_type(
            ctypes.c_ssize_t,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        _BROWSER_USE_WINDOWS_MOUSE_CALLBACK_TYPE = callback_type
    return callback_type


def _browser_use_windows_keyboard_callback_type() -> Any:
    global _BROWSER_USE_WINDOWS_KEYBOARD_CALLBACK_TYPE  # noqa: PLW0603
    callback_type = _BROWSER_USE_WINDOWS_KEYBOARD_CALLBACK_TYPE
    if callback_type is None:
        callback_type = _windows_callback_type(
            ctypes.c_ssize_t,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        _BROWSER_USE_WINDOWS_KEYBOARD_CALLBACK_TYPE = callback_type
    return callback_type


def _has_nonempty_switch_value(launch_args: tuple[str, ...], prefix: str) -> bool:
    return any(value.startswith(prefix) and bool(value[len(prefix) :].strip()) for value in launch_args)


def is_browser_use_local_owned_chromium_launch(launch_args: tuple[str, ...]) -> bool:
    return _has_nonempty_switch_value(
        launch_args,
        "--remote-debugging-port=",
    ) and _has_nonempty_switch_value(
        launch_args,
        "--user-data-dir=",
    )


def _is_local_headed_chromium_launch(launch_args: tuple[str, ...]) -> bool:
    is_headless = any(value == "--headless" or value.startswith("--headless=") for value in launch_args)
    return is_browser_use_local_owned_chromium_launch(launch_args) and not is_headless


def apply_browser_use_subprocess_window_policy(
    launch_args: tuple[str, ...],
    kwargs: dict[str, Any],
    *,
    os_name: str | None = None,
    subprocess_module: Any = subprocess,
) -> dict[str, Any]:
    """Launch headed local Chromium visibly without activating it on Windows.

    This startup hint is intentionally paired with a bounded post-launch guard:
    Chromium-family browsers may ignore ``SW_SHOWNOACTIVATE`` while creating their
    first top-level window or an initial extension warning. Neither layer hides or
    minimizes the window, and a later human click remains allowed.
    """

    resolved = dict(kwargs)
    if (os_name or os.name) != "nt" or not _is_local_headed_chromium_launch(launch_args):
        return resolved

    startupinfo = resolved.get("startupinfo")
    startupinfo_type = getattr(subprocess_module, "STARTUPINFO", None)
    use_show_window = int(getattr(subprocess_module, "STARTF_USESHOWWINDOW", 0) or 0)
    if startupinfo is None:
        if startupinfo_type is None or not use_show_window:
            return resolved
        startupinfo = startupinfo_type()
    startupinfo.dwFlags |= use_show_window
    startupinfo.wShowWindow = BROWSER_USE_WINDOWS_SHOW_NO_ACTIVATE
    resolved["startupinfo"] = startupinfo
    return resolved


def _resolve_windows_apis() -> tuple[Any, Any]:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    event_callback_type = _browser_use_windows_event_callback_type()

    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.restype = ctypes.c_int
    user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.ShowWindowAsync.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.BringWindowToTop.argtypes = (wintypes.HWND,)
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.SetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE)
    user32.SetPropW.restype = wintypes.BOOL
    user32.GetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
    user32.GetPropW.restype = wintypes.HANDLE
    user32.RemovePropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
    user32.RemovePropW.restype = wintypes.HANDLE
    user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.SetWinEventHook.argtypes = (
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HMODULE,
        event_callback_type,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    user32.SetWinEventHook.restype = ctypes.c_void_p
    user32.UnhookWinEvent.argtypes = (ctypes.c_void_p,)
    user32.UnhookWinEvent.restype = wintypes.BOOL
    user32.SetWindowsHookExW.argtypes = (
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    )
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.CallNextHookEx.argtypes = (
        ctypes.c_void_p,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
    user32.KillTimer.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    user32.DispatchMessageW.restype = wintypes.LPARAM
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetLastError.argtypes = ()
    kernel32.GetLastError.restype = wintypes.DWORD
    kernel32.SetLastError.argtypes = (wintypes.DWORD,)
    kernel32.SetLastError.restype = None
    return user32, kernel32


def capture_browser_use_foreground_window(
    launch_args: tuple[str, ...],
    *,
    os_name: str | None = None,
    user32: Any | None = None,
) -> int | None:
    """Capture the human's foreground window before an owned headed launch."""

    if (os_name or os.name) != "nt" or not _is_local_headed_chromium_launch(launch_args):
        return None
    try:
        resolved_user32 = user32 or _resolve_windows_apis()[0]
        hwnd = int(resolved_user32.GetForegroundWindow() or 0)
        return hwnd or None
    except Exception:
        return None


def _window_process_id(user32: Any, hwnd: int) -> int:
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(process_id))
    return int(process_id.value)


def _is_exact_owned_top_level_window(user32: Any, hwnd: int, process_id: int) -> bool:
    window = wintypes.HWND(hwnd)
    if not user32.IsWindow(window) or _window_process_id(user32, hwnd) != process_id:
        return False
    return int(user32.GetAncestor(window, _BROWSER_USE_WINDOWS_GET_ANCESTOR_ROOT) or 0) == hwnd


def _window_class_name(user32: Any, hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(_BROWSER_USE_WINDOWS_WINDOW_CLASS_BUFFER_CHARS)
    copied = int(
        user32.GetClassNameW(
            wintypes.HWND(hwnd),
            buffer,
            len(buffer),
        )
        or 0
    )
    if copied <= 0:
        return ""
    return buffer.value


def _is_browser_use_activation_candidate_window(user32: Any, hwnd: int) -> bool:
    return _window_class_name(user32, hwnd) == _BROWSER_USE_CHROMIUM_ACTIVATABLE_WINDOW_CLASS


def _is_browser_use_prearm_create_candidate(user32: Any, hwnd: int) -> bool:
    """Admit an exact-owned CREATE whose window class is not populated yet.

    Chromium can create its top-level window before the class name is readable, so
    the CREATE transition is the only place where an empty class is a candidate.
    An explicit non-browser class (for example ``Chrome_WidgetWin_0``) is excluded.
    """

    return not _window_class_name(user32, hwnd)


def _enumerate_visible_windows_for_pid(user32: Any, process_id: int) -> list[int]:
    windows: list[int] = []
    callback_type = _windows_callback_type(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def _collect(hwnd: int, _lparam: int) -> bool:
        hwnd_value = int(hwnd)
        if user32.IsWindowVisible(wintypes.HWND(hwnd_value)) and _window_process_id(user32, hwnd_value) == process_id:
            windows.append(hwnd_value)
        return True

    user32.EnumWindows(_collect, 0)
    return windows


def _show_owned_window_without_activation(user32: Any, hwnd: int) -> None:
    user32.ShowWindowAsync(wintypes.HWND(hwnd), BROWSER_USE_WINDOWS_SHOW_NO_ACTIVATE)
    user32.SetWindowPos(
        wintypes.HWND(hwnd),
        wintypes.HWND(0),
        0,
        0,
        0,
        0,
        _BROWSER_USE_WINDOWS_POSITION_NO_SIZE
        | _BROWSER_USE_WINDOWS_POSITION_NO_MOVE
        | _BROWSER_USE_WINDOWS_POSITION_NO_ZORDER
        | _BROWSER_USE_WINDOWS_POSITION_NO_ACTIVATE
        | _BROWSER_USE_WINDOWS_POSITION_SHOW_WINDOW,
    )


def _owned_window_has_noactivate_style(user32: Any, hwnd: int) -> bool:
    current_style = int(
        user32.GetWindowLongPtrW(
            wintypes.HWND(hwnd),
            _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE,
        )
    )
    return bool(current_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE)


def _set_owned_window_temporary_noactivate(
    user32: Any,
    kernel32: Any,
    hwnd: int,
    *,
    show_window: bool = True,
) -> bool:
    window = wintypes.HWND(hwnd)
    current_style = int(user32.GetWindowLongPtrW(window, _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE))
    if current_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE:
        return False

    kernel32.SetLastError(0)
    previous_style = int(
        user32.SetWindowLongPtrW(
            window,
            _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE,
            current_style | _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE,
        )
    )
    write_error = int(kernel32.GetLastError() or 0)
    if previous_style == 0 and write_error:
        return False

    written_style = int(user32.GetWindowLongPtrW(window, _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE))
    if not written_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE:
        return False
    if previous_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE:
        return False

    position_flags = (
        _BROWSER_USE_WINDOWS_POSITION_NO_SIZE
        | _BROWSER_USE_WINDOWS_POSITION_NO_MOVE
        | _BROWSER_USE_WINDOWS_POSITION_NO_ZORDER
        | _BROWSER_USE_WINDOWS_POSITION_NO_ACTIVATE
        | _BROWSER_USE_WINDOWS_POSITION_FRAME_CHANGED
    )
    if show_window:
        position_flags |= _BROWSER_USE_WINDOWS_POSITION_SHOW_WINDOW
    user32.SetWindowPos(
        window,
        wintypes.HWND(0),
        0,
        0,
        0,
        0,
        position_flags,
    )
    return True


def _clear_owned_window_temporary_noactivate(
    user32: Any,
    kernel32: Any,
    hwnd: int,
    process_id: int,
) -> str:
    if not _is_exact_owned_top_level_window(user32, hwnd, process_id):
        return _BROWSER_USE_NOACTIVATE_CLEAR_NOT_OWNED

    window = wintypes.HWND(hwnd)
    current_style = int(user32.GetWindowLongPtrW(window, _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE))
    if not current_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE:
        return _BROWSER_USE_NOACTIVATE_CLEAR_RELEASED

    kernel32.SetLastError(0)
    previous_style = int(
        user32.SetWindowLongPtrW(
            window,
            _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE,
            current_style & ~_BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE,
        )
    )
    write_error = int(kernel32.GetLastError() or 0)
    if previous_style == 0 and write_error:
        return _BROWSER_USE_NOACTIVATE_CLEAR_RETRY

    written_style = int(user32.GetWindowLongPtrW(window, _BROWSER_USE_WINDOWS_GET_EXTENDED_STYLE))
    if written_style & _BROWSER_USE_WINDOWS_EXTENDED_NO_ACTIVATE:
        return _BROWSER_USE_NOACTIVATE_CLEAR_RETRY

    user32.SetWindowPos(
        window,
        wintypes.HWND(0),
        0,
        0,
        0,
        0,
        _BROWSER_USE_WINDOWS_POSITION_NO_SIZE
        | _BROWSER_USE_WINDOWS_POSITION_NO_MOVE
        | _BROWSER_USE_WINDOWS_POSITION_NO_ZORDER
        | _BROWSER_USE_WINDOWS_POSITION_NO_ACTIVATE
        | _BROWSER_USE_WINDOWS_POSITION_FRAME_CHANGED,
    )
    return _BROWSER_USE_NOACTIVATE_CLEAR_RELEASED


def _restore_foreground_window(user32: Any, kernel32: Any, baseline_hwnd: int) -> bool:
    baseline = wintypes.HWND(baseline_hwnd)
    if not user32.IsWindow(baseline):
        return False

    current_foreground = int(user32.GetForegroundWindow() or 0)
    current_thread_id = int(kernel32.GetCurrentThreadId())
    attached_thread_ids: list[int] = []
    candidate_windows = [current_foreground, baseline_hwnd]
    for candidate in candidate_windows:
        if not candidate:
            continue
        target_thread_id = int(user32.GetWindowThreadProcessId(wintypes.HWND(candidate), None) or 0)
        if target_thread_id and target_thread_id != current_thread_id and target_thread_id not in attached_thread_ids:
            if user32.AttachThreadInput(current_thread_id, target_thread_id, True):
                attached_thread_ids.append(target_thread_id)

    try:
        user32.BringWindowToTop(baseline)
        user32.SetForegroundWindow(baseline)
        return int(user32.GetForegroundWindow() or 0) == baseline_hwnd
    finally:
        for target_thread_id in reversed(attached_thread_ids):
            user32.AttachThreadInput(current_thread_id, target_thread_id, False)


@dataclass(frozen=True)
class _BrowserUseWindowInstance:
    hwnd: int
    token: int


@dataclass
class BrowserUseNonactivatingWindowGuard:
    """Protect exact owned Chromium window instances without synthesizing user focus."""

    process_id: int
    baseline_hwnd: int
    initial_protection_seconds: float = _BROWSER_USE_WINDOW_INITIAL_PROTECTION_SECONDS
    startup_quiet_seconds: float = _BROWSER_USE_WINDOW_STARTUP_QUIET_SECONDS
    absolute_max_seconds: float = _BROWSER_USE_WINDOW_ABSOLUTE_MAX_SECONDS
    poll_seconds: float = _BROWSER_USE_WINDOW_GUARD_POLL_SECONDS
    initial_activation_grace_seconds: float = _BROWSER_USE_WINDOW_INITIAL_ACTIVATION_GRACE_SECONDS
    user32: Any | None = None
    kernel32: Any | None = None
    window_enumerator: Callable[[Any, int], list[int]] = _enumerate_visible_windows_for_pid
    clock: Callable[[], float] = time.monotonic
    sleeper: Callable[[float], None] = time.sleep
    _first_seen: dict[_BrowserUseWindowInstance, float] = field(default_factory=dict, init=False)
    _human_activated: set[_BrowserUseWindowInstance] = field(default_factory=set, init=False)
    _temporary_noactivate: dict[_BrowserUseWindowInstance, float] = field(default_factory=dict, init=False)
    _pending_user_activation: dict[_BrowserUseWindowInstance, tuple[str, float]] = field(default_factory=dict, init=False)
    _instances_by_hwnd: dict[int, _BrowserUseWindowInstance] = field(default_factory=dict, init=False)
    _identity_sequence: int = field(default=0, init=False)
    _quiet_deadline: float | None = field(default=None, init=False)
    _absolute_deadline: float | None = field(default=None, init=False)
    _last_observed_foreground: int = field(default=0, init=False)
    _state_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _identity_property_name: str = field(init=False)

    def __post_init__(self) -> None:
        self._identity_property_name = (
            f"{_BROWSER_USE_WINDOW_IDENTITY_PROPERTY_PREFIX}_{self.process_id}_{id(self):x}"
        )

    def _ensure_timing(self, now: float) -> None:
        """Anchor protection timing once, at first guard activity rather than spawn."""

        if self._absolute_deadline is not None:
            return
        self._absolute_deadline = now + self.absolute_max_seconds
        self._quiet_deadline = min(
            self._absolute_deadline,
            now + self.initial_protection_seconds,
        )

    def _record_startup_activity(self, now: float) -> None:
        """Extend bounded startup protection after exact-owned startup activity."""

        self._ensure_timing(now)
        if self._quiet_deadline is None or self._absolute_deadline is None:
            return
        extended = min(self._absolute_deadline, now + self.startup_quiet_seconds)
        if extended <= self._quiet_deadline:
            return
        self._quiet_deadline = extended
        for instance in tuple(self._temporary_noactivate):
            if self._temporary_noactivate[instance] < extended:
                self._temporary_noactivate[instance] = extended

    def _obligation_expiry(self, now: float) -> float:
        self._ensure_timing(now)
        if self._quiet_deadline is None:
            return now + self.initial_protection_seconds
        return self._quiet_deadline

    def _should_continue_guarding(self, now: float) -> bool:
        self._ensure_timing(now)
        if self._quiet_deadline is None:
            return False
        return now < self._quiet_deadline

    def _resolved_apis(self) -> tuple[Any, Any]:
        if self.user32 is not None and self.kernel32 is not None:
            return self.user32, self.kernel32
        return _resolve_windows_apis()

    def _read_identity_token(self, user32: Any, hwnd: int) -> int:
        get_prop = getattr(user32, "GetPropW", None)
        if not callable(get_prop):
            existing = self._instances_by_hwnd.get(hwnd)
            return 0 if existing is None else existing.token
        return int(get_prop(wintypes.HWND(hwnd), self._identity_property_name) or 0)

    def _next_identity_token(self) -> int:
        self._identity_sequence += 1
        pointer_bits = max(32, ctypes.sizeof(ctypes.c_void_p) * 8)
        token_mask = (1 << (pointer_bits - 1)) - 1
        token = (((id(self) & 0x7FFFFFFF) << 20) ^ self._identity_sequence) & token_mask
        return token or self._identity_sequence

    def _purge_instance(self, instance: _BrowserUseWindowInstance) -> None:
        if self._instances_by_hwnd.get(instance.hwnd) == instance:
            self._instances_by_hwnd.pop(instance.hwnd, None)
        self._first_seen.pop(instance, None)
        self._human_activated.discard(instance)
        self._temporary_noactivate.pop(instance, None)
        self._pending_user_activation.pop(instance, None)

    def _resolve_window_instance(
        self,
        user32: Any,
        hwnd: int,
        *,
        register: bool,
        allow_replacement: bool = False,
    ) -> _BrowserUseWindowInstance | None:
        if not _is_exact_owned_top_level_window(user32, hwnd, self.process_id):
            existing = self._instances_by_hwnd.get(hwnd)
            if existing is not None:
                self._purge_instance(existing)
            return None
        existing = self._instances_by_hwnd.get(hwnd)
        native_token = self._read_identity_token(user32, hwnd)
        if existing is not None and native_token == existing.token:
            return existing
        if existing is not None:
            if not allow_replacement:
                return None
            self._purge_instance(existing)
        if not register:
            return None
        if native_token:
            return None
        token = self._next_identity_token()
        set_prop = getattr(user32, "SetPropW", None)
        if callable(set_prop):
            if not set_prop(
                wintypes.HWND(hwnd),
                self._identity_property_name,
                wintypes.HANDLE(token),
            ):
                return None
            if self._read_identity_token(user32, hwnd) != token:
                return None
        instance = _BrowserUseWindowInstance(hwnd=hwnd, token=token)
        self._instances_by_hwnd[hwnd] = instance
        return instance

    def _destroy_window_instance(self, user32: Any, hwnd: int) -> None:
        instance = self._instances_by_hwnd.get(hwnd)
        if instance is None:
            return
        current_token = self._read_identity_token(user32, hwnd)
        if current_token == instance.token:
            remove_prop = getattr(user32, "RemovePropW", None)
            if callable(remove_prop):
                remove_prop(wintypes.HWND(hwnd), self._identity_property_name)
        self._purge_instance(instance)

    def _instance_is_current(self, user32: Any, instance: _BrowserUseWindowInstance) -> bool:
        return (
            self._instances_by_hwnd.get(instance.hwnd) == instance
            and _is_exact_owned_top_level_window(user32, instance.hwnd, self.process_id)
            and self._read_identity_token(user32, instance.hwnd) == instance.token
        )

    def _instance_is_gone(self, user32: Any, instance: _BrowserUseWindowInstance) -> bool:
        return not _is_exact_owned_top_level_window(
            user32,
            instance.hwnd,
            self.process_id,
        )

    def _ensure_noactivate_obligation(
        self,
        user32: Any,
        kernel32: Any,
        instance: _BrowserUseWindowInstance,
        *,
        expires_at: float,
        show_window: bool,
    ) -> bool:
        if not self._instance_is_current(user32, instance):
            if self._instance_is_gone(user32, instance):
                self._purge_instance(instance)
            return False
        try:
            style_present = _owned_window_has_noactivate_style(user32, instance.hwnd)
        except Exception:
            return False
        if not style_present:
            try:
                style_present = _set_owned_window_temporary_noactivate(
                    user32,
                    kernel32,
                    instance.hwnd,
                    show_window=show_window,
                )
            except Exception:
                style_present = False
        if not style_present:
            return False
        self._temporary_noactivate[instance] = expires_at
        return True

    def _release_noactivate_obligation(
        self,
        user32: Any,
        kernel32: Any,
        instance: _BrowserUseWindowInstance,
    ) -> str:
        if not self._instance_is_current(user32, instance):
            if self._instance_is_gone(user32, instance):
                self._purge_instance(instance)
                return _BROWSER_USE_NOACTIVATE_CLEAR_NOT_OWNED
            return _BROWSER_USE_NOACTIVATE_CLEAR_RETRY
        try:
            result = _clear_owned_window_temporary_noactivate(
                user32,
                kernel32,
                instance.hwnd,
                self.process_id,
            )
        except Exception:
            result = _BROWSER_USE_NOACTIVATE_CLEAR_RETRY
        if result != _BROWSER_USE_NOACTIVATE_CLEAR_RETRY:
            self._temporary_noactivate.pop(instance, None)
        return result

    def _begin_user_activation(
        self,
        instance: _BrowserUseWindowInstance,
        *,
        kind: str,
        now: float,
    ) -> bool:
        user32, kernel32 = self._resolved_apis()
        if not self._instance_is_current(user32, instance):
            return False
        if instance not in self._temporary_noactivate:
            try:
                if _owned_window_has_noactivate_style(user32, instance.hwnd):
                    self._temporary_noactivate[instance] = self._obligation_expiry(now)
            except Exception:
                return False
        if instance in self._temporary_noactivate:
            if self._release_noactivate_obligation(user32, kernel32, instance) != (
                _BROWSER_USE_NOACTIVATE_CLEAR_RELEASED
            ):
                return False
        self._pending_user_activation[instance] = (
            kind,
            now + _BROWSER_USE_WINDOW_USER_ACTIVATION_CONFIRM_SECONDS,
        )
        return True

    def handle_low_level_mouse_event(
        self,
        message: int,
        event: _BrowserUseLowLevelMouseEvent,
        *,
        now: float | None = None,
    ) -> bool:
        if int(message) not in {
            _BROWSER_USE_WINDOWS_MESSAGE_LEFT_BUTTON_DOWN,
            _BROWSER_USE_WINDOWS_MESSAGE_RIGHT_BUTTON_DOWN,
            _BROWSER_USE_WINDOWS_MESSAGE_MIDDLE_BUTTON_DOWN,
            _BROWSER_USE_WINDOWS_MESSAGE_X_BUTTON_DOWN,
        }:
            return False
        if int(event.flags) & (
            _BROWSER_USE_WINDOWS_LOW_LEVEL_MOUSE_INJECTED
            | _BROWSER_USE_WINDOWS_LOW_LEVEL_MOUSE_LOWER_IL_INJECTED
        ):
            return False
        user32, _kernel32 = self._resolved_apis()
        pointed_window = int(user32.WindowFromPoint(event.pt) or 0)
        if not pointed_window:
            return False
        root = int(
            user32.GetAncestor(
                wintypes.HWND(pointed_window),
                _BROWSER_USE_WINDOWS_GET_ANCESTOR_ROOT,
            )
            or 0
        )
        if not root or not _is_browser_use_activation_candidate_window(user32, root):
            return False
        with self._state_lock:
            instance = self._resolve_window_instance(user32, root, register=True)
            if instance is None:
                return False
            resolved_now = self.clock() if now is None else now
            return self._begin_user_activation(instance, kind="mouse", now=resolved_now)

    def handle_low_level_keyboard_event(
        self,
        message: int,
        event: _BrowserUseLowLevelKeyboardEvent,
        *,
        now: float | None = None,
    ) -> bool:
        if int(message) not in {
            _BROWSER_USE_WINDOWS_MESSAGE_KEY_DOWN,
            _BROWSER_USE_WINDOWS_MESSAGE_SYS_KEY_DOWN,
        }:
            return False
        if int(event.virtual_key) != _BROWSER_USE_WINDOWS_VIRTUAL_KEY_TAB:
            return False
        if not int(event.flags) & _BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_ALT_DOWN:
            return False
        if int(event.flags) & (
            _BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_INJECTED
            | _BROWSER_USE_WINDOWS_LOW_LEVEL_KEYBOARD_LOWER_IL_INJECTED
        ):
            return False
        user32, _kernel32 = self._resolved_apis()
        resolved_now = self.clock() if now is None else now
        accepted = False
        with self._state_lock:
            for hwnd in self.window_enumerator(user32, self.process_id):
                if not _is_browser_use_activation_candidate_window(user32, hwnd):
                    continue
                instance = self._resolve_window_instance(user32, hwnd, register=True)
                if instance is not None and self._begin_user_activation(
                    instance,
                    kind="alt_tab",
                    now=resolved_now,
                ):
                    accepted = True
        return accepted

    def _consume_user_activation(
        self,
        instance: _BrowserUseWindowInstance,
        *,
        now: float,
    ) -> bool:
        evidence = self._pending_user_activation.pop(instance, None)
        if evidence is None or now > evidence[1]:
            return False
        self._human_activated.clear()
        self._human_activated.add(instance)
        return True

    def _expire_user_activation_evidence(self, *, now: float) -> None:
        user32, kernel32 = self._resolved_apis()
        expired = [
            instance
            for instance, (_kind, expires_at) in self._pending_user_activation.items()
            if now > expires_at
        ]
        for instance in expired:
            self._pending_user_activation.pop(instance, None)
            if self._instance_is_current(user32, instance):
                self._ensure_noactivate_obligation(
                    user32,
                    kernel32,
                    instance,
                    expires_at=self._obligation_expiry(now),
                    show_window=False,
                )

    def handle_window_event(
        self,
        event: int,
        hwnd: int,
        *,
        id_object: int = _BROWSER_USE_WINDOWS_OBJECT_WINDOW,
        id_child: int = _BROWSER_USE_WINDOWS_CHILD_SELF,
        now: float | None = None,
        record_startup_activity: bool = True,
    ) -> None:
        """Correct exact-owned transitions and admit only observed native selection."""

        hwnd_value = int(hwnd or 0)
        if not hwnd_value:
            return
        if int(id_object) != _BROWSER_USE_WINDOWS_OBJECT_WINDOW or int(id_child) != _BROWSER_USE_WINDOWS_CHILD_SELF:
            return
        if int(event) not in {
            BROWSER_USE_WINDOWS_EVENT_SYSTEM_FOREGROUND,
            BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE,
            BROWSER_USE_WINDOWS_EVENT_OBJECT_DESTROY,
            BROWSER_USE_WINDOWS_EVENT_OBJECT_SHOW,
        }:
            return
        user32, kernel32 = self._resolved_apis()
        resolved_now = self.clock() if now is None else now
        with self._state_lock:
            if int(event) == BROWSER_USE_WINDOWS_EVENT_OBJECT_DESTROY:
                self._destroy_window_instance(user32, hwnd_value)
                return
            if not _is_exact_owned_top_level_window(user32, hwnd_value, self.process_id):
                return
            is_create_event = int(event) == BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE
            is_candidate = _is_browser_use_activation_candidate_window(user32, hwnd_value)
            if not is_candidate and is_create_event:
                is_candidate = _is_browser_use_prearm_create_candidate(user32, hwnd_value)
            if not is_candidate:
                return
            instance = self._resolve_window_instance(
                user32,
                hwnd_value,
                register=True,
                allow_replacement=int(event) == BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE,
            )
            if instance is None:
                return
            if int(event) == BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE:
                if record_startup_activity:
                    self._record_startup_activity(resolved_now)
                self._ensure_noactivate_obligation(
                    user32,
                    kernel32,
                    instance,
                    expires_at=self._obligation_expiry(resolved_now),
                    show_window=False,
                )
                return

            if record_startup_activity and int(event) == BROWSER_USE_WINDOWS_EVENT_OBJECT_SHOW:
                self._record_startup_activity(resolved_now)
            is_first_event = instance not in self._first_seen
            if is_first_event:
                self._first_seen[instance] = resolved_now
            first_seen_at = self._first_seen[instance]
            if instance in self._temporary_noactivate:
                try:
                    if not _owned_window_has_noactivate_style(user32, hwnd_value):
                        self._temporary_noactivate.pop(instance, None)
                except Exception:
                    logger.debug(
                        "Failed to verify Browser-Use no-activate style",
                        exc_info=True,
                    )
            if (
                resolved_now - first_seen_at <= self.initial_activation_grace_seconds
                and instance not in self._temporary_noactivate
                and instance not in self._pending_user_activation
            ):
                self._ensure_noactivate_obligation(
                    user32,
                    kernel32,
                    instance,
                    expires_at=self._obligation_expiry(resolved_now),
                    show_window=True,
                )
            if is_first_event:
                _show_owned_window_without_activation(user32, hwnd_value)
            if int(event) != BROWSER_USE_WINDOWS_EVENT_SYSTEM_FOREGROUND:
                return
            if instance in self._human_activated:
                return
            if self._consume_user_activation(instance, now=resolved_now):
                return
            if record_startup_activity:
                self._record_startup_activity(resolved_now)
            _show_owned_window_without_activation(user32, hwnd_value)
            _restore_foreground_window(user32, kernel32, self.baseline_hwnd)

    def _rearm_noactivate_after_human_leaves(self, windows: list[int], *, now: float) -> None:
        user32, kernel32 = self._resolved_apis()
        self._human_activated.clear()
        for hwnd in windows:
            if not _is_browser_use_activation_candidate_window(user32, hwnd):
                continue
            instance = self._resolve_window_instance(user32, hwnd, register=True)
            if instance is None or instance in self._temporary_noactivate:
                continue
            self._ensure_noactivate_obligation(
                user32,
                kernel32,
                instance,
                expires_at=self._obligation_expiry(now),
                show_window=False,
            )

    def _release_expired_noactivate(self, *, now: float | None = None) -> None:
        resolved_now = self.clock() if now is None else now
        user32, kernel32 = self._resolved_apis()
        for instance, expires_at in tuple(self._temporary_noactivate.items()):
            if resolved_now < expires_at:
                continue
            self._release_noactivate_obligation(user32, kernel32, instance)

    def _release_all_noactivate(self) -> None:
        user32, kernel32 = self._resolved_apis()
        while self._temporary_noactivate:
            for instance in tuple(self._temporary_noactivate):
                self._release_noactivate_obligation(user32, kernel32, instance)
            if self._temporary_noactivate:
                self.sleeper(
                    min(
                        max(self.poll_seconds, 0.001),
                        _BROWSER_USE_WINDOW_CLEANUP_RETRY_SECONDS,
                    )
                )

    def run_once(self, *, now: float | None = None) -> None:
        resolved_now = self.clock() if now is None else now
        user32, _kernel32 = self._resolved_apis()
        with self._state_lock:
            self._expire_user_activation_evidence(now=resolved_now)
            self._release_expired_noactivate(now=resolved_now)
            windows = self.window_enumerator(user32, self.process_id)
            for hwnd in windows:
                self.handle_window_event(
                    BROWSER_USE_WINDOWS_EVENT_OBJECT_SHOW,
                    hwnd,
                    now=resolved_now,
                    record_startup_activity=False,
                )
            foreground_hwnd = int(user32.GetForegroundWindow() or 0)
            if foreground_hwnd:
                foreground_instance = self._resolve_window_instance(
                    user32,
                    foreground_hwnd,
                    register=False,
                )
                if foreground_instance is None:
                    if self._human_activated:
                        self._rearm_noactivate_after_human_leaves(windows, now=resolved_now)
                    self.baseline_hwnd = foreground_hwnd
                foreground_changed = foreground_hwnd != self._last_observed_foreground
                self._last_observed_foreground = foreground_hwnd
                self.handle_window_event(
                    BROWSER_USE_WINDOWS_EVENT_SYSTEM_FOREGROUND,
                    foreground_hwnd,
                    now=resolved_now,
                    record_startup_activity=foreground_changed,
                )

    def _run_event_driven(self) -> bool:
        """Pump exact-PID WinEvents and genuine low-level input evidence."""

        user32, kernel32 = self._resolved_apis()
        event_callback_type = _browser_use_windows_event_callback_type()
        mouse_callback_type = _browser_use_windows_mouse_callback_type()
        keyboard_callback_type = _browser_use_windows_keyboard_callback_type()

        @event_callback_type
        def _handle_event(
            _hook: Any,
            event: int,
            hwnd: int,
            id_object: int,
            id_child: int,
            _event_thread: int,
            _event_time: int,
        ) -> None:
            try:
                self.handle_window_event(
                    int(event),
                    int(hwnd or 0),
                    id_object=int(id_object),
                    id_child=int(id_child),
                )
            except Exception:
                return

        @mouse_callback_type
        def _handle_mouse(code: int, message: int, payload: int) -> int:
            if code >= 0 and payload:
                try:
                    event = ctypes.cast(
                        payload,
                        ctypes.POINTER(_BrowserUseLowLevelMouseEvent),
                    ).contents
                    self.handle_low_level_mouse_event(int(message), event)
                except Exception:
                    logger.debug(
                        "Browser-Use low-level mouse hook callback failed",
                        exc_info=True,
                    )
            return int(user32.CallNextHookEx(None, code, message, payload) or 0)

        @keyboard_callback_type
        def _handle_keyboard(code: int, message: int, payload: int) -> int:
            if code >= 0 and payload:
                try:
                    event = ctypes.cast(
                        payload,
                        ctypes.POINTER(_BrowserUseLowLevelKeyboardEvent),
                    ).contents
                    self.handle_low_level_keyboard_event(int(message), event)
                except Exception:
                    logger.debug(
                        "Browser-Use low-level keyboard hook callback failed",
                        exc_info=True,
                    )
            return int(user32.CallNextHookEx(None, code, message, payload) or 0)

        event_hooks: list[Any] = []
        input_hooks: list[Any] = []
        timer_id = 0
        try:
            for event in (
                BROWSER_USE_WINDOWS_EVENT_SYSTEM_FOREGROUND,
                BROWSER_USE_WINDOWS_EVENT_OBJECT_CREATE,
                BROWSER_USE_WINDOWS_EVENT_OBJECT_DESTROY,
                BROWSER_USE_WINDOWS_EVENT_OBJECT_SHOW,
            ):
                hook = user32.SetWinEventHook(
                    event,
                    event,
                    None,
                    _handle_event,
                    self.process_id,
                    0,
                    _BROWSER_USE_WINDOWS_EVENT_OUT_OF_CONTEXT,
                )
                if not hook:
                    return False
                event_hooks.append(hook)

            module_handle = kernel32.GetModuleHandleW(None)
            for hook_kind, callback in (
                (_BROWSER_USE_WINDOWS_HOOK_MOUSE_LL, _handle_mouse),
                (_BROWSER_USE_WINDOWS_HOOK_KEYBOARD_LL, _handle_keyboard),
            ):
                hook = user32.SetWindowsHookExW(
                    hook_kind,
                    callback,
                    module_handle,
                    0,
                )
                if not hook:
                    return False
                input_hooks.append(hook)

            interval_ms = max(10, int(self.poll_seconds * 1000.0))
            timer_id = int(user32.SetTimer(None, 0, interval_ms, None) or 0)
            if not timer_id:
                return False
            self.run_once()

            message = wintypes.MSG()
            while self._should_continue_guarding(self.clock()):
                message_result = int(user32.GetMessageW(ctypes.byref(message), None, 0, 0))
                if message_result <= 0:
                    break
                if int(message.message) == _BROWSER_USE_WINDOWS_MESSAGE_TIMER and int(message.wParam) == timer_id:
                    self.run_once()
                    continue
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
            return True
        finally:
            if timer_id:
                user32.KillTimer(None, timer_id)
            for hook in reversed(input_hooks):
                user32.UnhookWindowsHookEx(hook)
            for hook in reversed(event_hooks):
                user32.UnhookWinEvent(hook)
            self._release_all_noactivate()

    def run(self) -> None:
        try:
            if self._run_event_driven():
                return
        except Exception:
            logger.warning(
                "Browser-Use event-driven window guard failed; falling back to polling",
                exc_info=True,
            )

        try:
            while self._should_continue_guarding(self.clock()):
                try:
                    self.run_once()
                except Exception:
                    return
                self.sleeper(self.poll_seconds)
        finally:
            self._release_all_noactivate()

    def start(self) -> threading.Thread:
        thread = threading.Thread(
            target=self.run,
            name=f"browser-use-window-guard-{self.process_id}",
            daemon=True,
        )
        thread.start()
        return thread


def start_browser_use_post_launch_window_guard(
    process: Any,
    launch_args: tuple[str, ...],
    baseline_hwnd: int | None,
    *,
    os_name: str | None = None,
) -> bool:
    """Start a bounded exact-owned HWND correction after local Chromium spawn."""

    if (
        (os_name or os.name) != "nt"
        or baseline_hwnd is None
        or not _is_local_headed_chromium_launch(launch_args)
    ):
        return False
    try:
        process_id = int(getattr(process, "pid"))
    except (TypeError, ValueError, AttributeError):
        return False
    if process_id <= 0:
        return False
    BrowserUseNonactivatingWindowGuard(process_id=process_id, baseline_hwnd=int(baseline_hwnd)).start()
    return True


def patch_browser_use_local_watchdog_window_policy(*, asyncio_proxy: Any | None = None) -> bool:
    """Patch an already-cached Browser-Use watchdog proxy without global asyncio changes."""

    proxy = asyncio_proxy
    if proxy is None:
        module = import_module("browser_use.browser.watchdogs.local_browser_watchdog")
        proxy = getattr(module, "asyncio", None)
    if proxy is None or isinstance(proxy, ModuleType):
        return False

    proxy_type = type(proxy)
    if int(getattr(proxy_type, "_kait_nonactivating_window_patch_version", 0) or 0) >= (
        BROWSER_USE_NONACTIVATING_WINDOW_PATCH_VERSION
    ):
        return True

    original = getattr(
        proxy_type,
        "_kait_original_create_subprocess_exec_for_window_policy",
        None,
    )
    if not callable(original):
        original = getattr(proxy_type, "create_subprocess_exec", None)
    if not callable(original):
        return False

    async def _create_subprocess_exec_without_activation(
        self: Any,
        program: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        launch_args = tuple(str(value) for value in args)
        baseline_hwnd = capture_browser_use_foreground_window(launch_args)
        resolved_kwargs = apply_browser_use_subprocess_window_policy(launch_args, kwargs)
        process = await original(self, program, *args, **resolved_kwargs)
        start_browser_use_post_launch_window_guard(process, launch_args, baseline_hwnd)
        return process

    setattr(proxy_type, "_kait_original_create_subprocess_exec_for_window_policy", original)
    setattr(proxy_type, "create_subprocess_exec", _create_subprocess_exec_without_activation)
    setattr(
        proxy_type,
        "_kait_nonactivating_window_patch_version",
        BROWSER_USE_NONACTIVATING_WINDOW_PATCH_VERSION,
    )
    return True
