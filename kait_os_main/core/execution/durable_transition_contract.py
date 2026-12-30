"""Layer-neutral contracts for commit-before-admission transitions."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Protocol

from kait_os_main.utils.json_utils import safe_json_dumps

DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION = 1
DURABLE_TRANSITION_DATA_FIELD = "durable_transition"
DEFAULT_DURABLE_TRANSITION_SOURCE = "durable_transition_barrier"


class DurableTransitionError(RuntimeError):
    """Base failure for the commit-before-admission boundary."""


class DurableTransitionConflict(DurableTransitionError):
    """The same durable identity resolves to incompatible semantic content."""


class DurableTransitionVerificationRequired(DurableTransitionError):
    """A committed outcome cannot be proven safe for projection or admission."""


class ReceiptFreshnessPolicy(str, Enum):
    AT_LEAST_CUT = "at_least_cut"
    EXACT_TAIL = "exact_tail"
    EXPECTED_SUCCESSOR = "expected_successor"


class ReceiptValidationStatus(str, Enum):
    VALID = "valid"
    REJECTED_MISSING = "rejected_missing"
    REJECTED_WRONG_OWNER = "rejected_wrong_owner"
    REJECTED_WRONG_KIND = "rejected_wrong_kind"
    REJECTED_STALE = "rejected_stale"
    REJECTED_AMBIGUOUS = "rejected_ambiguous"
    VERIFICATION_REQUIRED = "verification_required"


@dataclass(frozen=True, slots=True)
class DurableParticipantRef:
    kind: str
    stable_id: str
    owner_scope: str
    expected_version_or_status: str | None = None
    digest: str | None = None


@dataclass(frozen=True, slots=True)
class DurableTransitionSpec:
    transition_kind: str
    transition_id: str
    execution_id: Any
    event_type: str
    idempotency_key: str
    data: Mapping[str, Any] = field(default_factory=dict)
    session_id: Any | None = None
    ai_instance_id: Any | None = None
    user_id: Any | None = None
    turn_id: Any | None = None
    stream_id: str | None = None
    source: str = DEFAULT_DURABLE_TRANSITION_SOURCE
    expected_predecessor_seq: int | None = None
    participant_refs: tuple[DurableParticipantRef, ...] = ()
    process_generation: str | None = None
    require_process_generation: bool = False


@dataclass(frozen=True, slots=True)
class DurableTransitionReceipt:
    schema_version: int
    transition_kind: str
    transition_id: str
    idempotency_key: str
    execution_id: str
    session_id: str | None
    user_id: str | None
    ai_instance_id: str | None
    turn_id: str | None
    journal_event_id: str
    journal_event_type: str
    semantic_kind: str | None
    committed_seq: int
    predecessor_seq: int | None
    process_generation: str | None
    participant_refs: tuple[DurableParticipantRef, ...]
    participant_digest: str
    transition_payload_digest: str
    committed_at: datetime | None


@dataclass(frozen=True, slots=True)
class DurableTransitionContext:
    spec: DurableTransitionSpec
    participant_refs: tuple[DurableParticipantRef, ...]
    transition_payload_digest: str
    participant_digest: str
    candidate_receipt: DurableTransitionReceipt

    def receipt_transport(self) -> dict[str, Any]:
        return transition_receipt_to_dict(self.candidate_receipt)


class TransitionParticipant(Protocol):
    async def prepare(self, db: Any, context: DurableTransitionContext) -> None:
        """Mutate/flush only; outward I/O and transaction ownership are forbidden."""


ParticipantCallable = Callable[[Any, DurableTransitionContext], Awaitable[None] | None]
ParticipantVerifier = Callable[[Any, DurableParticipantRef], Awaitable[bool] | bool]
PreJournalParticipantCallable = Callable[[Any, DurableTransitionSpec], Awaitable[None] | None]
PostPreJournalSpecFinalizer = Callable[
    [Any, DurableTransitionSpec],
    Awaitable[DurableTransitionSpec] | DurableTransitionSpec,
]


@dataclass(frozen=True, slots=True)
class ReceiptRequirement:
    expected_transition_kind: str | None = None
    expected_transition_data: Mapping[str, Any] | None = None
    expected_execution_id: Any | None = None
    expected_session_id: Any | None = None
    expected_user_id: Any | None = None
    expected_ai_instance_id: Any | None = None
    expected_turn_id: Any | None = None
    expected_process_generation: str | None = None
    require_current_process_generation: bool = False
    allow_execution_state_status_drift: bool = False
    freshness_policy: ReceiptFreshnessPolicy = ReceiptFreshnessPolicy.AT_LEAST_CUT
    expected_successor_seq: int | None = None
    required_participant_kinds: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ReceiptValidationResult:
    status: ReceiptValidationStatus
    reason: str
    receipt: DurableTransitionReceipt | None = None
    current_tail_seq: int | None = None

    @property
    def accepted(self) -> bool:
        return self.status is ReceiptValidationStatus.VALID


def _required_text(value: Any, *, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _optional_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _participant_ref_to_dict(ref: DurableParticipantRef) -> dict[str, Any]:
    return {
        "kind": _required_text(ref.kind, field_name="participant kind"),
        "stable_id": _required_text(ref.stable_id, field_name="participant stable_id"),
        "owner_scope": _required_text(ref.owner_scope, field_name="participant owner_scope"),
        "expected_version_or_status": _optional_text(ref.expected_version_or_status),
        "digest": _optional_text(ref.digest),
    }


def _participant_ref_from_dict(value: Any) -> DurableParticipantRef:
    if not isinstance(value, Mapping):
        raise ValueError("durable transition participant ref must be an object")
    return DurableParticipantRef(
        kind=_required_text(value.get("kind"), field_name="participant kind"),
        stable_id=_required_text(value.get("stable_id"), field_name="participant stable_id"),
        owner_scope=_required_text(value.get("owner_scope"), field_name="participant owner_scope"),
        expected_version_or_status=_optional_text(value.get("expected_version_or_status")),
        digest=_optional_text(value.get("digest")),
    )


def transition_receipt_to_dict(receipt: DurableTransitionReceipt) -> dict[str, Any]:
    """Serialize the bounded immutable receipt without transition payload data."""

    return {
        "schema_version": receipt.schema_version,
        "transition_kind": receipt.transition_kind,
        "transition_id": receipt.transition_id,
        "idempotency_key": receipt.idempotency_key,
        "execution_id": receipt.execution_id,
        "session_id": receipt.session_id,
        "user_id": receipt.user_id,
        "ai_instance_id": receipt.ai_instance_id,
        "turn_id": receipt.turn_id,
        "journal_event_id": receipt.journal_event_id,
        "journal_event_type": receipt.journal_event_type,
        "semantic_kind": receipt.semantic_kind,
        "committed_seq": receipt.committed_seq,
        "predecessor_seq": receipt.predecessor_seq,
        "process_generation": receipt.process_generation,
        "participant_refs": [
            _participant_ref_to_dict(ref) for ref in receipt.participant_refs
        ],
        "participant_digest": receipt.participant_digest,
        "transition_payload_digest": receipt.transition_payload_digest,
        "committed_at": (
            receipt.committed_at.isoformat() if receipt.committed_at is not None else None
        ),
    }


def transition_receipt_from_dict(value: Mapping[str, Any]) -> DurableTransitionReceipt:
    """Reconstruct a receipt reference; callers must still validate freshness."""

    if not isinstance(value, Mapping):
        raise ValueError("durable transition receipt must be an object")
    schema_version = value.get("schema_version")
    if schema_version != DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION:
        raise ValueError("unsupported durable transition receipt schema version")
    committed_seq = value.get("committed_seq")
    if not isinstance(committed_seq, int) or isinstance(committed_seq, bool) or committed_seq < 1:
        raise ValueError("durable transition receipt committed_seq must be >= 1")
    predecessor_seq = value.get("predecessor_seq")
    if predecessor_seq is not None and (
        not isinstance(predecessor_seq, int)
        or isinstance(predecessor_seq, bool)
        or predecessor_seq < 0
    ):
        raise ValueError("durable transition receipt predecessor_seq must be non-negative")
    raw_refs = value.get("participant_refs")
    if not isinstance(raw_refs, list):
        raise ValueError("durable transition receipt participant_refs must be a list")
    committed_at_value = value.get("committed_at")
    committed_at: datetime | None = None
    if committed_at_value not in (None, ""):
        if not isinstance(committed_at_value, str):
            raise ValueError("durable transition receipt committed_at must be ISO-8601 text")
        try:
            committed_at = datetime.fromisoformat(committed_at_value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(
                "durable transition receipt committed_at must be ISO-8601 text"
            ) from exc
    participant_refs = tuple(_participant_ref_from_dict(ref) for ref in raw_refs)
    participant_digest = _required_text(
        value.get("participant_digest"),
        field_name="participant_digest",
    )
    serialized_refs = safe_json_dumps(
        [_participant_ref_to_dict(ref) for ref in participant_refs],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if hashlib.sha256(serialized_refs).hexdigest() != participant_digest:
        raise ValueError("durable transition receipt participant digest mismatch")
    return DurableTransitionReceipt(
        schema_version=schema_version,
        transition_kind=_required_text(value.get("transition_kind"), field_name="transition_kind"),
        transition_id=_required_text(value.get("transition_id"), field_name="transition_id"),
        idempotency_key=_required_text(value.get("idempotency_key"), field_name="idempotency_key"),
        execution_id=_required_text(value.get("execution_id"), field_name="execution_id"),
        session_id=_optional_text(value.get("session_id")),
        user_id=_optional_text(value.get("user_id")),
        ai_instance_id=_optional_text(value.get("ai_instance_id")),
        turn_id=_optional_text(value.get("turn_id")),
        journal_event_id=_required_text(value.get("journal_event_id"), field_name="journal_event_id"),
        journal_event_type=_required_text(value.get("journal_event_type"), field_name="journal_event_type"),
        semantic_kind=_optional_text(value.get("semantic_kind")),
        committed_seq=committed_seq,
        predecessor_seq=predecessor_seq,
        process_generation=_optional_text(value.get("process_generation")),
        participant_refs=participant_refs,
        participant_digest=participant_digest,
        transition_payload_digest=_required_text(
            value.get("transition_payload_digest"),
            field_name="transition_payload_digest",
        ),
        committed_at=committed_at,
    )


__all__ = [
    "DEFAULT_DURABLE_TRANSITION_SOURCE",
    "DURABLE_TRANSITION_DATA_FIELD",
    "DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION",
    "DurableParticipantRef",
    "DurableTransitionConflict",
    "DurableTransitionContext",
    "DurableTransitionError",
    "DurableTransitionReceipt",
    "DurableTransitionSpec",
    "DurableTransitionVerificationRequired",
    "ParticipantCallable",
    "ParticipantVerifier",
    "PreJournalParticipantCallable",
    "PostPreJournalSpecFinalizer",
    "ReceiptFreshnessPolicy",
    "ReceiptRequirement",
    "ReceiptValidationResult",
    "ReceiptValidationStatus",
    "TransitionParticipant",
    "transition_receipt_from_dict",
    "transition_receipt_to_dict",
]
