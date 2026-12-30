from __future__ import annotations

import asyncio
import hashlib
import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from kait_os_main.core.execution.durable_transition_contract import (
    DEFAULT_DURABLE_TRANSITION_SOURCE,
    DURABLE_TRANSITION_DATA_FIELD,
    DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION,
    DurableParticipantRef,
    DurableTransitionConflict,
    DurableTransitionContext,
    DurableTransitionError,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ParticipantCallable,
    ParticipantVerifier,
    PreJournalParticipantCallable,
    PostPreJournalSpecFinalizer,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    ReceiptValidationResult,
    ReceiptValidationStatus,
    TransitionParticipant,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps


@dataclass(frozen=True, slots=True)
class _CommittedSnapshot:
    receipt: DurableTransitionReceipt
    current_tail_seq: int
    current_process_generation: str | None


class _ReceiptFailure(Exception):
    def __init__(self, status: ReceiptValidationStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason



def transition_receipt_to_dict(receipt: DurableTransitionReceipt) -> dict[str, Any]:
    """Serialize the bounded immutable receipt without embedding transition payload data."""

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
    """Reconstruct a receipt reference; callers must still perform fresh validation."""

    if not isinstance(value, Mapping):
        raise ValueError("durable transition receipt must be an object")
    schema_version = value.get("schema_version")
    if schema_version != DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION:
        raise ValueError("unsupported durable transition receipt schema version")
    committed_seq = value.get("committed_seq")
    if not isinstance(committed_seq, int) or committed_seq < 1:
        raise ValueError("durable transition receipt committed_seq must be >= 1")
    predecessor_seq = value.get("predecessor_seq")
    if predecessor_seq is not None and (
        not isinstance(predecessor_seq, int) or predecessor_seq < 0
    ):
        raise ValueError("durable transition receipt predecessor_seq must be non-negative")
    raw_refs = value.get("participant_refs")
    if not isinstance(raw_refs, list):
        raise ValueError("durable transition receipt participant_refs must be a list")
    participant_refs = tuple(_participant_ref_from_dict(ref) for ref in raw_refs)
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

    receipt = DurableTransitionReceipt(
        schema_version=schema_version,
        transition_kind=_normalize_required(
            value.get("transition_kind"), field_name="transition_kind"
        ),
        transition_id=_normalize_required(
            value.get("transition_id"), field_name="transition_id"
        ),
        idempotency_key=_normalize_required(
            value.get("idempotency_key"), field_name="idempotency_key"
        ),
        execution_id=_normalize_required(
            value.get("execution_id"), field_name="execution_id"
        ),
        session_id=_normalize_optional(value.get("session_id")),
        user_id=_normalize_optional(value.get("user_id")),
        ai_instance_id=_normalize_optional(value.get("ai_instance_id")),
        turn_id=_normalize_optional(value.get("turn_id")),
        journal_event_id=_normalize_required(
            value.get("journal_event_id"), field_name="journal_event_id"
        ),
        journal_event_type=_normalize_required(
            value.get("journal_event_type"), field_name="journal_event_type"
        ),
        semantic_kind=_normalize_optional(value.get("semantic_kind")),
        committed_seq=committed_seq,
        predecessor_seq=predecessor_seq,
        process_generation=_normalize_optional(value.get("process_generation")),
        participant_refs=participant_refs,
        participant_digest=_normalize_required(
            value.get("participant_digest"), field_name="participant_digest"
        ),
        transition_payload_digest=_normalize_required(
            value.get("transition_payload_digest"),
            field_name="transition_payload_digest",
        ),
        committed_at=committed_at,
    )
    if _participant_digest(participant_refs) != receipt.participant_digest:
        raise ValueError("durable transition receipt participant digest mismatch")
    return receipt


def transition_receipt_from_committed_journal_row(
    row: Mapping[str, Any] | ExecutionEventJournal | Any,
) -> DurableTransitionReceipt:
    """Reconstruct bounded receipt identity from one committed journal row.

    This adapter deliberately grants no freshness or admission authority. Consumers
    must still call the appropriate fresh validator before publishing direct
    ``validation_status`` or actionable evidence.
    """

    def _value(field_name: str) -> Any:
        return row.get(field_name) if isinstance(row, Mapping) else getattr(row, field_name, None)

    payload = _value("payload")
    payload = payload if isinstance(payload, Mapping) else {}

    def _identity_value(field_name: str) -> Any:
        return _value(field_name) or payload.get(field_name)

    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("committed journal row has no durable transition data")
    marker = data.get(DURABLE_TRANSITION_DATA_FIELD)
    if not isinstance(marker, Mapping):
        raise ValueError("committed journal row has no durable transition marker")

    row_idempotency_key = _normalize_required(
        _value("idempotency_key"), field_name="idempotency_key"
    )
    marker_idempotency_key = _normalize_required(
        marker.get("idempotency_key"), field_name="marker idempotency_key"
    )
    if marker_idempotency_key != row_idempotency_key:
        raise ValueError("durable transition marker idempotency does not match its journal row")

    committed_seq = _identity_value("seq")
    if not isinstance(committed_seq, int) or committed_seq < 1:
        raise ValueError("committed journal row sequence must be >= 1")
    predecessor_seq = marker.get("expected_predecessor_seq")
    if predecessor_seq is None:
        predecessor_seq = committed_seq - 1

    committed_at = _normalize_receipt_datetime(_value("created_at"))
    return transition_receipt_from_dict(
        {
            "schema_version": marker.get("schema_version"),
            "transition_kind": marker.get("transition_kind"),
            "transition_id": marker.get("transition_id"),
            "idempotency_key": row_idempotency_key,
            "execution_id": _identity_value("execution_id"),
            "session_id": _identity_value("session_id"),
            "user_id": _identity_value("user_id"),
            "ai_instance_id": _identity_value("ai_instance_id"),
            "turn_id": _identity_value("turn_id"),
            "journal_event_id": _identity_value("journal_id"),
            "journal_event_type": _identity_value("event_type"),
            "semantic_kind": marker.get("semantic_kind"),
            "committed_seq": committed_seq,
            "predecessor_seq": predecessor_seq,
            "process_generation": marker.get("process_generation"),
            "participant_refs": marker.get("participant_refs"),
            "participant_digest": marker.get("participant_digest"),
            "transition_payload_digest": marker.get("transition_payload_digest"),
            "committed_at": committed_at.isoformat() if committed_at is not None else None,
        }
    )


def _normalize_required(value: Any, *, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _normalize_optional(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _normalize_receipt_datetime(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _canonical_json_digest(value: Any) -> str:
    serialized = safe_json_dumps(
        clone_json_value(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


async def _get_execution_event_by_idempotency_key(
    db: Any,
    *,
    execution_id: Any,
    idempotency_key: str,
) -> ExecutionEventJournal | None:
    result = await db.execute(
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == execution_id,
            ExecutionEventJournal.idempotency_key == idempotency_key,
        )
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _get_execution_event_max_seq(db: Any, *, execution_id: Any) -> int:
    result = await db.execute(
        select(func.max(ExecutionEventJournal.seq)).where(
            ExecutionEventJournal.execution_id == execution_id
        )
    )
    return int(result.scalar_one_or_none() or 0)


def _normalized_transition_payload(spec: DurableTransitionSpec) -> dict[str, Any]:
    """Build the full data representation that the journal writer will persist."""

    # Import lazily: processor manifest discovery can load recursion HITL, which
    # imports this barrier.  Eagerly importing the writer here would re-enter
    # this module before the immutable receipt types have been defined.
    from kait_os_main.services.execution.journal_writer import ExecutionJournalWriter

    normalized = ExecutionJournalWriter._build_normalized_event_data(
        execution_id=spec.execution_id,
        data=spec.data,
        turn_id=spec.turn_id,
    )
    # Request-scoped trace context belongs to the currently emitting worker,
    # not to a durable transition's semantic identity. Preserve trace fields only
    # when the transition producer explicitly bound them in spec/data.
    if spec.turn_id is None and "turn_id" not in spec.data:
        normalized.pop("turn_id", None)
    if "assistant_boundary_id" not in spec.data:
        normalized.pop("assistant_boundary_id", None)
    return normalized


def _canonical_journal_payload(data: Mapping[str, Any]) -> dict[str, Any]:
    from kait_os_main.services.execution.journal_writer import ExecutionJournalWriter

    return ExecutionJournalWriter._canonical_idempotent_event_data(data)


def _canonical_transition_payload(spec: DurableTransitionSpec) -> dict[str, Any]:
    """Build the journal writer's idempotent semantic digest representation."""

    return _canonical_journal_payload(_normalized_transition_payload(spec))


def _participant_ref_to_dict(ref: DurableParticipantRef) -> dict[str, Any]:
    return {
        "kind": _normalize_required(ref.kind, field_name="participant kind"),
        "stable_id": _normalize_required(ref.stable_id, field_name="participant stable_id"),
        "owner_scope": _normalize_required(ref.owner_scope, field_name="participant owner_scope"),
        "expected_version_or_status": _normalize_optional(ref.expected_version_or_status),
        "digest": _normalize_optional(ref.digest),
    }


def _participant_ref_from_dict(value: Any) -> DurableParticipantRef:
    if not isinstance(value, Mapping):
        raise _ReceiptFailure(
            ReceiptValidationStatus.REJECTED_AMBIGUOUS,
            "durable transition participant reference is not an object",
        )
    return DurableParticipantRef(
        kind=_normalize_required(value.get("kind"), field_name="participant kind"),
        stable_id=_normalize_required(value.get("stable_id"), field_name="participant stable_id"),
        owner_scope=_normalize_required(value.get("owner_scope"), field_name="participant owner_scope"),
        expected_version_or_status=_normalize_optional(value.get("expected_version_or_status")),
        digest=_normalize_optional(value.get("digest")),
    )


def _participant_digest(refs: Sequence[DurableParticipantRef]) -> str:
    return _canonical_json_digest([_participant_ref_to_dict(ref) for ref in refs])


def _normalized_spec(spec: DurableTransitionSpec) -> DurableTransitionSpec:
    if not isinstance(spec.data, Mapping):
        raise ValueError("durable transition data must be a mapping")
    data = clone_json_value(dict(spec.data))
    if DURABLE_TRANSITION_DATA_FIELD in data:
        raise ValueError(f"transition data reserves {DURABLE_TRANSITION_DATA_FIELD!r}")
    predecessor = spec.expected_predecessor_seq
    if predecessor is not None and (not isinstance(predecessor, int) or predecessor < 0):
        raise ValueError("expected_predecessor_seq must be a non-negative integer")
    participant_refs = tuple(
        sorted(
            (
                DurableParticipantRef(
                    kind=_normalize_required(ref.kind, field_name="participant kind"),
                    stable_id=_normalize_required(
                        ref.stable_id,
                        field_name="participant stable_id",
                    ),
                    owner_scope=_normalize_required(
                        ref.owner_scope,
                        field_name="participant owner_scope",
                    ),
                    expected_version_or_status=_normalize_optional(
                        ref.expected_version_or_status
                    ),
                    digest=_normalize_optional(ref.digest),
                )
                for ref in spec.participant_refs
            ),
            key=lambda ref: (ref.kind, ref.stable_id),
        )
    )
    participant_identities = [(ref.kind, ref.stable_id) for ref in participant_refs]
    if len(participant_identities) != len(set(participant_identities)):
        raise ValueError("durable transition participant identities must be unique")

    return DurableTransitionSpec(
        transition_kind=_normalize_required(spec.transition_kind, field_name="transition_kind"),
        transition_id=_normalize_required(spec.transition_id, field_name="transition_id"),
        execution_id=_normalize_required(spec.execution_id, field_name="execution_id"),
        event_type=_normalize_required(spec.event_type, field_name="event_type"),
        idempotency_key=_normalize_required(spec.idempotency_key, field_name="idempotency_key"),
        data=data,
        session_id=_normalize_optional(spec.session_id),
        ai_instance_id=_normalize_optional(spec.ai_instance_id),
        user_id=_normalize_optional(spec.user_id),
        turn_id=_normalize_optional(spec.turn_id),
        stream_id=_normalize_optional(spec.stream_id),
        source=_normalize_required(spec.source, field_name="source"),
        expected_predecessor_seq=predecessor,
        participant_refs=participant_refs,
        process_generation=_normalize_optional(spec.process_generation),
        require_process_generation=bool(spec.require_process_generation),
    )


def _world_session_id(state: ExecutionState) -> str | None:
    input_data = getattr(state, "input_data", None)
    if not isinstance(input_data, Mapping):
        return None
    return _normalize_optional(input_data.get("world_session_id"))


def _allowed_state_session_ids(state: ExecutionState) -> set[str]:
    return {
        value
        for value in (
            _normalize_optional(getattr(state, "session_id", None)),
            _world_session_id(state),
        )
        if value is not None
    }


def _semantic_kind(row: ExecutionEventJournal) -> str | None:
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    marker = data.get(DURABLE_TRANSITION_DATA_FIELD) if isinstance(data, Mapping) else None
    return _normalize_optional(marker.get("semantic_kind")) if isinstance(marker, Mapping) else None


def _receipt_from_row(
    *,
    spec: DurableTransitionSpec,
    row: ExecutionEventJournal,
    process_generation: str | None,
    participant_refs: tuple[DurableParticipantRef, ...],
    participant_digest: str,
    transition_payload_digest: str,
) -> DurableTransitionReceipt:
    """Build the canonical bounded receipt shape from one flushed journal row.

    Before commit this object is only a same-transaction materialization candidate for
    participants. Admission callers still receive the fresh-read receipt after commit.
    """

    seq = int(getattr(row, "seq", 0) or 0)
    if seq < 1:
        raise DurableTransitionVerificationRequired(
            "durable transition journal sequence is invalid before participant preparation"
        )
    return DurableTransitionReceipt(
        schema_version=DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION,
        transition_kind=spec.transition_kind,
        transition_id=spec.transition_id,
        idempotency_key=spec.idempotency_key,
        execution_id=spec.execution_id,
        session_id=_normalize_optional(getattr(row, "session_id", None)),
        user_id=_normalize_optional(getattr(row, "user_id", None)),
        ai_instance_id=_normalize_optional(getattr(row, "ai_instance_id", None)),
        turn_id=_normalize_optional(getattr(row, "turn_id", None)),
        journal_event_id=_normalize_required(
            getattr(row, "journal_id", None), field_name="journal_event_id"
        ),
        journal_event_type=spec.event_type,
        semantic_kind=spec.transition_kind,
        committed_seq=seq,
        predecessor_seq=(
            spec.expected_predecessor_seq
            if spec.expected_predecessor_seq is not None
            else seq - 1
        ),
        process_generation=process_generation,
        participant_refs=participant_refs,
        participant_digest=participant_digest,
        transition_payload_digest=transition_payload_digest,
        committed_at=_normalize_receipt_datetime(getattr(row, "created_at", None)),
    )


def _transition_marker(
    *,
    spec: DurableTransitionSpec,
    transition_payload_digest: str,
    participant_digest: str,
    process_generation: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION,
        "transition_kind": spec.transition_kind,
        "transition_id": spec.transition_id,
        "idempotency_key": spec.idempotency_key,
        "semantic_kind": spec.transition_kind,
        "expected_predecessor_seq": spec.expected_predecessor_seq,
        "process_generation": process_generation,
        "participant_refs": [_participant_ref_to_dict(ref) for ref in spec.participant_refs],
        "participant_digest": participant_digest,
        "transition_payload_digest": transition_payload_digest,
    }


async def _load_owner_state(db: Any, execution_id: str) -> ExecutionState | None:
    result = await db.execute(
        select(ExecutionState).where(ExecutionState.execution_id == execution_id).limit(1)
    )
    return result.scalar_one_or_none()


async def _resolve_effective_predecessor_seq(
    db: Any,
    *,
    spec: DurableTransitionSpec,
    refresh_predecessor_after_pre_journal: bool,
) -> int | None:
    if (
        spec.expected_predecessor_seq is None
        or not refresh_predecessor_after_pre_journal
    ):
        return spec.expected_predecessor_seq

    from kait_os_main.crud.execution.crud_execution_event_journal import (
        get_execution_event_max_seq,
    )

    return await get_execution_event_max_seq(db, execution_id=spec.execution_id)


def _assert_spec_owner_matches_state(spec: DurableTransitionSpec, state: ExecutionState) -> None:
    state_execution_id = _normalize_optional(getattr(state, "execution_id", None))
    if state_execution_id != spec.execution_id:
        raise DurableTransitionConflict("ExecutionState execution owner mismatch")
    for field_name in ("user_id", "ai_instance_id"):
        expected = _normalize_optional(getattr(spec, field_name))
        actual = _normalize_optional(getattr(state, field_name, None))
        if expected is not None and expected != actual:
            raise DurableTransitionConflict(f"ExecutionState {field_name} owner mismatch")
    if spec.session_id is not None and spec.session_id not in _allowed_state_session_ids(state):
        raise DurableTransitionConflict("ExecutionState session owner mismatch")


def _resolve_process_generation(spec: DurableTransitionSpec, state: ExecutionState) -> str | None:
    current = _normalize_optional(getattr(state, "process_generation", None))
    if spec.process_generation is not None:
        if spec.process_generation != current:
            raise DurableTransitionConflict("ExecutionState process_generation mismatch")
        return spec.process_generation
    if not spec.require_process_generation:
        return None
    if current is None:
        raise DurableTransitionConflict("Durable transition requires a process_generation binding")
    return current


async def _prepare_participant(
    participant: TransitionParticipant | ParticipantCallable,
    db: Any,
    context: DurableTransitionContext,
) -> None:
    prepare = getattr(participant, "prepare", None)
    callable_prepare = prepare if callable(prepare) else participant
    if not callable(callable_prepare):
        raise TypeError("transition participant must be callable or expose prepare()")
    result = callable_prepare(db, context)
    if inspect.isawaitable(result):
        result = await result
    if result is not None:
        raise TypeError("transition participant prepare() must return None")


async def _prepare_pre_journal_participant(
    participant: PreJournalParticipantCallable,
    db: Any,
    spec: DurableTransitionSpec,
) -> None:
    """Run an owner mutation that must precede process-generation resolution.

    The callback shares the transition transaction and may mutate/flush only. It
    cannot observe a candidate receipt because no journal row exists yet.
    """

    if not callable(participant):
        raise TypeError("pre-journal participant must be callable")
    result = participant(db, spec)
    if inspect.isawaitable(result):
        result = await result
    if result is not None:
        raise TypeError("pre-journal participant must return None")


async def _finalize_post_pre_journal_spec(
    finalizer: PostPreJournalSpecFinalizer,
    db: Any,
    spec: DurableTransitionSpec,
) -> DurableTransitionSpec:
    if not callable(finalizer):
        raise TypeError("post-pre-journal spec finalizer must be callable")
    result = finalizer(db, spec)
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, DurableTransitionSpec):
        raise TypeError("post-pre-journal spec finalizer must return DurableTransitionSpec")
    return _normalized_spec(result)


async def _settle_commit(db: Any) -> None:
    task = asyncio.create_task(db.commit(), name="durable-transition-commit")
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except Exception:
            raise
        raise


async def _verify_participant_refs(
    db: Any,
    *,
    refs: tuple[DurableParticipantRef, ...],
    row: ExecutionEventJournal,
    state: ExecutionState,
    verifiers: Mapping[str, ParticipantVerifier] | None,
    allow_execution_state_status_drift: bool = False,
) -> None:
    for ref in refs:
        if ref.kind == "journal_event":
            if ref.stable_id != _normalize_optional(getattr(row, "journal_id", None)):
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                    "journal_event participant does not match the committed journal row",
                )
            continue
        if ref.kind == "execution_state":
            if ref.stable_id != _normalize_optional(getattr(state, "execution_id", None)):
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                    "execution_state participant belongs to another execution",
                )
            expected_status = _normalize_optional(ref.expected_version_or_status)
            actual_status = _normalize_optional(getattr(state, "status", None))
            if (
                expected_status is not None
                and expected_status != actual_status
                and not allow_execution_state_status_drift
            ):
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_STALE,
                    "execution_state participant status is stale",
                )
            continue
        verifier = verifiers.get(ref.kind) if isinstance(verifiers, Mapping) else None
        if verifier is None:
            raise _ReceiptFailure(
                ReceiptValidationStatus.VERIFICATION_REQUIRED,
                f"no fresh-session verifier is registered for participant kind {ref.kind!r}",
            )
        verified = verifier(db, ref)
        if inspect.isawaitable(verified):
            verified = await verified
        if verified is not True:
            raise _ReceiptFailure(
                ReceiptValidationStatus.VERIFICATION_REQUIRED,
                f"participant verification failed for {ref.kind}:{ref.stable_id}",
            )


async def _read_committed_snapshot(
    *,
    spec: DurableTransitionSpec,
    unit_of_work: Any,
    participant_verifiers: Mapping[str, ParticipantVerifier] | None,
    allow_missing: bool,
    enforce_current_process_generation: bool,
    allow_execution_state_status_drift: bool = False,
) -> _CommittedSnapshot | None:
    async with unit_of_work.open("execution.durable_transition.verify") as db:
        row = await _get_execution_event_by_idempotency_key(
            db,
            execution_id=spec.execution_id,
            idempotency_key=spec.idempotency_key,
        )
        if row is None:
            if allow_missing:
                return None
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_MISSING,
                "committed durable transition journal row is missing",
            )

        state = await _load_owner_state(db, spec.execution_id)
        if state is None:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                "ExecutionState owner is missing",
            )

        row_execution_id = _normalize_optional(getattr(row, "execution_id", None))
        row_session_id = _normalize_optional(getattr(row, "session_id", None))
        row_user_id = _normalize_optional(getattr(row, "user_id", None))
        row_ai_instance_id = _normalize_optional(getattr(row, "ai_instance_id", None))
        row_turn_id = _normalize_optional(getattr(row, "turn_id", None))
        if row_execution_id != spec.execution_id:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                "journal execution owner mismatch",
            )
        if row_user_id != _normalize_optional(getattr(state, "user_id", None)):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                "journal user owner mismatch",
            )
        if row_ai_instance_id != _normalize_optional(getattr(state, "ai_instance_id", None)):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                "journal AI owner mismatch",
            )
        if row_session_id is not None and row_session_id not in _allowed_state_session_ids(state):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                "journal session owner mismatch",
            )
        for expected, actual, label in (
            (spec.session_id, row_session_id, "session"),
            (spec.user_id, row_user_id, "user"),
            (spec.ai_instance_id, row_ai_instance_id, "AI"),
            (spec.turn_id, row_turn_id, "turn"),
        ):
            if expected is not None and expected != actual:
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_WRONG_OWNER,
                    f"journal {label} identity mismatch",
                )
        if _normalize_optional(getattr(row, "event_type", None)) != spec.event_type:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_KIND,
                "journal event_type does not match the durable transition spec",
            )
        if _normalize_optional(getattr(row, "source", None)) != spec.source:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_KIND,
                "journal source does not match the durable transition spec",
            )

        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "journal row has no durable transition data",
            )
        marker = data.get(DURABLE_TRANSITION_DATA_FIELD)
        if not isinstance(marker, Mapping):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "journal row has no durable transition marker",
            )
        if marker.get("schema_version") != DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION:
            raise _ReceiptFailure(
                ReceiptValidationStatus.VERIFICATION_REQUIRED,
                "unsupported durable transition receipt schema version",
            )
        if _normalize_optional(marker.get("transition_kind")) != spec.transition_kind:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_WRONG_KIND,
                "durable transition kind mismatch",
            )
        if _normalize_optional(marker.get("transition_id")) != spec.transition_id:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition identity mismatch",
            )
        if _normalize_optional(marker.get("idempotency_key")) != spec.idempotency_key:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition idempotency marker mismatch",
            )

        durable_payload = clone_json_value(dict(data))
        durable_payload.pop(DURABLE_TRANSITION_DATA_FIELD, None)
        canonical_durable_payload = _canonical_journal_payload(durable_payload)
        transition_payload_digest = _canonical_json_digest(canonical_durable_payload)
        if transition_payload_digest != _normalize_optional(marker.get("transition_payload_digest")):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition payload digest mismatch",
            )
        if transition_payload_digest != _canonical_json_digest(
            _canonical_transition_payload(spec)
        ):
            raise DurableTransitionConflict(
                "the durable transition idempotency key already owns different semantic content"
            )

        raw_refs = marker.get("participant_refs")
        if not isinstance(raw_refs, list):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition participant references are invalid",
            )
        refs = tuple(_participant_ref_from_dict(value) for value in raw_refs)
        participant_digest = _participant_digest(refs)
        if participant_digest != _normalize_optional(marker.get("participant_digest")):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition participant digest mismatch",
            )
        if participant_digest != _participant_digest(spec.participant_refs):
            raise DurableTransitionConflict(
                "the durable transition idempotency key already owns different participants"
            )

        seq = int(getattr(row, "seq", 0) or 0)
        if seq < 1:
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "durable transition journal sequence is invalid",
            )
        expected_predecessor = marker.get("expected_predecessor_seq")
        if expected_predecessor is not None:
            if not isinstance(expected_predecessor, int) or expected_predecessor < 0:
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                    "durable transition predecessor sequence is invalid",
                )
            if seq != expected_predecessor + 1:
                raise _ReceiptFailure(
                    ReceiptValidationStatus.REJECTED_STALE,
                    "durable transition was not committed after its expected predecessor",
                )
        if spec.expected_predecessor_seq != expected_predecessor:
            raise DurableTransitionConflict(
                "the durable transition idempotency key already owns a different predecessor"
            )

        marker_process_generation = _normalize_optional(marker.get("process_generation"))
        current_process_generation = _normalize_optional(getattr(state, "process_generation", None))
        if spec.process_generation is not None and marker_process_generation != spec.process_generation:
            raise DurableTransitionConflict(
                "the durable transition idempotency key already owns another process generation"
            )
        if spec.require_process_generation and marker_process_generation is None:
            raise _ReceiptFailure(
                ReceiptValidationStatus.VERIFICATION_REQUIRED,
                "durable transition is missing its required process generation",
            )
        if (
            enforce_current_process_generation
            and spec.require_process_generation
            and marker_process_generation != current_process_generation
        ):
            raise _ReceiptFailure(
                ReceiptValidationStatus.REJECTED_STALE,
                "durable transition process generation is stale",
            )

        await _verify_participant_refs(
            db,
            refs=refs,
            row=row,
            state=state,
            verifiers=participant_verifiers,
            allow_execution_state_status_drift=allow_execution_state_status_drift,
        )
        current_tail = await _get_execution_event_max_seq(
            db,
            execution_id=spec.execution_id,
        )
        receipt = DurableTransitionReceipt(
            schema_version=DURABLE_TRANSITION_RECEIPT_SCHEMA_VERSION,
            transition_kind=spec.transition_kind,
            transition_id=spec.transition_id,
            idempotency_key=spec.idempotency_key,
            execution_id=spec.execution_id,
            session_id=row_session_id,
            user_id=row_user_id,
            ai_instance_id=row_ai_instance_id,
            turn_id=row_turn_id,
            journal_event_id=_normalize_required(
                getattr(row, "journal_id", None), field_name="journal_event_id"
            ),
            journal_event_type=spec.event_type,
            semantic_kind=_semantic_kind(row),
            committed_seq=seq,
            predecessor_seq=(
                expected_predecessor if expected_predecessor is not None else seq - 1
            ),
            process_generation=marker_process_generation,
            participant_refs=refs,
            participant_digest=participant_digest,
            transition_payload_digest=transition_payload_digest,
            committed_at=_normalize_receipt_datetime(getattr(row, "created_at", None)),
        )
        return _CommittedSnapshot(
            receipt=receipt,
            current_tail_seq=int(current_tail),
            current_process_generation=current_process_generation,
        )


async def commit_transition(
    spec: DurableTransitionSpec,
    *,
    unit_of_work: Any,
    participants: Sequence[TransitionParticipant | ParticipantCallable] = (),
    pre_journal_participants: Sequence[PreJournalParticipantCallable] = (),
    post_pre_journal_spec_finalizer: PostPreJournalSpecFinalizer | None = None,
    participant_verifiers: Mapping[str, ParticipantVerifier] | None = None,
    refresh_predecessor_after_pre_journal: bool = False,
) -> DurableTransitionReceipt:
    """Commit one semantic transition and return only a fresh-read immutable receipt."""

    normalized = _normalized_spec(spec)
    if post_pre_journal_spec_finalizer is None:
        try:
            existing = await _read_committed_snapshot(
                spec=normalized,
                unit_of_work=unit_of_work,
                participant_verifiers=participant_verifiers,
                allow_missing=True,
                enforce_current_process_generation=normalized.require_process_generation,
            )
        except _ReceiptFailure as exc:
            raise DurableTransitionVerificationRequired(exc.reason) from exc
        if existing is not None:
            return existing.receipt

    commit_spec = normalized
    transition_payload_digest: str | None = None
    participant_digest: str | None = None
    commit_started = False
    commit_error: BaseException | None = None
    replay_race = False
    candidate_receipt: DurableTransitionReceipt | None = None

    try:
        async with unit_of_work.open("execution.durable_transition.commit") as db:
            state = await _load_owner_state(db, normalized.execution_id)
            if state is None:
                raise DurableTransitionConflict("ExecutionState owner is missing")
            _assert_spec_owner_matches_state(normalized, state)

            for participant in pre_journal_participants:
                await _prepare_pre_journal_participant(participant, db, normalized)
            if pre_journal_participants:
                state = await _load_owner_state(db, normalized.execution_id)
                if state is None:
                    raise DurableTransitionConflict("ExecutionState owner is missing after pre-journal mutation")
                _assert_spec_owner_matches_state(normalized, state)
            if post_pre_journal_spec_finalizer is not None:
                normalized = await _finalize_post_pre_journal_spec(
                    post_pre_journal_spec_finalizer,
                    db,
                    normalized,
                )
                _assert_spec_owner_matches_state(normalized, state)
            normalized_event_data = _normalized_transition_payload(normalized)
            canonical_payload = _canonical_journal_payload(normalized_event_data)
            transition_payload_digest = _canonical_json_digest(canonical_payload)
            participant_digest = _participant_digest(normalized.participant_refs)
            effective_predecessor_seq = await _resolve_effective_predecessor_seq(
                db,
                spec=normalized,
                refresh_predecessor_after_pre_journal=(
                    refresh_predecessor_after_pre_journal
                ),
            )
            commit_spec = (
                normalized
                if effective_predecessor_seq == normalized.expected_predecessor_seq
                else DurableTransitionSpec(
                    transition_kind=normalized.transition_kind,
                    transition_id=normalized.transition_id,
                    execution_id=normalized.execution_id,
                    event_type=normalized.event_type,
                    idempotency_key=normalized.idempotency_key,
                    data=normalized.data,
                    session_id=normalized.session_id,
                    ai_instance_id=normalized.ai_instance_id,
                    user_id=normalized.user_id,
                    turn_id=normalized.turn_id,
                    stream_id=normalized.stream_id,
                    source=normalized.source,
                    expected_predecessor_seq=effective_predecessor_seq,
                    participant_refs=normalized.participant_refs,
                    process_generation=normalized.process_generation,
                    require_process_generation=normalized.require_process_generation,
                )
            )
            if transition_payload_digest is None or participant_digest is None:
                raise DurableTransitionVerificationRequired(
                    "durable transition semantic finalization did not produce digests"
                )
            process_generation = _resolve_process_generation(commit_spec, state)
            event_data = clone_json_value(normalized_event_data)
            event_data[DURABLE_TRANSITION_DATA_FIELD] = _transition_marker(
                spec=commit_spec,
                transition_payload_digest=transition_payload_digest,
                participant_digest=participant_digest,
                process_generation=process_generation,
            )
            from kait_os_main.core.common.events import (
                reset_event_trace_context,
                set_event_trace_context,
            )
            from kait_os_main.services.execution.journal_writer import append_execution_event

            # The transition digest intentionally excludes a request-scoped assistant
            # boundary unless the producer put that boundary in authoritative spec.data.
            # append_execution_event normalizes again, so suppress ambient boundary
            # inheritance for this append while retaining exact execution/turn trace.
            trace_token = set_event_trace_context(
                execution_id=normalized.execution_id,
                turn_id=normalized.turn_id,
            )
            try:
                row = await append_execution_event(
                    db,
                    execution_id=commit_spec.execution_id,
                    event_type=commit_spec.event_type,
                    data=event_data,
                    session_id=commit_spec.session_id,
                    ai_instance_id=commit_spec.ai_instance_id,
                    user_id=commit_spec.user_id,
                    turn_id=commit_spec.turn_id,
                    stream_id=commit_spec.stream_id,
                    source=commit_spec.source,
                    idempotency_key=commit_spec.idempotency_key,
                )
            finally:
                reset_event_trace_context(trace_token)
            if getattr(row, "_kait_created", True) is not True:
                replay_race = True
                replay_race_spec = commit_spec
                await db.rollback()
                commit_spec = replay_race_spec
            else:
                if (
                    commit_spec.expected_predecessor_seq is not None
                    and int(getattr(row, "seq", 0) or 0)
                    != commit_spec.expected_predecessor_seq + 1
                ):
                    raise DurableTransitionVerificationRequired(
                        "durable transition predecessor is stale"
                    )
                flush = getattr(db, "flush", None)
                if callable(flush):
                    await flush()
                refresh = getattr(db, "refresh", None)
                if callable(refresh):
                    await refresh(row)
                candidate_receipt = _receipt_from_row(
                    spec=commit_spec,
                    row=row,
                    process_generation=process_generation,
                    participant_refs=normalized.participant_refs,
                    participant_digest=participant_digest,
                    transition_payload_digest=transition_payload_digest,
                )
                participant_context = DurableTransitionContext(
                    spec=commit_spec,
                    participant_refs=normalized.participant_refs,
                    transition_payload_digest=transition_payload_digest,
                    participant_digest=participant_digest,
                    candidate_receipt=candidate_receipt,
                )
                for participant in participants:
                    await _prepare_participant(participant, db, participant_context)
                flush = getattr(db, "flush", None)
                if callable(flush):
                    await flush()
                commit_started = True
                await _settle_commit(db)
    except BaseException as exc:
        if not commit_started:
            raise
        commit_error = exc

    try:
        committed = await _read_committed_snapshot(
            spec=commit_spec,
            unit_of_work=unit_of_work,
            participant_verifiers=participant_verifiers,
            allow_missing=False,
            enforce_current_process_generation=normalized.require_process_generation,
        )
    except _ReceiptFailure as exc:
        if commit_error is not None and exc.status is ReceiptValidationStatus.REJECTED_MISSING:
            raise commit_error
        raise DurableTransitionVerificationRequired(exc.reason) from commit_error or exc

    if committed is None:
        if commit_error is not None:
            raise commit_error
        raise DurableTransitionVerificationRequired(
            "durable transition commit completed without a readable receipt"
        )
    if candidate_receipt is not None and (
        transition_receipt_to_dict(candidate_receipt)
        != transition_receipt_to_dict(committed.receipt)
    ):
        raise DurableTransitionVerificationRequired(
            "fresh committed receipt differs from the participant receipt transport"
        )
    if isinstance(commit_error, asyncio.CancelledError):
        raise commit_error
    if commit_error is not None:
        return committed.receipt
    if replay_race:
        return committed.receipt
    return committed.receipt


async def validate_transition_receipt(
    receipt: DurableTransitionReceipt,
    *,
    requirement: ReceiptRequirement,
    unit_of_work: Any,
    participant_verifiers: Mapping[str, ParticipantVerifier] | None = None,
) -> ReceiptValidationResult:
    """Freshly validate one receipt before projection, admission, wait activation, or ACK."""

    try:
        async with unit_of_work.open("execution.durable_transition.validate") as db:
            row = await _get_execution_event_by_idempotency_key(
                db,
                execution_id=receipt.execution_id,
                idempotency_key=receipt.idempotency_key,
            )
            if row is None:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_MISSING,
                    "committed durable transition journal row is missing",
                )
            payload = getattr(row, "payload", None)
            data = payload.get("data") if isinstance(payload, Mapping) else None
            marker = data.get(DURABLE_TRANSITION_DATA_FIELD) if isinstance(data, Mapping) else None
            if not isinstance(marker, Mapping):
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                    "journal row has no durable transition marker",
                )
            durable_payload = clone_json_value(dict(data))
            durable_payload.pop(DURABLE_TRANSITION_DATA_FIELD, None)
            spec = DurableTransitionSpec(
                transition_kind=receipt.transition_kind,
                transition_id=receipt.transition_id,
                execution_id=receipt.execution_id,
                event_type=receipt.journal_event_type,
                idempotency_key=receipt.idempotency_key,
                data=durable_payload,
                session_id=receipt.session_id,
                ai_instance_id=receipt.ai_instance_id,
                user_id=receipt.user_id,
                turn_id=receipt.turn_id,
                source=_normalize_required(getattr(row, "source", None), field_name="source"),
                expected_predecessor_seq=marker.get("expected_predecessor_seq"),
                participant_refs=receipt.participant_refs,
                process_generation=receipt.process_generation,
            )

        snapshot = await _read_committed_snapshot(
            spec=_normalized_spec(spec),
            unit_of_work=unit_of_work,
            participant_verifiers=participant_verifiers,
            allow_missing=False,
            enforce_current_process_generation=False,
            allow_execution_state_status_drift=(
                requirement.allow_execution_state_status_drift
            ),
        )
        if snapshot is None:
            return ReceiptValidationResult(
                ReceiptValidationStatus.REJECTED_MISSING,
                "committed durable transition journal row is missing",
            )
        current = snapshot.receipt
        if current != receipt:
            return ReceiptValidationResult(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "receipt does not match fresh committed evidence",
                receipt=current,
                current_tail_seq=snapshot.current_tail_seq,
            )

        expected_pairs = (
            (requirement.expected_transition_kind, receipt.transition_kind, "transition kind"),
            (_normalize_optional(requirement.expected_execution_id), receipt.execution_id, "execution"),
            (_normalize_optional(requirement.expected_session_id), receipt.session_id, "session"),
            (_normalize_optional(requirement.expected_user_id), receipt.user_id, "user"),
            (_normalize_optional(requirement.expected_ai_instance_id), receipt.ai_instance_id, "AI"),
            (_normalize_optional(requirement.expected_turn_id), receipt.turn_id, "turn"),
        )
        for expected, actual, label in expected_pairs:
            if expected is not None and expected != actual:
                status = (
                    ReceiptValidationStatus.REJECTED_WRONG_KIND
                    if label == "transition kind"
                    else ReceiptValidationStatus.REJECTED_WRONG_OWNER
                )
                return ReceiptValidationResult(
                    status,
                    f"receipt {label} does not satisfy the consumer requirement",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )

        expected_transition_data = requirement.expected_transition_data
        if expected_transition_data is not None:
            if not isinstance(expected_transition_data, Mapping):
                return ReceiptValidationResult(
                    ReceiptValidationStatus.VERIFICATION_REQUIRED,
                    "expected transition data must be a mapping",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )
            expected_spec = _normalized_spec(
                DurableTransitionSpec(
                    transition_kind=receipt.transition_kind,
                    transition_id=receipt.transition_id,
                    execution_id=receipt.execution_id,
                    event_type=receipt.journal_event_type,
                    idempotency_key=receipt.idempotency_key,
                    data=expected_transition_data,
                    session_id=receipt.session_id,
                    ai_instance_id=receipt.ai_instance_id,
                    user_id=receipt.user_id,
                    turn_id=receipt.turn_id,
                    source=spec.source,
                )
            )
            expected_payload_digest = _canonical_json_digest(
                _canonical_transition_payload(expected_spec)
            )
            if expected_payload_digest != receipt.transition_payload_digest:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                    "committed transition data does not satisfy the consumer requirement",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )

        required_kinds = set(requirement.required_participant_kinds)
        actual_kinds = {ref.kind for ref in receipt.participant_refs}
        if not required_kinds.issubset(actual_kinds):
            return ReceiptValidationResult(
                ReceiptValidationStatus.VERIFICATION_REQUIRED,
                "receipt is missing required participant kinds",
                receipt=current,
                current_tail_seq=snapshot.current_tail_seq,
            )

        expected_generation = _normalize_optional(requirement.expected_process_generation)
        if expected_generation is not None and receipt.process_generation != expected_generation:
            return ReceiptValidationResult(
                ReceiptValidationStatus.REJECTED_STALE,
                "receipt process generation does not satisfy the consumer requirement",
                receipt=current,
                current_tail_seq=snapshot.current_tail_seq,
            )
        if requirement.require_current_process_generation:
            if receipt.process_generation is None or snapshot.current_process_generation is None:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.VERIFICATION_REQUIRED,
                    "current process generation is required but not durably bound",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )
            if receipt.process_generation != snapshot.current_process_generation:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_STALE,
                    "receipt process generation is not the current execution generation",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )

        if snapshot.current_tail_seq < receipt.committed_seq:
            return ReceiptValidationResult(
                ReceiptValidationStatus.REJECTED_AMBIGUOUS,
                "journal tail precedes the receipt cut",
                receipt=current,
                current_tail_seq=snapshot.current_tail_seq,
            )
        if (
            requirement.freshness_policy is ReceiptFreshnessPolicy.EXACT_TAIL
            and snapshot.current_tail_seq != receipt.committed_seq
        ):
            return ReceiptValidationResult(
                ReceiptValidationStatus.REJECTED_STALE,
                "receipt is no longer the exact journal tail",
                receipt=current,
                current_tail_seq=snapshot.current_tail_seq,
            )
        if requirement.freshness_policy is ReceiptFreshnessPolicy.EXPECTED_SUCCESSOR:
            expected_successor = requirement.expected_successor_seq
            if expected_successor is None or expected_successor <= receipt.committed_seq:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.VERIFICATION_REQUIRED,
                    "expected_successor freshness requires a later successor sequence",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )
            if snapshot.current_tail_seq != expected_successor:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_STALE,
                    "journal tail does not match the expected successor cut",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )

            async with unit_of_work.open(
                "execution.durable_transition.successor_validate"
            ) as db:
                successor_result = await db.execute(
                    select(ExecutionEventJournal).where(
                        ExecutionEventJournal.execution_id == receipt.execution_id,
                        ExecutionEventJournal.seq == expected_successor,
                    ).limit(1)
                )
                successor = successor_result.scalar_one_or_none()
            if successor is None:
                return ReceiptValidationResult(
                    ReceiptValidationStatus.REJECTED_MISSING,
                    "expected successor journal row is missing",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )
            successor_payload = getattr(successor, "payload", None)
            successor_data = (
                successor_payload.get("data")
                if isinstance(successor_payload, Mapping)
                else None
            )
            if not isinstance(successor_data, Mapping):
                return ReceiptValidationResult(
                    ReceiptValidationStatus.VERIFICATION_REQUIRED,
                    "expected successor has no causal data envelope",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )
            causal_identity = (
                _normalize_optional(successor_data.get("caused_by_execution_id")),
                successor_data.get("caused_by_seq"),
                _normalize_optional(successor_data.get("caused_by_idempotency_key")),
            )
            if causal_identity != (
                receipt.execution_id,
                receipt.committed_seq,
                receipt.idempotency_key,
            ):
                return ReceiptValidationResult(
                    ReceiptValidationStatus.VERIFICATION_REQUIRED,
                    "expected successor does not causally reference the receipt cut",
                    receipt=current,
                    current_tail_seq=snapshot.current_tail_seq,
                )

        return ReceiptValidationResult(
            ReceiptValidationStatus.VALID,
            "receipt validated",
            receipt=current,
            current_tail_seq=snapshot.current_tail_seq,
        )
    except DurableTransitionConflict as exc:
        return ReceiptValidationResult(
            ReceiptValidationStatus.REJECTED_AMBIGUOUS,
            str(exc),
        )
    except _ReceiptFailure as exc:
        return ReceiptValidationResult(exc.status, exc.reason)
    except Exception as exc:
        return ReceiptValidationResult(
            ReceiptValidationStatus.VERIFICATION_REQUIRED,
            f"receipt validation could not be completed: {type(exc).__name__}: {exc}",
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
    "transition_receipt_from_committed_journal_row",
    "transition_receipt_to_dict",
    "commit_transition",
    "validate_transition_receipt",
]
