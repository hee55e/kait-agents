"""Platform vocabulary shared by Device Mesh and Computer Use.

A dependency-free enum: ``schemas.device_mesh`` uses it in its pydantic models
and ``contracts.computer_use`` validates computer bindings against it. Keep
this module free of pydantic, services and every other KAIT import.
"""

from __future__ import annotations

from enum import Enum


class DevicePlatform(str, Enum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"
    ANDROID = "android"
    IOS = "ios"
    WEAROS = "wearos"
    TVOS = "tvos"
    WEBOS = "webos"
    CUSTOM = "custom"


__all__ = ["DevicePlatform"]
