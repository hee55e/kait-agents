from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict

from kait_os_main.core.common.events import EventType


class EventEnvelope(TypedDict, total=False):
    event: str
    data: dict[str, Any]
    timestamp: str


TERMINAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "complete",
        "error",
        "timeout",
        EventType.EXECUTION_COMPLETE.value,
        EventType.EXECUTION_ERROR.value,
        EventType.EXECUTION_TIMEOUT.value,
        EventType.PIPELINE_END.value,
        EventType.PIPELINE_INTERRUPTED.value,
        "pipeline_complete",
    }
)


def is_canonical_idle_terminal_event(
    event_type: str | None,
    event_data: Mapping[str, object] | None,
) -> bool:
    """A ``pipeline_status_update`` whose status is idle is the renamed ``pipeline_end``.

    The conversation terminal flow renames the durable pipeline end for transport
    (``orchestration_stream_terminal.build_terminal_event_to_emit``). Every backend
    consumer that waits for a durable terminal must therefore accept this shape as
    ``pipeline_end``; a consumer that only knows the pre-rename name never sees one.
    """
    if str(event_type or "").strip().lower() != EventType.PIPELINE_STATUS_UPDATE.value:
        return False
    if not isinstance(event_data, Mapping):
        return False
    return any(
        str(event_data.get(key) or "").strip().lower() == "idle"
        for key in ("status", "pipeline_status")
    )


# Keys a bare idle status broadcast may carry. The orchestrator's
# ``_build_pipeline_idle_event`` emits only status/session identity after the real
# terminal already carried the assistant response.
_PIPELINE_IDLE_STATUS_KEYS: frozenset[str] = frozenset(
    {
        "status",
        "pipeline_status",
        "session_id",
        "event_id",
        "execution_id",
        "turn_id",
        "assistant_boundary_id",
    }
)


def is_pipeline_idle_status_heartbeat(
    event_type: str | None,
    event_data: Mapping[str, object] | None,
) -> bool:
    """A bare idle status broadcast, not the renamed ``pipeline_end`` terminal.

    ``is_canonical_idle_terminal_event`` accepts both the renamed terminal (which
    carries ``final_response`` and the terminal processors) and this post-terminal
    heartbeat. A consumer that may hold exactly one terminal must skip the
    heartbeat, or it would see two competing terminals.
    """
    if not is_canonical_idle_terminal_event(event_type, event_data):
        return False
    return set(event_data) <= _PIPELINE_IDLE_STATUS_KEYS


def is_terminal_event(
    event_type: str | None,
    event_data: Mapping[str, object] | None = None,
) -> bool:
    if not event_type:
        return False
    if event_type.lower() in TERMINAL_EVENT_TYPES:
        return True
    return is_canonical_idle_terminal_event(event_type, event_data)
