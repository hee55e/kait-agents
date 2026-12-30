"""
In-memory Event Bus

Client Local 모드에서 Redis 없이도 /execution SSE를 사용할 수 있게 해준다.
프로세스 내 pub/sub 이므로, 별도 worker 프로세스와는 호환되지 않는다.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from collections import defaultdict
from collections.abc import AsyncGenerator

from kait_os_main.services.events.event_types import EventEnvelope, is_terminal_event

logger = logging.getLogger(__name__)

_PRIORITY_CONTROL_EVENTS = frozenset(
    {
        "cancel_requested",
        "input_injection_request",
        "execution_pending_input_appended",
    }
)


class InMemorySubscription:
    def __init__(
        self,
        *,
        bus: "InMemoryEventBus",
        execution_id: str,
        queue: asyncio.Queue,
        timeout: float | None,
    ) -> None:
        self._bus = bus
        self._execution_id = execution_id
        self._queue = queue
        self._timeout = timeout
        self._started_at = asyncio.get_event_loop().time()
        self._closed = False

    def __aiter__(self) -> "InMemorySubscription":
        return self

    async def __anext__(self) -> EventEnvelope:
        while not self._closed:
            elapsed = asyncio.get_event_loop().time() - self._started_at
            if self._timeout is not None and elapsed > self._timeout:
                await self.aclose()
                raise StopAsyncIteration
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            if isinstance(event, dict):
                if is_terminal_event(event.get("event")):
                    self._closed = True
                return event
        raise StopAsyncIteration

    async def get_nowait(self) -> EventEnvelope | None:
        """Return one already-buffered event without waiting."""
        if self._closed:
            return None
        try:
            event = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        if isinstance(event, dict) and is_terminal_event(event.get("event")):
            self._closed = True
        return event

    async def __aenter__(self) -> "InMemorySubscription":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._closed and self._queue not in self._bus._subscribers.get(self._execution_id, []):
            return
        self._closed = True
        async with self._bus._locks[self._execution_id]:
            subscribers = self._bus._subscribers.get(self._execution_id, [])
            with suppress(ValueError):
                subscribers.remove(self._queue)
            if not subscribers:
                self._bus._subscribers.pop(self._execution_id, None)


class InMemoryEventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue]] = defaultdict(list)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def __aenter__(self) -> InMemoryEventBus:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def publish(self, execution_id: str, event: EventEnvelope) -> None:
        if not execution_id:
            return

        async with self._locks[execution_id]:
            queues = list(self._subscribers.get(execution_id, []))

        for q in queues:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                event_type = event.get("event") if isinstance(event, dict) else None
                if event_type in _PRIORITY_CONTROL_EVENTS:
                    # Keep control-plane events lossless by evicting one stale payload.
                    try:
                        _ = q.get_nowait()
                    except Exception:
                        pass
                    try:
                        q.put_nowait(event)
                        continue
                    except Exception:
                        pass
                logger.debug(
                    "[InMemoryEventBus] Dropped event due to backpressure (execution_id=%s, event=%s)",
                    execution_id,
                    event_type,
                )
            except Exception as exc:
                logger.warning(
                    "[InMemoryEventBus] Dropped event due to publish error (execution_id=%s): %s",
                    execution_id,
                    exc,
                )

    async def open_subscription(
        self,
        execution_id: str,
        timeout: float | None = None,
    ) -> InMemorySubscription:
        """Register the queue before returning so publishers cannot race bootstrap work."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        async with self._locks[execution_id]:
            self._subscribers[execution_id].append(queue)
        return InMemorySubscription(
            bus=self,
            execution_id=execution_id,
            queue=queue,
            timeout=timeout,
        )

    async def subscribe(
        self,
        execution_id: str,
        timeout: float | None = None,
    ) -> AsyncGenerator[EventEnvelope, None]:
        if not execution_id:
            return

        subscription = await self.open_subscription(execution_id, timeout=timeout)
        async with subscription:
            async for event in subscription:
                yield event


_instance: InMemoryEventBus | None = None


def get_in_memory_event_bus() -> InMemoryEventBus:
    global _instance
    if _instance is None:
        _instance = InMemoryEventBus()
        logger.info("[InMemoryEventBus] Initialized")
    return _instance
