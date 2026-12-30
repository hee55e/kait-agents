"""Runtime state and metric helpers for conversation TTS streaming."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.observability.voice import voice_observation_scope
from kait_os_main.schemas.conversation import ConversationTurnRequest


@dataclass
class VoiceStreamProgress:
    first_audio_latency_ms: float | None = None
    segment_count: int = 0
    preemptive_segment_count: int = 0
    full_text_parts: list[str] = field(default_factory=list)
    full_spoken_text_parts: list[str] = field(default_factory=list)

    def mark_first_audio(self, turn_start_monotonic: float) -> None:
        if self.first_audio_latency_ms is None:
            self.first_audio_latency_ms = (time.perf_counter() - turn_start_monotonic) * 1000


@dataclass(frozen=True)
class VoiceObservationBinding:
    capture_id: str | None
    turn_id: str | None
    playback_id: str | None
    transport: str
    user_id: str
    session_id: str | None
    ai_instance_id: str | None
    attempt_started_monotonic_ns: int

    def scope(self):
        return voice_observation_scope(
            capture_id=self.capture_id,
            turn_id=self.turn_id,
            playback_id=self.playback_id,
            transport=self.transport,
            user_id=self.user_id,
            session_id=self.session_id,
            ai_instance_id=self.ai_instance_id,
            attempt_started_monotonic_ns=self.attempt_started_monotonic_ns,
            fields={"voice_pipeline": "conversation_tts"},
        )


async def record_stream_metric(
    *,
    user_id: Any,
    request: ConversationTurnRequest,
    progress: VoiceStreamProgress,
    transport: str,
    status: str,
    stt_latency_ms: float | None,
    tts_pipeline_start: float,
    turn_start_monotonic: float,
    completion_ratio: float | None,
) -> None:
    from kait_os_main.services.conversation.voice_slo_service import VoiceTurnMetric, get_voice_slo_service

    await get_voice_slo_service().record_turn(
        VoiceTurnMetric(
            created_at=time.time(),
            user_id=str(user_id),
            session_id=str(request.session_id) if request.session_id else None,
            ai_instance_id=str(request.ai_instance_id) if request.ai_instance_id else None,
            transport=transport,
            status=status,
            stt_latency_ms=stt_latency_ms,
            first_audio_latency_ms=progress.first_audio_latency_ms,
            tts_total_latency_ms=(time.perf_counter() - tts_pipeline_start) * 1000,
            turn_total_latency_ms=(time.perf_counter() - turn_start_monotonic) * 1000,
            segment_count=progress.segment_count,
            preemptive_segment_count=progress.preemptive_segment_count,
            completion_ratio=completion_ratio,
        )
    )


__all__ = ["VoiceObservationBinding", "VoiceStreamProgress", "record_stream_metric"]
