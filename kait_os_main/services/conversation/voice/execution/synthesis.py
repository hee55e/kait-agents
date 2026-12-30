"""Mixin providing TTS synthesis chunk protocol helpers."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from contextlib import nullcontext
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.observability.voice import get_voice_observation_context, voice_observation_scope
from kait_os_main.utils.tts_helper import tts_chunk

from ..runtime import append_playback_segment, build_segment_id
from .speech_text import normalize_tts_spoken_text


def _emit_first_framed(
    *,
    tts_attempt_id: str,
    tts_attempt_started_ns: int,
    framed_payload: bytes,
    source_audio: bytes,
    is_last: bool,
) -> None:
    context = get_voice_observation_context()
    if context is None:
        return
    observed_ns = time.perf_counter_ns()
    context.emit(
        "tts.segment.first_framed_payload",
        once_key=f"tts.segment.first_framed_payload:{tts_attempt_id}",
        monotonic_ns=observed_ns,
        observation_layer=2,
        observation_owner="services.conversation.voice",
        framed_payload_bytes=len(framed_payload),
        source_audio_bytes=len(source_audio),
        chunk_last=is_last,
        tts_framing_elapsed_ms=max(0.0, (observed_ns - tts_attempt_started_ns) / 1_000_000),
    )


class VoiceTTSSynthesisMixin:
    """Audio chunk synthesis and playback segment persistence."""

    async def _synthesize_sentence_chunks(
        self,
        tts: Any,
        sentence: str,
        voice_name: str | None,
        *,
        segment_id: str,
        segment_index: int,
        is_preemptive: bool,
        spoken_text: str | None = None,
    ) -> AsyncGenerator[bytes, None]:
        stream_kwargs: dict[str, Any] = {}
        if voice_name:
            stream_kwargs["voice_name"] = voice_name

        provider_cls = tts.__class__.__name__.lower()
        if "elevenlabs" in provider_cls:
            stream_kwargs.setdefault("optimize_streaming_latency", 4)
            stream_kwargs.setdefault("chunk_size", 4096)

        speech_text = spoken_text if spoken_text is not None else self._normalize_speech_text(sentence)
        if not speech_text.strip():
            return

        pending_chunk: bytes | None = None
        chunk_index = 0
        tts_attempt_id = str(uuid4())
        tts_attempt_started_ns = time.perf_counter_ns()
        parent_context = get_voice_observation_context()
        scope_fields = {
            "segment_id": segment_id,
            "segment_index": segment_index,
            "tts_attempt_id": tts_attempt_id,
            "tts_attempt_started_monotonic_ns": tts_attempt_started_ns,
            "preemptive": bool(is_preemptive),
        }

        scope_manager = voice_observation_scope(fields=scope_fields) if parent_context is not None else nullcontext()

        with scope_manager:
            async for chunk in tts.synthesize_stream(speech_text, **stream_kwargs):
                if not chunk:
                    continue
                current = bytes(chunk)

                if pending_chunk is not None:
                    metadata = {
                        "v": 2,
                        "segment_id": segment_id,
                        "segment_index": segment_index,
                        "preemptive": bool(is_preemptive),
                        "chunk_index": chunk_index,
                        "chunk_last": False,
                    }
                    if speech_text != sentence:
                        metadata["spoken_text"] = speech_text
                    framed_payload = tts_chunk.create_chunk(
                        sentence,
                        pending_chunk,
                        metadata=metadata,
                    )
                    _emit_first_framed(
                        tts_attempt_id=tts_attempt_id,
                        tts_attempt_started_ns=tts_attempt_started_ns,
                        framed_payload=framed_payload,
                        source_audio=pending_chunk,
                        is_last=False,
                    )
                    yield framed_payload
                    chunk_index += 1

                pending_chunk = current

            if pending_chunk is None:
                return

            metadata = {
                "v": 2,
                "segment_id": segment_id,
                "segment_index": segment_index,
                "preemptive": bool(is_preemptive),
                "chunk_index": chunk_index,
                "chunk_last": True,
            }
            if speech_text != sentence:
                metadata["spoken_text"] = speech_text
            framed_payload = tts_chunk.create_chunk(
                sentence,
                pending_chunk,
                metadata=metadata,
            )
            _emit_first_framed(
                tts_attempt_id=tts_attempt_id,
                tts_attempt_started_ns=tts_attempt_started_ns,
                framed_payload=framed_payload,
                source_audio=pending_chunk,
                is_last=True,
            )
            yield framed_payload

    def _build_segment_id(self, playback_id: str | None, segment_index: int) -> str:
        return build_segment_id(playback_id=playback_id, user_id=self.user_id, segment_index=segment_index)

    async def _record_playback_segment(
        self,
        *,
        playback_id: str | None,
        segment_id: str,
        segment_index: int,
        text: str,
        spoken_text: str | None = None,
    ) -> None:
        await append_playback_segment(
            playback_id=playback_id,
            segment_id=segment_id,
            segment_index=segment_index,
            text=text,
            spoken_text=spoken_text,
        )

    @staticmethod
    def _normalize_speech_text(text: str) -> str:
        return normalize_tts_spoken_text(text)


__all__ = ["VoiceTTSSynthesisMixin"]
