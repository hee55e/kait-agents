"""WebSocket conversation runtime service implementation."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketState

from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.db_models.user import User
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.interaction import BoundedStreamDeliveryBridge
from kait_os_main.services.conversation.public_ingress import sanitize_public_turn_request
from kait_os_main.services.conversation.session_seed_service import (
    SessionSeedResolutionError,
    get_session_seed_service,
)
from kait_os_main.services.conversation.user_identity import resolve_user_uuid
from kait_os_main.services.system.authn import WebSocketAuthError, require_websocket_auth
from kait_os_main.services.system.rate_limiter import get_rate_limiter

from ..execution.turn_delivery import WebSocketTurnDeliveryStats, deliver_conversation_stream
from ..execution.voice import WebSocketVoiceMixin

# ConversationService는 순환 import 방지를 위해 메서드 내에서 지연 import

logger = logging.getLogger(__name__)


class WebSocketService(WebSocketVoiceMixin):
    """
    WebSocket 대화 서비스
    - 인증 처리
    - 메시지 라우팅
    - 대화 스트리밍
    """

    def __init__(self, db: AsyncSession | None = None):
        self.db = db
        self.current_user: User | None = None
        self.current_user_id: UUID | None = None
        self._send_lock = asyncio.Lock()
        self._active_voice_task: asyncio.Task | None = None
        self._active_voice_turn_id: str | None = None
        self._active_voice_playback_id: str | None = None
        self._active_voice_cancel_reason: str | None = None
        self._connection_id: str | None = None
        # Session-persistent realtime conversation state.  The conversation
        # task lives in _active_voice_task so shutdown/preemption already stop
        # it; these two fields are what make it a conversation rather than a
        # turn: an input queue that outlives a response, and the provider
        # session that a barge-in cancels without closing.
        self._realtime_conversation_active: bool = False
        self._realtime_input_queue: asyncio.Queue | None = None
        self._realtime_provider_session: Any = None

    async def _safe_rollback(self, reason: str) -> None:
        if self.db is None:
            return
        try:
            await self.db.rollback()
        except Exception as exc:
            logger.debug("[WebSocketService] rollback skipped (%s): %s", reason, exc)

    @asynccontextmanager
    async def _session_scope(self):
        if self.db is not None:
            yield self.db
            return

        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            yield db

    @staticmethod
    def _is_ws_closed_error(exc: Exception) -> bool:
        message = str(exc)
        return any(
            token in message
            for token in (
                'WebSocket is not connected. Need to call "accept" first.',
                'Cannot call "receive" once a disconnect message has been received.',
                'Cannot call "send" once a close message has been sent.',
            )
        )

    async def _ws_send_json(self, websocket: WebSocket, payload: dict[str, Any]) -> bool:
        if websocket.client_state != WebSocketState.CONNECTED or websocket.application_state != WebSocketState.CONNECTED:
            return False

        async with self._send_lock:
            if websocket.client_state != WebSocketState.CONNECTED or websocket.application_state != WebSocketState.CONNECTED:
                return False
            try:
                await websocket.send_json(payload)
                return True
            except WebSocketDisconnect:
                return False
            except RuntimeError as exc:
                if self._is_ws_closed_error(exc):
                    logger.debug("[WebSocketService] Skip send after close: %s", payload.get("event"))
                    return False
                raise

    async def _enforce_rate_limit(self, websocket: WebSocket) -> bool:
        if self.current_user_id is None and self.current_user is not None:
            self.current_user_id = resolve_user_uuid(self.current_user)

        if self.current_user_id is None:
            await self._ws_send_json(websocket, {"event": "error", "data": {"message": "Not authenticated"}})
            return False

        rate_limiter = get_rate_limiter()
        allowed, wait_time = await rate_limiter.check_rate_limit(str(self.current_user_id), cost=1)
        if not allowed:
            await self._ws_send_json(
                websocket,
                {
                    "event": "error",
                    "data": {
                        "message": f"Rate limit exceeded. Please wait {wait_time:.1f} seconds.",
                        "retry_after": wait_time,
                    },
                },
            )
        return allowed

    async def _cancel_active_voice_task(self, reason: str = "cancelled", graceful_timeout: float = 0.0):
        task = self._active_voice_task
        if task is None or task.done():
            self._active_voice_task = None
            self._active_voice_cancel_reason = None
            return

        self._active_voice_cancel_reason = reason
        if task and not task.done():
            if graceful_timeout > 0:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=graceful_timeout)
                    self._active_voice_task = None
                    return
                except TimeoutError:
                    pass
                except Exception as exc:
                    logger.debug("[VoiceWS] Graceful drain failed (%s): %s", reason, exc)
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=1.0)
            except (asyncio.CancelledError, TimeoutError):
                pass
            except Exception as exc:
                logger.debug("[VoiceWS] Failed to cancel active task (%s): %s", reason, exc)
        self._active_voice_task = None

    @staticmethod
    def _decode_audio_payload(audio_base64: str) -> bytes:
        try:
            payload = audio_base64
            if "," in payload and payload.lower().startswith("data:"):
                payload = payload.split(",", 1)[1]
            return base64.b64decode(payload)
        except Exception as exc:
            raise ValueError("Invalid audio_base64 payload") from exc

    @staticmethod
    def _parse_optional_uuid(raw_value: Any, field_name: str) -> UUID | None:
        if raw_value in (None, ""):
            return None
        if isinstance(raw_value, UUID):
            return raw_value
        try:
            return UUID(str(raw_value))
        except Exception as exc:
            raise ValueError(f"{field_name} must be a valid UUID") from exc

    async def handle_conversation_turn(self, websocket: WebSocket, request_data: dict[str, Any]):
        """대화 턴 처리 (SSE 이벤트를 WebSocket으로 전송)."""
        if not await self._enforce_rate_limit(websocket):
            return

        turn_request = sanitize_public_turn_request(ConversationTurnRequest(**request_data))
        if not turn_request.world_session_id and self.current_user_id:
            try:
                resolved_session_id = await get_session_seed_service().resolve_session_id(
                    owner_id=self.current_user_id,
                    session_id=turn_request.session_id,
                    session_seed=turn_request.session_seed,
                )
            except SessionSeedResolutionError as exc:
                await self._ws_send_json(websocket, {"event": "error", "data": {"message": str(exc)}})
                return
            if turn_request.session_id != resolved_session_id or turn_request.session_seed is None:
                turn_request = turn_request.model_copy(
                    update={
                        "session_id": resolved_session_id,
                        "session_seed": turn_request.session_seed or resolved_session_id,
                    }
                )

        interrupt_mode = request_data.get("interrupt_mode", "save")
        logger.info(
            "WebSocket request: ai_instance=%s, session=%s, session_seed=%s",
            turn_request.ai_instance_id,
            turn_request.session_id,
            turn_request.session_seed,
        )
        turn_started = time.perf_counter()
        delivery_stats = WebSocketTurnDeliveryStats()
        emit_execution_trace(
            "websocket.conversation_turn.started",
            ws_connection_id=getattr(self, "_connection_id", None),
            ai_instance_id=str(turn_request.ai_instance_id),
            session_id=str(turn_request.session_id or turn_request.world_session_id or "") or None,
            user_id=str(self.current_user_id or "") or None,
            interrupt_mode=interrupt_mode,
        )

        from kait_os_main.services.conversation.conversation_service import ConversationService

        try:
            # ConversationService owns short DB phases through the canonical UoW.
            # A WebSocket/provider wait must never retain a request-scoped session.
            service = ConversationService(db=None, user=self.current_user)
            background_tasks = BackgroundTasks()
            bridge = BoundedStreamDeliveryBridge(
                service.stream_turn(turn_request, background_tasks, interrupt_mode=interrupt_mode),
                operation="conversation_websocket",
                trace_context={
                    "ws_connection_id": getattr(self, "_connection_id", None),
                    "ai_instance_id": str(turn_request.ai_instance_id),
                    "session_id": str(turn_request.session_id or turn_request.world_session_id or "") or None,
                    "user_id": str(self.current_user_id or "") or None,
                    "interrupt_mode": interrupt_mode,
                },
            )

            await deliver_conversation_stream(
                websocket=websocket,
                bridge=bridge,
                send_json=self._ws_send_json,
                connection_id=getattr(self, "_connection_id", None),
                stats=delivery_stats,
            )
        except Exception as exc:
            delivery_stats.terminal_status = "error"
            emit_execution_trace(
                "websocket.conversation_turn.exception",
                status="error",
                ws_connection_id=getattr(self, "_connection_id", None),
                forwarded_event_count=delivery_stats.forwarded_event_count,
                error_type=type(exc).__name__,
                error_message=str(exc),
                duration_ms=int((time.perf_counter() - turn_started) * 1000),
            )
            raise
        finally:
            emit_execution_trace(
                "websocket.conversation_turn.finished",
                status=delivery_stats.terminal_status,
                ws_connection_id=getattr(self, "_connection_id", None),
                forwarded_event_count=delivery_stats.forwarded_event_count,
                transport_send_wait_ms_total=round(delivery_stats.transport_send_wait_ms_total, 3),
                transport_send_wait_ms_max=round(delivery_stats.transport_send_wait_ms_max, 3),
                transport_send_slow_count=delivery_stats.transport_send_slow_count,
                duration_ms=int((time.perf_counter() - turn_started) * 1000),
            )

    async def handle_message(self, websocket: WebSocket, message: dict[str, Any]) -> bool:
        """WebSocket 메시지 라우팅."""
        message_type = message.get("type")

        if message_type == "conversation_turn":
            await self.handle_conversation_turn(websocket, message.get("data", {}))
            return True

        if message_type == "ping":
            await self._ws_send_json(websocket, {"event": "pong"})
            return True

        if message_type == "close":
            logger.info("Client requested close")
            return False

        await self._ws_send_json(
            websocket,
            {"event": "error", "data": {"message": f"Unknown message type: {message_type}"}},
        )
        return True

    async def run_conversation_loop(self, websocket: WebSocket):
        """인증 후 일반 대화 WebSocket 루프를 실행합니다."""
        await websocket.accept()
        self._connection_id = f"ws_{uuid4().hex}"
        connection_started = time.perf_counter()
        logger.info("WebSocket connection accepted")
        emit_execution_trace(
            "websocket.conversation_loop.accepted",
            ws_connection_id=self._connection_id,
        )

        try:
            try:
                self.current_user = await require_websocket_auth(websocket, self.db)
                self.current_user_id = resolve_user_uuid(self.current_user)
                emit_execution_trace(
                    "websocket.conversation_loop.authenticated",
                    ws_connection_id=getattr(self, "_connection_id", None),
                    user_id=str(self.current_user_id or "") or None,
                )
            except WebSocketAuthError as exc:
                logger.error("Authentication failed: %s", exc)
                await self._ws_send_json(
                    websocket,
                    {"event": "error", "data": {"message": f"Authentication failed: {exc}"}},
                )
                await websocket.close()
                return

            if self.current_user_id is None:
                await self._ws_send_json(websocket, {"event": "error", "data": {"message": "Failed to resolve user id"}})
                await websocket.close()
                return

            while True:
                try:
                    message = await websocket.receive_json()
                    should_continue = await self.handle_message(websocket, message)
                    if not should_continue:
                        break
                except WebSocketDisconnect:
                    emit_execution_trace(
                        "websocket.conversation_loop.disconnected",
                        status="warning",
                        ws_connection_id=getattr(self, "_connection_id", None),
                    )
                    logger.info("WebSocket disconnected by client")
                    break
                except json.JSONDecodeError as exc:
                    logger.error("Invalid JSON received: %s", exc)
                    if not await self._ws_send_json(websocket, {"event": "error", "data": {"message": "Invalid JSON format"}}):
                        break
                except Exception as exc:
                    if self._is_ws_closed_error(exc):
                        logger.info("WebSocket disconnected during message receive/handling")
                        break
                    logger.error("Error processing WebSocket message: %s", exc, exc_info=True)
                    await self._safe_rollback("conversation_loop_message_error")
                    if not await self._ws_send_json(websocket, {"event": "error", "data": {"message": str(exc)}}):
                        break
        except WebSocketDisconnect:
            logger.info("WebSocket disconnected during auth")
        except Exception as exc:
            logger.error("WebSocket error: %s", exc, exc_info=True)
            await self._safe_rollback("conversation_loop_outer_error")
            try:
                await self._ws_send_json(websocket, {"event": "error", "data": {"message": str(exc)}})
            except Exception as send_exc:
                logger.debug("[WebSocketService] Failed to deliver error payload to client: %s", send_exc)
        finally:
            try:
                await self._cancel_active_voice_task(reason="conversation_ws_shutdown")
                await websocket.close()
                logger.info("WebSocket connection closed")
            except Exception as close_exc:
                if self._is_ws_closed_error(close_exc):
                    logger.debug("[WebSocketService] Close skipped, socket already closed: %s", close_exc)
                else:
                    logger.warning(
                        "[WebSocketService] Error during conversation WebSocket shutdown: %s",
                        close_exc,
                        exc_info=True,
                    )
            emit_execution_trace(
                "websocket.conversation_loop.finished",
                ws_connection_id=getattr(self, "_connection_id", None),
                duration_ms=int((time.perf_counter() - connection_started) * 1000),
            )
            self.current_user = None
            self.current_user_id = None
            self._connection_id = None

    async def run_voice_loop(self, websocket: WebSocket):
        """
        음성 full-duplex WebSocket 루프.

        Protocol:
          1) auth message
          2) voice_turn / voice_interrupt / ping / close
        """
        await websocket.accept()
        logger.debug("Voice WebSocket connection accepted")

        disconnected = False
        try:
            try:
                self.current_user = await require_websocket_auth(websocket, self.db)
                self.current_user_id = resolve_user_uuid(self.current_user)
            except WebSocketAuthError as exc:
                logger.error("Voice WebSocket authentication failed: %s", exc)
                await self._ws_send_json(
                    websocket,
                    {"event": "error", "data": {"message": f"Authentication failed: {exc}"}},
                )
                await websocket.close()
                return

            if self.current_user_id is None:
                await self._ws_send_json(websocket, {"event": "error", "data": {"message": "Failed to resolve user id"}})
                await websocket.close()
                return

            while True:
                try:
                    message = await websocket.receive_json()
                    should_continue = await self.handle_voice_message(websocket, message)
                    if not should_continue:
                        break
                except WebSocketDisconnect:
                    disconnected = True
                    logger.debug("Voice WebSocket disconnected by client")
                    break
                except json.JSONDecodeError:
                    if not await self._ws_send_json(websocket, {"event": "error", "data": {"message": "Invalid JSON format"}}):
                        break
                except Exception as exc:
                    if self._is_ws_closed_error(exc):
                        disconnected = True
                        logger.debug(
                            "Voice WebSocket disconnected during message receive/handling: %s (active_turn=%s, task_done=%s)",
                            exc,
                            self._active_voice_turn_id,
                            self._active_voice_task.done() if self._active_voice_task else None,
                        )
                        break
                    logger.error("Voice WebSocket loop error: %s", exc, exc_info=True)
                    await self._safe_rollback("voice_loop_message_error")
                    if not await self._ws_send_json(websocket, {"event": "error", "data": {"message": str(exc)}}):
                        break
        except WebSocketDisconnect:
            disconnected = True
            logger.info("Voice WebSocket disconnected during auth")
        finally:
            await self._cancel_active_voice_task(
                reason="voice_ws_shutdown",
                graceful_timeout=1.5 if disconnected else 0.0,
            )
            try:
                await websocket.close()
            except Exception:
                pass
            self.current_user = None
            self.current_user_id = None


__all__ = ["WebSocketAuthError", "WebSocketService"]
