"""Type contracts for websocket voice turns."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass
class VoiceTurnContext:
    turn_id: str
    capture_id: str | None
    ai_instance_id: UUID
    session_id: UUID
    session_seed: UUID
    user_text: str
    attachments: list[dict[str, Any]] | None
    stt_latency_ms: float | None
    playback_id: str
    turn_started_at: float


__all__ = ["VoiceTurnContext"]
