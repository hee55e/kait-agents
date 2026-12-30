"""Voice service domain models."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from uuid import UUID


@dataclass
class VoicePlaybackSegment:
    segment_id: str
    segment_index: int
    text: str
    spoken_text: str | None = None


@dataclass
class VoicePlaybackState:
    playback_id: str
    session_id: UUID | None
    ai_instance_id: UUID | None
    user_id: UUID
    capture_id: str | None = None
    turn_id: str | None = None
    transport: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    segments: list[VoicePlaybackSegment] = field(default_factory=list)
    full_text: str = ""
    full_spoken_text: str = ""


__all__ = ["VoicePlaybackSegment", "VoicePlaybackState"]
