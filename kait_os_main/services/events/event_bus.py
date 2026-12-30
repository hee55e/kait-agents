"""
Event Bus Factory

기본(server/cloud)은 Redis Pub/Sub(EventChannel) 기반,
client_local은 in-process(InMemoryEventBus) 기반을 사용한다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kait_os_main.core.common.enums import ExecutionBackend
from kait_os_main.core.execution.backend_resolver import resolve_execution_backend
from kait_os_main.services.events.in_memory_event_bus import InMemoryEventBus, get_in_memory_event_bus

if TYPE_CHECKING:
    from kait_os_main.services.events.event_channel import EventChannel

logger = logging.getLogger(__name__)

_EVENT_BUS_OVERRIDE: object | None = None
_SHARED_PUBLISHER: object | None = None


def set_event_bus_override(bus: object) -> None:
    global _EVENT_BUS_OVERRIDE
    _EVENT_BUS_OVERRIDE = bus


def clear_event_bus_override() -> None:
    global _EVENT_BUS_OVERRIDE
    _EVENT_BUS_OVERRIDE = None


def get_event_bus() -> EventChannel | InMemoryEventBus:
    if _EVENT_BUS_OVERRIDE is not None:
        return _EVENT_BUS_OVERRIDE  # type: ignore[return-value]

    backend = resolve_execution_backend()
    if backend == ExecutionBackend.LOCAL:
        return get_in_memory_event_bus()
    from kait_os_main.services.events.event_channel import EventChannel

    return EventChannel()


def get_shared_event_publisher() -> EventChannel | InMemoryEventBus:
    """Process-wide publisher connection reused across publishes.

    ``get_event_bus()`` deliberately returns a fresh ``EventChannel`` per call: a
    subscriber owns its own pubsub and must not share that slot. Publishing is the
    opposite case. ``publish_with_event_bus`` wraps a bus in ``async with``, so a
    fresh instance per publish opened and closed one Redis TCP connection per
    event. Measured 2026-12-11: 179 events in 3 seconds (~60 conn/s), Windows
    exhausted local socket buffers, ``asyncio`` failed in ``BindLocal`` with
    ``WinError 10055``, and the failure propagated through the recursion loop and
    killed the turn.

    Publishers therefore share one long-lived instance that is never closed per
    publish. It is marked ``kait_shared_lifecycle`` so ``publish_with_event_bus``
    knows it must not enter/exit it.
    """
    global _SHARED_PUBLISHER
    if _EVENT_BUS_OVERRIDE is not None:
        return _EVENT_BUS_OVERRIDE  # type: ignore[return-value]

    backend = resolve_execution_backend()
    if backend == ExecutionBackend.LOCAL:
        return get_in_memory_event_bus()

    if _SHARED_PUBLISHER is None:
        from kait_os_main.services.events.event_channel import EventChannel

        publisher = EventChannel()
        publisher.kait_shared_lifecycle = True  # type: ignore[attr-defined]
        _SHARED_PUBLISHER = publisher
    return _SHARED_PUBLISHER  # type: ignore[return-value]


async def close_shared_event_publisher() -> None:
    """Close the shared publisher connection (graceful shutdown only)."""
    global _SHARED_PUBLISHER
    publisher = _SHARED_PUBLISHER
    _SHARED_PUBLISHER = None
    if publisher is None:
        return
    disconnect = getattr(publisher, "disconnect", None)
    if not callable(disconnect):
        return
    try:
        await disconnect()
    except Exception as exc:  # noqa: BLE001 - shutdown must not raise
        logger.warning("[EventBus] shared publisher disconnect failed: %s", exc)
