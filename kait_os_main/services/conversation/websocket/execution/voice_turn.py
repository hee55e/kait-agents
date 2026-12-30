"""Websocket voice turn execution flow mixin."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, WebSocket

from kait_os_main.core.common.observability.voice import normalize_voice_correlation_id, voice_observation_scope
from kait_os_main.services.conversation.session_seed_service import (
    SessionSeedResolutionError,
    get_session_seed_service,
)
from kait_os_main.services.conversation.voice import VoiceService

from .voice_lifecycle import WebSocketVoiceLifecycleMixin
from .voice_types import VoiceTurnContext

logger = logging.getLogger(__name__)
class WebSocketVoiceTurnMixin(WebSocketVoiceLifecycleMixin):
    async def handle_voice_turn(self, websocket: WebSocket, payload: dict[str, Any]):
        if not await self._enforce_rate_limit(websocket):
            return
        ai_instance_id_raw = payload.get("ai_instance_id")
        if not ai_instance_id_raw:
            await self._ws_send_json(websocket, {"event": "voice_error", "data": {"message": "ai_instance_id is required"}})
            return
        try:
            turn_id = normalize_voice_correlation_id(payload.get("turn_id"), field_name="turn_id") or str(uuid4())
            capture_id = normalize_voice_correlation_id(payload.get("capture_id"), field_name="capture_id")
        except ValueError as exc:
            turn_id = str(uuid4())
            await self._ws_send_json(websocket, {"event": "voice_error", "data": {"turn_id": turn_id, "message": str(exc)}})
            return
        await self._cancel_active_voice_task(reason="preempted")
        accepted = await self._ws_send_json(
            websocket,
            {
                "event": "voice_turn_accepted",
                "data": {"turn_id": turn_id, "capture_id": capture_id},
            },
        )
        if not accepted:
            return
        self._active_voice_turn_id = turn_id
        self._active_voice_task = asyncio.create_task(
            self._run_voice_turn(
                websocket=websocket,
                payload=payload,
                turn_id=turn_id,
                ai_instance_id_raw=ai_instance_id_raw,
                capture_id=capture_id,
            )
        )

    async def _run_voice_turn(
        self,
        *,
        websocket: WebSocket,
        payload: dict[str, Any],
        turn_id: str,
        ai_instance_id_raw: Any,
        capture_id: str | None,
    ) -> None:
        playback_id = str(uuid4())
        context: VoiceTurnContext | None = None
        connection_open = True
        turn_started_at = time.perf_counter()

        # VoiceService resolves STT/TTS/turn DB needs through bounded UoW phases;
        # realtime/provider/audio transport waits must not retain a DB session.
        voice_service = VoiceService(db=None, user=self.current_user)  # type: ignore[arg-type]
        try:
            if self._is_realtime_voice_payload(payload):
                context = await self._prepare_realtime_voice_turn_context(
                    websocket=websocket,
                    payload=payload,
                    turn_id=turn_id,
                    ai_instance_id_raw=ai_instance_id_raw,
                    capture_id=capture_id,
                    playback_id=playback_id,
                    turn_started_at=turn_started_at,
                )
            else:
                context = await self._prepare_voice_turn_context(
                    websocket=websocket,
                    payload=payload,
                    voice_service=voice_service,
                    turn_id=turn_id,
                    ai_instance_id_raw=ai_instance_id_raw,
                    capture_id=capture_id,
                    playback_id=playback_id,
                    turn_started_at=turn_started_at,
                )
            if context is None:
                return

            playback_id = context.playback_id
            self._active_voice_playback_id = playback_id

            started = await self._send_voice_turn_started(websocket=websocket, context=context)
            if not started:
                logger.warning(
                    "[VoiceWS] voice_turn_started send failed (socket closed): turn_id=%s session_id=%s",
                    context.turn_id,
                    context.session_id,
                )
                return

            if self._is_realtime_voice_payload(payload):
                connection_open = await self._stream_voice_realtime(
                    websocket=websocket,
                    voice_service=voice_service,
                    context=context,
                    payload=payload,
                )
            else:
                tts_config = payload.get("tts_config") or {}
                connection_open = await self._stream_voice_tts_chunks(
                    websocket=websocket,
                    voice_service=voice_service,
                    context=context,
                    tts_config=tts_config,
                    payload_metadata=payload.get("metadata"),
                )
            if not connection_open:
                logger.debug(
                    "[VoiceWS] connection closed during TTS streaming: turn_id=%s playback_id=%s",
                    context.turn_id,
                    context.playback_id,
                )
                return

            await self._send_voice_turn_completed(websocket=websocket, context=context)
        except asyncio.CancelledError:
            await self._handle_voice_turn_cancelled(
                websocket=websocket,
                turn_id=turn_id,
                playback_id=playback_id,
                context=context,
            )
            raise
        except Exception as exc:
            await self._handle_voice_turn_failed(
                websocket=websocket,
                turn_id=turn_id,
                playback_id=playback_id,
                context=context,
                error=exc,
            )
        finally:
            self._finalize_voice_turn_state(turn_id=turn_id, playback_id=playback_id)

    async def _prepare_voice_turn_context(
        self,
        *,
        websocket: WebSocket,
        payload: dict[str, Any],
        voice_service: VoiceService,
        turn_id: str,
        ai_instance_id_raw: Any,
        capture_id: str | None,
        playback_id: str,
        turn_started_at: float,
    ) -> VoiceTurnContext | None:
        attachments = self._normalize_voice_attachments(payload.get("attachments"))
        resolved_session = await self._resolve_voice_session(websocket=websocket, payload=payload, turn_id=turn_id)
        if resolved_session is None:
            return None
        session_id, session_seed = resolved_session

        ai_instance_id = UUID(str(ai_instance_id_raw))
        await voice_service.register_playback_binding(
            playback_id=playback_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=voice_service.user_id,
            capture_id=capture_id,
            turn_id=turn_id,
            transport="websocket",
        )
        with voice_observation_scope(
            capture_id=capture_id,
            turn_id=turn_id,
            playback_id=playback_id,
            transport="websocket",
            user_id=str(voice_service.user_id),
            session_id=str(session_id),
            ai_instance_id=str(ai_instance_id),
            attempt_started_monotonic_ns=int(turn_started_at * 1_000_000_000),
            fields={"voice_pipeline": "conversation_tts"},
        ):
            user_text, stt_latency_ms = await self._resolve_voice_user_text(
                payload=payload,
                voice_service=voice_service,
            )
        if not user_text:
            await self._ws_send_json(
                websocket,
                {"event": "voice_error", "data": {"turn_id": turn_id, "message": "No transcribed text"}},
            )
            return None

        return VoiceTurnContext(
            turn_id=turn_id,
            capture_id=capture_id,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            session_seed=session_seed,
            user_text=user_text,
            attachments=attachments,
            stt_latency_ms=stt_latency_ms,
            playback_id=playback_id,
            turn_started_at=turn_started_at,
        )

    async def _prepare_realtime_voice_turn_context(
        self,
        *,
        websocket: WebSocket,
        payload: dict[str, Any],
        turn_id: str,
        ai_instance_id_raw: Any,
        capture_id: str | None,
        playback_id: str,
        turn_started_at: float,
    ) -> VoiceTurnContext | None:
        attachments = self._normalize_voice_attachments(payload.get("attachments"))
        resolved_session = await self._resolve_voice_session(websocket=websocket, payload=payload, turn_id=turn_id)
        if resolved_session is None:
            return None
        session_id, session_seed = resolved_session
        ai_instance_id = UUID(str(ai_instance_id_raw))
        if self.current_user_id is None:
            return None
        await VoiceService.register_playback_binding(
            playback_id=playback_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            user_id=self.current_user_id,
            capture_id=capture_id,
            turn_id=turn_id,
            transport="websocket",
        )
        user_text = str(payload.get("user_message") or "").strip()
        return VoiceTurnContext(
            turn_id=turn_id,
            capture_id=capture_id,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            session_seed=session_seed,
            user_text=user_text,
            attachments=attachments,
            stt_latency_ms=None,
            playback_id=playback_id,
            turn_started_at=turn_started_at,
        )

    async def _resolve_voice_user_text(
        self,
        *,
        payload: dict[str, Any],
        voice_service: VoiceService,
    ) -> tuple[str, float | None]:
        user_text = (payload.get("user_message") or "").strip()
        if user_text:
            return user_text, None

        if not payload.get("audio_base64"):
            return "", None

        audio_bytes = self._decode_audio_payload(str(payload.get("audio_base64")))
        stt_config = payload.get("stt_config") or {}

        stt_start = time.perf_counter()
        stt_result = await voice_service.transcribe_audio(
            audio_bytes,
            audio_format=str(payload.get("format") or "webm"),
            stt_engine=stt_config.get("engine"),
            stt_api_key=stt_config.get("apiKey"),
            stt_base_url=stt_config.get("baseUrl"),
            stt_model=stt_config.get("model"),
            stt_language=stt_config.get("language"),
            stt_prompt=stt_config.get("prompt"),
            stt_task=stt_config.get("task"),
        )
        stt_latency_ms = (time.perf_counter() - stt_start) * 1000

        return (stt_result.get("text") or "").strip(), stt_latency_ms

    async def _resolve_voice_session(
        self,
        *,
        websocket: WebSocket,
        payload: dict[str, Any],
        turn_id: str,
    ) -> tuple[UUID, UUID] | None:
        try:
            session_id = self._parse_optional_uuid(payload.get("session_id"), "session_id")
            session_seed = self._parse_optional_uuid(payload.get("session_seed"), "session_seed")
        except ValueError as exc:
            await self._ws_send_json(websocket, {"event": "voice_error", "data": {"turn_id": turn_id, "message": str(exc)}})
            return None

        if self.current_user_id is None:
            await self._ws_send_json(
                websocket,
                {"event": "voice_error", "data": {"turn_id": turn_id, "message": "Failed to resolve user id"}},
            )
            return None

        try:
            resolved_session_id = await get_session_seed_service().resolve_session_id(
                owner_id=self.current_user_id,
                session_id=session_id,
                session_seed=session_seed,
            )
        except SessionSeedResolutionError as exc:
            await self._ws_send_json(websocket, {"event": "voice_error", "data": {"turn_id": turn_id, "message": str(exc)}})
            return None

        resolved_seed = session_seed or resolved_session_id
        return resolved_session_id, resolved_seed

    async def _stream_voice_tts_chunks(
        self,
        *,
        websocket: WebSocket,
        voice_service: VoiceService,
        context: VoiceTurnContext,
        tts_config: dict[str, Any],
        payload_metadata: Any = None,
    ) -> bool:
        connection_open = True
        background_tasks = BackgroundTasks()

        turn_request = self._build_voice_turn_request(
            context=context,
            payload_metadata=payload_metadata,
        )

        async def _forward_stream_event(event_payload: dict[str, Any]) -> None:
            nonlocal connection_open
            if not connection_open:
                return
            event_name = str(event_payload.get("event") or "")
            if not event_name:
                return

            raw_data = event_payload.get("data")
            event_data: dict[str, Any] = raw_data.copy() if isinstance(raw_data, dict) else {}
            if raw_data is not None and not isinstance(raw_data, dict):
                event_data["payload"] = raw_data

            event_data.setdefault("turn_id", context.turn_id)
            event_data.setdefault("capture_id", context.capture_id)
            event_data.setdefault("session_id", str(context.session_id))
            event_data.setdefault("ai_instance_id", str(context.ai_instance_id))
            event_data.setdefault("playback_id", context.playback_id)

            sent = await self._ws_send_json(websocket, {"event": event_name, "data": event_data})
            if not sent:
                connection_open = False

        async for chunk in voice_service.stream_with_tts(
            request=turn_request,
            background_tasks=background_tasks,
            playback_id=context.playback_id,
            transport="websocket",
            capture_id=context.capture_id,
            turn_id=context.turn_id,
            interrupt_mode="save",
            stt_latency_ms=context.stt_latency_ms,
            turn_started_at=context.turn_started_at,
            tts_engine_name=tts_config.get("engine"),
            tts_voice_name=tts_config.get("voice"),
            tts_api_key=tts_config.get("apiKey"),
            tts_base_url=tts_config.get("baseUrl"),
            tts_model=tts_config.get("model"),
            on_stream_event=_forward_stream_event,
        ):
            if not connection_open:
                break

            sent = await self._ws_send_json(
                websocket,
                {
                    "event": "voice_tts_chunk",
                    "data": {
                        "turn_id": context.turn_id,
                        "capture_id": context.capture_id,
                        "session_id": str(context.session_id),
                        "playback_id": context.playback_id,
                        "payload_base64": base64.b64encode(chunk).decode("ascii"),
                    },
                },
            )
            if not sent:
                connection_open = False
                break

        return connection_open

    async def _stream_voice_realtime(
        self,
        *,
        websocket: WebSocket,
        voice_service: VoiceService,
        context: VoiceTurnContext,
        payload: dict[str, Any],
    ) -> bool:
        connection_open = True

        async def _forward_realtime_event(event_payload: dict[str, Any]) -> bool:
            nonlocal connection_open
            if not connection_open:
                return False

            event_name = str(event_payload.get("event") or "")
            raw_data = event_payload.get("data")
            event_data: dict[str, Any] = raw_data.copy() if isinstance(raw_data, dict) else {}
            if raw_data is not None and not isinstance(raw_data, dict):
                event_data["payload"] = raw_data

            payload_bytes = event_data.pop("payload_bytes", None)
            if isinstance(payload_bytes, (bytes, bytearray)):
                event_data["payload_base64"] = base64.b64encode(bytes(payload_bytes)).decode("ascii")

            event_data.setdefault("turn_id", context.turn_id)
            event_data.setdefault("capture_id", context.capture_id)
            event_data.setdefault("session_id", str(context.session_id))
            event_data.setdefault("ai_instance_id", str(context.ai_instance_id))
            event_data.setdefault("playback_id", context.playback_id)

            sent = await self._ws_send_json(websocket, {"event": event_name, "data": event_data})
            if not sent:
                connection_open = False
                return False
            return True

        await voice_service.stream_realtime_session(
            turn_id=context.turn_id,
            session_id=str(context.session_id),
            ai_instance_id=str(context.ai_instance_id),
            playback_id=context.playback_id,
            capture_id=context.capture_id,
            payload=payload,
            on_event=_forward_realtime_event,
        )
        return connection_open

    @staticmethod
    def _is_realtime_voice_payload(payload: dict[str, Any]) -> bool:
        candidate = payload.get("realtime") or payload.get("realtime_config")
        return isinstance(candidate, dict) and bool(candidate.get("provider"))


__all__ = ["WebSocketVoiceTurnMixin"]
