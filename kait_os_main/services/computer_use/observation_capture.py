"""Read-only exact-HWND capture and existing managed-image storage integration."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import logging
import sys
import threading
from pathlib import Path

from .runtime_adapters import ComputerUseRuntimeError, NormalizedRuntimeResult, RuntimeContentBlock
from .session_state import ComputerUseSession, CoordinateFrame, WindowBinding, assert_live_windows_process_instance
from .windows_desktop_guard import assert_default_input_desktop

logger = logging.getLogger(__name__)

# If PrintWindow blocks in an unresponsive app, the async caller can time out,
# but Python cannot terminate that native call. Keep at most one capture alive.
_CAPTURE_LOCK = threading.Lock()


def measure_owned_foreground(window: WindowBinding, *, previous_owner: int | None = None) -> tuple[int | None, int | None]:
    """Read native owner/foreground facts only, never activate or capture.

    Return (current owner, related foreground HWND). A newly foreground direct
    owned dialog is eligible; a destroyed dialog may return to the same owner
    measured before input. Same PID or a driver `active` flag alone is not proof.
    """
    if sys.platform != "win32":
        return None, None
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    assert_live_windows_process_instance(window.pid, window.process_instance_id)
    assert_default_input_desktop(platform_name=sys.platform)
    def same_process(hwnd):
        pid = wintypes.DWORD()
        return bool(hwnd and user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value == window.pid)
    exists = bool(user32.IsWindow(window.window_id))
    owner = int(user32.GetWindow(window.window_id, 4) or 0) if exists else 0
    owner = owner if same_process(owner) else None
    foreground = int(user32.GetForegroundWindow() or 0)
    related = None
    if foreground != window.window_id and same_process(foreground):
        if exists and int(user32.GetWindow(foreground, 4) or 0) == window.window_id:
            related = foreground
        elif (previous_owner and foreground == previous_owner
              and (not exists or (owner == previous_owner and not user32.IsWindowVisible(window.window_id)))):
            # Common file dialogs can hide their HWND instead of destroying it.
            # Require its measured native owner, never a same-PID sibling.
            related = foreground
    # A racing foreground change never supplies capture authority.
    if related and int(user32.GetForegroundWindow() or 0) != related:
        related = None
    return owner, related


def related_window_visible(window: WindowBinding, related: int, *, previous_owner: int | None = None) -> bool:
    """Read visibility only while the exact native foreground relation survives."""
    _, current = measure_owned_foreground(window, previous_owner=previous_owner)
    if current != related:
        raise ComputerUseRuntimeError("Related foreground changed during reconciliation")
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    visible = bool(user32.IsWindowVisible(related))
    # A foreground/owner/process/desktop change during the visibility read is
    # not evidence that this HWND is ready, and must never broaden authority.
    _, current = measure_owned_foreground(window, previous_owner=previous_owner)
    if current != related:
        raise ComputerUseRuntimeError("Related foreground changed during reconciliation")
    return visible


class CaptureFrameAmbiguous(ComputerUseRuntimeError):
    """Discard these pixels; a new exact-HWND native capture is required."""


class ObservationGeometryUnsettled(ComputerUseRuntimeError):
    """Read-only capture rejected transient geometry, never identity/security."""

    def __init__(self, message: str, cause: str) -> None:
        super().__init__(message)
        self.cause = cause


class WindowMinimized(ComputerUseRuntimeError):
    """The exact target is iconic, so it has no capture geometry at all.

    This is a repairable target state, not a backend failure: the window must be
    restored before any observation or coordinate input can be prepared. It
    carries its own cause so the outermost handler can say so instead of
    reporting a dead session.
    """

    cause = "window_minimized"


def _window_geometry(window: WindowBinding) -> tuple[ctypes.WinDLL, tuple[int, int, int, int], tuple[int, int, int, int], str]:
    """No input, focus, desktop capture, or UIA. Physical pixels on this thread."""
    if sys.platform != "win32":
        raise ComputerUseRuntimeError("Native window capture requires Windows")
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    if user32.IsIconic(window.window_id):
        raise WindowMinimized("Minimized window cannot provide a reliable screenshot")
    pid = wintypes.DWORD()
    if not user32.GetWindowThreadProcessId(window.window_id, ctypes.byref(pid)) or pid.value != window.pid:
        raise ComputerUseRuntimeError("Capture HWND no longer belongs to the authorized PID")
    assert_live_windows_process_instance(window.pid, window.process_instance_id)
    assert_default_input_desktop(platform_name=sys.platform)
    rect = wintypes.RECT()
    if not user32.GetWindowRect(window.window_id, ctypes.byref(rect)):
        raise ComputerUseRuntimeError("Capture GetWindowRect failed")
    full = (rect.left, rect.top, rect.right, rect.bottom)
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    extended = wintypes.RECT()
    if dwm.DwmGetWindowAttribute(window.window_id, 9, ctypes.byref(extended), ctypes.sizeof(extended)) == 0:
        # PrintWindow's crop only. WGC returns the uninset DWM frame; the
        # Cua result must be resolved separately, not assumed to use this crop.
        crop = (extended.left + 1, extended.top + 1, extended.right - 1, extended.bottom - 1)
        source = "dwm_extended_frame_bounds_inset_1px"
    else:
        crop = full
        source = "get_window_rect"
    if not (full[0] <= crop[0] < crop[2] <= full[2] and full[1] <= crop[1] < crop[3] <= full[3]):
        raise ObservationGeometryUnsettled("Capture frame is outside the exact window rectangle", "capture_frame_outside_window")
    return user32, full, crop, source


def _physical_thread():
    """Restore thread DPI context; never mutate process DPI or host input state."""
    from contextlib import contextmanager

    @contextmanager
    def scoped():
        if sys.platform != "win32":
            raise ComputerUseRuntimeError("Native window capture requires Windows")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not previous:
            raise ComputerUseRuntimeError("Physical screenshot DPI context unavailable")
        try:
            yield
        finally:
            user32.SetThreadDpiAwarenessContext(previous)
    return scoped()


def _frame(window: WindowBinding, full: tuple[int, ...], crop: tuple[int, ...], source: str) -> CoordinateFrame:
    return {
        "origin_x": crop[0], "origin_y": crop[1],
        "width": crop[2] - crop[0], "height": crop[3] - crop[1],
        "scale_x": 1.0, "scale_y": 1.0, "unit": "physical_screen_px",
        "bounds_source": source, "window_ref": window.window_ref,
        "pid": window.pid, "window_id": window.window_id,
        "process_instance_id": window.process_instance_id,
        "window_instance_id": window.window_instance_id,
        "window_bounds": dict(window.bounds),
        "capture_rect": list(full),
        "crop": [crop[0] - full[0], crop[1] - full[1], crop[2] - full[0], crop[3] - full[1]],
    }


def measure_window_frame(window: WindowBinding) -> CoordinateFrame:
    with _physical_thread():
        _user32, full, crop, source = _window_geometry(window)
        return _frame(window, full, crop, source)


def _cua_resized_dimensions(width: int, height: int, limit: int) -> tuple[int, int]:
    """Pinned image_utils.rs + image 0.25.10 resize_dimensions (positive round)."""
    if limit == 0 or max(width, height) <= limit:
        return width, height
    from math import floor
    ratio = limit / max(width, height)
    new_width, new_height = floor(width * ratio + 0.5), floor(height * ratio + 0.5)
    ratio = min(new_width / width, new_height / height)
    return max(1, floor(width * ratio + 0.5)), max(1, floor(height * ratio + 0.5))


def resolve_cua_capture_frame(measured: CoordinateFrame, result: NormalizedRuntimeResult) -> CoordinateFrame:
    """Geometry attribution, NOT a claim that the driver reported its backend.

    Pinned 41ae29b capture.rs returns uninset WGC, inset PrintWindow, or
    FULL WindowRect screen-region pixels, then drops the occlusion flag.
    tools/impl_.rs returns only resized dimensions. Test all three measured
    candidates with the same-process resize ceiling; no exact-first preference,
    app-name heuristic, proportional tolerance, or screen-region admission.
    """
    limit = result.structured_content.get("capture_max_image_dimension")
    width = result.structured_content.get("screenshot_width")
    height = result.structured_content.get("screenshot_height")
    if (isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 0xFFFFFFFF
            or any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in (width, height))):
        raise ComputerUseRuntimeError("Capture dimensions or same-process resize ceiling are unavailable")
    if measured.get("bounds_source") != "dwm_extended_frame_bounds_inset_1px":
        raise ComputerUseRuntimeError("Capture frame has no measured DWM provenance; full-window capture is not admitted")
    full = measured["capture_rect"]
    inset = (measured["origin_x"], measured["origin_y"],
             measured["origin_x"] + measured["width"], measured["origin_y"] + measured["height"])
    dwm = (inset[0] - 1, inset[1] - 1, inset[2] + 1, inset[3] + 1)
    candidates = [("dwm_extended_frame_bounds_inset_1px", inset),
                  ("dwm_extended_frame_bounds", dwm), ("screen_region_untrusted", full)]
    matches = []
    for source, rect in candidates:
        if not (full[0] <= rect[0] < rect[2] <= full[2] and full[1] <= rect[1] < rect[3] <= full[3]):
            raise ComputerUseRuntimeError("Measured capture candidate is outside the exact window")
        if _cua_resized_dimensions(rect[2] - rect[0], rect[3] - rect[1], limit) == (width, height):
            matches.append((source, rect))
    if len(matches) > 1:
        raise CaptureFrameAmbiguous("Screenshot capture frame is unknown, ambiguous, or potentially screen-region pixels")
    if not matches or matches[0][0] == "screen_region_untrusted":
        raise ComputerUseRuntimeError("Screenshot capture frame is unknown, ambiguous, or potentially screen-region pixels")
    source, rect = matches[0]
    physical_width, physical_height = rect[2] - rect[0], rect[3] - rect[1]
    return {**measured, "bounds_source": source, "origin_x": rect[0], "origin_y": rect[1],
            "crop": [rect[0] - full[0], rect[1] - full[1], rect[2] - full[0], rect[3] - full[1]],
            "width": width, "height": height,
            "scale_x": physical_width / width, "scale_y": physical_height / height,
            "physical_width": physical_width, "physical_height": physical_height}


def capture_authorized_window(window: WindowBinding, *, accessibility_status: str) -> NormalizedRuntimeResult:
    """At most one outstanding read-only native capture, including timed-out calls."""
    if not _CAPTURE_LOCK.acquire(blocking=False):
        raise ComputerUseRuntimeError("A previous native window capture is still pending")
    try:
        return _capture_authorized_window(window, accessibility_status=accessibility_status)
    finally:
        _CAPTURE_LOCK.release()


def _capture_authorized_window(window: WindowBinding, *, accessibility_status: str) -> NormalizedRuntimeResult:
    """PrintWindow only: a UIA failure is not permission for desktop capture."""
    from ctypes import wintypes
    from PIL import Image

    with _physical_thread():
        user32, full, crop, source = _window_geometry(window)
        width, height = full[2] - full[0], full[3] - full[1]
        if width <= 0 or height <= 0 or width > 16384 or height > 16384 or width * height > 100_000_000:
            raise ComputerUseRuntimeError("Capture dimensions exceed the bounded image limit")
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        for name, args, result in [
            ("CreateCompatibleDC", [wintypes.HDC], wintypes.HDC),
            ("CreateCompatibleBitmap", [wintypes.HDC, ctypes.c_int, ctypes.c_int], wintypes.HANDLE),
            ("SelectObject", [wintypes.HDC, wintypes.HANDLE], wintypes.HANDLE),
            ("DeleteObject", [wintypes.HANDLE], wintypes.BOOL),
            ("DeleteDC", [wintypes.HDC], wintypes.BOOL),
            ("GetDIBits", [wintypes.HDC, wintypes.HANDLE, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT], ctypes.c_int),
        ]:
            fn = getattr(gdi, name); fn.argtypes = args; fn.restype = result
        user32.GetWindowDC.argtypes = [wintypes.HWND]; user32.GetWindowDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]; user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]; user32.PrintWindow.restype = wintypes.BOOL
        dc = user32.GetWindowDC(window.window_id)
        memory = bitmap = old = None
        try:
            if not dc:
                raise ComputerUseRuntimeError("Capture window DC unavailable")
            memory = gdi.CreateCompatibleDC(dc)
            bitmap = gdi.CreateCompatibleBitmap(dc, width, height)
            if not memory or not bitmap:
                raise ComputerUseRuntimeError("Capture bitmap allocation failed")
            old = gdi.SelectObject(memory, bitmap)
            if not old or old == ctypes.c_void_p(-1).value:
                raise ComputerUseRuntimeError("Capture bitmap selection failed")
            if not user32.PrintWindow(window.window_id, memory, 2):
                raise ComputerUseRuntimeError("PrintWindow failed for the authorized window")
            gdi.SelectObject(memory, old); old = None
            # BITMAPINFOHEADER, top-down 32-bit BI_RGB; no desktop BitBlt fallback.
            import struct
            header = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0))
            pixels = ctypes.create_string_buffer(width * height * 4)
            if gdi.GetDIBits(dc, bitmap, 0, height, pixels, header, 0) != height:
                raise ComputerUseRuntimeError("Capture bitmap read failed")
            image = Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
            frame = _frame(window, full, crop, source)
            image = image.crop(tuple(frame["crop"]))
            output = io.BytesIO(); image.save(output, format="PNG")
            # Revalidate identity AND geometry around capture; reject moved/reused HWNDs.
            _u, after_full, after_crop, _s = _window_geometry(window)
            if after_full != full or after_crop != crop:
                raise ObservationGeometryUnsettled("Capture window moved during observation", "capture_geometry_changed")
        finally:
            if old and memory: gdi.SelectObject(memory, old)
            if bitmap: gdi.DeleteObject(bitmap)
            if memory: gdi.DeleteDC(memory)
            if dc: user32.ReleaseDC(window.window_id, dc)
    return NormalizedRuntimeResult(
        tool_name="get_window_state", is_error=False,
        content=(RuntimeContentBlock(kind="image", data=base64.b64encode(output.getvalue()).decode("ascii"), mime_type="image/png"),),
        structured_content={
            "pid": window.pid, "window_id": window.window_id,
            "screenshot_width": image.width, "screenshot_height": image.height,
            "screenshot_mime_type": "image/png", "coordinate_frame": frame,
            "elements": [], "element_count": 0, "tree_markdown": "",
            "accessibility_status": accessibility_status, "capture_method": "print_window",
        },
    )


async def store_observation_image(session: ComputerUseSession, data: str, *, title: str) -> dict[str, str]:
    """Use image-manager registration + storage metadata, not fabricated file refs."""
    from kait_os_main.core.storage.providers.local.provider import LocalStorage
    from kait_os_main.modules.image_manager.services.storage import StorageService
    from kait_os_main.services.assets.contracts import canonical_url_to_asset_uri
    from kait_os_main.services.system.storage_factory import get_storage_router

    storage = get_storage_router().get_storage("assets")
    # An as_local_file remote temporary path cannot be handed out after its lease.
    if not isinstance(storage, LocalStorage):
        raise ComputerUseRuntimeError("Desktop observation requires persistent local managed image storage")
    service = StorageService(storage=storage)
    saved = await service.save_base64_image(
        b64_data=data, source="computer_use", title=title, mime_type="image/png",
        user_id=session.user_id, session_id=session.kait_session_id,
        asset_role="internal_cache", visibility="session_scoped",
        # internal_cache assets are hidden from the gallery and viewed only as the
        # observation frame itself, so the eager 512px derivative prebuild is dead
        # work on every capture (~98ms measured against the live 3.6MB metadata
        # store). The derivative is still built lazily on first request.
        prepare_thumbnail=False,
    )
    if not saved.get("success") or not saved.get("url") or not saved.get("image_id"):
        raise ComputerUseRuntimeError("Managed observation image registration failed")
    image_id = saved["image_id"]
    # One entry, not the whole metadata document: load_metadata() deep-clones
    # every asset (~24ms on the live 2.9MB store) to read a single storage_key.
    entry = await service.get_metadata_entry(image_id)
    key = (entry or {}).get("storage_key")
    if not key:
        raise ComputerUseRuntimeError("Registered observation has no managed storage key")
    async with storage.as_local_file(key) as path:
        path = Path(path).resolve(strict=True)
        if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(base64.b64decode(data, validate=True)).digest():
            raise ComputerUseRuntimeError("Managed observation image differs from captured pixels")
        capture_path = str(path)
    asset_ref = canonical_url_to_asset_uri(saved["url"])
    if not asset_ref:
        raise ComputerUseRuntimeError("Registered observation has no canonical asset reference")
    # Declared session_scoped: the creating session owns the lifetime. Track the id
    # here so cleanup can reclaim it; without this the files accumulate forever.
    session.observation_asset_ids.add(image_id)
    return {"asset_ref": asset_ref, "capture_path": capture_path, "url": saved["url"],
            "mime_type": "image/png", "image_id": image_id}


async def reclaim_observation_assets(session: ComputerUseSession) -> bool:
    """Delete the session_scoped observation images this session registered.

    Persisted history never keeps the asset URL: the stored part holds a
    ``[data-url omitted (N chars)]`` placeholder, so replay does not re-read these
    files. They are declared ``internal_cache``/``session_scoped``, so the creating
    session owns their lifetime; nothing else reclaimed them and they accumulated
    ~494MB of dead pixels across 68 sessions.

    Best-effort: a failed delete is logged and does not fail session teardown.
    """
    image_ids = tuple(session.observation_asset_ids)
    if not image_ids:
        return True
    from kait_os_main.core.storage.providers.local.provider import LocalStorage
    from kait_os_main.modules.image_manager.services.storage import StorageService
    from kait_os_main.services.system.storage_factory import get_storage_router

    try:
        storage = get_storage_router().get_storage("assets")
        if not isinstance(storage, LocalStorage):
            return False
        service = StorageService(storage=storage)
    except Exception:
        logger.warning("Observation asset reclaim could not resolve storage", exc_info=True)
        return False

    reclaimed = 0
    try:
        # One metadata read, one prune write. Calling delete_asset per id reloads and
        # rewrites the whole 2MB metadata file each time (measured: 326-asset session
        # would spend ~20s in teardown), so batch the file deletes and the prune.
        metadata = await service.load_metadata()
        for image_id in image_ids:
            entry = metadata.get(image_id)
            if not isinstance(entry, dict):
                continue
            key = service._metadata_store.ensure_storage_key(entry)
            if not key:
                continue
            try:
                if await storage.exists(key):
                    await storage.delete(key)
                await service._delete_derivative_files(image_id)
                reclaimed += 1
            except Exception:
                logger.debug("Observation asset %s file delete failed", image_id, exc_info=True)
        await service._prune_metadata_entries(set(image_ids))
    except Exception:
        logger.warning("Observation asset reclaim storage pass failed", exc_info=True)
        return False
    session.observation_asset_ids.clear()
    if reclaimed != len(image_ids):
        logger.warning(
            "Observation asset reclaim incomplete: reclaimed=%d of %d",
            reclaimed, len(image_ids),
        )
    return True
