"""OpenAI Realtime API provider implementation."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from websockets.asyncio.client import connect as ws_connect

from ...base import (
    BaseRealtimeProvider,
    BaseRealtimeSession,
    RealtimeAudioEvent,
    RealtimeSessionConfig,
    RealtimeSessionEvent,
    RealtimeTranscriptEvent,
    coerce_realtime_audio_format,
    coerce_realtime_session_config,
)

_AUDIO_DELTA_EVENT_TYPES = {"response.audio.delta", "response.output_audio.delta"}
_AUDIO_TRANSCRIPT_DELTA_EVENT_TYPES = {
    "response.audio_transcript.delta",
    "response.output_audio_transcript.delta",
}
_AUDIO_DONE_EVENT_TYPES = {"response.audio.done", "response.output_audio.done"}
_TRANSCRIPT_DONE_EVENT_TYPES = {
    "response.audio_transcript.done",
    "response.output_audio_transcript.done",
}
_TERMINAL_RESPONSE_EVENT_TYPES = {"response.done"}
_INTERRUPTION_EVENT_TYPES = {"input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"}
_TRANSCRIPTION_COMPLETED_EVENT_TYPES = {
    "conversation.item.input_audio_transcription.completed",
    "conversation.item.input_audio_transcription.delta",
}


class OpenAIRealtimeSession(BaseRealtimeSession):
    def __init__(
        self,
        *,
        websocket: Any,
        config: RealtimeSessionConfig,
    ) -> None:
        self._ws = websocket
        self._config = config
        self._audio_buffer_dirty = False
        self._text_pending = False
        self._closed = False
        self._response_created = False
        #: True between ``response.created`` and its terminal event.  Needed
        #: because barge-in fires on caller speech, which can arrive after the
        #: previous response already finished.
        self._response_active = False
        self._transcript_buffer = ""
        self._output_segment_index = 0

    async def send_audio(self, audio: bytes, **kwargs: Any) -> None:
        if self._closed or not audio:
            return
        await self._send_event(
            {
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(bytes(audio)).decode("ascii"),
            }
        )
        self._audio_buffer_dirty = True

    async def send_text(self, text: str, **kwargs: Any) -> None:
        normalized = str(text or "").strip()
        if self._closed or not normalized:
            return
        await self._send_event(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": normalized}],
                },
            }
        )

        self._text_pending = True

    async def interrupt(self, *, reason: str | None = None) -> None:
        if self._closed:
            return
        if not self._response_active:
            # Cancelling a response that already finished makes the provider
            # answer with ``response_cancel_not_active``.  Nothing is being
            # generated, so there is nothing to stop and nothing to report.
            return
        await self._send_event({"type": "response.cancel"})

    async def commit_turn(self) -> None:
        if self._closed:
            return
        mode = self._config.turn_detection.mode if self._config.turn_detection else None
        automatic_audio_turn = mode in {"provider_realtime", "server_vad", "semantic_vad"}
        if self._audio_buffer_dirty:
            if not automatic_audio_turn:
                await self._send_event({"type": "input_audio_buffer.commit"})
            self._audio_buffer_dirty = False
        if automatic_audio_turn and not self._text_pending:
            return  # VAD owns audio turns even after its commit acknowledgment.
        await self._send_event({"type": "response.create"})
        self._text_pending = False
        self._response_created = True

    def receive(self) -> AsyncIterator[RealtimeSessionEvent]:
        async def _iterator() -> AsyncIterator[RealtimeSessionEvent]:
            while not self._closed:
                raw = await self._ws.recv()
                if raw is None:
                    break
                payload = json.loads(raw) if isinstance(raw, str) else raw
                event = self._normalize_server_event(payload)
                if event is None:
                    continue
                yield event
                if event.event_type == "response_done":
                    break  # End this receive iterator, not the reusable socket/session.

        return _iterator()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._ws.close()

    async def _send_event(self, payload: dict[str, Any]) -> None:
        await self._ws.send(json.dumps(payload, ensure_ascii=False))

    def _normalize_server_event(self, payload: dict[str, Any]) -> RealtimeSessionEvent | None:
        event_type = str(payload.get("type") or "")
        if not event_type:
            return None

        if event_type == "response.created":
            self._response_active = True
            self._transcript_buffer = ""
            self._output_segment_index = 0
        if event_type == "input_audio_buffer.committed":
            self._audio_buffer_dirty = False
        if event_type == "conversation.item.input_audio_transcription.failed":
            raise RuntimeError(f"OpenAI Realtime input transcription failed: {payload.get('error')}")
        if event_type == "session.created":
            return RealtimeSessionEvent(event_type="session_created", metadata={"session": payload.get("session")}, raw_event=payload)
        if event_type == "session.updated":
            return RealtimeSessionEvent(event_type="session_updated", metadata={"session": payload.get("session")}, raw_event=payload)
        if event_type in _INTERRUPTION_EVENT_TYPES:
            suffix = event_type.split(".")[-1]
            return RealtimeSessionEvent(event_type=suffix, metadata=payload, raw_event=payload)
        if event_type == "input_audio_buffer.timeout_triggered":
            return RealtimeSessionEvent(event_type="timeout_triggered", metadata=payload, raw_event=payload)
        if event_type in _AUDIO_DELTA_EVENT_TYPES:
            audio_bytes = base64.b64decode(str(payload.get("delta") or "") or b"", validate=True)
            return RealtimeSessionEvent(
                event_type="response_audio",
                audio=RealtimeAudioEvent(audio=audio_bytes, format=coerce_realtime_audio_format(self._config.audio_format)),
                metadata={"provider_event_type": event_type},
                raw_event=payload,
            )
        if event_type in _AUDIO_DONE_EVENT_TYPES:
            self._output_segment_index += 1
            return RealtimeSessionEvent(event_type="response_audio_done", metadata={"provider_event_type": event_type}, raw_event=payload)
        if event_type in _AUDIO_TRANSCRIPT_DELTA_EVENT_TYPES:
            delta = str(payload.get("delta") or "")
            self._transcript_buffer += delta
            return RealtimeSessionEvent(
                event_type="response_audio_transcript",
                transcript=RealtimeTranscriptEvent(role="assistant", text=self._transcript_buffer, is_final=False),
                metadata={"delta": delta, "provider_event_type": event_type},
                raw_event=payload,
            )
        if event_type in _TRANSCRIPT_DONE_EVENT_TYPES:
            final_text = str(payload.get("transcript") or self._transcript_buffer)
            return RealtimeSessionEvent(
                event_type="response_audio_transcript_done",
                transcript=RealtimeTranscriptEvent(role="assistant", text=final_text, is_final=True),
                metadata={"provider_event_type": event_type},
                raw_event=payload,
            )
        if event_type in _TRANSCRIPTION_COMPLETED_EVENT_TYPES:
            transcript_text = str(payload.get("transcript") or payload.get("delta") or "")
            return RealtimeSessionEvent(
                event_type="input_audio_transcription",
                transcript=RealtimeTranscriptEvent(
                    role="user",
                    text=transcript_text,
                    is_final=event_type.endswith(".completed"),
                ),
                metadata={"provider_event_type": event_type},
                raw_event=payload,
            )
        if event_type in _TERMINAL_RESPONSE_EVENT_TYPES:
            response = payload.get("response") or {}
            self._response_created = False
            self._response_active = False
            self._transcript_buffer = ""
            if response.get("status") in {"failed", "incomplete"}:
                raise RuntimeError(f"OpenAI Realtime response {response['status']}: {response.get('status_details')}")
            return RealtimeSessionEvent(event_type="response_done", metadata=payload, raw_event=payload)
        if event_type == "error":
            error = payload.get("error")
            code = str((error or {}).get("code") or "") if isinstance(error, dict) else ""
            if code == "response_cancel_not_active":
                # The response finished between our cancel and its arrival.
                # The caller's barge-in already silenced playout, so this race
                # is benign and must not end the call.
                self._response_active = False
                return None
            raise RuntimeError(f"OpenAI Realtime error: {payload.get('error')}")

        return RealtimeSessionEvent(event_type=event_type, metadata=payload, raw_event=payload)


class OpenAIRealtimeProvider(BaseRealtimeProvider):
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-realtime",
        voice: str | None = None,
        websocket_url: str = "wss://api.openai.com/v1/realtime",
        beta_header: str | None = None,
        open_timeout: float = 10.0,
        ping_interval: float = 20.0,
        ping_timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.voice = voice
        self.websocket_url = websocket_url.rstrip("?")
        # beta_header remains accepted for saved constructor compatibility only.
        # The removed Beta interface must never be requested.
        self.open_timeout = float(open_timeout)
        self.ping_interval = float(ping_interval)
        self.ping_timeout = float(ping_timeout)

    async def connect(
        self,
        config: RealtimeSessionConfig | dict[str, Any],
        **kwargs: Any,
    ) -> BaseRealtimeSession:
        session_config = coerce_realtime_session_config(config).model_copy(deep=True)
        audio_format = session_config.audio_format
        # Default locally to GA's wire rate without mutating the shared 16kHz base
        # contract. Explicit unsupported rates fail; no audio is resampled/relabelled.
        if "sample_rate_hz" not in audio_format.model_fields_set:
            audio_format.sample_rate_hz = 24000 if audio_format.encoding == "pcm16" else 8000
        audio_format.mime_type = {"pcm16": "audio/pcm", "g711_ulaw": "audio/pcmu", "g711_alaw": "audio/pcma"}.get(audio_format.encoding, audio_format.mime_type)
        update = self._build_session_update_event(session_config, **kwargs)
        model = str(session_config.model or self.model).strip() or self.model
        websocket_url = f"{self.websocket_url}?model={quote(model, safe='')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
        }
        websocket = await ws_connect(
            websocket_url,
            additional_headers=headers,
            open_timeout=self.open_timeout,
            ping_interval=self.ping_interval,
            ping_timeout=self.ping_timeout,
        )
        session = OpenAIRealtimeSession(websocket=websocket, config=session_config)
        try:
            await session._send_event(update)
        except BaseException:
            try:
                await asyncio.wait_for(session.close(), timeout=5.0)
            except BaseException:
                pass  # Keep the original setup failure/cancellation authoritative.
            raise
        return session

    def _build_session_update_event(self, config: RealtimeSessionConfig, **kwargs: Any) -> dict[str, Any]:
        audio_format = coerce_realtime_audio_format(config.audio_format)
        formats = {
            "pcm16": ({"type": "audio/pcm", "rate": 24000}, 24000),
            "g711_ulaw": ({"type": "audio/pcmu"}, 8000),
            "g711_alaw": ({"type": "audio/pcma"}, 8000),
        }
        if audio_format.encoding not in formats:
            raise ValueError(f"Unsupported OpenAI Realtime audio encoding: {audio_format.encoding}")
        wire_format, rate = formats[audio_format.encoding]
        if audio_format.channels != 1 or audio_format.sample_rate_hz != rate:
            raise ValueError(f"OpenAI Realtime audio requires mono {rate}Hz for {audio_format.encoding}; resample upstream")
        mode = str(config.turn_detection.mode or "manual") if config.turn_detection else "manual"
        if mode not in {"manual", "provider_realtime", "server_vad", "semantic_vad"}:
            raise ValueError(f"Unsupported OpenAI Realtime turn detection: {mode}")
        turn_detection = None
        if mode != "manual":
            turn_detection = {"type": "server_vad" if mode == "provider_realtime" else mode, "create_response": True}
            if config.turn_detection.allow_interruptions is not None:
                turn_detection["interrupt_response"] = config.turn_detection.allow_interruptions
        audio_input: dict[str, Any] = {"format": dict(wire_format), "turn_detection": turn_detection}
        if config.stt_model:
            audio_input["transcription"] = {"model": str(config.stt_model)}
        session: dict[str, Any] = {
            "type": "realtime",
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_input,
                "output": {"format": dict(wire_format), "voice": str(config.voice or self.voice or "alloy")},
            },
        }
        metadata = dict(config.metadata or {})
        if metadata.get("instructions"):
            session["instructions"] = str(metadata["instructions"])
        return {"type": "session.update", "session": session}
