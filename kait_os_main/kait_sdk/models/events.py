"""
KAIT SDK Event Models - SSE (Server-Sent Events) streaming events
"""

from typing import Any

from pydantic import BaseModel

from .enums import SSEEventType


class SSEEvent(BaseModel):
    """SSE 이벤트"""

    event: str  # SSEEventType as string
    data: dict[str, Any]

    @property
    def event_type(self) -> SSEEventType | None:
        """이벤트 타입 열거형으로 변환"""
        try:
            return SSEEventType(self.event)
        except ValueError:
            return None
