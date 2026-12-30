"""Bounded I/O primitives and timing policy for execution WebSockets."""

from __future__ import annotations

import asyncio
import os
import time
from uuid import UUID

from fastapi import WebSocket, WebSocketDisconnect

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.services.events.event_types import is_terminal_event

EXECUTION_WS_HEARTBEAT_EVENT = "transport_heartbeat"
_EXECUTION_WS_HEARTBEAT_INTERVAL_SECONDS = 25.0
_EXECUTION_WS_SEND_TIMEOUT_SECONDS = 10.0
_EXECUTION_WS_CLOSE_TIMEOUT_SECONDS = 1.0


def _coerce_positive_float_env(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        parsed = float(str(raw_value).replace(",", "").replace("_", "").strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def resolve_execution_ws_heartbeat_interval_seconds() -> float:
    return _coerce_positive_float_env(
        "KAIT_EXECUTION_WS_HEARTBEAT_INTERVAL_SECONDS",
        _EXECUTION_WS_HEARTBEAT_INTERVAL_SECONDS,
    )


def resolve_execution_ws_send_timeout_seconds() -> float:
    return _coerce_positive_float_env(
        "KAIT_EXECUTION_WS_SEND_TIMEOUT_SECONDS",
        _EXECUTION_WS_SEND_TIMEOUT_SECONDS,
    )


def resolve_execution_ws_close_timeout_seconds() -> float:
    return _coerce_positive_float_env(
        "KAIT_EXECUTION_WS_CLOSE_TIMEOUT_SECONDS",
        _EXECUTION_WS_CLOSE_TIMEOUT_SECONDS,
    )


def build_execution_ws_transport_heartbeat(
    *,
    execution_id: UUID,
    ws_connection_id: str,
    heartbeat_seq: int,
    terminal_event_sent: bool = False,
) -> dict[str, object]:
    return {
        "event": EXECUTION_WS_HEARTBEAT_EVENT,
        "data": {
            "execution_id": str(execution_id),
            "ws_connection_id": ws_connection_id,
            "heartbeat_seq": heartbeat_seq,
            "terminal_event_sent": terminal_event_sent,
            "transport": "websocket",
        },
    }


def resolve_execution_ws_terminal_delivery_state(
    *,
    event_type: str | None,
    send_ok: bool,
    terminal_event_sent: bool,
) -> bool:
    """Advance delivery finality only after a terminal event is written."""
    if terminal_event_sent:
        return True
    return bool(send_ok and is_terminal_event(event_type))


async def send_execution_ws_json(
    websocket: WebSocket,
    payload: dict[str, object],
    *,
    send_lock: asyncio.Lock,
    ws_connection_id: str,
    timeout_seconds: float,
) -> bool:
    event_type = str(payload.get("event") or "unknown")
    started = time.perf_counter()
    try:
        async with send_lock:
            await asyncio.wait_for(websocket.send_json(payload), timeout=timeout_seconds)
        duration_ms = int((time.perf_counter() - started) * 1000)
        if duration_ms >= 1000:
            emit_execution_trace(
                "execution.websocket.send_slow",
                status="warning",
                ws_connection_id=ws_connection_id,
                event_type=event_type,
                duration_ms=duration_ms,
                transport_send_wait_ms=duration_ms,
                send_timeout_seconds=timeout_seconds,
            )
        return True
    except asyncio.TimeoutError:
        duration_ms = int((time.perf_counter() - started) * 1000)
        emit_execution_trace(
            "execution.websocket.send_timeout",
            status="warning",
            ws_connection_id=ws_connection_id,
            event_type=event_type,
            send_timeout_seconds=timeout_seconds,
            duration_ms=duration_ms,
            transport_send_wait_ms=duration_ms,
        )
        return False
    except WebSocketDisconnect:
        emit_execution_trace(
            "execution.websocket.client_disconnected_during_send",
            status="warning",
            ws_connection_id=ws_connection_id,
            event_type=event_type,
        )
        return False
    except RuntimeError as exc:
        emit_execution_trace(
            "execution.websocket.send_runtime_error",
            status="warning",
            ws_connection_id=ws_connection_id,
            event_type=event_type,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return False


async def close_execution_ws(
    websocket: WebSocket,
    *,
    execution_id: UUID,
    ws_connection_id: str,
    terminal_event_sent: bool,
    timeout_seconds: float,
) -> bool:
    """Bound socket cleanup without making close completion finality authority."""
    started = time.perf_counter()
    try:
        await asyncio.wait_for(websocket.close(), timeout=timeout_seconds)
        return True
    except asyncio.TimeoutError:
        duration_ms = int((time.perf_counter() - started) * 1000)
        emit_execution_trace(
            "execution.websocket.close_timeout",
            status="warning",
            ws_connection_id=ws_connection_id,
            execution_id=str(execution_id),
            terminal_event_sent=terminal_event_sent,
            close_timeout_seconds=timeout_seconds,
            duration_ms=duration_ms,
            transport_close_wait_ms=duration_ms,
        )
        return False
    except Exception as exc:
        emit_execution_trace(
            "execution.websocket.close_error",
            status="warning",
            ws_connection_id=ws_connection_id,
            execution_id=str(execution_id),
            terminal_event_sent=terminal_event_sent,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return False


__all__ = [
    "EXECUTION_WS_HEARTBEAT_EVENT",
    "build_execution_ws_transport_heartbeat",
    "close_execution_ws",
    "resolve_execution_ws_close_timeout_seconds",
    "resolve_execution_ws_heartbeat_interval_seconds",
    "resolve_execution_ws_send_timeout_seconds",
    "resolve_execution_ws_terminal_delivery_state",
    "send_execution_ws_json",
]
