"""Kind-neutral park/resume identity contract (no authority, no I/O).

Park is one semantic transition: an execution stops at an exact tool cut,
releases its lease and session slot, and resumes only when a *named* evidence
producer reports an outcome. This module owns the identity and the invariants
that keep a park resumable; it performs no I/O and grants no authority.

Kind-specific behavior (occurrence matching, owner-facing prompt, settlement
result) belongs to a :class:`ParkKind` implementation. Everything else --
journal event names, idempotency keys, state transition, slot release,
successor admission, consume-once -- is owned by the park core so that kinds
cannot drift apart.

Two invariants exist because their absence produced real incidents:

* A park that names no evidence producer can never be resumed by anyone. The
  wait is admitted, the slot is released, and nothing in the system is
  responsible for waking it.
* A park without a deadline becomes a zombie. A HITL pending capability was
  once observed alive for 211 hours because nothing bounded it.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NoReturn, Protocol, runtime_checkable
from uuid import UUID

PARK_VERDICT_VERIFIED_SUCCESS = "verified_success"
PARK_VERDICT_CONDITION_MET = "condition_met"
PARK_VERDICT_TIMED_OUT = "timed_out"
PARK_VERDICT_CANCELLED = "cancelled"

PARK_VERDICTS = frozenset(
    {
        PARK_VERDICT_VERIFIED_SUCCESS,
        PARK_VERDICT_CONDITION_MET,
        PARK_VERDICT_TIMED_OUT,
        PARK_VERDICT_CANCELLED,
    }
)

# ``timed_out`` is a legitimate outcome, not a failure: the successor resumes
# and decides whether to keep waiting, ask the owner, or stop.
PARK_RESUMING_VERDICTS = frozenset(
    {PARK_VERDICT_VERIFIED_SUCCESS, PARK_VERDICT_CONDITION_MET, PARK_VERDICT_TIMED_OUT}
)

PARK_MIN_PRODUCERS = 1
PARK_MAX_PRODUCERS = 8
PARK_MIN_DEADLINE_SECONDS = 1
PARK_MAX_DEADLINE_SECONDS = 3600

# The watcher polls an external condition on the server's own clock. One second
# is the floor because a tighter loop buys nothing an owner can perceive and
# costs a request each time; the ceiling keeps a stale condition from being
# noticed only after the deadline it was meant to beat.
PARK_WATCH_HTTP_JSON = "http_json"
PARK_MIN_WATCH_INTERVAL_SECONDS = 1
PARK_MAX_WATCH_INTERVAL_SECONDS = 60

# The server-side watcher serves every kind, so its producer name is owned here
# rather than by whichever kind happened to need it first.
PARK_WATCHER_PRODUCER = "park_watcher"

_OPAQUE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}")


class ParkVerificationRequired(RuntimeError):
    """A park identity or invariant did not hold. Never a retryable condition."""


def _opaque(value: object) -> bool:
    return isinstance(value, str) and _OPAQUE_ID.fullmatch(value) is not None


def _valid_producers(value: object) -> bool:
    return (
        isinstance(value, tuple)
        and PARK_MIN_PRODUCERS <= len(value) <= PARK_MAX_PRODUCERS
        and all(_opaque(item) for item in value)
        and len(set(value)) == len(value)
    )


def _valid_deadline(value: object) -> bool:
    # A restored wait may already be past its deadline; that is settled by the
    # watcher or recovery as ``timed_out``. Only tz-awareness is structural.
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


@dataclass(frozen=True, slots=True)
class ParkJournalVocabulary:
    """The names a kind writes to the journal.

    The park core owns the *sequence and invariants* of a park transition; the
    kind owns the *names* it is recorded under. Names stay kind-owned because a
    migrated kind must keep its existing journal rows readable: recovery and
    validation look rows up by these exact keys, so renaming them in the same
    step as a refactor would strand already-parked executions.
    """

    wait_event: str
    wait_source: str
    checkpoint_event: str
    evidence_event: str
    evidence_source: str
    link_event: str
    consumed_event: str
    idempotency_prefix: str
    uow_namespace: str
    resume_source: str
    resume_key: str
    tool_name: str
    actor_name: str
    park_reason: str
    evidence_namespace: str
    successor_namespace: str


@dataclass(frozen=True, slots=True)
class ParkObservation:
    """One external observation, kept separate from the settlement it causes."""

    met: bool
    detail: str


@dataclass(frozen=True, slots=True)
class ParkWatchContext:
    """Capabilities a watch source may use, injected instead of imported.

    The park core must not import an HTTP client or the browser services: the
    contract of *what a watch is* lives here, while *how it is observed* is the
    source's business. A source therefore receives its capabilities through this
    context. Either capability may be ``None`` when the caller cannot supply it,
    and a source that needs one must fail closed rather than report that it
    observed something it never looked at.
    """

    fetch_json: Callable[[str], Awaitable[object]] | None = None
    observe_login: Callable[..., Awaitable[object]] | None = None
    # The wait's own opaque binding, so a source that observes a specific
    # external object (a browser tab, a challenge) can name it without the
    # watcher having to special-case that source.
    subject: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class ParkWatchSource(Protocol):
    """The only surface where watch sources are allowed to differ.

    ``ParkKind`` answers "what happened to this park?"; a watch source answers
    "has the external state it waits on moved?". Keeping the second axis closed
    to one hard-coded fetcher is what made a browser-shaped condition
    unrepresentable even though the park spine already admitted it.
    """

    kind: str

    def normalize_target(self, target: Mapping) -> dict[str, str]:
        """Validate and canonicalize this source's target, or fail closed.

        Used in both directions: at admission, and when a stored payload is
        rebuilt. A canonical form that does not reproduce itself would make a
        restored watch unreadable, so this must be idempotent over its output.
        """

    async def observe(self, spec: ParkWatchSpec, context: ParkWatchContext) -> ParkObservation:
        """Read the external state once and report whether the condition holds."""


@dataclass(frozen=True, slots=True)
class ParkWatchSpec:
    """A condition the server watches on the park's behalf.

    Without this, a park whose resumer is a human has no evidence producer at
    all: nothing would ever observe that the owner finally moved. The watcher
    turns an external state change into evidence, so the wait can resume even
    though nobody called in.

    ``changed_from`` and ``equals`` are mutually exclusive: the first says "wake
    me when this is no longer the value I saw", the second says "wake me when
    this becomes true". Both are expressed against one JSON path so the
    condition stays checkable by a single fetch.
    """

    kind: str
    target: Mapping[str, str]
    interval_seconds: int

    def journal_binding(self) -> dict:
        """Canonical on-disk payload, owned by whichever source implements it.

        The spec keeps the *shape* (kind, target, interval) because already
        parked rows must stay readable across releases; the source owns what a
        valid target for its kind is. Validation therefore lives with the
        implementation instead of in this dataclass, so a new source cannot be
        added while this method still silently rejects it.
        """
        source = get_watch_source(self.kind)
        if not isinstance(self.target, Mapping):
            raise ParkVerificationRequired("park watch target must be a mapping")
        target = source.normalize_target(self.target)
        if type(self.interval_seconds) is not int or not (
            PARK_MIN_WATCH_INTERVAL_SECONDS <= self.interval_seconds <= PARK_MAX_WATCH_INTERVAL_SECONDS
        ):
            raise ParkVerificationRequired("park watch interval is out of range")
        return {
            "kind": self.kind,
            "target": target,
            "interval_seconds": self.interval_seconds,
        }


def opaque_identifier(value: object) -> bool:
    """Public spelling of the opaque-id check, shared by kind and source modules.

    Watch sources validate their own targets, so they need the same definition of
    "opaque" the park core enforces. Restating the pattern in each source would
    let the two drift, which is the failure this whole registry exists to stop.
    """
    return _opaque(value)


_WATCH_SOURCES: dict[str, ParkWatchSource] = {}

# Every watch source shipped with the runtime. Same import-order reasoning as
# ``_BUILTIN_KIND_MODULES``: a process that only reads a parked row must still
# resolve the source that admitted it, or a restored watch looks unregistered.
_BUILTIN_WATCH_SOURCE_MODULES = (
    "kait_os_main.core.execution.park_watch_sources.http_json",
    "kait_os_main.core.execution.park_watch_sources.browser_probe",
)
_builtin_watch_sources_loaded = False


def _load_builtin_watch_sources() -> None:
    """Import the shipped sources once, so registration is import-order free.

    Deferred because each source module imports this one at module scope.
    """
    global _builtin_watch_sources_loaded
    if _builtin_watch_sources_loaded:
        return
    _builtin_watch_sources_loaded = True
    from importlib import import_module

    for module_name in _BUILTIN_WATCH_SOURCE_MODULES:
        import_module(module_name)


def register_watch_source(source: ParkWatchSource) -> ParkWatchSource:
    """Register one watch source. Re-registration must be identical."""
    name = getattr(source, "kind", None)
    if not _opaque(name):
        raise ParkVerificationRequired("park watch source must declare an opaque kind name")
    existing = _WATCH_SOURCES.get(name)
    if existing is not None and type(existing) is not type(source):
        raise ParkVerificationRequired(
            f"park watch kind {name} is already owned by another implementation"
        )
    _WATCH_SOURCES[name] = source
    return source


def get_watch_source(name: object) -> ParkWatchSource:
    if not _opaque(name):
        raise ParkVerificationRequired("invalid park watch kind name")
    _load_builtin_watch_sources()
    source = _WATCH_SOURCES.get(name)
    if source is None:
        raise ParkVerificationRequired(f"park watch kind {name} is not registered")
    return source


def registered_watch_sources() -> tuple[str, ...]:
    _load_builtin_watch_sources()
    return tuple(sorted(_WATCH_SOURCES))


@dataclass(frozen=True, slots=True)
class ParkWait:
    """One admitted park, identified independently of its kind.

    ``subject`` carries the kind's opaque binding (for browser auth: challenge
    and browser target identity). ``producers`` names who may resume this wait;
    an empty set is rejected because it makes the park unresumable.
    """

    source_execution_id: UUID
    wait_id: UUID
    kind: str
    tool_call_id: str
    recursion_id: str
    iteration: int
    subject: Mapping[str, str]
    producers: tuple[str, ...]
    deadline_at: datetime | None
    # Present when the server must observe an external condition. ``subject``
    # stays opaque identifiers only, so the watch lives in its own field.
    watch: ParkWatchSpec | None = None

    def journal_binding(self) -> dict:
        """Canonical kind-neutral journal payload for one admitted wait."""
        if not all(
            isinstance(value, UUID) and value.int
            for value in (self.source_execution_id, self.wait_id)
        ):
            raise ParkVerificationRequired("invalid park wait identity")
        if (
            type(self.iteration) is not int
            or self.iteration < 0
            or not _opaque(self.kind)
            or not _opaque(self.tool_call_id)
            or not _opaque(self.recursion_id)
        ):
            raise ParkVerificationRequired("invalid park wait identity")
        if not isinstance(self.subject, Mapping) or not self.subject:
            raise ParkVerificationRequired("park wait subject must be a non-empty mapping")
        if not all(_opaque(key) and _opaque(value) for key, value in self.subject.items()):
            raise ParkVerificationRequired("park wait subject must hold opaque identifiers")
        if not _valid_producers(self.producers):
            raise ParkVerificationRequired("park wait must name at least one evidence producer")
        if self.deadline_at is not None and not _valid_deadline(self.deadline_at):
            raise ParkVerificationRequired("park wait deadline must be a tz-aware instant")
        return {
            "wait_id": str(self.wait_id),
            "kind": self.kind,
            "tool_call_id": self.tool_call_id,
            "recursion_id": self.recursion_id,
            "iteration": self.iteration,
            "subject": dict(self.subject),
            "producers": list(self.producers),
            "deadline_at": (
                None if self.deadline_at is None
                else self.deadline_at.astimezone(UTC).isoformat()
            ),
            **({"watch": self.watch.journal_binding()} if self.watch is not None else {}),
        }

    def allows_producer(self, producer: str) -> bool:
        return _opaque(producer) and producer in self.producers


@dataclass(frozen=True, slots=True)
class ParkWaitResume:
    """A verified park outcome, ready for the successor to settle.

    Kind-neutral on purpose: the successor needs the wait, the committed evidence
    and the verdict, and nothing else. The kind derives the tool result from those
    through ``settle_result``, so a new kind resumes without touching the settle
    path.
    """

    wait: ParkWait
    evidence_id: UUID
    verdict: str
    # The producer's own observation, read back from the committed evidence row.
    # Display only: the verdict is the authority and is re-derived from the row by
    # ``consume_park_receipt``, so a caller cannot upgrade an outcome by editing
    # this. It rides here because the successor otherwise learns only that the
    # park ended, never what was seen -- the detail was committed to the journal
    # and then dropped on the way to the model.
    evidence: Mapping | None = None


@dataclass(frozen=True, slots=True)
class ParkWaitOffer:
    """Private producer contract for suspending a turn at one park occurrence.

    ``activate`` receives a success-only callback; retry or abort must never call
    it. Activation runs after the park commits, with no execution DB transaction
    open.
    """

    wait: ParkWait
    # The producer that this offer's activation will report, and the verdict it
    # asserts. The producer knows both; the runner only commits them, so the
    # neutral path never names a kind. ``None`` for a kind whose activation
    # publishes nothing (the park watcher settles those from the journal), and
    # the runner then refuses to commit evidence through this offer.
    evidence_producer: str | None
    evidence_verdict: str | None
    owner_user_id: UUID
    session_id: UUID
    activate: Callable[[Callable[[], Awaitable[UUID]]], Awaitable[None]] = field(repr=False)


@dataclass(slots=True)
class ParkOfferSlot:
    execution_id: UUID
    offer: ParkWaitOffer | None = None


class ParkWaitOffered(BaseException):
    """Bypass ordinary tool-result normalization; recursion validates the offer."""


park_offer_slot: ContextVar[ParkOfferSlot | None] = ContextVar("park_offer_slot", default=None)


def offer_park_wait(offer: ParkWaitOffer) -> NoReturn:
    """Suspend the trusted producer's tool dispatch, never return a tool result."""
    slot = park_offer_slot.get()
    if slot is None or slot.execution_id != offer.wait.source_execution_id or slot.offer is not None:
        raise ParkVerificationRequired("park has no exact executing offer slot")
    validate_park_wait(offer.wait)
    if offer.evidence_producer is not None:
        if offer.evidence_producer not in offer.wait.producers:
            raise ParkVerificationRequired("park offer names a producer that may not resume this wait")
        validate_park_verdict(offer.evidence_verdict)
    elif offer.evidence_verdict is not None:
        raise ParkVerificationRequired("park offer names a verdict without a producer")
    if not callable(offer.activate):
        raise ParkVerificationRequired("park offer has no activation")
    slot.offer = offer
    raise ParkWaitOffered()


class ParkWaitRequested(BaseException):
    """Non-error control handoff from the recursion boundary to the owned runner."""

    def __init__(self, offer: ParkWaitOffer, transcript: list[dict]) -> None:
        super().__init__("park requested")
        self.offer = offer
        self.transcript = transcript


@runtime_checkable
class ParkKind(Protocol):
    """The only surface where park kinds are allowed to differ."""

    kind: str
    # True when the kind's own authority expires the wait (browser auth: the OTP
    # challenge TTL). Such a kind may omit ``deadline_at``; every other kind must
    # supply one, so an unbounded park cannot be admitted.
    self_bounded: bool
    vocabulary: ParkJournalVocabulary

    def matches_occurrence(self, wait: ParkWait, args: object) -> bool:
        """Whether ``args`` is exactly the tool call this wait suspended."""

    def require_transcript(self, wait: ParkWait, transcript: list[dict]) -> None:
        """Reject a restored transcript that is not this exact unresolved call."""

    def journal_binding(self, wait: ParkWait) -> dict:
        """The kind's on-disk wait payload (must stay readable across releases)."""

    def wait_from_binding(self, data: Mapping, *, source_execution_id: UUID) -> ParkWait:
        """Rebuild a wait from its journal payload, or fail closed.

        ``source_execution_id`` comes from the journal row, not the payload: a
        kind's payload describes the wait, while the row owns which execution
        admitted it.
        """

    def allowed_producers(self) -> frozenset[str]:
        """Evidence producers permitted to resume this kind."""

    def build_prompt(self, wait: ParkWait) -> dict:
        """Owner-facing display metadata for the parked wait."""

    def settle_result(
        self, wait: ParkWait, verdict: str, evidence: Mapping | None = None,
    ) -> dict:
        """The tool result event that settles the suspended occurrence.

        ``evidence`` is the producer's committed observation, when it made one.
        """


_PARK_KINDS: dict[str, ParkKind] = {}

# Every kind shipped with the runtime. Registration must not depend on which
# module a caller happened to import first: a process that only touched the
# park tool would otherwise be unable to read a browser-auth park admitted by
# another process, and the failure would look like "kind is not registered".
_BUILTIN_KIND_MODULES = (
    "kait_os_main.core.execution.park_kinds.browser_auth",
    "kait_os_main.core.execution.park_kinds.owner_input",
)
_builtin_kinds_loaded = False


def _load_builtin_kinds() -> None:
    """Import the shipped kinds once, so registration is import-order free.

    Deferred because each kind module imports this one at module scope.
    """
    global _builtin_kinds_loaded
    if _builtin_kinds_loaded:
        return
    _builtin_kinds_loaded = True
    from importlib import import_module

    for module_name in _BUILTIN_KIND_MODULES:
        import_module(module_name)



def register_park_kind(kind: ParkKind) -> ParkKind:
    """Register one kind implementation. Re-registration must be identical."""
    name = getattr(kind, "kind", None)
    if not _opaque(name):
        raise ParkVerificationRequired("park kind must declare an opaque kind name")
    existing = _PARK_KINDS.get(name)
    if existing is not None and type(existing) is not type(kind):
        raise ParkVerificationRequired(f"park kind {name} is already owned by another implementation")
    _PARK_KINDS[name] = kind
    return kind


def get_park_kind(name: object) -> ParkKind:
    if not _opaque(name):
        raise ParkVerificationRequired("invalid park kind name")
    _load_builtin_kinds()
    kind = _PARK_KINDS.get(name)
    if kind is None:
        raise ParkVerificationRequired(f"park kind {name} is not registered")
    return kind


def registered_park_kinds() -> tuple[str, ...]:
    _load_builtin_kinds()
    return tuple(sorted(_PARK_KINDS))


def park_intent_tool_names() -> frozenset[str]:
    """Tool names whose calls may park, so their intent row must reach the journal.

    Park verification proves the cut by finding exactly one unresolved occurrence
    whose journal intent matches the wait. A non-streaming run only journals tool
    intent for tools named here, so a kind missing from this set could never park.

    Loading the builtins first is not optional: this predicate runs at tool
    dispatch, which can be reached before any other call has loaded the kind
    modules. Reading ``_PARK_KINDS`` directly would then answer "no tool may
    park" and silently skip the intent row that park verification requires.
    """
    _load_builtin_kinds()
    return frozenset(kind.vocabulary.tool_name for kind in _PARK_KINDS.values())


def validate_park_wait(wait: ParkWait) -> ParkKind:
    """Structural identity plus kind/producer agreement, in one place."""
    if not isinstance(wait, ParkWait):
        raise ParkVerificationRequired("invalid park wait")
    wait.journal_binding()
    kind = get_park_kind(wait.kind)
    allowed = kind.allowed_producers()
    if not isinstance(allowed, frozenset) or not allowed:
        raise ParkVerificationRequired(f"park kind {wait.kind} declares no evidence producer")
    if wait.deadline_at is None and not getattr(kind, "self_bounded", False):
        raise ParkVerificationRequired(
            f"park kind {wait.kind} has no external expiry and must carry a deadline"
        )
    if not set(wait.producers) <= allowed:
        raise ParkVerificationRequired(
            f"park wait names a producer {wait.kind} does not allow"
        )
    return kind


def validate_park_verdict(verdict: object) -> str:
    if not isinstance(verdict, str) or verdict not in PARK_VERDICTS:
        raise ParkVerificationRequired("invalid park verdict")
    return verdict
