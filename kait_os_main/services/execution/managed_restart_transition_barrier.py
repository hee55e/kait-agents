"""Durable operation/request/lease-fenced transitions for managed restart."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from sqlalchemy import select

from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.services.execution.durable_transition_barrier import (
    DurableParticipantRef,
    DurableTransitionReceipt,
    DurableTransitionSpec,
    DurableTransitionVerificationRequired,
    ReceiptFreshnessPolicy,
    ReceiptRequirement,
    commit_transition,
    transition_receipt_from_committed_journal_row,
    validate_transition_receipt,
)
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.runtime_continuity import (
    RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
    RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION,
    rebuild_runtime_resume_capsule_from_checkpoint,
    runtime_continuity_checkpoint_from_committed_row,
    runtime_resume_capsule_digest,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

MANAGED_RESTART_REQUEST_TRANSITION_KIND = "managed_restart_request"
MANAGED_RESTART_REQUEST_EVENT_TYPE = "managed_restart_request_committed"
MANAGED_RESTART_ACK_TRANSITION_KIND = "managed_restart_ack"
MANAGED_RESTART_ACK_EVENT_TYPE = "managed_restart_ack_committed"
MANAGED_RESTART_SOURCE = "managed_restart_precommit"
MANAGED_RESTART_EXECUTION_PARTICIPANT_KIND = "managed_restart_execution_lease"
MANAGED_RESTART_SCHEMA_VERSION = 1


class ManagedRestartTransitionError(RuntimeError):
    """A managed-restart transition cannot be proven safe."""


@dataclass(frozen=True, slots=True)
class ManagedRestartTargetLease:
    execution_id: str
    lease_owner: str
    process_generation: str


@dataclass(frozen=True, slots=True)
class ManagedRestartRequest:
    spec: DurableTransitionSpec
    requirement: ReceiptRequirement
    request_digest: str
    fleet_request_digest: str
    member_request_digest: str
    binding: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ManagedRestartAck:
    spec: DurableTransitionSpec
    requirement: ReceiptRequirement
    request_digest: str
    fleet_request_digest: str
    member_request_digest: str
    checkpoint_digest: str
    capsule_digest: str


def _required_text(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ManagedRestartTransitionError(f"{field_name} is required")
    return text


def _required_generation(value: Any) -> int:
    if isinstance(value, bool):
        raise ManagedRestartTransitionError("admission generation is invalid")
    try:
        generation = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartTransitionError("admission generation is invalid") from exc
    if generation <= 0:
        raise ManagedRestartTransitionError("admission generation is invalid")
    return generation


def _required_seq(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ManagedRestartTransitionError(f"{field_name} is invalid")
    try:
        seq = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartTransitionError(f"{field_name} is invalid") from exc
    if seq < 1:
        raise ManagedRestartTransitionError(f"{field_name} is invalid")
    return seq


def _normalize_journal_ref(value: Any, *, field_name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ManagedRestartTransitionError(f"{field_name} is required")
    return {
        "journal_id": _required_text(
            value.get("journal_id"), field_name=f"{field_name} journal_id"
        ),
        "journal_seq": _required_seq(
            value.get("journal_seq"), field_name=f"{field_name} journal_seq"
        ),
        "idempotency_key": _required_text(
            value.get("idempotency_key"),
            field_name=f"{field_name} idempotency_key",
        ),
    }


def canonical_managed_restart_digest(value: Mapping[str, Any]) -> str:
    serialized = safe_json_dumps(
        clone_json_value(dict(value)),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(serialized).hexdigest()


def _normalize_target(target: ManagedRestartTargetLease) -> ManagedRestartTargetLease:
    return ManagedRestartTargetLease(
        execution_id=_required_text(target.execution_id, field_name="target execution_id"),
        lease_owner=_required_text(target.lease_owner, field_name="target lease owner"),
        process_generation=_required_text(
            target.process_generation,
            field_name="target process generation",
        ),
    )


def _target_dict(target: ManagedRestartTargetLease) -> dict[str, str]:
    return {
        "execution_id": target.execution_id,
        "lease_owner": target.lease_owner,
        "process_generation": target.process_generation,
    }


def _target_from_request(request: ManagedRestartRequest) -> ManagedRestartTargetLease:
    target = request.binding.get("target_lease")
    if not isinstance(target, Mapping):
        raise ManagedRestartTransitionError("request target lease is missing")
    return _normalize_target(
        ManagedRestartTargetLease(
            execution_id=target.get("execution_id"),
            lease_owner=target.get("lease_owner"),
            process_generation=target.get("process_generation"),
        )
    )


def _execution_status_text(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip().lower()


def _state_matches_target_lease(
    state: Any | None,
    target: ManagedRestartTargetLease,
) -> bool:
    return bool(
        state is not None
        and str(getattr(state, "execution_id", None) or "").strip()
        == target.execution_id
        and _execution_status_text(getattr(state, "status", None))
        == ExecutionStatus.RUNNING
        and str(getattr(state, "lease_owner", None) or "").strip()
        == target.lease_owner
        and str(getattr(state, "process_generation", None) or "").strip()
        == target.process_generation
        and getattr(state, "lease_expires_at", None) is not None
        and getattr(state, "recovery_disposition", None) is None
    )


async def _load_target_lease_state(
    db: Any,
    target: ManagedRestartTargetLease,
    *,
    for_update: bool,
) -> Any | None:
    statement = (
        select(ExecutionState)
        .where(ExecutionState.execution_id == target.execution_id)
        .limit(1)
    )
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    return result.scalar_one_or_none()


def _target_lease_participant_ref(
    target: ManagedRestartTargetLease,
) -> DurableParticipantRef:
    return DurableParticipantRef(
        kind=MANAGED_RESTART_EXECUTION_PARTICIPANT_KIND,
        stable_id=target.execution_id,
        owner_scope=target.execution_id,
        expected_version_or_status=ExecutionStatus.RUNNING,
        digest=canonical_managed_restart_digest(_target_dict(target)),
    )


def _target_lease_participant_verifiers(
    request: ManagedRestartRequest,
) -> dict[str, Any]:
    target = _target_from_request(request)
    expected_ref = _target_lease_participant_ref(target)

    async def _verify(db: Any, ref: DurableParticipantRef) -> bool:
        if ref != expected_ref:
            return False
        state = await _load_target_lease_state(db, target, for_update=False)
        return _state_matches_target_lease(state, target)

    return {MANAGED_RESTART_EXECUTION_PARTICIPANT_KIND: _verify}


def _target_lease_pre_journal_participants(
    request: ManagedRestartRequest,
) -> tuple[Any, ...]:
    target = _target_from_request(request)

    async def _verify_locked_lease(db: Any, _spec: DurableTransitionSpec) -> None:
        state = await _load_target_lease_state(db, target, for_update=True)
        if not _state_matches_target_lease(state, target):
            raise DurableTransitionVerificationRequired(
                "managed restart request target lease changed before journal commit"
            )

    return (_verify_locked_lease,)


def build_managed_restart_request(
    *,
    operation_id: str,
    request_id: str,
    admission_generation: int,
    target: ManagedRestartTargetLease,
    manifest_digest: str,
    request_digest: str | None = None,
) -> ManagedRestartRequest:
    normalized_target = _normalize_target(target)
    normalized_operation_id = _required_text(operation_id, field_name="operation_id")
    normalized_request_id = _required_text(request_id, field_name="request_id")
    normalized_manifest_digest = _required_text(
        manifest_digest,
        field_name="manifest_digest",
    )
    normalized_admission_generation = _required_generation(admission_generation)
    member_identity = {
        "schema_version": MANAGED_RESTART_SCHEMA_VERSION,
        "operation_id": normalized_operation_id,
        "request_id": normalized_request_id,
        "admission_generation": normalized_admission_generation,
        "target_lease": _target_dict(normalized_target),
        "manifest_digest": normalized_manifest_digest,
    }
    normalized_fleet_request_digest = (
        _required_text(request_digest, field_name="fleet_request_digest")
        if request_digest is not None
        else canonical_managed_restart_digest(member_identity)
    )
    member_digest_input = {
        **member_identity,
        "fleet_request_digest": normalized_fleet_request_digest,
    }
    member_request_digest = canonical_managed_restart_digest(member_digest_input)
    binding = {
        **member_digest_input,
        "member_request_digest": member_request_digest,
        # Compatibility alias for coordinator/runner surfaces not owned here.
        "request_digest": normalized_fleet_request_digest,
    }
    participant_ref = _target_lease_participant_ref(normalized_target)
    transition_data = clone_json_value(binding)
    transition_id = (
        f"managed_restart_request:{normalized_operation_id}:"
        f"{normalized_request_id}:{normalized_target.execution_id}"
    )
    idempotency_key = (
        f"managed-restart-request:{normalized_operation_id}:"
        f"{normalized_request_id}:{normalized_target.execution_id}"
    )
    spec = DurableTransitionSpec(
        transition_kind=MANAGED_RESTART_REQUEST_TRANSITION_KIND,
        transition_id=transition_id,
        execution_id=normalized_target.execution_id,
        event_type=MANAGED_RESTART_REQUEST_EVENT_TYPE,
        idempotency_key=idempotency_key,
        data=transition_data,
        source=MANAGED_RESTART_SOURCE,
        participant_refs=(participant_ref,),
        process_generation=normalized_target.process_generation,
        require_process_generation=True,
    )
    requirement = ReceiptRequirement(
        expected_transition_kind=MANAGED_RESTART_REQUEST_TRANSITION_KIND,
        expected_transition_data=transition_data,
        expected_execution_id=normalized_target.execution_id,
        expected_process_generation=normalized_target.process_generation,
        require_current_process_generation=True,
        freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
        required_participant_kinds=frozenset(
            {MANAGED_RESTART_EXECUTION_PARTICIPANT_KIND}
        ),
    )
    return ManagedRestartRequest(
        spec=spec,
        requirement=requirement,
        request_digest=normalized_fleet_request_digest,
        fleet_request_digest=normalized_fleet_request_digest,
        member_request_digest=member_request_digest,
        binding=binding,
    )


def managed_restart_request_from_binding(
    binding: Mapping[str, Any],
) -> ManagedRestartRequest:
    target_data = binding.get("target_lease")
    if not isinstance(target_data, Mapping):
        raise ManagedRestartTransitionError("request target lease is missing")
    fleet_request_digest = _required_text(
        binding.get("fleet_request_digest") or binding.get("request_digest"),
        field_name="fleet_request_digest",
    )
    request = build_managed_restart_request(
        operation_id=_required_text(binding.get("operation_id"), field_name="operation_id"),
        request_id=_required_text(binding.get("request_id"), field_name="request_id"),
        admission_generation=_required_generation(binding.get("admission_generation")),
        target=ManagedRestartTargetLease(
            execution_id=_required_text(
                target_data.get("execution_id"),
                field_name="target execution_id",
            ),
            lease_owner=_required_text(
                target_data.get("lease_owner"),
                field_name="target lease owner",
            ),
            process_generation=_required_text(
                target_data.get("process_generation"),
                field_name="target process generation",
            ),
        ),
        manifest_digest=_required_text(
            binding.get("manifest_digest"),
            field_name="manifest_digest",
        ),
        request_digest=fleet_request_digest,
    )
    supplied_member_digest = _required_text(
        binding.get("member_request_digest"),
        field_name="member_request_digest",
    )
    if supplied_member_digest != request.member_request_digest:
        raise ManagedRestartTransitionError("member request digest verification failed")
    if binding.get("request_digest") not in (None, fleet_request_digest):
        raise ManagedRestartTransitionError("request digest compatibility alias mismatch")
    request_ref = binding.get("request_ref")
    if request_ref is None:
        return request
    normalized_ref = _normalize_journal_ref(request_ref, field_name="request_ref")
    if normalized_ref["idempotency_key"] != request.spec.idempotency_key:
        raise ManagedRestartTransitionError("request_ref idempotency mismatch")
    return ManagedRestartRequest(
        spec=request.spec,
        requirement=request.requirement,
        request_digest=request.request_digest,
        fleet_request_digest=request.fleet_request_digest,
        member_request_digest=request.member_request_digest,
        binding={**request.binding, "request_ref": normalized_ref},
    )


def assert_request_owned_by_process(
    request: ManagedRestartRequest,
    *,
    lease_owner: str,
    process_generation: str,
) -> None:
    target = request.binding.get("target_lease")
    if not isinstance(target, Mapping):
        raise ManagedRestartTransitionError("request target lease is missing")
    actual_owner = _required_text(lease_owner, field_name="lease owner")
    actual_generation = _required_text(
        process_generation,
        field_name="process generation",
    )
    if actual_owner != str(target.get("lease_owner") or "").strip():
        raise ManagedRestartTransitionError("request belongs to another lease owner")
    if actual_generation != str(target.get("process_generation") or "").strip():
        raise ManagedRestartTransitionError(
            "request belongs to another process generation"
        )


def _checkpoint_digest(checkpoint: Mapping[str, Any]) -> str:
    return canonical_managed_restart_digest(checkpoint)


def with_managed_restart_preservation_digests(
    preservation_receipt: Mapping[str, Any],
) -> dict[str, Any]:
    receipt = clone_json_value(dict(preservation_receipt))
    checkpoint = receipt.get("durable_checkpoint_event")
    capsule = receipt.get("runtime_resume_capsule")
    if not isinstance(checkpoint, Mapping):
        raise ManagedRestartTransitionError("preservation checkpoint is missing")
    if not isinstance(capsule, Mapping):
        raise ManagedRestartTransitionError("runtime resume capsule is missing")
    receipt["checkpoint_digest"] = _checkpoint_digest(checkpoint)
    receipt["capsule_digest"] = runtime_resume_capsule_digest(dict(capsule))
    return receipt


def _validate_preservation_binding(
    *,
    request: ManagedRestartRequest,
    preservation_receipt: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    receipt = with_managed_restart_preservation_digests(preservation_receipt)
    checkpoint = receipt["durable_checkpoint_event"]
    capsule = receipt["runtime_resume_capsule"]
    committed_payload = receipt.get("durable_checkpoint_payload")
    expected_binding = request.binding
    request_ref = _normalize_journal_ref(
        expected_binding.get("request_ref"), field_name="request_ref"
    )
    if checkpoint.get("event_type") != "runtime_continuity_checkpoint":
        raise ManagedRestartTransitionError("preservation checkpoint event is invalid")
    if checkpoint.get("kind") != "restart_precommit":
        raise ManagedRestartTransitionError("preservation checkpoint kind is invalid")
    if str(checkpoint.get("execution_id") or "").strip() != request.spec.execution_id:
        raise ManagedRestartTransitionError("preservation checkpoint belongs to another execution")
    checkpoint_ref = {
        "journal_id": _required_text(
            checkpoint.get("journal_id"), field_name="checkpoint journal_id"
        ),
        "journal_seq": _required_seq(
            checkpoint.get("journal_seq"), field_name="checkpoint journal_seq"
        ),
        "idempotency_key": _required_text(
            checkpoint.get("idempotency_key"),
            field_name="checkpoint idempotency_key",
        ),
    }
    if request_ref["journal_seq"] >= checkpoint_ref["journal_seq"]:
        raise ManagedRestartTransitionError(
            "managed restart requires request_seq < checkpoint_seq"
        )
    if checkpoint.get("request_ref") != request_ref:
        raise ManagedRestartTransitionError("preservation checkpoint request_ref mismatch")
    if checkpoint.get("causal_order") != {
        "request_seq": request_ref["journal_seq"],
        "checkpoint_seq": checkpoint_ref["journal_seq"],
    }:
        raise ManagedRestartTransitionError("preservation checkpoint causal fields mismatch")
    if checkpoint.get("managed_restart") != expected_binding:
        raise ManagedRestartTransitionError("preservation checkpoint binding mismatch")
    if capsule.get("schema_version") != RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION:
        raise ManagedRestartTransitionError("runtime resume capsule schema is invalid")
    if capsule.get("managed_restart") != expected_binding:
        raise ManagedRestartTransitionError("runtime resume capsule binding mismatch")
    scope = capsule.get("scope") if isinstance(capsule.get("scope"), Mapping) else {}
    if str(scope.get("source_execution_id") or "").strip() != request.spec.execution_id:
        raise ManagedRestartTransitionError("runtime resume capsule belongs to another execution")
    if isinstance(committed_payload, Mapping):
        try:
            rebuilt = rebuild_runtime_resume_capsule_from_checkpoint(
                checkpoint=checkpoint,
                committed_payload=committed_payload,
            )
        except ValueError as exc:
            raise ManagedRestartTransitionError(str(exc)) from exc
        if rebuilt != capsule:
            raise ManagedRestartTransitionError(
                "runtime resume capsule is not the deterministic checkpoint reconstruction"
            )
    else:
        digest_contract = checkpoint.get("committed_payload_digest")
        if not isinstance(digest_contract, Mapping):
            raise ManagedRestartTransitionError(
                "preservation checkpoint committed payload digest is missing"
            )
        for key, value in {
            "schema_version": "canonical_json_sha256.v1",
            "algorithm": "sha256",
            "scope": "execution_event_journal.payload",
        }.items():
            if digest_contract.get(key) != value:
                raise ManagedRestartTransitionError(
                    "preservation checkpoint committed payload digest schema is invalid"
                )
        _required_text(digest_contract.get("digest"), field_name="committed payload digest")
    return (
        dict(checkpoint),
        dict(capsule),
        _required_text(receipt.get("checkpoint_digest"), field_name="checkpoint digest"),
        _required_text(receipt.get("capsule_digest"), field_name="capsule digest"),
    )


def build_managed_restart_ack(
    *,
    request: ManagedRestartRequest,
    preservation_receipt: Mapping[str, Any],
) -> ManagedRestartAck:
    checkpoint, capsule, checkpoint_digest, capsule_digest = _validate_preservation_binding(
        request=request,
        preservation_receipt=preservation_receipt,
    )
    target = request.binding["target_lease"]
    request_ref = _normalize_journal_ref(
        request.binding.get("request_ref"), field_name="request_ref"
    )
    checkpoint_ref = {
        "journal_id": _required_text(
            checkpoint.get("journal_id"), field_name="checkpoint journal_id"
        ),
        "journal_seq": _required_seq(
            checkpoint.get("journal_seq"), field_name="checkpoint journal_seq"
        ),
        "idempotency_key": _required_text(
            checkpoint.get("idempotency_key"),
            field_name="checkpoint idempotency_key",
        ),
    }
    transition_data = {
        "schema_version": MANAGED_RESTART_SCHEMA_VERSION,
        "operation_id": request.binding["operation_id"],
        "request_id": request.binding["request_id"],
        "admission_generation": request.binding["admission_generation"],
        "target_lease": clone_json_value(target),
        "request_digest": request.fleet_request_digest,
        "fleet_request_digest": request.fleet_request_digest,
        "member_request_digest": request.member_request_digest,
        "request_ref": request_ref,
        "checkpoint_ref": checkpoint_ref,
        "causal_order": {
            "request_seq": request_ref["journal_seq"],
            "checkpoint_seq": checkpoint_ref["journal_seq"],
            "ack_seq_must_be_greater_than": checkpoint_ref["journal_seq"],
        },
        "checkpoint_digest": checkpoint_digest,
        "capsule_schema_version": RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION,
        "capsule_digest": capsule_digest,
    }
    participant_ref = _target_lease_participant_ref(
        ManagedRestartTargetLease(
            execution_id=request.spec.execution_id,
            lease_owner=str(target.get("lease_owner") or ""),
            process_generation=str(target.get("process_generation") or ""),
        )
    )
    transition_id = (
        f"managed_restart_ack:{request.binding['operation_id']}:"
        f"{request.binding['request_id']}:{request.spec.execution_id}"
    )
    idempotency_key = (
        f"managed-restart-ack:{request.binding['operation_id']}:"
        f"{request.binding['request_id']}:{request.spec.execution_id}"
    )
    spec = DurableTransitionSpec(
        transition_kind=MANAGED_RESTART_ACK_TRANSITION_KIND,
        transition_id=transition_id,
        execution_id=request.spec.execution_id,
        event_type=MANAGED_RESTART_ACK_EVENT_TYPE,
        idempotency_key=idempotency_key,
        data=transition_data,
        source=MANAGED_RESTART_SOURCE,
        participant_refs=(participant_ref,),
        process_generation=request.spec.process_generation,
        require_process_generation=True,
    )
    requirement = ReceiptRequirement(
        expected_transition_kind=MANAGED_RESTART_ACK_TRANSITION_KIND,
        expected_transition_data=transition_data,
        expected_execution_id=request.spec.execution_id,
        expected_process_generation=request.spec.process_generation,
        require_current_process_generation=True,
        freshness_policy=ReceiptFreshnessPolicy.AT_LEAST_CUT,
        required_participant_kinds=frozenset(
            {MANAGED_RESTART_EXECUTION_PARTICIPANT_KIND}
        ),
    )
    return ManagedRestartAck(
        spec=spec,
        requirement=requirement,
        request_digest=request.fleet_request_digest,
        fleet_request_digest=request.fleet_request_digest,
        member_request_digest=request.member_request_digest,
        checkpoint_digest=checkpoint_digest,
        capsule_digest=capsule_digest,
    )


def _request_from_committed_row(row: Any) -> ManagedRestartRequest:
    if str(getattr(row, "event_type", "") or "").strip() != MANAGED_RESTART_REQUEST_EVENT_TYPE:
        raise ManagedRestartTransitionError("journal row is not a managed restart request")
    payload = getattr(row, "payload", None)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, Mapping):
        raise ManagedRestartTransitionError("managed restart request row has no data")
    request = managed_restart_request_from_binding(data)
    request_ref = {
        "journal_id": _required_text(
            getattr(row, "journal_id", None), field_name="request journal_id"
        ),
        "journal_seq": _required_seq(
            getattr(row, "seq", None), field_name="request journal_seq"
        ),
        "idempotency_key": _required_text(
            getattr(row, "idempotency_key", None),
            field_name="request idempotency_key",
        ),
    }
    if request_ref["idempotency_key"] != request.spec.idempotency_key:
        raise ManagedRestartTransitionError("request row idempotency mismatch")
    existing_ref = request.binding.get("request_ref")
    if existing_ref is not None and _normalize_journal_ref(
        existing_ref, field_name="request_ref"
    ) != request_ref:
        raise ManagedRestartTransitionError("request row reference mismatch")
    return ManagedRestartRequest(
        spec=request.spec,
        requirement=request.requirement,
        request_digest=request.request_digest,
        fleet_request_digest=request.fleet_request_digest,
        member_request_digest=request.member_request_digest,
        binding={**request.binding, "request_ref": request_ref},
    )


def managed_restart_request_from_committed_row(row: Any) -> ManagedRestartRequest:
    """Public exact-row reconstruction used by runner and recovery owners."""
    return _request_from_committed_row(row)


async def recover_managed_restart_preservation_receipt(
    *,
    request: ManagedRestartRequest,
    execution_id: str | None = None,
    turn_id: str | None = None,
    unit_of_work: Any | None = None,
) -> dict[str, Any]:
    """Rebuild one exact request-bound restart checkpoint from committed rows."""
    execution_text = _required_text(
        execution_id or request.spec.execution_id,
        field_name="execution_id",
    )
    if execution_text != request.spec.execution_id:
        raise DurableTransitionVerificationRequired(
            "managed restart preservation recovery execution mismatch"
        )
    turn_text = str(turn_id or "").strip()
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    async with uow.open("execution.managed_restart_preservation_recovery") as db:
        statement = select(ExecutionEventJournal).where(
            ExecutionEventJournal.execution_id == execution_text,
            ExecutionEventJournal.event_type == RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
        )
        if turn_text:
            statement = statement.where(ExecutionEventJournal.turn_id == turn_text)
        rows = list(
            (
                await db.execute(
                    statement.order_by(ExecutionEventJournal.seq.asc())
                )
            ).scalars().all()
        )

    matches: list[tuple[Any, dict[str, Any]]] = []
    for row in rows:
        payload = getattr(row, "payload", None)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if (
            not isinstance(data, Mapping)
            or data.get("kind") != "restart_precommit"
            or data.get("managed_restart") != request.binding
        ):
            continue
        try:
            checkpoint = runtime_continuity_checkpoint_from_committed_row(row)
        except ValueError as exc:
            raise DurableTransitionVerificationRequired(
                f"managed restart committed checkpoint reconstruction failed: {exc}"
            ) from exc
        if checkpoint.get("managed_restart") != request.binding:
            raise DurableTransitionVerificationRequired(
                "managed restart committed checkpoint binding changed during recovery"
            )
        matches.append((row, checkpoint))

    if not matches:
        raise DurableTransitionVerificationRequired(
            "managed restart exact committed restart_precommit checkpoint is missing"
        )
    if len(matches) != 1:
        raise DurableTransitionVerificationRequired(
            "managed restart exact committed restart_precommit checkpoint is ambiguous"
        )

    checkpoint_row, checkpoint = matches[0]
    committed_payload = getattr(checkpoint_row, "payload", None)
    if not isinstance(committed_payload, Mapping):
        raise DurableTransitionVerificationRequired(
            "managed restart committed checkpoint payload is missing"
        )
    try:
        capsule = rebuild_runtime_resume_capsule_from_checkpoint(
            checkpoint=checkpoint,
            committed_payload=committed_payload,
        )
        return with_managed_restart_preservation_digests(
            {
                "durable_checkpoint_event": checkpoint,
                "durable_checkpoint_payload": clone_json_value(
                    dict(committed_payload)
                ),
                "runtime_resume_capsule": capsule,
            }
        )
    except (ManagedRestartTransitionError, ValueError) as exc:
        raise DurableTransitionVerificationRequired(
            f"managed restart committed checkpoint validation failed: {exc}"
        ) from exc


def reconstruct_runtime_resume_capsule_from_managed_restart_rows(
    *,
    request_row: Any,
    checkpoint_row: Any,
    ack_row: Any,
) -> dict[str, Any]:
    request = _request_from_committed_row(request_row)
    try:
        checkpoint = runtime_continuity_checkpoint_from_committed_row(checkpoint_row)
    except ValueError as exc:
        raise ManagedRestartTransitionError(str(exc)) from exc
    if str(getattr(ack_row, "event_type", "") or "").strip() != MANAGED_RESTART_ACK_EVENT_TYPE:
        raise ManagedRestartTransitionError("journal row is not a managed restart ACK")
    ack_payload = getattr(ack_row, "payload", None)
    ack_data = ack_payload.get("data") if isinstance(ack_payload, Mapping) else None
    if not isinstance(ack_data, Mapping):
        raise ManagedRestartTransitionError("managed restart ACK row has no data")
    request_seq = _required_seq(
        getattr(request_row, "seq", None), field_name="request_seq"
    )
    checkpoint_seq = _required_seq(
        getattr(checkpoint_row, "seq", None), field_name="checkpoint_seq"
    )
    ack_seq = _required_seq(getattr(ack_row, "seq", None), field_name="ack_seq")
    if not request_seq < checkpoint_seq < ack_seq:
        raise ManagedRestartTransitionError(
            "managed restart requires request_seq < checkpoint_seq < ack_seq"
        )
    request_ref = _normalize_journal_ref(
        request.binding.get("request_ref"), field_name="request_ref"
    )
    checkpoint_ref = {
        "journal_id": _required_text(
            getattr(checkpoint_row, "journal_id", None),
            field_name="checkpoint journal_id",
        ),
        "journal_seq": checkpoint_seq,
        "idempotency_key": _required_text(
            getattr(checkpoint_row, "idempotency_key", None),
            field_name="checkpoint idempotency_key",
        ),
    }
    expected_causal = {
        "request_seq": request_seq,
        "checkpoint_seq": checkpoint_seq,
        "ack_seq_must_be_greater_than": checkpoint_seq,
    }
    if ack_data.get("request_ref") != request_ref:
        raise ManagedRestartTransitionError("ACK request_ref mismatch")
    if ack_data.get("checkpoint_ref") != checkpoint_ref:
        raise ManagedRestartTransitionError("ACK checkpoint_ref mismatch")
    if ack_data.get("causal_order") != expected_causal:
        raise ManagedRestartTransitionError("ACK causal fields mismatch")
    if ack_data.get("fleet_request_digest") != request.fleet_request_digest:
        raise ManagedRestartTransitionError("ACK fleet request digest mismatch")
    if ack_data.get("member_request_digest") != request.member_request_digest:
        raise ManagedRestartTransitionError("ACK member request digest mismatch")
    if ack_data.get("capsule_schema_version") != RUNTIME_RESUME_CAPSULE_SCHEMA_VERSION:
        raise ManagedRestartTransitionError("ACK capsule schema mismatch")
    checkpoint_payload = getattr(checkpoint_row, "payload", None)
    if not isinstance(checkpoint_payload, Mapping):
        raise ManagedRestartTransitionError("checkpoint committed payload is missing")
    try:
        capsule = rebuild_runtime_resume_capsule_from_checkpoint(
            checkpoint=checkpoint,
            committed_payload=checkpoint_payload,
        )
    except ValueError as exc:
        raise ManagedRestartTransitionError(str(exc)) from exc
    if ack_data.get("checkpoint_digest") != _checkpoint_digest(checkpoint):
        raise ManagedRestartTransitionError("ACK checkpoint digest mismatch")
    if ack_data.get("capsule_digest") != runtime_resume_capsule_digest(capsule):
        raise ManagedRestartTransitionError("ACK capsule digest mismatch")
    return capsule


def _managed_restart_signal(
    *,
    request: ManagedRestartRequest,
) -> dict[str, Any]:
    return {
        "kind": "managed_restart_request",
        "reason": "managed_backend_restart",
        "message": "managed restart precommit",
        "request": clone_json_value(request.binding),
    }


async def load_managed_restart_request_from_journal_signal(
    signal_data: Mapping[str, Any] | None,
    *,
    unit_of_work: Any | None = None,
) -> dict[str, Any]:
    data = signal_data if isinstance(signal_data, Mapping) else {}
    if str(data.get("event_type") or "").strip() != MANAGED_RESTART_REQUEST_EVENT_TYPE:
        raise ManagedRestartTransitionError("journal signal is not a managed restart request")
    execution_id = _required_text(data.get("execution_id"), field_name="execution_id")
    payload = data.get("payload") if isinstance(data.get("payload"), Mapping) else {}
    payload_data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
    marker = payload_data.get("durable_transition") if isinstance(payload_data.get("durable_transition"), Mapping) else {}
    idempotency_key = _required_text(
        data.get("idempotency_key") or marker.get("idempotency_key"),
        field_name="idempotency_key",
    )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    async with uow.open("execution.managed_restart_request.live_reread") as db:
        row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
            db,
            execution_id=execution_id,
            idempotency_key=idempotency_key,
        )
    if row is None:
        raise DurableTransitionVerificationRequired(
            "managed restart request journal signal has no committed row"
        )
    request = _request_from_committed_row(row)
    validation = await validate_transition_receipt(
        transition_receipt_from_committed_journal_row(row),
        requirement=request.requirement,
        unit_of_work=uow,
        participant_verifiers=_target_lease_participant_verifiers(request),
    )
    if not validation.accepted:
        raise DurableTransitionVerificationRequired(
            f"managed restart request signal validation failed: {validation.reason}"
        )
    return _managed_restart_signal(request=request)


async def recover_committed_managed_restart_requests(
    *,
    execution_id: str,
    lease_owner: str,
    process_generation: str,
    operation_id: str | None = None,
    request_id: str | None = None,
    unit_of_work: Any | None = None,
    max_events: int = 5000,
) -> dict[str, Any] | None:
    execution_id_text = _required_text(execution_id, field_name="execution_id")
    exact_operation_id = (
        _required_text(operation_id, field_name="operation_id")
        if operation_id is not None
        else None
    )
    exact_request_id = (
        _required_text(request_id, field_name="request_id")
        if request_id is not None
        else None
    )
    if (exact_operation_id is None) != (exact_request_id is None):
        raise ManagedRestartTransitionError(
            "operation_id and request_id must be supplied together"
        )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    async with uow.open("execution.managed_restart_request.catch_up") as db:
        if exact_operation_id is not None and exact_request_id is not None:
            exact_key = (
                f"managed-restart-request:{exact_operation_id}:"
                f"{exact_request_id}:{execution_id_text}"
            )
            row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                db,
                execution_id=execution_id_text,
                idempotency_key=exact_key,
            )
            rows = [row] if row is not None else []
        else:
            # No bounded latest-N scan is safe for an active managed operation.
            # The compatibility path therefore queries the exact execution/event
            # identity without truncation and fails closed on ambiguity below.
            result = await db.execute(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.execution_id == execution_id_text,
                    ExecutionEventJournal.event_type
                    == MANAGED_RESTART_REQUEST_EVENT_TYPE,
                )
                .order_by(ExecutionEventJournal.seq.desc())
            )
            rows = list(result.scalars().all())

    current_unacked: list[tuple[Any, ManagedRestartRequest]] = []
    for row in rows:
        request = _request_from_committed_row(row)
        ack_idempotency_key = (
            f"managed-restart-ack:{request.binding['operation_id']}:"
            f"{request.binding['request_id']}:{request.spec.execution_id}"
        )
        async with uow.open("execution.managed_restart_ack.catch_up_check") as db:
            ack_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                db,
                execution_id=execution_id_text,
                idempotency_key=ack_idempotency_key,
            )
        if ack_row is not None:
            continue
        try:
            assert_request_owned_by_process(
                request,
                lease_owner=lease_owner,
                process_generation=process_generation,
            )
        except ManagedRestartTransitionError:
            continue
        current_unacked.append((row, request))

    if not current_unacked:
        return None
    if len(current_unacked) > 1:
        raise DurableTransitionVerificationRequired(
            "multiple unacknowledged managed restart requests target the current lease"
        )

    row, request = current_unacked[0]
    validation = await validate_transition_receipt(
        transition_receipt_from_committed_journal_row(row),
        requirement=request.requirement,
        unit_of_work=uow,
        participant_verifiers=_target_lease_participant_verifiers(request),
    )
    if not validation.accepted:
        raise DurableTransitionVerificationRequired(
            f"managed restart request catch-up validation failed: {validation.reason}"
        )
    return _managed_restart_signal(request=request)


async def commit_managed_restart_request(
    request: ManagedRestartRequest,
    *,
    unit_of_work: Any | None = None,
) -> DurableTransitionReceipt:
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    participant_verifiers = _target_lease_participant_verifiers(request)
    receipt = await commit_transition(
        request.spec,
        unit_of_work=uow,
        pre_journal_participants=_target_lease_pre_journal_participants(request),
        participant_verifiers=participant_verifiers,
    )
    validation = await validate_transition_receipt(
        receipt,
        requirement=request.requirement,
        unit_of_work=uow,
        participant_verifiers=participant_verifiers,
    )
    if not validation.accepted or validation.receipt is None:
        raise DurableTransitionVerificationRequired(
            f"managed restart request validation failed: {validation.reason}"
        )
    return validation.receipt


async def commit_managed_restart_ack(
    *,
    request: ManagedRestartRequest,
    preservation_receipt: Mapping[str, Any],
    lease_owner: str,
    process_generation: str,
    unit_of_work: Any | None = None,
) -> DurableTransitionReceipt:
    assert_request_owned_by_process(
        request,
        lease_owner=lease_owner,
        process_generation=process_generation,
    )
    ack = build_managed_restart_ack(
        request=request,
        preservation_receipt=preservation_receipt,
    )
    uow = unit_of_work or SQLAlchemyOrchestrationUnitOfWork()
    participant_verifiers = _target_lease_participant_verifiers(request)
    receipt = await commit_transition(
        ack.spec,
        unit_of_work=uow,
        pre_journal_participants=_target_lease_pre_journal_participants(request),
        participant_verifiers=participant_verifiers,
    )
    validation = await validate_transition_receipt(
        receipt,
        requirement=ack.requirement,
        unit_of_work=uow,
        participant_verifiers=participant_verifiers,
    )
    if not validation.accepted or validation.receipt is None:
        raise DurableTransitionVerificationRequired(
            f"managed restart ACK validation failed: {validation.reason}"
        )
    return validation.receipt


__all__ = [
    "MANAGED_RESTART_ACK_EVENT_TYPE",
    "MANAGED_RESTART_ACK_TRANSITION_KIND",
    "MANAGED_RESTART_REQUEST_EVENT_TYPE",
    "MANAGED_RESTART_REQUEST_TRANSITION_KIND",
    "MANAGED_RESTART_SOURCE",
    "ManagedRestartAck",
    "ManagedRestartRequest",
    "ManagedRestartTargetLease",
    "ManagedRestartTransitionError",
    "assert_request_owned_by_process",
    "build_managed_restart_ack",
    "build_managed_restart_request",
    "canonical_managed_restart_digest",
    "commit_managed_restart_ack",
    "commit_managed_restart_request",
    "load_managed_restart_request_from_journal_signal",
    "managed_restart_request_from_binding",

    "managed_restart_request_from_committed_row",
    "recover_managed_restart_preservation_receipt",
    "rebuild_runtime_resume_capsule_from_checkpoint",
    "reconstruct_runtime_resume_capsule_from_managed_restart_rows",
    "recover_committed_managed_restart_requests",
    "runtime_continuity_checkpoint_from_committed_row",
    "with_managed_restart_preservation_digests",
]
