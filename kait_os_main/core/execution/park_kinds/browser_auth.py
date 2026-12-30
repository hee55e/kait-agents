"""`browser_auth` as the first :class:`ParkKind` implementation (M1/M2).

This module adds no new policy. It adapts the existing, security-critical
browser-auth judgments onto the kind-neutral park contract by *calling* them,
never by restating them:

* ``matches_occurrence`` -> :func:`matches_browser_auth_tool_args`
* ``require_transcript`` -> :func:`require_browser_auth_transcript`

The adapter's other real work is lossless projection between
:class:`~kait_os_main.core.execution.park_wait.ParkWait` and the legacy
:class:`~kait_os_main.core.execution.browser_auth_wait.BrowserAuthWait`. A
projection that cannot round-trip exactly is a contract violation, not a
degraded match, so it fails closed.

``vocabulary`` deliberately reproduces the names this kind already writes. A
parked execution from an earlier release must stay readable, so the migration
changes *who owns* those names, never the names themselves.
"""
from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from kait_os_main.core.execution.browser_auth_wait import (
    BROWSER_AUTH_PARK_REASON,
    BROWSER_AUTH_RESUME_KEY,
    BROWSER_AUTH_RESUME_SOURCE,
    BROWSER_AUTH_TOOL_ACTION,
    BrowserAuthVerificationRequired,
    BrowserAuthWait,
    matches_browser_auth_tool_args,
    require_browser_auth_transcript,
)
from kait_os_main.core.execution.park_wait import (
    PARK_VERDICT_CANCELLED,
    PARK_VERDICT_TIMED_OUT,
    PARK_VERDICT_VERIFIED_SUCCESS,
    PARK_WATCHER_PRODUCER,
    ParkJournalVocabulary,
    ParkVerificationRequired,
    ParkWait,
    register_park_kind,
)

BROWSER_AUTH_KIND = "browser_auth"
BROWSER_AUTH_VERIFIER_PRODUCER = "browser_auth_verifier"

BROWSER_AUTH_VOCABULARY = ParkJournalVocabulary(
    wait_event="browser_auth_wait_admitted",
    wait_source="execution_browser_auth_wait",
    checkpoint_event="browser_auth_pre_wait_transcript_committed",
    evidence_event="browser_auth_verification_committed",
    evidence_source="browser_auth_verifier",
    link_event="browser_auth_successor_admitted",
    consumed_event="browser_auth_receipt_consumed",
    idempotency_prefix="browser-auth",
    uow_namespace="browser_auth_wait",
    resume_source=BROWSER_AUTH_RESUME_SOURCE,
    resume_key=BROWSER_AUTH_RESUME_KEY,
    tool_name="browser",
    actor_name="BrowserAuthVerifier",
    park_reason=BROWSER_AUTH_PARK_REASON,
    evidence_namespace="verified-browser-auth",
    successor_namespace="browser-auth-successor",
)

# The kind-neutral subject carries exactly the legacy wait's opaque browser
# identity. Keeping this list explicit means a future field addition to
# BrowserAuthWait cannot silently escape the projection.
_SUBJECT_KEYS = (
    "challenge_id",
    "browser_runtime_id",
    "browser_session_id",
    "browser_target_id",
    "browser_generation",
)

_VERDICT_RESULTS = {
    PARK_VERDICT_VERIFIED_SUCCESS: "browser_auth_verified",
    PARK_VERDICT_TIMED_OUT: "browser_auth_timed_out",
    PARK_VERDICT_CANCELLED: "browser_auth_cancelled",
}


def _subject_from_wait(wait: BrowserAuthWait) -> dict[str, str]:
    """Project a legacy wait onto the neutral subject, refusing lossy input."""
    binding = wait.journal_binding()
    return {key: binding[key] for key in _SUBJECT_KEYS}


def _wait_from_park(park: ParkWait) -> BrowserAuthWait:
    """Reconstruct the legacy wait exactly, or fail closed.

    ``subject`` is untrusted until proven to be the complete browser identity;
    a partial or extra key set would otherwise let a malformed park reach the
    security-critical matcher with a hollow binding.
    """
    if not isinstance(park, ParkWait):
        raise ParkVerificationRequired("invalid park wait")
    if park.kind != BROWSER_AUTH_KIND:
        raise ParkVerificationRequired("park wait is not a browser auth wait")
    subject = park.subject
    if not isinstance(subject, Mapping) or set(subject) != set(_SUBJECT_KEYS):
        raise ParkVerificationRequired("browser auth subject is not the complete browser identity")
    try:
        challenge_id = UUID(str(subject["challenge_id"]))
    except (TypeError, ValueError):
        raise ParkVerificationRequired("invalid browser auth challenge identity") from None
    try:
        wait = BrowserAuthWait(
            source_execution_id=park.source_execution_id,
            wait_id=park.wait_id,
            challenge_id=challenge_id,
            tool_call_id=park.tool_call_id,
            browser_runtime_id=str(subject["browser_runtime_id"]),
            browser_session_id=str(subject["browser_session_id"]),
            browser_target_id=str(subject["browser_target_id"]),
            browser_generation=str(subject["browser_generation"]),
            recursion_id=park.recursion_id,
            iteration=park.iteration,
        )
        wait.journal_binding()
    except BrowserAuthVerificationRequired as exc:
        raise ParkVerificationRequired(str(exc)) from None
    # Round-trip proof: the reconstruction must reproduce the subject byte for
    # byte, otherwise the projection lost or altered a field.
    if _subject_from_wait(wait) != dict(subject):
        raise ParkVerificationRequired("browser auth subject does not round-trip")
    return wait


def park_from_legacy(
    wait: BrowserAuthWait,
    *,
    producers: tuple[str, ...] | None = None,
    deadline_at=None,
) -> ParkWait:
    """Lift an existing :class:`BrowserAuthWait` onto the neutral contract."""
    return ParkWait(
        source_execution_id=wait.source_execution_id,
        wait_id=wait.wait_id,
        kind=BROWSER_AUTH_KIND,
        tool_call_id=wait.tool_call_id,
        recursion_id=wait.recursion_id,
        iteration=wait.iteration,
        subject=_subject_from_wait(wait),
        producers=producers or (BROWSER_AUTH_VERIFIER_PRODUCER,),
        deadline_at=deadline_at,
    )


class BrowserAuthParkKind:
    """Browser-auth strategy: OTP/login waits resumed by the verifier."""

    kind = BROWSER_AUTH_KIND
    # The OTP challenge carries its own TTL, so the wait expires without a park
    # deadline. This is the one kind allowed to omit ``deadline_at``.
    self_bounded = True
    vocabulary = BROWSER_AUTH_VOCABULARY

    def matches_occurrence(self, wait: ParkWait, args: object) -> bool:
        return matches_browser_auth_tool_args(_wait_from_park(wait), args)

    def require_transcript(self, wait: ParkWait, transcript: list[dict]) -> None:
        try:
            require_browser_auth_transcript(_wait_from_park(wait), transcript)
        except BrowserAuthVerificationRequired as exc:
            raise ParkVerificationRequired(str(exc)) from None

    def journal_binding(self, wait: ParkWait) -> dict:
        """The legacy on-disk payload, so already-parked rows stay readable."""
        return _wait_from_park(wait).journal_binding()

    def wait_from_binding(self, data: Mapping, *, source_execution_id: UUID) -> ParkWait:
        if not isinstance(data, Mapping):
            raise ParkVerificationRequired("invalid browser auth wait payload")
        try:
            legacy = BrowserAuthWait(
                source_execution_id=source_execution_id,
                wait_id=UUID(str(data["wait_id"])),
                challenge_id=UUID(str(data["challenge_id"])),
                tool_call_id=str(data["tool_call_id"]),
                browser_runtime_id=str(data["browser_runtime_id"]),
                browser_session_id=str(data["browser_session_id"]),
                browser_target_id=str(data["browser_target_id"]),
                browser_generation=str(data["browser_generation"]),
                recursion_id=str(data["recursion_id"]),
                iteration=data["iteration"],
            )
            legacy.journal_binding()
        except (KeyError, TypeError, ValueError) as exc:
            raise ParkVerificationRequired("invalid browser auth wait payload") from exc
        except BrowserAuthVerificationRequired as exc:
            raise ParkVerificationRequired(str(exc)) from None
        return park_from_legacy(legacy)

    def allowed_producers(self) -> frozenset[str]:
        # The verifier is the only authority that may assert a verified login.
        # The watcher may only report that the deadline passed.
        return frozenset({BROWSER_AUTH_VERIFIER_PRODUCER, PARK_WATCHER_PRODUCER})

    def build_prompt(self, wait: ParkWait) -> dict:
        legacy = _wait_from_park(wait)
        return {
            "interrupt_type": BROWSER_AUTH_KIND,
            "park_reason": BROWSER_AUTH_PARK_REASON,
            "request_id": str(legacy.wait_id),
            "challenge_id": str(legacy.challenge_id),
            "tool_action": BROWSER_AUTH_TOOL_ACTION,
        }

    def settle_result(
        self, wait: ParkWait, verdict: str, evidence: Mapping | None = None,
    ) -> dict:
        # ``evidence`` is accepted for the shared kind contract and ignored: this
        # kind's outcome is the verifier's verdict, and it has no observation of
        # its own to report. The legacy result shape is kept byte-identical.
        legacy = _wait_from_park(wait)
        result = _VERDICT_RESULTS.get(verdict)
        if result is None:
            raise ParkVerificationRequired(f"browser auth cannot settle verdict {verdict!r}")
        return {
            "tool_name": "browser",
            "tool_call_id": legacy.tool_call_id,
            "status": "completed",
            "result": result,
        }


BROWSER_AUTH_PARK_KIND = register_park_kind(BrowserAuthParkKind())
