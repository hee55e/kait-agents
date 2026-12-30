"""Websocket voice interrupt and interruption-contract mixin."""

from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from fastapi import WebSocket

from kait_os_main.core.common.interrupted_policy import resolve_interrupted_reason_policy
from kait_os_main.core.common.persistable_processors import set_persistable_processors
from kait_os_main.services.conversation.voice import VoiceService

from .voice_types import VoiceTurnContext

logger = logging.getLogger(__name__)


class WebSocketVoiceInterruptMixin:
    async def _handle_voice_turn_cancelled(
        self,
        *,
        websocket: WebSocket,
        turn_id: str,
        playback_id: str | None,
        context: VoiceTurnContext | None,
    ) -> None:
        cancel_reason = self._normalize_interrupted_reason(
            getattr(self, "_active_voice_cancel_reason", None),
            fallback="cancelled",
        )
        await self._safe_rollback("voice_turn_cancelled")
        if cancel_reason == "interrupt":
            return

        interrupted_payload = await self._emit_pipeline_interrupted_event(
            websocket=websocket,
            reason=cancel_reason,
            turn_id=turn_id,
            playback_id=playback_id,
            session_id=context.session_id if context else None,
            ai_instance_id=context.ai_instance_id if context else None,
        )
        await self._ws_send_json(
            websocket,
            {
                "event": "voice_turn_cancelled",
                "data": interrupted_payload,
            },
        )

    async def _handle_voice_turn_failed(
        self,
        *,
        websocket: WebSocket,
        turn_id: str,
        playback_id: str | None,
        context: VoiceTurnContext | None,
        error: Exception,
    ) -> None:
        await self._safe_rollback("voice_turn_failed")
        logger.error("[VoiceWS] voice turn failed: %s", error, exc_info=True)
        error_message = str(error)
        interrupted_payload = await self._emit_pipeline_interrupted_event(
            websocket=websocket,
            reason="error",
            turn_id=turn_id,
            playback_id=playback_id,
            session_id=context.session_id if context else None,
            ai_instance_id=context.ai_instance_id if context else None,
            final_response="",
            extra_fields={
                "message": error_message,
                "error_message": error_message,
            },
        )
        await self._ws_send_json(
            websocket,
            {
                "event": "voice_error",
                "data": {
                    **interrupted_payload,
                    "message": error_message,
                },
            },
        )

    async def handle_voice_interrupt(self, websocket: WebSocket, payload: dict[str, Any]):
        """음성 재생 인터럽트 처리."""
        playback_id = payload.get("playback_id") or self._active_voice_playback_id
        turn_id = payload.get("turn_id") or self._active_voice_turn_id
        interrupt_received_at = time.time()

        if self._realtime_conversation_active:
            # A realtime conversation lives in the active task slot, but
            # barge-in cancels one response, not the conversation.  Cancel the
            # provider's response and leave the session open for the next one.
            provider_session = self._realtime_provider_session
            if provider_session is not None:
                try:
                    await provider_session.interrupt(reason="barge_in")
                except Exception as exc:
                    logger.debug("[VoiceWS] realtime barge-in interrupt failed: %s", exc)
        else:
            await self._cancel_active_voice_task(reason="interrupt")

        ack_result: dict[str, Any] = {
            "partial_text": "",
            "total_text": "",
            "completion_ratio": 0.0,
        }
        if playback_id and self.current_user_id:
            ack_result = await VoiceService.resolve_playback_ack(
                playback_id=str(playback_id),
                user_id=self.current_user_id,
                played_segment_ids=[str(v) for v in (payload.get("played_segment_ids") or [])],
                active_segment_id=payload.get("active_segment_id"),
                active_elapsed_ms=payload.get("active_elapsed_ms"),
                active_total_ms=payload.get("active_total_ms"),
            )

        await self._record_interrupt_metric(
            payload=payload,
            interrupt_received_at=interrupt_received_at,
            playback_id=playback_id,
            ack_result=ack_result,
        )

        interrupted_payload = await self._emit_pipeline_interrupted_event(
            websocket=websocket,
            reason=self._normalize_interrupted_reason(payload.get("reason"), fallback="client_abort"),
            turn_id=str(turn_id) if turn_id else None,
            playback_id=str(playback_id) if playback_id else None,
            session_id=self._coerce_uuid(ack_result.get("session_id")),
            ai_instance_id=self._coerce_uuid(ack_result.get("ai_instance_id")),
            final_response=str(ack_result.get("partial_text") or ""),
            extra_fields={
                "partial_text": str(ack_result.get("partial_text") or ""),
                "total_text": str(ack_result.get("total_text") or ""),
                "completion_ratio": float(ack_result.get("completion_ratio") or 0.0),
            },
        )

        await self._ws_send_json(
            websocket,
            {
                "event": "voice_turn_interrupted",
                "data": interrupted_payload,
            },
        )

    async def _record_interrupt_metric(
        self,
        *,
        payload: dict[str, Any],
        interrupt_received_at: float,
        playback_id: Any,
        ack_result: dict[str, Any],
    ) -> None:
        if not self.current_user_id or payload.get("client_sent_at_ms") is None:
            return

        try:
            from kait_os_main.services.conversation.voice_slo_service import VoiceInterruptMetric, get_voice_slo_service

            client_sent_at_ms = float(payload["client_sent_at_ms"])
            interrupt_reflect_ms = (interrupt_received_at * 1000) - client_sent_at_ms
            await get_voice_slo_service().record_interrupt(
                VoiceInterruptMetric(
                    created_at=time.time(),
                    user_id=str(self.current_user_id),
                    session_id=ack_result.get("session_id"),
                    ai_instance_id=ack_result.get("ai_instance_id"),
                    playback_id=str(playback_id) if playback_id else None,
                    interrupt_reflect_ms=max(0.0, interrupt_reflect_ms),
                    source="websocket",
                )
            )
        except Exception as exc:
            logger.debug("[VoiceWS] Failed to record interrupt metric: %s", exc)

    async def handle_voice_message(self, websocket: WebSocket, message: dict[str, Any]) -> bool:
        message_type = message.get("type")
        payload = message.get("data", {})

        if message_type == "voice_turn":
            await self.handle_voice_turn(websocket, payload)
            return True

        if message_type == "voice_interrupt":
            await self.handle_voice_interrupt(websocket, payload)
            return True

        if message_type == "voice_realtime_start":
            await self.handle_voice_realtime_start(websocket, payload)
            return True

        if message_type == "voice_realtime_audio":
            await self.handle_voice_realtime_audio(websocket, payload)
            return True

        if message_type == "voice_realtime_text":
            await self.handle_voice_realtime_text(websocket, payload)
            return True

        if message_type == "voice_realtime_stop":
            await self.handle_voice_realtime_stop(websocket, payload)
            return True

        if message_type == "ping":
            await self._ws_send_json(websocket, {"event": "pong"})
            return True

        if message_type == "close":
            logger.info("Voice WebSocket close requested by client")
            return False

        await self._ws_send_json(
            websocket,
            {"event": "error", "data": {"message": f"Unknown message type: {message_type}"}},
        )
        return True

    @staticmethod
    def _normalize_interrupted_reason(reason: Any, *, fallback: str) -> str:
        normalized = str(reason or "").strip().lower()
        return normalized or fallback

    @staticmethod
    def _coerce_uuid(value: Any) -> UUID | None:
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except Exception:
            return None

    @staticmethod
    def _resolve_interrupted_contract(*, reason: str, interrupt_mode: str = "save") -> dict[str, Any]:
        reason_policy = resolve_interrupted_reason_policy(
            interrupt_mode=interrupt_mode,
            event_reason=reason,
        )
        return {
            "reason": reason,
            "reason_category": reason_policy.get("category"),
            "reason_policy": reason_policy,
            "should_persist_interrupted": bool(reason_policy.get("should_persist_backend")),
        }

    def _build_pipeline_interrupted_payload(
        self,
        *,
        reason: str,
        turn_id: str | None,
        playback_id: str | None,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        final_response: str = "",
        metadata: dict[str, Any] | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        contract = self._resolve_interrupted_contract(reason=reason)
        payload: dict[str, Any] = {
            "turn_id": turn_id,
            "playback_id": playback_id,
            "session_id": str(session_id) if session_id else None,
            "ai_instance_id": str(ai_instance_id) if ai_instance_id else None,
            "final_response": final_response,
            "interrupted": True,
            "reason": contract["reason"],
            "reason_category": contract["reason_category"],
            "reason_policy": contract["reason_policy"],
            "should_persist_interrupted": contract["should_persist_interrupted"],
            "pipeline_state": {},
            "metadata": {
                "voice_mode": True,
                "voice_transport": "websocket",
            },
        }
        set_persistable_processors(payload, [])
        if metadata:
            payload["metadata"].update(metadata)
        if extra_fields:
            for key, value in extra_fields.items():
                payload[key] = value
        return payload

    async def _emit_pipeline_interrupted_event(
        self,
        *,
        websocket: WebSocket,
        reason: str,
        turn_id: str | None,
        playback_id: str | None,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        final_response: str = "",
        metadata: dict[str, Any] | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = self._build_pipeline_interrupted_payload(
            reason=reason,
            turn_id=turn_id,
            playback_id=playback_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            final_response=final_response,
            metadata=metadata,
            extra_fields=extra_fields,
        )
        await self._ws_send_json(
            websocket,
            {
                "event": "pipeline_interrupted",
                "data": payload,
            },
        )
        return payload


__all__ = ["WebSocketVoiceInterruptMixin"]
