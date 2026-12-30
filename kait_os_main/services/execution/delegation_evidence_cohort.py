from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, or_, select, update

from kait_os_main.db_models.delegation_evidence_cohort import (
    DelegationEvidenceCohort,
    DelegationEvidenceSlot,
)
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.execution.session_continuation_admission import (
    ADMISSION_STATE_DEFERRED,
    QUEUE_STATE_ENQUEUE_CLAIMED,
    QUEUE_STATE_ENQUEUED,
    QUEUE_STATE_NOT_ENQUEUED,
    admit_session_continuation,
    get_session_continuation_admission,
    lock_session_continuation_scope,
    mark_session_continuation_candidate,
    mark_session_continuation_enqueue_result,
)
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)

COHORT_METADATA_KEY = "evidence_cohort"
COHORT_SYNTHESIS_SOURCE = "delegation_evidence_cohort_synthesis"
COHORT_SYNTHESIS_METADATA_KEY = "delegation_evidence_cohort_synthesis"
COHORT_COMPLETION_OWNER_SYNTHESIS = "synthesis"
COHORT_COMPLETION_OWNER_MANUAL_COLLECTION = "manual_collection"
MANUAL_BATCH_READY_CONTINUATION_SOURCE = "ai_network_batch_ready_parent_continuation"
MANUAL_BATCH_READY_CONTINUATION_METADATA_KEY = "ai_network_batch_ready_parent_continuation"
COLLECTION_STATUS_NOT_APPLICABLE = "not_applicable"
COLLECTION_STATUS_PENDING = "pending"
COLLECTION_STATUS_COLLECTED = "collected"
MANUAL_BATCH_LAUNCH_LEASE_SECONDS = 300
MANUAL_BATCH_STALE_LAUNCH_ERROR_CODE = "batch_launch_interrupted"

SLOT_TERMINAL_STATES = frozenset({"reported", "validated", "rejected", "unavailable"})
COHORT_PUBLICATION_READY_STATES = frozenset({"ready"})
COHORT_SYNTHESIS_TERMINAL_STATUSES = frozenset({"integrated"})
COHORT_SYNTHESIS_EXPLICIT_STOP_SUPPRESSION_CODE = (
    "COHORT_SYNTHESIS_SUPPRESSED_AFTER_EXPLICIT_USER_STOP"
)


@dataclass(frozen=True)
class EvidenceCohortBinding:
    cohort_id: UUID
    slot_id: str
    required: bool


@dataclass(frozen=True)
class EvidenceCohortReceipt:
    cohort_id: UUID
    slot_id: str
    required: bool
    outstanding_required_count: int
    evidence_state: str
    contradiction_state: str
    synthesis_status: str
    synthesis_revision: int
    synthesis_execution_id: UUID | None
    claim_acquired: bool
    schedule_recovery: bool = False
    completion_owner: str = COHORT_COMPLETION_OWNER_SYNTHESIS

    @property
    def ready_for_synthesis(self) -> bool:
        return (
            self.completion_owner == COHORT_COMPLETION_OWNER_SYNTHESIS
            and self.evidence_state == "ready"
            and self.contradiction_state == "resolved"
        )

    @property
    def should_schedule_synthesis(self) -> bool:
        return (
            (self.claim_acquired or self.schedule_recovery)
            and self.ready_for_synthesis
            and self.synthesis_status == "claimed"
            and self.synthesis_execution_id is not None
        )

    @property
    def should_wake_parent(self) -> bool:
        """Compatibility alias; cohort completion schedules synthesis, not a Parent wake."""
        return self.should_schedule_synthesis

    def as_metadata(self) -> dict[str, Any]:
        return {
            "cohort_id": str(self.cohort_id),
            "slot_id": self.slot_id,
            "required": self.required,
            "outstanding_required_count": self.outstanding_required_count,
            "evidence_state": self.evidence_state,
            "contradiction_state": self.contradiction_state,
            "synthesis_status": self.synthesis_status,
            "synthesis_revision": self.synthesis_revision,
            "synthesis_execution_id": (
                str(self.synthesis_execution_id) if self.synthesis_execution_id else None
            ),
            "claim_acquired": self.claim_acquired,
            "schedule_recovery": self.schedule_recovery,
            "completion_owner": self.completion_owner,
        }


def _coerce_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return UUID(text)
    except (TypeError, ValueError):
        return None


def _coerce_text(value: Any) -> str:
    return str(value or "").strip()


def _coerce_bool(value: Any, *, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value in (None, ""):
        return default
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def normalize_evidence_cohort_request(
    value: Any,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    if value in (None, ""):
        return None, None
    if not isinstance(value, dict):
        return None, ("evidence_cohort는 객체여야 합니다.", "invalid_evidence_cohort")

    allowed = {"cohort_id", "slot_id", "required"}
    unsupported = sorted(str(key) for key in value if str(key) not in allowed)
    if unsupported:
        return None, (
            f"evidence_cohort에 지원하지 않는 필드가 있습니다: {unsupported}",
            "invalid_evidence_cohort",
        )

    slot_id = _coerce_text(value.get("slot_id"))
    if not slot_id or len(slot_id) > 120:
        return None, (
            "evidence_cohort.slot_id는 1~120자의 비어 있지 않은 문자열이어야 합니다.",
            "invalid_evidence_cohort_slot_id",
        )
    cohort_id = _coerce_uuid(value.get("cohort_id")) if value.get("cohort_id") not in (None, "") else uuid4()
    if cohort_id is None:
        return None, (
            "evidence_cohort.cohort_id는 유효한 UUID여야 합니다.",
            "invalid_evidence_cohort_id",
        )
    return {
        "cohort_id": str(cohort_id),
        "slot_id": slot_id,
        "required": _coerce_bool(value.get("required"), default=True),
    }, None


def extract_evidence_cohort_binding(input_data: Any) -> EvidenceCohortBinding | None:
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    delegation = metadata.get("delegation")
    if not isinstance(delegation, dict):
        return None
    raw = delegation.get(COHORT_METADATA_KEY)
    if not isinstance(raw, dict):
        return None
    cohort_id = _coerce_uuid(raw.get("cohort_id"))
    slot_id = _coerce_text(raw.get("slot_id"))
    if cohort_id is None or not slot_id:
        return None
    return EvidenceCohortBinding(
        cohort_id=cohort_id,
        slot_id=slot_id,
        required=_coerce_bool(raw.get("required"), default=True),
    )


def build_cohort_synthesis_execution_id(*, cohort_id: UUID, revision: int) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"kait:delegation_evidence_cohort_synthesis:{cohort_id}:{int(revision)}",
    )



def build_manual_collection_batch_ready_execution_id(*, batch_id: UUID) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"kait:ai_network_batch_ready_parent_continuation:{batch_id}",
    )


async def register_manual_collection_batch(
    *,
    db: Any,
    batch_id: UUID,
    user_id: UUID,
    parent_session_id: UUID,
    parent_execution_id: UUID,
    parent_ai_instance_id: UUID,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Durably register the complete ordered batch plan before any worker starts."""

    if not items:
        raise ValueError("manual collection batch requires at least one item")
    item_ids = [_coerce_text(item.get("item_id")) for item in items]
    if any(not item_id or len(item_id) > 120 for item_id in item_ids):
        raise ValueError("batch item_id must be a non-empty string up to 120 characters")
    if len(set(item_ids)) != len(item_ids):
        raise ValueError("batch item_id values must be unique")

    existing_result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.cohort_id == batch_id)
        .with_for_update()
    )
    if existing_result.scalar_one_or_none() is not None:
        raise ValueError("batch_id is already registered")

    cohort = DelegationEvidenceCohort(
        cohort_id=batch_id,
        user_id=user_id,
        parent_session_id=parent_session_id,
        parent_execution_id=parent_execution_id,
        parent_ai_instance_id=parent_ai_instance_id,
        required_slot_ids=item_ids,
        completion_owner=COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        completion_policy="all_terminal",
        evidence_state="incomplete",
        contradiction_state="unchecked",
        synthesis_status="pending",
        synthesis_revision=0,
        collection_status=COLLECTION_STATUS_PENDING,
    )
    db.add(cohort)
    for index, item in enumerate(items):
        worker_ai_id = _coerce_uuid(item.get("worker_ai_id"))
        if worker_ai_id is None:
            raise ValueError("batch worker_ai_id must be a valid UUID")
        db.add(
            DelegationEvidenceSlot(
                cohort_id=batch_id,
                slot_id=item_ids[index],
                ticket_id=None,
                worker_ai_id=worker_ai_id,
                required=True,
                item_index=index,
                launch_state="planned",
                state="pending",
            )
        )
    await db.flush()
    return {
        "batch_id": str(batch_id),
        "completion_owner": COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        "collection_status": COLLECTION_STATUS_PENDING,
        "item_count": len(items),
        "items": [
            {
                "item_id": item_ids[index],
                "item_index": index,
                "worker_ai_id": str(_coerce_uuid(item.get("worker_ai_id"))),
                "launch_status": "planned",
            }
            for index, item in enumerate(items)
        ],
    }


async def mark_manual_collection_batch_launch_failed(
    *,
    db: Any,
    batch_id: UUID,
    item_id: str,
    error: dict[str, Any],
) -> dict[str, Any]:
    """Terminalize one planned item when no delegated ticket could be launched."""

    cohort_result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.cohort_id == batch_id)
        .with_for_update()
    )
    cohort = cohort_result.scalar_one_or_none()
    if cohort is None or _coerce_text(cohort.completion_owner) != COHORT_COMPLETION_OWNER_MANUAL_COLLECTION:
        raise ValueError("manual collection batch was not found")
    slot_result = await db.execute(
        select(DelegationEvidenceSlot)
        .where(
            DelegationEvidenceSlot.cohort_id == batch_id,
            DelegationEvidenceSlot.slot_id == item_id,
        )
        .with_for_update()
    )
    slot = slot_result.scalar_one_or_none()
    if slot is None:
        raise ValueError("manual collection batch item was not found")
    if slot.ticket_id is not None:
        raise ValueError("launched batch item cannot be terminalized as a launch failure")
    slot.launch_state = "launch_failed"
    slot.launch_error = dict(error)
    slot.state = "unavailable"
    slot.worker_status = "launch_failed"
    slot.reported_at = datetime.now(UTC)
    await db.flush()
    return await _refresh_manual_collection_batch_state(db=db, cohort=cohort)


def _as_utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def manual_batch_launch_lease_live(
    created_at: Any,
    *,
    now: datetime | None = None,
    launch_lease_seconds: int = MANUAL_BATCH_LAUNCH_LEASE_SECONDS,
) -> bool:
    """Whether a manual-collection batch still holds its durable launch lease.

    The single rule for "a planned slot is still a live launch reservation":
    stale-launch reconciliation terminalizes planned slots only after the lease,
    and delegation admission (services/execution/delegation_admission.py)
    counts planned slots as reserved capacity only during it. A cohort without a
    readable ``created_at`` is treated as live, as reconciliation always did.
    """

    now_ts = _as_utc_datetime(now) or datetime.now(UTC)
    created = _as_utc_datetime(created_at)
    return created is None or created > now_ts - timedelta(seconds=launch_lease_seconds)


@dataclass(frozen=True)
class PlannedBatchSlotReservation:
    """A live planned manual-batch slot that one delegated launch will bind."""

    cohort_id: UUID
    slot_id: str
    parent_session_id: UUID


async def count_live_planned_batch_slots(
    *,
    db: Any,
    user_id: UUID,
    parent_session_ids: Any,
    include_parent_session_id: UUID | None = None,
    now: datetime | None = None,
    launch_lease_seconds: int = MANUAL_BATCH_LAUNCH_LEASE_SECONDS,
) -> int:
    """Planned, not yet launched manual-batch slots whose launch lease is live.

    ``parent_session_ids`` is an iterable of session ids or a scalar SELECT of
    them (the batch caller's session is the cohort parent). Delegation
    admission counts these as reserved launch capacity; a slot whose batch lease
    expired no longer reserves anything (the next collect_batch reconciles it).
    """

    parent_column = DelegationEvidenceCohort.parent_session_id
    parent_filter = parent_column.in_(parent_session_ids)
    if include_parent_session_id is not None:
        parent_filter = or_(parent_filter, parent_column == include_parent_session_id)
    result = await db.execute(
        select(DelegationEvidenceCohort.created_at, func.count(DelegationEvidenceSlot.slot_id))
        .select_from(DelegationEvidenceSlot)
        .join(
            DelegationEvidenceCohort,
            DelegationEvidenceCohort.cohort_id == DelegationEvidenceSlot.cohort_id,
        )
        .where(
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
            parent_filter,
            DelegationEvidenceSlot.launch_state == "planned",
            DelegationEvidenceSlot.ticket_id.is_(None),
        )
        .group_by(DelegationEvidenceCohort.cohort_id, DelegationEvidenceCohort.created_at)
    )
    now_ts = _as_utc_datetime(now) or datetime.now(UTC)
    return sum(
        int(count or 0)
        for created_at, count in result.all()
        if manual_batch_launch_lease_live(
            created_at,
            now=now_ts,
            launch_lease_seconds=launch_lease_seconds,
        )
    )


async def load_live_planned_batch_slot_reservation(
    *,
    db: Any,
    user_id: UUID,
    binding: EvidenceCohortBinding,
    parent_execution_id: UUID,
    worker_ai_id: UUID,
    now: datetime | None = None,
    launch_lease_seconds: int = MANUAL_BATCH_LAUNCH_LEASE_SECONDS,
) -> PlannedBatchSlotReservation | None:
    """The live planned slot this launch will bind, verified from the server rows.

    Same identity rule that :func:`ensure_evidence_cohort_slot` enforces when it
    turns the slot ``planned`` -> ``launched`` in the launch transaction: same
    user, a manual-collection cohort of the same parent execution, the same
    worker AI, still unbound. A model-supplied ``evidence_cohort`` argument alone
    proves nothing.
    """

    result = await db.execute(
        select(DelegationEvidenceCohort.parent_session_id, DelegationEvidenceCohort.created_at)
        .select_from(DelegationEvidenceSlot)
        .join(
            DelegationEvidenceCohort,
            DelegationEvidenceCohort.cohort_id == DelegationEvidenceSlot.cohort_id,
        )
        .where(
            DelegationEvidenceSlot.cohort_id == binding.cohort_id,
            DelegationEvidenceSlot.slot_id == binding.slot_id,
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
            DelegationEvidenceCohort.parent_execution_id == parent_execution_id,
            DelegationEvidenceSlot.worker_ai_id == worker_ai_id,
            DelegationEvidenceSlot.launch_state == "planned",
            DelegationEvidenceSlot.ticket_id.is_(None),
        )
        .limit(1)
    )
    row = result.first()
    if row is None:
        return None
    parent_session_id, created_at = row
    if not manual_batch_launch_lease_live(
        created_at,
        now=now,
        launch_lease_seconds=launch_lease_seconds,
    ):
        return None
    parent_session_uuid = _coerce_uuid(parent_session_id)
    if parent_session_uuid is None:
        return None
    return PlannedBatchSlotReservation(
        cohort_id=binding.cohort_id,
        slot_id=binding.slot_id,
        parent_session_id=parent_session_uuid,
    )


async def reconcile_stale_manual_collection_batch_launches(
    *,
    db: Any,
    batch_id: UUID,
    user_id: UUID,
    now: datetime | None = None,
    launch_lease_seconds: int = MANUAL_BATCH_LAUNCH_LEASE_SECONDS,
) -> dict[str, Any] | None:
    """Terminalize planned slots left behind by an interrupted batch launcher."""

    if launch_lease_seconds < 1:
        raise ValueError("launch_lease_seconds must be positive")
    cohort_result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(
            DelegationEvidenceCohort.cohort_id == batch_id,
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner
            == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        )
        .with_for_update()
    )
    cohort = cohort_result.scalar_one_or_none()
    if cohort is None:
        return None

    now_ts = _as_utc_datetime(now) or datetime.now(UTC)
    if manual_batch_launch_lease_live(
        getattr(cohort, "created_at", None),
        now=now_ts,
        launch_lease_seconds=launch_lease_seconds,
    ):
        return await _refresh_manual_collection_batch_state(db=db, cohort=cohort)

    slots_result = await db.execute(
        select(DelegationEvidenceSlot)
        .where(DelegationEvidenceSlot.cohort_id == batch_id)
        .with_for_update()
    )
    reconciled_item_ids: list[str] = []
    for slot in slots_result.scalars().all():
        if (
            slot.ticket_id is None
            and _coerce_text(slot.launch_state).lower() == "planned"
            and _coerce_text(slot.state).lower() not in SLOT_TERMINAL_STATES
        ):
            slot.launch_state = "launch_failed"
            slot.launch_error = {
                "code": MANUAL_BATCH_STALE_LAUNCH_ERROR_CODE,
                "message": "Delegation launch did not complete before the durable launch lease expired.",
                "reconciled_at": now_ts.isoformat(),
                "launch_lease_seconds": int(launch_lease_seconds),
            }
            slot.state = "unavailable"
            slot.worker_status = "launch_failed"
            slot.reported_at = now_ts
            reconciled_item_ids.append(str(slot.slot_id))
    await db.flush()
    state = await _refresh_manual_collection_batch_state(db=db, cohort=cohort)
    return {
        **state,
        "stale_launch_reconciled": bool(reconciled_item_ids),
        "reconciled_item_ids": reconciled_item_ids,
    }


async def _load_manual_collection_worker_fact_publication(
    *,
    db: Any,
    parent_execution_id: UUID,
    slot: DelegationEvidenceSlot,
) -> tuple[bool, dict[str, Any] | None]:
    ticket_id = _coerce_uuid(slot.ticket_id)
    if ticket_id is None:
        return False, None
    worker_status = _coerce_text(slot.worker_status).lower()
    if not worker_status:
        return False, None
    idempotency_key = f"worker_fact:{ticket_id}:{worker_status}"
    journal_result = await db.execute(
        select(ExecutionEventJournal)
        .where(
            ExecutionEventJournal.execution_id == parent_execution_id,
            ExecutionEventJournal.event_type == "worker_fact",
            ExecutionEventJournal.idempotency_key == idempotency_key,
        )
        .limit(1)
    )
    journal = journal_result.scalar_one_or_none()
    if journal is None:
        return False, None
    payload = getattr(journal, "payload", None)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or str(data.get("worker_execution_id") or data.get("ticket_id") or "") != str(ticket_id):
        return False, None
    return True, data


async def _refresh_manual_collection_batch_state(
    *,
    db: Any,
    cohort: DelegationEvidenceCohort,
) -> dict[str, Any]:
    slots_result = await db.execute(
        select(DelegationEvidenceSlot).where(
            DelegationEvidenceSlot.cohort_id == cohort.cohort_id,
            DelegationEvidenceSlot.required.is_(True),
        )
    )
    slots = list(slots_result.scalars().all())
    outstanding_required_count = sum(
        1 for slot in slots if _coerce_text(slot.state).lower() not in SLOT_TERMINAL_STATES
    )
    unavailable_required_count = sum(
        1 for slot in slots if _coerce_text(slot.state).lower() == "unavailable"
    )
    if outstanding_required_count:
        cohort.evidence_state = "incomplete"
        cohort.contradiction_state = "unchecked"
    else:
        cohort.evidence_state = "ready"
        cohort.contradiction_state = "unresolved" if unavailable_required_count else "resolved"
    await db.flush()
    return {
        "batch_id": str(cohort.cohort_id),
        "terminal": outstanding_required_count == 0,
        "outstanding_item_count": outstanding_required_count,
        "unavailable_item_count": unavailable_required_count,
        "evidence_state": str(cohort.evidence_state),
        "contradiction_state": str(cohort.contradiction_state),
        "collection_status": str(cohort.collection_status),
    }


async def load_manual_collection_batch(
    *,
    db: Any,
    batch_id: UUID,
    user_id: UUID,
) -> dict[str, Any] | None:
    cohort_result = await db.execute(
        select(DelegationEvidenceCohort).where(
            DelegationEvidenceCohort.cohort_id == batch_id,
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        ).execution_options(populate_existing=True)
    )
    cohort = cohort_result.scalar_one_or_none()
    if cohort is None:
        return None
    slots_result = await db.execute(
        select(DelegationEvidenceSlot).where(DelegationEvidenceSlot.cohort_id == batch_id)
    )
    slots = sorted(
        list(slots_result.scalars().all()),
        key=lambda slot: (
            int(slot.item_index) if slot.item_index is not None else 2**31,
            str(slot.slot_id),
        ),
    )
    projected_items: list[dict[str, Any]] = []
    outstanding_item_count = 0
    unavailable_item_count = 0
    for slot in slots:
        slot_state = _coerce_text(slot.state).lower()
        launch_state = _coerce_text(slot.launch_state).lower()
        state_is_terminal = slot_state in SLOT_TERMINAL_STATES
        published_worker_fact: dict[str, Any] | None = None
        if launch_state == "launch_failed" and state_is_terminal:
            result_publication_status = "not_applicable"
            collectible_terminal = True
        elif state_is_terminal:
            published, published_worker_fact = await _load_manual_collection_worker_fact_publication(
                db=db,
                parent_execution_id=cohort.parent_execution_id,
                slot=slot,
            )
            result_publication_status = "published" if published else "pending"
            collectible_terminal = published
        else:
            result_publication_status = "pending"
            collectible_terminal = False

        if bool(slot.required) and not collectible_terminal:
            outstanding_item_count += 1
        if bool(slot.required) and collectible_terminal and slot_state == "unavailable":
            unavailable_item_count += 1

        canonical_result = (
            published_worker_fact.get("result")
            if isinstance(published_worker_fact, dict)
            and isinstance(published_worker_fact.get("result"), dict)
            else None
        )
        canonical_result_ssot = (
            published_worker_fact.get("result_ssot")
            if isinstance(published_worker_fact, dict)
            and isinstance(published_worker_fact.get("result_ssot"), dict)
            else None
        )
        canonical_result_digest = (
            _coerce_text(published_worker_fact.get("result_digest")) or None
            if isinstance(published_worker_fact, dict)
            else None
        )
        projected_items.append(
            {
                "item_id": str(slot.slot_id),
                "item_index": int(slot.item_index) if slot.item_index is not None else None,
                "target_ai_id": str(slot.worker_ai_id),
                "ticket_id": str(slot.ticket_id) if slot.ticket_id else None,
                "launch_status": str(slot.launch_state),
                "launch_error": dict(slot.launch_error) if isinstance(slot.launch_error, dict) else None,
                "state": str(slot.state),
                "worker_status": str(slot.worker_status or "") or None,
                "result_publication_status": result_publication_status,
                "collectible_terminal": collectible_terminal,
                "result_digest": canonical_result_digest,
                "result_ssot": canonical_result_ssot,
                "result": canonical_result,
            }
        )

    terminal = outstanding_item_count == 0
    return {
        "batch_id": str(cohort.cohort_id),
        "terminal": terminal,
        "collection_status": str(cohort.collection_status),
        "evidence_state": str(cohort.evidence_state) if terminal else "incomplete",
        "contradiction_state": str(cohort.contradiction_state) if terminal else "unchecked",
        "item_count": len(slots),
        "outstanding_item_count": outstanding_item_count,
        "unavailable_item_count": unavailable_item_count,
        "items": projected_items,
    }


def project_manual_collection_batch_status(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Project batch progress without exposing terminal evidence before collection."""

    projected = {key: value for key, value in snapshot.items() if key != "items"}
    projected["items"] = [
        {
            key: item.get(key)
            for key in (
                "item_id",
                "item_index",
                "target_ai_id",
                "ticket_id",
                "launch_status",
                "launch_error",
                "state",
                "worker_status",
                "result_publication_status",
                "collectible_terminal",
            )
        }
        for item in list(snapshot.get("items") or [])
    ]
    projected["result_payload_omitted"] = True
    projected["result_payload_omitted_reason"] = "batch_not_collectively_terminal"
    return projected


async def _mark_manual_collection_worker_results_consumed(
    *,
    db: Any,
    user_id: UUID,
    results: list[dict[str, Any]],
) -> int:
    """Close per-ticket unread obligations in the same transaction as first collection."""

    from kait_os_main.core.execution.delegation_obligation import (
        DELEGATION_RESULT_CONSUMPTION_METADATA_KEY,
        apply_delegation_result_consumption_claim,
        delegation_result_manually_consumed,
        get_delegation_result_consumption_claim,
    )
    from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
        mutate_execution_input_data_for_user,
    )

    claimed_at = datetime.now(UTC).isoformat()
    marked_count = 0
    for item in results:
        if str(item.get("launch_status") or "") != "launched":
            continue
        ticket_id = _coerce_uuid(item.get("ticket_id"))
        if ticket_id is None:
            raise RuntimeError("collected launched batch item is missing its worker ticket")
        persisted_claim: dict[str, Any] = {}

        def _apply_claim(input_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            nonlocal persisted_claim
            existing_claim = get_delegation_result_consumption_claim(input_data)
            was_consumed = delegation_result_manually_consumed(input_data)
            updated, claim, changed = apply_delegation_result_consumption_claim(
                input_data,
                claimed_at=claimed_at,
            )
            if not claim:
                raise RuntimeError(
                    "collected batch worker ticket does not allow tracked result consumption"
                )
            if not was_consumed:
                metadata = dict(
                    updated.get("metadata")
                    if isinstance(updated.get("metadata"), dict)
                    else {}
                )
                delegation = dict(
                    metadata.get("delegation")
                    if isinstance(metadata.get("delegation"), dict)
                    else {}
                )
                claim = dict(claim)
                claim["claim_owner"] = "manual_collection_batch"
                claim["claim_source"] = "ai_network.collect_batch"
                delegation[DELEGATION_RESULT_CONSUMPTION_METADATA_KEY] = claim
                metadata["delegation"] = delegation
                updated["metadata"] = metadata
                changed = True
            elif existing_claim:
                claim = dict(existing_claim)
            persisted_claim = dict(claim)
            return updated, changed

        changed = await mutate_execution_input_data_for_user(
            db,
            execution_id=ticket_id,
            user_id=user_id,
            mutate=_apply_claim,
        )
        if changed is None or not persisted_claim:
            raise RuntimeError("collected batch worker ticket consumption owner is missing")
        marked_count += 1
    return marked_count


async def collect_manual_collection_batch(
    *,
    db: Any,
    batch_id: UUID,
    user_id: UUID,
) -> dict[str, Any] | None:
    """Claim and return one terminal ordered batch body exactly once."""

    # Collection and a queued ready wake compete for the same session scope.
    # Keep this mutex until the caller commits the batch and per-ticket claims.
    scope = (await db.execute(
        select(DelegationEvidenceCohort.parent_session_id, DelegationEvidenceCohort.parent_ai_instance_id)
        .where(
            DelegationEvidenceCohort.cohort_id == batch_id,
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
        )
    )).one_or_none()
    if scope is None:
        return None
    await lock_session_continuation_scope(
        db, user_id=user_id, session_id=scope[0], ai_instance_id=scope[1],
    )
    snapshot = await load_manual_collection_batch(db=db, batch_id=batch_id, user_id=user_id)
    if snapshot is None:
        return None
    if not snapshot["terminal"]:
        return {
            **project_manual_collection_batch_status(snapshot),
            "status": "processing",
            "collected": False,
        }
    if snapshot["collection_status"] == COLLECTION_STATUS_COLLECTED:
        consumed_ticket_count = await _mark_manual_collection_worker_results_consumed(
            db=db,
            user_id=user_id,
            results=list(snapshot.get("items") or []),
        )
        return {
            **{key: value for key, value in snapshot.items() if key != "items"},
            "status": "already_collected",
            "collected": False,
            "duplicate_collection": True,
            "consumed_ticket_count": consumed_ticket_count,
            "result_payload_omitted": True,
            "result_payload_omitted_reason": "batch_results_already_collected",
        }

    claim_result = await db.execute(
        update(DelegationEvidenceCohort)
        .where(
            DelegationEvidenceCohort.cohort_id == batch_id,
            DelegationEvidenceCohort.user_id == user_id,
            DelegationEvidenceCohort.completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION,
            DelegationEvidenceCohort.collection_status == COLLECTION_STATUS_PENDING,
        )
        .values(
            collection_status=COLLECTION_STATUS_COLLECTED,
            collected_at=datetime.now(UTC),
            evidence_state="collected",
        )
        .execution_options(synchronize_session=False)
    )
    if int(getattr(claim_result, "rowcount", 0) or 0) != 1:
        refreshed = await load_manual_collection_batch(db=db, batch_id=batch_id, user_id=user_id)
        if refreshed is None:
            return None
        consumed_ticket_count = await _mark_manual_collection_worker_results_consumed(
            db=db,
            user_id=user_id,
            results=list(refreshed.get("items") or []),
        )
        return {
            **{key: value for key, value in refreshed.items() if key != "items"},
            "status": "already_collected",
            "collected": False,
            "duplicate_collection": True,
            "consumed_ticket_count": consumed_ticket_count,
            "result_payload_omitted": True,
            "result_payload_omitted_reason": "batch_results_already_collected",
        }
    await db.flush()
    results = list(snapshot.pop("items"))
    consumed_ticket_count = await _mark_manual_collection_worker_results_consumed(
        db=db,
        user_id=user_id,
        results=results,
    )
    return {
        **snapshot,
        "collection_status": COLLECTION_STATUS_COLLECTED,
        "evidence_state": "collected",
        "status": "completed",
        "collected": True,
        "duplicate_collection": False,
        "consumed_ticket_count": consumed_ticket_count,
        "results": results,
    }


async def ensure_evidence_cohort_slot(
    *,
    db: Any,
    user_id: UUID,
    parent_session_id: UUID,
    parent_execution_id: UUID,
    parent_ai_instance_id: UUID,
    ticket_id: UUID,
    worker_ai_id: UUID,
    binding: EvidenceCohortBinding,
) -> DelegationEvidenceSlot:
    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.cohort_id == binding.cohort_id)
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        cohort = DelegationEvidenceCohort(
            cohort_id=binding.cohort_id,
            user_id=user_id,
            parent_session_id=parent_session_id,
            parent_execution_id=parent_execution_id,
            parent_ai_instance_id=parent_ai_instance_id,
            required_slot_ids=[binding.slot_id] if binding.required else [],
            completion_policy="all_terminal",
            evidence_state="incomplete",
            contradiction_state="unchecked",
            synthesis_status="pending",
            synthesis_revision=0,
            completion_owner=COHORT_COMPLETION_OWNER_SYNTHESIS,
            collection_status=COLLECTION_STATUS_NOT_APPLICABLE,
        )
        db.add(cohort)
        await db.flush()
    else:
        identity = (
            str(cohort.user_id),
            str(cohort.parent_session_id),
            str(cohort.parent_execution_id),
            str(cohort.parent_ai_instance_id),
        )
        expected_identity = (
            str(user_id),
            str(parent_session_id),
            str(parent_execution_id),
            str(parent_ai_instance_id),
        )
        if identity != expected_identity:
            raise ValueError("evidence cohort parent identity does not match the existing cohort")
        required_slot_ids = [str(value) for value in (cohort.required_slot_ids or [])]
        if binding.required and binding.slot_id not in required_slot_ids:
            cohort.required_slot_ids = [*required_slot_ids, binding.slot_id]

    existing = await db.execute(
        select(DelegationEvidenceSlot)
        .where(
            DelegationEvidenceSlot.cohort_id == binding.cohort_id,
            DelegationEvidenceSlot.slot_id == binding.slot_id,
        )
        .with_for_update()
    )
    slot = existing.scalar_one_or_none()
    if slot is not None:
        completion_owner = _coerce_text(cohort.completion_owner) or COHORT_COMPLETION_OWNER_SYNTHESIS
        if completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION and slot.ticket_id is None:
            if str(slot.worker_ai_id) != str(worker_ai_id):
                raise ValueError("planned batch item worker identity does not match the delegated target")
            if _coerce_text(slot.launch_state).lower() != "planned":
                raise ValueError("planned batch item is not available for ticket binding")
            slot.ticket_id = ticket_id
            slot.launch_state = "launched"
            slot.launch_error = None
            slot.state = "pending"
            await db.flush()
            return slot
        if str(slot.ticket_id) != str(ticket_id) or str(slot.worker_ai_id) != str(worker_ai_id):
            raise ValueError("evidence cohort slot is already bound to a different delegated ticket")
        return slot

    ticket_existing = await db.execute(
        select(DelegationEvidenceSlot).where(DelegationEvidenceSlot.ticket_id == ticket_id)
    )
    if ticket_existing.scalar_one_or_none() is not None:
        raise ValueError("delegated ticket is already bound to another evidence cohort slot")

    slot = DelegationEvidenceSlot(
        cohort_id=binding.cohort_id,
        slot_id=binding.slot_id,
        ticket_id=ticket_id,
        worker_ai_id=worker_ai_id,
        required=binding.required,
        state="pending",
    )
    db.add(slot)
    await db.flush()
    return slot


def _slot_state_from_worker_status(worker_status: Any) -> str:
    normalized = _coerce_text(worker_status).lower()
    if normalized == "completed":
        return "reported"
    if normalized in {"failed", "timeout", "interrupted", "cancelled", "canceled"}:
        return "unavailable"
    return "pending"


async def record_terminal_evidence_and_claim_synthesis(
    *,
    db: Any,
    worker_state: Any,
    worker_fact_data: dict[str, Any],
) -> EvidenceCohortReceipt | None:
    binding = extract_evidence_cohort_binding(getattr(worker_state, "input_data", None))
    if binding is None:
        return None

    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.cohort_id == binding.cohort_id)
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        raise RuntimeError("evidence cohort row is missing for a cohort-linked delegated ticket")

    slot_result = await db.execute(
        select(DelegationEvidenceSlot)
        .where(
            DelegationEvidenceSlot.cohort_id == binding.cohort_id,
            DelegationEvidenceSlot.slot_id == binding.slot_id,
        )
        .with_for_update()
    )
    slot = slot_result.scalar_one_or_none()
    if slot is None:
        raise RuntimeError("evidence cohort slot row is missing for a cohort-linked delegated ticket")
    worker_execution_id = _coerce_uuid(getattr(worker_state, "execution_id", None))
    if worker_execution_id is None or str(slot.ticket_id) != str(worker_execution_id):
        raise RuntimeError("evidence cohort slot ticket linkage mismatch")

    slot_was_terminal = _coerce_text(slot.state).lower() in SLOT_TERMINAL_STATES
    worker_status = _coerce_text(
        getattr(worker_state, "status", None) or worker_fact_data.get("worker_status")
    ).lower()
    slot.state = _slot_state_from_worker_status(worker_status)
    slot.worker_status = worker_status or None
    slot.result_digest = _coerce_text(worker_fact_data.get("result_digest")) or None
    slot.result_ssot = worker_fact_data.get("result_ssot") if isinstance(worker_fact_data.get("result_ssot"), dict) else None
    slot.evidence_payload = worker_fact_data.get("result") if isinstance(worker_fact_data.get("result"), dict) else None
    slot.reported_at = datetime.now(UTC)

    # Make each evidence fragment durable before evaluating cohort completeness.
    # This avoids the last-slot race where concurrent transactions each observe
    # the other slot as still pending and neither claims synthesis.
    await db.flush()
    commit = getattr(db, "commit", None)
    if callable(commit):
        await commit()

    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.cohort_id == binding.cohort_id)
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        raise RuntimeError("evidence cohort row disappeared after evidence persistence")

    slots_result = await db.execute(
        select(DelegationEvidenceSlot)
        .where(DelegationEvidenceSlot.cohort_id == binding.cohort_id)
        .with_for_update()
    )
    slots = list(slots_result.scalars().all())
    required_slots = [candidate for candidate in slots if bool(candidate.required)]
    outstanding_required_count = sum(
        1 for candidate in required_slots if _coerce_text(candidate.state).lower() not in SLOT_TERMINAL_STATES
    )
    unavailable_required_count = sum(
        1 for candidate in required_slots if _coerce_text(candidate.state).lower() == "unavailable"
    )

    completion_owner = _coerce_text(cohort.completion_owner) or COHORT_COMPLETION_OWNER_SYNTHESIS
    claim_acquired = False
    if outstanding_required_count:
        cohort.evidence_state = "incomplete"
        cohort.contradiction_state = "unchecked"
    elif completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION:
        cohort.evidence_state = "ready"
        cohort.contradiction_state = "unresolved" if unavailable_required_count else "resolved"
    elif unavailable_required_count:
        cohort.evidence_state = "inconsistent"
        cohort.contradiction_state = "unresolved"
    else:
        cohort.evidence_state = "ready"
        cohort.contradiction_state = "resolved"
        if cohort.synthesis_status == "pending":
            current_revision = int(cohort.synthesis_revision or 0)
            next_revision = current_revision + 1
            synthesis_execution_id = build_cohort_synthesis_execution_id(
                cohort_id=binding.cohort_id,
                revision=next_revision,
            )
            claim_result = await db.execute(
                update(DelegationEvidenceCohort)
                .where(
                    DelegationEvidenceCohort.cohort_id == binding.cohort_id,
                    DelegationEvidenceCohort.synthesis_status == "pending",
                    DelegationEvidenceCohort.synthesis_revision == current_revision,
                )
                .values(
                    synthesis_revision=next_revision,
                    synthesis_status="claimed",
                    synthesis_execution_id=synthesis_execution_id,
                )
                .execution_options(synchronize_session=False)
            )
            claim_acquired = int(getattr(claim_result, "rowcount", 0) or 0) == 1
            refresh = getattr(db, "refresh", None)
            if callable(refresh):
                await refresh(cohort)
            elif claim_acquired:
                cohort.synthesis_revision = next_revision
                cohort.synthesis_status = "claimed"
                cohort.synthesis_execution_id = synthesis_execution_id

    schedule_recovery = (
        slot_was_terminal
        and not claim_acquired
        and completion_owner == COHORT_COMPLETION_OWNER_SYNTHESIS
        and str(cohort.evidence_state) == "ready"
        and str(cohort.contradiction_state) == "resolved"
        and str(cohort.synthesis_status) == "claimed"
        and _coerce_uuid(cohort.synthesis_execution_id) is not None
    )
    await db.flush()
    if callable(commit):
        await commit()
    return EvidenceCohortReceipt(
        cohort_id=binding.cohort_id,
        slot_id=binding.slot_id,
        required=binding.required,
        outstanding_required_count=outstanding_required_count,
        evidence_state=str(cohort.evidence_state),
        contradiction_state=str(cohort.contradiction_state),
        synthesis_status=str(cohort.synthesis_status),
        synthesis_revision=int(cohort.synthesis_revision or 0),
        synthesis_execution_id=_coerce_uuid(cohort.synthesis_execution_id),
        claim_acquired=claim_acquired,
        schedule_recovery=schedule_recovery,
        completion_owner=completion_owner,
    )


async def schedule_manual_collection_batch_ready_continuation(
    *,
    db: Any,
    parent_state: Any,
    receipt: EvidenceCohortReceipt,
) -> dict[str, Any]:
    """Create one same-session Parent continuation when a manual batch becomes ready."""

    if receipt.completion_owner != COHORT_COMPLETION_OWNER_MANUAL_COLLECTION:
        return {"scheduled": False, "reason": "manual_collection_owner_required"}
    if receipt.outstanding_required_count != 0 or receipt.evidence_state != "ready":
        return {"scheduled": False, "reason": "manual_collection_batch_not_ready"}

    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
    from kait_os_main.services.execution.session_runtime_state_events import (
        publish_session_runtime_state_event_snapshot,
    )

    parent_execution_id = _coerce_uuid(getattr(parent_state, "execution_id", None))
    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    if not all((parent_execution_id, parent_session_id, parent_ai_id, parent_user_id)):
        raise RuntimeError("manual collection batch continuation parent identity is incomplete")

    continuation_execution_id = build_manual_collection_batch_ready_execution_id(
        batch_id=receipt.cohort_id,
    )
    commit = getattr(db, "commit", None)
    if not callable(commit):
        raise RuntimeError("manual collection batch continuation requires a commit owner")

    await lock_session_continuation_scope(
        db,
        user_id=parent_user_id,
        session_id=parent_session_id,
        ai_instance_id=parent_ai_id,
    )
    state = await crud_execution_state.get_execution_state(db, continuation_execution_id)
    if state is None:
        input_data = mark_session_continuation_candidate(
            {
                "source": MANUAL_BATCH_READY_CONTINUATION_SOURCE,
                "ai_instance_id": str(parent_ai_id),
                "session_id": str(parent_session_id),
                "user_message": (
                    "An ai_network delegate_batch is collectively terminal and ready for ordered collection. "
                    f"Call ai_network(action='collect_batch', batch_id='{receipt.cohort_id}') once, integrate every "
                    "result in input order, and do not fetch or poll the individual worker tickets."
                ),
                "input_type": "text",
                "attachments": [],
                "metadata": {
                    "source": MANUAL_BATCH_READY_CONTINUATION_SOURCE,
                    "actor": {
                        "kind": "resident_ai",
                        "origin": "supervisor_injection",
                        "id": str(parent_ai_id),
                        "account_id": str(parent_user_id),
                        "name": "ai_network batch ready",
                    },
                    MANUAL_BATCH_READY_CONTINUATION_METADATA_KEY: {
                        "batch_id": str(receipt.cohort_id),
                        "continuation_execution_id": str(continuation_execution_id),
                        "parent_execution_id": str(parent_execution_id),
                        "collect_action": "ai_network.collect_batch",
                        "result_owner": "execution_event_journal.worker_fact",
                        "ordered_by": "input_item_index",
                    },
                    "is_meta": True,
                    "visibility": "model_context",
                    "user_visible_projection": False,
                    "exclude_from_compaction_original_user_prompt": True,
                },
                "interrupt_mode": "save",
            },
            source=MANUAL_BATCH_READY_CONTINUATION_SOURCE,
        )
        state = await crud_execution_state.create_execution_state(
            db=db,
            execution_id=continuation_execution_id,
            session_id=parent_session_id,
            ai_instance_id=parent_ai_id,
            user_id=parent_user_id,
            input_data=input_data,
        )
    else:
        existing_input = getattr(state, "input_data", None)
        metadata = existing_input.get("metadata") if isinstance(existing_input, dict) else None
        continuation_metadata = (
            metadata.get(MANUAL_BATCH_READY_CONTINUATION_METADATA_KEY)
            if isinstance(metadata, dict)
            else None
        )
        if (
            not isinstance(continuation_metadata, dict)
            or str(continuation_metadata.get("batch_id") or "") != str(receipt.cohort_id)
            or str(getattr(state, "session_id", "") or "") != str(parent_session_id)
            or str(getattr(state, "ai_instance_id", "") or "") != str(parent_ai_id)
            or str(getattr(state, "user_id", "") or "") != str(parent_user_id)
        ):
            raise RuntimeError("manual collection batch continuation owner mismatch")
        existing_status = _coerce_text(getattr(state, "status", None)).lower()
        if existing_status not in {"", "pending"}:
            await commit()
            return {
                "scheduled": False,
                "reason": "manual_collection_batch_continuation_already_terminal_or_running",
                "execution_id": str(continuation_execution_id),
                "status": existing_status,
            }
        state.input_data = mark_session_continuation_candidate(
            existing_input if isinstance(existing_input, dict) else {},
            source=MANUAL_BATCH_READY_CONTINUATION_SOURCE,
        )

    admission = await admit_session_continuation(db, state=state)
    await commit()
    if admission.state == "suppressed":
        return {
            "scheduled": False,
            "reason": "manual_collection_batch_already_collected",
            "execution_id": str(continuation_execution_id),
            "batch_id": str(receipt.cohort_id),
            "admission_state": admission.state,
        }
    if not admission.should_enqueue:
        return {
            "scheduled": True,
            "reason": "manual_collection_batch_continuation_deferred",
            "execution_id": str(continuation_execution_id),
            "batch_id": str(receipt.cohort_id),
            "admission_state": admission.state,
            "blocking_execution_id": (
                str(admission.blocking_execution_id)
                if admission.blocking_execution_id is not None
                else None
            ),
        }

    claim_token = admission.publication_claim_token
    claim_generation = admission.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("manual collection batch continuation queue publication is missing its durable claim")
    try:
        await enqueue_graph_execution(str(continuation_execution_id))
    except Exception as exc:
        await mark_session_continuation_enqueue_result(
            db,
            execution_id=continuation_execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=exc,
        )
        await commit()
        raise

    await mark_session_continuation_enqueue_result(
        db,
        execution_id=continuation_execution_id,
        claim_token=claim_token,
        process_generation=claim_generation,
        error=None,
    )
    await commit()
    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            source=MANUAL_BATCH_READY_CONTINUATION_SOURCE,
            execution_id=continuation_execution_id,
            owner_profile_id=parent_ai_id,
        )
    except Exception as exc:
        logger.debug("[EvidenceCohort] failed to publish batch-ready state snapshot: %s", exc)
    return {
        "scheduled": True,
        "reason": "manual_collection_batch_continuation_enqueued",
        "execution_id": str(continuation_execution_id),
        "batch_id": str(receipt.cohort_id),
        "events_url": f"/api/execution/events/{continuation_execution_id}",
        "status_url": f"/api/execution/status/{continuation_execution_id}",
    }


async def load_evidence_cohort_synthesis_bundle(
    *,
    db: Any,
    cohort_id: UUID,
) -> dict[str, Any] | None:
    cohort_result = await db.execute(
        select(DelegationEvidenceCohort).where(
            DelegationEvidenceCohort.cohort_id == cohort_id
        )
    )
    cohort = cohort_result.scalar_one_or_none()
    if cohort is None:
        return None

    slots_result = await db.execute(
        select(DelegationEvidenceSlot).where(
            DelegationEvidenceSlot.cohort_id == cohort_id
        )
    )
    slots = sorted(
        list(slots_result.scalars().all()),
        key=lambda slot: str(slot.slot_id),
    )
    return {
        "cohort_id": str(cohort.cohort_id),
        "user_id": str(cohort.user_id),
        "parent_session_id": str(cohort.parent_session_id),
        "parent_execution_id": str(cohort.parent_execution_id),
        "parent_ai_instance_id": str(cohort.parent_ai_instance_id),
        "completion_owner": str(cohort.completion_owner),
        "collection_status": str(cohort.collection_status),
        "evidence_state": str(cohort.evidence_state),
        "contradiction_state": str(cohort.contradiction_state),
        "synthesis_status": str(cohort.synthesis_status),
        "synthesis_revision": int(cohort.synthesis_revision or 0),
        "synthesis_execution_id": (
            str(cohort.synthesis_execution_id) if cohort.synthesis_execution_id else None
        ),
        "slots": [
            {
                "slot_id": str(slot.slot_id),
                "ticket_id": str(slot.ticket_id) if slot.ticket_id else None,
                "worker_ai_id": str(slot.worker_ai_id),
                "required": bool(slot.required),
                "item_index": int(slot.item_index) if slot.item_index is not None else None,
                "launch_state": str(slot.launch_state),
                "launch_error": dict(slot.launch_error) if isinstance(slot.launch_error, dict) else None,
                "state": str(slot.state),
                "worker_status": str(slot.worker_status or "") or None,
                "result_digest": str(slot.result_digest or "") or None,
                "result_ssot": dict(slot.result_ssot) if isinstance(slot.result_ssot, dict) else None,
                "evidence": dict(slot.evidence_payload) if isinstance(slot.evidence_payload, dict) else None,
            }
            for slot in slots
        ],
    }


def is_evidence_cohort_synthesis_input(input_data: Any) -> bool:
    if not isinstance(input_data, dict):
        return False
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return False
    return isinstance(metadata.get(COHORT_SYNTHESIS_METADATA_KEY), dict)


def _build_synthesis_user_message(bundle: dict[str, Any]) -> str:
    evidence_json = safe_json_dumps(bundle.get("slots") or [], ensure_ascii=False, sort_keys=True)
    return (
        "A required delegated-evidence cohort is complete. Treat every worker result below as an evidence "
        "fragment, not an independently authoritative conclusion. Cross-check the complete cohort, resolve "
        "conflicts explicitly, and produce exactly one integrated synthesis for the Parent objective. Do not "
        "request or wait for the individual workers again.\n\n"
        f"<delegation_evidence_cohort cohort_id=\"{bundle.get('cohort_id')}\" "
        f"revision=\"{bundle.get('synthesis_revision')}\">\n"
        f"{evidence_json}\n"
        "</delegation_evidence_cohort>"
    )


def _build_synthesis_execution_input(
    *,
    bundle: dict[str, Any],
    receipt: EvidenceCohortReceipt,
    synthesis_execution_id: UUID,
    parent_execution_id: UUID,
    parent_session_id: UUID,
    parent_ai_id: UUID,
    parent_user_id: UUID,
) -> dict[str, Any]:
    return mark_session_continuation_candidate(
        {
            "source": COHORT_SYNTHESIS_SOURCE,
            "ai_instance_id": str(parent_ai_id),
            "session_id": str(parent_session_id),
            "user_message": _build_synthesis_user_message(bundle),
            "input_type": "text",
            "attachments": [],
            "metadata": {
                "source": COHORT_SYNTHESIS_SOURCE,
                "actor": {
                    "kind": "resident_ai",
                    "origin": "supervisor_injection",
                    "id": str(parent_ai_id),
                    "account_id": str(parent_user_id),
                    "name": "ai_network evidence synthesis",
                },
                COHORT_SYNTHESIS_METADATA_KEY: {
                    "cohort_id": str(receipt.cohort_id),
                    "synthesis_revision": receipt.synthesis_revision,
                    "synthesis_execution_id": str(synthesis_execution_id),
                    "parent_execution_id": str(parent_execution_id),
                    "required_slot_count": sum(
                        1 for slot in bundle.get("slots", []) if slot.get("required") is True
                    ),
                    "evidence_bundle": bundle,
                    "idempotency_owner": "cohort_row_claim_and_session_continuation_admission",
                },
                "is_meta": True,
                "visibility": "model_context",
                "user_visible_projection": False,
                "exclude_from_compaction_original_user_prompt": True,
            },
            "interrupt_mode": "save",
        },
        source=COHORT_SYNTHESIS_SOURCE,
    )


def _validate_existing_synthesis_owner(
    state: Any,
    *,
    receipt: EvidenceCohortReceipt,
    synthesis_execution_id: UUID,
    parent_execution_id: UUID,
    parent_session_id: UUID,
    parent_ai_id: UUID,
    parent_user_id: UUID,
) -> None:
    expected_identity = {
        "execution_id": synthesis_execution_id,
        "session_id": parent_session_id,
        "ai_instance_id": parent_ai_id,
        "user_id": parent_user_id,
    }
    for field_name, expected_value in expected_identity.items():
        if str(getattr(state, field_name, "") or "") != str(expected_value):
            raise RuntimeError(
                "evidence cohort synthesis deterministic execution owner mismatch: "
                f"field={field_name}"
            )

    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    synthesis_metadata = (
        metadata.get(COHORT_SYNTHESIS_METADATA_KEY)
        if isinstance(metadata, dict)
        and isinstance(metadata.get(COHORT_SYNTHESIS_METADATA_KEY), dict)
        else None
    )
    if not isinstance(synthesis_metadata, dict):
        raise RuntimeError("existing evidence cohort synthesis row is missing provenance metadata")
    expected_provenance = {
        "cohort_id": str(receipt.cohort_id),
        "synthesis_revision": int(receipt.synthesis_revision),
        "synthesis_execution_id": str(synthesis_execution_id),
        "parent_execution_id": str(parent_execution_id),
    }
    observed_provenance = {
        "cohort_id": str(synthesis_metadata.get("cohort_id") or ""),
        "synthesis_revision": int(synthesis_metadata.get("synthesis_revision") or 0),
        "synthesis_execution_id": str(synthesis_metadata.get("synthesis_execution_id") or ""),
        "parent_execution_id": str(synthesis_metadata.get("parent_execution_id") or ""),
    }
    if observed_provenance != expected_provenance:
        raise RuntimeError("existing evidence cohort synthesis row provenance mismatch")


async def _persist_synthesis_publication_result(
    db: Any,
    *,
    synthesis_execution_id: UUID,
    claim_token: str,
    process_generation: str,
    error: BaseException | None,
) -> None:
    state = await mark_session_continuation_enqueue_result(
        db,
        execution_id=synthesis_execution_id,
        claim_token=claim_token,
        process_generation=process_generation,
        error=error,
    )
    if state is None:
        raise RuntimeError("evidence cohort synthesis publication owner row is missing")
    commit = getattr(db, "commit", None)
    if not callable(commit):
        raise RuntimeError("evidence cohort synthesis publication requires a commit owner")
    await commit()


def _non_publisher_synthesis_result(
    *,
    receipt: EvidenceCohortReceipt,
    synthesis_execution_id: UUID,
    admission_state: str,
    marker: dict[str, Any],
    blocking_execution_id: UUID | None,
    execution_created: bool,
) -> dict[str, Any]:
    queue_state = _coerce_text(marker.get("queue_state")) or QUEUE_STATE_NOT_ENQUEUED
    if admission_state == ADMISSION_STATE_DEFERRED:
        reason = "evidence_cohort_synthesis_deferred"
    elif queue_state == QUEUE_STATE_ENQUEUE_CLAIMED:
        reason = "evidence_cohort_synthesis_publication_claimed"
    elif queue_state == QUEUE_STATE_ENQUEUED:
        reason = "evidence_cohort_synthesis_already_enqueued"
    else:
        reason = "evidence_cohort_synthesis_not_selected_for_publication"
    return {
        "scheduled": True,
        "reason": reason,
        "execution_id": str(synthesis_execution_id),
        "cohort_id": str(receipt.cohort_id),
        "synthesis_revision": receipt.synthesis_revision,
        "admission_state": admission_state,
        "queue_state": queue_state,
        "enqueued": queue_state == QUEUE_STATE_ENQUEUED,
        "publication_marker_persisted": queue_state == QUEUE_STATE_ENQUEUED,
        "blocking_execution_id": (
            str(blocking_execution_id) if blocking_execution_id is not None else None
        ),
        "execution_created": execution_created,
    }


async def schedule_claimed_evidence_cohort_synthesis(
    *,
    db: Any,
    parent_state: Any,
    receipt: EvidenceCohortReceipt,
    allow_existing_claim: bool = False,
    process_generation: str | None = None,
) -> dict[str, Any]:
    """Create/admit the synthesis continuation, then publish only its durable claim."""

    existing_claim_ready = (
        allow_existing_claim
        and receipt.ready_for_synthesis
        and receipt.synthesis_status == "claimed"
        and receipt.synthesis_execution_id is not None
    )
    if not receipt.should_schedule_synthesis and not existing_claim_ready:
        return {"scheduled": False, "reason": "synthesis_claim_not_ready"}

    from kait_os_main.crud.execution import crud_execution_state
    from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
    from kait_os_main.services.execution.session_runtime_state_events import (
        publish_session_runtime_state_event_snapshot,
    )

    parent_session_id = _coerce_uuid(getattr(parent_state, "session_id", None))
    parent_ai_id = _coerce_uuid(getattr(parent_state, "ai_instance_id", None))
    parent_user_id = _coerce_uuid(getattr(parent_state, "user_id", None))
    parent_execution_id = _coerce_uuid(getattr(parent_state, "execution_id", None))
    synthesis_execution_id = receipt.synthesis_execution_id
    if not all(
        [
            parent_session_id,
            parent_ai_id,
            parent_user_id,
            parent_execution_id,
            synthesis_execution_id,
        ]
    ):
        raise RuntimeError("evidence cohort synthesis parent or execution identity is incomplete")

    commit = getattr(db, "commit", None)
    if not callable(commit):
        raise RuntimeError("evidence cohort synthesis preparation requires a commit owner")

    execution_created = False
    try:
        await lock_session_continuation_scope(
            db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            ai_instance_id=parent_ai_id,
        )
        bundle = await load_evidence_cohort_synthesis_bundle(
            db=db,
            cohort_id=receipt.cohort_id,
        )
        if bundle is None:
            raise RuntimeError("claimed evidence cohort is missing")
        if (
            str(bundle.get("parent_session_id")) != str(parent_session_id)
            or str(bundle.get("parent_ai_instance_id")) != str(parent_ai_id)
            or str(bundle.get("parent_execution_id")) != str(parent_execution_id)
            or str(bundle.get("user_id")) != str(parent_user_id)
            or int(bundle.get("synthesis_revision") or 0) != int(receipt.synthesis_revision)
            or str(bundle.get("synthesis_execution_id") or "")
            != str(synthesis_execution_id)
        ):
            raise RuntimeError("evidence cohort synthesis parent or revision identity mismatch")

        input_data = _build_synthesis_execution_input(
            bundle=bundle,
            receipt=receipt,
            synthesis_execution_id=synthesis_execution_id,
            parent_execution_id=parent_execution_id,
            parent_session_id=parent_session_id,
            parent_ai_id=parent_ai_id,
            parent_user_id=parent_user_id,
        )
        state = await crud_execution_state.get_execution_state(db, synthesis_execution_id)
        if state is None:
            state = await crud_execution_state.create_execution_state(
                db=db,
                execution_id=synthesis_execution_id,
                session_id=parent_session_id,
                ai_instance_id=parent_ai_id,
                user_id=parent_user_id,
                input_data=input_data,
            )
            execution_created = True
        else:
            _validate_existing_synthesis_owner(
                state,
                receipt=receipt,
                synthesis_execution_id=synthesis_execution_id,
                parent_execution_id=parent_execution_id,
                parent_session_id=parent_session_id,
                parent_ai_id=parent_ai_id,
                parent_user_id=parent_user_id,
            )
            existing_status = _coerce_text(getattr(state, "status", None)).lower()
            existing_error = getattr(state, "error_info", None)
            legacy_enqueue_failure = (
                existing_status == "failed"
                and isinstance(existing_error, dict)
                and existing_error.get("code") == "COHORT_SYNTHESIS_ENQUEUE_FAILED"
            )
            if legacy_enqueue_failure:
                state.status = "pending"
                state.error_info = None
                state.completed_at = None
                cohort_result = await db.execute(
                    select(DelegationEvidenceCohort)
                    .where(DelegationEvidenceCohort.cohort_id == receipt.cohort_id)
                    .with_for_update()
                )
                cohort = cohort_result.scalar_one_or_none()
                if cohort is not None:
                    cohort.synthesis_status = "claimed"
                    cohort.synthesis_error = None
                existing_status = "pending"
            if existing_status not in {"", "pending"}:
                await commit()
                return {
                    "scheduled": False,
                    "reason": "synthesis_execution_already_terminal_or_running",
                    "execution_id": str(synthesis_execution_id),
                    "status": existing_status,
                }
            state.input_data = mark_session_continuation_candidate(
                state.input_data if isinstance(getattr(state, "input_data", None), dict) else input_data,
                source=COHORT_SYNTHESIS_SOURCE,
            )

        admission = await admit_session_continuation(
            db,
            state=state,
            process_generation=process_generation,
        )
        marker = get_session_continuation_admission(state)
        await commit()
    except BaseException:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception("[EvidenceCohort] synthesis preparation rollback failed")
        raise

    if not admission.should_enqueue:
        return _non_publisher_synthesis_result(
            receipt=receipt,
            synthesis_execution_id=synthesis_execution_id,
            admission_state=admission.state,
            marker=marker,
            blocking_execution_id=admission.blocking_execution_id,
            execution_created=execution_created,
        )

    claim_token = admission.publication_claim_token
    claim_generation = admission.publication_process_generation
    if claim_token is None or claim_generation is None:
        raise RuntimeError("evidence cohort synthesis queue publication is missing its durable claim")

    try:
        await enqueue_graph_execution(str(synthesis_execution_id))
    except Exception as enqueue_exc:
        try:
            await _persist_synthesis_publication_result(
                db,
                synthesis_execution_id=synthesis_execution_id,
                claim_token=claim_token,
                process_generation=claim_generation,
                error=enqueue_exc,
            )
        except Exception:
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                try:
                    await rollback()
                except Exception:
                    logger.exception("[EvidenceCohort] enqueue failure settlement rollback failed")
            logger.exception(
                "[EvidenceCohort] failed to settle synthesis enqueue failure: %s",
                synthesis_execution_id,
            )
        raise

    try:
        await _persist_synthesis_publication_result(
            db,
            synthesis_execution_id=synthesis_execution_id,
            claim_token=claim_token,
            process_generation=claim_generation,
            error=None,
        )
    except Exception as marker_exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.exception("[EvidenceCohort] success settlement rollback failed")
        logger.exception(
            "[EvidenceCohort] queue accepted but synthesis marker did not commit: %s",
            synthesis_execution_id,
        )
        return {
            "scheduled": True,
            "reason": "evidence_cohort_synthesis_queue_accepted_marker_unsettled",
            "execution_id": str(synthesis_execution_id),
            "cohort_id": str(receipt.cohort_id),
            "synthesis_revision": receipt.synthesis_revision,
            "admission_state": admission.state,
            "queue_state": QUEUE_STATE_ENQUEUE_CLAIMED,
            "enqueued": True,
            "publication_marker_persisted": False,
            "publication_error": str(marker_exc) or marker_exc.__class__.__name__,
            "execution_created": execution_created,
        }

    try:
        await publish_session_runtime_state_event_snapshot(
            db=db,
            user_id=parent_user_id,
            session_id=parent_session_id,
            source=COHORT_SYNTHESIS_SOURCE,
            execution_id=synthesis_execution_id,
            owner_profile_id=parent_ai_id,
        )
    except Exception as snapshot_exc:
        logger.debug("[EvidenceCohort] failed to publish synthesis state snapshot: %s", snapshot_exc)
    return {
        "scheduled": True,
        "reason": "evidence_cohort_synthesis_enqueued",
        "execution_id": str(synthesis_execution_id),
        "cohort_id": str(receipt.cohort_id),
        "synthesis_revision": receipt.synthesis_revision,
        "admission_state": admission.state,
        "queue_state": QUEUE_STATE_ENQUEUED,
        "enqueued": True,
        "publication_marker_persisted": True,
        "execution_created": execution_created,
    }


def _is_explicit_user_stop_synthesis_suppression(error_info: Any) -> bool:
    if not isinstance(error_info, dict):
        return False
    provenance = error_info.get("provenance")
    synthesis_execution_id = _coerce_uuid(error_info.get("synthesis_execution_id"))
    if (
        error_info.get("code") != COHORT_SYNTHESIS_EXPLICIT_STOP_SUPPRESSION_CODE
        or error_info.get("reason_category") != "cancel"
        or error_info.get("explicit_user_action") is not True
        or synthesis_execution_id is None
        or not isinstance(provenance, dict)
        or provenance.get("type") != "explicit_user_stop"
        or provenance.get("explicit_user_action") is not True
    ):
        return False
    source = provenance.get("source")
    if source == "session_continuation_admission":
        return _coerce_uuid(provenance.get("suppressed_by_execution_id")) is not None
    if source == "crud_execution_state.cancel_execution":
        return _coerce_uuid(provenance.get("cancelled_execution_id")) == synthesis_execution_id
    return False


async def _mark_claimed_evidence_cohort_synthesis_suppressed(
    *,
    db: Any,
    synthesis_execution_id: UUID,
    suppression_error: dict[str, Any],
) -> bool:
    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(
            DelegationEvidenceCohort.synthesis_execution_id == synthesis_execution_id,
            DelegationEvidenceCohort.synthesis_status == "claimed",
        )
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        return False
    cohort.synthesis_status = "failed"
    cohort.integrated_at = None
    cohort.synthesis_error = suppression_error
    await db.flush()
    return True


async def mark_evidence_cohort_synthesis_suppressed(
    *,
    db: Any,
    synthesis_execution_id: UUID,
    suppressed_by_execution_id: UUID,
    suppressed_at: datetime | None = None,
) -> bool:
    """Settle a deferred sibling synthesis after an explicit session stop."""

    now_ts = suppressed_at or datetime.now(UTC)
    if now_ts.tzinfo is None:
        now_ts = now_ts.replace(tzinfo=UTC)
    return await _mark_claimed_evidence_cohort_synthesis_suppressed(
        db=db,
        synthesis_execution_id=synthesis_execution_id,
        suppression_error={
            "code": COHORT_SYNTHESIS_EXPLICIT_STOP_SUPPRESSION_CODE,
            "reason": "session_continuation_suppressed_after_user_stop",
            "reason_category": "cancel",
            "message": (
                "Evidence cohort synthesis was suppressed because the user explicitly stopped "
                "the session"
            ),
            "explicit_user_action": True,
            "synthesis_execution_id": str(synthesis_execution_id),
            "suppressed_at": now_ts.astimezone(UTC).isoformat(),
            "provenance": {
                "type": "explicit_user_stop",
                "source": "session_continuation_admission",
                "explicit_user_action": True,
                "suppressed_by_execution_id": str(suppressed_by_execution_id),
            },
        },
    )


async def mark_evidence_cohort_synthesis_cancelled_by_user(
    *,
    db: Any,
    synthesis_execution_id: UUID,
    cancelled_at: datetime | None = None,
) -> bool:
    """Settle a directly cancelled synthesis in the caller's cancellation transaction."""

    now_ts = cancelled_at or datetime.now(UTC)
    if now_ts.tzinfo is None:
        now_ts = now_ts.replace(tzinfo=UTC)
    return await _mark_claimed_evidence_cohort_synthesis_suppressed(
        db=db,
        synthesis_execution_id=synthesis_execution_id,
        suppression_error={
            "code": COHORT_SYNTHESIS_EXPLICIT_STOP_SUPPRESSION_CODE,
            "reason": "evidence_cohort_synthesis_cancelled_by_user",
            "reason_category": "cancel",
            "message": "Evidence cohort synthesis was explicitly cancelled by the user",
            "explicit_user_action": True,
            "synthesis_execution_id": str(synthesis_execution_id),
            "suppressed_at": now_ts.astimezone(UTC).isoformat(),
            "provenance": {
                "type": "explicit_user_stop",
                "source": "crud_execution_state.cancel_execution",
                "explicit_user_action": True,
                "cancelled_execution_id": str(synthesis_execution_id),
            },
        },
    )


async def mark_evidence_cohort_synthesis_terminal(
    *,
    db: Any,
    synthesis_execution_id: UUID,
    status: Any,
    error_info: Any = None,
) -> bool:
    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.synthesis_execution_id == synthesis_execution_id)
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        return False
    normalized_status = _coerce_text(status).lower()
    if normalized_status == "completed":
        cohort.synthesis_status = "integrated"
        cohort.integrated_at = datetime.now(UTC)
        cohort.synthesis_error = None
    elif normalized_status in {"failed", "timeout", "interrupted", "cancelled", "canceled"}:
        cohort.synthesis_status = "failed"
        cohort.synthesis_error = (
            dict(error_info)
            if isinstance(error_info, dict)
            else {"message": _coerce_text(error_info) or f"synthesis ended with {normalized_status}"}
        )
    else:
        return False
    await db.flush()
    return True


async def load_session_publication_hold(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    publication_execution_id: UUID | None = None,
) -> dict[str, Any] | None:
    query = select(DelegationEvidenceCohort).where(
        DelegationEvidenceCohort.user_id == user_id,
        DelegationEvidenceCohort.parent_session_id == session_id,
    )
    if publication_execution_id is not None:
        query = query.where(
            DelegationEvidenceCohort.parent_execution_id == publication_execution_id
        )
    result = await db.execute(
        query.order_by(DelegationEvidenceCohort.created_at.desc())
    )
    cohorts = list(result.scalars().all())
    for cohort in cohorts:
        completion_owner = _coerce_text(cohort.completion_owner) or COHORT_COMPLETION_OWNER_SYNTHESIS
        collection_status = _coerce_text(cohort.collection_status) or COLLECTION_STATUS_NOT_APPLICABLE
        if completion_owner == COHORT_COMPLETION_OWNER_MANUAL_COLLECTION:
            if collection_status == COLLECTION_STATUS_COLLECTED:
                continue
            slots_result = await db.execute(
                select(DelegationEvidenceSlot).where(
                    DelegationEvidenceSlot.cohort_id == cohort.cohort_id,
                    DelegationEvidenceSlot.required.is_(True),
                )
            )
            required_slots = list(slots_result.scalars().all())
            outstanding_required_count = sum(
                1 for slot in required_slots if _coerce_text(slot.state).lower() not in SLOT_TERMINAL_STATES
            )
            return {
                "cohort_id": str(cohort.cohort_id),
                "batch_id": str(cohort.cohort_id),
                "completion_owner": completion_owner,
                "collection_status": collection_status,
                "evidence_state": _coerce_text(cohort.evidence_state).lower() or "incomplete",
                "contradiction_state": _coerce_text(cohort.contradiction_state).lower() or "unchecked",
                "synthesis_status": _coerce_text(cohort.synthesis_status).lower() or "pending",
                "synthesis_revision": int(cohort.synthesis_revision or 0),
                "synthesis_execution_id": None,
                "outstanding_required_count": outstanding_required_count,
            }
        evidence_state = _coerce_text(cohort.evidence_state).lower()
        contradiction_state = _coerce_text(cohort.contradiction_state).lower()
        synthesis_status = _coerce_text(cohort.synthesis_status).lower()
        synthesis_error = (
            dict(cohort.synthesis_error)
            if isinstance(cohort.synthesis_error, dict)
            else None
        )
        terminal_without_hold = (
            synthesis_status in COHORT_SYNTHESIS_TERMINAL_STATUSES
            or (
                synthesis_status == "failed"
                and _is_explicit_user_stop_synthesis_suppression(synthesis_error)
            )
        )
        if (
            evidence_state in COHORT_PUBLICATION_READY_STATES
            and contradiction_state == "resolved"
            and terminal_without_hold
        ):
            continue
        slots_result = await db.execute(
            select(DelegationEvidenceSlot).where(
                DelegationEvidenceSlot.cohort_id == cohort.cohort_id,
                DelegationEvidenceSlot.required.is_(True),
            )
        )
        required_slots = list(slots_result.scalars().all())
        outstanding_required_count = sum(
            1 for slot in required_slots if _coerce_text(slot.state).lower() not in SLOT_TERMINAL_STATES
        )
        return {
            "cohort_id": str(cohort.cohort_id),
            "evidence_state": evidence_state or "incomplete",
            "contradiction_state": contradiction_state or "unchecked",
            "synthesis_status": synthesis_status or "pending",
            "synthesis_revision": int(cohort.synthesis_revision or 0),
            "synthesis_execution_id": (
                str(cohort.synthesis_execution_id) if cohort.synthesis_execution_id else None
            ),
            "outstanding_required_count": outstanding_required_count,
        }
    return None


async def mark_synthesis_integrated(
    *,
    db: Any,
    synthesis_execution_id: UUID,
) -> bool:
    result = await db.execute(
        select(DelegationEvidenceCohort)
        .where(DelegationEvidenceCohort.synthesis_execution_id == synthesis_execution_id)
        .with_for_update()
    )
    cohort = result.scalar_one_or_none()
    if cohort is None:
        return False
    cohort.synthesis_status = "integrated"
    cohort.integrated_at = datetime.now(UTC)
    await db.flush()
    return True


__all__ = [
    "COHORT_COMPLETION_OWNER_MANUAL_COLLECTION",
    "COHORT_COMPLETION_OWNER_SYNTHESIS",
    "COLLECTION_STATUS_COLLECTED",
    "COLLECTION_STATUS_NOT_APPLICABLE",
    "COLLECTION_STATUS_PENDING",
    "COHORT_METADATA_KEY",
    "COHORT_SYNTHESIS_EXPLICIT_STOP_SUPPRESSION_CODE",
    "COHORT_SYNTHESIS_METADATA_KEY",
    "COHORT_SYNTHESIS_SOURCE",
    "EvidenceCohortBinding",
    "EvidenceCohortReceipt",
    "MANUAL_BATCH_LAUNCH_LEASE_SECONDS",
    "PlannedBatchSlotReservation",
    "build_cohort_synthesis_execution_id",
    "count_live_planned_batch_slots",
    "load_live_planned_batch_slot_reservation",
    "manual_batch_launch_lease_live",
    "build_manual_collection_batch_ready_execution_id",
    "collect_manual_collection_batch",
    "ensure_evidence_cohort_slot",
    "extract_evidence_cohort_binding",
    "is_evidence_cohort_synthesis_input",
    "load_manual_collection_batch",
    "project_manual_collection_batch_status",
    "load_evidence_cohort_synthesis_bundle",
    "load_session_publication_hold",
    "mark_manual_collection_batch_launch_failed",
    "mark_evidence_cohort_synthesis_cancelled_by_user",
    "mark_evidence_cohort_synthesis_terminal",
    "mark_evidence_cohort_synthesis_suppressed",
    "mark_synthesis_integrated",
    "normalize_evidence_cohort_request",
    "schedule_manual_collection_batch_ready_continuation",
    "schedule_claimed_evidence_cohort_synthesis",
    "register_manual_collection_batch",
    "record_terminal_evidence_and_claim_synthesis",
]
