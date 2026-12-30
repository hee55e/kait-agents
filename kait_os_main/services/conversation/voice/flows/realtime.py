"""Realtime voice session orchestration over realtime_direct providers."""

from __future__ import annotations

import base64
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException

from kait_os_main.core.common.observability.voice import emit_voice_observation
from kait_os_main.utils.tts_helper import tts_chunk

from ..runtime import (
    append_playback_segment,
    finalize_playback,
    register_playback,
)
from ..runtime.call_cost import CallCostMeter
from ..runtime.call_timeline import CallTimeline
from ..runtime.speech_handle import VoiceSpeechHandle
from ..runtime.transcript_synchronizer import TranscriptSynchronizer
from ..runtime.turn_detector import VoiceTurnDetector
from .call_lifecycle import VoiceCallLifecycleMixin

logger = logging.getLogger(__name__)


@dataclass
class _RealtimeStreamState:
    turn_id: str
    session_id: str
    ai_instance_id: str
    playback_id: str
    on_event: Callable[[dict[str, Any]], Awaitable[bool | None]]
    turn_detector: VoiceTurnDetector
    speech_handle: VoiceSpeechHandle
    transcript_sync: TranscriptSynchronizer
    segment_id: str
    chunk_index: int = 0
    timeline: CallTimeline | None = None
    #: Text that was actually handed to playout.  A barge-in must leave this
    #: shorter than the full transcript, otherwise a half-spoken reply would be
    #: recorded as if it had been delivered in full.
    spoken_text: str = ""
    interrupted: bool = False
    #: Final user speech for the current turn.  Interim hypotheses are dropped
    #: because they are not what the caller actually said.
    user_parts: list[str] = field(default_factory=list)
    turn_persisted: bool = False
    on_turn_complete: Callable[[str, str], Awaitable[None]] | None = None
    cost_meter: CallCostMeter | None = None
    #: True only when the provider positively reported this response as
    #: completed.  Distinguishing "finished" from "stopped" is what lets a
    #: normal reply keep its full text while a cut-off one keeps only what was
    #: heard.  ``interrupted`` alone cannot express a hang-up, which produces no
    #: response_done at all.
    response_completed: bool = False

    def _mark(self, name: str) -> None:
        if self.timeline is not None:
            self.timeline.mark(name)

    @staticmethod
    def _response_status(event: Any) -> str:
        """Read the provider's response status without trusting its shape."""

        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            return ""
        response = metadata.get("response")
        if not isinstance(response, dict):
            return ""
        return str(response.get("status") or "").strip().lower()

    async def handle_event(self, event: Any, session: Any) -> bool:
        event_type = str(event.event_type or "")
        # Marks are recorded before projection so a later projection failure
        # cannot erase the fact that the provider event arrived.
        if event_type == "speech_started":
            self._mark("speech_started")
            if self.speech_handle.speaking:
                # The user took the floor.  Stop treating this utterance as
                # deliverable now, not when the provider gets around to saying so.
                self._mark("barge_in")
                self.interrupted = True
                self.speech_handle.interrupt()
        elif event_type == "speech_stopped":
            self._mark("speech_stopped")
        elif event_type == "response.created":
            # A new response starts a new deliverable utterance.
            self.interrupted = False
            self.spoken_text = ""
            self.turn_persisted = False
            self.response_completed = False
            self._mark("response_created")
        elif event_type == "response_audio":
            self._mark("first_response_audio")
        if event_type == "input_audio_transcription" and event.transcript is not None:
            await self._forward_input_transcript(event.transcript)
            return True
        if event_type in {"response_audio_transcript", "response_audio_transcript_done"} and event.transcript is not None:
            await self._forward_response_transcript(
                event.transcript,
                is_final=event_type == "response_audio_transcript_done",
            )
            return True
        if event_type == "response_audio" and event.audio is not None and event.audio.audio:
            return await self._forward_audio(event.audio.audio, session)
        if event_type == "response_done":
            status = self._response_status(event)
            if status in {"cancelled", "canceled", "interrupted"}:
                # The provider ended this response early; that is the moment
                # output actually stopped, so it is when silence was reached.
                self.interrupted = True
                self._mark("barge_in_silenced")
            # Only a positively finished response lets the full generated text
            # stand.  A cancelled or failed one keeps what reached playout, and
            # a missing status still counts as finished because response_done
            # itself means the provider ended the response.
            self.response_completed = not self.interrupted and status in {"completed", "complete", ""}
            self._ingest_usage(event)
            self._mark("response_done")
            await self._finalize_response()
            return False
        await self._forward_metadata(event_type, event.metadata)
        return True

    async def _forward_input_transcript(self, transcript: Any) -> None:
        decision = self.turn_detector.ingest_transcript(
            transcript.text,
            is_final=bool(transcript.is_final),
        )
        if transcript.is_final and decision.transcript:
            self.user_parts.append(decision.transcript)
        await self.on_event(
            {
                "event": "voice_input_transcript",
                "data": {
                    **self._identity_data(),
                    "text": decision.transcript,
                    "is_final": bool(transcript.is_final),
                    "reason": decision.reason,
                },
            }
        )

    async def _forward_response_transcript(self, transcript: Any, *, is_final: bool) -> None:
        update = self.transcript_sync.apply_text(transcript.text, is_final=is_final)
        if not update.changed and not (is_final and update.is_final):
            return
        await self.on_event(
            {
                "event": "voice_transcript",
                "data": {
                    **self._identity_data(),
                    "text": update.full_text,
                    "delta_text": update.appended_text,
                    "is_final": is_final,
                },
            }
        )

    async def _forward_audio(self, audio: bytes, session: Any) -> bool:
        self.speech_handle.mark_audio_chunk()
        audio_payload = tts_chunk.create_chunk(
            self.transcript_sync.full_text,
            audio,
            metadata={
                "v": 2,
                "segment_id": self.segment_id,
                "segment_index": 0,
                "chunk_index": self.chunk_index,
                "chunk_last": False,
            },
        )
        self.chunk_index += 1
        self.spoken_text = self.transcript_sync.full_text
        self._mark("playout_handoff")
        should_continue = await self.on_event(
            {
                "event": "voice_tts_chunk",
                "data": {
                    "turn_id": self.turn_id,
                    "session_id": self.session_id,
                    "playback_id": self.playback_id,
                    "payload_bytes": audio_payload,
                },
            }
        )
        if should_continue is False:
            await session.interrupt(reason="client_closed")
            self.speech_handle.interrupt()
            self._mark("barge_in")
            self._mark("barge_in_silenced")
            return False
        return True

    async def _finalize_response(self) -> None:
        if self.interrupted:
            # Never claim a cut-off utterance was delivered.  ``complete()`` is
            # deliberately skipped so the handle keeps the interrupt as the
            # terminal fact for this utterance.
            self._mark("barge_in_silenced")
        else:
            self.speech_handle.complete()
        if self.timeline is not None:
            self.timeline.emit_all()
        await self._persist_turn()
        if not self.playback_id or not self.transcript_sync.full_text:
            return
        delivered_text = self.spoken_text if self.interrupted else self.transcript_sync.full_text
        await append_playback_segment(
            playback_id=self.playback_id,
            segment_id=self.segment_id,
            segment_index=0,
            text=self.transcript_sync.full_text,
            spoken_text=delivered_text,
        )
        await finalize_playback(
            playback_id=self.playback_id,
            full_text_parts=[self.transcript_sync.full_text],
            full_spoken_text_parts=[delivered_text],
        )

    def _ingest_usage(self, event: Any) -> None:
        """Feed provider-reported usage to the cost meter when one exists.

        Usage is optional on the wire; a provider that omits it leaves the
        meter's counters at ``None`` so a missing measurement never reads as a
        free call.
        """

        if self.cost_meter is None:
            return
        metadata = getattr(event, "metadata", None)
        if not isinstance(metadata, dict):
            return
        response = metadata.get("response")
        usage = response.get("usage") if isinstance(response, dict) else metadata.get("usage")
        if usage is not None:
            self.cost_meter.ingest_usage(usage)

    async def _persist_turn(self) -> None:
        """Hand one completed call turn to the session transcript owner.

        A phone call has no connected surface to receive projected events, so
        projection alone is not persistence.  Without this hand-off the
        caller's words and Aria's reply exist only while the call is live.
        """

        if self.turn_persisted or self.on_turn_complete is None:
            return
        user_text = " ".join(part for part in self.user_parts if part).strip()
        # Store what the caller actually heard, not what the model intended.
        #
        # ``spoken_text`` is the transcript as of the last audio chunk handed to
        # playout.  It is the honest record for a reply that stopped early —
        # whether the provider flagged an interrupt or the call simply dropped
        # mid-utterance.  But it is *also* stale for a reply that finished
        # normally, because the final transcript often arrives after the last
        # audio chunk; using it there would truncate a reply the caller heard in
        # full.  So completion decides which record is authoritative.
        if self.response_completed:
            assistant_text = str(self.transcript_sync.full_text or self.spoken_text or "").strip()
        else:
            assistant_text = str(self.spoken_text or "").strip()
        if not user_text and not assistant_text:
            return
        self.turn_persisted = True
        self.user_parts.clear()
        try:
            await self.on_turn_complete(user_text, assistant_text)
        except Exception:
            # A storage failure must not kill a live call, but it must also not
            # be silent: the caller is still talking and the owner still needs
            # to know this turn will not be in the transcript.
            logger.exception("realtime call turn persistence failed")
            emit_voice_observation(
                "voice.call.turn_persist_failed",
                status="error",
                once_key="voice.call.turn_persist_failed",
                turn_id=self.turn_id,
                session_id=self.session_id,
            )

    async def _forward_metadata(self, event_type: str, metadata: Any) -> None:
        await self.on_event(
            {
                "event": event_type,
                "data": {
                    **self._identity_data(),
                    "metadata": metadata,
                },
            }
        )

    def _identity_data(self) -> dict[str, str]:
        return {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "ai_instance_id": self.ai_instance_id,
            "playback_id": self.playback_id,
        }


class VoiceRealtimeStreamingMixin(VoiceCallLifecycleMixin):
    async def stream_realtime_session(
        self,
        *,
        turn_id: str,
        session_id: str,
        ai_instance_id: str,
        playback_id: str,
        capture_id: str | None,
        payload: dict[str, Any],
        on_event: Callable[[dict[str, Any]], Awaitable[bool | None]],
    ) -> None:
        from kait_os_main.services.llm.realtime_service import get_realtime_provider_for_user

        realtime_config = self._extract_realtime_config(payload)
        if not realtime_config:
            raise HTTPException(status_code=400, detail="Missing realtime configuration")

        provider_name = str(realtime_config.get("provider") or "").strip().lower()
        if not provider_name:
            raise HTTPException(status_code=400, detail="Realtime provider is required")

        provider = await get_realtime_provider_for_user(
            self.db,
            self.user_id,
            engine_name=provider_name,
            api_key=realtime_config.get("apiKey") or realtime_config.get("api_key"),
            model=realtime_config.get("model"),
            voice=realtime_config.get("voice"),
            websocket_url=realtime_config.get("websocketUrl") or realtime_config.get("websocket_url"),
        )

        turn_detector = VoiceTurnDetector(
            mode=str((realtime_config.get("turnDetection") or {}).get("mode") or "provider_realtime"),
            allow_interruptions=bool((realtime_config.get("turnDetection") or {}).get("allowInterruptions", True)),
            preemptive_generation=bool((realtime_config.get("turnDetection") or {}).get("preemptiveGeneration", False)),
        )
        speech_handle = VoiceSpeechHandle(turn_id=turn_id, playback_id=playback_id)
        transcript_sync = TranscriptSynchronizer()

        if playback_id:
            await register_playback(
                playback_id=playback_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=self.user_id,
                capture_id=capture_id,
                turn_id=turn_id,
                transport="websocket",
            )

        session_config = self._build_realtime_session_config(realtime_config, provider_name)

        audio_base64 = payload.get("audio_base64")
        text = str(payload.get("user_message") or "").strip()
        timeline = CallTimeline(path="realtime")
        cost_meter = CallCostMeter(path="realtime")
        state = _RealtimeStreamState(
            turn_id=turn_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            playback_id=playback_id,
            on_event=on_event,
            turn_detector=turn_detector,
            speech_handle=speech_handle,
            transcript_sync=transcript_sync,
            segment_id=f"{playback_id}:0",
            timeline=timeline,
            cost_meter=cost_meter,
            on_turn_complete=self._build_call_turn_persister(
                session_id=session_id,
                ai_instance_id=ai_instance_id,
            ),
        )

        session = await provider.connect(session_config)
        timeline.mark("call_answered")
        try:
            await self._drive_realtime_turn(
                session=session,
                state=state,
                text=text,
                audio_base64=audio_base64,
            )
        finally:
            # A caller can hang up without the provider ever emitting
            # response_done.  Persist the turn here too, or the last thing said
            # on the call — often the only thing that mattered — is lost.
            await state._persist_turn()
            # Emit even on interrupt/error so a partial call still reports the
            # hops it did observe instead of losing the measurement.
            timeline.emit_all()
            cost_meter.stop()
            self._emit_call_cost(
                cost_meter,
                session_id=session_id,
                turn_id=turn_id,
                transport="realtime",
            )
            await session.close()

    async def _drive_realtime_turn(
        self,
        *,
        session: Any,
        state: _RealtimeStreamState,
        text: str,
        audio_base64: Any,
    ) -> None:
        """Send the opening input and pump provider events until the turn ends."""

        if text:
            await session.send_text(text)
        elif audio_base64:
            await session.send_audio(self._decode_realtime_audio_payload(str(audio_base64)))
        else:
            raise HTTPException(status_code=400, detail="Realtime path requires text or audio input")

        await session.commit_turn()

        async for event in session.receive():
            if not await state.handle_event(event, session):
                break

    @staticmethod
    def _build_realtime_session_config(
        realtime_config: dict[str, Any],
        provider_name: str,
    ) -> dict[str, Any]:
        """Translate the caller's realtime payload into a provider session config."""

        return {
            "provider": provider_name,
            "model": realtime_config.get("model"),
            "voice": realtime_config.get("voice"),
            "sttModel": realtime_config.get("sttModel") or realtime_config.get("stt_model"),
            "ttsModel": realtime_config.get("ttsModel") or realtime_config.get("tts_model"),
            "audioFormat": realtime_config.get("audioFormat") or realtime_config.get("audio_format") or {},
            "turnDetection": realtime_config.get("turnDetection") or realtime_config.get("turn_detection") or {},
            "metadata": {
                "instructions": realtime_config.get("instructions"),
            },
        }

    @staticmethod
    def _extract_realtime_config(payload: dict[str, Any]) -> dict[str, Any] | None:
        candidate = payload.get("realtime") or payload.get("realtime_config")
        return candidate if isinstance(candidate, dict) else None

    @staticmethod
    def _decode_realtime_audio_payload(raw_value: str) -> bytes:
        if raw_value.startswith("data:"):
            _, b64 = raw_value.split(",", 1)
            return base64.b64decode(b64)
        return base64.b64decode(raw_value)


__all__ = ["VoiceRealtimeStreamingMixin"]
