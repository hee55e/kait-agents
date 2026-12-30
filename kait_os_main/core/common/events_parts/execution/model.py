from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kait_os_main.core.common.events_parts.contracts.types import EventType
from kait_os_main.core.common.events_parts.core.envelope import normalize_event_envelope
from kait_os_main.utils.json_utils import safe_json_dumps


class ExecutionEvent(BaseModel):
    """Standard execution event model."""

    event_type: EventType | str = Field(..., description="Event Type")
    data: dict[str, Any] = Field(default_factory=dict, description="Event Payload")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Timestamp")
    step: int | None = Field(None, description="Pipeline Step")
    node_id: str | None = Field(None, description="Node ID")
    processor_name: str | None = Field(None, description="Processor Name")
    execution_id: str | None = Field(None, description="Execution ID")
    turn_id: str | None = Field(None, description="Turn ID")
    sequence: int | None = Field(None, description="Global Sequence Counter")

    model_config = ConfigDict(use_enum_values=True)

    def _build_payload(self) -> dict[str, Any]:
        """Merge context metadata into nested payload (canonical shape)."""
        payload = dict(self.data)
        if self.step is not None and "step" not in payload:
            payload["step"] = self.step
        if self.node_id is not None and "node_id" not in payload:
            payload["node_id"] = self.node_id
        if self.processor_name is not None and "processor_name" not in payload:
            payload["processor_name"] = self.processor_name
        if self.execution_id and "execution_id" not in payload:
            payload["execution_id"] = self.execution_id
        if self.turn_id and "turn_id" not in payload:
            payload["turn_id"] = self.turn_id
        if self.sequence is not None and "sequence" not in payload:
            payload["sequence"] = self.sequence
        return payload

    def to_sse(self) -> str:
        """Convert to SSE format string using SSEHelper."""
        from kait_os_main.utils.sse_helper import SSEHelper

        event_name = self.event_type.value if isinstance(self.event_type, EventType) else self.event_type
        return SSEHelper.create_event(event_name, self._build_payload())

    def to_redis(self) -> str:
        """Convert to Redis Pub/Sub format."""
        return safe_json_dumps(self.to_dict(), ensure_ascii=False)

    def to_dict(self) -> dict[str, Any]:
        """Convert to canonical event envelope dictionary."""
        event_name = self.event_type.value if isinstance(self.event_type, EventType) else self.event_type
        return normalize_event_envelope(
            {
                "event": event_name,
                "data": self._build_payload(),
                "timestamp": self.timestamp.isoformat(),
            }
        ) or {"event": str(event_name), "data": self._build_payload(), "timestamp": self.timestamp.isoformat()}

    @classmethod
    def from_sse_string(cls, sse_string: str) -> "ExecutionEvent":
        """Create ExecutionEvent from deprecated JSON string payload."""
        try:
            parsed = json.loads(sse_string)
            normalized = normalize_event_envelope(parsed if isinstance(parsed, dict) else None) or {}
            event_type = normalized.get("event", "info")
            data = normalized.get("data", {})
            return cls(
                event_type=event_type,
                data=data,
                step=data.get("step"),
                node_id=data.get("node_id"),
                processor_name=data.get("processor_name"),
                execution_id=data.get("execution_id"),
                turn_id=data.get("turn_id"),
                sequence=data.get("sequence"),
            )
        except (json.JSONDecodeError, KeyError):
            return cls(
                event_type=EventType.ERROR,
                data={"message": "Failed to parse SSE string", "raw": sse_string},
            )


__all__ = ["ExecutionEvent"]
