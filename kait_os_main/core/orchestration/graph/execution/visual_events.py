"""Shared visual event publishing helpers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from ..events import EventType, ExecutionEvent
from kait_os_main.core.runtime.ports.eventing import publish_with_event_bus

VisualEventEmitter = Callable[[ExecutionEvent], ExecutionEvent | None]

_PENDING_VISUAL_EVENT_TASKS: set[asyncio.Task[None]] = set()


def _track_visual_event_task(
    task: asyncio.Task[None],
    *,
    logger: logging.Logger,
    source: str,
) -> asyncio.Task[None]:
    """Keep fire-and-forget visual publish tasks alive until completion.

    ``asyncio`` only keeps weak task references; unreferenced background tasks can
    be garbage-collected while still pending, producing "Task was destroyed but it
    is pending!" even though the visual event itself is best-effort.  Retaining a
    bounded in-module reference until the task finishes preserves the existing
    synchronous emitter API without making visual-event delivery a hard execution
    dependency.
    """

    _PENDING_VISUAL_EVENT_TASKS.add(task)

    def _on_done(done_task: asyncio.Task[None]) -> None:
        _PENDING_VISUAL_EVENT_TASKS.discard(done_task)
        try:
            done_task.result()
        except asyncio.CancelledError:
            logger.debug("[%s] Visual event publish task cancelled", source)
        except Exception as exc:  # pragma: no cover - defensive callback guard
            logger.debug("[%s] Visual event publish task failed: %s", source, exc)

    task.add_done_callback(_on_done)
    return task


def build_visual_event_payload(event: ExecutionEvent) -> dict[str, Any]:
    event_name = event.event_type.value if isinstance(event.event_type, EventType) else event.event_type
    data = {**event.data}
    if event.step is not None and "step" not in data:
        data["step"] = event.step
    if event.node_id is not None and "node_id" not in data:
        data["node_id"] = event.node_id
    if event.processor_name is not None and "processor_name" not in data:
        data["processor_name"] = event.processor_name
    if event.execution_id and "execution_id" not in data:
        data["execution_id"] = event.execution_id
    return {"event": event_name, "data": data}


def build_visual_event_emitter(
    *,
    event_bus: Any | None = None,
    event_bus_factory: Callable[[], Any] | None = None,
    execution_id: str | None,
    logger: logging.Logger,
    source: str,
) -> VisualEventEmitter:
    """Create a visual event emitter that optionally forwards to the event bus.

    Redis-backed event buses are lifecycle owners.  Prefer ``event_bus_factory``
    for fire-and-forget visual events so each transient publish can be closed
    after use instead of leaving an EventChannel connection owned by no caller.
    """
    if not (execution_id and (event_bus or event_bus_factory)):

        def _passthrough(event: ExecutionEvent) -> ExecutionEvent:
            return event

        return _passthrough

    def _emit(event: ExecutionEvent) -> ExecutionEvent | None:
        task = asyncio.create_task(
            publish_visual_event(
                event_bus=event_bus,
                event_bus_factory=event_bus_factory,
                execution_id=execution_id,
                event=event,
                logger=logger,
                source=source,
            )
        )
        _track_visual_event_task(task, logger=logger, source=source)
        return event

    return _emit


async def publish_visual_event(
    *,
    event_bus: Any | None = None,
    event_bus_factory: Callable[[], Any] | None = None,
    execution_id: str,
    event: ExecutionEvent,
    logger: logging.Logger,
    source: str,
) -> None:
    try:
        payload = build_visual_event_payload(event)
        bus = event_bus if event_bus is not None else (event_bus_factory() if event_bus_factory is not None else None)
        if bus is None:
            return
        await publish_with_event_bus(bus, execution_id, payload)
    except Exception as exc:  # pragma: no cover - best effort
        logger.debug("[%s] Visual event publish failed: %s", source, exc)
