"""Execution error helpers for graph runtime."""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Any

from ..events import ExecutionEvent
from ..events import event as evt


@dataclass(frozen=True)
class NodeErrorInfo:
    """Typed node error payload used across executor paths."""

    node_id: str
    step: int
    error_type: str
    message: str
    traceback: str

    @classmethod
    def from_exception(cls, node_id: str, step: int, exc: Exception) -> NodeErrorInfo:
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        return cls(
            node_id=node_id,
            step=step,
            error_type=type(exc).__name__,
            message=str(exc),
            traceback=trace,
        )

    @classmethod
    def from_message(
        cls,
        node_id: str,
        step: int,
        message: str,
        *,
        error_type: str = "ConfigurationError",
        traceback_text: str = "",
    ) -> NodeErrorInfo:
        return cls(
            node_id=node_id,
            step=step,
            error_type=error_type,
            message=message,
            traceback=traceback_text,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.error_type,
            "message": self.message,
            "traceback": self.traceback,
            "node_id": self.node_id,
            "step": self.step,
        }


def build_node_error_event(
    info: NodeErrorInfo,
    *,
    processor_name: str | None = None,
    handled_by: str | None = None,
) -> ExecutionEvent:
    """Convert NodeErrorInfo to a standard NODE_ERROR event."""

    return evt.node_error(
        node_id=info.node_id,
        error=info.message,
        processor_name=processor_name,
        handled_by=handled_by,
        error_type=info.error_type,
        traceback=info.traceback or None,
    )
