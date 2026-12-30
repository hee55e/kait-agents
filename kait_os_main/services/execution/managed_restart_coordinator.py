"""Fail-closed coordinator for managed-restart pre-dispatch and precommit.

This owner verifies through ``precommit_verified`` but never invokes a
supervisor, process restart, generic shutdown, or any other dispatch surface.
The exclusive execution-admission transaction is retained on its own session
while durable operation and per-member evidence writes use separately injected
short UoWs.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from kait_os_main.utils.json_utils import clone_json_value


class ManagedRestartCoordinatorError(RuntimeError):
    """Base coordinator failure with stable bounded detail."""

    def __init__(self, code: str, detail: Mapping[str, Any] | None = None):
        self.code = str(code)
        self.detail = dict(detail or {})
        super().__init__(self.code)


class ManagedRestartCoordinatorVerificationRequired(ManagedRestartCoordinatorError):
    """Raised when pre-dispatch safety cannot be independently proven."""


class ManagedRestartDispatchDisabled(ManagedRestartCoordinatorError):
    """Raised by the deliberately disabled dispatch surface."""


@dataclass(frozen=True, slots=True)
class ManagedRestartManifestMemberCut:
    execution_id: str
    lease_owner: str
    process_generation: str
    journal_tail_seq: int

    @property
    def lease_key(self) -> tuple[str, str, str]:
        return (self.execution_id, self.lease_owner, self.process_generation)

    def to_payload(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "lease_owner": self.lease_owner,
            "process_generation": self.process_generation,
            "inventory_journal_tail_seq": self.journal_tail_seq,
        }


@dataclass(frozen=True, slots=True)
class ManagedRestartCoordinatorManifest:
    operation_id: str
    request_id: str
    admission_generation: int
    caller_execution_id: str | None
    members: tuple[ManagedRestartManifestMemberCut, ...]
    manifest_digest: str
    request_digest: str

    def body(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "operation_id": self.operation_id,
            "request_id": self.request_id,
            "admission_generation": self.admission_generation,
            "caller_execution_id": self.caller_execution_id,
            "members": [member.to_payload() for member in self.members],
        }

    def immutable_body(self) -> Mapping[str, Any]:
        members = tuple(MappingProxyType(member.to_payload()) for member in self.members)
        return MappingProxyType(
            {
                "schema_version": 1,
                "operation_id": self.operation_id,
                "request_id": self.request_id,
                "admission_generation": self.admission_generation,
                "caller_execution_id": self.caller_execution_id,
                "members": members,
            }
        )


@dataclass(frozen=True, slots=True)
class ManagedRestartCommittedRequest:
    member: ManagedRestartManifestMemberCut
    request: Any
    receipt: Any
    wake_hint_published: bool


@dataclass(frozen=True, slots=True)
class ManagedRestartPreDispatchResult:
    operation: Any
    manifest: ManagedRestartCoordinatorManifest | None
    committed_requests: tuple[ManagedRestartCommittedRequest, ...]
    advisory_lock_released: bool
    dispatch_enabled: bool = False
    idempotency_replayed: bool = False
    authoritative_phase: str = "awaiting_acks"
    lifecycle_terminal: bool = False
    dispatch_outcome: str = "not_started"


@dataclass(frozen=True, slots=True)
class ManagedRestartPrecommitResult:
    operation: Any
    permit: Mapping[str, Any]
    permit_digest: str
    replayed: bool
    advisory_lock_released: bool
    dispatch_enabled: bool = False


@dataclass(frozen=True, slots=True)
class ManagedRestartReconstructionProof:
    exact_request_proof: bool = False
    exact_checkpoint_proof: bool = False
    exact_capsule_proof: bool = False
    exact_ack_proof: bool = False
    fresh_census_complete: bool = False
    inventory_drift: bool = True
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ManagedRestartReconstructionResult:
    operation_id: str
    status: str
    verification_required: bool
    dispatch_enabled: bool = False
    detail: Mapping[str, Any] = field(default_factory=dict)


async def load_managed_restart_inventory(
    db: Any,
    *,
    caller_execution_id: UUID | str | None,
) -> tuple[Any, ...]:
    """Read the complete exact RUNNING/recovery-null census from the lock session.

    There is intentionally no LIMIT, pagination, age window, session filter, or
    worker filter. Only the exact caller execution may be excluded.
    """

    from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus

    statement = select(ExecutionState).where(
        ExecutionState.status == ExecutionStatus.RUNNING,
        ExecutionState.recovery_disposition.is_(None),
    )
    if caller_execution_id is not None:
        statement = statement.where(ExecutionState.execution_id != caller_execution_id)
    statement = statement.order_by(ExecutionState.execution_id.asc())
    result = await db.execute(statement)
    return tuple(result.scalars().all())


async def load_managed_restart_journal_cuts(
    db: Any,
    *,
    execution_ids: Sequence[str],
) -> dict[str, int]:
    """Load exact journal tails by aggregate, never by a truncated event window."""

    normalized_ids = tuple(str(value or "").strip() for value in execution_ids)
    if any(not value for value in normalized_ids):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_journal_cut_identity_invalid"
        )
    if not normalized_ids:
        return {}

    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

    statement = (
        select(ExecutionEventJournal.execution_id, func.max(ExecutionEventJournal.seq))
        .where(ExecutionEventJournal.execution_id.in_(normalized_ids))
        .group_by(ExecutionEventJournal.execution_id)
    )
    result = await db.execute(statement)
    cuts = {str(execution_id): int(max_seq or 0) for execution_id, max_seq in result.all()}
    return {execution_id: cuts.get(execution_id, 0) for execution_id in normalized_ids}


async def load_managed_restart_member_evidence(
    db: Any,
    *,
    operation_id: str,
    request_id: str,
    execution_id: str,
) -> tuple[Any | None, Any | None, Any | None, Any | None]:
    """Read one exact request/ACK/checkpoint/state aggregate without a latest-N scan."""

    from kait_os_main.crud.execution import crud_execution_event_journal
    from kait_os_main.db_models.execution_state import ExecutionState

    normalized_operation_id = _required_text(operation_id, field_name="operation_id")
    normalized_request_id = _required_text(request_id, field_name="request_id")
    normalized_execution_id = _required_text(execution_id, field_name="execution_id")
    request_key = (
        f"managed-restart-request:{normalized_operation_id}:"
        f"{normalized_request_id}:{normalized_execution_id}"
    )
    ack_key = (
        f"managed-restart-ack:{normalized_operation_id}:"
        f"{normalized_request_id}:{normalized_execution_id}"
    )
    request_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=normalized_execution_id,
        idempotency_key=request_key,
    )
    ack_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
        db,
        execution_id=normalized_execution_id,
        idempotency_key=ack_key,
    )
    checkpoint_row = None
    if ack_row is not None:
        payload = getattr(ack_row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        checkpoint_ref = data.get("checkpoint_ref") if isinstance(data, Mapping) else None
        checkpoint_key = (
            str(checkpoint_ref.get("idempotency_key") or "").strip()
            if isinstance(checkpoint_ref, Mapping)
            else ""
        )
        if checkpoint_key:
            checkpoint_row = (
                await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                    db,
                    execution_id=normalized_execution_id,
                    idempotency_key=checkpoint_key,
                )
            )
    state = await db.get(ExecutionState, normalized_execution_id)
    return request_row, checkpoint_row, ack_row, state


def _status_text(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip().lower()


def _required_text(value: Any, *, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_required_identity_missing",
            {"field": field_name},
        )
    return normalized


def _positive_generation(value: Any) -> int:
    if isinstance(value, bool):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_admission_generation_invalid"
        )
    try:
        generation = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_admission_generation_invalid"
        ) from exc
    if generation <= 0:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_admission_generation_invalid"
        )
    return generation


def _normalize_optional_uuid(value: UUID | str | None, *, field_name: str) -> UUID | None:
    if value is None or not str(value).strip():
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_uuid_invalid",
            {"field": field_name},
        ) from exc


def _operation_snapshot(value: Any) -> Any:
    return getattr(value, "operation", value)


_REPLAY_PHASE_METADATA: Mapping[str, tuple[bool, str]] = MappingProxyType(
    {
        "fenced": (False, "not_started"),
        "requesting": (False, "not_started"),
        "awaiting_acks": (False, "not_started"),
        "precommit_verified": (False, "not_started"),
        "dispatching": (False, "in_progress"),
        "dispatched": (False, "succeeded"),
        "awaiting_successor": (False, "succeeded"),
        "completed": (True, "succeeded"),
        "verification_required": (False, "verification_required"),
        "failed": (True, "failed"),
    }
)


def _replay_manifest_from_operation(
    operation: Any,
    *,
    digest: Callable[[Mapping[str, Any]], str],
) -> ManagedRestartCoordinatorManifest | None:
    status = _status_text(getattr(operation, "status", None))
    manifest_present = any(
        getattr(operation, field, None) is not None
        for field in ("manifest_payload", "manifest_digest", "request_digest")
    )
    if status in {
        "requesting",
        "awaiting_acks",
        "precommit_verified",
        "dispatching",
        "dispatched",
        "awaiting_successor",
        "completed",
    }:
        if not manifest_present:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_replay_manifest_missing",
                {"observed_status": status},
            )
        return _manifest_from_operation(
            operation,
            digest=digest,
            allow_request_digest_absent=(status == "requesting"),
        )
    if manifest_present:
        return _manifest_from_operation(operation, digest=digest)
    return None


def _validate_authoritative_replay(
    *,
    created: Any,
    fresh: Any,
    request_id: UUID | str,
    operation_id: UUID | str | None,
    caller_execution_id: UUID | None,
    idempotency_key: str,
    request_fingerprint: str,
    digest: Callable[[Mapping[str, Any]], str],
) -> tuple[ManagedRestartCoordinatorManifest | None, str, bool, str]:
    if getattr(created, "idempotency_replayed", None) is not True:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_marker_missing"
        )
    created_operation = _operation_snapshot(created)
    created_identity = str(getattr(created_operation, "operation_id", "") or "")
    fresh_identity = str(getattr(fresh, "operation_id", "") or "")
    if not created_identity or fresh_identity != created_identity:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_operation_identity_unverified"
        )
    if operation_id is not None and str(operation_id) != fresh_identity:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_requested_operation_conflict",
            {"requested_operation_id": str(operation_id), "operation_id": fresh_identity},
        )
    for field_name in (
        "request_id",
        "idempotency_key",
        "request_fingerprint",
        "admission_generation",
        "caller_execution_id",
    ):
        if getattr(created_operation, field_name, None) != getattr(fresh, field_name, None):
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_replay_identity_advanced_ambiguously",
                {"field": field_name, "operation_id": fresh_identity},
            )
    if str(getattr(fresh, "idempotency_key", "") or "") != str(idempotency_key).strip():
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_idempotency_key_unverified"
        )
    if str(getattr(fresh, "request_fingerprint", "") or "") != request_fingerprint:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_fingerprint_unverified"
        )
    observed_caller = getattr(fresh, "caller_execution_id", None)
    normalized_observed_caller = str(observed_caller) if observed_caller is not None else None
    normalized_requested_caller = (
        str(caller_execution_id) if caller_execution_id is not None else None
    )
    if normalized_observed_caller != normalized_requested_caller:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_caller_identity_unverified"
        )
    # ``create_or_replay_fence`` has already resolved the requested request_id
    # through the primary row or append-only alias in its serialized transaction.
    # Preserve that result, then require the fresh lifecycle row to retain the
    # same primary identity and generation instead of requiring the primary
    # request_id to equal a legitimate alias.
    _required_text(request_id, field_name="request_id")
    _positive_generation(getattr(fresh, "admission_generation", None))
    status = _status_text(getattr(fresh, "status", None))
    metadata = _REPLAY_PHASE_METADATA.get(status)
    if metadata is None:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_replay_status_unverified",
            {"observed_status": status},
        )
    manifest = _replay_manifest_from_operation(fresh, digest=digest)
    lifecycle_terminal, dispatch_outcome = metadata
    return manifest, status, lifecycle_terminal, dispatch_outcome


def _member_from_state(state: Any, *, journal_tail_seq: int) -> ManagedRestartManifestMemberCut:
    execution_id = _required_text(getattr(state, "execution_id", None), field_name="execution_id")
    lease_owner = str(getattr(state, "lease_owner", None) or "").strip()
    process_generation = str(getattr(state, "process_generation", None) or "").strip()
    if not lease_owner or not process_generation or getattr(state, "lease_expires_at", None) is None:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_malformed_lease_triplet",
            {"execution_id": execution_id},
        )
    if _status_text(getattr(state, "status", None)) != "running":
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_inventory_status_changed",
            {"execution_id": execution_id},
        )
    if getattr(state, "recovery_disposition", None) is not None:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_inventory_recovery_disposition_changed",
            {"execution_id": execution_id},
        )
    try:
        cut = int(journal_tail_seq)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_journal_cut_invalid",
            {"execution_id": execution_id},
        ) from exc
    if cut < 0:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_journal_cut_invalid",
            {"execution_id": execution_id},
        )
    return ManagedRestartManifestMemberCut(
        execution_id=execution_id,
        lease_owner=lease_owner,
        process_generation=process_generation,
        journal_tail_seq=cut,
    )


def build_coordinator_manifest(
    *,
    states: Sequence[Any],
    journal_cuts: Mapping[str, int],
    operation_id: str,
    request_id: str,
    admission_generation: int,
    caller_execution_id: UUID | str | None,
    digest: Callable[[Mapping[str, Any]], str],
) -> ManagedRestartCoordinatorManifest:
    normalized_caller = str(caller_execution_id) if caller_execution_id is not None else None
    seen: set[str] = set()
    members: list[ManagedRestartManifestMemberCut] = []
    for state in states:
        execution_id = _required_text(getattr(state, "execution_id", None), field_name="execution_id")
        if normalized_caller is not None and execution_id == normalized_caller:
            continue
        if execution_id in seen:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_inventory_identity_ambiguous",
                {"execution_id": execution_id},
            )
        seen.add(execution_id)
        if execution_id not in journal_cuts:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_journal_cut_missing",
                {"execution_id": execution_id},
            )
        members.append(
            _member_from_state(state, journal_tail_seq=journal_cuts[execution_id])
        )
    members.sort(key=lambda member: member.execution_id)
    body = {
        "schema_version": 1,
        "operation_id": _required_text(operation_id, field_name="operation_id"),
        "request_id": _required_text(request_id, field_name="request_id"),
        "admission_generation": _positive_generation(admission_generation),
        "caller_execution_id": normalized_caller,
        "members": [member.to_payload() for member in members],
    }
    manifest_digest = _required_text(digest(body), field_name="manifest_digest")
    request_digest = _required_text(
        digest({**body, "manifest_digest": manifest_digest}),
        field_name="request_digest",
    )
    manifest = ManagedRestartCoordinatorManifest(
        operation_id=body["operation_id"],
        request_id=body["request_id"],
        admission_generation=body["admission_generation"],
        caller_execution_id=normalized_caller,
        members=tuple(members),
        manifest_digest=manifest_digest,
        request_digest=request_digest,
    )
    verify_coordinator_manifest(manifest, digest=digest)
    return manifest


def verify_coordinator_manifest(
    manifest: ManagedRestartCoordinatorManifest,
    *,
    digest: Callable[[Mapping[str, Any]], str],
) -> None:
    body = manifest.body()
    observed_manifest_digest = digest(body)
    observed_request_digest = digest({**body, "manifest_digest": observed_manifest_digest})
    if observed_manifest_digest != manifest.manifest_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_manifest_digest_mismatch"
        )
    if observed_request_digest != manifest.request_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_request_digest_mismatch"
        )


def _manifest_from_operation(
    operation: Any,
    *,
    digest: Callable[[Mapping[str, Any]], str],
    allow_request_digest_absent: bool = False,
) -> ManagedRestartCoordinatorManifest:
    payload = getattr(operation, "manifest_payload", None)
    if not isinstance(payload, Mapping):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_payload_unverified"
        )
    if set(payload) != {
        "schema_version",
        "operation_id",
        "request_id",
        "admission_generation",
        "caller_execution_id",
        "members",
    }:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_shape_unverified"
        )
    raw_members = payload.get("members")
    if not isinstance(raw_members, (list, tuple)):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_members_unverified"
        )
    members: list[ManagedRestartManifestMemberCut] = []
    previous_execution_id: str | None = None
    for raw_member in raw_members:
        if not isinstance(raw_member, Mapping) or set(raw_member) != {
            "execution_id",
            "lease_owner",
            "process_generation",
            "inventory_journal_tail_seq",
        }:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_manifest_member_unverified"
            )
        execution_id = _required_text(
            raw_member.get("execution_id"), field_name="manifest execution_id"
        )
        if previous_execution_id is not None and execution_id <= previous_execution_id:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_manifest_order_unverified"
            )
        previous_execution_id = execution_id
        try:
            journal_tail_seq = int(raw_member.get("inventory_journal_tail_seq"))
        except (TypeError, ValueError) as exc:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_manifest_cut_unverified",
                {"execution_id": execution_id},
            ) from exc
        if journal_tail_seq < 0:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_manifest_cut_unverified",
                {"execution_id": execution_id},
            )
        members.append(
            ManagedRestartManifestMemberCut(
                execution_id=execution_id,
                lease_owner=_required_text(
                    raw_member.get("lease_owner"), field_name="manifest lease_owner"
                ),
                process_generation=_required_text(
                    raw_member.get("process_generation"),
                    field_name="manifest process_generation",
                ),
                journal_tail_seq=journal_tail_seq,
            )
        )
    manifest = ManagedRestartCoordinatorManifest(
        operation_id=_required_text(payload.get("operation_id"), field_name="operation_id"),
        request_id=_required_text(payload.get("request_id"), field_name="request_id"),
        admission_generation=_positive_generation(payload.get("admission_generation")),
        caller_execution_id=(
            str(payload.get("caller_execution_id"))
            if payload.get("caller_execution_id") is not None
            else None
        ),
        members=tuple(members),
        manifest_digest=_required_text(
            getattr(operation, "manifest_digest", None), field_name="manifest_digest"
        ),
        request_digest=(
            _required_text(
                getattr(operation, "request_digest", None),
                field_name="request_digest",
            )
            if getattr(operation, "request_digest", None) is not None
            else _required_text(
                digest(
                    {
                        **dict(payload),
                        "manifest_digest": getattr(operation, "manifest_digest", None),
                    }
                ),
                field_name="request_digest",
            )
            if allow_request_digest_absent
            else _required_text(None, field_name="request_digest")
        ),
    )
    if dict(payload) != manifest.body():
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_body_unverified"
        )
    verify_coordinator_manifest(manifest, digest=digest)
    return manifest


def _journal_ref(row: Any) -> dict[str, Any]:
    try:
        seq = int(getattr(row, "seq", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_journal_ref_invalid"
        ) from exc
    if seq < 1:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_journal_ref_invalid"
        )
    return {
        "journal_id": _required_text(
            getattr(row, "journal_id", None), field_name="journal_id"
        ),
        "journal_seq": seq,
        "idempotency_key": _required_text(
            getattr(row, "idempotency_key", None), field_name="idempotency_key"
        ),
    }


def _row_data(row: Any, *, evidence_name: str) -> Mapping[str, Any]:
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, Mapping):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_evidence_payload_unverified",
            {"evidence": evidence_name},
        )
    return data


def _exact_identity_payload(
    manifest: ManagedRestartCoordinatorManifest,
    member: ManagedRestartManifestMemberCut,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "operation_id": manifest.operation_id,
        "request_id": manifest.request_id,
        "admission_generation": manifest.admission_generation,
        "target_lease": {
            "execution_id": member.execution_id,
            "lease_owner": member.lease_owner,
            "process_generation": member.process_generation,
        },
        "manifest_digest": manifest.manifest_digest,
        "fleet_request_digest": manifest.request_digest,
    }


def _verify_bound_member_data(
    data: Mapping[str, Any],
    *,
    manifest: ManagedRestartCoordinatorManifest,
    member: ManagedRestartManifestMemberCut,
    evidence_name: str,
    require_manifest_digest: bool = True,
) -> None:
    expected = _exact_identity_payload(manifest, member)
    fields = [
        "schema_version",
        "operation_id",
        "request_id",
        "admission_generation",
        "target_lease",
        "fleet_request_digest",
    ]
    if require_manifest_digest:
        fields.insert(5, "manifest_digest")
    for field_name in fields:
        observed = data.get(field_name)
        if field_name == "fleet_request_digest" and observed is None:
            observed = data.get("request_digest")
        if observed != expected[field_name]:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_member_binding_unverified",
                {"execution_id": member.execution_id, "evidence": evidence_name, "field": field_name},
            )
    if data.get("request_digest") not in (None, manifest.request_digest):
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_member_binding_unverified",
            {"execution_id": member.execution_id, "evidence": evidence_name, "field": "request_digest"},
        )


def _build_fresh_census(
    *,
    manifest: ManagedRestartCoordinatorManifest,
    states: Sequence[Any],
    digest: Callable[[Mapping[str, Any]], str],
) -> tuple[dict[str, Any], str]:
    observed: list[dict[str, str]] = []
    seen: set[str] = set()
    caller = manifest.caller_execution_id
    for state in states:
        execution_id = _required_text(
            getattr(state, "execution_id", None), field_name="fresh census execution_id"
        )
        if caller is not None and execution_id == caller:
            continue
        if execution_id in seen:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_fresh_census_identity_ambiguous",
                {"execution_id": execution_id},
            )
        seen.add(execution_id)
        if _status_text(getattr(state, "status", None)) != "running":
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_fresh_census_status_unverified",
                {"execution_id": execution_id},
            )
        if getattr(state, "recovery_disposition", None) is not None:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_fresh_census_recovery_unverified",
                {"execution_id": execution_id},
            )
        observed.append(
            {
                "execution_id": execution_id,
                "lease_owner": str(getattr(state, "lease_owner", None) or "").strip(),
                "process_generation": str(
                    getattr(state, "process_generation", None) or ""
                ).strip(),
            }
        )
    observed.sort(key=lambda item: item["execution_id"])
    if observed:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_fresh_census_running_execution_present",
            {"running_execution_ids": [item["execution_id"] for item in observed]},
        )
    census = {
        "schema_version": 1,
        "complete": True,
        "caller_execution_id": caller,
        "manifest_execution_ids": [member.execution_id for member in manifest.members],
        "running_recovery_null_members": observed,
        "running_count": 0,
        "inventory_drift": False,
    }
    return census, _required_text(digest(census), field_name="fresh_census_digest")


def _precommit_status_detail(
    *,
    manifest: ManagedRestartCoordinatorManifest,
    members: Sequence[Mapping[str, Any]],
    fresh_census: Mapping[str, Any],
    fresh_census_digest: str,
    digest: Callable[[Mapping[str, Any]], str],
) -> tuple[dict[str, Any], Mapping[str, Any], str]:
    permit = {
        "schema_version": 1,
        "kind": "managed_restart_precommit_permit",
        "operation_id": manifest.operation_id,
        "request_id": manifest.request_id,
        "admission_generation": manifest.admission_generation,
        "manifest_digest": manifest.manifest_digest,
        "request_digest": manifest.request_digest,
        "member_count": len(members),
        "members": [clone_json_value(dict(member)) for member in members],
        "fresh_census": clone_json_value(dict(fresh_census)),
        "fresh_census_digest": fresh_census_digest,
    }
    permit_digest = _required_text(digest(permit), field_name="precommit_permit_digest")
    status_detail = {
        "schema_version": 1,
        "phase": "precommit_verified",
        "dispatch_enabled": False,
        "manifest": manifest.body(),
        "manifest_digest": manifest.manifest_digest,
        "request_digest": manifest.request_digest,
        "precommit_permit": permit,
        "precommit_permit_digest": permit_digest,
    }
    return status_detail, MappingProxyType(permit), permit_digest


async def _invoke_compatible(callable_obj: Callable[..., Any], **kwargs: Any) -> Any:
    """Call an injected capability while tolerating additive schema arguments."""

    signature = inspect.signature(callable_obj)
    accepts_var_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    compatible = kwargs if accepts_var_kwargs else {
        key: value for key, value in kwargs.items() if key in signature.parameters
    }
    value = callable_obj(**compatible)
    return await value if inspect.isawaitable(value) else value


def _find_capability(owner: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        candidate = getattr(owner, name, None)
        if callable(candidate):
            return candidate
    raise ManagedRestartCoordinatorVerificationRequired(
        "managed_restart_capability_missing",
        {"candidates": list(names)},
    )


def _manifest_status_detail(
    manifest: ManagedRestartCoordinatorManifest,
    *,
    phase: str,
) -> dict[str, Any]:
    detail = {
        "schema_version": 1,
        "phase": phase,
        "dispatch_enabled": False,
        "manifest": manifest.body(),
        "manifest_digest": manifest.manifest_digest,
    }
    if phase != "requesting":
        detail["request_digest"] = manifest.request_digest
    return detail


def _assert_operation(
    operation: Any,
    *,
    manifest: ManagedRestartCoordinatorManifest | None,
    request_fingerprint: str,
    expected_status: str,
) -> None:
    generation = _positive_generation(getattr(operation, "admission_generation", None))
    if _status_text(getattr(operation, "status", None)) != expected_status:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_status_unverified",
            {
                "expected_status": expected_status,
                "observed_status": _status_text(getattr(operation, "status", None)),
            },
        )
    if str(getattr(operation, "request_fingerprint", "") or "") != request_fingerprint:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_fingerprint_unverified"
        )
    if manifest is None:
        return
    if generation != manifest.admission_generation:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_generation_unverified"
        )
    if str(getattr(operation, "operation_id", "") or "") != manifest.operation_id:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_identity_unverified"
        )
    if str(getattr(operation, "request_id", "") or "") != manifest.request_id:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_request_identity_unverified"
        )

    observed_caller = getattr(operation, "caller_execution_id", None)
    normalized_caller = str(observed_caller) if observed_caller is not None else None
    if normalized_caller != manifest.caller_execution_id:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_caller_unverified"
        )
    if str(getattr(operation, "manifest_digest", "") or "") != manifest.manifest_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_digest_unverified"
        )
    observed_request_digest = str(getattr(operation, "request_digest", "") or "")
    if expected_status == "requesting":
        if observed_request_digest:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_request_digest_premature"
            )
    elif observed_request_digest != manifest.request_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_request_digest_unverified"
        )

    if hasattr(operation, "manifest_payload"):
        payload = getattr(operation, "manifest_payload", None)
        if not isinstance(payload, Mapping) or dict(payload) != manifest.body():
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_manifest_payload_unverified"
            )
    detail = getattr(operation, "status_detail", None)
    if not isinstance(detail, Mapping) or detail.get("manifest") != manifest.body():
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_body_unverified"
        )

    if detail.get("phase") != expected_status:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_phase_unverified"
        )
    if detail.get("manifest_digest") != manifest.manifest_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_manifest_detail_unverified"
        )
    detail_request_digest = str(detail.get("request_digest") or "")
    if expected_status == "requesting":
        if detail_request_digest:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_operation_request_detail_premature"
            )
    elif detail_request_digest != manifest.request_digest:
        raise ManagedRestartCoordinatorVerificationRequired(
            "managed_restart_operation_request_detail_unverified"
        )


def _binding_subset_matches(expected: Any, observed: Any) -> bool:
    if isinstance(expected, Mapping):
        return isinstance(observed, Mapping) and all(
            key in observed and _binding_subset_matches(value, observed[key])
            for key, value in expected.items()
        )
    if isinstance(expected, (list, tuple)):
        return isinstance(observed, (list, tuple)) and len(expected) == len(observed) and all(
            _binding_subset_matches(left, right) for left, right in zip(expected, observed)
        )
    return expected == observed


async def verify_committed_managed_restart_request(
    *,
    committed: ManagedRestartCommittedRequest,
    manifest: ManagedRestartCoordinatorManifest,
    unit_of_work: Any,
) -> bool:
    """Freshly re-read one exact request row and prove it is after the manifest cut."""

    from kait_os_main.crud.execution import crud_execution_event_journal
    from kait_os_main.services.execution.managed_restart_transition_barrier import (
        MANAGED_RESTART_REQUEST_EVENT_TYPE,
    )

    request = committed.request
    spec = getattr(request, "spec", None)
    binding = getattr(request, "binding", None)
    if spec is None or not isinstance(binding, Mapping):
        return False
    execution_id = committed.member.execution_id
    idempotency_key = str(getattr(spec, "idempotency_key", "") or "").strip()
    if not idempotency_key:
        return False
    async with unit_of_work.open("execution.managed_restart_request.coordinator_verify") as db:
        row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db,
            execution_id=execution_id,
            idempotency_key=idempotency_key,
        )
    if row is None:
        return False
    if str(getattr(row, "execution_id", "") or "") != execution_id:
        return False
    if str(getattr(row, "event_type", "") or "") != MANAGED_RESTART_REQUEST_EVENT_TYPE:
        return False
    if str(getattr(row, "idempotency_key", "") or "") != idempotency_key:
        return False
    try:
        if int(getattr(row, "seq", 0) or 0) <= committed.member.journal_tail_seq:
            return False
    except (TypeError, ValueError):
        return False
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not _binding_subset_matches(binding, data):
        return False
    target = data.get("target_lease") if isinstance(data, Mapping) else None
    if not isinstance(target, Mapping) or {
        "execution_id": str(target.get("execution_id") or ""),
        "lease_owner": str(target.get("lease_owner") or ""),
        "process_generation": str(target.get("process_generation") or ""),
    } != {
        "execution_id": committed.member.execution_id,
        "lease_owner": committed.member.lease_owner,
        "process_generation": committed.member.process_generation,
    }:
        return False
    return bool(
        str(data.get("operation_id") or "") == manifest.operation_id
        and str(data.get("request_id") or "") == manifest.request_id
        and int(data.get("admission_generation") or 0) == manifest.admission_generation
        and str(data.get("manifest_digest") or "") == manifest.manifest_digest
        and str(data.get("fleet_request_digest") or data.get("request_digest") or "")
        == manifest.request_digest
    )


class ManagedRestartCoordinator:
    """Production coordinator for durable managed-restart request precommit only."""

    def __init__(
        self,
        *,
        operation_service: Any | None = None,
        acquire_admission_lock: Callable[..., Awaitable[Any]] | None = None,
        inventory_loader: Callable[..., Awaitable[Sequence[Any]]] = load_managed_restart_inventory,
        journal_cut_loader: Callable[..., Awaitable[Mapping[str, int]]] = load_managed_restart_journal_cuts,
        request_builder: Callable[..., Any] | None = None,
        request_committer: Callable[..., Awaitable[Any]] | None = None,
        request_uow_factory: Callable[[], Any] | None = None,
        request_verifier: Callable[..., Awaitable[bool]] = verify_committed_managed_restart_request,
        evidence_loader: Callable[..., Awaitable[tuple[Any | None, Any | None, Any | None, Any | None]]] = load_managed_restart_member_evidence,
        wake_hint_publisher: Callable[..., Awaitable[Any]] | None = None,
        request_fingerprint_builder: Callable[[Mapping[str, Any]], str] | None = None,
        digest_builder: Callable[[Mapping[str, Any]], str] | None = None,
    ):
        if operation_service is None:
            from kait_os_main.services.execution.managed_restart_operation_service import (
                ManagedRestartOperationService,
            )

            operation_service = ManagedRestartOperationService()
        if acquire_admission_lock is None:
            from kait_os_main.services.execution.restart_admission import (
                acquire_restart_state_admission_lock,
            )

            acquire_admission_lock = acquire_restart_state_admission_lock
        if request_builder is None or request_committer is None or digest_builder is None:
            from kait_os_main.services.execution import managed_restart_transition_barrier as barrier

            request_builder = request_builder or barrier.build_managed_restart_request
            request_committer = request_committer or barrier.commit_managed_restart_request
            digest_builder = digest_builder or barrier.canonical_managed_restart_digest
        if request_uow_factory is None:
            from kait_os_main.services.execution.orchestration_uow import (
                SQLAlchemyOrchestrationUnitOfWork,
            )

            request_uow_factory = SQLAlchemyOrchestrationUnitOfWork
        if request_fingerprint_builder is None:
            from kait_os_main.services.execution.managed_restart_operation_service import (
                canonical_restart_request_fingerprint,
            )

            request_fingerprint_builder = canonical_restart_request_fingerprint

        self._operation_service = operation_service
        self._acquire_admission_lock = acquire_admission_lock
        self._inventory_loader = inventory_loader
        self._journal_cut_loader = journal_cut_loader
        self._request_builder = request_builder
        self._request_committer = request_committer
        self._request_uow_factory = request_uow_factory
        self._request_verifier = request_verifier
        self._evidence_loader = evidence_loader
        self._wake_hint_publisher = wake_hint_publisher
        self._request_fingerprint_builder = request_fingerprint_builder
        self._digest_builder = digest_builder

    async def _transition(
        self,
        *,
        operation: Any,
        request_fingerprint: str,
        expected_status: str,
        target_status: str,
        manifest: ManagedRestartCoordinatorManifest,
    ) -> Any:
        transition = _find_capability(self._operation_service, "transition")
        transition_fields: dict[str, Any] = {
            "operation_id": getattr(operation, "operation_id", None),
            "admission_generation": manifest.admission_generation,
            "request_fingerprint": request_fingerprint,
            "expected_status": expected_status,
            "target_status": target_status,
            "status_detail": _manifest_status_detail(manifest, phase=target_status),
        }
        if target_status == "requesting":
            transition_fields.update(
                manifest_payload=manifest.body(),
                manifest_digest=manifest.manifest_digest,
                manifest_body=manifest.body(),
                manifest=manifest.body(),
            )
        elif target_status == "awaiting_acks":
            transition_fields["request_digest"] = manifest.request_digest
        else:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_coordinator_phase_unsupported",
                {"target_status": target_status},
            )
        return _operation_snapshot(
            await _invoke_compatible(transition, **transition_fields)
        )

    async def _fresh_operation(self, operation_id: Any) -> Any:
        get_operation = _find_capability(self._operation_service, "get_operation", "load_operation")
        return _operation_snapshot(await _invoke_compatible(get_operation, operation_id=operation_id))

    async def prepare_pre_dispatch(
        self,
        *,
        request_id: UUID | str,
        idempotency_key: str,
        request_payload: Mapping[str, Any],
        caller_execution_id: UUID | str | None = None,
        operation_id: UUID | str | None = None,
        admission_lock: Any | None = None,
    ) -> ManagedRestartPreDispatchResult:
        """Fence admission, commit exact member requests, and stop at awaiting ACKs."""

        if not isinstance(request_payload, Mapping):
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_request_payload_invalid"
            )
        normalized_caller = _normalize_optional_uuid(
            caller_execution_id,
            field_name="caller_execution_id",
        )
        request_fingerprint = _required_text(
            self._request_fingerprint_builder(dict(request_payload)),
            field_name="request_fingerprint",
        )
        lock = admission_lock or await _invoke_compatible(self._acquire_admission_lock)
        if getattr(lock, "db", None) is None or not callable(getattr(lock, "release", None)):
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_admission_lock_invalid"
            )

        result: ManagedRestartPreDispatchResult | None = None
        try:
            create = _find_capability(
                self._operation_service,
                "create_or_replay_fence",
                "create_or_replay",
            )
            created = await _invoke_compatible(
                create,
                request_id=request_id,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                caller_execution_id=normalized_caller,
                operation_id=operation_id,
                status_detail={
                    "schema_version": 1,
                    "phase": "fenced",
                    "dispatch_enabled": False,
                },
            )
            operation = _operation_snapshot(created)
            if getattr(created, "idempotency_replayed", False) is True:
                fresh_replay = await self._fresh_operation(
                    getattr(operation, "operation_id", None)
                )
                (
                    replay_manifest,
                    replay_phase,
                    replay_terminal,
                    replay_dispatch_outcome,
                ) = _validate_authoritative_replay(
                    created=created,
                    fresh=fresh_replay,
                    request_id=request_id,
                    operation_id=operation_id,
                    caller_execution_id=normalized_caller,
                    idempotency_key=idempotency_key,
                    request_fingerprint=request_fingerprint,
                    digest=self._digest_builder,
                )
                result = ManagedRestartPreDispatchResult(
                    operation=fresh_replay,
                    manifest=replay_manifest,
                    committed_requests=(),
                    advisory_lock_released=False,
                    dispatch_enabled=False,
                    idempotency_replayed=True,
                    authoritative_phase=replay_phase,
                    lifecycle_terminal=replay_terminal,
                    dispatch_outcome=replay_dispatch_outcome,
                )
            else:
                _assert_operation(
                    operation,
                    manifest=None,
                    request_fingerprint=request_fingerprint,
                    expected_status="fenced",
                )
                generation = _positive_generation(
                    getattr(operation, "admission_generation", None)
                )

            if result is None:
                states = tuple(
                    await _invoke_compatible(
                        self._inventory_loader,
                        db=lock.db,
                        caller_execution_id=normalized_caller,
                    )
                )
                execution_ids = tuple(
                    _required_text(
                        getattr(state, "execution_id", None),
                        field_name="execution_id",
                    )
                    for state in states
                    if normalized_caller is None
                    or str(getattr(state, "execution_id", "") or "")
                    != str(normalized_caller)
                )
                cuts = dict(
                    await _invoke_compatible(
                        self._journal_cut_loader,
                        db=lock.db,
                        execution_ids=execution_ids,
                    )
                )
                manifest = build_coordinator_manifest(
                    states=states,
                    journal_cuts=cuts,
                    operation_id=str(getattr(operation, "operation_id", "") or ""),
                    request_id=str(getattr(operation, "request_id", "") or ""),
                    admission_generation=generation,
                    caller_execution_id=normalized_caller,
                    digest=self._digest_builder,
                )
                verify_coordinator_manifest(manifest, digest=self._digest_builder)

                requesting = await self._transition(
                    operation=operation,
                    request_fingerprint=request_fingerprint,
                    expected_status="fenced",
                    target_status="requesting",
                    manifest=manifest,
                )
                _assert_operation(
                    requesting,
                    manifest=manifest,
                    request_fingerprint=request_fingerprint,
                    expected_status="requesting",
                )

                committed: list[ManagedRestartCommittedRequest] = []
                for member in manifest.members:
                    verify_coordinator_manifest(manifest, digest=self._digest_builder)
                    request = await _invoke_compatible(
                        self._request_builder,
                        operation_id=manifest.operation_id,
                        request_id=manifest.request_id,
                        admission_generation=manifest.admission_generation,
                        target=member,
                        manifest_digest=manifest.manifest_digest,
                        request_digest=manifest.request_digest,
                        fleet_request_digest=manifest.request_digest,
                        journal_cut_seq=member.journal_tail_seq,
                    )
                    request_uow = self._request_uow_factory()
                    receipt = await _invoke_compatible(
                        self._request_committer,
                        request=request,
                        unit_of_work=request_uow,
                    )
                    wake_hint_published = False
                    if self._wake_hint_publisher is not None:
                        try:
                            await _invoke_compatible(
                                self._wake_hint_publisher,
                                request=request,
                                receipt=receipt,
                                member=member,
                            )
                            wake_hint_published = True
                        except Exception:
                            wake_hint_published = False
                    committed.append(
                        ManagedRestartCommittedRequest(
                            member=member,
                            request=request,
                            receipt=receipt,
                            wake_hint_published=wake_hint_published,
                        )
                    )

                fresh_requesting = await self._fresh_operation(
                    getattr(requesting, "operation_id", None)
                )
                _assert_operation(
                    fresh_requesting,
                    manifest=manifest,
                    request_fingerprint=request_fingerprint,
                    expected_status="requesting",
                )
                for item in committed:
                    verification_uow = self._request_uow_factory()
                    accepted = await _invoke_compatible(
                        self._request_verifier,
                        committed=item,
                        manifest=manifest,
                        unit_of_work=verification_uow,
                    )
                    if accepted is not True:
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_request_fresh_verification_failed",
                            {"execution_id": item.member.execution_id},
                        )

                awaiting = await self._transition(
                    operation=fresh_requesting,
                    request_fingerprint=request_fingerprint,
                    expected_status="requesting",
                    target_status="awaiting_acks",
                    manifest=manifest,
                )
                fresh_awaiting = await self._fresh_operation(
                    getattr(awaiting, "operation_id", None)
                )
                _assert_operation(
                    fresh_awaiting,
                    manifest=manifest,
                    request_fingerprint=request_fingerprint,
                    expected_status="awaiting_acks",
                )
                result = ManagedRestartPreDispatchResult(
                    operation=fresh_awaiting,
                    manifest=manifest,
                    committed_requests=tuple(committed),
                    advisory_lock_released=False,
                    dispatch_enabled=False,
                    idempotency_replayed=False,
                    authoritative_phase="awaiting_acks",
                    lifecycle_terminal=False,
                    dispatch_outcome="not_started",
                )
        finally:
            released = await lock.release()

        if result is None:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_pre_dispatch_result_missing"
            )
        if released is not True:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_advisory_lock_release_unverified",
                {
                    "operation_id": str(
                        getattr(result.operation, "operation_id", "") or ""
                    ),
                    "durable_fence_retained": True,
                },
            )
        return ManagedRestartPreDispatchResult(
            operation=result.operation,
            manifest=result.manifest,
            committed_requests=result.committed_requests,
            advisory_lock_released=True,
            dispatch_enabled=False,
            idempotency_replayed=result.idempotency_replayed,
            authoritative_phase=result.authoritative_phase,
            lifecycle_terminal=result.lifecycle_terminal,
            dispatch_outcome=result.dispatch_outcome,
        )

    async def verify_precommit(
        self,
        *,
        operation_id: UUID | str,
        admission_lock: Any | None = None,
    ) -> ManagedRestartPrecommitResult:
        """Prove the exact ACK/checkpoint/capsule aggregate and persist its permit."""

        from kait_os_main.services.execution.managed_restart_transition_barrier import (
            MANAGED_RESTART_ACK_EVENT_TYPE,
            MANAGED_RESTART_REQUEST_EVENT_TYPE,
            ManagedRestartTransitionError,
            reconstruct_runtime_resume_capsule_from_managed_restart_rows,
        )
        from kait_os_main.services.execution.runtime_continuity import (
            runtime_continuity_checkpoint_from_committed_row,
            runtime_resume_capsule_digest,
        )
        from kait_os_main.services.execution.terminal_transition_barrier import (
            execution_terminal_receipt_from_state,
            reconstruct_terminalized_lease_from_execution_terminal_receipt,
            validate_execution_terminal_receipt,
        )

        normalized_operation_id = _required_text(operation_id, field_name="operation_id")
        lock = admission_lock or await _invoke_compatible(self._acquire_admission_lock)
        if getattr(lock, "db", None) is None or not callable(getattr(lock, "release", None)):
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_admission_lock_invalid"
            )
        result: ManagedRestartPrecommitResult | None = None
        try:
            operation = await self._fresh_operation(normalized_operation_id)
            if str(getattr(operation, "operation_id", "") or "") != normalized_operation_id:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_operation_identity_unverified"
                )
            manifest = _manifest_from_operation(operation, digest=self._digest_builder)
            _assert_operation(
                operation,
                manifest=manifest,
                request_fingerprint=_required_text(
                    getattr(operation, "request_fingerprint", None),
                    field_name="request_fingerprint",
                ),
                expected_status=_status_text(getattr(operation, "status", None)),
            )
            if getattr(operation, "active_slot", None) != 1:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_active_slot_unverified"
                )
            operation_status = _status_text(getattr(operation, "status", None))
            if operation_status == "precommit_verified":
                detail = getattr(operation, "status_detail", None)
                permit = detail.get("precommit_permit") if isinstance(detail, Mapping) else None
                permit_digest = (
                    str(detail.get("precommit_permit_digest") or "").strip()
                    if isinstance(detail, Mapping)
                    else ""
                )
                if (
                    not isinstance(permit, Mapping)
                    or not permit_digest
                    or self._digest_builder(dict(permit)) != permit_digest
                ):
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_precommit_replay_unverified"
                    )
            elif operation_status != "awaiting_acks":
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_operation_status_unverified",
                    {"expected_status": "awaiting_acks", "observed_status": operation_status},
                )

            member_permits: list[dict[str, Any]] = []
            for member in manifest.members:
                request_row, checkpoint_row, ack_row, state = await _invoke_compatible(
                    self._evidence_loader,
                    db=lock.db,
                    operation_id=manifest.operation_id,
                    request_id=manifest.request_id,
                    execution_id=member.execution_id,
                )
                missing = [
                    name
                    for name, value in (
                        ("request", request_row),
                        ("checkpoint", checkpoint_row),
                        ("ack", ack_row),
                        ("execution_state", state),
                    )
                    if value is None
                ]
                if missing:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_member_evidence_missing",
                        {"execution_id": member.execution_id, "missing": missing},
                    )
                if str(getattr(request_row, "execution_id", "") or "") != member.execution_id:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_request_owner_unverified",
                        {"execution_id": member.execution_id},
                    )
                if str(getattr(request_row, "event_type", "") or "") != MANAGED_RESTART_REQUEST_EVENT_TYPE:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_request_kind_unverified",
                        {"execution_id": member.execution_id},
                    )
                expected_request_key = (
                    f"managed-restart-request:{manifest.operation_id}:"
                    f"{manifest.request_id}:{member.execution_id}"
                )
                if str(getattr(request_row, "idempotency_key", "") or "") != expected_request_key:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_request_identity_unverified",
                        {"execution_id": member.execution_id},
                    )
                request_data = _row_data(request_row, evidence_name="request")
                _verify_bound_member_data(
                    request_data,
                    manifest=manifest,
                    member=member,
                    evidence_name="request",
                )
                expected_member_request_digest = self._digest_builder(
                    _exact_identity_payload(manifest, member)
                )
                if request_data.get("member_request_digest") != expected_member_request_digest:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_member_request_digest_unverified",
                        {"execution_id": member.execution_id},
                    )
                request_ref = _journal_ref(request_row)
                if request_ref["journal_seq"] <= member.journal_tail_seq:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_request_cut_unverified",
                        {"execution_id": member.execution_id},
                    )

                expected_ack_key = (
                    f"managed-restart-ack:{manifest.operation_id}:"
                    f"{manifest.request_id}:{member.execution_id}"
                )
                if (
                    str(getattr(ack_row, "execution_id", "") or "") != member.execution_id
                    or str(getattr(ack_row, "event_type", "") or "") != MANAGED_RESTART_ACK_EVENT_TYPE
                    or str(getattr(ack_row, "idempotency_key", "") or "") != expected_ack_key
                ):
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_ack_identity_unverified",
                        {"execution_id": member.execution_id},
                    )
                ack_data = _row_data(ack_row, evidence_name="ack")
                _verify_bound_member_data(
                    ack_data,
                    manifest=manifest,
                    member=member,
                    evidence_name="ack",
                    require_manifest_digest=False,
                )

                # Canonical ACKs bind through the exact request/checkpoint/capsule
                # chain and intentionally do not duplicate manifest_digest.
                if ack_data.get("member_request_digest") != expected_member_request_digest:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_ack_member_digest_unverified",
                        {"execution_id": member.execution_id},
                    )
                checkpoint_ref = _journal_ref(checkpoint_row)
                if ack_data.get("request_ref") != request_ref or ack_data.get("checkpoint_ref") != checkpoint_ref:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_ack_reference_unverified",
                        {"execution_id": member.execution_id},
                    )
                ack_ref = _journal_ref(ack_row)
                if not request_ref["journal_seq"] < checkpoint_ref["journal_seq"] < ack_ref["journal_seq"]:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_member_causal_order_unverified",
                        {"execution_id": member.execution_id},
                    )
                if ack_data.get("causal_order") != {
                    "request_seq": request_ref["journal_seq"],
                    "checkpoint_seq": checkpoint_ref["journal_seq"],
                    "ack_seq_must_be_greater_than": checkpoint_ref["journal_seq"],
                }:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_ack_causal_fields_unverified",
                        {"execution_id": member.execution_id},
                    )
                try:
                    capsule = reconstruct_runtime_resume_capsule_from_managed_restart_rows(
                        request_row=request_row,
                        checkpoint_row=checkpoint_row,
                        ack_row=ack_row,
                    )
                    checkpoint = runtime_continuity_checkpoint_from_committed_row(
                        checkpoint_row
                    )
                except (ManagedRestartTransitionError, ValueError) as exc:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_capsule_reconstruction_unverified",
                        {"execution_id": member.execution_id, "error": str(exc)},
                    ) from exc
                checkpoint_digest = self._digest_builder(checkpoint)
                capsule_digest = runtime_resume_capsule_digest(capsule)
                if (
                    ack_data.get("checkpoint_digest") != checkpoint_digest
                    or ack_data.get("capsule_digest") != capsule_digest
                ):
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_preservation_digest_unverified",
                        {"execution_id": member.execution_id},
                    )

                terminal_receipt = execution_terminal_receipt_from_state(state)
                terminalized_lease = (
                    reconstruct_terminalized_lease_from_execution_terminal_receipt(
                        terminal_receipt,
                        expected_execution_id=member.execution_id,
                        expected_lease_owner=member.lease_owner,
                        expected_process_generation=member.process_generation,
                    )
                )
                if terminal_receipt is None or terminalized_lease != {
                    "execution_id": member.execution_id,
                    "lease_owner": member.lease_owner,
                    "process_generation": member.process_generation,
                }:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_historical_terminal_lease_unverified",
                        {"execution_id": member.execution_id},
                    )

                if terminal_receipt.committed_seq <= ack_ref["journal_seq"]:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_terminal_after_ack_unverified",
                        {"execution_id": member.execution_id},
                    )
                validation_uow = self._request_uow_factory()
                terminal_validation = await validate_execution_terminal_receipt(
                    terminal_receipt,
                    unit_of_work=validation_uow,
                    expected_status=_status_text(getattr(state, "status", None)),
                    expected_terminalized_lease=terminalized_lease,
                )
                if not terminal_validation.accepted or terminal_validation.receipt != terminal_receipt:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_historical_terminal_receipt_unverified",
                        {"execution_id": member.execution_id},
                    )

                member_permits.append(
                    {
                        "execution_id": member.execution_id,
                        "target_lease": terminalized_lease,
                        "member_request_digest": expected_member_request_digest,
                        "request_ref": request_ref,
                        "checkpoint_ref": checkpoint_ref,
                        "ack_ref": ack_ref,
                        "checkpoint_digest": checkpoint_digest,
                        "capsule_digest": capsule_digest,
                        "terminal_receipt": {
                            "transition_id": terminal_receipt.transition_id,
                            "idempotency_key": terminal_receipt.idempotency_key,
                            "journal_event_id": terminal_receipt.journal_event_id,
                            "committed_seq": terminal_receipt.committed_seq,
                            "participant_digest": terminal_receipt.participant_digest,
                            "transition_payload_digest": terminal_receipt.transition_payload_digest,
                        },
                    }
                )

            fresh_states = tuple(
                await _invoke_compatible(
                    self._inventory_loader,
                    db=lock.db,
                    caller_execution_id=manifest.caller_execution_id,
                )
            )
            fresh_census, fresh_census_digest = _build_fresh_census(
                manifest=manifest,
                states=fresh_states,
                digest=self._digest_builder,
            )
            status_detail, permit, permit_digest = _precommit_status_detail(
                manifest=manifest,
                members=member_permits,
                fresh_census=fresh_census,
                fresh_census_digest=fresh_census_digest,
                digest=self._digest_builder,
            )
            if operation_status == "precommit_verified":
                detail = getattr(operation, "status_detail", None)
                if not isinstance(detail, Mapping) or dict(detail) != status_detail:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_precommit_replay_mismatch"
                    )
                result = ManagedRestartPrecommitResult(
                    operation=operation,
                    permit=permit,
                    permit_digest=permit_digest,
                    replayed=True,
                    advisory_lock_released=False,
                    dispatch_enabled=False,
                )
            else:
                transition = _find_capability(self._operation_service, "transition")
                transitioned = _operation_snapshot(
                    await _invoke_compatible(
                        transition,
                        operation_id=manifest.operation_id,
                        admission_generation=manifest.admission_generation,
                        request_fingerprint=getattr(operation, "request_fingerprint", None),
                        expected_status="awaiting_acks",
                        target_status="precommit_verified",
                        status_detail=status_detail,
                    )
                )
                fresh = await self._fresh_operation(getattr(transitioned, "operation_id", None))
                _assert_operation(
                    fresh,
                    manifest=manifest,
                    request_fingerprint=_required_text(
                        getattr(operation, "request_fingerprint", None),
                        field_name="request_fingerprint",
                    ),
                    expected_status="precommit_verified",
                )
                if getattr(fresh, "active_slot", None) != 1 or getattr(fresh, "status_detail", None) != status_detail:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_precommit_transition_unverified"
                    )
                result = ManagedRestartPrecommitResult(
                    operation=fresh,
                    permit=permit,
                    permit_digest=permit_digest,
                    replayed=False,
                    advisory_lock_released=False,
                    dispatch_enabled=False,
                )
        finally:
            released = await lock.release()

        if result is None:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_precommit_result_missing"
            )
        if released is not True:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_advisory_lock_release_unverified",
                {"operation_id": normalized_operation_id, "durable_fence_retained": True},
            )
        return ManagedRestartPrecommitResult(
            operation=result.operation,
            permit=result.permit,
            permit_digest=result.permit_digest,
            replayed=result.replayed,
            advisory_lock_released=True,
            dispatch_enabled=False,
        )


    async def prove_pre_dispatch_abort(
        self,
        *,
        operation_id: UUID | str,
        admission_lock: Any | None = None,
    ) -> dict[str, Any]:
        """Prove a verification-required operation never reached supervisor dispatch."""
        from kait_os_main.crud.execution import crud_execution_event_journal
        from kait_os_main.services.execution.managed_restart_transition_barrier import (
            MANAGED_RESTART_ACK_EVENT_TYPE,
            MANAGED_RESTART_REQUEST_EVENT_TYPE,
            managed_restart_request_from_committed_row,
            recover_managed_restart_preservation_receipt,
        )
        from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
        from kait_os_main.services.execution.runtime_continuity import (
            RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
        )
        from kait_os_main.services.execution.terminal_transition_barrier import (
            EXECUTION_TERMINAL_RECEIPT_METADATA_KEY,
            execution_terminal_receipt_from_state,
            reconstruct_terminalized_lease_from_execution_terminal_receipt,
            validate_execution_terminal_receipt,
        )

        normalized_operation_id = _required_text(
            operation_id,
            field_name="operation_id",
        )
        lock = admission_lock or await _invoke_compatible(self._acquire_admission_lock)
        if getattr(lock, "db", None) is None or not callable(
            getattr(lock, "release", None)
        ):
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_admission_lock_invalid"
            )
        proof: dict[str, Any] | None = None
        try:
            operation = await self._fresh_operation(normalized_operation_id)
            if _status_text(getattr(operation, "status", None)) != "verification_required":
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_status_unverified"
                )
            if getattr(operation, "active_slot", None) != 1:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_active_slot_unverified"
                )
            if any(
                getattr(operation, field, None) is not None
                for field in (
                    "dispatch_id",
                    "dispatch_binding",
                    "dispatch_binding_digest",
                )
            ):
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_dispatch_present"
                )
            detail = getattr(operation, "status_detail", None)
            if (
                not isinstance(detail, Mapping)
                or detail.get("reason") != "managed_restart_precommit_timeout"
            ):
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_reason_unverified"
                )

            manifest = _manifest_from_operation(operation, digest=self._digest_builder)
            last_observation = detail.get("last_observation")
            nested_detail = (
                last_observation.get("detail")
                if isinstance(last_observation, Mapping)
                and isinstance(last_observation.get("detail"), Mapping)
                else None
            )
            direct_detail = last_observation if isinstance(last_observation, Mapping) else None
            evidence_details = [
                candidate
                for candidate in (nested_detail, direct_detail)
                if isinstance(candidate, Mapping)
                and (
                    str(candidate.get("execution_id") or "").strip()
                    or candidate.get("missing") is not None
                )
            ]
            blocker_projections = {
                (
                    str(candidate.get("execution_id") or "").strip(),
                    tuple(sorted(str(item) for item in (candidate.get("missing") or []))),
                )
                for candidate in evidence_details
            }
            if len(blocker_projections) != 1:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_blocker_unverified"
                )
            exact_blocker, missing_values = next(iter(blocker_projections))
            missing = set(missing_values)
            if (
                not exact_blocker
                or "ack" not in missing
                or exact_blocker
                not in {member.execution_id for member in manifest.members}
            ):
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_blocker_unverified"
                )

            blocking_members: list[dict[str, Any]] = []
            for member in manifest.members:
                request_key = (
                    f"managed-restart-request:{manifest.operation_id}:"
                    f"{manifest.request_id}:{member.execution_id}"
                )
                ack_key = (
                    f"managed-restart-ack:{manifest.operation_id}:"
                    f"{manifest.request_id}:{member.execution_id}"
                )
                request_row = (
                    await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                        lock.db,
                        execution_id=member.execution_id,
                        idempotency_key=request_key,
                    )
                )
                ack_row = (
                    await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                        lock.db,
                        execution_id=member.execution_id,
                        idempotency_key=ack_key,
                    )
                )
                state = await lock.db.get(
                    __import__(
                        "kait_os_main.db_models.execution_state",
                        fromlist=["ExecutionState"],
                    ).ExecutionState,
                    member.execution_id,
                )
                if request_row is None or state is None:
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_pre_dispatch_abort_member_evidence_missing",
                        {"execution_id": member.execution_id},
                    )
                if (
                    str(getattr(request_row, "event_type", "") or "")
                    != MANAGED_RESTART_REQUEST_EVENT_TYPE
                    or str(getattr(request_row, "idempotency_key", "") or "")
                    != request_key
                ):
                    raise ManagedRestartCoordinatorVerificationRequired(
                        "managed_restart_pre_dispatch_abort_request_unverified",
                        {"execution_id": member.execution_id},
                    )
                if ack_row is not None:
                    if (
                        str(getattr(ack_row, "event_type", "") or "")
                        != MANAGED_RESTART_ACK_EVENT_TYPE
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_ack_unverified",
                            {"execution_id": member.execution_id},
                        )
                    continue

                request_ref = _journal_ref(request_row)
                checkpoint_ref: dict[str, Any] | None
                checkpoint_absent = False
                try:
                    request = managed_restart_request_from_committed_row(request_row)
                    preservation = await recover_managed_restart_preservation_receipt(
                        request=request,
                        execution_id=member.execution_id,
                        turn_id=None,
                        unit_of_work=self._request_uow_factory(),
                    )
                except Exception as exc:
                    # A request consumer can fail before writing its preservation
                    # checkpoint. Recovery may accept only the exact "missing"
                    # observation, and only after the terminal journal below proves
                    # that this same lease ended after the committed request.
                    error_text = str(exc)
                    checkpoint_missing = (
                        error_text
                        == "managed restart exact committed restart_precommit checkpoint is missing"
                    )
                    if error_text == (
                        "managed restart exact committed restart_precommit checkpoint is missing or ambiguous"
                    ):
                        # Compatibility with the predecessor module generation: prove
                        # the legacy combined outcome is specifically zero matches.
                        checkpoint_rows = list(
                            (
                                await lock.db.execute(
                                    select(ExecutionEventJournal).where(
                                        ExecutionEventJournal.execution_id
                                        == member.execution_id,
                                        ExecutionEventJournal.event_type
                                        == RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
                                    )
                                )
                            ).scalars().all()
                        )
                        matching_rows = []
                        for checkpoint_row in checkpoint_rows:
                            checkpoint_payload = getattr(checkpoint_row, "payload", None)
                            checkpoint_data = (
                                checkpoint_payload.get("data")
                                if isinstance(checkpoint_payload, Mapping)
                                else None
                            )
                            if (
                                isinstance(checkpoint_data, Mapping)
                                and checkpoint_data.get("kind") == "restart_precommit"
                                and checkpoint_data.get("managed_restart") == request.binding
                            ):
                                matching_rows.append(checkpoint_row)
                        checkpoint_missing = not matching_rows
                    if not checkpoint_missing:
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_checkpoint_unverified",
                            {"execution_id": member.execution_id, "error": str(exc)},
                        ) from exc
                    checkpoint_ref = None
                    checkpoint_absent = True
                else:
                    checkpoint = preservation["durable_checkpoint_event"]
                    checkpoint_ref = {
                        "journal_id": checkpoint["journal_id"],
                        "journal_seq": checkpoint["journal_seq"],
                        "idempotency_key": checkpoint["idempotency_key"],
                    }
                    if not request_ref["journal_seq"] < checkpoint_ref["journal_seq"]:
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_checkpoint_order_unverified",
                            {"execution_id": member.execution_id},
                        )

                transition_floor_seq = (
                    checkpoint_ref["journal_seq"]
                    if checkpoint_ref is not None
                    else request_ref["journal_seq"]
                )

                terminal_status = _status_text(getattr(state, "status", None))
                terminal_receipt = execution_terminal_receipt_from_state(state)
                terminal_evidence: dict[str, Any]
                if terminal_receipt is not None:
                    terminalized_lease = (
                        reconstruct_terminalized_lease_from_execution_terminal_receipt(
                            terminal_receipt,
                            expected_execution_id=member.execution_id,
                            expected_lease_owner=member.lease_owner,
                            expected_process_generation=member.process_generation,
                        )
                    )
                    if (
                        terminalized_lease is None
                        or terminal_status
                        not in {"completed", "failed", "interrupted", "timeout"}
                        or terminal_receipt.committed_seq <= transition_floor_seq
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_terminal_unverified",
                            {"execution_id": member.execution_id},
                        )
                    terminal_validation = await validate_execution_terminal_receipt(
                        terminal_receipt,
                        unit_of_work=self._request_uow_factory(),
                        expected_status=terminal_status,
                        expected_terminalized_lease=terminalized_lease,
                    )
                    if (
                        not terminal_validation.accepted
                        or terminal_validation.receipt != terminal_receipt
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_terminal_receipt_unverified",
                            {"execution_id": member.execution_id},
                        )
                    terminal_evidence = {
                        "kind": "execution_terminal_receipt",
                        "receipt_ref": {
                            "journal_event_id": terminal_receipt.journal_event_id,
                            "committed_seq": terminal_receipt.committed_seq,
                            "idempotency_key": terminal_receipt.idempotency_key,
                        },
                    }
                else:
                    input_data = getattr(state, "input_data", None)
                    metadata = (
                        input_data.get("metadata")
                        if isinstance(input_data, Mapping)
                        else None
                    )
                    if (
                        not isinstance(metadata, Mapping)
                        or EXECUTION_TERMINAL_RECEIPT_METADATA_KEY in metadata
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_terminal_receipt_unverified",
                            {"execution_id": member.execution_id},
                        )
                    if (
                        terminal_status != "failed"
                        or getattr(state, "completed_at", None) is None
                        or any(
                            getattr(state, field, None) is not None
                            for field in (
                                "lease_owner",
                                "process_generation",
                                "lease_expires_at",
                            )
                        )
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_terminal_unverified",
                            {"execution_id": member.execution_id},
                        )

                    terminal_reason = None
                    error_info = getattr(state, "error_info", None)
                    if isinstance(error_info, Mapping):
                        terminal_reason = str(error_info.get("reason") or "").strip() or None
                    if terminal_reason is None:
                        status_key = "status:running->failed:none"
                        terminal_detail_key = "execution_failed:none"
                    else:
                        status_key = f"status:running->failed:{terminal_reason}"
                        terminal_detail_key = f"execution_failed:{terminal_reason}"
                    status_row = (
                        await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                            lock.db,
                            execution_id=member.execution_id,
                            idempotency_key=status_key,
                        )
                    )
                    terminal_detail_row = (
                        await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                            lock.db,
                            execution_id=member.execution_id,
                            idempotency_key=terminal_detail_key,
                        )
                    )
                    expected_lease = {
                        "execution_id": member.execution_id,
                        "lease_owner": member.lease_owner,
                        "process_generation": member.process_generation,
                    }
                    row_specs = (
                        (
                            status_row,
                            "execution_status_changed",
                            status_key,
                            "status_changed_ref",
                        ),
                        (
                            terminal_detail_row,
                            "execution_failed",
                            terminal_detail_key,
                            "terminal_detail_ref",
                        ),
                    )
                    journal_refs: dict[str, dict[str, Any]] = {}
                    journal_payloads: list[dict[str, Any]] = []
                    for row, event_type, idempotency_key, ref_name in row_specs:
                        if (
                            row is None
                            or str(getattr(row, "event_type", "") or "")
                            != event_type
                            or str(getattr(row, "idempotency_key", "") or "")
                            != idempotency_key
                        ):
                            raise ManagedRestartCoordinatorVerificationRequired(
                                "managed_restart_pre_dispatch_abort_status_journal_unverified",
                                {"execution_id": member.execution_id},
                            )
                        row_data = dict(_row_data(row, evidence_name=event_type))
                        if (
                            str(row_data.get("execution_id") or "").strip()
                            != member.execution_id
                            or str(row_data.get("previous_status") or "").strip().lower()
                            != "running"
                            or str(row_data.get("status") or "").strip().lower()
                            != "failed"
                            or row_data.get("terminalized") is not True
                            or row_data.get("terminalized_lease") != expected_lease
                            or (
                                terminal_reason is None
                                and (
                                    row_data.get("reason") is not None
                                    or row_data.get("reason_category") is not None
                                )
                            )
                            or (
                                terminal_reason is not None
                                and (
                                    not isinstance(row_data.get("reason"), str)
                                    or row_data.get("reason") != terminal_reason
                                    or not isinstance(row_data.get("reason_category"), str)
                                    or not row_data.get("reason_category", "").strip()
                                )
                            )
                        ):
                            raise ManagedRestartCoordinatorVerificationRequired(
                                "managed_restart_pre_dispatch_abort_status_journal_unverified",
                                {"execution_id": member.execution_id},
                            )
                        journal_payloads.append(row_data)
                        journal_refs[ref_name] = {
                            **_journal_ref(row),
                            "event_type": event_type,
                            "source": str(getattr(row, "source", "") or ""),
                        }
                    status_source = journal_refs["status_changed_ref"]["source"]
                    detail_source = journal_refs["terminal_detail_ref"]["source"]
                    expected_source = (
                        "execution_runner_status_update"
                        if terminal_reason is None
                        else "execution_runner_pipeline_interrupted"
                    )
                    if (
                        journal_payloads[0] != journal_payloads[1]
                        or status_source != expected_source
                        or detail_source != expected_source
                        or not transition_floor_seq
                        < journal_refs["status_changed_ref"]["journal_seq"]
                        < journal_refs["terminal_detail_ref"]["journal_seq"]
                    ):
                        raise ManagedRestartCoordinatorVerificationRequired(
                            "managed_restart_pre_dispatch_abort_status_journal_unverified",
                            {"execution_id": member.execution_id},
                        )
                    terminal_evidence = {
                        "kind": "status_transition_journal",
                        "previous_status": "running",
                        "terminalized_lease": expected_lease,
                        "status_changed_ref": journal_refs["status_changed_ref"],
                        "terminal_detail_ref": journal_refs["terminal_detail_ref"],
                    }

                member_proof = {
                        "execution_id": member.execution_id,
                        "terminal_status": terminal_status,
                        "request_ref": request_ref,
                        "checkpoint_ref": checkpoint_ref,
                        "ack_absent": True,
                        "terminal_evidence": terminal_evidence,
                    }
                if checkpoint_absent:
                    member_proof["checkpoint_absent"] = True
                blocking_members.append(member_proof)

            if exact_blocker not in {
                member_proof["execution_id"] for member_proof in blocking_members
            }:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_blocker_unverified"
                )
            if not blocking_members:
                raise ManagedRestartCoordinatorVerificationRequired(
                    "managed_restart_pre_dispatch_abort_blocking_proof_missing"
                )
            fresh_states = tuple(
                await _invoke_compatible(
                    self._inventory_loader,
                    db=lock.db,
                    caller_execution_id=manifest.caller_execution_id,
                )
            )
            fresh_census, fresh_census_digest = _build_fresh_census(
                manifest=manifest,
                states=fresh_states,
                digest=self._digest_builder,
            )
            proof = {
                "schema_version": 2,
                "kind": "managed_restart_pre_dispatch_abort_proof",
                "operation_id": manifest.operation_id,
                "request_id": manifest.request_id,
                "admission_generation": manifest.admission_generation,
                "manifest_digest": manifest.manifest_digest,
                "request_digest": manifest.request_digest,
                "dispatch_absent": True,
                "supervisor_not_invoked": True,
                "blocking_members": blocking_members,
                "fresh_census": fresh_census,
                "fresh_census_digest": fresh_census_digest,
            }
        finally:
            released = await lock.release()

        if proof is None:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_pre_dispatch_abort_proof_missing"
            )
        if released is not True:
            raise ManagedRestartCoordinatorVerificationRequired(
                "managed_restart_advisory_lock_release_unverified",
                {"operation_id": normalized_operation_id, "durable_fence_retained": True},
            )
        return proof

    async def dispatch(self, *_args: Any, **_kwargs: Any) -> None:
        raise ManagedRestartDispatchDisabled(
            "managed_restart_dispatch_disabled",
            {"pre_dispatch_only": True},
        )


async def reconstruct_managed_restart_pre_dispatch(
    *,
    operation_id: UUID | str,
    verifier: Callable[..., Awaitable[ManagedRestartReconstructionProof | Mapping[str, Any]]]
    | None = None,
) -> ManagedRestartReconstructionResult:
    """Return verification-required unless an explicit verifier proves all facts."""

    normalized_operation_id = _required_text(operation_id, field_name="operation_id")
    if verifier is None:
        return ManagedRestartReconstructionResult(
            operation_id=normalized_operation_id,
            status="verification_required",
            verification_required=True,
            dispatch_enabled=False,
            detail=MappingProxyType({"reason": "independent_verifier_required"}),
        )
    raw_proof = await _invoke_compatible(verifier, operation_id=normalized_operation_id)
    proof = raw_proof if isinstance(raw_proof, ManagedRestartReconstructionProof) else (
        ManagedRestartReconstructionProof(**dict(raw_proof))
    )
    accepted = bool(
        proof.exact_request_proof
        and proof.exact_checkpoint_proof
        and proof.exact_capsule_proof
        and proof.exact_ack_proof
        and proof.fresh_census_complete
        and not proof.inventory_drift
    )
    return ManagedRestartReconstructionResult(
        operation_id=normalized_operation_id,
        status="verified_pre_dispatch_state" if accepted else "verification_required",
        verification_required=not accepted,
        dispatch_enabled=False,
        detail=MappingProxyType(dict(proof.detail)),
    )


async def coordinate_managed_restart_pre_dispatch(**kwargs: Any) -> ManagedRestartPreDispatchResult:
    """Convenience entrypoint retaining the same dependency-injectable coordinator."""

    coordinator = kwargs.pop("coordinator", None) or ManagedRestartCoordinator()
    return await coordinator.prepare_pre_dispatch(**kwargs)


async def verify_managed_restart_precommit(**kwargs: Any) -> ManagedRestartPrecommitResult:
    """Convenience entrypoint for exact precommit permit verification."""

    coordinator = kwargs.pop("coordinator", None) or ManagedRestartCoordinator()
    return await coordinator.verify_precommit(**kwargs)


__all__ = [
    "ManagedRestartCommittedRequest",
    "ManagedRestartCoordinator",
    "ManagedRestartCoordinatorError",
    "ManagedRestartCoordinatorManifest",
    "ManagedRestartCoordinatorVerificationRequired",
    "ManagedRestartDispatchDisabled",
    "ManagedRestartManifestMemberCut",
    "ManagedRestartPreDispatchResult",
    "ManagedRestartPrecommitResult",
    "ManagedRestartReconstructionProof",
    "ManagedRestartReconstructionResult",
    "build_coordinator_manifest",
    "coordinate_managed_restart_pre_dispatch",
    "load_managed_restart_inventory",
    "load_managed_restart_journal_cuts",
    "load_managed_restart_member_evidence",
    "reconstruct_managed_restart_pre_dispatch",
    "verify_committed_managed_restart_request",
    "verify_coordinator_manifest",
    "verify_managed_restart_precommit",
]
