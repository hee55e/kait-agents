from __future__ import annotations

import asyncio as _asyncio
import contextlib
from collections.abc import AsyncIterator
from contextvars import copy_context
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.flow import resolve_non_terminal_route
from kait_os_main.utils.sse_helper import sse


def route_non_terminal_processed_event(
    owner,
    *,
    processed: dict[str, Any],
    request: ConversationTurnRequest,
    logger,
) -> tuple[str | None, Any | None]:
    route_type, emit_event_name, emit_payload, _pending_injection = resolve_non_terminal_route(
        processed=processed,
        request=request,
    )
    if route_type == "emit":
        if emit_event_name == "ai_attachment":
            return "emit", sse.ai_attachment(emit_payload)
        if emit_event_name:
            return "emit", sse.create_event(emit_event_name, emit_payload)
    if route_type == "raw_passthrough":
        return "raw_passthrough", None
    return None, None


async def push_owner_scoped_viewport_segments(
    owner,
    *,
    request: ConversationTurnRequest,
    session_id: UUID,
    segments: list[dict[str, Any]],
    logger,
) -> None:
    user_id = str(getattr(owner, "_user_id", "") or "").strip()
    if not user_id:
        return
    owner_profile_id = str(request.ai_instance_id).strip()
    if not owner_profile_id:
        return
    viewport_segments = [
        dict(segment)
        for segment in segments
        if isinstance(segment, dict) and str(segment.get("type") or "").strip().lower() in {"visual_block", "app"}
    ]
    if not viewport_segments:
        return
    try:
        from kait_os_main.core.viewport.manager import get_viewport_manager

        delivered = await get_viewport_manager().push_owner_segment_updates(
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            ai_instance_id=request.ai_instance_id,
            source_session_id=session_id,
            segments=viewport_segments,
        )
        if delivered > 0:
            logger.debug(
                "[ConversationService] Routed %d owner-scoped viewport segments(ai=%s, session=%s) to %d sessions",
                len(viewport_segments),
                owner_profile_id,
                session_id,
                delivered,
            )
    except Exception as exc:
        logger.debug("[ConversationService] Failed to route owner-scoped viewport segments: %s", exc)


async def iterate_orchestrator_items_with_idle_heartbeat(
    *,
    event_iterator,
    execution_id: str | None,
    stream_idle_heartbeat_sec: float,
):
    pending_next = None
    # Child-task ContextVar writes do not propagate to this iterator's caller.
    # One context per source stream retains frozen owner/tool state across yields.
    stream_context = copy_context()
    close_event_iterator = getattr(event_iterator, "aclose", None)
    yielded_count = 0
    idle_heartbeat_count = 0
    emit_execution_trace(
        "conversation.orchestrator_iterator.started",
        execution_id=execution_id,
        idle_heartbeat_sec=stream_idle_heartbeat_sec,
    )
    try:
        while True:
            if pending_next is None:
                pending_next = _asyncio.create_task(event_iterator.__anext__(), context=stream_context)
            done, _ = await _asyncio.wait({pending_next}, timeout=stream_idle_heartbeat_sec)
            if not done:
                idle_heartbeat_count += 1
                emit_execution_trace(
                    "conversation.orchestrator_iterator.idle_wait",
                    status="warning",
                    execution_id=execution_id,
                    yielded_count=yielded_count,
                    idle_heartbeat_count=idle_heartbeat_count,
                    idle_wait_ms=int(stream_idle_heartbeat_sec * 1000),
                )
                continue
            try:
                item = pending_next.result()
            except StopAsyncIteration:
                emit_execution_trace(
                    "conversation.orchestrator_iterator.stopped",
                    execution_id=execution_id,
                    yielded_count=yielded_count,
                    idle_heartbeat_count=idle_heartbeat_count,
                )
                return
            except Exception as exc:
                emit_execution_trace(
                    "conversation.orchestrator_iterator.exception",
                    status="error",
                    execution_id=execution_id,
                    yielded_count=yielded_count,
                    idle_heartbeat_count=idle_heartbeat_count,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                raise
            finally:
                pending_next = None
            yielded_count += 1
            yield item
    finally:
        if pending_next is not None:
            if not pending_next.done():
                pending_next.cancel()
            # CancelledError is BaseException in modern asyncio, so handle it explicitly.
            with contextlib.suppress(_asyncio.CancelledError, Exception):
                await pending_next
        if callable(close_event_iterator):
            with contextlib.suppress(_asyncio.CancelledError, Exception):
                await _asyncio.create_task(close_event_iterator(), context=stream_context)
        emit_execution_trace(
            "conversation.orchestrator_iterator.closed",
            execution_id=execution_id,
            yielded_count=yielded_count,
            idle_heartbeat_count=idle_heartbeat_count,
        )


async def call_async_with_optional_kwargs(
    async_callable,
    *,
    required_kwargs: dict[str, Any],
    optional_kwargs: dict[str, Any],
    optional_kw_names: tuple[str, ...],
):
    try:
        return await async_callable(**required_kwargs, **optional_kwargs)
    except TypeError as exc:
        if not any(name in str(exc) for name in optional_kw_names):
            raise
        return await async_callable(**required_kwargs)


async def iterate_async_with_optional_kwargs(
    async_iter_callable,
    *,
    required_kwargs: dict[str, Any],
    optional_kwargs: dict[str, Any],
    optional_kw_names: tuple[str, ...],
) -> AsyncIterator[Any]:
    try:
        async for item in async_iter_callable(**required_kwargs, **optional_kwargs):
            yield item
        return
    except TypeError as exc:
        if not any(name in str(exc) for name in optional_kw_names):
            raise
    async for item in async_iter_callable(**required_kwargs):
        yield item
