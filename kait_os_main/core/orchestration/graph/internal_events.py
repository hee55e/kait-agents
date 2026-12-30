"""Internal control events shared by graph executors and node executors."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.common.events import (
    InternalEvent,
    InternalEventType,
    build_failed_attempt_state,
    build_interrupt_request,
    build_output_update,
    is_internal_event,
)
from kait_os_main.core.common.interrupts import InterruptInfo

# Re-export for backward compatibility
__all__ = [
    "InternalEventType",
    "InternalEvent",
    "is_internal_event",
    "build_output_update",
    "build_failed_attempt_state",
    "build_interrupt_request",
    "handle_internal_event",
    "consume_internal_event",
]


def _set_interrupt_request(ctx: Any, interrupt_info: dict[str, Any]) -> None:
    """Apply an interrupt request via the canonical context API."""
    try:
        ctx.set_interrupt_request(interrupt_info)
    except AttributeError as exc:
        raise AttributeError("Context must implement set_interrupt_request()") from exc


def handle_internal_event(
    ctx: Any,
    event: dict[str, Any],
) -> tuple[bool, InterruptInfo | None]:
    """Apply internal control events to the execution context."""
    if not is_internal_event(event):
        return False, None

    event_type = str(event.get("type") or "")
    if event_type == InternalEventType.OUTPUT_UPDATE.value:
        ctx.update_current_input(
            event.get("output", ctx.current_input),
            metadata=event.get("metadata"),
        )
        return True, None

    if event_type == InternalEventType.FAILED_ATTEMPT_STATE.value:
        return True, None

    if event_type == InternalEventType.INTERRUPT_REQUEST.value:
        interrupt_info = event.get("interrupt_info") or {}
        _set_interrupt_request(ctx, interrupt_info)
        return True, interrupt_info

    if event_type == InternalEventType.INPUT_INJECTION_REQUEST.value:
        return True, None

    return False, None


def consume_internal_event(
    ctx: Any,
    event: Any,
) -> tuple[bool, InterruptInfo | None]:
    """
    Apply internal control events and indicate whether to skip emission.

    Returns:
        (should_skip, interrupt_info)
    """
    if not isinstance(event, dict):
        return False, None

    handled, interrupt_info = handle_internal_event(ctx, event)
    if handled:
        return True, interrupt_info

    if is_internal_event(event):
        return True, None

    return False, None
