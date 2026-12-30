"""Per-utterance speech lifecycle handle."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class VoiceSpeechHandle:
    turn_id: str
    playback_id: str | None = None
    scheduled_at: float = field(default_factory=time.time)
    speaking_started_at: float | None = None
    interrupted_at: float | None = None
    completed_at: float | None = None
    tool_step_count: int = 0
    audio_chunk_count: int = 0
    interrupted: bool = False
    speaking: bool = False
    completed: bool = False

    def start_speaking(self) -> None:
        if self.speaking_started_at is None:
            self.speaking_started_at = time.time()
        self.speaking = True

    def mark_audio_chunk(self) -> None:
        self.audio_chunk_count += 1
        self.start_speaking()

    def mark_tool_step(self) -> None:
        self.tool_step_count += 1

    def interrupt(self) -> None:
        self.interrupted = True
        self.speaking = False
        self.interrupted_at = time.time()

    def complete(self) -> None:
        self.completed = True
        self.speaking = False
        self.completed_at = time.time()


__all__ = ["VoiceSpeechHandle"]
