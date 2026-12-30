"""Lifecycle event helpers for websocket voice turns."""

from __future__ import annotations

import logging

from fastapi import WebSocket

from .voice_request import WebSocketVoiceRequestMixin
from .voice_types import VoiceTurnContext

logger = logging.getLogger(__name__)


class WebSocketVoiceLifecycleMixin(WebSocketVoiceRequestMixin):
    async def _send_voice_turn_started(self, *, websocket: WebSocket, context: VoiceTurnContext) -> bool:
        sent = await self._ws_send_json(
            websocket,
            {
                "event": "voice_turn_started",
                "data": {
                    "turn_id": context.turn_id,
                    "capture_id": context.capture_id,
                    "session_id": str(context.session_id),
                    "session_seed": str(context.session_seed),
                    "ai_instance_id": str(context.ai_instance_id),
                    "playback_id": context.playback_id,
                    "user_text": context.user_text,
                    "stt_latency_ms": context.stt_latency_ms,
                },
            },
        )
        if sent:
            logger.debug(
                "[VoiceWS] voice_turn_started sent: turn_id=%s session_id=%s playback_id=%s",
                context.turn_id,
                context.session_id,
                context.playback_id,
            )
        return sent

    async def _send_voice_turn_completed(self, *, websocket: WebSocket, context: VoiceTurnContext) -> None:
        completed_sent = await self._ws_send_json(
            websocket,
            {
                "event": "voice_turn_completed",
                "data": {
                    "turn_id": context.turn_id,
                    "capture_id": context.capture_id,
                    "session_id": str(context.session_id),
                    "playback_id": context.playback_id,
                },
            },
        )
        logger.debug(
            "[VoiceWS] voice_turn_completed sent=%s: turn_id=%s playback_id=%s",
            completed_sent,
            context.turn_id,
            context.playback_id,
        )

    def _finalize_voice_turn_state(self, *, turn_id: str, playback_id: str | None) -> None:
        if self._active_voice_turn_id == turn_id:
            self._active_voice_turn_id = None
        if self._active_voice_playback_id == playback_id:
            self._active_voice_playback_id = None
        self._active_voice_cancel_reason = None
        self._active_voice_task = None


__all__ = ["WebSocketVoiceLifecycleMixin"]
