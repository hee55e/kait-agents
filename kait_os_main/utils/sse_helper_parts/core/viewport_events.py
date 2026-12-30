"""
Viewport-related SSE event builders.
"""

from datetime import UTC, datetime
from typing import Any

from kait_os_main.utils.sse_event_types import SSEEventType


class SSEViewportEventsMixin:
    """Viewport SSE event helpers."""

    @classmethod
    def viewport_session_created(
        cls, session_id: str, slot_type: str, config: dict[str, Any] | None = None, stream_url: str | None = None
    ) -> str:
        """Create viewport session created event."""
        event_data = {"session_id": session_id, "slot_type": slot_type, "timestamp": datetime.now(UTC).isoformat()}
        if config:
            event_data["config"] = config
        if stream_url:
            event_data["stream_url"] = stream_url
        return cls.create_event(SSEEventType.VIEWPORT_SESSION_CREATED, event_data)

    @classmethod
    def viewport_session_closed(cls, session_id: str, slot_type: str, reason: str | None = None) -> str:
        """Create viewport session closed event."""
        event_data = {"session_id": session_id, "slot_type": slot_type, "timestamp": datetime.now(UTC).isoformat()}
        if reason:
            event_data["reason"] = reason
        return cls.create_event(SSEEventType.VIEWPORT_SESSION_CLOSED, event_data)

    @classmethod
    def viewport_state_update(cls, session_id: str, slot_type: str, state: dict[str, Any]) -> str:
        """Create viewport state update event."""
        return cls.create_event(
            SSEEventType.VIEWPORT_STATE_UPDATE,
            {
                "session_id": session_id,
                "slot_type": slot_type,
                "state": state,
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    @classmethod
    def viewport_action_result(cls, session_id: str, action: str, result: dict[str, Any]) -> str:
        """Create viewport action result event."""
        return cls.create_event(
            SSEEventType.VIEWPORT_ACTION_RESULT,
            {"session_id": session_id, "action": action, "result": result, "timestamp": datetime.now(UTC).isoformat()},
        )

    @classmethod
    def viewport_error(cls, session_id: str, message: str, details: dict[str, Any] | None = None) -> str:
        """Create viewport error event."""
        event_data = {"session_id": session_id, "message": message, "timestamp": datetime.now(UTC).isoformat()}
        if details:
            event_data.update(details)
        return cls.create_event(SSEEventType.VIEWPORT_ERROR, event_data)
