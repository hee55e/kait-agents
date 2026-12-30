"""
SSE event types compatibility layer.

Single Source of Truth:
- kait_os_main.core.common.events.EventType
"""

from kait_os_main.core.common.events import EventType

SSEEventType = EventType

__all__ = ["SSEEventType"]
