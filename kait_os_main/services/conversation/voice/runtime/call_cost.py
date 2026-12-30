"""Per-call cost accounting for realtime voice sessions.

Why this owner exists
---------------------
A phone call is billed by the minute and by audio token, and neither number is
visible from the conversation transcript.  Without an explicit meter, "how much
did that call cost" can only be answered by reading a provider invoice days
later, which is too late to decide whether a call should have happened.

Scope
-----
This module owns arithmetic over reported usage and elapsed time.  It does not
call providers, read invoices, or persist anything; callers feed it the usage
the provider actually reported and it returns a content-free report.

Rate honesty
------------
The default rate card is a *second-hand* reading of published pricing and is
marked ``rates_verified=False``.  A cost computed from unverified rates is still
useful for relative comparison and for catching order-of-magnitude surprises,
but it must never be presented as a billed amount.  Callers that have verified
current pricing should pass their own card.

Unreported usage is not zero
----------------------------
If the provider never reports usage, the token counters stay ``None`` rather
than ``0``, so a missing measurement is visible as missing instead of looking
like a free call.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: USD per 1M tokens.  Audio and text are priced separately by the provider.
DEFAULT_REALTIME_RATES: dict[str, float] = {
    "audio_input_per_1m": 32.0,
    "audio_output_per_1m": 64.0,
    "text_input_per_1m": 4.0,
    "text_output_per_1m": 16.0,
    "cached_audio_input_per_1m": 0.40,
}

DEFAULT_RATE_SOURCE = (
    "second-hand reading of OpenAI realtime pricing (2026-10); not verified "
    "against the primary pricing page — treat as an estimate, not a bill"
)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


@dataclass
class CallCostMeter:
    """Accumulate reported usage and elapsed time into a per-minute cost report."""

    rates: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_REALTIME_RATES))
    rate_source: str = DEFAULT_RATE_SOURCE
    rates_verified: bool = False
    currency: str = "USD"
    path: str = "realtime"
    started_ns: int = field(default_factory=time.perf_counter_ns)
    ended_ns: int | None = None
    audio_input_tokens: int | None = None
    audio_output_tokens: int | None = None
    text_input_tokens: int | None = None
    text_output_tokens: int | None = None
    cached_audio_input_tokens: int | None = None
    usage_reports: int = 0

    # -- recording ---------------------------------------------------------
    def start(self, *, monotonic_ns: int | None = None) -> None:
        self.started_ns = int(monotonic_ns) if monotonic_ns is not None else time.perf_counter_ns()

    def stop(self, *, monotonic_ns: int | None = None) -> None:
        if self.ended_ns is None:
            self.ended_ns = int(monotonic_ns) if monotonic_ns is not None else time.perf_counter_ns()

    def ingest_usage(self, usage: Any) -> bool:
        """Add one provider usage payload; return False when nothing usable arrived.

        Accepts the shapes realtime providers actually emit: flat token counts,
        an ``input_token_details``/``output_token_details`` split, or the
        audio/text breakdown nested under those detail objects.

        Both spellings are accepted on purpose.  ``gpt-realtime`` sends
        ``input_token_details`` (singular ``token``), while other surfaces send
        ``input_tokens_details``.  Reading only one spelling silently dropped
        every audio token and priced the call at text rates, which undercounts by
        roughly 8x because audio is the expensive component.
        """

        if not isinstance(usage, Mapping):
            return False

        audio_in = _as_int(usage.get("audio_input_tokens"))
        audio_out = _as_int(usage.get("audio_output_tokens"))
        text_in = _as_int(usage.get("text_input_tokens"))
        text_out = _as_int(usage.get("text_output_tokens"))
        cached_audio = _as_int(usage.get("cached_audio_input_tokens"))

        input_details = usage.get("input_token_details")
        if not isinstance(input_details, Mapping):
            input_details = usage.get("input_tokens_details")
        if isinstance(input_details, Mapping):
            audio_in = audio_in if audio_in is not None else _as_int(input_details.get("audio_tokens"))
            text_in = text_in if text_in is not None else _as_int(input_details.get("text_tokens"))
            cached_audio = (
                cached_audio
                if cached_audio is not None
                else _as_int(input_details.get("cached_tokens"))
            )
        output_details = usage.get("output_token_details")
        if not isinstance(output_details, Mapping):
            output_details = usage.get("output_tokens_details")
        if isinstance(output_details, Mapping):
            audio_out = audio_out if audio_out is not None else _as_int(output_details.get("audio_tokens"))
            text_out = text_out if text_out is not None else _as_int(output_details.get("text_tokens"))

        # A total-only payload has no audio/text split.  Record it as text so the
        # call is not silently free, but keep the distinction visible by leaving
        # the audio counters untouched.
        if audio_in is None and text_in is None:
            text_in = _as_int(usage.get("input_tokens"))
        if audio_out is None and text_out is None:
            text_out = _as_int(usage.get("output_tokens"))

        if all(value is None for value in (audio_in, audio_out, text_in, text_out)):
            return False

        self.audio_input_tokens = self._add(self.audio_input_tokens, audio_in)
        self.audio_output_tokens = self._add(self.audio_output_tokens, audio_out)
        self.text_input_tokens = self._add(self.text_input_tokens, text_in)
        self.text_output_tokens = self._add(self.text_output_tokens, text_out)
        self.cached_audio_input_tokens = self._add(self.cached_audio_input_tokens, cached_audio)
        self.usage_reports += 1
        return True

    @staticmethod
    def _add(current: int | None, delta: int | None) -> int | None:
        if delta is None:
            return current
        return (current or 0) + delta

    # -- derivation --------------------------------------------------------
    @property
    def duration_ms(self) -> float:
        end = self.ended_ns if self.ended_ns is not None else time.perf_counter_ns()
        return max(0.0, (end - self.started_ns) / 1_000_000)

    @property
    def duration_minutes(self) -> float:
        return self.duration_ms / 60_000

    def cost_breakdown(self) -> dict[str, float | None]:
        """USD per component; ``None`` when that component was never reported."""

        def _cost(tokens: int | None, rate_key: str) -> float | None:
            if tokens is None:
                return None
            rate = float(self.rates.get(rate_key, 0.0) or 0.0)
            return tokens / 1_000_000 * rate

        cached = self.cached_audio_input_tokens
        billed_audio_in = self.audio_input_tokens
        if billed_audio_in is not None and cached:
            billed_audio_in = max(0, billed_audio_in - cached)
        return {
            "audio_input": _cost(billed_audio_in, "audio_input_per_1m"),
            "audio_output": _cost(self.audio_output_tokens, "audio_output_per_1m"),
            "cached_audio_input": _cost(cached, "cached_audio_input_per_1m"),
            "text_input": _cost(self.text_input_tokens, "text_input_per_1m"),
            "text_output": _cost(self.text_output_tokens, "text_output_per_1m"),
        }

    def total_cost(self) -> float | None:
        parts = [value for value in self.cost_breakdown().values() if value is not None]
        if not parts:
            return None
        return sum(parts)

    def cost_per_minute(self) -> float | None:
        total = self.total_cost()
        minutes = self.duration_minutes
        if total is None or minutes <= 0:
            return None
        return total / minutes

    def report(self) -> dict[str, Any]:
        """Content-free projection suitable for observation or an owner report."""

        total = self.total_cost()
        return {
            "path": self.path,
            "currency": self.currency,
            "duration_ms": round(self.duration_ms, 1),
            "duration_minutes": round(self.duration_minutes, 4),
            "tokens": {
                "audio_input": self.audio_input_tokens,
                "audio_output": self.audio_output_tokens,
                "cached_audio_input": self.cached_audio_input_tokens,
                "text_input": self.text_input_tokens,
                "text_output": self.text_output_tokens,
            },
            "cost_breakdown": {key: (None if value is None else round(value, 6)) for key, value in self.cost_breakdown().items()},
            "total_cost": None if total is None else round(total, 6),
            "cost_per_minute": (
                None if self.cost_per_minute() is None else round(float(self.cost_per_minute()), 6)
            ),
            "usage_reports": self.usage_reports,
            "usage_measured": total is not None,
            "rates_verified": self.rates_verified,
            "rate_source": self.rate_source,
        }


__all__ = [
    "CallCostMeter",
    "DEFAULT_RATE_SOURCE",
    "DEFAULT_REALTIME_RATES",
]
