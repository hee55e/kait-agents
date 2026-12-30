"""
Terminal-related SSE event builders.
"""

from datetime import UTC, datetime
from typing import Any

from kait_os_main.utils.sse_event_types import SSEEventType


class SSETerminalEventsMixin:
    """Terminal streaming SSE event helpers."""

    @classmethod
    def terminal_output(
        cls, terminal_id: str, data: str, offset: int, is_stderr: bool = False, ansi_mode: str = "interpreted"
    ) -> str:
        """Create terminal output event."""
        return cls.create_event(
            SSEEventType.TERMINAL_OUTPUT,
            {
                "terminal_id": terminal_id,
                "data": data,
                "offset": offset,
                "is_stderr": is_stderr,
                "ansi_mode": ansi_mode,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    @classmethod
    def terminal_error(cls, terminal_id: str, message: str, details: dict[str, Any] | None = None) -> str:
        """Create terminal error event."""
        event_data = {"terminal_id": terminal_id, "message": message, "timestamp": datetime.now(UTC).isoformat()}
        if details:
            event_data.update(details)
        return cls.create_event(SSEEventType.TERMINAL_ERROR, event_data)

    @classmethod
    def terminal_exit(cls, terminal_id: str, exit_code: int, status: str, signal: int | None = None) -> str:
        """Create terminal exit event."""
        event_data = {
            "terminal_id": terminal_id,
            "exit_code": exit_code,
            "status": status,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if signal is not None:
            event_data["signal"] = signal
        return cls.create_event(SSEEventType.TERMINAL_EXIT, event_data)

    @classmethod
    def terminal_reconnect(cls, terminal_id: str, data: str, offset: int, ansi_mode: str = "interpreted") -> str:
        """Create terminal reconnect event (replay missed data)."""
        return cls.create_event(
            SSEEventType.TERMINAL_RECONNECT,
            {
                "terminal_id": terminal_id,
                "data": data,
                "offset": offset,
                "ansi_mode": ansi_mode,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    @classmethod
    def terminal_keepalive(cls, terminal_id: str) -> str:
        """Create terminal keepalive event."""
        return cls.create_event(
            SSEEventType.TERMINAL_KEEPALIVE, {"terminal_id": terminal_id, "timestamp": datetime.now(UTC).isoformat()}
        )
