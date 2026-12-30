"""WebSocket transport lifecycle for execution event delivery."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from typing import cast
from uuid import UUID, uuid4

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.db_models.user import User
from kait_os_main.services.events.event_types import is_terminal_event
from kait_os_main.services.execution import execution_websocket_io
from kait_os_main.services.execution import live_turn_reentry_transport
from kait_os_main.services.system.authn import WebSocketAuthError

logger = logging.getLogger(__name__)

_Authenticator = Callable[[WebSocket], Awaitable[User]]
_EventBusFactory = Callable[[], object]
_StateLoader = Callable[[AsyncSession, UUID, UUID], Awaitable[ExecutionState | None]]


async def run_execution_websocket(
    *,
    websocket: WebSocket,
    execution_id: UUID,
    authenticate: _Authenticator,
    event_bus_factory: _EventBusFactory,
    state_loader: _StateLoader,
    heartbeat_interval_seconds: float,
    send_timeout_seconds: float,
    close_timeout_seconds: float,
) -> None:
    """Deliver one authenticated execution stream over WebSocket."""
    await websocket.accept()
    ws_connection_id = str(uuid4())
    connection_started = time.perf_counter()
    send_lock = asyncio.Lock()
    terminal_event_sent = False
    skip_final_close = False
    heartbeat_stop = asyncio.Event()
    heartbeat_task: asyncio.Task[None] | None = None
    subscription: object | None = None

    emit_execution_trace(
        "execution.websocket.connected",
        ws_connection_id=ws_connection_id,
        execution_id=str(execution_id),
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        send_timeout_seconds=send_timeout_seconds,
        close_timeout_seconds=close_timeout_seconds,
    )

    async def send_payload(payload: dict[str, object]) -> bool:
        return await execution_websocket_io.send_execution_ws_json(
            websocket,
            payload,
            send_lock=send_lock,
            ws_connection_id=ws_connection_id,
            timeout_seconds=send_timeout_seconds,
        )

    async def heartbeat_loop() -> None:
        heartbeat_seq = 0
        try:
            while not heartbeat_stop.is_set():
                try:
                    await asyncio.wait_for(
                        heartbeat_stop.wait(),
                        timeout=heartbeat_interval_seconds,
                    )
                    break
                except asyncio.TimeoutError:
                    pass
                if heartbeat_stop.is_set():
                    break
                heartbeat_seq += 1
                ok = await send_payload(
                    execution_websocket_io.build_execution_ws_transport_heartbeat(
                        execution_id=execution_id,
                        ws_connection_id=ws_connection_id,
                        heartbeat_seq=heartbeat_seq,
                        terminal_event_sent=terminal_event_sent,
                    )
                )
                if not ok:
                    heartbeat_stop.set()
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            emit_execution_trace(
                "execution.websocket.heartbeat_error",
                status="warning",
                ws_connection_id=ws_connection_id,
                execution_id=str(execution_id),
                error_type=type(exc).__name__,
                error_message=str(exc),
            )

    try:
        try:
            current_user = await authenticate(websocket)
        except WebSocketDisconnect:
            skip_final_close = True
            emit_execution_trace(
                "execution.websocket.auth_disconnected",
                status="warning",
                ws_connection_id=ws_connection_id,
                execution_id=str(execution_id),
            )
            return
        except WebSocketAuthError:
            emit_execution_trace(
                "execution.websocket.auth_failed",
                status="warning",
                ws_connection_id=ws_connection_id,
                execution_id=str(execution_id),
            )
            await execution_websocket_io.close_execution_ws(
                websocket,
                execution_id=execution_id,
                ws_connection_id=ws_connection_id,
                terminal_event_sent=terminal_event_sent,
                timeout_seconds=close_timeout_seconds,
            )
            skip_final_close = True
            return

        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            state = await state_loader(db, execution_id, current_user.user_id)
            if not state:
                await send_payload(
                    {
                        "event": "error",
                        "data": {"message": f"Execution not found: {execution_id}"},
                    }
                )
                await execution_websocket_io.close_execution_ws(
                    websocket,
                    execution_id=execution_id,
                    ws_connection_id=ws_connection_id,
                    terminal_event_sent=terminal_event_sent,
                    timeout_seconds=close_timeout_seconds,
                )
                skip_final_close = True
                return

        bus_context = event_bus_factory()
        async with bus_context as bus:
            open_subscription = getattr(bus, "open_subscription", None)
            if callable(open_subscription):
                subscription = await open_subscription(str(execution_id))
            else:
                subscribe = getattr(bus, "subscribe")
                subscription = subscribe(str(execution_id))

            state_after_subscription, reentry_snapshot = (
                await live_turn_reentry_transport.load_live_turn_reentry_after_subscription(
                    execution_id=execution_id,
                    user_id=current_user.user_id,
                    state_loader=state_loader,
                )
            )
            if state_after_subscription is None:
                await send_payload(
                    {
                        "event": "error",
                        "data": {"message": f"Execution not found: {execution_id}"},
                    }
                )
                return

            if not await send_payload(
                {
                    "event": "connected",
                    "data": {
                        "execution_id": str(execution_id),
                        "status": state_after_subscription.status,
                        "current_node": state_after_subscription.current_node_id,
                        "ws_connection_id": ws_connection_id,
                        "transport": "websocket",
                    },
                }
            ):
                return

            if reentry_snapshot is not None:
                if not await send_payload(
                    {
                        "event": "execution_reentry_snapshot",
                        "data": reentry_snapshot.to_dict(),
                    }
                ):
                    return
                if reentry_snapshot.terminalized:
                    async for durable_event in (
                        live_turn_reentry_transport.iter_terminal_durable_reentry_catchup(
                            execution_id=execution_id,
                            user_id=current_user.user_id,
                            reentry_snapshot=reentry_snapshot,
                            state_loader=state_loader,
                        )
                    ):
                        event_type = str(durable_event.get("event") or "unknown")
                        ws_payload: dict[str, object] = {
                            "event": event_type,
                            "data": durable_event.get("data"),
                        }
                        if durable_event.get("event_id") is not None:
                            ws_payload["event_id"] = durable_event.get("event_id")
                        if not await send_payload(ws_payload):
                            return
                    terminal_event_sent = True
                    return

            heartbeat_task = asyncio.create_task(heartbeat_loop())

            session_id = getattr(state_after_subscription, "session_id", None)
            if session_id:
                session_id_str = str(session_id)
                if not await send_payload(
                    {
                        "event": EventType.SESSION_INITIALIZED.value,
                        "data": {"session_id": session_id_str},
                    }
                ):
                    return
                try:
                    from kait_os_main.crud.chat import crud_chat_memory, crud_chat_session

                    async with AsyncSessionLocal() as meta_db:
                        session_meta = await crud_chat_session.get_session(meta_db, session_id)
                        session_stats = await crud_chat_memory.get_session_summary(
                            meta_db,
                            session_id,
                        )
                    if not await send_payload(
                        {
                            "event": EventType.SESSION_UPDATED.value,
                            "data": {
                                "session_id": session_id_str,
                                "name": session_meta.name if session_meta else None,
                                "message_count": session_stats.message_count if session_stats else 0,
                            },
                        }
                    ):
                        return
                except Exception as exc:
                    logger.debug(
                        "[Execution] WebSocket session snapshot build failed: %s",
                        exc,
                    )

            async for projected_event in (
                live_turn_reentry_transport.iter_live_turn_reentry_subscription_events(
                    execution_id=execution_id,
                    user_id=current_user.user_id,
                    subscription=cast(
                        AsyncIterable[Mapping[str, object]],
                        subscription,
                    ),
                    reentry_snapshot=reentry_snapshot,
                    state_loader=state_loader,
                )
            ):
                event_type = str(projected_event.get("event") or "unknown")
                ws_payload = {
                    "event": event_type,
                    "data": projected_event.get("data"),
                }
                if projected_event.get("event_id") is not None:
                    ws_payload["event_id"] = projected_event.get("event_id")
                sent = await send_payload(ws_payload)
                terminal_event_sent = execution_websocket_io.resolve_execution_ws_terminal_delivery_state(
                    event_type=event_type,
                    send_ok=sent,
                    terminal_event_sent=terminal_event_sent,
                )
                if not sent or is_terminal_event(event_type):
                    break

    except WebSocketDisconnect:
        emit_execution_trace(
            "execution.websocket.client_disconnected",
            status="warning" if not terminal_event_sent else "info",
            ws_connection_id=ws_connection_id,
            execution_id=str(execution_id),
            terminal_event_sent=terminal_event_sent,
        )
    except Exception as exc:
        logger.error("[Execution] WebSocket stream error: %s", exc)
        emit_execution_trace(
            "execution.websocket.stream_error",
            status="error",
            ws_connection_id=ws_connection_id,
            execution_id=str(execution_id),
            terminal_event_sent=terminal_event_sent,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        try:
            await send_payload({"event": "error", "data": {"message": str(exc)}})
        except Exception as send_exc:
            emit_execution_trace(
                "execution.websocket.error_notification_failed",
                status="warning",
                ws_connection_id=ws_connection_id,
                execution_id=str(execution_id),
                error_type=type(send_exc).__name__,
                error_message=str(send_exc),
            )
    finally:
        close_subscription = getattr(subscription, "aclose", None)
        if callable(close_subscription):
            try:
                await close_subscription()
            except Exception as close_exc:
                logger.debug(
                    "[Execution] WebSocket subscription close failed (execution_id=%s): %s",
                    execution_id,
                    close_exc,
                )
        heartbeat_stop.set()
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception as heartbeat_exc:
                emit_execution_trace(
                    "execution.websocket.heartbeat_join_failed",
                    status="warning",
                    ws_connection_id=ws_connection_id,
                    execution_id=str(execution_id),
                    error_type=type(heartbeat_exc).__name__,
                    error_message=str(heartbeat_exc),
                )
        if not skip_final_close:
            await execution_websocket_io.close_execution_ws(
                websocket,
                execution_id=execution_id,
                ws_connection_id=ws_connection_id,
                terminal_event_sent=terminal_event_sent,
                timeout_seconds=close_timeout_seconds,
            )
        emit_execution_trace(
            "execution.websocket.finished",
            ws_connection_id=ws_connection_id,
            execution_id=str(execution_id),
            terminal_event_sent=terminal_event_sent,
            closed_before_terminal=not terminal_event_sent,
            duration_ms=int((time.perf_counter() - connection_started) * 1000),
        )


__all__ = ["run_execution_websocket"]
