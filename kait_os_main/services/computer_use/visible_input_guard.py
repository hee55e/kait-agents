"""Reduced-race visible Windows input guard, not atomic HWND injection.

Ordinary input requires the approved foreground target/its owned modal.
Explicit activation first requests exact-HWND foreground selection. If refused,
it may select a checked caption or focus the exact UI Automation window root.
No focus restoration, AttachThreadInput, z-order or global setting change.
Parent checks policy before EVERY event.

Before every event the target's caption is read again: a window that shows
KAIT Studio (``KAIT_CONTROL_TITLE_MARKER``) is KAIT's own control UI and stops
the input (``agent_control_title``); a caption that cannot be read stops it
too (``target_caption_unavailable``). Before every key Down the foreground
thread's keyboard focus (``GetGUIThreadInfo.hwndFocus``, else ``hwndActive``)
must be inside the exact target window: its root ancestor (``GA_ROOT``) is
the target, whatever process owns the focused child (WebView2, CEF and other
out-of-process render widgets are children of the target), or it is in a
modal the target owns, in the target's own process (the same rule as every
other event). A console window another process put inside the target is a
terminal, not the target (``keyboard_focus_in_console``). When the owner has
turned sensitive-field input off, a focused classic edit control with the
password style (``ES_PASSWORD``) stops the key (``sensitive_field_focus``).
The stable causes are ``contracts.computer_use.errors.ComputerUseGuardStop``.
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable, TYPE_CHECKING

from kait_os_main.contracts.computer_use.categories import KAIT_CONTROL_TITLE_MARKER
from kait_os_main.contracts.computer_use.errors import ComputerUseGuardStop

# Classic Win32 edit controls whose ES_PASSWORD style (0x20) marks a password
# field. The same bit means something else on other classes.
_EDIT_CONTROL_CLASSES = frozenset(
    {"edit", "richedit20a", "richedit20w", "richedit50w", "richedit60w", "richeditd2dpt"}
)
_ES_PASSWORD = 0x0020
_GWL_STYLE = -16

if TYPE_CHECKING:
    from .session_state import WindowBinding, ObservationBinding


class VisibleInputGuardError(RuntimeError):
    def __init__(self, reason):
        super().__init__(f"not_dispatched: {reason}")
        self.reason = reason
        # Next-event refusal is not the aggregate gesture dispatch state.
        self.cause = reason
        self.not_dispatched = True


class _GUIInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                *[(name, wintypes.HWND) for name in ("hwndActive", "hwndFocus", "hwndCapture", "hwndMenuOwner", "hwndMoveSize", "hwndCaret")],
                ("rcCaret", wintypes.RECT)]


class _Keyboard(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Mouse(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


def _physical(kind, flags):
    return not (flags & (0x12 if kind == "key" else 0x03))


class _Win32:
    def __init__(self):
        if sys.platform != "win32":
            raise VisibleInputGuardError("Windows host required")
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        self.hook_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
        self.event_type = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long, wintypes.DWORD, wintypes.DWORD)
        signatures = {
            "GetForegroundWindow": ([], wintypes.HWND),
            "SetForegroundWindow": ([wintypes.HWND], wintypes.BOOL),
            "ShowWindowAsync": ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            "SendMessageTimeoutW": ([wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)], ctypes.c_ssize_t),
            "GetWindowThreadProcessId": ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            "GetAncestor": ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
            "GetWindow": ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
            "IsWindow": ([wintypes.HWND], wintypes.BOOL),
            "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
            "IsIconic": ([wintypes.HWND], wintypes.BOOL),
            "GetClassNameW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            "InternalGetWindowText": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetCursorPos": ([ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
            "WindowFromPoint": ([wintypes.POINT], wintypes.HWND),
            "GetGUIThreadInfo": ([wintypes.DWORD, ctypes.POINTER(_GUIInfo)], wintypes.BOOL),
            "GetAsyncKeyState": ([ctypes.c_int], ctypes.c_short),
            "MapVirtualKeyW": ([wintypes.UINT, wintypes.UINT], wintypes.UINT),
            "SetThreadDpiAwarenessContext": ([wintypes.HANDLE], wintypes.HANDLE),
            "SetWindowsHookExW": ([ctypes.c_int, self.hook_type, wintypes.HINSTANCE, wintypes.DWORD], wintypes.HANDLE),
            "UnhookWindowsHookEx": ([wintypes.HANDLE], wintypes.BOOL),
            "CallNextHookEx": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
            "SetWinEventHook": ([wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, self.event_type, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
            "UnhookWinEvent": ([wintypes.HANDLE], wintypes.BOOL),
            "PeekMessageW": ([ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
            "TranslateMessage": ([ctypes.POINTER(wintypes.MSG)], wintypes.BOOL),
            "DispatchMessageW": ([ctypes.POINTER(wintypes.MSG)], ctypes.c_ssize_t),
        }
        for name, (args, result) in signatures.items():
            f = getattr(self.u, name)
            f.argtypes, f.restype = args, result
        # 64-bit user32 exports GetWindowLongPtrW; 32-bit only GetWindowLongW.
        style = self._style_function()
        style.argtypes, style.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t
        self.k.GetModuleHandleW.argtypes, self.k.GetModuleHandleW.restype = [wintypes.LPCWSTR], wintypes.HMODULE
        self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = ctypes.c_long

    def desktop(self):
        from .windows_desktop_guard import assert_default_input_desktop
        assert_default_input_desktop()

    def dpi_enter(self):
        old = self.u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not old:
            raise VisibleInputGuardError("thread DPI awareness unavailable")
        return old

    def dpi_restore(self, old):
        if not self.u.SetThreadDpiAwarenessContext(old):
            raise VisibleInputGuardError("thread DPI restoration failed")

    def identity(self, hwnd, *, allow_minimized=False):
        if not self.u.IsWindow(hwnd) or not self.u.IsWindowVisible(hwnd):
            raise VisibleInputGuardError("target missing, hidden, or minimized")
        # A minimized window is a repairable state, not a lost target: it keeps
        # its identity and only lacks capture geometry. Reporting both together
        # hid the one action (activate_window) that restores it.
        if not allow_minimized and self.u.IsIconic(hwnd):
            raise VisibleInputGuardError("target window is minimized")
        pid = wintypes.DWORD()
        thread = self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name = ctypes.create_unicode_buffer(512)
        if not thread or not self.u.GetClassNameW(hwnd, name, len(name)):
            raise VisibleInputGuardError("window identity unavailable")
        from .session_state import resolve_windows_process_instance_id
        return pid.value, resolve_windows_process_instance_id(pid.value), thread, name.value

    def caption(self, hwnd):
        # The stored caption; InternalGetWindowText sends no message. It
        # returns 0 both for an empty caption and for a failure; only the
        # last error tells them apart. An unreadable caption cannot rule out
        # KAIT Studio, so it stops the input.
        buffer = ctypes.create_unicode_buffer(1024)
        ctypes.set_last_error(0)
        if not self.u.InternalGetWindowText(hwnd, buffer, len(buffer)) and ctypes.get_last_error():
            raise VisibleInputGuardError("target_caption_unavailable")
        return buffer.value

    def window_class(self, hwnd):
        name = ctypes.create_unicode_buffer(512)
        if not self.u.GetClassNameW(hwnd, name, len(name)):
            raise VisibleInputGuardError("window class unavailable")
        return name.value

    def _style_function(self):
        return getattr(self.u, "GetWindowLongPtrW", None) or self.u.GetWindowLongW

    def secure_text_field(self, hwnd):
        """A classic edit control with the password style (the OS's own fact).

        Other password fields (browsers, XAML/WPF PasswordBox) have no window
        of their own; they are secure fields only when the backend reports
        them (``contracts/computer_use/sensitive_fields.py``).
        """
        if self.window_class(hwnd).casefold() not in _EDIT_CONTROL_CLASSES:
            return False
        return bool(int(self._style_function()(hwnd, _GWL_STYLE)) & _ES_PASSWORD)

    def keyboard_focus(self):
        """The window that receives keys now: the foreground thread's focus
        window, or its active window when no window has focus (0: none)."""
        foreground = self.u.GetForegroundWindow()
        if not foreground:
            return 0
        thread = self.u.GetWindowThreadProcessId(foreground, None)
        info = _GUIInfo(cbSize=ctypes.sizeof(_GUIInfo))
        if not thread or not self.u.GetGUIThreadInfo(thread, ctypes.byref(info)):
            raise VisibleInputGuardError("keyboard focus unavailable")
        return info.hwndFocus or info.hwndActive or 0

    def minimized(self, hwnd):
        return bool(self.u.IsIconic(hwnd))

    def restore(self, hwnd):
        # Explicit activation only. SW_RESTORE may activate; its async ACK
        # proves initiation, not completion or foreground ownership.
        return bool(self.u.ShowWindowAsync(hwnd, 9))

    def pid(self, hwnd):
        pid = wintypes.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def bounds(self, hwnd):
        rect = wintypes.RECT()
        if self.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
            raise VisibleInputGuardError("DWM frame unavailable")
        return rect.left, rect.top, rect.right, rect.bottom

    def foreground(self):
        return self.u.GetForegroundWindow()

    def focus(self, hwnd):
        return bool(self.u.SetForegroundWindow(hwnd))

    def focus_accessibility(self, hwnd, recheck):
        """IUIAutomation::ElementFromHandle -> exact root SetFocus, no search.

        A dedicated worker owns its MTA, interfaces and native call lifetime.
        No deprecated Uia* exports or additional Python COM dependency.
        """
        import uuid
        self.activation_stage = "uia_com_initializing"
        ole = ctypes.WinDLL("ole32")
        ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = [ctypes.c_void_p, wintypes.DWORD], ctypes.c_long
        ole.CoUninitialize.argtypes, ole.CoUninitialize.restype = [], None
        ole.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        ole.CoCreateInstance.restype = ctypes.c_long
        def guid(value):
            return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)
        def method(pointer, index, result, *arguments):
            table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[index])
        if ole.CoInitializeEx(None, 0) < 0:
            raise VisibleInputGuardError("UI Automation MTA unavailable")
        automation, element = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            self.activation_stage = "uia_client_creating"
            clsid = guid("ff48dba4-60ef-4201-aa87-54103eef594e")
            iid = guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")
            if ole.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(automation)) < 0 or not automation:
                raise VisibleInputGuardError("UI Automation client unavailable")
            # IUnknown[0..2]; IUIAutomation::ElementFromHandle[6].
            resolve = method(automation, 6, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p))
            self.activation_stage = "uia_root_resolving"
            resolved = resolve(automation, hwnd, ctypes.byref(element))
            if resolved < 0 or not element:
                raise VisibleInputGuardError(f"UI Automation exact window root unavailable: {resolved & 0xffffffff:08x}")
            self.activation_stage = "uia_guard_rechecking"
            recheck()  # provider resolution can block or outlive the HWND
            # IUIAutomationElement::SetFocus is its first IUnknown method.
            self.activation_stage = "uia_focus_call"
            focused = method(element, 3, ctypes.c_long)(element)
            if focused < 0:
                raise VisibleInputGuardError(f"UI Automation root focus refused: {focused & 0xffffffff:08x}")
            return True
        finally:
            self.activation_stage = "uia_com_releasing"
            try:
                if element: method(element, 2, wintypes.ULONG)(element)
            finally:
                try:
                    if automation: method(automation, 2, wintypes.ULONG)(automation)
                finally:
                    ole.CoUninitialize()
                    self.activation_stage = "uia_complete"

    def activation_available(self, hwnd):
        for thread in (0, self.u.GetWindowThreadProcessId(hwnd, None)):
            info = _GUIInfo(cbSize=ctypes.sizeof(_GUIInfo))
            if not self.u.GetGUIThreadInfo(thread, ctypes.byref(info)):
                return False
            if info.hwndCapture or info.hwndMenuOwner or info.hwndMoveSize or info.flags & 0x1E:
                return False
        return True

    def caption_hit(self, hwnd, point):
        x, y = point
        if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
            return False
        result = ctypes.c_size_t()
        packed = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        # WM_NCHITTEST is a bounded read. Only HTCAPTION, never a caption button.
        ok = self.u.SendMessageTimeoutW(hwnd, 0x84, 0, packed, 0x22, 100, ctypes.byref(result))
        return bool(ok and result.value == 2)

    def root(self, hwnd):
        return self.u.GetAncestor(hwnd, 2)

    def root_owner(self, hwnd):
        return self.u.GetAncestor(hwnd, 3)

    def owner(self, hwnd):
        return self.u.GetWindow(hwnd, 4)

    def at(self, point):
        return self.u.WindowFromPoint(wintypes.POINT(*point))

    def capture(self):
        info = _GUIInfo(cbSize=ctypes.sizeof(_GUIInfo))
        if not self.u.GetGUIThreadInfo(0, ctypes.byref(info)):
            raise VisibleInputGuardError("mouse capture state unavailable")
        return info.hwndCapture

    def cursor(self):
        point = wintypes.POINT()
        if not self.u.GetCursorPos(ctypes.byref(point)):
            raise VisibleInputGuardError("cursor unavailable")
        return point.x, point.y

    def key(self, vk):
        return bool(self.u.GetAsyncKeyState(vk) & 0x8000)

    def start_hooks(self, hwnd, pid, interference):
        return _Hooks(self, hwnd, pid, interference)


class _Hooks:
    """Own message-pump thread. Callback only latches cancellation; never swallows."""
    def __init__(self, api, hwnd, pid, interference):
        self.api, self.hwnd, self.pid, self.interference = api, hwnd, pid, interference
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.error = None
        self.stop_reason = None
        self.cleanup_error = None
        self.heartbeat = time.monotonic()
        self.thread = threading.Thread(target=self._run, name="visible-input-interference", daemon=True)
        self.thread.start()
        if not self.ready.wait(3) or self.error:
            self.error = self.error or VisibleInputGuardError("physical interference hook startup failed")
            self._signal("interference_monitor_unavailable")
            self.stop.set()
            # The caller must retain this owner before health admission fails,
            # including when partial startup still has a hook to release.

    def _signal(self, reason):
        # First observed cause, not proof of the application's intent.
        if self.stop_reason is None:
            self.stop_reason = reason
        self.interference.set()

    def healthy(self):
        return self.thread.is_alive() and not self.error and time.monotonic() - self.heartbeat < 1

    def _run(self):
        a = self.api
        hooks, event = [], None
        def keyboard(code, wp, lp):
            if code >= 0 and _physical("key", ctypes.cast(lp, ctypes.POINTER(_Keyboard)).contents.flags):
                self._signal("physical_keyboard_input")
            return a.u.CallNextHookEx(None, code, wp, lp)
        def mouse(code, wp, lp):
            if code >= 0 and _physical("mouse", ctypes.cast(lp, ctypes.POINTER(_Mouse)).contents.flags):
                self._signal("physical_mouse_input")
            return a.u.CallNextHookEx(None, code, wp, lp)
        def destroyed(hook, event_id, hwnd, object_id, child, thread, stamp):
            if hwnd == self.hwnd and object_id == 0 and child == 0:
                self._signal("target_window_destroyed")  # HWND reuse is never admitted.
        callbacks = [a.hook_type(keyboard), a.hook_type(mouse), a.event_type(destroyed)]
        try:
            module = a.k.GetModuleHandleW(None)
            for kind, callback in zip((13, 14), callbacks[:2]):
                handle = a.u.SetWindowsHookExW(kind, callback, module, 0)
                if not handle:
                    raise VisibleInputGuardError("low-level hook unavailable")
                hooks.append(handle)
            event = a.u.SetWinEventHook(0x8001, 0x8001, None, callbacks[2], self.pid, 0, 0)
            if not event:
                raise VisibleInputGuardError("window destruction hook unavailable")
            self.ready.set()
            msg = wintypes.MSG()
            while not self.stop.is_set():
                while a.u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    a.u.TranslateMessage(ctypes.byref(msg))
                    a.u.DispatchMessageW(ctypes.byref(msg))
                self.heartbeat = time.monotonic()
                self.stop.wait(0.005)
        except Exception as exc:
            self.error = exc
            self._signal("interference_monitor_unavailable")
        finally:
            self.ready.set()
            # UnhookWinEvent must run on its installing thread. Keep callbacks
            # and failed handles alive there until their release is confirmed.
            while hooks or event:
                remaining = []
                for handle in hooks:
                    try:
                        released = a.u.UnhookWindowsHookEx(handle)
                    except Exception:
                        released = False
                    if not released:
                        remaining.append(handle)
                hooks = remaining
                if event:
                    try:
                        if a.u.UnhookWinEvent(event):
                            event = None
                    except Exception:
                        self.cleanup_error = VisibleInputGuardError("window hook cleanup pending")
                if hooks or event:
                    self.cleanup_error = VisibleInputGuardError("hook cleanup pending")
                    time.sleep(0.05)
            self.cleanup_error = None

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            raise VisibleInputGuardError("hook cleanup pending")


class VisibleInputGuard:
    def __init__(self, window: WindowBinding, observation: ObservationBinding | None, cancelled: Callable[[], bool]):
        self.window, self.observation, self.cancelled = window, observation, cancelled
        self._api = None
        self._hooks = None
        self._physical = threading.Event()
        self._identity = None
        self._bounds = None
        self._dpi = None
        self._thread = None
        self._active = False
        self._frame = None
        self._activation_point = None
        self._initial_foreground = None
        self.restore_state = "not_dispatched"
        # Retained after close: a Win32 request is dispatch even with 0 input events.
        self.activation_attempted = False
        self.activation_method = "none"
        self._activation_worker = None
        self._activation_result = None
        self._activation_error = None
        self._activation_aborted = threading.Event()

    def _belongs(self, hwnd):
        a, w = self._api, self.window
        if not hwnd or a.pid(hwnd) != w.pid:
            return False
        root = a.root(hwnd)
        target_root = a.root(w.window_id)
        if root == w.window_id:
            return True
        # Same PID is insufficient. A modal must explicitly be owned by target.
        return bool(target_root == w.window_id and a.owner(root) == w.window_id
                    and a.root_owner(root) == a.root_owner(w.window_id))

    def _check_interruption(self):
        if self.cancelled():
            raise VisibleInputGuardError("session_cancelled")
        if self._physical.is_set():
            raise VisibleInputGuardError(
                getattr(self._hooks, "stop_reason", None) or "input_interruption_unclassified")

    def _check(self):
        self._check_interruption()
        self._api.desktop()
        identity = self._api.identity(self.window.window_id)
        if identity[:2] != (self.window.pid, self.window.process_instance_id):
            raise VisibleInputGuardError("target process identity changed")
        # Compared unconditionally: the bound class is the host's own
        # measurement, and an unmeasured class (None) never matches.
        if self.window.window_class is None or identity[3] != self.window.window_class:
            raise VisibleInputGuardError("target window class changed")
        if self._identity is not None and identity != self._identity:
            raise VisibleInputGuardError("target HWND identity changed")
        self._check_not_kait_ui()
        bounds = self._api.bounds(self.window.window_id)
        if self._bounds is not None and bounds != self._bounds:
            raise VisibleInputGuardError("target DWM bounds changed")
        if self._hooks is not None and not self._hooks.healthy():
            raise VisibleInputGuardError("interference monitor unavailable")
        return identity, bounds

    def _check_restore(self):
        self._check_interruption()
        self._api.desktop()
        identity = self._api.identity(self.window.window_id, allow_minimized=True)
        if not self.window.process_instance_id or identity[:2] != (self.window.pid, self.window.process_instance_id):
            raise VisibleInputGuardError("target process identity changed")
        # Compared unconditionally: the bound class is the host's own
        # measurement, and an unmeasured class (None) never matches.
        if self.window.window_class is None or identity[3] != self.window.window_class:
            raise VisibleInputGuardError("target window class changed")
        if self._identity is not None and identity != self._identity:
            raise VisibleInputGuardError("target HWND identity changed")
        self._check_not_kait_ui()
        if self._hooks is not None and not self._hooks.healthy():
            raise VisibleInputGuardError("interference monitor unavailable")
        return identity

    def _check_not_kait_ui(self):
        # A browser tab (or anything) can start showing KAIT Studio at any
        # time; its approval buttons must never receive AI input. Only the
        # caption is visible here, i.e. the active tab's title (SSOT §2.5).
        if KAIT_CONTROL_TITLE_MARKER in self._api.caption(self.window.window_id):
            raise VisibleInputGuardError(ComputerUseGuardStop.AGENT_CONTROL_TITLE.value)

    def _in_target_tree(self, hwnd) -> bool:
        """The window is the target or a descendant of it, whatever process owns it.

        WebView2/CEF render widgets and UWP CoreWindows are child windows owned
        by their own browser process, so the topmost window at a point inside a
        Tauri/Electron/WebView2 target is routinely a different pid than the
        target while its root ancestor is exactly the target. A pid comparison
        therefore reports the target's own painted content as a foreign window
        and refuses every click on those apps. The question here is positional,
        not process-based: is the topmost window at this location inside the
        exact target window? ``_belongs`` keeps its stricter process/ownership
        meaning for foreground and event identity.
        """
        api, window = self._api, self.window
        if not hwnd:
            return False
        return api.root(hwnd) == window.window_id

    def _focus_in_target(self, focus) -> bool:
        """The focused window is inside the exact target window.

        Its root ancestor is the target (any process: WebView2/CEF render
        widgets and UWP CoreWindows are children of the target window), or
        it belongs like any event target (``_belongs``: the target's own
        process, in the target or in a modal the target owns). A console
        window another process put inside the target is a terminal.
        """
        api, window = self._api, self.window
        if api.root(focus) == window.window_id and api.pid(focus) != window.pid:
            # Absolute: this module is also loaded standalone by its tests.
            from kait_os_main.services.computer_use.windows_classifier import is_terminal_window_class

            if is_terminal_window_class(api.window_class(focus)):
                raise VisibleInputGuardError(ComputerUseGuardStop.KEYBOARD_FOCUS_IN_CONSOLE.value)
            return True
        return self._belongs(focus)

    def check_keyboard_focus(self, *, refuse_secure_field: bool = False) -> None:
        """Before a key Down: the ordinary per-event checks, then the window
        that will receive the key must be inside the exact target window;
        with ``refuse_secure_field`` (sensitive-field input off) it must not
        be a password edit control."""
        self.step()
        focus = self._api.keyboard_focus()
        if not focus or not self._focus_in_target(focus):
            raise VisibleInputGuardError(ComputerUseGuardStop.KEYBOARD_FOCUS_OUTSIDE_TARGET.value)
        if refuse_secure_field and self._api.secure_text_field(focus):
            raise VisibleInputGuardError(ComputerUseGuardStop.SENSITIVE_FIELD_FOCUS.value)

    def enter_restore(self) -> None:
        """One exact-HWND restore, before any screenshot or injected input.

        Reuses this guard's physical/destruction hook owner. Deliberately does
        not admit coordinate input or relax ordinary minimized-window guards.
        Caller owns cleanup even after partial admission or a native exception.
        """
        if self._active or self._hooks is not None:
            raise VisibleInputGuardError("guard already entered")
        self._api = self._api or _Win32()
        self._thread = threading.get_ident()
        self._identity = self._check_restore()
        self._hooks = self._api.start_hooks(self.window.window_id, self.window.pid, self._physical)
        self._check_restore()
        if any(self._api.key(vk) for vk in range(1, 255)):
            raise VisibleInputGuardError("physical pre-held input")
        if not self._api.activation_available(self.window.window_id):
            raise VisibleInputGuardError("restore blocked by capture or menu")
        self._check_restore()
        if not self._api.minimized(self.window.window_id):
            self.restore_state = "not_needed"
            return
        self.restore_state = "pending"  # exceptions cannot authorize replay
        if not self._api.restore(self.window.window_id):
            self.restore_state = "not_dispatched"
            raise VisibleInputGuardError("window restore refused")

    def finish_restore(self) -> bool:
        if self._hooks is None or threading.get_ident() != self._thread:
            raise VisibleInputGuardError("restore guard inactive or wrong thread")
        self._check_restore()
        if self._api.minimized(self.window.window_id):
            return False
        if self._api.identity(self.window.window_id) != self._identity:
            raise VisibleInputGuardError("target HWND identity changed")
        self._check_interruption()
        if self.restore_state != "not_needed":
            self.restore_state = "complete"
        return True

    def enter(self) -> None:
        self._enter(activation=False)

    def enter_activation(self) -> tuple[int, int] | None:
        self._enter(activation=True)
        return self._activation_point

    def _assert_activation_keys_up(self, reason="physical pre-held input"):
        held = [vk for vk in range(1, 255) if self._api.key(vk)]
        if held:
            # Capture only categories at failure; no key text or foreign app data.
            buttons = sum(vk in (1, 2, 4, 5, 6) for vk in held)
            modifiers = sum(vk in (16, 17, 18, 91, 92, 160, 161, 162, 163, 164, 165) for vk in held)
            raise VisibleInputGuardError(
                f"{reason}: buttons={buttons}, modifiers={modifiers}, other={len(held)-buttons-modifiers}"
            )

    def _check_activation(self, *, allow_no_foreground=False, check_preheld=True):
        self._check()
        foreground = self._api.foreground()
        if foreground not in (self._initial_foreground, self.window.window_id) and not (allow_no_foreground and not foreground):
            relation = "null" if not foreground else "other"
            raise VisibleInputGuardError(f"foreground changed during activation:{relation}")
        if not self._api.activation_available(self.window.window_id):
            raise VisibleInputGuardError("caption activation blocked by capture or menu")
        if check_preheld:
            self._assert_activation_keys_up()
        return foreground

    def _caption_point(self):
        left, top, right, bottom = self._bounds
        for y_offset in (12, 20, 28):
            for fraction in (0.5, 0.35, 0.65):
                point = (int(left + (right - left) * fraction), top + y_offset)
                if point[1] < bottom and self._api.at(point) == self.window.window_id and self._api.caption_hit(self.window.window_id, point):
                    return point
        return None

    def _select_activation(self):
        self._check_activation()
        hwnd = self.window.window_id
        if self._initial_foreground == hwnd:
            self.activation_method = "already_foreground"
            return
        self.activation_attempted = True  # before native call, including exceptions
        self.activation_method = "foreground_api"
        accepted = self._api.focus(hwnd)
        deadline = time.monotonic() + (0.25 if accepted else 0)
        while True:
            # GetForegroundWindow may be NULL while a window loses activation.
            # This bounded read-only interval admits no caption or key input.
            foreground = self._check_activation(allow_no_foreground=accepted)
            if foreground == hwnd:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        if accepted:
            # The request may still settle. Never layer a fallback onto it.
            raise VisibleInputGuardError("foreground request did not settle")
        self._activation_point = self._caption_point()
        self._check_activation()
        if self._activation_point is None:
            self.activation_method = "uia_root_focus"
            self._focus_activation_root()
        else:
            self.activation_method = "checked_caption_selection"
            self._check_activation()

    def _focus_activation_root(self):
        """One synchronous call; retain its exact owner until native return.

        A hung target must not block the session loop or make cleanup lie.
        close() refuses while this worker lives; the runtime retains this
        guard and its ordinary cleanup_pending/host lease obligation.
        """
        if self._activation_worker is not None:
            raise VisibleInputGuardError("UI Automation focus already requested")
        self._check_activation()
        def focus():
            try:
                # The worker may have been scheduled after cancellation or HWND
                # replacement. Check again immediately before the sole API call.
                self._check_activation()
                if self._activation_aborted.is_set():
                    raise VisibleInputGuardError("activation_cancelled_before_native_call")
                def recheck():
                    self._check_activation()
                    if self._activation_aborted.is_set():
                        raise VisibleInputGuardError("activation_cancelled_before_native_call")
                self._activation_result = self._api.focus_accessibility(self.window.window_id, recheck)
            except BaseException as exc:
                self._activation_error = exc
        self._activation_worker = threading.Thread(target=focus, name="visible-window-selection", daemon=False)
        try:
            self._activation_worker.start()
        except BaseException:
            self._activation_worker = None  # no native worker exists to reap
            raise

    def activation_pending(self):
        return self._activation_worker is not None and self._activation_worker.is_alive()

    @property
    def activation_stage(self):
        return getattr(self._api, "activation_stage", "not_started")

    def check_activation_pending(self):
        if not self._active or threading.get_ident() != self._thread:
            raise VisibleInputGuardError("guard inactive or wrong thread")
        # Pre-held keys were checked at admission and immediately before the
        # native mutation. While it runs, healthy low-level hooks still latch
        # physical input; API-injected key states are not pre-held evidence.
        self._check_activation(
            check_preheld=False,
            allow_no_foreground=self.activation_stage == "uia_focus_call",
        )

    def _enter(self, *, activation: bool) -> None:
        if self._active or self._dpi is not None:
            raise VisibleInputGuardError("guard already entered")
        self._api = self._api or _Win32()
        self._thread = threading.get_ident()
        try:
            self._dpi = self._api.dpi_enter()
            self._identity, self._bounds = self._check()
            if self.observation.window_ref != self.window.window_ref:
                raise VisibleInputGuardError("observation target mismatch")
            self._frame = self._coordinate_frame()
            self._hooks = self._api.start_hooks(self.window.window_id, self.window.pid, self._physical)
            # Recheck after hook admission, before any foreground mutation.
            self._check()
            # Never release someone else's already-held modifiers/buttons.
            if any(self._api.key(vk) for vk in range(1, 255)):
                raise VisibleInputGuardError("physical pre-held input")
            self._initial_foreground = self._api.foreground()
            if activation:
                self.activation_attempted = False
                self.activation_method = "none"
                self._activation_aborted.clear()
                self._select_activation()
            elif not self._belongs(self._initial_foreground):
                if not self._api.focus(self.window.window_id):
                    raise VisibleInputGuardError("SetForegroundWindow refused")
            self._active = True
            if self._activation_worker is None:
                self.step(self._activation_point)
            else:
                self.check_activation_pending()
        except Exception:
            self.close()
            raise

    def _coordinate_frame(self):
        o = self.observation
        if o is None:
            raise VisibleInputGuardError("observation required for input")
        left, top, right, bottom = self._bounds
        frame = getattr(o, "coordinate_frame", None)
        if frame:
            keys = ("origin_x", "origin_y", "scale_x", "scale_y", "width", "height")
            if not isinstance(frame, dict) or any(type(frame.get(k)) not in (int, float) or not math.isfinite(frame[k]) for k in keys):
                raise VisibleInputGuardError("invalid observation coordinate frame")
            ox, oy, sx, sy, width, height = (frame[k] for k in keys)
            if width <= 0 or height <= 0 or width != o.screenshot_width or height != o.screenshot_height or sx <= 0 or sy <= 0:
                raise VisibleInputGuardError("observation frame dimensions mismatch")
            if ox < left or oy < top or ox + width * sx > right or oy + height * sy > bottom:
                raise VisibleInputGuardError("observation crop is outside target DWM frame")
            return ox, oy, sx, sy
        if (o.screenshot_width, o.screenshot_height) != (right - left, bottom - top):
            raise VisibleInputGuardError("observation has no proven coordinate transform")
        return left, top, 1.0, 1.0

    def step(self, point: tuple[int, int] | None = None) -> None:
        if not self._active or threading.get_ident() != self._thread:
            raise VisibleInputGuardError("guard inactive or wrong thread")
        self._check()
        foreground = self._api.foreground()
        if self._activation_point is not None:
            if foreground not in (self._initial_foreground, self.window.window_id):
                raise VisibleInputGuardError("foreground changed during caption activation")
            if not self._api.activation_available(self.window.window_id):
                raise VisibleInputGuardError("caption activation blocked by capture or menu")
            point = self._activation_point if point is None else point
            if point != self._activation_point or self._api.at(point) != self.window.window_id or not self._api.caption_hit(self.window.window_id, point):
                raise VisibleInputGuardError("safe caption changed")
        elif not self._belongs(foreground):
            raise VisibleInputGuardError("target lost foreground")
        if point is not None:
            if len(point) != 2 or any(type(v) is not int for v in point):
                raise VisibleInputGuardError("invalid screen point")
            left, top, right, bottom = self._bounds
            if not (left <= point[0] < right and top <= point[1] < bottom):
                raise VisibleInputGuardError("point outside target")
            capture = self._api.capture()
            if capture:
                if not (self._in_target_tree(capture) or self._belongs(capture)):
                    raise VisibleInputGuardError("foreign mouse capture")
            else:
                hit = self._api.at(point)
                if not (self._in_target_tree(hit) or self._belongs(hit)):
                    raise VisibleInputGuardError("point occluded by non-target window")
        self._check_interruption()

    def finish_activation(self) -> bool:
        if not self._active or threading.get_ident() != self._thread:
            raise VisibleInputGuardError("guard inactive or wrong thread")
        if self._activation_worker is not None:
            self._activation_worker.join(timeout=0)
            if self._activation_worker.is_alive():
                raise VisibleInputGuardError("activation_mutation_pending")
            if self._activation_error is not None:
                raise self._activation_error
            if self._activation_result is not True:
                raise VisibleInputGuardError("UI Automation exact root focus refused")
            self._assert_activation_keys_up("input_down_after_activation")
        self._check()
        if self._api.foreground() != self.window.window_id:
            return False
        self._activation_point = None
        self.step()
        return True

    def cursor(self) -> tuple[int, int]:
        self.step()
        return self._api.cursor()

    def screen_point(self, x, y) -> tuple[int, int]:
        self.step()
        if any(type(v) not in (float, int) or not math.isfinite(v) for v in (x, y)):
            raise VisibleInputGuardError("invalid observation point")
        if not (0 <= x < self.observation.screenshot_width and 0 <= y < self.observation.screenshot_height):
            raise VisibleInputGuardError("point outside observation")
        ox, oy, sx, sy = self._frame
        point = math.floor(ox + x * sx), math.floor(oy + y * sy)
        self.step(point)
        return point

    def key_is_down(self, vk: int) -> bool:
        self.step()
        if type(vk) is not int or not 1 <= vk <= 254:
            raise VisibleInputGuardError("invalid virtual key")
        return self._api.key(vk)

    def close(self):
        self._active = False
        self._activation_aborted.set()
        if self._activation_worker is not None:
            self._activation_worker.join(timeout=0)
            if self._activation_worker.is_alive():
                raise VisibleInputGuardError("activation_mutation_pending")
        self._activation_point = None
        self._initial_foreground = None
        try:
            if self._hooks is not None:
                self._hooks.close()
                self._hooks = None
        finally:
            if self._dpi is not None:
                if threading.get_ident() != self._thread:
                    raise VisibleInputGuardError("DPI restoration requires entering thread")
                self._api.dpi_restore(self._dpi)
                self._dpi = None
