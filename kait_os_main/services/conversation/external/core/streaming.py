"""Stream transport helpers for external messenger executions."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any, Awaitable, Callable
from uuid import UUID

from fastapi import BackgroundTasks

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.execution.execution_runner import run_execution
from kait_os_main.services.execution.process_identity import build_execution_process_identity

from ..contracts.models import ExternalStreamEventCallback
from .stream_result import (
    _accumulate_stream_event,
    _is_accepted_terminal_event,
    _parse_stream_event,
    _StreamState,
)

logger = logging.getLogger(__name__)

_EXTERNAL_MESSENGER_PROCESS_IDENTITY = build_execution_process_identity(
    component="external-messenger"
)
_RUNNER_STREAM_COMPLETE = object()


async def run_external_execution(
    *,
    execution_id: UUID,
    state: _StreamState,
    on_stream_event: ExternalStreamEventCallback | None,
    idle_timeout_seconds: float,
    execution_runner: Callable[..., Awaitable[dict[str, Any]]] = run_execution,
) -> dict[str, Any]:
    """Drive a durable execution and project its accepted stream events."""
    event_queue: asyncio.Queue[Any] = asyncio.Queue()

    async def _publish_event(
        published_execution_id: str,
        envelope: dict[str, Any],
    ) -> None:
        if str(published_execution_id) != str(execution_id):
            raise ValueError("External runner published an event for a different execution")
        await event_queue.put(envelope)

    async def _drive_runner() -> dict[str, Any]:
        try:
            return await execution_runner(
                str(execution_id),
                publish_event=_publish_event,
                process_identity=_EXTERNAL_MESSENGER_PROCESS_IDENTITY,
            )
        finally:
            await event_queue.put(_RUNNER_STREAM_COMPLETE)

    execution_task = asyncio.create_task(
        _drive_runner(),
        name=f"kait_external_runner_{execution_id}",
    )
    try:
        while True:
            try:
                envelope = await asyncio.wait_for(
                    event_queue.get(),
                    timeout=idle_timeout_seconds,
                )
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise TimeoutError(
                    f"AI response idle timeout after {idle_timeout_seconds} seconds without stream events"
                ) from exc

            if envelope is _RUNNER_STREAM_COMPLETE:
                break
            parsed = _parse_runner_event(envelope)
            if parsed is None:
                continue
            event_type, event_data = parsed
            await _emit_stream_callback(event_type, event_data, on_stream_event)
            _accumulate_stream_event(state, event_type, event_data)
            if _is_accepted_terminal_event(event_type, event_data):
                break

        runner_result = await execution_task
    except BaseException:
        if not execution_task.done():
            execution_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await execution_task
        raise

    if not isinstance(runner_result, dict):
        raise RuntimeError("External execution runner returned an invalid result")
    runner_status = str(runner_result.get("status") or "").strip().lower()
    runner_error = runner_result.get("error")
    if runner_error not in (None, ""):
        raise RuntimeError(str(runner_error))
    if not runner_status:
        raise RuntimeError("External execution runner returned no terminal status")
    if (
        state.terminal_event_type is None
        and not state.goal_silent_close
        and not state.worker_wait_silent_close
    ):
        raise RuntimeError(
            "External execution ended without an accepted pipeline terminal event: "
            f"{runner_status}"
        )
    return runner_result


def _parse_runner_event(envelope: Any) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(envelope, dict):
        return None
    event_type = envelope.get("event")
    if not isinstance(event_type, str) or not event_type.strip():
        return None
    event_data = envelope.get("data")
    if not isinstance(event_data, dict):
        event_data = {}
    return event_type.strip(), event_data


async def collect_stream_events(
    *,
    conv_service: Any,
    request: ConversationTurnRequest,
    state: _StreamState,
    on_stream_event: ExternalStreamEventCallback | None,
    idle_timeout_seconds: float,
) -> None:
    """Consume the legacy conversation stream with an idle timeout."""
    bg_tasks = BackgroundTasks()
    stream_iterator = conv_service.stream_turn(request, bg_tasks).__aiter__()
    try:
        while True:
            try:
                raw_event = await asyncio.wait_for(
                    stream_iterator.__anext__(),
                    timeout=idle_timeout_seconds,
                )
            except StopAsyncIteration:
                return
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise TimeoutError(
                    f"AI response idle timeout after {idle_timeout_seconds} seconds without stream events"
                ) from exc
            parsed = _parse_stream_event(raw_event)
            if not parsed:
                continue

            event_type, event_data = parsed
            await _emit_stream_callback(event_type, event_data, on_stream_event)
            _accumulate_stream_event(state, event_type, event_data)
            if _is_accepted_terminal_event(event_type, event_data):
                return
    finally:
        close_stream = getattr(stream_iterator, "aclose", None)
        if callable(close_stream):
            try:
                await close_stream()
            except Exception as close_exc:
                logger.debug(
                    "Failed to close external stream iterator cleanly: %s",
                    close_exc,
                )


async def _emit_stream_callback(
    event_type: str,
    event_data: dict[str, Any],
    callback: ExternalStreamEventCallback | None,
) -> None:
    if not callback:
        return
    try:
        await callback(event_type, event_data)
    except Exception as callback_exc:
        logger.debug(
            "Messenger stream callback failed: event=%s error=%s",
            event_type,
            callback_exc,
        )


__all__ = [
    "_EXTERNAL_MESSENGER_PROCESS_IDENTITY",
    "collect_stream_events",
    "run_external_execution",
]
