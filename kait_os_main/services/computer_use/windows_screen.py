"""Read-only Win32 display capture/facts for screen_surface (no input/storage).

Capture: installed Pillow ImageGrab.grab(all_screens=True,
include_layered_windows=True), Windows GDI backend; Pillow HPND license retained
by installed distribution. Upstream sources: PIL/ImageGrab.py and src/display.c
in https://github.com/python-pillow/Pillow . No vendored capture implementation,
new dependency, WGC consent bypass or fallback to a window collage. pywin32 is
already a Windows requirement. Existing observation_capture._physical_thread
supplies/restores PMv2 on the calling thread (never changes process DPI).

WinEvent hooks are out-of-context on a dedicated pumped thread. They never
send input, activate a window, inspect text, write a process or inject a DLL.
The service owns/TTL-closes the hook. Any relevant scene event invalidates the
frame, even a create/destroy or move/restore invisible to before/after snapshots.
"""
from __future__ import annotations

import ctypes
import ntpath
import os
import sys
import threading
from ctypes import wintypes

from .observation_capture import _physical_thread
from .screen_surface import ScreenMonitor, ScreenSnapshot, ScreenWindow, ScreenSurfaceError, _reason as _mask_reason
from .session_state import ProcessIdentityError, WindowBinding, resolve_windows_process_instance_id, resolve_windows_process_image_path


def _windows():
    if sys.platform != 'win32': raise ScreenSurfaceError('screen_host_unsupported')
    import win32api
    import win32gui
    return win32api,win32gui


class _Native:
    def __init__(self):
        _windows()
        self.user = ctypes.WinDLL('user32',use_last_error=True)
        self.dwm = ctypes.WinDLL('dwmapi',use_last_error=True)
        self.user.GetWindowDisplayAffinity.argtypes = [wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowDisplayAffinity.restype = wintypes.BOOL
        self.user.GetDpiForWindow.argtypes = [wintypes.HWND]
        self.user.GetDpiForWindow.restype = wintypes.UINT
        self.user.GetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(ctypes.c_ubyte),ctypes.POINTER(wintypes.DWORD)]
        self.user.GetLayeredWindowAttributes.restype = wintypes.BOOL
        self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = ctypes.c_long

    def dwm_int(self,hwnd,attribute):
        value = wintypes.DWORD()
        if self.dwm.DwmGetWindowAttribute(hwnd,attribute,ctypes.byref(value),ctypes.sizeof(value)) != 0:
            return None
        return value.value

    def paints_nothing(self,hwnd):
        """True only when Windows proves this layered window renders no pixel.

        ``SetLayeredWindowAttributes`` with ``LWA_ALPHA`` and alpha 0 makes the
        whole window transparent, so it occludes nothing and must not mask the
        screen. A per-pixel layered window (``UpdateLayeredWindow``) refuses
        this query: its alpha is unreadable, so it stays an occluder.
        """
        key = wintypes.DWORD(); alpha = ctypes.c_ubyte(); flags = wintypes.DWORD()
        if not self.user.GetLayeredWindowAttributes(hwnd,ctypes.byref(key),
                                                   ctypes.byref(alpha),ctypes.byref(flags)):
            return False
        return bool(flags.value & 0x00000002) and alpha.value == 0  # LWA_ALPHA

    def window(self,host,hwnd,*,cache=None):
        api,gui = _windows()
        if not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd):
            raise ScreenSurfaceError('screen_window_unavailable')
        import win32process
        tid,pid = win32process.GetWindowThreadProcessId(hwnd)
        rect = tuple(gui.GetWindowRect(hwnd))
        if not pid or rect[0] >= rect[2] or rect[1] >= rect[3]:
            raise ScreenSurfaceError('screen_window_geometry_unverified')
        # Unknown process is a masked surface, never a missing occluder.
        try: instance = resolve_windows_process_instance_id(pid)
        except RuntimeError: instance = None
        try:
            process_name = ntpath.basename(resolve_windows_process_image_path(pid))
        except RuntimeError:
            process_name = ''  # Unknown stays unreadable for the existing input policy.
        binding = WindowBinding(
            window_ref=f'screen_measurement_{hwnd:x}',app_ref=None,pid=pid,window_id=hwnd,
            app_name=process_name,process_name=process_name,title='',
            bounds={'x':rect[0],'y':rect[1],'width':rect[2]-rect[0],'height':rect[3]-rect[1]},
            minimized=False,is_on_screen=True,process_instance_id=instance)
        identity = host.classify_window(binding,cache=cache)
        from dataclasses import replace
        binding = replace(binding,identity=identity,window_class=identity.surface_class)
        instances = []
        for process in sorted({pid,*identity.hosted_pids}):
            try: token = resolve_windows_process_instance_id(process)
            except RuntimeError: token = ''
            instances.append((str(process),token))
        if not instance or not all(token for _,token in instances):
            # Missing hosted-process creation identity cannot be papered over by package name.
            binding = replace(binding,process_instance_id=None)
        affinity = wintypes.DWORD()
        affinity_known = self.user.GetWindowDisplayAffinity(hwnd,ctypes.byref(affinity))
        protected = not affinity_known or affinity.value != 0 or self.dwm_int(hwnd,14) is None
        visible = wintypes.RECT()
        visible_known = self.dwm.DwmGetWindowAttribute(hwnd,9,ctypes.byref(visible),ctypes.sizeof(visible)) == 0
        visible_rect = (visible.left,visible.top,visible.right,visible.bottom)
        if not visible_known or not (rect[0] <= visible.left < visible.right <= rect[2]
                and rect[1] <= visible.top < visible.bottom <= rect[3]):
            protected = True
            visible_rect = rect
        corner = self.dwm_int(hwnd,33)  # DWMWA_WINDOW_CORNER_PREFERENCE
        corner_radius = 0 if corner == 1 else 8 if corner == 3 else 16
        style = gui.GetWindowLong(hwnd,-20)
        layered = bool(style & 0x00080000)  # WS_EX_LAYERED
        translucent = bool(style & (0x00080000 | 0x00000020))  # WS_EX_LAYERED / TRANSPARENT
        paints_nothing = layered and self.paints_nothing(hwnd)
        dpi = int(self.user.GetDpiForWindow(hwnd))
        if dpi <= 0: raise ScreenSurfaceError('screen_window_dpi_unverified')
        origin = tuple(gui.ClientToScreen(hwnd,(0,0)))
        # Remeasure after classification; a reused/moving HWND is not this binding.
        if (tuple(win32process.GetWindowThreadProcessId(hwnd)) != (tid,pid)
                or tuple(gui.GetWindowRect(hwnd)) != rect):
            raise ScreenSurfaceError('screen_window_identity_raced')
        if instance:
            host.assert_live_process_instance(pid,instance)
        return ScreenWindow(binding,rect,origin,dpi,tuple(instances),bool(protected),translucent,
                            visible_rect,corner_radius,paints_nothing)


def untitled_windows(host, *, pid: int | None, window_id: int | None,
                     excluded: set[int], cache=None) -> list[WindowBinding]:
    """Cua 0.14.1 omits visible roots without captions even in exact lookups.

    Read native facts only, never pixels or captions. Never use GA_ROOTOWNER:
    an owned popup and its parent are distinct observation and input targets.
    Unlike a display capture we may omit an unmeasurable *candidate*; we must
    never omit a potential occluder from snapshot() or its event fence.
    """
    if sys.platform != 'win32' or (window_id is not None and not pid):
        return []
    api, gui = _windows()
    import win32process
    host.assert_default_input_desktop()
    found = []
    with _physical_thread():
        native = _Native()
        monitors = [rect for _, _, rect in api.EnumDisplayMonitors()]
        if window_id is None:
            handles = []
            gui.EnumWindows(lambda hwnd, _: handles.append(hwnd), None)
        else:
            handles = [window_id]
        for hwnd in handles[:4096]:
            try:
                if (hwnd in excluded or not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd)
                        or gui.IsIconic(hwnd) or gui.GetAncestor(hwnd, 2) != hwnd):
                    continue
                thread, owner = win32process.GetWindowThreadProcessId(hwnd)
                if not thread or not owner or owner == os.getpid() or (pid is not None and owner != pid):
                    continue
                if native.dwm_int(hwnd, 14) != 0 or gui.GetWindowTextLength(hwnd) != 0:
                    continue
                measured = native.window(host, hwnd, cache=cache)
                b = measured.binding
                if (b.pid != owner or not b.process_name or _mask_reason(measured)
                        or not any(measured.rect[0] < r[2] and measured.rect[2] > r[0]
                                   and measured.rect[1] < r[3] and measured.rect[3] > r[1] for r in monitors)):
                    continue
                if (tuple(win32process.GetWindowThreadProcessId(hwnd)) != (thread, owner)
                        or not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd)
                        or gui.GetAncestor(hwnd, 2) != hwnd or native.dwm_int(hwnd, 14) != 0
                        or gui.GetWindowTextLength(hwnd) != 0):
                    continue
                found.append(b)
            except (gui.error, OSError, ScreenSurfaceError, ProcessIdentityError):
                # Closed, replaced or unreadable: no synthetic target or retry.
                continue
    host.assert_default_input_desktop()
    return found


def snapshot(host) -> ScreenSnapshot:
    """Complete native monitor topology + visible top-level windows, top first."""
    api,gui = _windows()
    host.assert_default_input_desktop()
    with _physical_thread():
        native = _Native()
        shcore = ctypes.WinDLL('shcore',use_last_error=True)
        shcore.GetScaleFactorForMonitor.argtypes = [wintypes.HANDLE,ctypes.POINTER(ctypes.c_int)]
        shcore.GetScaleFactorForMonitor.restype = ctypes.c_long
        monitors = []
        for handle,dc,rect in api.EnumDisplayMonitors():
            info = api.GetMonitorInfo(handle)
            scale = ctypes.c_int()
            if shcore.GetScaleFactorForMonitor(int(handle),ctypes.byref(scale)) != 0 or scale.value <= 0:
                raise ScreenSurfaceError('screen_monitor_dpi_unverified')
            settings = api.EnumDisplaySettings(info['Device'],-1)
            # Include rotation and mode identity: 180-degree changes may preserve bounds.
            orientation = int(settings.DisplayOrientation)
            dpi = round(96*scale.value/100)
            monitors.append(ScreenMonitor(str(info['Device']),tuple(rect),dpi,dpi,orientation,
                                          bool(info['Flags'] & 1)))
        handles = []
        gui.EnumWindows(lambda hwnd,_: handles.append(hwnd),None)
        windows = []
        cache = host.new_measurement_cache()
        for hwnd in handles:
            if not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd): continue
            cloaked = native.dwm_int(hwnd,14)  # DWMWA_CLOAKED
            if cloaked: continue
            rect = tuple(gui.GetWindowRect(hwnd))
            if rect[0] >= rect[2] or rect[1] >= rect[3]: continue  # zero-area HWND has no pixels
            if not any(rect[0] < m.rect[2] and rect[2] > m.rect[0] and
                       rect[1] < m.rect[3] and rect[3] > m.rect[1] for m in monitors): continue
            # Enumeration/measurement failure cannot silently omit an occluder.
            windows.append(native.window(host,hwnd,cache=cache))
        host.assert_default_input_desktop()
        return ScreenSnapshot(tuple(sorted(monitors,key=lambda m:m.monitor_id)),tuple(windows))


def window_from_point(host,x: int,y: int) -> ScreenWindow:
    """WindowFromPoint + GA_ROOT, NOT foreground/nearest/window-title fallback."""
    api,gui = _windows()
    host.assert_default_input_desktop()
    with _physical_thread():
        hit = int(gui.WindowFromPoint((x,y)) or 0)
        root = int(gui.GetAncestor(hit,2) or 0) if hit else 0  # GA_ROOT
        if not root: raise ScreenSurfaceError('screen_point_window_unverified')
        measured = _Native().window(host,root)
        again = int(gui.WindowFromPoint((x,y)) or 0)
        if not again or int(gui.GetAncestor(again,2) or 0) != root:
            raise ScreenSurfaceError('screen_point_identity_changed')
        host.assert_default_input_desktop()
        return measured


def capture_pixels(host,bounds):
    """Unsafe raw pixels: ONLY screen_surface may encode after policy masking."""
    _windows()
    from PIL import ImageGrab
    host.assert_default_input_desktop()
    with _physical_thread():
        # bbox semantics use physical virtual-screen coordinates, including negatives.
        image = ImageGrab.grab(bbox=bounds,all_screens=True,include_layered_windows=True)
        try:
            host.assert_default_input_desktop()
            return image
        except BaseException:
            image.close()
            raise


class _SceneEventFootprints:
    """Ignore only a measured nonpainting lifecycle, never names/process classes.

    LOCATION/REORDER remain unconditional fences: even offscreen->visible->
    offscreen ABA before a delayed callback cannot inherit an old exemption.
    Unknown creation/destruction/read failures remain invalidating events.
    """
    def __init__(self):
        self.nonpainting = set()

    def topology_changed(self):
        self.nonpainting.clear()

    def relevant(self, kind, hwnd, obj, root, rect, desktop, exists=None):
        if kind in (3,0x20):
            return True
        if kind not in (0x8000,0x8001,0x8002,0x8003,0x8004,0x800B) or obj != 0:
            return False
        if root and root != hwnd:
            return False
        if kind in (0x8004,0x800B):
            self.nonpainting.discard(hwnd)
            return True
        nonpainting = rect is not None and (
            rect[0]>=rect[2] or rect[1]>=rect[3]
            or (desktop is not None and (rect[2]<=desktop[0] or rect[0]>=desktop[2]
                or rect[3]<=desktop[1] or rect[1]>=desktop[3])))
        if kind == 0x8000:
            self.nonpainting.discard(hwnd)
            if nonpainting:
                if len(self.nonpainting)>=4096: self.nonpainting.clear()
                self.nonpainting.add(hwnd)
                return False
            return True
        known = hwnd in self.nonpainting
        absent = kind in (0x8001,0x8003) and exists is False
        if kind == 0x8001 or (not nonpainting and not absent):
            self.nonpainting.discard(hwnd)
        return not (known and (nonpainting or absent))


class WindowsScreenWatch:
    """A pumped WinEvent revision counter; close is idempotent and joins its thread."""
    def __init__(self):
        _windows()
        self._ready = threading.Event()
        self._closed = False
        self._error = False
        self._cleanup_error = False
        self._barrier = threading.Event()
        self._query_lock = threading.Lock()
        self._revision = 0
        self._lock = threading.Lock()
        self._thread_id = 0
        self._thread = threading.Thread(target=self._run,name='cu-screen-events',daemon=True)
        self._thread.start()
        if not self._ready.wait(3) or self._error:
            self.close()
            raise ScreenSurfaceError('screen_event_watch_unavailable')

    def revision(self):
        import win32api
        # Drain preceding out-of-context callbacks on their owning message pump,
        # rather than reading a counter while a delivered event is still queued.
        with self._query_lock:
            with self._lock:
                if self._closed or self._error or not self._thread.is_alive():
                    raise ScreenSurfaceError('screen_event_watch_unavailable')
            self._barrier.clear()
            win32api.PostThreadMessage(self._thread_id,0x8001,0,0)
            if not self._barrier.wait(2): raise ScreenSurfaceError('screen_event_watch_unavailable')
            with self._lock:
                if self._closed or self._error: raise ScreenSurfaceError('screen_event_watch_unavailable')
                return self._revision

    def close(self):
        import win32api
        with self._lock:
            self._closed = True
        if self._thread_id:
            try: win32api.PostThreadMessage(self._thread_id,0x0012,0,0)  # WM_QUIT
            except Exception: pass
        if self._thread is not threading.current_thread(): self._thread.join(3)
        if self._thread.is_alive() or self._cleanup_error:
            raise ScreenSurfaceError('screen_event_watch_cleanup_pending')

    def _run(self):
        import secrets
        import win32api
        import win32gui
        hook = notify_window = atom = None
        class_name = 'KAITReadOnlyDisplayWatch_' + secrets.token_hex(8)
        instance = win32api.GetModuleHandle(None)
        user = ctypes.WinDLL('user32',use_last_error=True)
        kernel = ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.GetCurrentThreadId.restype = wintypes.DWORD
        callback_type = ctypes.WINFUNCTYPE(None,wintypes.HANDLE,wintypes.DWORD,wintypes.HWND,
                                           ctypes.c_long,ctypes.c_long,wintypes.DWORD,wintypes.DWORD)
        footprints = _SceneEventFootprints()
        user.GetWindowRect.argtypes = [wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
        user.GetWindowRect.restype = wintypes.BOOL
        user.IsWindow.argtypes = [wintypes.HWND]; user.IsWindow.restype = wintypes.BOOL
        user.GetSystemMetrics.argtypes = [ctypes.c_int]; user.GetSystemMetrics.restype = ctypes.c_int
        user.SetWinEventHook.argtypes = [wintypes.DWORD,wintypes.DWORD,wintypes.HMODULE,
                                        callback_type,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD]
        user.SetWinEventHook.restype = wintypes.HANDLE
        user.UnhookWinEvent.argtypes = [wintypes.HANDLE]; user.UnhookWinEvent.restype = wintypes.BOOL
        user.GetAncestor.argtypes = [wintypes.HWND,wintypes.UINT]; user.GetAncestor.restype = wintypes.HWND
        user.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),wintypes.HWND,wintypes.UINT,wintypes.UINT,wintypes.UINT]
        user.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),wintypes.HWND,wintypes.UINT,wintypes.UINT]
        user.GetMessageW.restype = ctypes.c_int
        @callback_type
        def event(_hook,kind,hwnd,obj,child,_tid,_time):
            try:
                root = user.GetAncestor(hwnd,2) if hwnd else None
                rect = desktop = exists = None
                if kind in (0x8000,0x8001,0x8002,0x8003) and obj == 0:
                    with _physical_thread():
                        value = wintypes.RECT()
                        if hwnd and user.GetWindowRect(hwnd,ctypes.byref(value)):
                            rect = (value.left,value.top,value.right,value.bottom)
                        exists = bool(hwnd and user.IsWindow(hwnd))
                        x,y,width,height = (user.GetSystemMetrics(n) for n in (76,77,78,79))
                        if width>0 and height>0: desktop = (x,y,x+width,y+height)
                if footprints.relevant(kind,int(hwnd or 0),obj,int(root or 0),rect,desktop,exists):
                    with self._lock: self._revision += 1
            except BaseException:
                # A failed native relevance measurement never preserves authority.
                with self._lock: self._error = True
        try:
            self._thread_id = int(kernel.GetCurrentThreadId())
            message = wintypes.MSG()
            user.PeekMessageW(ctypes.byref(message),None,0,0,0)
            def notification(hwnd,msg,wparam,lparam):
                # Invisible top-level receiver: HWND_MESSAGE does not receive
                # broadcasts. Catch display/DPI/device ABA even if final bounds
                # equal the old topology. Never show/activate this zero-size HWND.
                if msg in (0x007E,0x001A,0x02E0,0x0219):
                    footprints.topology_changed()
                    with self._lock: self._revision += 1
                return win32gui.DefWindowProc(hwnd,msg,wparam,lparam)
            wc = win32gui.WNDCLASS()
            wc.hInstance = instance
            wc.lpszClassName = class_name
            wc.lpfnWndProc = notification
            atom = win32gui.RegisterClass(wc)
            notify_window = win32gui.CreateWindowEx(0,class_name,'',0,0,0,0,0,0,0,instance,None)
            hook = user.SetWinEventHook(1,0x8017,None,event,0,0,0)
            if not hook: raise ScreenSurfaceError('screen_event_watch_unavailable')
            self._ready.set()
            while True:
                status = user.GetMessageW(ctypes.byref(message),None,0,0)
                if status == 0: break
                if status < 0: raise ScreenSurfaceError('screen_event_watch_unavailable')
                if message.message == 0x8001 and not message.hWnd:
                    self._barrier.set()
                else:
                    user.TranslateMessage(ctypes.byref(message))
                    user.DispatchMessageW(ctypes.byref(message))
        except BaseException:
            with self._lock: self._error = True
        finally:
            if hook and not user.UnhookWinEvent(hook):
                with self._lock: self._cleanup_error = True
            try:
                if notify_window: win32gui.DestroyWindow(notify_window)
                if atom: win32gui.UnregisterClass(class_name,instance)
            except Exception:
                with self._lock: self._cleanup_error = True
            self._ready.set()
            self._barrier.set()
