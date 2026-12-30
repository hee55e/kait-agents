"""Session-persistent realtime voice conversation.

A websocket voice turn opens a realtime session, sends one input and closes
it.  That is a request, not a conversation: the provider forgets everything
between turns, so "call-like" realtime speech was impossible on the web.

This module keeps one provider session open for the whole conversation and
carries many responses over it.  Each provider response becomes its own
projected turn (``voice_turn_started`` ... ``voice_turn_completed``) so the
existing chat projection, transcript follow-along and persistence owner are
reused unchanged instead of growing a second display path.

The transport boundary is two callables - ``receive_audio`` for input and
``on_event`` for output - so the whole loop can be exercised against a fake
provider session without a socket or a microphone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException

from ..runtime.call_cost import CallCostMeter
from ..runtime.call_timeline import CallTimeline
from ..runtime.speech_handle import VoiceSpeechHandle
from ..runtime.transcript_synchronizer import TranscriptSynchronizer
from ..runtime.turn_detector import VoiceTurnDetector
from .call_lifecycle import VoiceCallLifecycleMixin
from .realtime import _RealtimeStreamState

logger = logging.getLogger(__name__)

#: Provider events a connected surface must receive.  Provider bookkeeping
#: (buffer committed, session updated, audio done) stays on the server: the
#: chat surface has no use for it, and forwarding it would make the surface
#: treat provider internals as conversation events.
_SURFACE_EVENTS = frozenset(
    {
        "voice_input_transcript",
        "voice_transcript",
        "voice_tts_chunk",
    }
)

#: Audio wire format for a browser realtime session.  OpenAI's GA realtime
#: socket accepts mono pcm16 at 24 kHz; the client resamples its microphone to
#: this rate and plays the same rate back.
REALTIME_WEBSOCKET_AUDIO_FORMAT: dict[str, Any] = {
    "encoding": "pcm16",
    "sampleRateHz": 24000,
    "channels": 1,
}


@dataclass
class _RealtimeConversation:
    """One provider session carrying many responses."""

    session_id: str
    ai_instance_id: str
    capture_id: str | None
    on_event: Callable[[dict[str, Any]], Awaitable[bool | None]]
    state_on_event: Callable[[dict[str, Any]], Awaitable[bool | None]]
    turn_detector: VoiceTurnDetector
    timeline: CallTimeline
    cost_meter: CallCostMeter
    on_turn_complete: Callable[[str, str], Awaitable[None]]
    current: _RealtimeStreamState | None = None
    pending_user_parts: list[str] = field(default_factory=list)

    async def handle(self, event: Any, session: Any) -> bool:
        """Apply one provider event.  Returns False when the session is over."""

        event_type = str(event.event_type or "")
        if event_type == "speech_started":
            return await self._handle_speech_started(event, session)
        if event_type == "response.created":
            await self._open_turn()
        state = self.current
        if state is None:
            if event_type == "input_audio_transcription" and event.transcript is not None:
                await self._buffer_input_transcript(event.transcript)
            return True
        keep_going = await state.handle_event(event, session)
        if event_type == "response_done":
            # The response ended; the session did not.  The state's False
            # return means "stop this receive loop", which for a persistent
            # session is the next response's starting point, not the end.
            await self._close_turn()
            return True
        return keep_going

    async def _handle_speech_started(self, event: Any, session: Any) -> bool:
        state = self.current
        if state is None:
            self.timeline.mark("speech_started")
            return True
        was_speaking = state.speech_handle.speaking
        await state.handle_event(event, session)
        if was_speaking:
            # The user took the floor.  Stop generating as well as playing:
            # the browser flushes its own buffer on this event, and the
            # provider must stop pouring new audio into a reply nobody hears.
            await session.interrupt(reason="barge_in")
            await self.on_event(
                {
                    "event": "voice_barge_in",
                    "data": {
                        "turn_id": state.turn_id,
                        "session_id": self.session_id,
                        "ai_instance_id": self.ai_instance_id,
                        "playback_id": state.playback_id,
                    },
                }
            )
        return True

    async def _open_turn(self) -> None:
        if self.current is not None:
            await self._close_turn()
        turn_id = str(uuid4())
        playback_id = str(uuid4())
        state = _RealtimeStreamState(
            turn_id=turn_id,
            session_id=self.session_id,
            ai_instance_id=self.ai_instance_id,
            playback_id=playback_id,
            on_event=self.state_on_event,
            turn_detector=self.turn_detector,
            speech_handle=VoiceSpeechHandle(turn_id=turn_id, playback_id=playback_id),
            transcript_sync=TranscriptSynchronizer(),
            segment_id=f"{playback_id}:0",
            timeline=self.timeline,
            cost_meter=self.cost_meter,
            on_turn_complete=self.on_turn_complete,
        )
        # Speech transcribed before the response started belongs to this turn.
        user_text = " ".join(part for part in self.pending_user_parts if part).strip()
        state.user_parts.extend(self.pending_user_parts)
        self.pending_user_parts.clear()
        self.current = state
        await self.on_event(
            {
                "event": "voice_turn_started",
                "data": {
                    "turn_id": turn_id,
                    "capture_id": self.capture_id,
                    "session_id": self.session_id,
                    "session_seed": self.session_id,
                    "ai_instance_id": self.ai_instance_id,
                    "playback_id": playback_id,
                    "user_text": user_text,
                    "stt_latency_ms": None,
                },
            }
        )

    async def _close_turn(self) -> None:
        state = self.current
        if state is None:
            return
        self.current = None
        await self.on_event(
            {
                "event": "voice_turn_completed",
                "data": {
                    "turn_id": state.turn_id,
                    "capture_id": self.capture_id,
                    "session_id": self.session_id,
                    "playback_id": state.playback_id,
                },
            }
        )

    async def record_typed_input(self, text: str) -> None:
        """Record a typed message as the user's words for the turn it opens.

        A typed turn never produces an input transcription, so without this
        the projected turn would carry no user text and the surface could not
        draw what the user actually sent.
        """

        cleaned = str(text or "").strip()
        if cleaned:
            self.pending_user_parts.append(cleaned)

    async def _buffer_input_transcript(self, transcript: Any) -> None:
        """Record the user's words when no response is open yet."""

        decision = self.turn_detector.ingest_transcript(
            transcript.text,
            is_final=bool(transcript.is_final),
        )
        if transcript.is_final and decision.transcript:
            self.pending_user_parts.append(decision.transcript)
        await self.on_event(
            {
                "event": "voice_input_transcript",
                "data": {
                    "turn_id": None,
                    "session_id": self.session_id,
                    "ai_instance_id": self.ai_instance_id,
                    "text": decision.transcript,
                    "is_final": bool(transcript.is_final),
                    "reason": decision.reason,
                },
            }
        )

    async def finalize(self) -> None:
        """Settle the last turn when the conversation ends mid-response."""

        state = self.current
        if state is not None:
            await state._persist_turn()
        self.current = None


class VoiceRealtimeSessionMixin(VoiceCallLifecycleMixin):
    """Owns the provider session that outlives a single voice turn."""

    async def build_realtime_conversation_config(
        self,
        *,
        ai_instance_id: str,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve provider, model, voice and instructions for a web session.

        A browser cannot be trusted to name the assistant's identity, and the
        owner already configured provider/model/voice in their voice settings.
        Both come from server-owned state; the client may only override the
        transport-level provider/model/voice, never the instructions.
        """

        from kait_os_main.crud.user.crud_user_executor_config import get_user_config
        from kait_os_main.db_models.cognitive_architecture import AIInstance
        from kait_os_main.services.llm.voice_provider_resolver import get_voice_settings

        from ..core.twilio_entry import resolve_realtime_stt_model

        try:
            ai_uuid = UUID(str(ai_instance_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="ai_instance_id must be a valid UUID") from exc

        async def _load(db: Any) -> tuple[Any, dict[str, Any]]:
            instance = await db.get(AIInstance, ai_uuid)
            config = await get_user_config(db, self.user_id)
            return instance, get_voice_settings(config.custom_settings if config else None)

        if self.db is not None:
            instance, voice_settings = await _load(self.db)
        else:
            async with self._require_unit_of_work().open("voice.realtime_config") as db:
                instance, voice_settings = await _load(db)

        if instance is None or str(instance.user_id) != str(self.user_id):
            raise HTTPException(status_code=404, detail="AI instance not found")

        override = overrides if isinstance(overrides, dict) else {}
        provider_name = str(
            override.get("provider") or voice_settings.get("realtimeProvider") or ""
        ).strip().lower()
        if not provider_name:
            raise HTTPException(status_code=400, detail="Realtime provider is not configured")

        instructions = "\n\n".join(
            part
            for part in (
                str(instance.name or "").strip(),
                str(instance.description or "").strip(),
                str(instance.purpose or "").strip(),
            )
            if part
        )
        return {
            "provider": provider_name,
            "model": override.get("model") or voice_settings.get("realtimeModel"),
            "voice": override.get("voice") or voice_settings.get("realtimeVoice"),
            # The realtime provider transcribes with its own model; the batch
            # STT model name belongs to a different API and would fail here.
            "sttModel": resolve_realtime_stt_model(voice_settings, provider_name),
            "instructions": instructions or None,
        }

    async def stream_realtime_conversation(
        self,
        *,
        session_id: str,
        ai_instance_id: str,
        realtime_config: dict[str, Any],
        receive_audio: Callable[[], Awaitable[bytes | str | None]],
        on_event: Callable[[dict[str, Any]], Awaitable[bool | None]],
        capture_id: str | None = None,
        on_session_ready: Callable[[Any], None] | None = None,
    ) -> None:
        """Run one persistent realtime conversation until input or socket ends."""

        from kait_os_main.services.llm.realtime_service import get_realtime_provider_for_user

        provider_name = str(realtime_config.get("provider") or "").strip().lower()
        if not provider_name:
            raise HTTPException(status_code=400, detail="Realtime provider is required")

        async def _resolve_provider(db: Any) -> Any:
            return await get_realtime_provider_for_user(
                db,
                self.user_id,
                engine_name=provider_name,
                model=realtime_config.get("model"),
                voice=realtime_config.get("voice"),
            )

        if self.db is not None:
            provider = await _resolve_provider(self.db)
        else:
            async with self._require_unit_of_work().open("voice.realtime_provider") as db:
                provider = await _resolve_provider(db)

        session_config = {
            "provider": provider_name,
            "model": realtime_config.get("model"),
            "voice": realtime_config.get("voice"),
            "sttModel": realtime_config.get("sttModel"),
            "audioFormat": dict(REALTIME_WEBSOCKET_AUDIO_FORMAT),
            "turnDetection": {"mode": "provider_realtime", "allowInterruptions": True},
            "metadata": {"instructions": realtime_config.get("instructions")},
        }

        timeline = CallTimeline(path="realtime")
        cost_meter = CallCostMeter(path="realtime")
        conversation = _RealtimeConversation(
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            capture_id=capture_id,
            on_event=on_event,
            state_on_event=self._surface_event_forwarder(on_event),
            turn_detector=VoiceTurnDetector(mode="provider_realtime", allow_interruptions=True),
            timeline=timeline,
            cost_meter=cost_meter,
            on_turn_complete=self._build_call_turn_persister(
                session_id=session_id,
                ai_instance_id=ai_instance_id,
            ),
        )

        cost_meter.start()
        session = await provider.connect(session_config)
        timeline.mark("call_answered")
        if on_session_ready is not None:
            on_session_ready(session)
        try:
            await self._pump_realtime_conversation(
                conversation=conversation,
                session=session,
                receive_audio=receive_audio,
            )
        finally:
            await conversation.finalize()
            timeline.emit_all()
            cost_meter.stop()
            self._emit_call_cost(
                cost_meter,
                session_id=session_id,
                transport="realtime",
            )
            await session.close()

    async def _pump_realtime_conversation(
        self,
        *,
        conversation: _RealtimeConversation,
        session: Any,
        receive_audio: Callable[[], Awaitable[bytes | str | None]],
    ) -> None:
        """Pump input and provider events until either side ends."""

        input_task = asyncio.create_task(
            self._pump_realtime_input(session, receive_audio, conversation)
        )
        event_task = asyncio.create_task(self._pump_realtime_events(conversation, session))
        try:
            done, _pending = await asyncio.wait(
                {input_task, event_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
        finally:
            for task in (input_task, event_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(input_task, event_task, return_exceptions=True)

    async def _pump_realtime_input(
        self,
        session: Any,
        receive_audio: Callable[[], Awaitable[bytes | str | None]],
        conversation: _RealtimeConversation | None = None,
    ) -> None:
        """Forward microphone audio and typed messages into the session."""

        while True:
            item = await receive_audio()
            if item is None:
                return
            if isinstance(item, str):
                if conversation is not None:
                    await conversation.record_typed_input(item)
                await session.send_text(item)
                await session.commit_turn()
            elif item:
                await session.send_audio(item)

    async def _pump_realtime_events(
        self,
        conversation: _RealtimeConversation,
        session: Any,
    ) -> None:
        """Consume provider events, re-entering after every response."""

        while True:
            completed = False
            async for event in session.receive():
                if str(event.event_type or "") == "response_done":
                    completed = True
                if not await conversation.handle(event, session):
                    return
            if not completed:
                # The iterator ended without response_done: the provider
                # socket is gone.  Re-entering would spin on a dead session.
                return

    @staticmethod
    def _surface_event_forwarder(
        on_event: Callable[[dict[str, Any]], Awaitable[bool | None]],
    ) -> Callable[[dict[str, Any]], Awaitable[bool | None]]:
        async def _forward(payload: dict[str, Any]) -> bool | None:
            name = str(payload.get("event") or "")
            if name not in _SURFACE_EVENTS:
                return True
            return await on_event(payload)

        return _forward


__all__ = [
    "REALTIME_WEBSOCKET_AUDIO_FORMAT",
    "VoiceRealtimeSessionMixin",
]
