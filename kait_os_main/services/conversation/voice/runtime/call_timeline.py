"""Per-call turn-gap timeline for realtime and three-box voice paths.

Why this owner exists
---------------------
"Natural" is not a property of a stack, it is a measured distribution of gaps
between observable call events.  Without those numbers a claim about call
quality is unfalsifiable, so this module owns the measurement primitive and
nothing else: it does not execute voice, persist transcripts, or talk to a
provider.

Clock contract
--------------
All marks use ``time.perf_counter_ns()`` inside one process identity, matching
``core.common.observability.voice``.  Browser/telephony clocks are never
subtracted from server clocks; a remote timestamp enters only as an explicitly
labelled offset.

Content contract
----------------
Marks carry names, monotonic nanoseconds and content-free counters.  Transcript
text, synthesized text, audio bytes and credentials are never recorded here.

Honest naming
-------------
Marks are named for the event that was actually observed, not for the pipeline
stage we wish existed.  ``speech_stopped`` is the provider VAD's decision, not
the physical end of the user's utterance, so the gap derived from it is
"decision to response", not "true endpointing delay".  A path that cannot
observe a hop reports it as unmeasured instead of substituting a neighbour.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kait_os_main.core.common.observability.voice import emit_voice_observation

# Marks are facts.  A path declares which facts it can observe; anything else is
# reported as unmeasured rather than silently replaced by a nearby mark.
REALTIME_MARKS: tuple[str, ...] = (
    "call_answered",
    "speech_started",
    "speech_stopped",
    "response_created",
    "first_response_audio",
    "playout_handoff",
    "response_done",
    "barge_in",
    "barge_in_silenced",
)

THREE_BOX_MARKS: tuple[str, ...] = (
    "speech_stopped",
    "stt_final",
    "llm_first_token",
    "tts_first_audio",
    "playout_handoff",
    "response_done",
)


@dataclass(frozen=True)
class GapSpec:
    """One derived gap: ``to_mark`` minus ``from_mark``.

    ``same_turn`` restricts the gap to marks recorded inside one response.  A
    call runs several responses, and ``mark`` keeps only the first occurrence of
    a name, so a response-scoped hop read from global marks can pair response #1
    with response #2's audio and report a latency that never happened.  Those
    hops are measured within a turn or reported as unmeasured.
    """

    name: str
    from_mark: str
    to_mark: str
    #: Budget in milliseconds from the industry reference, when one exists.
    budget_ms: float | None = None
    #: Measure only within a single response, never across two of them.
    same_turn: bool = False


REALTIME_GAPS: tuple[GapSpec, ...] = (
    # Time from the provider's end-of-speech decision to Aria's first audio.
    GapSpec("decision_to_first_audio_ms", "speech_stopped", "first_response_audio", 800.0),
    GapSpec("decision_to_response_ms", "speech_stopped", "response_created", 280.0),
    GapSpec("response_to_first_audio_ms", "response_created", "first_response_audio", None),
    GapSpec("audio_to_handoff_ms", "first_response_audio", "playout_handoff", None),
    # Ring-to-first-word: the number a caller actually feels on a phone call.
    GapSpec("ring_to_first_word_ms", "call_answered", "first_response_audio", None),
    # Barge-in must silence output, not merely stop generating it.
    GapSpec("barge_in_to_silence_ms", "barge_in", "barge_in_silenced", 200.0),
)

THREE_BOX_GAPS: tuple[GapSpec, ...] = (
    GapSpec("stt_ms", "speech_stopped", "stt_final", None),
    GapSpec("llm_ttft_ms", "stt_final", "llm_first_token", None),
    GapSpec("tts_ttfb_ms", "llm_first_token", "tts_first_audio", None),
    GapSpec("decision_to_first_audio_ms", "speech_stopped", "tts_first_audio", 800.0),
)

# A phone call is a realtime path, but it names its first audio ``first_agent_audio``
# because that is the frame handed to Twilio for playout.  Reusing REALTIME_GAPS
# here would look for ``first_response_audio``, which this path never records, and
# every gap would silently report null while looking measured.
TWILIO_GAPS: tuple[GapSpec, ...] = (
    # Caller-perceived: end of speech to the first audio the caller actually
    # hears.  Deliberately global, because a response that produced no audio
    # still left the caller waiting and that wait is the honest number.
    GapSpec("decision_to_first_audio_ms", "speech_stopped", "first_agent_audio", 800.0),
    GapSpec("decision_to_response_ms", "speech_stopped", "response_created", 280.0),
    # Response-scoped: how long this response took to start sounding.
    GapSpec("response_to_first_audio_ms", "response_created", "first_agent_audio", None, same_turn=True),
    GapSpec("audio_to_handoff_ms", "first_agent_audio", "playout_handoff", None, same_turn=True),
    # Ring-to-first-word: the number a caller actually feels on a phone call.
    GapSpec("ring_to_first_word_ms", "call_answered", "first_agent_audio", None),
    GapSpec("barge_in_to_silence_ms", "barge_in", "barge_in_silenced", 200.0),
)

#: Path -> the gaps that path can actually observe.  An unregistered path gets
#: no specs at all: reporting nothing is honest, borrowing a neighbour's hops is not.
GAP_SETS: dict[str, tuple[GapSpec, ...]] = {
    "realtime": REALTIME_GAPS,
    "twilio": TWILIO_GAPS,
    "three_box": THREE_BOX_GAPS,
}


@dataclass
class CallTimeline:
    """Append-only mark store with first-occurrence semantics.

    ``mark`` records the first occurrence of a name only.  A repeated mark is
    not an error (providers re-emit), but it must not move the recorded instant,
    otherwise a late duplicate would fabricate a shorter gap.
    """

    path: str = "realtime"
    marks_ns: dict[str, int] = field(default_factory=dict)
    #: (turn index, mark name) -> first instant inside that response.
    turn_marks_ns: dict[tuple[int, str], int] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    _origin_ns: int = field(default_factory=time.perf_counter_ns, repr=False)

    # -- recording ---------------------------------------------------------
    def mark(self, name: str, *, monotonic_ns: int | None = None, turn: int | None = None) -> bool:
        """Record the first occurrence of ``name``; return False if already set.

        ``turn`` additionally records the instant inside that response, so a
        response-scoped gap can refuse to pair two different responses.
        """

        normalized = str(name or "").strip()
        if not normalized:
            return False
        observed = int(monotonic_ns) if monotonic_ns is not None else time.perf_counter_ns()
        if turn is not None:
            self.turn_marks_ns.setdefault((int(turn), normalized), observed)
        if normalized in self.marks_ns:
            return False
        self.marks_ns[normalized] = observed
        return True

    def bump(self, counter: str, delta: int = 1) -> int:
        key = str(counter or "").strip()
        if not key:
            return 0
        self.counters[key] = self.counters.get(key, 0) + int(delta)
        return self.counters[key]

    def has(self, name: str) -> bool:
        return str(name or "").strip() in self.marks_ns

    # -- derivation --------------------------------------------------------
    def gap_ms(self, from_mark: str, to_mark: str) -> float | None:
        start = self.marks_ns.get(str(from_mark or "").strip())
        end = self.marks_ns.get(str(to_mark or "").strip())
        if start is None or end is None:
            return None
        return (end - start) / 1_000_000

    def gap_ms_within_turn(self, from_mark: str, to_mark: str) -> float | None:
        """Measure one hop inside a single response, or report it unmeasured.

        The earliest response that observed both ends wins, so a later turn's
        audio can never be subtracted from an earlier turn's start.
        """

        start_name = str(from_mark or "").strip()
        end_name = str(to_mark or "").strip()
        turns = sorted({turn for turn, name in self.turn_marks_ns if name in (start_name, end_name)})
        for turn in turns:
            start = self.turn_marks_ns.get((turn, start_name))
            end = self.turn_marks_ns.get((turn, end_name))
            if start is not None and end is not None:
                return (end - start) / 1_000_000
        return None

    @property
    def gap_specs(self) -> tuple[GapSpec, ...]:
        return GAP_SETS.get(str(self.path or "").strip(), ())

    def gaps(self) -> dict[str, float | None]:
        return {spec.name: self._gap_for(spec) for spec in self.gap_specs}

    def _gap_for(self, spec: GapSpec) -> float | None:
        if spec.same_turn:
            return self.gap_ms_within_turn(spec.from_mark, spec.to_mark)
        return self.gap_ms(spec.from_mark, spec.to_mark)

    def unmeasured(self) -> list[str]:
        """Gaps whose endpoint marks were never observed on this path."""

        return [name for name, value in self.gaps().items() if value is None]

    def budget_verdicts(self) -> dict[str, dict[str, Any]]:
        verdicts: dict[str, dict[str, Any]] = {}
        for spec in self.gap_specs:
            if spec.budget_ms is None:
                continue
            observed = self._gap_for(spec)
            verdicts[spec.name] = {
                "observed_ms": observed,
                "budget_ms": spec.budget_ms,
                "within_budget": None if observed is None else observed <= spec.budget_ms,
            }
        return verdicts

    def summary(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "marks": sorted(self.marks_ns),
            "gaps_ms": self.gaps(),
            "unmeasured_gaps": self.unmeasured(),
            "budget_verdicts": self.budget_verdicts(),
            "counters": dict(self.counters),
            "elapsed_ms": (time.perf_counter_ns() - self._origin_ns) / 1_000_000,
        }

    # -- emission ----------------------------------------------------------
    def emit_marks(self) -> int:
        """Emit each recorded mark as a content-free observation fact."""

        emitted = 0
        for name in sorted(self.marks_ns):
            if emit_voice_observation(
                f"call.mark.{name}",
                once_key=f"call.mark.{name}",
                monotonic_ns=self.marks_ns[name],
                call_path=self.path,
            ):
                emitted += 1
        return emitted

    def emit_gaps(self) -> int:
        """Emit measured gaps only; unmeasured hops stay visible as absence."""

        emitted = 0
        for name, value in self.gaps().items():
            if value is None:
                continue
            if emit_voice_observation(
                f"call.gap.{name}",
                once_key=f"call.gap.{name}",
                call_path=self.path,
                gap_ms=round(float(value), 3),
            ):
                emitted += 1
        return emitted

    def emit_all(self) -> dict[str, int]:
        return {"marks": self.emit_marks(), "gaps": self.emit_gaps()}

    def as_report(self) -> Mapping[str, Any]:
        """Compact operator-facing projection (numbers only, no content)."""

        report = self.summary()
        report["marks_ns"] = dict(self.marks_ns)
        return report


__all__ = [
    "CallTimeline",
    "GAP_SETS",
    "GapSpec",
    "REALTIME_GAPS",
    "REALTIME_MARKS",
    "THREE_BOX_GAPS",
    "THREE_BOX_MARKS",
    "TWILIO_GAPS",
]
