"""
Voice SLO service (in-memory).

Tracks recent voice turn metrics for realtime voice quality dashboarding.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class VoiceTurnMetric:
    created_at: float
    user_id: str
    session_id: str | None
    ai_instance_id: str | None
    transport: str
    status: str
    stt_latency_ms: float | None
    first_audio_latency_ms: float | None
    tts_total_latency_ms: float | None
    turn_total_latency_ms: float | None
    segment_count: int
    preemptive_segment_count: int
    completion_ratio: float | None = None


@dataclass
class VoiceInterruptMetric:
    created_at: float
    user_id: str
    session_id: str | None
    ai_instance_id: str | None
    playback_id: str | None
    interrupt_reflect_ms: float | None
    source: str


class VoiceSLOService:
    """Collect and summarize recent voice SLO metrics."""

    def __init__(self, max_turns: int = 5000, max_interrupts: int = 5000):
        self._lock = asyncio.Lock()
        self._turns: deque[VoiceTurnMetric] = deque(maxlen=max_turns)
        self._interrupts: deque[VoiceInterruptMetric] = deque(maxlen=max_interrupts)
        self._targets = {
            "first_audio_latency_ms": 1200.0,
            "interrupt_reflect_ms": 250.0,
            "stt_latency_ms": 800.0,
            "tts_total_latency_ms": 2000.0,
        }

    async def record_turn(self, metric: VoiceTurnMetric) -> None:
        async with self._lock:
            self._turns.append(metric)

    async def record_interrupt(self, metric: VoiceInterruptMetric) -> None:
        async with self._lock:
            self._interrupts.append(metric)

    async def get_summary(
        self,
        *,
        user_id: str,
        window: int = 50,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            turns = [t for t in self._turns if t.user_id == user_id and (session_id is None or t.session_id == session_id)]
            interrupts = [
                it for it in self._interrupts if it.user_id == user_id and (session_id is None or it.session_id == session_id)
            ]

        turns = list(reversed(turns))[: max(1, window)]
        interrupts = list(reversed(interrupts))[: max(1, window)]

        turn_dicts = [asdict(t) for t in turns]
        interrupt_dicts = [asdict(i) for i in interrupts]

        first_audio_vals = self._collect(turns, "first_audio_latency_ms")
        stt_vals = self._collect(turns, "stt_latency_ms")
        tts_vals = self._collect(turns, "tts_total_latency_ms")
        total_vals = self._collect(turns, "turn_total_latency_ms")
        interrupt_vals = self._collect(interrupts, "interrupt_reflect_ms")

        return {
            "generated_at": time.time(),
            "window": window,
            "targets": self._targets,
            "summary": {
                "turn_count": len(turns),
                "interrupt_count": len(interrupts),
                "first_audio": self._stats(first_audio_vals, self._targets["first_audio_latency_ms"]),
                "stt_latency": self._stats(stt_vals, self._targets["stt_latency_ms"]),
                "tts_latency": self._stats(tts_vals, self._targets["tts_total_latency_ms"]),
                "turn_total": self._stats(total_vals, None),
                "interrupt_reflect": self._stats(interrupt_vals, self._targets["interrupt_reflect_ms"]),
                "cancelled_turns": sum(1 for t in turns if t.status == "cancelled"),
                "failed_turns": sum(1 for t in turns if t.status == "failed"),
                "preemptive_ratio": (
                    sum(t.preemptive_segment_count for t in turns) / max(1, sum(t.segment_count for t in turns))
                    if turns
                    else 0.0
                ),
            },
            "recent_turns": turn_dicts[:20],
            "recent_interrupts": interrupt_dicts[:20],
        }

    @staticmethod
    def _collect(items: list[Any], attr: str) -> list[float]:
        values: list[float] = []
        for item in items:
            raw = getattr(item, attr, None)
            if raw is None:
                continue
            try:
                values.append(float(raw))
            except (TypeError, ValueError):
                continue
        return values

    @staticmethod
    def _p95(values: list[float]) -> float | None:
        if not values:
            return None
        sorted_vals = sorted(values)
        idx = max(0, math.ceil(len(sorted_vals) * 0.95) - 1)
        return sorted_vals[idx]

    def _stats(self, values: list[float], target: float | None) -> dict[str, Any]:
        if not values:
            return {
                "count": 0,
                "avg_ms": None,
                "p95_ms": None,
                "target_ms": target,
                "within_target_ratio": None,
            }
        avg_ms = sum(values) / len(values)
        p95_ms = self._p95(values)
        within_target_ratio = None
        if target is not None:
            within_target_ratio = sum(1 for value in values if value <= target) / len(values)
        return {
            "count": len(values),
            "avg_ms": avg_ms,
            "p95_ms": p95_ms,
            "target_ms": target,
            "within_target_ratio": within_target_ratio,
        }


_voice_slo_service: VoiceSLOService | None = None


def get_voice_slo_service() -> VoiceSLOService:
    global _voice_slo_service
    if _voice_slo_service is None:
        _voice_slo_service = VoiceSLOService()
    return _voice_slo_service
