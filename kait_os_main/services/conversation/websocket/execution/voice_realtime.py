"""Websocket entry points for a session-persistent realtime conversation.

A turn-based voice turn opens its socket, sends one input and closes it.  A
realtime conversation keeps one socket and one provider session open for as
long as the user talks, so the protocol needs a small lifecycle of its own:

    voice_realtime_start  -> server opens the provider session, replies
                             ``voice_realtime_started``
    voice_realtime_audio  -> microphone pcm16 frames, appended as they arrive
    voice_realtime_text   -> typed input, answered in the same session
    voice_realtime_stop   -> end the conversation

The conversation task is stored in the service's active voice task slot so the
existing shutdown and preemption paths already stop it.  Interrupt is the one
place that must not: barge-in cancels a response, not the conversation.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any
from uuid import uuid4

from fastapi import WebSocket

from kait_os_main.core.common.observability.voice import normalize_voice_correlation_id
from kait_os_main.services.conversation.voice import VoiceService

logger = logging.getLogger(__name__)

#: How long a stop request waits for the provider session to settle its last
#: response before the task is cancelled outright.
REALTIME_STOP_DRAIN_SECONDS = 5.0


class WebSocketVoiceRealtimeMixin:
    async def handle_voice_realtime_start(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        if not await self._enforce_rate_limit(websocket):
            return
        ai_instance_id_raw = payload.get("ai_instance_id")
        if not ai_instance_id_raw:
            await self._ws_send_json(
                websocket,
                {"event": "voice_error", "data": {"message": "ai_instance_id is required"}},
            )
            return
        if self._realtime_conversation_active:
            await self._stop_realtime_conversation(websocket, notify=False)

        turn_id = str(uuid4())
        try:
            capture_id = normalize_voice_correlation_id(payload.get("capture_id"), field_name="capture_id")
        except ValueError as exc:
            await self._ws_send_json(
                websocket, {"event": "voice_error", "data": {"turn_id": turn_id, "message": str(exc)}}
            )
            return

        resolved_session = await self._resolve_voice_session(
            websocket=websocket, payload=payload, turn_id=turn_id
        )
        if resolved_session is None:
            return
        session_id, _session_seed = resolved_session

        voice_service = VoiceService(db=None, user=self.current_user)  # type: ignore[arg-type]
        try:
            realtime_config = await voice_service.build_realtime_conversation_config(
                ai_instance_id=str(ai_instance_id_raw),
                overrides=payload.get("realtime") if isinstance(payload.get("realtime"), dict) else None,
            )
        except Exception as exc:
            await self._ws_send_json(
                websocket,
                {"event": "voice_error", "data": {"turn_id": turn_id, "message": str(exc)}},
            )
            return

        started = await self._ws_send_json(
            websocket,
            {
                "event": "voice_realtime_started",
                "data": {
                    "turn_id": turn_id,
                    "capture_id": capture_id,
                    "session_id": str(session_id),
                    "session_seed": str(session_id),
                    "ai_instance_id": str(ai_instance_id_raw),
                    "provider": realtime_config.get("provider"),
                    "model": realtime_config.get("model"),
                    "audio_format": {"encoding": "pcm16", "sample_rate_hz": 24000, "channels": 1},
                },
            },
        )
        if not started:
            return

        # One queue per conversation.  The task keeps its own reference so a
        # restart cannot feed the previous conversation's audio to the new one.
        input_queue: asyncio.Queue = asyncio.Queue()
        self._realtime_input_queue = input_queue
        self._realtime_conversation_active = True
        self._realtime_provider_session = None
        self._active_voice_task = asyncio.create_task(
            self._run_realtime_conversation(
                websocket=websocket,
                input_queue=input_queue,
                session_id=str(session_id),
                ai_instance_id=str(ai_instance_id_raw),
                capture_id=capture_id,
                realtime_config=realtime_config,
            )
        )

    async def handle_voice_realtime_audio(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        queue = self._realtime_input_queue
        if not self._realtime_conversation_active or queue is None:
            return
        raw = payload.get("audio_base64")
        if not isinstance(raw, str) or not raw:
            return
        try:
            audio = base64.b64decode(raw)
        except Exception:
            await self._ws_send_json(
                websocket, {"event": "voice_error", "data": {"message": "Invalid realtime audio payload"}}
            )
            return
        if audio:
            queue.put_nowait(audio)

    async def handle_voice_realtime_text(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        queue = self._realtime_input_queue
        if not self._realtime_conversation_active or queue is None:
            return
        text = str(payload.get("text") or "").strip()
        if text:
            queue.put_nowait(text)

    async def handle_voice_realtime_stop(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        await self._stop_realtime_conversation(websocket)

    async def _stop_realtime_conversation(self, websocket: WebSocket | None, *, notify: bool = True) -> None:
        queue = self._realtime_input_queue
        task = self._active_voice_task
        # Closing the conversation is the owner's decision, so the task must not
        # also announce an end when it settles.
        self._realtime_conversation_active = False
        if queue is not None:
            queue.put_nowait(None)
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=REALTIME_STOP_DRAIN_SECONDS)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await asyncio.wait_for(task, timeout=1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass
            except Exception as exc:
                logger.debug("[VoiceWS] realtime conversation ended with error: %s", exc)
        self._realtime_input_queue = None
        self._realtime_provider_session = None
        if self._active_voice_task is task:
            self._active_voice_task = None
        if notify and websocket is not None:
            await self._ws_send_json(websocket, {"event": "voice_realtime_stopped", "data": {}})

    async def _run_realtime_conversation(
        self,
        *,
        websocket: WebSocket,
        input_queue: asyncio.Queue,
        session_id: str,
        ai_instance_id: str,
        capture_id: str | None,
        realtime_config: dict[str, Any],
    ) -> None:
        connection_open = True
        voice_service = VoiceService(db=None, user=self.current_user)  # type: ignore[arg-type]

        async def _on_event(event_payload: dict[str, Any]) -> bool:
            nonlocal connection_open
            if not connection_open:
                return False
            sent = await self._forward_realtime_conversation_event(
                websocket=websocket,
                event_payload=event_payload,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                capture_id=capture_id,
            )
            if not sent:
                connection_open = False
            return sent

        async def _receive_audio() -> bytes | str | None:
            return await input_queue.get()

        def _bind_session(session: Any) -> None:
            self._realtime_provider_session = session

        try:
            await voice_service.stream_realtime_conversation(
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                realtime_config=realtime_config,
                receive_audio=_receive_audio,
                on_event=_on_event,
                capture_id=capture_id,
                on_session_ready=_bind_session,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[VoiceWS] realtime conversation failed: %s", exc, exc_info=True)
            await self._ws_send_json(
                websocket,
                {"event": "voice_error", "data": {"session_id": session_id, "message": str(exc)}},
            )
        finally:
            owned_end = self._realtime_conversation_active
            if self._active_voice_task is asyncio.current_task():
                self._active_voice_task = None
            if self._realtime_input_queue is input_queue:
                self._realtime_conversation_active = False
                self._realtime_input_queue = None
                self._realtime_provider_session = None
            if owned_end and connection_open:
                await self._ws_send_json(websocket, {"event": "voice_realtime_stopped", "data": {}})

    async def _forward_realtime_conversation_event(
        self,
        *,
        websocket: WebSocket,
        event_payload: dict[str, Any],
        session_id: str,
        ai_instance_id: str,
        capture_id: str | None,
    ) -> bool:
        event_name = str(event_payload.get("event") or "")
        if not event_name:
            return True
        raw_data = event_payload.get("data")
        event_data: dict[str, Any] = raw_data.copy() if isinstance(raw_data, dict) else {}
        if raw_data is not None and not isinstance(raw_data, dict):
            event_data["payload"] = raw_data

        payload_bytes = event_data.pop("payload_bytes", None)
        if isinstance(payload_bytes, (bytes, bytearray)):
            event_data["payload_base64"] = base64.b64encode(bytes(payload_bytes)).decode("ascii")

        event_data.setdefault("capture_id", capture_id)
        event_data.setdefault("session_id", session_id)
        event_data.setdefault("ai_instance_id", ai_instance_id)
        return await self._ws_send_json(websocket, {"event": event_name, "data": event_data})


__all__ = ["REALTIME_STOP_DRAIN_SECONDS", "WebSocketVoiceRealtimeMixin"]
