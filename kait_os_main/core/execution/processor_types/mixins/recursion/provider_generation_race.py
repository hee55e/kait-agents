"""Task and queue ownership for one provider generation racing runtime wakes.

The producer retains provider-specific stream preparation, tracing and closure.
This owner manages its task plus queue/watcher waiters. It returns raw envelopes;
the caller alone interprets output, steering, deferred facts and compaction.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Protocol

StreamItem = tuple[str, object]
RuntimeSignal = dict[str, object]


class WakeObservation(Protocol):
    async def _open_runtime_subscription(self, execution_id: str, *, bus: object) -> object: ...

    async def _wait_for_runtime_abort_signal(
        self, execution_id: str, *, subscription: object, bus: object,
        ready_event: asyncio.Event | None = None, owner_steering_only: bool = False,
    ) -> RuntimeSignal | None: ...


@dataclass(frozen=True, slots=True)
class GenerationReady:
    wake_completed: bool
    signal: RuntimeSignal | None
    stream_item: StreamItem | None


class ProviderGenerationRace:
    """Own asynchronous resources for one sequential resolver consumer.

    Await each next_ready before another call; rearm only after wake_completed.
    Cleanup preserves failure precedence, not a promise to drain every task when
    earlier cleanup raises. This is not a concurrent/general-purpose race API.
    """

    def __init__(
        self,
        *,
        produce: Callable[[asyncio.Queue[StreamItem]], Coroutine[object, object, None]],
        wake_observer: WakeObservation,
        execution_id: str,
        bus: object,
        acknowledged_subscription: object,
    ) -> None:
        self._queue: asyncio.Queue[StreamItem] = asyncio.Queue()
        self._observer = wake_observer
        self._execution_id = execution_id
        self._bus = bus
        # Preserve producer-before-watcher scheduling and the producer's task context.
        self._provider_task = asyncio.create_task(produce(self._queue))
        self._abort_task: asyncio.Task[RuntimeSignal | None] | None = asyncio.create_task(
            wake_observer._wait_for_runtime_abort_signal(
                execution_id, subscription=acknowledged_subscription, bus=bus,
            )
        )
        self._queue_get_task: asyncio.Task[StreamItem] | None = None

    @staticmethod
    async def _cancel_task(task: asyncio.Task | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def next_ready(self) -> GenerationReady:
        self._queue_get_task = asyncio.create_task(self._queue.get())
        wait_tasks = {self._queue_get_task}
        if self._abort_task is not None:
            wait_tasks.add(self._abort_task)
        done, _pending = await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
        if self._abort_task is not None and self._abort_task in done:
            companion = None
            if self._queue_get_task in done:
                companion = self._queue_get_task.result()
            else:
                await self._cancel_task(self._queue_get_task)
            signal = self._abort_task.result()
            self._abort_task = None
            if signal is not None and companion is None:
                try:
                    companion = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            return GenerationReady(True, signal, companion)
        return GenerationReady(False, None, self._queue_get_task.result())

    async def rearm_watcher(self, *, owner_steering_only: bool = False) -> None:
        subscription = await self._observer._open_runtime_subscription(
            self._execution_id, bus=self._bus,
        )
        ready = asyncio.Event()
        if owner_steering_only:
            waiter = self._observer._wait_for_runtime_abort_signal(
                self._execution_id, subscription=subscription, bus=self._bus,
                ready_event=ready, owner_steering_only=True,
            )
        else:
            waiter = self._observer._wait_for_runtime_abort_signal(
                self._execution_id, subscription=subscription, bus=self._bus,
                ready_event=ready,
            )
        self._abort_task = asyncio.create_task(waiter)
        if ready.is_set() or self._abort_task.done():
            return
        ready_task = asyncio.create_task(ready.wait())
        try:
            await asyncio.wait(
                {self._abort_task, ready_task}, return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            await self._cancel_task(ready_task)

    async def cancel_provider(self) -> None:
        await self._cancel_task(self._provider_task)

    async def finish_provider(self) -> None:
        await self._provider_task

    async def close_waiters(self) -> None:
        # Keep the original ordered cleanup and its exception precedence.
        await self._cancel_task(self._queue_get_task)
        await self._cancel_task(self._abort_task)
