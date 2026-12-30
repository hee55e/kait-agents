from __future__ import annotations

import ctypes
import sys
import time
import os
import math
from collections.abc import Callable
from threading import Event, RLock, Thread, get_ident
from typing import Any, Protocol

# This owner represents a host-attached session, including observation, not a
# claim that an input event is in flight. Remote/isolated runtimes do not use it.
BANNER_TITLE = "KAIT 컴퓨터 제어 세션"
BANNER_CANCEL_HINT = "Esc로 중지"
BANNER_TEXT = f"{BANNER_TITLE}  ·  {BANNER_CANCEL_HINT}"


def overlay_layout(width: int, height: int, dpi: int) -> dict[str, Any]:
    """Monitor-local physical pixels; never use a virtual-desktop bounding box."""
    scale = max(1.0, dpi / 96)
    w = min(round(400 * scale), width - 32)
    h = round(44 * scale)
    return {"banner": ((width - w) // 2, round(min(height * .055, 64 * scale)), w, h),
            "font_size": round(16 * scale), "border": max(2, round(2 * scale)),
            "scale": scale}


def indicator_colors(visual_identity: Any = None) -> dict[str, Any]:
    from kait_os_main.core.ai_identity.visual_identity import contrast_ratio
    def rgb(value):
        return tuple(int(value[i:i+2],16) for i in (1,3,5))
    def gradient(a,b):
        left,right=rgb(a),rgb(b)
        return tuple("#"+"".join(f"{round(x+(y-x)*t/255):02x}" for x,y in zip(left,right)) for t in range(256))
    neutral={"edge":"#6484ff", "glow":"#5a73ff", "outline":"#9eb2ff",
             "gradient":gradient("#4163d2","#685ad8"), "text":"#ffffff"}
    palette=visual_identity.get("palette") if isinstance(visual_identity,dict) else None
    if not isinstance(palette,dict): return neutral
    try:
        for key in ("primary","accent","glow","contrast"):
            contrast_ratio(palette[key],"#ffffff")
        ramp=gradient(palette["primary"],palette["accent"])
        candidates=(palette["contrast"],"#000000","#ffffff")
        text=max(candidates,key=lambda c:min(contrast_ratio(c,b) for b in ramp))
        # Keep identity projection untouched. If no single text color clears the
        # complete ramp, a quiet dark surface retains exact identity edge/glow.
        if min(contrast_ratio(text,b) for b in ramp) < 4.5:
            ramp=gradient("#0b1020","#0b1020");text="#ffffff"
        return {"edge":palette["primary"],"glow":palette["glow"],
                "outline":palette["accent"],"gradient":ramp,"text":text}
    except (KeyError,ValueError,TypeError,AttributeError):
        return neutral


def _color_rgb(value):
    return tuple(int(value[i:i+2],16) for i in (1,3,5))


def render_overlay(width: int, height: int, dpi: int, *, visual_identity: Any = None):
    """Static blue-violet alpha artwork; the center stays completely transparent.

    Pillow is an existing screenshot dependency, not another UI/event runtime.
    Windows supplies Malgun Gothic for Korean; absence fails startup rather than
    presenting unreadable replacement glyphs for the stop instruction.
    """
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    colors = indicator_colors(visual_identity)
    layout = overlay_layout(width, height, dpi)
    scale = layout["scale"]
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    for inset in range(round(10 * scale) - 1, -1, -1):
        alpha = round(210 * math.exp(-inset / (2.0 * scale)))
        draw.rectangle((inset, inset, width-1-inset, height-1-inset),
                       outline=(*_color_rgb(colors["edge"]), alpha), width=1)
    x, y, w, h = layout["banner"]
    radius = round(9 * scale)
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w-1, h-1), radius, fill=255)
    shadow = Image.new("RGBA", image.size)
    ImageDraw.Draw(shadow).rounded_rectangle((x-1,y-1,x+w,y+h), radius,
                                             fill=(*_color_rgb(colors["glow"]),95))
    image = Image.alpha_composite(image, shadow.filter(ImageFilter.GaussianBlur(8*scale)))
    banner = Image.new("RGBA", (w,h))
    bd = ImageDraw.Draw(banner)
    for col in range(w):
        t = col / max(1,w-1)
        bd.line((col,0,col,h), fill=(*_color_rgb(colors["gradient"][round(t*255)]),255))
    banner.putalpha(mask)
    image.alpha_composite(banner,(x,y))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((x,y,x+w-1,y+h-1),radius,outline=(*_color_rgb(colors["outline"]),210),width=1)
    font_path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "malgunbd.ttf")
    font = ImageFont.truetype(font_path,layout["font_size"])
    # Measure actual Korean glyphs, not character counts; preserve readable text.
    box = draw.textbbox((0,0),BANNER_TEXT,font=font)
    if box[2]-box[0] > w-round(24*scale):
        raise ComputerUseIndicatorError("Monitor cannot fit the readable control status")
    draw.text((x+(w-(box[2]-box[0]))/2-box[0], y+(h-(box[3]-box[1]))/2-box[1]),
              BANNER_TEXT, font=font, fill=(*_color_rgb(colors["text"]),255))
    return image


class ComputerUseIndicatorError(RuntimeError):
    """Raised when visible control or its physical stop path is unavailable."""


class ComputerUseIndicatorBackend(Protocol):
    @property
    def is_alive(self) -> bool: ...

    def start(self, on_escape: Callable[[], None]) -> None: ...

    def stop(self) -> None: ...


CallbackScheduler = Callable[[Callable[[], None]], None]


def _schedule_on_daemon_thread(callback: Callable[[], None]) -> None:
    Thread(target=callback, name="kait-computer-use-interrupt", daemon=True).start()


class WindowsComputerUseIndicator:
    """Fail-closed owner for the Windows control banner and physical Esc stop.

    The backend owns the native window and keyboard hook. The wrapper keeps the
    hook callback small: it schedules the caller's interrupt callback outside
    the hook thread and emits it at most once for each successful start.
    """

    def __init__(
        self,
        *,
        on_escape: Callable[[], None],
        visual_identity: Any = None,
        backend: ComputerUseIndicatorBackend | None = None,
        schedule_callback: CallbackScheduler = _schedule_on_daemon_thread,
        platform_name: str = sys.platform,
    ) -> None:
        if not callable(on_escape):
            raise TypeError("on_escape must be callable")
        if not callable(schedule_callback):
            raise TypeError("schedule_callback must be callable")
        self._on_escape = on_escape
        self._backend = backend if backend is not None else Win32IndicatorBackend(visual_identity=visual_identity)
        self._schedule_callback = schedule_callback
        self._platform_name = str(platform_name)
        self._lock = RLock()
        self._active = False
        self._backend_started = False
        self._escape_scheduled = False
        self._last_callback_error: BaseException | None = None

    @property
    def is_active(self) -> bool:
        with self._lock:
            active = self._active
        if active and not self._backend_is_alive():
            self._handle_backend_failure()
            return False
        return active

    def owns_window(self, pid: int, window_id: int) -> bool:
        """Exclusion only; never grant input authority from an overlay identity."""
        probe = getattr(self._backend, "owns_window", None)
        return callable(probe) and probe(pid, window_id) is True

    @property
    def last_callback_error(self) -> BaseException | None:
        with self._lock:
            return self._last_callback_error

    def start(self) -> bool:
        """Start visible control, returning false when it is already active."""

        with self._lock:
            if self._backend_started and self._backend_is_alive():
                return False
            if self._platform_name != "win32":
                raise ComputerUseIndicatorError(
                    "Windows Computer Use visible control is unavailable on "
                    f"platform {self._platform_name!r}"
                )
            self._escape_scheduled = False
            self._last_callback_error = None
            # Partial startup can already own a native window or hook.
            self._backend_started = True
            try:
                self._backend.start(self._handle_physical_escape)
            except BaseException as error:
                try:
                    self._backend.stop()
                except (OSError, ComputerUseIndicatorError):
                    raise
                self._backend_started = False
                raise ComputerUseIndicatorError(
                    "Windows Computer Use cannot start without both the visible "
                    "banner and physical Esc hook"
                ) from error
            self._active = True
            self._backend_started = True
            return True

    def stop(self) -> bool:
        """Stop visible control, returning false when it is already stopped."""

        with self._lock:
            if not self._backend_started:
                return False
            self._active = False
            self._escape_scheduled = False
        try:
            self._backend.stop()
        except BaseException as error:
            raise ComputerUseIndicatorError(
                "Windows Computer Use visible control did not stop cleanly"
            ) from error
        with self._lock:
            self._backend_started = False
        return True

    def set_visual_identity(self, identity: Any) -> None:
        if self.is_active:
            self._backend.set_visual_identity(identity)

    def _handle_physical_escape(self) -> None:
        with self._lock:
            if not self._active or self._escape_scheduled:
                return
            self._active = False
            self._escape_scheduled = True
        self._schedule_interrupt()

    def _handle_backend_failure(self) -> None:
        with self._lock:
            if not self._active or self._escape_scheduled:
                return
            self._active = False
            self._escape_scheduled = True
        self._schedule_interrupt()

    def _schedule_interrupt(self) -> None:
        try:
            self._schedule_callback(self._deliver_escape)
        except BaseException as error:
            with self._lock:
                self._last_callback_error = error
            # Keep cancellation off the low-level hook even if an injected
            # event-loop scheduler unexpectedly refuses the callback.
            _schedule_on_daemon_thread(self._deliver_escape)

    def _backend_is_alive(self) -> bool:
        health = getattr(self._backend, "is_alive", True)
        try:
            return bool(health() if callable(health) else health)
        except BaseException as error:
            with self._lock:
                self._last_callback_error = error
            return False

    def _deliver_escape(self) -> None:
        try:
            self._on_escape()
        except BaseException as error:
            with self._lock:
                self._last_callback_error = error

    def __enter__(self) -> WindowsComputerUseIndicator:
        self.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.stop()


class Win32IndicatorBackend:
    """Native non-activating banner and global physical-Escape hook."""

    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WINDOW_EX_STYLE = (WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
                       | WS_EX_LAYERED | WS_EX_TRANSPARENT)

    WH_KEYBOARD_LL = 13
    VK_ESCAPE = 0x1B
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_QUIT = 0x0012
    LLKHF_INJECTED = 0x00000010

    _WS_POPUP = 0x80000000
    _SS_CENTER = 0x00000001
    _SS_CENTERIMAGE = 0x00000200
    _SW_SHOWNOACTIVATE = 4
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040
    _PM_NOREMOVE = 0x0000
    _WM_SETFONT = 0x0030

    def __init__(
        self,
        *,
        visual_identity: Any = None,
        startup_timeout_seconds: float = 5.0,
        shutdown_timeout_seconds: float = 5.0,
    ) -> None:
        if startup_timeout_seconds <= 0 or shutdown_timeout_seconds <= 0:
            raise ValueError("indicator timeouts must be positive")
        self._startup_timeout_seconds = float(startup_timeout_seconds)
        self._shutdown_timeout_seconds = float(shutdown_timeout_seconds)
        self._lock = RLock()
        self._ready = Event()
        self._thread: Thread | None = None
        self._thread_id: int | None = None
        self._startup_error: BaseException | None = None
        self._runtime_error: BaseException | None = None
        self._stop_requested = False
        self._hook_callback: Any = None
        self._render_resources: list[list[Any]] = []
        self._owned_windows: set[int] = set()
        self._visual_identity = visual_identity
        self._colors = indicator_colors(visual_identity)
        self._palette_ready = Event()
        self._pending_identity: Any = None
        self._palette_pending = False

    @property
    def is_alive(self) -> bool:
        with self._lock:
            return bool(
                self._thread is not None
                and self._thread.is_alive()
                and self._ready.is_set()
                and self._runtime_error is None
                and not self._stop_requested
            )

    def start(self, on_escape: Callable[[], None]) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready = Event()
            self._thread_id = None
            self._startup_error = None
            self._runtime_error = None
            self._stop_requested = False
            thread = Thread(
                target=self._run,
                args=(on_escape,),
                name="kait-computer-use-win32-indicator",
                daemon=True,
            )
            self._thread = thread
            thread.start()

        if not self._ready.wait(self._startup_timeout_seconds):
            self.stop()
            raise ComputerUseIndicatorError(
                "Timed out while creating the Computer Use banner and Esc hook"
            )
        with self._lock:
            startup_error = self._startup_error
        if startup_error is not None:
            self.stop()
            raise ComputerUseIndicatorError(
                "Could not create the Computer Use banner and Esc hook"
            ) from startup_error
        if not self.is_alive:
            self.stop()
            raise ComputerUseIndicatorError(
                "Computer Use banner or physical Esc hook stopped during startup"
            )

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            thread_id = self._thread_id
            self._stop_requested = True
        if thread is None:
            return
        if thread.is_alive() and thread_id is not None:
            self._post_quit(thread_id)
        if thread.ident != get_ident():
            thread.join(self._shutdown_timeout_seconds)
            if thread.is_alive():
                raise ComputerUseIndicatorError(
                    "Timed out while stopping the Computer Use banner and Esc hook"
                )
        with self._lock:
            if not thread.is_alive():
                self._thread = None
                self._thread_id = None

    def owns_window(self, pid: int, window_id: int) -> bool:
        with self._lock:
            return pid == os.getpid() and window_id in self._owned_windows

    def _forget_owned_window(self, window_id: int) -> None:
        with self._lock:
            self._owned_windows.discard(window_id)

    def set_visual_identity(self, identity: Any) -> None:
        colors = indicator_colors(identity)
        with self._lock:
            if colors == self._colors: return
            self._pending_identity = identity
            self._palette_pending = True
            self._palette_ready.clear()
        if not self._palette_ready.wait(self._startup_timeout_seconds) or not self.is_alive:
            raise ComputerUseIndicatorError("Control indicator color update unavailable")

    @staticmethod
    def _post_quit(thread_id: int) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostThreadMessageW.argtypes = [
            ctypes.c_ulong,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.PostThreadMessageW.restype = ctypes.c_int
        if not user32.PostThreadMessageW(
            thread_id,
            Win32IndicatorBackend.WM_QUIT,
            0,
            0,
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def _run(self, on_escape: Callable[[], None]) -> None:
        hook_handle: Any = None
        window_handles: list[Any] = []
        dpi_context: Any = None
        ready_announced = False
        try:
            bindings = self._load_bindings()
            user32, kernel32, gdi32, msg_type, keyboard_type, hook_proc_type = (
                bindings[key] for key in (
                    "user32", "kernel32", "gdi32", "msg_type",
                    "keyboard_type", "hook_proc_type",
                )
            )

            with self._lock:
                self._thread_id = int(kernel32.GetCurrentThreadId())
            msg = msg_type()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, self._PM_NOREMOVE)

            instance = kernel32.GetModuleHandleW(None)
            # Scope DPI awareness to this owner thread; never alter the host process.
            if hasattr(user32, "SetThreadDpiAwarenessContext"):
                dpi_context = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
                if not dpi_context:
                    raise ctypes.WinError(ctypes.get_last_error())
            self._create_overlay_windows(bindings, instance, window_handles)

            @hook_proc_type
            def keyboard_hook(code: int, message: int, payload: int) -> int:
                if code >= 0:
                    keyboard = ctypes.cast(payload, ctypes.POINTER(keyboard_type)).contents
                    vk_code = int(keyboard.vkCode)
                    flags = int(keyboard.flags)
                    if self._is_physical_escape_keydown(
                        message=message, vk_code=vk_code, flags=flags,
                    ):
                        try:
                            on_escape()
                        except BaseException as error:
                            with self._lock:
                                self._runtime_error = error
                        return 1
                    if (vk_code == self.VK_ESCAPE and not flags & self.LLKHF_INJECTED
                            and message in (self.WM_KEYUP, self.WM_SYSKEYUP)):
                        return 1
                return int(user32.CallNextHookEx(hook_handle, code, message, payload))

            self._hook_callback = keyboard_hook
            hook_handle = user32.SetWindowsHookExW(
                self.WH_KEYBOARD_LL, keyboard_hook, instance, 0,
            )
            if not hook_handle:
                raise ctypes.WinError(ctypes.get_last_error())

            for handle in window_handles:
                user32.ShowWindow(handle, self._SW_SHOWNOACTIVATE)
            if hasattr(user32, "SetTimer") and not user32.SetTimer(None,0,1000,None):
                raise ctypes.WinError(ctypes.get_last_error())
            ready_announced = True
            self._ready.set()

            while True:
                result = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if result == 0:
                    break
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                # A display/DPI change invalidates the scope artwork. Cancel the
                # session rather than keep stale perimeter coordinates on screen.
                if getattr(msg, "message", None) == 0x0113:  # thread WM_TIMER
                    if (self._enumerate_monitors(user32) != self._monitor_rects
                            or [int(user32.GetDpiForWindow(h)) for h in window_handles] != self._monitor_dpis):
                        raise ComputerUseIndicatorError("Display geometry changed; restart the control session")
                    if self._palette_pending:
                        with self._lock:
                            identity = self._pending_identity
                            for handle,rect,dpi in zip(window_handles,self._monitor_rects,self._monitor_dpis):
                                x,y,width,height=rect
                                self._upload_overlay(bindings,handle,x,y,render_overlay(width,height,dpi,visual_identity=identity))
                            self._visual_identity=identity
                            self._colors=indicator_colors(identity)
                            self._palette_pending=False
                            self._palette_ready.set()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except BaseException as error:
            with self._lock:
                if ready_announced:
                    self._runtime_error = error
                else:
                    self._startup_error = error
        finally:
            with self._lock:
                unexpected_stop = ready_announced and not self._stop_requested
                if unexpected_stop and self._runtime_error is None:
                    self._runtime_error = RuntimeError(
                        "Computer Use banner or physical Esc hook stopped unexpectedly"
                    )
            if unexpected_stop:
                try:
                    on_escape()
                except BaseException as error:
                    with self._lock:
                        self._runtime_error = error
            try:
                while hook_handle or window_handles or self._render_resources:
                    try:
                        if hook_handle and user32.UnhookWindowsHookEx(hook_handle):
                            hook_handle = None
                    except Exception:
                        self._runtime_error = ComputerUseIndicatorError("Esc hook cleanup pending")
                    try:
                        for handle in tuple(window_handles):
                            with self._lock:
                                if user32.DestroyWindow(handle):
                                    self._forget_owned_window(int(handle))
                                    window_handles.remove(handle)
                    except Exception:
                        self._runtime_error = ComputerUseIndicatorError("banner cleanup pending")
                    try:
                        self._release_render_resources(gdi32)
                    except Exception:
                        self._runtime_error = ComputerUseIndicatorError("overlay bitmap cleanup pending")
                    if hook_handle or window_handles or self._render_resources:
                        self._runtime_error = ComputerUseIndicatorError("visible control cleanup pending")
                        self._ready.set()
                        time.sleep(0.05)
            finally:
                if dpi_context:
                    user32.SetThreadDpiAwarenessContext(dpi_context)
                self._hook_callback = None
                self._ready.set()
                self._palette_ready.set()

    def _create_overlay_windows(self, bindings, instance, handles) -> None:
        """One click-through layered window per attached monitor.

        The existing authority owns a host session, not a selected-monitor lease.
        All attached monitor frames therefore denote session scope, never a claim
        that a particular app or every display is currently receiving input.
        """
        u = bindings["user32"]
        self._monitor_rects = self._enumerate_monitors(u)
        self._monitor_dpis = []
        for x,y,width,height in self._monitor_rects:
            handle = u.CreateWindowExW(self.WINDOW_EX_STYLE,"STATIC",BANNER_TEXT,
                self._WS_POPUP,x,y,width,height,None,None,instance,None)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)  # register before any fallible render operation
            with self._lock:
                self._owned_windows.add(int(handle))
            dpi = int(u.GetDpiForWindow(handle))
            if not dpi:
                raise ComputerUseIndicatorError("Cannot resolve control display DPI")
            self._monitor_dpis.append(dpi)
            self._upload_overlay(bindings,handle,x,y,render_overlay(width,height,dpi,visual_identity=self._visual_identity))

    @staticmethod
    def _enumerate_monitors(u):
        from ctypes import wintypes as w
        monitor_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
        monitors = []
        @monitor_proc
        def collect(handle, dc, rect, data):
            r = rect.contents
            monitors.append((r.left,r.top,r.right-r.left,r.bottom-r.top))
            return True
        u.EnumDisplayMonitors.argtypes = [w.HDC,ctypes.POINTER(w.RECT),monitor_proc,w.LPARAM]
        u.EnumDisplayMonitors.restype = w.BOOL
        if not u.EnumDisplayMonitors(None,None,collect,0) or not monitors:
            raise ComputerUseIndicatorError("Cannot enumerate the host control displays")
        return monitors

    def _release_render_resources(self, gdi32) -> None:
        for resource in tuple(self._render_resources):
            dc,bitmap = resource
            if dc and gdi32.DeleteDC(dc):
                resource[0] = None
            if not resource[0] and bitmap and gdi32.DeleteObject(bitmap):
                resource[1] = None
            if not any(resource):
                self._render_resources.remove(resource)
        if self._render_resources:
            raise ComputerUseIndicatorError("Overlay GDI cleanup pending")

    def _upload_overlay(self, bindings, handle, x, y, image) -> None:
        from ctypes import wintypes as w
        u,g = bindings["user32"],bindings["gdi32"]
        class BitmapInfo(ctypes.Structure):
            _fields_ = [("size",w.DWORD),("width",w.LONG),("height",w.LONG),
                ("planes",w.WORD),("bits",w.WORD),("compression",w.DWORD),
                ("image_size",w.DWORD),("xppm",w.LONG),("yppm",w.LONG),
                ("used",w.DWORD),("important",w.DWORD)]
        class Blend(ctypes.Structure):
            _fields_ = [("op",ctypes.c_ubyte),("flags",ctypes.c_ubyte),
                        ("alpha",ctypes.c_ubyte),("format",ctypes.c_ubyte)]
        g.CreateDIBSection.argtypes = [w.HDC,ctypes.POINTER(BitmapInfo),w.UINT,
                                      ctypes.POINTER(ctypes.c_void_p),w.HANDLE,w.DWORD]
        g.CreateDIBSection.restype = w.HANDLE
        u.UpdateLayeredWindow.argtypes = [w.HWND,w.HDC,ctypes.POINTER(w.POINT),
            ctypes.POINTER(w.SIZE),w.HDC,ctypes.POINTER(w.POINT),w.DWORD,
            ctypes.POINTER(Blend),w.DWORD]
        u.UpdateLayeredWindow.restype = w.BOOL
        dc = g.CreateCompatibleDC(None)
        if not dc: raise ctypes.WinError(ctypes.get_last_error())
        resource = [dc,None]
        self._render_resources.append(resource)
        bitmap = old = None
        try:
            width,height = image.size
            info = BitmapInfo(ctypes.sizeof(BitmapInfo),width,-height,1,32,0,0,0,0,0,0)
            bits = ctypes.c_void_p()
            bitmap = g.CreateDIBSection(dc,ctypes.byref(info),0,ctypes.byref(bits),None,0)
            resource[1] = bitmap
            if not bitmap or not bits.value: raise ctypes.WinError(ctypes.get_last_error())
            pixels = image.convert("RGBa").tobytes("raw","BGRa")
            ctypes.memmove(bits,pixels,len(pixels))
            old = g.SelectObject(dc,bitmap)
            if not old or old == ctypes.c_void_p(-1).value:
                old = None
                raise ctypes.WinError(ctypes.get_last_error())
            destination,origin,size,blend = w.POINT(x,y),w.POINT(0,0),w.SIZE(width,height),Blend(0,0,255,1)
            if not u.UpdateLayeredWindow(handle,None,ctypes.byref(destination),ctypes.byref(size),
                    dc,ctypes.byref(origin),0,ctypes.byref(blend),2):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if old: g.SelectObject(dc,old)
            # Deleting the DC unselects the bitmap; failed handles are retained
            # for bounded stop + retry on this installing thread.
            self._release_render_resources(g)

    @classmethod
    def _is_physical_escape_keydown(
        cls,
        *,
        message: int,
        vk_code: int,
        flags: int,
    ) -> bool:
        return (
            vk_code == cls.VK_ESCAPE
            and message in (cls.WM_KEYDOWN, cls.WM_SYSKEYDOWN)
            and not flags & cls.LLKHF_INJECTED
        )

    @staticmethod
    def _load_bindings() -> dict[str, Any]:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class KeyboardData(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        integer = ctypes.c_int
        size = ctypes.c_size_t
        signed_size = ctypes.c_ssize_t
        hook_proc_type = ctypes.WINFUNCTYPE(signed_size, integer, size, signed_size)
        message_pointer = ctypes.POINTER(wintypes.MSG)
        window_args = (
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            *((integer,) * 4), wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE,
            wintypes.LPVOID,
        )
        signatures = (
            (kernel32, "GetCurrentThreadId", wintypes.DWORD, ()),
            (kernel32, "GetModuleHandleW", wintypes.HMODULE, (wintypes.LPCWSTR,)),
            (user32, "CreateWindowExW", wintypes.HWND, window_args),
            (user32, "SetWindowsHookExW", wintypes.HHOOK,
             (integer, hook_proc_type, wintypes.HINSTANCE, wintypes.DWORD)),
            (user32, "CallNextHookEx", signed_size,
             (wintypes.HHOOK, integer, size, signed_size)),
            (user32, "UnhookWindowsHookEx", wintypes.BOOL, (wintypes.HHOOK,)),
            (user32, "SetWindowPos", wintypes.BOOL,
             (wintypes.HWND, wintypes.HWND, *((integer,) * 4), wintypes.UINT)),
            (user32, "ShowWindow", wintypes.BOOL, (wintypes.HWND, integer)),
            (user32, "DestroyWindow", wintypes.BOOL, (wintypes.HWND,)),
            (user32, "SendMessageW", signed_size,
             (wintypes.HWND, wintypes.UINT, size, signed_size)),
            (user32, "PeekMessageW", wintypes.BOOL,
             (message_pointer, wintypes.HWND, *((wintypes.UINT,) * 3))),
            (user32, "GetMessageW", integer,
             (message_pointer, wintypes.HWND, wintypes.UINT, wintypes.UINT)),
            (user32, "TranslateMessage", wintypes.BOOL, (message_pointer,)),
            (user32, "DispatchMessageW", signed_size, (message_pointer,)),
            (user32, "SetThreadDpiAwarenessContext", wintypes.HANDLE, (wintypes.HANDLE,)),
            (user32, "SetTimer", size, (wintypes.HWND,size,wintypes.UINT,wintypes.LPVOID)),
            (user32, "GetDpiForWindow", wintypes.UINT, (wintypes.HWND,)),
            (gdi32, "CreateCompatibleDC", wintypes.HDC, (wintypes.HDC,)),
            (gdi32, "DeleteDC", wintypes.BOOL, (wintypes.HDC,)),
            (gdi32, "SelectObject", wintypes.HANDLE, (wintypes.HDC,wintypes.HANDLE)),
            (user32, "GetSystemMetrics", integer, (integer,)),
            (gdi32, "CreateFontW", wintypes.HANDLE,
             (*((integer,) * 5), *((wintypes.DWORD,) * 8), wintypes.LPCWSTR)),
            (gdi32, "DeleteObject", wintypes.BOOL, (wintypes.HANDLE,)),
        )
        for library, name, result_type, argument_types in signatures:
            function = getattr(library, name)
            function.argtypes = list(argument_types)
            function.restype = result_type

        return {
            "gdi32": gdi32,
            "hook_proc_type": hook_proc_type,
            "keyboard_type": KeyboardData,
            "kernel32": kernel32,
            "msg_type": wintypes.MSG,
            "user32": user32,
        }

__all__ = ["BANNER_CANCEL_HINT", "BANNER_TEXT", "BANNER_TITLE", "CallbackScheduler",
    "ComputerUseIndicatorBackend", "ComputerUseIndicatorError", "Win32IndicatorBackend",
    "WindowsComputerUseIndicator",
]
