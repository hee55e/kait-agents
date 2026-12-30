from __future__ import annotations

from kait_os_main.core.common.events_parts.contracts.types import EventType
from kait_os_main.core.common.events_parts.execution.model import ExecutionEvent


class EventAdapter:
    """Transforms ExecutionEvent into transport-specific shapes."""

    @staticmethod
    def to_sse(evt: ExecutionEvent) -> str:
        return evt.to_sse()

    @staticmethod
    def to_redis(evt: ExecutionEvent) -> str:
        return evt.to_redis()

    @staticmethod
    def to_dict(evt: ExecutionEvent) -> dict:
        return evt.to_dict()

    @staticmethod
    def is_terminal_event(evt: ExecutionEvent) -> bool:
        terminal_types = {
            EventType.PIPELINE_END,
            EventType.PIPELINE_INTERRUPTED,
            EventType.ERROR,
            EventType.EXECUTION_COMPLETE,
            EventType.EXECUTION_ERROR,
            EventType.EXECUTION_TIMEOUT,
            EventType.INTERRUPT_REQUESTED,
            EventType.EXECUTION_REJECTED,
        }
        event_type = evt.event_type
        if isinstance(event_type, str):
            return event_type in {t.value for t in terminal_types}
        return event_type in terminal_types

    @staticmethod
    def is_internal_event(evt: ExecutionEvent) -> bool:
        event_type = evt.event_type
        if isinstance(event_type, str):
            return event_type.startswith("_internal")
        return event_type.value.startswith("_internal")


def event_to_sse(evt: ExecutionEvent) -> str:
    return evt.to_sse()


def sse_to_event(sse_string: str) -> ExecutionEvent:
    return ExecutionEvent.from_sse_string(sse_string)


__all__ = ["EventAdapter", "event_to_sse", "sse_to_event"]
