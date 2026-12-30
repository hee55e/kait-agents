"""Small trusted Win32 checks that Cua's window-only scope does not provide."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes


class WindowsDesktopGuardError(RuntimeError):
    """The current interactive desktop could not be proven safe."""


def assert_default_input_desktop(*, platform_name: str = sys.platform) -> None:
    """Fail closed on locked, secure, service, or otherwise unknown desktops."""

    if platform_name != "win32":
        raise WindowsDesktopGuardError("Windows Computer Use requires a Windows host")

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    open_input_desktop = user32.OpenInputDesktop
    open_input_desktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_input_desktop.restype = wintypes.HANDLE
    get_user_object_information = user32.GetUserObjectInformationW
    get_user_object_information.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    get_user_object_information.restype = wintypes.BOOL
    close_desktop = user32.CloseDesktop
    close_desktop.argtypes = (wintypes.HANDLE,)
    close_desktop.restype = wintypes.BOOL

    # DESKTOP_READOBJECTS is sufficient to query the desktop name.
    desktop = open_input_desktop(0, False, 0x0001)
    if not desktop:
        raise WindowsDesktopGuardError("The interactive input desktop is unavailable")
    try:
        needed = wintypes.DWORD()
        get_user_object_information(desktop, 2, None, 0, ctypes.byref(needed))
        if needed.value <= 2 or needed.value > 1024:
            raise WindowsDesktopGuardError("The input desktop identity is unavailable")
        buffer = ctypes.create_unicode_buffer(needed.value // ctypes.sizeof(ctypes.c_wchar))
        if not get_user_object_information(
            desktop,
            2,
            buffer,
            needed.value,
            ctypes.byref(needed),
        ):
            raise WindowsDesktopGuardError("The input desktop identity could not be read")
        if buffer.value.casefold() != "default":
            raise WindowsDesktopGuardError("A locked or secure Windows desktop is active")
    finally:
        close_desktop(desktop)


__all__ = ["WindowsDesktopGuardError", "assert_default_input_desktop"]
