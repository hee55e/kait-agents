from __future__ import annotations

from typing import Any

from kait_os_main.utils.event_payloads import build_error_event


class RealtimeConnectionMixin:
    _connected: bool

    @property
    def is_connected(self) -> bool:
        return bool(getattr(self, "_connected", False))

    @staticmethod
    def error(message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
        return build_error_event(message, details)
