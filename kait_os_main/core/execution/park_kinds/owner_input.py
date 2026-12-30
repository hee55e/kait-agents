"""`owner_input` as the second :class:`ParkKind` (M3).

The browser-auth kind answers "did the owner finish a login?". This one answers
the question that motivated the whole migration: "did the other side finally
move?" A turn can invite someone ("join me here, let's play"), park, and resume
on its own when that person shows up -- or when the owner simply replies.

Two shapes are allowed, because they are the same wait seen from two angles:

* **watched** -- a server-side condition (``http_json``) is polled by the park
  watcher, which reports ``condition_met``. This is what makes a park wake up
  without anyone calling in.
* **unwatched** -- no condition; the owner's next message is the evidence. The
  deadline is what keeps that from becoming a zombie.

``subject`` stays opaque identifiers only, exactly as the park core requires.
The condition itself is not opaque (a URL contains ``/``), so its canonical
digest is the identity and the argument shape is validated separately. Both
checks must pass; neither alone is enough to prove this is the call that parked.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID

from kait_os_main.core.execution.park_wait import (
    PARK_MAX_DEADLINE_SECONDS,
    PARK_MAX_WATCH_INTERVAL_SECONDS,
    PARK_MIN_DEADLINE_SECONDS,
    PARK_MIN_WATCH_INTERVAL_SECONDS,
    PARK_VERDICT_CANCELLED,
    PARK_VERDICT_CONDITION_MET,
    PARK_VERDICT_TIMED_OUT,
    PARK_WATCH_HTTP_JSON,
    PARK_WATCHER_PRODUCER,
    ParkJournalVocabulary,
    ParkVerificationRequired,
    ParkWait,
    ParkWatchSpec,
    register_park_kind,
)

OWNER_INPUT_KIND = "owner_input"
# The owner's own next message is a legitimate evidence producer: it is exactly
# how an unwatched park is meant to end.
OWNER_INPUT_PRODUCER = "owner"
PARK_TOOL_NAME = "park"

# The journal envelope stamps these trace fields into every event's ``data``
# (``ensure_event_trace_payload`` in ``core/common/events_parts/core/envelope``).
# They belong to the envelope, not to this kind's projection, so a round-trip
# comparison must ignore them. Comparing the whole dict instead made every real
# journal row fail the check, which left ``_restore_wait`` returning ``None``
# forever and a watched park with no watcher at all.
_ENVELOPE_OWNED_FIELDS = frozenset({"execution_id", "turn_id", "assistant_boundary_id"})

OWNER_INPUT_VOCABULARY = ParkJournalVocabulary(
    wait_event="owner_input_wait_admitted",
    wait_source="execution_owner_input_wait",
    checkpoint_event="owner_input_pre_wait_transcript_committed",
    evidence_event="owner_input_condition_committed",
    evidence_source="owner_input_producer",
    link_event="owner_input_successor_admitted",
    consumed_event="owner_input_receipt_consumed",
    idempotency_prefix="owner-input",
    uow_namespace="owner_input_wait",
    resume_source="owner_input_continuation",
    resume_key="owner_input_resume_locator",
    tool_name=PARK_TOOL_NAME,
    actor_name="ParkWatcher",
    park_reason="owner_input_wait",
    evidence_namespace="owner-input-evidence",
    successor_namespace="owner-input-successor",
)

# The park tool's call shape. ``condition`` and ``interval_seconds`` travel
# together: a watched park needs both, an unwatched one needs neither.
_REQUIRED_ARG_KEYS = frozenset({"action", "deadline_seconds"})
_WATCH_ARG_KEYS = frozenset({"condition", "interval_seconds"})
_CONDITION_REQUIRED = ("url", "json_path")

_RESULT_NAMES = {
    PARK_VERDICT_CONDITION_MET: "park_condition_met",
    PARK_VERDICT_TIMED_OUT: "park_timed_out",
    PARK_VERDICT_CANCELLED: "park_cancelled",
}


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _settled_result(name: str, evidence: Mapping | None) -> str:
    """The settled result, carrying what the watcher actually observed.

    The detail has to live *inside* ``result``. The model reads only that value --
    a sibling key on the event is projected away before the tool message is built
    -- so a detail stored beside the result would be as invisible as the journal
    row it came from. Without it the successor is told only that the park ended,
    which is the same information a timeout gives it.

    It is a string, not a mapping, because a small flat mapping is passed through
    the result projection unchanged: the tool message would then carry a mapping
    instead of the text the model reads. Measured, not assumed -- a flat
    ``{'outcome': ...}`` survives as a dict, while this string renders as
    ``OK park\n<name>: <detail>``.

    A park settled without an observation keeps the plain name, so the shape only
    grows when there is something real to report.
    """
    detail = evidence.get("detail") if isinstance(evidence, Mapping) else None
    if not isinstance(detail, str) or not detail:
        return name
    return f"{name}: {detail}"


def condition_digest(condition: Mapping[str, str]) -> str:
    """The opaque identity of a watch condition."""
    return hashlib.sha256(_canonical(dict(condition)).encode("utf-8")).hexdigest()


def _is_int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _watch_from_condition(condition: object, interval_seconds: object) -> ParkWatchSpec:
    """Validate a condition into the watch contract, or fail closed."""
    if not isinstance(condition, Mapping):
        raise ParkVerificationRequired("owner input condition must be a mapping")
    kind = condition.get("kind")
    if kind != PARK_WATCH_HTTP_JSON:
        raise ParkVerificationRequired(f"unsupported owner input condition kind {kind!r}")
    target = {key: condition[key] for key in condition if key != "kind"}
    if set(target) - {"url", "json_path", "changed_from", "equals"}:
        raise ParkVerificationRequired("owner input condition has unknown keys")
    if any(key not in target for key in _CONDITION_REQUIRED):
        raise ParkVerificationRequired("owner input condition needs url and json_path")
    if ("changed_from" in target) == ("equals" in target):
        raise ParkVerificationRequired(
            "owner input condition needs exactly one of changed_from or equals"
        )
    if not _is_int(interval_seconds, PARK_MIN_WATCH_INTERVAL_SECONDS, PARK_MAX_WATCH_INTERVAL_SECONDS):
        raise ParkVerificationRequired("owner input watch interval is out of range")
    spec = ParkWatchSpec(
        kind=PARK_WATCH_HTTP_JSON,
        target={key: str(value) for key, value in target.items()},
        interval_seconds=interval_seconds,
    )
    # The spec is the single source of truth for url/json_path/interval validity.
    # Constructing it does not validate, so ask it to bind here; otherwise a
    # non-http url would be admitted and only fail later, at park commit time.
    spec.journal_binding()
    return spec


def condition_from_watch(watch: ParkWatchSpec) -> dict[str, str]:
    return {"kind": watch.kind, **dict(watch.target)}


def owner_input_wait(
    *,
    source_execution_id: UUID,
    wait_id: UUID,
    tool_call_id: str,
    recursion_id: str,
    iteration: int,
    deadline_seconds: int,
    condition: Mapping[str, str] | None = None,
    interval_seconds: int | None = None,
) -> ParkWait:
    """Build one owner-input park, refusing anything unbounded or ambiguous.

    The deadline is mandatory here: this kind has no authority that expires the
    wait on its own, and an unbounded park is precisely the zombie the park core
    exists to prevent.
    """
    if not _is_int(deadline_seconds, PARK_MIN_DEADLINE_SECONDS, PARK_MAX_DEADLINE_SECONDS):
        raise ParkVerificationRequired("owner input deadline is out of range")
    if condition is None:
        if interval_seconds is not None:
            raise ParkVerificationRequired("owner input interval requires a condition")
        watch = None
        subject = {"condition_kind": "none", "deadline_seconds": str(deadline_seconds)}
    else:
        watch = _watch_from_condition(condition, interval_seconds)
        subject = {
            "condition_kind": watch.kind,
            "condition_digest": condition_digest(condition_from_watch(watch)),
            "deadline_seconds": str(deadline_seconds),
        }
    return ParkWait(
        source_execution_id=source_execution_id,
        wait_id=wait_id,
        kind=OWNER_INPUT_KIND,
        tool_call_id=tool_call_id,
        recursion_id=recursion_id,
        iteration=iteration,
        subject=subject,
        producers=(OWNER_INPUT_PRODUCER, PARK_WATCHER_PRODUCER),
        deadline_at=datetime.now(UTC) + timedelta(seconds=deadline_seconds),
        watch=watch,
    )


class OwnerInputParkKind:
    """Condition/owner waits resumed by the watcher, the owner, or the deadline."""

    kind = OWNER_INPUT_KIND
    # Nothing inside this kind expires the wait; the deadline must be explicit.
    self_bounded = False
    vocabulary = OWNER_INPUT_VOCABULARY

    def matches_occurrence(self, wait: ParkWait, args: object) -> bool:
        """Whether ``args`` is exactly the park call this wait suspended."""
        if not isinstance(args, Mapping) or args.get("action") != "wait":
            return False
        keys = set(args)
        if not _REQUIRED_ARG_KEYS <= keys or keys - _REQUIRED_ARG_KEYS - _WATCH_ARG_KEYS:
            return False
        if not _is_int(args["deadline_seconds"], PARK_MIN_DEADLINE_SECONDS, PARK_MAX_DEADLINE_SECONDS):
            return False
        # The wait keeps an absolute deadline, so the call's own deadline_seconds
        # is recorded in the subject; without this a different deadline would be
        # accepted as the same occurrence.
        if str(args["deadline_seconds"]) != wait.subject.get("deadline_seconds"):
            return False
        if wait.watch is None:
            # An unwatched park must not be claimed by a call that names a
            # condition: that would resume on evidence nobody is producing.
            return not (keys & _WATCH_ARG_KEYS)
        if keys & _WATCH_ARG_KEYS != _WATCH_ARG_KEYS:
            return False
        try:
            watch = _watch_from_condition(args["condition"], args["interval_seconds"])
        except ParkVerificationRequired:
            return False
        if watch.interval_seconds != wait.watch.interval_seconds:
            return False
        return condition_digest(condition_from_watch(watch)) == wait.subject.get("condition_digest")

    def require_transcript(self, wait: ParkWait, transcript: list[dict]) -> None:
        if not isinstance(transcript, list) or not transcript or not all(
            isinstance(message, dict) for message in transcript
        ):
            raise ParkVerificationRequired("owner input has no exact pre-wait transcript")
        tail = transcript[-1]
        calls = tail.get("tool_calls")
        if (
            tail.get("role") != "assistant"
            or not isinstance(calls, list)
            or len(calls) != 1
            or not isinstance(calls[0], dict)
            or calls[0].get("id") != wait.tool_call_id
            or calls[0].get("name") != PARK_TOOL_NAME
            or not self.matches_occurrence(wait, calls[0].get("args"))
            or any(message.get("tool_call_id") == wait.tool_call_id for message in transcript)
        ):
            raise ParkVerificationRequired("owner input has no exact unresolved assistant tail")

    def journal_binding(self, wait: ParkWait) -> dict:
        """New kinds have no legacy payload, so the neutral shape is the record."""
        return wait.journal_binding()

    def wait_from_binding(self, data: Mapping, *, source_execution_id: UUID) -> ParkWait:
        if not isinstance(data, Mapping):
            raise ParkVerificationRequired("invalid owner input wait payload")
        if data.get("kind") != OWNER_INPUT_KIND:
            raise ParkVerificationRequired("park wait is not an owner input wait")
        subject = data.get("subject")
        watch_payload = data.get("watch")
        try:
            watch = None
            if watch_payload is not None:
                if not isinstance(watch_payload, Mapping):
                    raise ParkVerificationRequired("invalid owner input watch payload")
                target = watch_payload.get("target")
                if not isinstance(target, Mapping):
                    raise ParkVerificationRequired("invalid owner input watch target")
                watch = _watch_from_condition(
                    {"kind": watch_payload.get("kind"), **dict(target)},
                    watch_payload.get("interval_seconds"),
                )
            deadline_raw = data.get("deadline_at")
            deadline = None if deadline_raw is None else datetime.fromisoformat(str(deadline_raw))
            wait = ParkWait(
                source_execution_id=source_execution_id,
                wait_id=UUID(str(data["wait_id"])),
                kind=OWNER_INPUT_KIND,
                tool_call_id=str(data["tool_call_id"]),
                recursion_id=str(data["recursion_id"]),
                iteration=data["iteration"],
                subject=dict(subject) if isinstance(subject, Mapping) else subject,
                producers=tuple(data["producers"]),
                deadline_at=deadline,
                watch=watch,
            )
            wait.journal_binding()
        except ParkVerificationRequired:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ParkVerificationRequired("invalid owner input wait payload") from exc
        # Round-trip proof: a payload that does not reproduce itself lost a field.
        # Only the fields this kind owns are compared; the envelope's own trace
        # fields are excluded above, and a payload carrying nothing else must
        # still reproduce itself exactly.
        stored = {
            key: value
            for key, value in dict(data).items()
            if key not in _ENVELOPE_OWNED_FIELDS
        }
        if wait.journal_binding() != stored:
            raise ParkVerificationRequired("owner input wait payload does not round-trip")
        return wait

    def allowed_producers(self) -> frozenset[str]:
        return frozenset({OWNER_INPUT_PRODUCER, PARK_WATCHER_PRODUCER})

    def build_prompt(self, wait: ParkWait) -> dict:
        prompt = {
            "interrupt_type": OWNER_INPUT_KIND,
            "park_reason": OWNER_INPUT_VOCABULARY.park_reason,
            "request_id": str(wait.wait_id),
            "tool_action": "wait",
            "deadline_at": None if wait.deadline_at is None else wait.deadline_at.isoformat(),
            "watched": wait.watch is not None,
        }
        if wait.watch is not None:
            # The owner sees what is being watched, never where credentials live.
            prompt["condition"] = {
                "kind": wait.watch.kind,
                "json_path": wait.watch.target.get("json_path"),
            }
        return prompt

    def settle_result(
        self, wait: ParkWait, verdict: str, evidence: Mapping | None = None,
    ) -> dict:
        result = _RESULT_NAMES.get(verdict)
        if result is None:
            raise ParkVerificationRequired(f"owner input cannot settle verdict {verdict!r}")
        return {
            "tool_name": PARK_TOOL_NAME,
            "tool_call_id": wait.tool_call_id,
            "status": "completed",
            "result": _settled_result(result, evidence),
        }


OWNER_INPUT_PARK_KIND = register_park_kind(OwnerInputParkKind())
