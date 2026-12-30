from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import ARQ_POOL, EVENT_BUS, STATE_EVENT_CHANNEL, STATE_EVENT_SCOPE_KEY_BUILDER


async def get_arq_pool() -> Any:
    provider = require_provider(ARQ_POOL)
    return await provider()


def get_state_event_channel() -> Any:
    provider = require_provider(STATE_EVENT_CHANNEL)
    return provider()


def get_event_bus() -> Any:
    provider = require_provider(EVENT_BUS)
    return provider()


async def publish_with_event_bus(bus: Any, execution_id: str, event: Any) -> None:
    """Publish one event through a bus while honoring its async lifecycle.

    A *transient* Redis-backed EventChannel owns its asyncio Redis connection and
    must be entered/exited per publish. A *shared* bus (marked
    ``kait_shared_lifecycle``) owns that connection for the process lifetime and
    must never be entered/exited here: doing so opened and closed one TCP
    connection per event, which exhausted local socket buffers on Windows and
    surfaced as ``WinError 10055`` inside the recursion loop.

    InMemoryEventBus implements a no-op async context manager, so both branches
    are safe for either runtime backend and for test doubles exposing ``publish``.
    """

    enter = getattr(bus, "__aenter__", None)
    exit_ = getattr(bus, "__aexit__", None)
    shared_lifecycle = bool(getattr(bus, "kait_shared_lifecycle", False))
    if callable(enter) and callable(exit_) and not shared_lifecycle:
        async with bus:
            await bus.publish(execution_id, event)
        return

    await bus.publish(execution_id, event)


def get_shared_event_publisher() -> Any:
    """Return the process-wide publisher connection used by fire-and-forget events.

    Synchronous on purpose: visual-event emitters call their ``event_bus_factory``
    synchronously, so this factory must return a bus, not a coroutine.
    """

    from kait_os_main.services.events.event_bus import get_shared_event_publisher as _get

    return _get()


async def publish_event_bus_once(execution_id: str, event: Any) -> None:
    """Create/use the configured event bus for one publish and close it if needed.

    Keeps transient semantics: the bus obtained from ``get_event_bus()`` is owned
    by this call and is entered/exited here. High-frequency fire-and-forget paths
    (visual events) use the shared publisher instead.
    """

    await publish_with_event_bus(get_event_bus(), execution_id, event)


def build_state_event_scope_key(
    user_id: str | Any | None,
    owner_profile_id: str | Any | None = None,
) -> str | None:
    provider = require_provider(STATE_EVENT_SCOPE_KEY_BUILDER)
    return provider(user_id, owner_profile_id)
