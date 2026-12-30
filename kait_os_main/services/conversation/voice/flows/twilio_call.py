"""Drive a real phone call over Twilio Media Streams.

Twilio terminates the PSTN leg and hands us the call audio as mu-law frames over
a WebSocket.  Our realtime session speaks that exact format natively, so this
module is a bridge and not a transcoder: caller frames go in, agent audio comes
out, and nothing is resampled.

Two obligations are not about audio and are inherited rather than reimplemented:
the turn must survive the hang-up and the call must be measurable afterwards
(``VoiceCallLifecycleMixin``).  Barge-in is Twilio's ``clear`` frame — stopping
our own synthesis is not enough, because Twilio keeps playing what it already
buffered.  Twilio performs no server-side VAD, so the provider's ``speech_started``
is what tells us the caller took the floor.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.observability.voice import (
    get_voice_observation_context,
    voice_observation_scope,
)

from ..runtime.call_cost import CallCostMeter
from ..runtime.call_timeline import CallTimeline
from ..runtime.twilio_media import (
    EVENT_CONNECTED,
    EVENT_MARK,
    EVENT_MEDIA,
    EVENT_START,
    EVENT_STOP,
    TwilioStreamStart,
    build_clear_frame,
    build_media_frame,
    decode_media_payload,
    parse_start,
)
from .call_lifecycle import VoiceCallLifecycleMixin

logger = logging.getLogger(__name__)

#: How long an in-flight response may finish after the caller hangs up.
AGENT_DRAIN_SECONDS = 2.0

#: Twilio's wire format, expressed as the provider's session config.
TWILIO_AUDIO_FORMAT: dict[str, Any] = {
    "encoding": "g711_ulaw",
    "sampleRateHz": 8000,
    "channels": 1,
}


@dataclass
class _TwilioCallState:
    """Everything one live call needs to stay coherent across both pumps."""

    stream_sid: str = ""
    call_sid: str = ""
    turn_id: str = ""
    session_id: str = ""
    ai_instance_id: str = ""
    timeline: CallTimeline | None = None
    cost_meter: CallCostMeter | None = None
    #: Caller speech for the current turn, assembled from final transcripts only.
    user_parts: list[str] = field(default_factory=list)
    #: What the caller has actually heard so far, not what the model generated.
    spoken_text: str = ""
    #: Full generated text for a response the provider positively completed.
    full_text: str = ""
    interrupted: bool = False
    response_completed: bool = False
    #: True once any audio for the current response reached Twilio.  Barge-in
    #: must key on this and not on the transcript: audio deltas arrive before
    #: their transcript, so a transcript guard leaves the first seconds of a
    #: reply playing out of a buffer nobody cleared.
    response_audio_played: bool = False
    turn_persisted: bool = False
    caller_audio_bytes: int = 0
    agent_audio_bytes: int = 0
    marks_seen: list[str] = field(default_factory=list)
    on_turn_complete: Callable[[str, str], Awaitable[None]] | None = None
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    #: Which response this call is on.  A call runs several, and a mark keeps
    #: only its first occurrence, so response-scoped hops need the index to
    #: avoid pairing one response's start with a later response's audio.
    response_index: int = 0

    def _mark(self, name: str, *, per_response: bool = False) -> None:
        if self.timeline is not None:
            self.timeline.mark(
                name, turn=self.response_index if per_response else None
            )

    async def _persist_turn(self) -> None:
        """Hand one call turn to the session transcript owner.

        A phone call has no connected surface, so projection alone is not
        persistence.  Which text is authoritative is decided by completion, not
        by the interrupt flag: a hang-up produces no ``response_done`` at all, so
        the flag alone would let an unheard reply be stored in full.
        """

        if self.turn_persisted or self.on_turn_complete is None:
            return
        user_text = " ".join(part for part in self.user_parts if part).strip()
        if self.response_completed:
            assistant_text = str(self.full_text or self.spoken_text or "").strip()
        else:
            assistant_text = str(self.spoken_text or "").strip()
        if not user_text and not assistant_text:
            return
        self.turn_persisted = True
        self.user_parts.clear()
        await self.on_turn_complete(user_text, assistant_text)

    @property
    def caller_seconds(self) -> float:
        return round(self.caller_audio_bytes / 8000.0, 3)

    @property
    def agent_seconds(self) -> float:
        return round(self.agent_audio_bytes / 8000.0, 3)


def _build_twilio_session_config(
    provider_name: str,
    realtime_config: dict[str, Any],
) -> dict[str, Any]:
    """Translate a call's realtime config into the provider's session config."""
    return {
        "provider": provider_name,
        "model": realtime_config.get("model"),
        "voice": realtime_config.get("voice"),
        # A call has no client payload to name a transcription model.  Without
        # this the provider leaves input transcription off and only Aria's
        # replies reach the transcript, so the caller's half of the
        # conversation is lost the moment the call ends.
        "sttModel": realtime_config.get("sttModel") or realtime_config.get("stt_model"),
        "audioFormat": dict(TWILIO_AUDIO_FORMAT),
        "turnDetection": {"mode": "provider_realtime", "allowInterruptions": True},
        "metadata": {"instructions": realtime_config.get("instructions")},
    }


class VoiceTwilioCallMixin(VoiceCallLifecycleMixin):
    """Bridges a Twilio Media Stream to a realtime voice session."""

    async def stream_twilio_call(
        self,
        *,
        turn_id: str,
        session_id: str,
        ai_instance_id: str,
        realtime_config: dict[str, Any],
        send_frame: Callable[[dict[str, Any]], Awaitable[None]],
        receive_frame: Callable[[], Awaitable[dict[str, Any] | None]],
    ) -> dict[str, Any]:
        """Run one call until Twilio stops the stream.

        ``send_frame``/``receive_frame`` are the only I/O boundary, so the whole
        bridge can be exercised against recorded frames without a phone line.
        Returns the call report so a caller can assert on it.
        """

        from kait_os_main.services.llm.realtime_service import (
            get_realtime_provider_for_user,
        )

        timeline = CallTimeline(path="twilio")
        cost_meter = CallCostMeter(path="twilio")
        state = _TwilioCallState(
            turn_id=turn_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            timeline=timeline,
            cost_meter=cost_meter,
            on_turn_complete=self._build_call_turn_persister(
                session_id=session_id,
                ai_instance_id=ai_instance_id,
            ),
        )

        provider_name = str(realtime_config.get("provider") or "").strip().lower()
        if not provider_name:
            raise ValueError("Twilio call requires a realtime provider")

        start = await self._await_stream_start(state, receive_frame)
        if not start.is_mulaw_8k_mono:
            # Refuse rather than relabel: 16 kHz audio in an 8 kHz session is
            # chipmunk speech, not an error anyone can see in a log.
            raise ValueError(
                "Twilio stream is not audio/x-mulaw 8000Hz mono: "
                f"{start.encoding} {start.sample_rate_hz}Hz {start.channels}ch"
            )

        provider = await get_realtime_provider_for_user(
            self.db,
            self.user_id,
            engine_name=provider_name,
            model=realtime_config.get("model"),
            voice=realtime_config.get("voice"),
        )
        session_config = _build_twilio_session_config(provider_name, realtime_config)

        cost_meter.start()
        session = await provider.connect(session_config)
        timeline.mark("call_answered")
        try:
            await self._pump_call(
                state=state,
                session=session,
                send_frame=send_frame,
                receive_frame=receive_frame,
            )
        finally:
            await self._finalize_twilio_call(
                state=state,
                session=session,
                timeline=timeline,
                cost_meter=cost_meter,
                session_id=session_id,
                turn_id=turn_id,
            )

        return {
            "stream_sid": state.stream_sid,
            "call_sid": state.call_sid,
            "caller_seconds": state.caller_seconds,
            "agent_seconds": state.agent_seconds,
            "marks_seen": list(state.marks_seen),
            "timeline": dict(timeline.as_report()),
            "cost": cost_meter.report(),
        }

    async def _finalize_twilio_call(
        self,
        *,
        state: _TwilioCallState,
        session: Any,
        timeline: CallTimeline,
        cost_meter: CallCostMeter,
        session_id: str,
        turn_id: str,
    ) -> None:
        """Settle everything a call still owes once the audio stops.

        Runs on the way out of the bridge, whether the call ended normally or
        raised, so every step is unconditional: the turn is persisted, the
        measured timeline is emitted, the cost is reported, and the provider
        session is closed.
        """
        await state._persist_turn()
        # A call arrives over SIP with no inbound HTTP request behind it, so
        # there is no ambient observation context. emit_voice_observation
        # returns False instead of raising when none is bound, which silently
        # discarded every measured gap on a real call. Bind one here.
        if get_voice_observation_context() is not None:
            timeline.emit_all()
        else:
            with voice_observation_scope(
                session_id=session_id,
                turn_id=turn_id,
                transport="twilio",
            ):
                timeline.emit_all()
        cost_meter.stop()
        self._emit_call_cost(
            cost_meter,
            session_id=session_id,
            turn_id=turn_id,
            transport="twilio",
        )
        await session.close()

    async def _await_stream_start(
        self,
        state: _TwilioCallState,
        receive_frame: Callable[[], Awaitable[dict[str, Any] | None]],
    ) -> TwilioStreamStart:
        """Consume the handshake frames and return the stream's real format."""

        while True:
            frame = await receive_frame()
            if frame is None:
                raise ValueError("Twilio stream closed before it started")
            event = str(frame.get("event") or "")
            if event == EVENT_CONNECTED:
                state._mark("stream_connected")
                continue
            if event == EVENT_START:
                start = parse_start(frame)
                state.stream_sid = start.stream_sid
                state.call_sid = start.call_sid
                state._mark("stream_started")
                return start
            # Media before start is a protocol violation; ignore it rather than
            # guessing a stream identity we would then send audio to.
            logger.debug("ignoring Twilio frame before start: %s", event)

    async def _pump_call(
        self,
        *,
        state: _TwilioCallState,
        session: Any,
        send_frame: Callable[[dict[str, Any]], Awaitable[None]],
        receive_frame: Callable[[], Awaitable[dict[str, Any] | None]],
    ) -> None:
        """Run both directions until the call ends."""

        caller = asyncio.create_task(
            self._pump_caller_audio(state, session, receive_frame)
        )
        agent = asyncio.create_task(self._pump_agent_audio(state, session, send_frame))
        try:
            done, _pending = await asyncio.wait(
                {caller, agent}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
            if agent not in done:
                # The caller hung up or the stream stopped.  Give the in-flight
                # response a bounded moment to finish so its turn is persisted
                # instead of being cancelled into silence.
                await asyncio.wait({agent}, timeout=AGENT_DRAIN_SECONDS)
        finally:
            for task in (caller, agent):
                if not task.done():
                    task.cancel()
            await asyncio.gather(caller, agent, return_exceptions=True)

    async def _pump_caller_audio(
        self,
        state: _TwilioCallState,
        session: Any,
        receive_frame: Callable[[], Awaitable[dict[str, Any] | None]],
    ) -> None:
        """Forward caller audio into the realtime session until the call stops."""

        while True:
            frame = await receive_frame()
            if frame is None:
                return
            event = str(frame.get("event") or "")
            if event == EVENT_MEDIA:
                audio = decode_media_payload(frame)
                if not audio:
                    continue
                state.caller_audio_bytes += len(audio)
                if not state.timeline.has("first_caller_audio"):
                    state._mark("first_caller_audio")
                await session.send_audio(audio)
            elif event == EVENT_STOP:
                state._mark("stream_stopped")
                return
            elif event == EVENT_MARK:
                mark = frame.get("mark")
                name = str((mark or {}).get("name") or "") if isinstance(mark, dict) else ""
                if name:
                    state.marks_seen.append(name)
                    state._mark("playback_mark")

    async def _pump_agent_audio(
        self,
        state: _TwilioCallState,
        session: Any,
        send_frame: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Play agent audio back into the call until the session ends."""

        while True:
            # receive() ends at response_done; a live call re-enters for the
            # next response instead of treating one turn as the whole call.
            completed = False
            async for event in session.receive():
                if not await self._handle_agent_event(state, event, send_frame, session):
                    completed = True
                    break
            if not completed:
                # The iterator ended without response_done: the provider socket
                # is gone.  Re-entering would spin on a dead session forever.
                return

    async def _handle_agent_event(
        self,
        state: _TwilioCallState,
        event: Any,
        send_frame: Callable[[dict[str, Any]], Awaitable[None]],
        session: Any,
    ) -> bool:
        """Apply one provider event. Returns False when the call is over."""

        event_type = str(event.event_type or "")
        if event_type == "speech_started":
            state._mark("speech_started")
            if state.response_audio_played:
                # The caller took the floor.  Our own synthesis stopping is not
                # enough: Twilio still has buffered audio queued for playback.
                state.interrupted = True
                state._mark("barge_in")
                # Stop generating as well as playing.  Clearing Twilio's buffer
                # without cancelling the response would keep pouring new audio
                # into a call the caller is already talking over.
                await session.interrupt(reason="barge_in")
                await send_frame(build_clear_frame(state.stream_sid))
                state._mark("barge_in_silenced")
        elif event_type == "speech_stopped":
            # The provider's end-of-speech decision.  Without this mark the
            # decision-to-first-audio gap cannot be derived on a phone call, and
            # the timeline would report it as unmeasured while looking complete.
            state._mark("speech_stopped")
        elif event_type == "response.created":
            state.response_index += 1
            state.interrupted = False
            state.spoken_text = ""
            state.full_text = ""
            state.response_completed = False
            state.response_audio_played = False
            state.turn_persisted = False
            state._mark("response_created", per_response=True)
        elif event_type == "input_audio_transcription":
            transcript = getattr(event, "transcript", None)
            if transcript is not None and getattr(transcript, "is_final", False):
                text = str(getattr(transcript, "text", "") or "").strip()
                if text:
                    state.user_parts.append(text)
        elif event_type in {"response_audio_transcript", "response_audio_transcript_done"}:
            transcript = getattr(event, "transcript", None)
            if transcript is not None:
                text = str(getattr(transcript, "text", "") or "").strip()
                if text:
                    state.full_text = text
                    if event_type == "response_audio_transcript_done":
                        state._mark("response_transcript_done")
        elif event_type == "response_audio":
            audio = getattr(event, "audio", None)
            payload = getattr(audio, "audio", None) if audio is not None else None
            if payload:
                state.agent_audio_bytes += len(payload)
                state.response_audio_played = True
                # ``spoken_text`` is the transcript as of the last audio chunk
                # handed to playout, which is the closest available record of
                # what the caller actually heard.
                state.spoken_text = state.full_text or state.spoken_text
                # Recorded every response: ``mark`` keeps the global first
                # occurrence itself, while the per-response instant lets a
                # response-scoped gap be measured for the turn it belongs to.
                state._mark("first_agent_audio", per_response=True)
                await send_frame(build_media_frame(state.stream_sid, payload))
                state._mark("playout_handoff", per_response=True)
        elif event_type == "response_done":
            status = self._twilio_response_status(event)
            if status in {"cancelled", "canceled", "interrupted"}:
                state.interrupted = True
            elif status in {"", "completed"}:
                state.response_completed = True
            self._ingest_call_usage(state, event)
            await state._persist_turn()
            state._mark("response_done")
            return False
        return True

    @staticmethod
    def _twilio_response_status(event: Any) -> str:
        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            return ""
        response = metadata.get("response")
        if not isinstance(response, dict):
            return ""
        return str(response.get("status") or "").strip().lower()

    @staticmethod
    def _ingest_call_usage(state: _TwilioCallState, event: Any) -> None:
        if state.cost_meter is None:
            return
        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            return
        response = metadata.get("response")
        usage = response.get("usage") if isinstance(response, dict) else metadata.get("usage")
        if usage is not None:
            state.cost_meter.ingest_usage(usage)


__all__ = ["AGENT_DRAIN_SECONDS", "TWILIO_AUDIO_FORMAT", "VoiceTwilioCallMixin"]
