"""Voice turn detection primitives for standard and realtime voice paths."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class VoiceTurnDetectionDecision:
    should_commit: bool
    reason: str
    transcript: str = ""


class VoiceTurnDetector:
    """Minimal turn detector abstraction.

    Modes:
    - ``stt``: commit on final transcript changes
    - ``vad``: same as stt for now, but reserved for audio-level/VAD-driven paths
    - ``provider_realtime``: provider/session owns the turn boundary
    - ``manual``: caller explicitly commits
    """

    def __init__(
        self,
        *,
        mode: str = "stt",
        allow_interruptions: bool = True,
        min_endpointing_delay: float | None = None,
        max_endpointing_delay: float | None = None,
        preemptive_generation: bool = False,
    ) -> None:
        self.mode = str(mode or "stt").strip().lower() or "stt"
        self.allow_interruptions = bool(allow_interruptions)
        self.min_endpointing_delay = min_endpointing_delay
        self.max_endpointing_delay = max_endpointing_delay
        self.preemptive_generation = bool(preemptive_generation)
        self._last_committed_transcript = ""

    def ingest_transcript(self, transcript: str, *, is_final: bool) -> VoiceTurnDetectionDecision:
        normalized = str(transcript or "").strip()
        if not normalized:
            return VoiceTurnDetectionDecision(False, "empty", "")

        if self.mode in {"provider_realtime", "manual"}:
            return VoiceTurnDetectionDecision(False, f"{self.mode}_controlled", normalized)

        if not is_final:
            if self.preemptive_generation:
                return VoiceTurnDetectionDecision(False, "preemptive_candidate", normalized)
            return VoiceTurnDetectionDecision(False, "interim", normalized)

        if normalized == self._last_committed_transcript:
            return VoiceTurnDetectionDecision(False, "duplicate_final", normalized)

        self._last_committed_transcript = normalized
        if self.mode == "vad":
            return VoiceTurnDetectionDecision(True, "vad_final", normalized)
        return VoiceTurnDetectionDecision(True, "stt_final", normalized)


__all__ = ["VoiceTurnDetectionDecision", "VoiceTurnDetector"]
