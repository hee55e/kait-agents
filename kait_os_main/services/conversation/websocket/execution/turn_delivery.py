"""Bounded conversation-stream delivery for the WebSocket transport."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.utils.sse_helper import sse

logger = logging.getLogger(__name__)


@dataclass
class WebSocketTurnDeliveryStats:
    forwarded_event_count: int = 0
    transport_send_wait_ms_total: float = 0.0
    transport_send_wait_ms_max: float = 0.0
    transport_send_slow_count: int = 0
    terminal_status: str = "completed"

    def observe_send_wait(self, wait_ms: float) -> None:
        self.transport_send_wait_ms_total += wait_ms
        self.transport_send_wait_ms_max = max(self.transport_send_wait_ms_max, wait_ms)
        if wait_ms >= 1000.0:
            self.transport_send_slow_count += 1


async def _send_with_metrics(
    *,
    websocket: WebSocket,
    payload: dict[str, Any],
    bridge: Any,
    send_json: Callable[[WebSocket, dict[str, Any]], Awaitable[bool]],
    stats: WebSocketTurnDeliveryStats,
) -> tuple[bool, float]:
    send_started = time.perf_counter()
    sent = await send_json(websocket, payload)
    send_wait_ms = max(0.0, (time.perf_counter() - send_started) * 1000)
    bridge.observe_transport_send_wait(send_wait_ms)
    stats.observe_send_wait(send_wait_ms)
    return sent, send_wait_ms


async def deliver_conversation_stream(
    *,
    websocket: WebSocket,
    bridge: Any,
    send_json: Callable[[WebSocket, dict[str, Any]], Awaitable[bool]],
    connection_id: str | None,
    stats: WebSocketTurnDeliveryStats,
) -> None:
    try:
        async for event in bridge:
            event_dict = sse.parse_event_data(event) if isinstance(event, str) else event
            if event_dict is None:
                logger.error("Failed to parse SSE event: %s", event)
                emit_execution_trace(
                    "websocket.conversation_turn.parse_failed",
                    status="warning",
                    ws_connection_id=connection_id,
                    raw_length=len(event) if isinstance(event, str) else None,
                )
                await _send_with_metrics(
                    websocket=websocket,
                    payload={"event": "error", "data": {"message": "Failed to parse event", "raw": str(event)[:100]}},
                    bridge=bridge,
                    send_json=send_json,
                    stats=stats,
                )
                continue

            stats.forwarded_event_count += 1
            event_type = event_dict.get("event") if isinstance(event_dict, dict) else type(event_dict).__name__
            sent, send_wait_ms = await _send_with_metrics(
                websocket=websocket,
                payload=event_dict,
                bridge=bridge,
                send_json=send_json,
                stats=stats,
            )
            emit_execution_trace(
                "websocket.conversation_turn.event_forwarded",
                ws_connection_id=connection_id,
                event_index=stats.forwarded_event_count,
                event_type=event_type,
                sent=sent,
                transport_send_wait_ms=round(send_wait_ms, 3),
            )
            if not sent:
                stats.terminal_status = "closed_during_forward"
                logger.info("[WebSocketService] Stop conversation stream: websocket closed")
                break
    finally:
        await bridge.aclose()


__all__ = ["WebSocketTurnDeliveryStats", "deliver_conversation_stream"]
