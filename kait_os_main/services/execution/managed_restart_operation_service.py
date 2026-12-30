"""Durable lifecycle owner for fleet-wide managed restart operations.

The operation row owns the admission generation and lifecycle fence. Request
aliases and successor component receipts are append-only durable facts. A
caller may advance ordinary lifecycle edges, but only the service's fresh
component aggregate may release the fence as ``completed``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from kait_os_main.db_models.managed_restart_operation import (
    ManagedRestartOperation,
    ManagedRestartRequestAlias,
    ManagedRestartSuccessorComponentEvidence,
)

ACTIVE_MANAGED_RESTART_STATUSES = frozenset(
    {
        "fenced",
        "requesting",
        "awaiting_acks",
        "precommit_verified",
        "dispatching",
        "dispatched",
        "awaiting_successor",
        "verification_required",
    }
)
TERMINAL_MANAGED_RESTART_STATUSES = frozenset({"completed", "failed"})
MANAGED_RESTART_STATUSES = ACTIVE_MANAGED_RESTART_STATUSES | TERMINAL_MANAGED_RESTART_STATUSES

_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "fenced": frozenset({"requesting", "verification_required", "failed"}),
    "requesting": frozenset({"awaiting_acks", "verification_required", "failed"}),
    "awaiting_acks": frozenset({"precommit_verified", "verification_required", "failed"}),
    "precommit_verified": frozenset({"dispatching", "verification_required", "failed"}),
    "dispatching": frozenset({"dispatched", "verification_required", "failed"}),
    "dispatched": frozenset({"awaiting_successor", "verification_required"}),
    "awaiting_successor": frozenset({"verification_required"}),
    "verification_required": frozenset(),
    "completed": frozenset(),
    "failed": frozenset(),
}

_MANIFEST_STATUSES = frozenset(
    {
        "requesting",
        "awaiting_acks",
        "precommit_verified",
        "dispatching",
        "dispatched",
        "awaiting_successor",
        "completed",
    }
)
_REQUEST_STATUSES = frozenset(
    {
        "awaiting_acks",
        "precommit_verified",
        "dispatching",
        "dispatched",
        "awaiting_successor",
        "completed",
    }
)
_DISPATCH_STATUSES = frozenset(
    {"dispatching", "dispatched", "awaiting_successor", "completed"}
)


class ManagedRestartOperationError(RuntimeError):
    """Base error with a stable machine-readable code and bounded detail."""

    def __init__(self, code: str, detail: Mapping[str, Any] | None = None):
        self.code = str(code)
        self.detail = dict(detail or {})
        super().__init__(self.code)


class ManagedRestartIdempotencyConflict(ManagedRestartOperationError):
    pass


class ManagedRestartRequestIdentityConflict(ManagedRestartOperationError):
    pass


class ManagedRestartActiveConflict(ManagedRestartOperationError):
    pass


class ManagedRestartTransitionRejected(ManagedRestartOperationError):
    pass


class ManagedRestartOperationNotFound(ManagedRestartOperationError):
    pass


class ManagedRestartOperationVerificationRequired(ManagedRestartOperationError):
    pass


@dataclass(frozen=True)
class ManagedRestartOperationSnapshot:
    operation_id: UUID
    request_id: UUID
    idempotency_key: str
    request_fingerprint: str
    admission_generation: int
    status: str
    active_slot: int | None
    caller_execution_id: UUID | None
    manifest_payload: Any
    manifest_digest: str | None
    request_digest: str | None
    dispatch_id: UUID | None
    dispatch_binding: Any
    dispatch_binding_digest: str | None
    status_detail: Any
    successor_evidence: Any
    successor_evidence_digest: str | None
    completed_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_model(cls, operation: ManagedRestartOperation) -> ManagedRestartOperationSnapshot:
        return cls(
            operation_id=UUID(str(operation.operation_id)),
            request_id=UUID(str(operation.request_id)),
            idempotency_key=str(operation.idempotency_key),
            request_fingerprint=str(operation.request_fingerprint),
            admission_generation=int(operation.admission_generation),
            status=str(operation.status),
            active_slot=(int(operation.active_slot) if operation.active_slot is not None else None),
            caller_execution_id=(
                UUID(str(operation.caller_execution_id))
                if operation.caller_execution_id is not None
                else None
            ),
            manifest_payload=getattr(operation, "manifest_payload", None),
            manifest_digest=(str(operation.manifest_digest) if operation.manifest_digest else None),
            request_digest=(str(operation.request_digest) if operation.request_digest else None),
            dispatch_id=(
                UUID(str(operation.dispatch_id))
                if getattr(operation, "dispatch_id", None) is not None
                else None
            ),
            dispatch_binding=getattr(operation, "dispatch_binding", None),
            dispatch_binding_digest=(
                str(operation.dispatch_binding_digest)
                if getattr(operation, "dispatch_binding_digest", None)
                else None
            ),
            status_detail=getattr(operation, "status_detail", None),
            successor_evidence=getattr(operation, "successor_evidence", None),
            successor_evidence_digest=(
                str(operation.successor_evidence_digest)
                if operation.successor_evidence_digest
                else None
            ),
            completed_at=getattr(operation, "completed_at", None),
            created_at=getattr(operation, "created_at", None),
            updated_at=getattr(operation, "updated_at", None),
        )


@dataclass(frozen=True)
class ManagedRestartOperationCreateResult:
    operation: ManagedRestartOperationSnapshot
    idempotency_replayed: bool


@dataclass(frozen=True)
class ManagedRestartSuccessorComponentEvidenceSnapshot:
    evidence_id: UUID
    operation_id: UUID
    component: str
    dispatch_id: UUID
    successor_process_generation: UUID
    ready: bool
    evidence_payload: dict[str, Any]
    evidence_digest: str
    observed_at: datetime
    created_at: datetime | None

    @classmethod
    def from_model(
        cls,
        row: ManagedRestartSuccessorComponentEvidence,
    ) -> ManagedRestartSuccessorComponentEvidenceSnapshot:
        payload = getattr(row, "evidence_payload", None)
        return cls(
            evidence_id=UUID(str(row.evidence_id)),
            operation_id=UUID(str(row.operation_id)),
            component=str(row.component),
            dispatch_id=UUID(str(row.dispatch_id)),
            successor_process_generation=UUID(str(row.successor_process_generation)),
            ready=bool(row.ready),
            evidence_payload=(dict(payload) if isinstance(payload, Mapping) else payload),
            evidence_digest=str(row.evidence_digest),
            observed_at=(
                row.observed_at.replace(tzinfo=UTC)
                if row.observed_at.tzinfo is None
                else row.observed_at.astimezone(UTC)
            ),
            created_at=getattr(row, "created_at", None),
        )


def _canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _domain_digest(domain: str, field: str, value: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        _canonical_json({"domain": domain, field: dict(value)}).encode("utf-8")
    ).hexdigest()


def canonical_restart_request_fingerprint(payload: Mapping[str, Any]) -> str:
    """Versioned, domain-separated SHA-256 fingerprint for restart requests."""

    if not isinstance(payload, Mapping):
        raise ValueError("restart request payload must be a mapping")
    return _domain_digest("kait.managed_restart.request.v1", "payload", payload)


def canonical_managed_restart_payload_digest(payload: Mapping[str, Any]) -> str:
    """Digest compatible with the precommit manifest/request payload contract."""

    if not isinstance(payload, Mapping):
        raise ValueError("managed restart payload must be a mapping")
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


MANAGED_RESTART_DISPATCH_SCHEMA_VERSION = 2
MANAGED_RESTART_SUCCESSOR_COMPONENT_PROTOCOL_VERSION = (
    "kait.managed_restart.successor_component.v2"
)
_SAFE_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9._:-]+$")


def canonical_managed_restart_requirement_digest(
    launch_requirements: Mapping[str, Any],
) -> str:
    if not isinstance(launch_requirements, Mapping) or not launch_requirements:
        raise ValueError("launch_requirements must be a non-empty mapping")
    return _domain_digest(
        "kait.managed_restart.launch_requirements.v2",
        "launch_requirements",
        launch_requirements,
    )


def canonical_dispatch_binding_digest(binding: Mapping[str, Any]) -> str:
    if not isinstance(binding, Mapping) or not binding:
        raise ValueError("dispatch binding must be a non-empty mapping")
    return _domain_digest("kait.managed_restart.dispatch.v2", "binding", binding)


def canonical_successor_component_evidence_digest(evidence: Mapping[str, Any]) -> str:
    if not isinstance(evidence, Mapping) or not evidence:
        raise ValueError("successor component evidence must be a non-empty mapping")
    return _domain_digest(
        "kait.managed_restart.successor_component.v2",
        "evidence",
        evidence,
    )


def canonical_successor_evidence_digest(evidence: Mapping[str, Any]) -> str:
    """Domain-separated digest for the service-authored successor aggregate."""

    if not isinstance(evidence, Mapping) or not evidence:
        raise ValueError("successor evidence must be a non-empty mapping")
    return _domain_digest("kait.managed_restart.successor.v2", "evidence", evidence)


def _dialect_name(resource: Any) -> str:
    bind = getattr(resource, "bind", None)
    if bind is None:
        get_bind = getattr(resource, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    if bind is None:
        bind = resource
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").strip().lower()


def _normalize_uuid(value: UUID | str | None, *, field: str, allow_none: bool = False) -> UUID | None:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field} is required")
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{field} must be a UUID") from exc


def _normalize_generation(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("admission_generation must be a positive integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("admission_generation must be a positive integer") from exc
    if normalized <= 0:
        raise ValueError("admission_generation must be a positive integer")
    return normalized


def _normalize_idempotency_key(value: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError("idempotency_key is required")
    if len(normalized) > 160:
        raise ValueError("idempotency_key exceeds 160 characters")
    return normalized


def _normalize_digest(value: str | None, *, field: str, required: bool = False) -> str | None:
    normalized = str(value or "").strip().lower()
    if not normalized:
        if required:
            raise ValueError(f"{field} is required")
        return None
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
    return normalized


def _normalize_text(value: Any, *, field: str, max_length: int | None = None) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field} is required")
    if max_length is not None and len(normalized) > max_length:
        raise ValueError(f"{field} exceeds {max_length} characters")
    return normalized


def _normalize_datetime(value: datetime, *, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{field} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _normalize_mapping(value: Mapping[str, Any] | None, *, field: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be a mapping")
    try:
        return json.loads(_canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must contain valid JSON") from exc


def _normalize_components(values: Sequence[str] | None) -> tuple[str, ...]:
    if values is None or isinstance(values, (str, bytes)):
        raise ValueError("required_components must be a non-empty sequence")
    original = tuple(values)
    normalized = tuple(
        sorted(
            {
                _normalize_text(value, field="component", max_length=120)
                for value in original
            }
        )
    )
    if not normalized:
        raise ValueError("required_components must be a non-empty sequence")
    if len(normalized) != len(original):
        raise ValueError("required_components must be unique")
    return normalized


def _normalize_canonical_uuid(value: Any, *, field: str) -> UUID:
    normalized = _normalize_uuid(value, field=field)
    assert normalized is not None
    if normalized.int == 0 or str(value) != str(normalized):
        raise ValueError(f"{field} must be a canonical non-zero UUID")
    return normalized


def _normalize_safe_identifier(value: Any, *, field: str, max_length: int) -> str:
    normalized = _normalize_text(value, field=field, max_length=max_length)
    if _SAFE_IDENTIFIER_PATTERN.fullmatch(normalized) is None:
        raise ValueError(f"{field} has an invalid format")
    return normalized


def _normalize_count(value: Any, *, field: str, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if value < 0 or (value == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be a {qualifier} integer")
    return value


def _expected_required_components(
    *,
    graph_worker_count: int,
    memory_worker_count: int,
) -> tuple[str, ...]:
    return tuple(
        sorted(
            ("backend", "launcher")
            + tuple(
                f"graph_worker:{index}"
                for index in range(1, graph_worker_count + 1)
            )
            + tuple(
                f"memory_worker:{index}"
                for index in range(1, memory_worker_count + 1)
            )
        )
    )


def _normalize_launch_requirements(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("launch_requirements must be a mapping")
    normalized = _normalize_mapping(value, field="launch_requirements")
    assert normalized is not None
    if set(normalized) != {
        "launch_profile",
        "graph_worker",
        "memory_worker",
        "required_components",
    }:
        raise ValueError("launch_requirements fields are invalid")
    launch_profile = _normalize_text(
        normalized.get("launch_profile"),
        field="launch_profile",
        max_length=32,
    )
    if launch_profile not in {"Development", "Production"}:
        raise ValueError("launch_profile is invalid")

    topology: dict[str, dict[str, int]] = {}
    for role, allow_zero in (("graph_worker", False), ("memory_worker", True)):
        raw = normalized.get(role)
        if not isinstance(raw, Mapping) or set(raw) != {"count", "max_jobs"}:
            raise ValueError(f"launch_requirements {role} topology is invalid")
        count = _normalize_count(
            raw.get("count"),
            field=f"{role}.count",
            allow_zero=allow_zero,
        )
        max_jobs = _normalize_count(
            raw.get("max_jobs"),
            field=f"{role}.max_jobs",
        )
        topology[role] = {"count": count, "max_jobs": max_jobs}

    components = _normalize_components(normalized.get("required_components"))
    expected_components = _expected_required_components(
        graph_worker_count=topology["graph_worker"]["count"],
        memory_worker_count=topology["memory_worker"]["count"],
    )
    if components != expected_components:
        raise ValueError("launch_requirements required_components/topology mismatch")
    if normalized.get("required_components") != list(components):
        raise ValueError("launch_requirements required_components must be sorted")
    return {
        "launch_profile": launch_profile,
        "graph_worker": topology["graph_worker"],
        "memory_worker": topology["memory_worker"],
        "required_components": list(components),
    }


def _expected_component_role(
    component: str,
    *,
    launch_requirements: Mapping[str, Any],
) -> tuple[str, int, int]:
    if component in {"backend", "launcher"}:
        return component, 1, 1
    for role in ("graph_worker", "memory_worker"):
        prefix = f"{role}:"
        if component.startswith(prefix):
            suffix = component[len(prefix) :]
            if not suffix.isdigit():
                break
            index = int(suffix)
            count = int(launch_requirements[role]["count"])
            if index <= 0 or index > count:
                break
            return role, index, count
    raise ValueError("successor component does not match launch topology")


def _validate_successor_component_detail(
    *,
    component: str,
    detail: Any,
    binding: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(detail, Mapping):
        raise ValueError("successor component evidence detail must be a mapping")
    normalized = _normalize_mapping(detail, field="detail")
    assert normalized is not None
    expected_fields = {
        "protocol_version",
        "launcher_run_id",
        "launcher_generation",
        "challenge",
        "requirement_digest",
        "expected_schema_revision",
        "current_schema_revision",
        "role",
        "role_index",
        "role_count",
        "pid",
        "actual_process_generation",
    }
    if set(normalized) != expected_fields:
        raise ValueError("successor component evidence detail fields are invalid")
    if normalized.get("protocol_version") != MANAGED_RESTART_SUCCESSOR_COMPONENT_PROTOCOL_VERSION:
        raise ValueError("successor component protocol_version mismatch")
    for field in (
        "launcher_run_id",
        "challenge",
        "requirement_digest",
        "expected_schema_revision",
    ):
        if normalized.get(field) != binding.get(field):
            raise ValueError(f"successor component {field} mismatch")
    if normalized.get("current_schema_revision") != binding.get("expected_schema_revision"):
        raise ValueError("successor component current_schema_revision mismatch")
    launcher_generation = _normalize_canonical_uuid(
        normalized.get("launcher_generation"),
        field="launcher_generation",
    )
    if str(launcher_generation) != binding.get("successor_process_generation"):
        raise ValueError("successor component launcher_generation mismatch")
    _normalize_canonical_uuid(
        normalized.get("actual_process_generation"),
        field="actual_process_generation",
    )
    pid = normalized.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("successor component pid must be a positive integer")
    role, role_index, role_count = _expected_component_role(
        component,
        launch_requirements=binding["launch_requirements"],
    )
    if normalized.get("role") != role:
        raise ValueError("successor component role mismatch")
    if normalized.get("role_index") != role_index:
        raise ValueError("successor component role_index mismatch")
    if normalized.get("role_count") != role_count:
        raise ValueError("successor component role_count mismatch")
    return normalized


POST_LAUNCHER_COMPLETION_UNVERIFIED_REASON = "managed_restart_post_launcher_completion_unverified"


def is_post_launcher_recovery(operation: ManagedRestartOperationSnapshot) -> bool:
    """True only for the identity-bound diagnostic written after the native launcher ran.

    The successor cohort may still record component evidence and complete the
    operation in this state; every other ``verification_required`` stays closed.
    """

    return (
        operation.status == "verification_required"
        and isinstance(operation.status_detail, Mapping)
        and operation.status_detail.get("reason") == POST_LAUNCHER_COMPLETION_UNVERIFIED_REASON
        and operation.status_detail.get("launcher_invoked") is True
    )


def _operation_detail(operation: ManagedRestartOperationSnapshot) -> dict[str, Any]:
    return {
        "operation_id": str(operation.operation_id),
        "request_id": str(operation.request_id),
        "admission_generation": operation.admission_generation,
        "status": operation.status,
    }


def build_managed_restart_dispatch_binding(
    *,
    operation: ManagedRestartOperationSnapshot,
    dispatch_id: UUID | str,
    challenge: str,
    predecessor_process_generation: UUID | str,
    successor_process_generation: UUID | str,
    expected_schema_revision: str,
    launcher_run_id: str,
    launch_profile: str,
    graph_worker_count: int,
    graph_worker_max_jobs: int,
    memory_worker_count: int,
    memory_worker_max_jobs: int,
    required_components: Sequence[str],
) -> dict[str, Any]:
    normalized_dispatch_id = _normalize_canonical_uuid(
        dispatch_id, field="dispatch_id"
    )
    normalized_predecessor = _normalize_canonical_uuid(
        predecessor_process_generation,
        field="predecessor_process_generation",
    )
    normalized_successor = _normalize_canonical_uuid(
        successor_process_generation,
        field="successor_process_generation",
    )
    if normalized_predecessor == normalized_successor:
        raise ValueError("predecessor and successor process generations must differ")
    normalized_challenge = _normalize_safe_identifier(
        challenge, field="challenge", max_length=512
    )
    normalized_revision = _normalize_safe_identifier(
        expected_schema_revision,
        field="expected_schema_revision",
        max_length=160,
    )
    normalized_run_id = _normalize_safe_identifier(
        launcher_run_id, field="launcher_run_id", max_length=160
    )
    components = _normalize_components(required_components)
    launch_requirements = _normalize_launch_requirements(
        {
            "launch_profile": launch_profile,
            "graph_worker": {
                "count": graph_worker_count,
                "max_jobs": graph_worker_max_jobs,
            },
            "memory_worker": {
                "count": memory_worker_count,
                "max_jobs": memory_worker_max_jobs,
            },
            "required_components": list(components),
        }
    )
    if operation.manifest_digest is None or operation.request_digest is None:
        raise ValueError("manifest and request digests are required before dispatch")
    return {
        "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
        "operation_id": str(operation.operation_id),
        "request_id": str(operation.request_id),
        "admission_generation": operation.admission_generation,
        "request_fingerprint": operation.request_fingerprint,
        "manifest_digest": operation.manifest_digest,
        "request_digest": operation.request_digest,
        "dispatch_id": str(normalized_dispatch_id),
        "challenge": normalized_challenge,
        "predecessor_process_generation": str(normalized_predecessor),
        "successor_process_generation": str(normalized_successor),
        "requirement_digest": canonical_managed_restart_requirement_digest(
            launch_requirements
        ),
        "expected_schema_revision": normalized_revision,
        "launcher_run_id": normalized_run_id,
        "launch_requirements": launch_requirements,
    }


def _validate_manifest_payload(
    operation: ManagedRestartOperationSnapshot,
    payload: Any,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("manifest_payload must be a mapping")
    normalized = _normalize_mapping(payload, field="manifest_payload")
    assert normalized is not None
    if set(normalized) != {
        "schema_version",
        "operation_id",
        "request_id",
        "admission_generation",
        "caller_execution_id",
        "members",
    }:
        raise ValueError("manifest_payload fields are invalid")
    expected_identity = {
        "schema_version": 1,
        "operation_id": str(operation.operation_id),
        "request_id": str(operation.request_id),
        "admission_generation": operation.admission_generation,
        "caller_execution_id": (
            str(operation.caller_execution_id)
            if operation.caller_execution_id is not None
            else None
        ),
    }
    for field, expected in expected_identity.items():
        if normalized.get(field) != expected:
            raise ValueError(f"manifest_payload {field} mismatch")
    members = normalized.get("members")
    if not isinstance(members, list):
        raise ValueError("manifest_payload members must be a list")
    seen: set[str] = set()
    previous: str | None = None
    for member in members:
        if not isinstance(member, Mapping) or set(member) != {
            "execution_id",
            "lease_owner",
            "process_generation",
            "inventory_journal_tail_seq",
        }:
            raise ValueError("manifest member fields are invalid")
        execution_id = _normalize_text(member.get("execution_id"), field="member execution_id")
        _normalize_text(member.get("lease_owner"), field="member lease_owner")
        _normalize_uuid(member.get("process_generation"), field="member process_generation")
        tail_seq = member.get("inventory_journal_tail_seq")
        if isinstance(tail_seq, bool) or not isinstance(tail_seq, int) or tail_seq < 0:
            raise ValueError("manifest member inventory_journal_tail_seq is invalid")
        if execution_id in seen:
            raise ValueError("manifest member execution_id is duplicated")
        if previous is not None and execution_id <= previous:
            raise ValueError("manifest members must be sorted by execution_id")
        seen.add(execution_id)
        previous = execution_id
    return normalized


def _validate_dispatch_binding(
    operation: ManagedRestartOperationSnapshot,
    binding: Any,
) -> dict[str, Any]:
    if not isinstance(binding, Mapping):
        raise ValueError("dispatch_binding must be a mapping")
    normalized = _normalize_mapping(binding, field="dispatch_binding")
    assert normalized is not None
    if set(normalized) != {
        "schema_version",
        "operation_id",
        "request_id",
        "admission_generation",
        "request_fingerprint",
        "manifest_digest",
        "request_digest",
        "dispatch_id",
        "challenge",
        "predecessor_process_generation",
        "successor_process_generation",
        "requirement_digest",
        "expected_schema_revision",
        "launcher_run_id",
        "launch_requirements",
    }:
        raise ValueError("dispatch_binding fields are invalid")
    expected = {
        "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
        "operation_id": str(operation.operation_id),
        "request_id": str(operation.request_id),
        "admission_generation": operation.admission_generation,
        "request_fingerprint": operation.request_fingerprint,
        "manifest_digest": operation.manifest_digest,
        "request_digest": operation.request_digest,
        "dispatch_id": str(operation.dispatch_id) if operation.dispatch_id else None,
    }
    for field, value in expected.items():
        if normalized.get(field) != value:
            raise ValueError(f"dispatch_binding {field} mismatch")
    predecessor = _normalize_canonical_uuid(
        normalized.get("predecessor_process_generation"),
        field="predecessor_process_generation",
    )
    successor = _normalize_canonical_uuid(
        normalized.get("successor_process_generation"),
        field="successor_process_generation",
    )
    if predecessor == successor:
        raise ValueError("dispatch_binding process generations must differ")
    _normalize_safe_identifier(
        normalized.get("challenge"), field="challenge", max_length=512
    )
    _normalize_safe_identifier(
        normalized.get("expected_schema_revision"),
        field="expected_schema_revision",
        max_length=160,
    )
    _normalize_safe_identifier(
        normalized.get("launcher_run_id"),
        field="launcher_run_id",
        max_length=160,
    )
    launch_requirements = _normalize_launch_requirements(
        normalized.get("launch_requirements")
    )
    if normalized.get("launch_requirements") != launch_requirements:
        raise ValueError("dispatch_binding launch_requirements are not canonical")
    requirement_digest = _normalize_digest(
        normalized.get("requirement_digest"),
        field="requirement_digest",
        required=True,
    )
    if requirement_digest != canonical_managed_restart_requirement_digest(
        launch_requirements
    ):
        raise ValueError("dispatch_binding requirement digest mismatch")
    return normalized


def _validate_successor_aggregate(
    operation: ManagedRestartOperationSnapshot,
    evidence: Any,
) -> dict[str, Any]:
    if not isinstance(evidence, Mapping):
        raise ValueError("successor_evidence must be a mapping")
    normalized = _normalize_mapping(evidence, field="successor_evidence")
    assert normalized is not None
    if set(normalized) != {
        "schema_version",
        "operation_id",
        "request_id",
        "admission_generation",
        "request_fingerprint",
        "manifest_digest",
        "request_digest",
        "dispatch_id",
        "dispatch_binding_digest",
        "challenge",
        "predecessor_process_generation",
        "successor_process_generation",
        "requirement_digest",
        "expected_schema_revision",
        "launcher_run_id",
        "launch_requirements",
        "component_receipts",
        "ready",
    }:
        raise ValueError("successor_evidence fields are invalid")
    binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
    expected = {
        "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
        "operation_id": str(operation.operation_id),
        "request_id": str(operation.request_id),
        "admission_generation": operation.admission_generation,
        "request_fingerprint": operation.request_fingerprint,
        "manifest_digest": operation.manifest_digest,
        "request_digest": operation.request_digest,
        "dispatch_id": str(operation.dispatch_id) if operation.dispatch_id else None,
        "dispatch_binding_digest": operation.dispatch_binding_digest,
        "challenge": binding["challenge"],
        "predecessor_process_generation": binding[
            "predecessor_process_generation"
        ],
        "successor_process_generation": binding["successor_process_generation"],
        "requirement_digest": binding["requirement_digest"],
        "expected_schema_revision": binding["expected_schema_revision"],
        "launcher_run_id": binding["launcher_run_id"],
        "launch_requirements": binding["launch_requirements"],
        "ready": True,
    }
    for field, value in expected.items():
        if normalized.get(field) != value:
            raise ValueError(f"successor_evidence {field} mismatch")
    required = tuple(binding["launch_requirements"]["required_components"] )
    receipts = normalized.get("component_receipts")
    if not isinstance(receipts, Mapping) or set(receipts) != set(required):
        raise ValueError("successor_evidence component receipt set mismatch")
    for component, receipt in receipts.items():
        if not isinstance(receipt, Mapping) or set(receipt) != {
            "evidence_id",
            "evidence_digest",
            "observed_at",
            "actual_process_generation",
        }:
            raise ValueError(f"successor component receipt {component} is invalid")
        _normalize_uuid(receipt.get("evidence_id"), field="evidence_id")
        _normalize_digest(
            receipt.get("evidence_digest"),
            field="evidence_digest",
            required=True,
        )
        _normalize_canonical_uuid(
            receipt.get("actual_process_generation"),
            field="actual_process_generation",
        )
        try:
            parsed = datetime.fromisoformat(str(receipt.get("observed_at") or ""))
        except ValueError as exc:
            raise ValueError("successor component observed_at is invalid") from exc
        _normalize_datetime(parsed, field="observed_at")
    return normalized


def validate_managed_restart_operation_snapshot(
    operation: ManagedRestartOperationSnapshot,
) -> None:
    """Central lifecycle row-shape validator used for reads and candidate writes."""

    _normalize_digest(operation.request_fingerprint, field="request_fingerprint", required=True)
    _normalize_idempotency_key(operation.idempotency_key)
    if operation.admission_generation <= 0:
        raise ValueError("admission_generation must be positive")
    if operation.status not in MANAGED_RESTART_STATUSES:
        raise ValueError("managed restart status is unknown")
    if operation.status_detail is not None:
        _normalize_mapping(operation.status_detail, field="status_detail")

    is_active = operation.status in ACTIVE_MANAGED_RESTART_STATUSES
    if (operation.active_slot == 1) != is_active:
        raise ValueError("managed restart status/active_slot coupling is invalid")
    if is_active and operation.completed_at is not None:
        raise ValueError("active managed restart cannot have completed_at")
    if operation.status in TERMINAL_MANAGED_RESTART_STATUSES and operation.completed_at is None:
        raise ValueError("terminal managed restart requires completed_at")

    manifest_present = operation.manifest_payload is not None or operation.manifest_digest is not None
    request_present = operation.request_digest is not None
    dispatch_present = any(
        value is not None
        for value in (
            operation.dispatch_id,
            operation.dispatch_binding,
            operation.dispatch_binding_digest,
        )
    )
    successor_present = operation.successor_evidence is not None or operation.successor_evidence_digest is not None

    strict_status = operation.status not in {"verification_required", "failed"}
    if strict_status and (operation.status in _MANIFEST_STATUSES) != manifest_present:
        raise ValueError("manifest fields are missing or premature")
    if strict_status and (operation.status in _REQUEST_STATUSES) != request_present:
        raise ValueError("request_digest is missing or premature")
    if strict_status and (operation.status in _DISPATCH_STATUSES) != dispatch_present:
        raise ValueError("dispatch fields are missing or premature")
    if strict_status and (operation.status == "completed") != successor_present:
        raise ValueError("successor fields are missing or premature")

    if manifest_present:
        if operation.manifest_payload is None or operation.manifest_digest is None:
            raise ValueError("manifest payload and digest must be stored together")
        manifest = _validate_manifest_payload(operation, operation.manifest_payload)
        digest = _normalize_digest(operation.manifest_digest, field="manifest_digest", required=True)
        if canonical_managed_restart_payload_digest(manifest) != digest:
            raise ValueError("manifest digest mismatch")
    if request_present:
        request_digest = _normalize_digest(operation.request_digest, field="request_digest", required=True)
        if not manifest_present:
            raise ValueError("request_digest requires manifest")
        expected_request = canonical_managed_restart_payload_digest(
            {**dict(operation.manifest_payload), "manifest_digest": operation.manifest_digest}
        )
        if request_digest != expected_request:
            raise ValueError("request digest mismatch")
    if dispatch_present:
        if (
            operation.dispatch_id is None
            or operation.dispatch_binding is None
            or operation.dispatch_binding_digest is None
        ):
            raise ValueError("dispatch fields must be stored together")
        binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
        digest = _normalize_digest(
            operation.dispatch_binding_digest,
            field="dispatch_binding_digest",
            required=True,
        )
        if canonical_dispatch_binding_digest(binding) != digest:
            raise ValueError("dispatch binding digest mismatch")
    if successor_present:
        if operation.status != "completed":
            raise ValueError("successor evidence is premature")
        if not operation.successor_evidence or not operation.successor_evidence_digest:
            raise ValueError("completed managed restart requires successor evidence")
        evidence = _validate_successor_aggregate(operation, operation.successor_evidence)
        expected = canonical_successor_evidence_digest(evidence)
        if expected != operation.successor_evidence_digest:
            raise ValueError("successor evidence digest mismatch")


class ManagedRestartOperationService:
    """Create, transition, and freshly verify durable restart state."""

    def __init__(self, *, session_factory: Any = None):
        if session_factory is None:
            from kait_os_main.db_models.database import AsyncSessionLocal

            session_factory = AsyncSessionLocal
        self._session_factory = session_factory

    async def _begin_serialized_write(self, db: Any) -> None:
        if _dialect_name(db) == "sqlite":
            await db.execute(text("BEGIN IMMEDIATE"))

    @staticmethod
    def _identity_query(*, operation_id: UUID, for_update: bool = False):
        statement = select(ManagedRestartOperation).where(
            ManagedRestartOperation.operation_id == operation_id
        )
        if for_update:
            statement = statement.with_for_update()
        return statement.limit(2)

    @staticmethod
    def _key_query(*, idempotency_key: str, for_update: bool = False):
        statement = select(ManagedRestartOperation).where(
            ManagedRestartOperation.idempotency_key == idempotency_key
        )
        if for_update:
            statement = statement.with_for_update()
        return statement.limit(2)

    @staticmethod
    def _primary_request_query(*, request_id: UUID, for_update: bool = False):
        statement = select(ManagedRestartOperation).where(
            ManagedRestartOperation.request_id == request_id
        )
        if for_update:
            statement = statement.with_for_update()
        return statement.limit(2)

    @staticmethod
    def _alias_query(*, request_id: UUID, for_update: bool = False):
        statement = select(ManagedRestartRequestAlias).where(
            ManagedRestartRequestAlias.request_id == request_id
        )
        if for_update:
            statement = statement.with_for_update()
        return statement.limit(2)

    @staticmethod
    async def _rows(db: Any, statement: Any) -> list[Any]:
        result = await db.execute(statement)
        return list(result.scalars().all())

    @staticmethod
    async def _active_rows(db: Any, *, for_update: bool = False) -> list[ManagedRestartOperation]:
        statement = select(ManagedRestartOperation).where(
            ManagedRestartOperation.active_slot == 1
        )
        if for_update:
            statement = statement.with_for_update()
        return await ManagedRestartOperationService._rows(db, statement.limit(2))

    @staticmethod
    def _snapshot(operation: ManagedRestartOperation) -> ManagedRestartOperationSnapshot:
        try:
            snapshot = ManagedRestartOperationSnapshot.from_model(operation)
            validate_managed_restart_operation_snapshot(snapshot)
            return snapshot
        except ManagedRestartOperationError:
            raise
        except Exception as exc:
            detail: dict[str, Any] = {"error": str(exc) or exc.__class__.__name__}
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_invalid",
                detail,
            ) from exc

    async def _operation_for_alias(self, db: Any, alias: ManagedRestartRequestAlias) -> ManagedRestartOperation:
        rows = await self._rows(
            db,
            self._identity_query(operation_id=UUID(str(alias.operation_id))),
        )
        if len(rows) != 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_request_alias_target_invalid",
                {"request_id": str(alias.request_id), "row_count": len(rows)},
            )
        return rows[0]

    async def _resolve_admission(
        self,
        db: Any,
        *,
        request_id: UUID,
        idempotency_key: str,
        request_fingerprint: str,
        for_update: bool,
        bind_alias: bool,
    ) -> ManagedRestartOperationCreateResult | None:
        aliases = await self._rows(
            db,
            self._alias_query(request_id=request_id, for_update=for_update),
        )
        key_rows = await self._rows(
            db,
            self._key_query(idempotency_key=idempotency_key, for_update=for_update),
        )
        primary_rows = await self._rows(
            db,
            self._primary_request_query(request_id=request_id, for_update=for_update),
        )
        if len(aliases) > 1 or len(key_rows) > 1 or len(primary_rows) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_identity_ambiguous",
                {"request_id": str(request_id), "idempotency_key": idempotency_key},
            )
        alias_operation = await self._operation_for_alias(db, aliases[0]) if aliases else None
        key_operation = key_rows[0] if key_rows else None
        primary_operation = primary_rows[0] if primary_rows else None
        identities = [row for row in (alias_operation, key_operation, primary_operation) if row is not None]
        operation_ids = {UUID(str(row.operation_id)) for row in identities}
        if len(operation_ids) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_split_identity",
                {"request_id": str(request_id), "idempotency_key": idempotency_key},
            )
        existing = identities[0] if identities else None
        if existing is None:
            return None
        snapshot = self._snapshot(existing)
        if alias_operation is not None or primary_operation is not None:
            if snapshot.idempotency_key != idempotency_key:
                raise ManagedRestartRequestIdentityConflict(
                    "managed_restart_request_id_conflict",
                    {
                        **_operation_detail(snapshot),
                        "requested_idempotency_key": idempotency_key,
                        "requested_request_fingerprint": request_fingerprint,
                    },
                )
        if key_operation is not None:
            if snapshot.request_fingerprint != request_fingerprint:
                raise ManagedRestartIdempotencyConflict(
                    "managed_restart_idempotency_conflict",
                    {
                        **_operation_detail(snapshot),
                        "existing_request_fingerprint": snapshot.request_fingerprint,
                        "requested_request_fingerprint": request_fingerprint,
                    },
                )
            if not aliases and bind_alias:
                db.add(
                    ManagedRestartRequestAlias(
                        request_id=request_id,
                        operation_id=snapshot.operation_id,
                    )
                )
                await db.flush()
            return ManagedRestartOperationCreateResult(
                operation=snapshot,
                idempotency_replayed=True,
            )
        raise ManagedRestartRequestIdentityConflict(
            "managed_restart_request_id_conflict",
            {
                **_operation_detail(snapshot),
                "requested_idempotency_key": idempotency_key,
                "requested_request_fingerprint": request_fingerprint,
            },
        )

    async def _fresh_snapshot(self, *, operation_id: UUID) -> ManagedRestartOperationSnapshot:
        try:
            async with self._session_factory() as db:
                rows = await self._rows(db, self._identity_query(operation_id=operation_id))
                active_rows = await self._active_rows(db)
        except ManagedRestartOperationError:
            raise
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_fresh_read_failed",
                {"operation_id": str(operation_id), "error": str(exc) or exc.__class__.__name__},
            ) from exc
        if len(rows) != 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_cardinality_invalid",
                {"operation_id": str(operation_id), "row_count": len(rows)},
            )
        if len(active_rows) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_active_operation_ambiguous",
                {"active_row_count": len(active_rows)},
            )
        return self._snapshot(rows[0])

    async def _fresh_alias_operation_id(self, *, request_id: UUID) -> UUID | None:
        async with self._session_factory() as db:
            aliases = await self._rows(db, self._alias_query(request_id=request_id))
        if len(aliases) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_request_alias_ambiguous",
                {"request_id": str(request_id), "row_count": len(aliases)},
            )
        return UUID(str(aliases[0].operation_id)) if aliases else None

    async def _resolve_create_race(
        self,
        *,
        request_id: UUID,
        idempotency_key: str,
        request_fingerprint: str,
        cause: BaseException,
    ) -> ManagedRestartOperationCreateResult:
        try:
            async with self._session_factory() as db:
                await self._begin_serialized_write(db)
                replay = await self._resolve_admission(
                    db,
                    request_id=request_id,
                    idempotency_key=idempotency_key,
                    request_fingerprint=request_fingerprint,
                    for_update=_dialect_name(db) in {"postgresql", "postgres"},
                    bind_alias=True,
                )
                if replay is not None:
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        alias_operation_id = await self._fresh_alias_operation_id(request_id=request_id)
                        if alias_operation_id != replay.operation.operation_id:
                            raise ManagedRestartOperationVerificationRequired(
                                "managed_restart_request_alias_commit_unverified",
                                {"request_id": str(request_id)},
                            ) from commit_exc
                    return replay
                active_rows = await self._active_rows(db)
                active_snapshot = self._snapshot(active_rows[0]) if len(active_rows) == 1 else None
                await db.rollback()
                if len(active_rows) > 1:
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_active_operation_ambiguous",
                        {"active_row_count": len(active_rows)},
                    )
                if active_snapshot is not None:
                    raise ManagedRestartActiveConflict(
                        "managed_restart_active_operation_conflict",
                        _operation_detail(active_snapshot),
                    )
        except ManagedRestartOperationError:
            raise
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_race_resolution_failed",
                {"error": str(exc) or exc.__class__.__name__},
            ) from exc
        raise ManagedRestartOperationVerificationRequired(
            "managed_restart_operation_commit_unverified",
            {"error": str(cause) or cause.__class__.__name__},
        ) from cause

    async def _reconcile_create_commit_unknown(
        self,
        *,
        operation_id: UUID,
        request_id: UUID,
        idempotency_key: str,
        request_fingerprint: str,
        admission_generation: int,
        caller_execution_id: UUID | None,
        status_detail: dict[str, Any] | None,
        cause: BaseException,
    ) -> ManagedRestartOperationCreateResult:
        try:
            fresh = await self._fresh_snapshot(operation_id=operation_id)
            alias_operation_id = await self._fresh_alias_operation_id(request_id=request_id)
        except Exception as exc:
            if isinstance(exc, ManagedRestartOperationError):
                raise
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_create_commit_reconciliation_failed",
                {"operation_id": str(operation_id), "error": str(exc) or exc.__class__.__name__},
            ) from exc
        exact = (
            fresh.operation_id == operation_id
            and fresh.request_id == request_id
            and fresh.idempotency_key == idempotency_key
            and fresh.request_fingerprint == request_fingerprint
            and fresh.admission_generation == admission_generation
            and fresh.status == "fenced"
            and fresh.active_slot == 1
            and fresh.caller_execution_id == caller_execution_id
            and fresh.status_detail == status_detail
            and alias_operation_id == operation_id
        )
        if exact:
            return ManagedRestartOperationCreateResult(operation=fresh, idempotency_replayed=False)
        raise ManagedRestartOperationVerificationRequired(
            "managed_restart_operation_create_commit_unverified",
            {"operation_id": str(operation_id), "commit_error": str(cause) or cause.__class__.__name__},
        ) from cause

    async def create_or_replay_fence(
        self,
        *,
        request_id: UUID | str,
        idempotency_key: str,
        request_fingerprint: str,
        caller_execution_id: UUID | str | None = None,
        operation_id: UUID | str | None = None,
        status_detail: Mapping[str, Any] | None = None,
    ) -> ManagedRestartOperationCreateResult:
        normalized_request_id = _normalize_uuid(request_id, field="request_id")
        normalized_key = _normalize_idempotency_key(idempotency_key)
        normalized_fingerprint = _normalize_digest(request_fingerprint, field="request_fingerprint", required=True)
        normalized_operation_id = _normalize_uuid(operation_id or uuid4(), field="operation_id")
        normalized_caller = _normalize_uuid(caller_execution_id, field="caller_execution_id", allow_none=True)
        normalized_detail = _normalize_mapping(status_detail, field="status_detail")
        assert normalized_request_id is not None
        assert normalized_fingerprint is not None
        assert normalized_operation_id is not None

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    replay = await self._resolve_admission(
                        db,
                        request_id=normalized_request_id,
                        idempotency_key=normalized_key,
                        request_fingerprint=normalized_fingerprint,
                        for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        bind_alias=True,
                    )
                    if replay is not None:
                        try:
                            await db.commit()
                        except Exception as commit_exc:
                            await db.rollback()
                            alias_operation_id = await self._fresh_alias_operation_id(
                                request_id=normalized_request_id
                            )
                            if alias_operation_id != replay.operation.operation_id:
                                raise ManagedRestartOperationVerificationRequired(
                                    "managed_restart_request_alias_commit_unverified",
                                    {"request_id": str(normalized_request_id)},
                                ) from commit_exc
                        return replay

                    active_rows = await self._active_rows(
                        db,
                        for_update=_dialect_name(db) in {"postgresql", "postgres"},
                    )
                    if len(active_rows) > 1:
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_active_operation_ambiguous",
                            {"active_row_count": len(active_rows)},
                        )
                    if active_rows:
                        raise ManagedRestartActiveConflict(
                            "managed_restart_active_operation_conflict",
                            _operation_detail(self._snapshot(active_rows[0])),
                        )
                    operation = ManagedRestartOperation(
                        operation_id=normalized_operation_id,
                        request_id=normalized_request_id,
                        idempotency_key=normalized_key,
                        request_fingerprint=normalized_fingerprint,
                        status="fenced",
                        active_slot=1,
                        caller_execution_id=normalized_caller,
                        status_detail=normalized_detail,
                    )
                    db.add(operation)
                    await db.flush()
                    expected_generation = int(operation.admission_generation)
                    db.add(
                        ManagedRestartRequestAlias(
                            request_id=normalized_request_id,
                            operation_id=normalized_operation_id,
                        )
                    )
                    await db.flush()
                    candidate = ManagedRestartOperationSnapshot.from_model(operation)
                    validate_managed_restart_operation_snapshot(candidate)
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_create_commit_unknown(
                            operation_id=normalized_operation_id,
                            request_id=normalized_request_id,
                            idempotency_key=normalized_key,
                            request_fingerprint=normalized_fingerprint,
                            admission_generation=expected_generation,
                            caller_execution_id=normalized_caller,
                            status_detail=normalized_detail,
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    return await self._resolve_create_race(
                        request_id=normalized_request_id,
                        idempotency_key=normalized_key,
                        request_fingerprint=normalized_fingerprint,
                        cause=exc,
                    )
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_operation_create_failed",
                        {"error": str(exc) or exc.__class__.__name__},
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        alias_operation_id = await self._fresh_alias_operation_id(request_id=normalized_request_id)
        if (
            fresh.request_id != normalized_request_id
            or fresh.idempotency_key != normalized_key
            or fresh.request_fingerprint != normalized_fingerprint
            or fresh.admission_generation != expected_generation
            or fresh.status != "fenced"
            or fresh.active_slot != 1
            or alias_operation_id != normalized_operation_id
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_create_verification_mismatch",
                _operation_detail(fresh),
            )
        return ManagedRestartOperationCreateResult(operation=fresh, idempotency_replayed=False)

    async def get_operation(self, *, operation_id: UUID | str) -> ManagedRestartOperationSnapshot:
        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        assert normalized_operation_id is not None
        try:
            async with self._session_factory() as db:
                rows = await self._rows(db, self._identity_query(operation_id=normalized_operation_id))
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_read_failed",
                {"operation_id": str(normalized_operation_id), "error": str(exc) or exc.__class__.__name__},
            ) from exc
        if not rows:
            raise ManagedRestartOperationNotFound(
                "managed_restart_operation_not_found",
                {"operation_id": str(normalized_operation_id)},
            )
        if len(rows) != 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_cardinality_invalid",
                {"operation_id": str(normalized_operation_id), "row_count": len(rows)},
            )
        return self._snapshot(rows[0])

    async def get_caller_resume_status(self, *, operation: ManagedRestartOperationSnapshot) -> dict[str, Any]:
        """Read caller recovery separately from component completion; never admit work."""
        from kait_os_main.db_models.execution_state import ExecutionState

        caller_id = operation.caller_execution_id
        if caller_id is None:
            return {"status": "not_requested"}
        result: dict[str, Any] = {"status": "unavailable", "caller_execution_id": str(caller_id)}
        columns = (
            ExecutionState.execution_id, ExecutionState.session_id, ExecutionState.ai_instance_id,
            ExecutionState.user_id, ExecutionState.status, ExecutionState.recovery_disposition,
            ExecutionState.recovery_source_execution_id, ExecutionState.error_info,
        )
        async with self._session_factory() as db:
            source = (await db.execute(select(*columns).where(
                ExecutionState.execution_id == caller_id,
            ))).mappings().one_or_none()
            if source is None:
                return {**result, "reason": "caller_state_missing"}
            result["caller_status"] = source["status"]
            disposition = source["recovery_disposition"]
            if not disposition:
                return {**result, "status": "pending" if source["status"] in {"pending", "running"} else "unavailable"}
            info = source["error_info"] if isinstance(source["error_info"], dict) else {}
            capsule = info.get("runtime_resume_capsule")
            if not isinstance(capsule, dict) or str(capsule.get("managed_restart_operation_id")) != str(operation.operation_id):
                return {**result, "reason": "caller_recovery_operation_unverified"}
            result["recovery_disposition"] = disposition
            for key in ("unresolved_tool", "unknown_tool"):
                barriers = info.get(key + "_barriers")
                if isinstance(barriers, list):
                    result[key + "_count"] = len(barriers)
            if disposition != "continuation_created":
                return {**result, "status": "blocked"}
            try:
                child_id = UUID(str(info.get("continuation_execution_id")))
            except (ValueError, TypeError, AttributeError):
                return {**result, "reason": "continuation_identity_missing"}
            child = (await db.execute(select(*columns).where(
                ExecutionState.execution_id == child_id,
            ))).mappings().one_or_none()
            if child is None or child["recovery_source_execution_id"] != caller_id or any(
                child[key] != source[key] for key in ("session_id", "ai_instance_id", "user_id")
            ):
                return {**result, "reason": "continuation_identity_unverified"}
            return {
                **result, "status": "continuation_created",
                "continuation_execution_id": str(child_id), "continuation_status": child["status"],
            }

    async def get_active_operation(self) -> ManagedRestartOperationSnapshot | None:
        try:
            async with self._session_factory() as db:
                rows = await self._active_rows(db)
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_active_operation_read_failed",
                {"error": str(exc) or exc.__class__.__name__},
            ) from exc
        if len(rows) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_active_operation_ambiguous",
                {"active_row_count": len(rows)},
            )
        return self._snapshot(rows[0]) if rows else None

    @staticmethod
    def _assert_compatible(
        *,
        field: str,
        current: Any,
        requested: Any,
        operation: ManagedRestartOperationSnapshot,
    ) -> None:
        if current is not None and requested is not None and current != requested:
            raise ManagedRestartTransitionRejected(
                "managed_restart_operation_immutable_field_conflict",
                {**_operation_detail(operation), "field": field},
            )

    async def _reconcile_transition_commit_unknown(
        self,
        *,
        expected: ManagedRestartOperationSnapshot,
        prior_status: str,
        cause: BaseException,
    ) -> ManagedRestartOperationSnapshot:
        fresh = await self._fresh_snapshot(operation_id=expected.operation_id)
        exact_fields = (
            "admission_generation",
            "request_fingerprint",
            "status",
            "active_slot",
            "manifest_payload",
            "manifest_digest",
            "request_digest",
            "dispatch_id",
            "dispatch_binding",
            "dispatch_binding_digest",
            "status_detail",
            "successor_evidence",
            "successor_evidence_digest",
        )
        if all(getattr(fresh, field) == getattr(expected, field) for field in exact_fields):
            return fresh
        if (
            fresh.admission_generation == expected.admission_generation
            and fresh.request_fingerprint == expected.request_fingerprint
            and fresh.status == prior_status
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_operation_transition_commit_not_observed",
                {**_operation_detail(fresh), "target_status": expected.status, "definitive_absence": True},
            ) from cause
        raise ManagedRestartOperationVerificationRequired(
            "managed_restart_operation_transition_commit_unverified",
            {
                **_operation_detail(fresh),
                "expected_status": prior_status,
                "target_status": expected.status,
                "commit_error": str(cause) or cause.__class__.__name__,
            },
        ) from cause

    async def transition(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        expected_status: str,
        target_status: str,
        manifest_payload: Mapping[str, Any] | None = None,
        manifest_digest: str | None = None,
        request_digest: str | None = None,
        dispatch_id: UUID | str | None = None,
        dispatch_binding: Mapping[str, Any] | None = None,
        dispatch_binding_digest: str | None = None,
        status_detail: Mapping[str, Any] | None = None,
        successor_evidence: Mapping[str, Any] | None = None,
    ) -> ManagedRestartOperationSnapshot:
        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(request_fingerprint, field="request_fingerprint", required=True)
        normalized_expected = str(expected_status or "").strip().lower()
        normalized_target = str(target_status or "").strip().lower()
        if normalized_expected not in MANAGED_RESTART_STATUSES:
            raise ValueError("expected_status is not a managed restart status")
        if normalized_target not in MANAGED_RESTART_STATUSES:
            raise ValueError("target_status is not a managed restart status")
        if normalized_target == "completed" or successor_evidence is not None:
            raise ManagedRestartTransitionRejected(
                "managed_restart_completion_requires_authoritative_aggregate",
                {"target_status": normalized_target},
            )
        normalized_manifest_payload = _normalize_mapping(manifest_payload, field="manifest_payload")
        normalized_manifest_digest = _normalize_digest(manifest_digest, field="manifest_digest")
        normalized_request_digest = _normalize_digest(request_digest, field="request_digest")
        normalized_dispatch_id = _normalize_uuid(dispatch_id, field="dispatch_id", allow_none=True)
        normalized_dispatch_binding = _normalize_mapping(dispatch_binding, field="dispatch_binding")
        normalized_dispatch_digest = _normalize_digest(
            dispatch_binding_digest,
            field="dispatch_binding_digest",
        )
        if normalized_dispatch_binding is not None and normalized_dispatch_digest is None:
            normalized_dispatch_digest = canonical_dispatch_binding_digest(normalized_dispatch_binding)
        normalized_detail = _normalize_mapping(status_detail, field="status_detail")
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if not rows:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    if len(rows) != 1:
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_operation_cardinality_invalid",
                            {"operation_id": str(normalized_operation_id), "row_count": len(rows)},
                        )
                    operation = rows[0]
                    current = self._snapshot(operation)
                    if current.admission_generation != normalized_generation:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_generation_mismatch",
                            {**_operation_detail(current), "requested_admission_generation": normalized_generation},
                        )
                    if current.request_fingerprint != normalized_fingerprint:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_fingerprint_mismatch",
                            _operation_detail(current),
                        )
                    for field, requested in (
                        ("manifest_payload", normalized_manifest_payload),
                        ("manifest_digest", normalized_manifest_digest),
                        ("request_digest", normalized_request_digest),
                        ("dispatch_id", normalized_dispatch_id),
                        ("dispatch_binding", normalized_dispatch_binding),
                        ("dispatch_binding_digest", normalized_dispatch_digest),
                    ):
                        self._assert_compatible(
                            field=field,
                            current=getattr(current, field),
                            requested=requested,
                            operation=current,
                        )
                    effective = replace(
                        current,
                        status=normalized_target,
                        active_slot=(None if normalized_target in TERMINAL_MANAGED_RESTART_STATUSES else 1),
                        manifest_payload=current.manifest_payload or normalized_manifest_payload,
                        manifest_digest=current.manifest_digest or normalized_manifest_digest,
                        request_digest=current.request_digest or normalized_request_digest,
                        dispatch_id=current.dispatch_id or normalized_dispatch_id,
                        dispatch_binding=current.dispatch_binding or normalized_dispatch_binding,
                        dispatch_binding_digest=(
                            current.dispatch_binding_digest or normalized_dispatch_digest
                        ),
                        status_detail=normalized_detail,
                        completed_at=(
                            datetime.now(UTC)
                            if normalized_target in TERMINAL_MANAGED_RESTART_STATUSES
                            else None
                        ),
                        updated_at=datetime.now(UTC),
                    )
                    try:
                        validate_managed_restart_operation_snapshot(effective)
                    except Exception as exc:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_row_shape_rejected",
                            {**_operation_detail(current), "target_status": normalized_target, "error": str(exc)},
                        ) from exc

                    if current.status == normalized_target:
                        if (
                            normalized_expected != normalized_target
                            and normalized_target not in _ALLOWED_TRANSITIONS.get(normalized_expected, frozenset())
                        ):
                            raise ManagedRestartTransitionRejected(
                                "managed_restart_operation_replay_edge_mismatch",
                                {
                                    **_operation_detail(current),
                                    "expected_status": normalized_expected,
                                    "target_status": normalized_target,
                                },
                            )
                        comparable_fields = (
                            "manifest_payload",
                            "manifest_digest",
                            "request_digest",
                            "dispatch_id",
                            "dispatch_binding",
                            "dispatch_binding_digest",
                        )
                        for field in comparable_fields:
                            requested = getattr(effective, field)
                            if requested is not None and requested != getattr(current, field):
                                raise ManagedRestartTransitionRejected(
                                    "managed_restart_operation_replay_field_conflict",
                                    {**_operation_detail(current), "field": field},
                                )
                        if normalized_detail is not None and normalized_detail != current.status_detail:
                            raise ManagedRestartTransitionRejected(
                                "managed_restart_operation_replay_detail_conflict",
                                _operation_detail(current),
                            )
                        await db.rollback()
                        return current
                    if current.status != normalized_expected:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_expected_status_mismatch",
                            {
                                **_operation_detail(current),
                                "expected_status": normalized_expected,
                                "target_status": normalized_target,
                            },
                        )
                    if normalized_target not in _ALLOWED_TRANSITIONS.get(current.status, frozenset()):
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_transition_rejected",
                            {**_operation_detail(current), "target_status": normalized_target},
                        )

                    operation.manifest_payload = effective.manifest_payload
                    operation.manifest_digest = effective.manifest_digest
                    operation.request_digest = effective.request_digest
                    operation.dispatch_id = effective.dispatch_id
                    operation.dispatch_binding = effective.dispatch_binding
                    operation.dispatch_binding_digest = effective.dispatch_binding_digest
                    operation.status = effective.status
                    operation.active_slot = effective.active_slot
                    operation.status_detail = effective.status_detail
                    operation.completed_at = effective.completed_at
                    operation.updated_at = effective.updated_at
                    await db.flush()
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_transition_commit_unknown(
                            expected=effective,
                            prior_status=current.status,
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_operation_transition_integrity_failure",
                        {
                            "operation_id": str(normalized_operation_id),
                            "target_status": normalized_target,
                            "error": str(exc) or exc.__class__.__name__,
                        },
                    ) from exc
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_operation_transition_failed",
                        {
                            "operation_id": str(normalized_operation_id),
                            "target_status": normalized_target,
                            "error": str(exc) or exc.__class__.__name__,
                        },
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        for field in (
            "admission_generation",
            "request_fingerprint",
            "status",
            "active_slot",
            "manifest_payload",
            "manifest_digest",
            "request_digest",
            "dispatch_id",
            "dispatch_binding",
            "dispatch_binding_digest",
        ):
            if getattr(fresh, field) != getattr(effective, field):
                raise ManagedRestartOperationVerificationRequired(
                    "managed_restart_operation_transition_verification_mismatch",
                    {**_operation_detail(fresh), "field": field},
                )
        return fresh

    async def abort_verification_required_pre_dispatch(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        proof: Mapping[str, Any],
    ) -> ManagedRestartOperationSnapshot:
        """Terminalize only an exact, never-dispatched verification-required operation."""
        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(
            request_fingerprint,
            field="request_fingerprint",
            required=True,
        )
        normalized_proof = _normalize_mapping(proof, field="proof")
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None
        assert normalized_proof is not None

        def _reject(code: str, current: ManagedRestartOperationSnapshot, **detail: Any) -> None:
            raise ManagedRestartTransitionRejected(
                code,
                {**_operation_detail(current), **detail},
            )

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if not rows:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    if len(rows) != 1:
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_operation_cardinality_invalid",
                            {
                                "operation_id": str(normalized_operation_id),
                                "row_count": len(rows),
                            },
                        )
                    model = rows[0]
                    current = self._snapshot(model)
                    if current.admission_generation != normalized_generation:
                        _reject(
                            "managed_restart_operation_generation_mismatch",
                            current,
                            requested_admission_generation=normalized_generation,
                        )
                    if current.request_fingerprint != normalized_fingerprint:
                        _reject(
                            "managed_restart_operation_fingerprint_mismatch",
                            current,
                        )
                    if current.status == "failed":
                        detail = current.status_detail
                        if (
                            isinstance(detail, Mapping)
                            and detail.get("reason")
                            == "managed_restart_pre_dispatch_abort_proven"
                            and detail.get("proof") == normalized_proof
                        ):
                            await db.rollback()
                            return current
                        _reject(
                            "managed_restart_pre_dispatch_abort_replay_conflict",
                            current,
                        )
                    if current.status != "verification_required":
                        _reject(
                            "managed_restart_pre_dispatch_abort_status_rejected",
                            current,
                        )
                    if any(
                        value is not None
                        for value in (
                            current.dispatch_id,
                            current.dispatch_binding,
                            current.dispatch_binding_digest,
                        )
                    ):
                        _reject(
                            "managed_restart_pre_dispatch_abort_dispatch_present",
                            current,
                        )
                    if set(normalized_proof) != {
                        "schema_version",
                        "kind",
                        "operation_id",
                        "request_id",
                        "admission_generation",
                        "manifest_digest",
                        "request_digest",
                        "dispatch_absent",
                        "supervisor_not_invoked",
                        "blocking_members",
                        "fresh_census",
                        "fresh_census_digest",
                    }:
                        _reject(
                            "managed_restart_pre_dispatch_abort_proof_shape_invalid",
                            current,
                        )
                    expected_identity = {
                        "schema_version": 2,
                        "kind": "managed_restart_pre_dispatch_abort_proof",
                        "operation_id": str(current.operation_id),
                        "request_id": str(current.request_id),
                        "admission_generation": current.admission_generation,
                        "manifest_digest": current.manifest_digest,
                        "request_digest": current.request_digest,
                        "dispatch_absent": True,
                        "supervisor_not_invoked": True,
                    }
                    for field, expected_value in expected_identity.items():
                        if normalized_proof.get(field) != expected_value:
                            _reject(
                                "managed_restart_pre_dispatch_abort_proof_identity_mismatch",
                                current,
                                field=field,
                            )
                    fresh_census = normalized_proof.get("fresh_census")
                    fresh_census_digest = normalized_proof.get("fresh_census_digest")
                    if (
                        not isinstance(fresh_census, Mapping)
                        or set(fresh_census)
                        != {
                            "schema_version",
                            "complete",
                            "caller_execution_id",
                            "manifest_execution_ids",
                            "running_recovery_null_members",
                            "running_count",
                            "inventory_drift",
                        }
                        or fresh_census.get("schema_version") != 1
                        or fresh_census.get("complete") is not True
                        or fresh_census.get("caller_execution_id")
                        != (
                            str(current.caller_execution_id)
                            if current.caller_execution_id is not None
                            else None
                        )
                        or fresh_census.get("running_recovery_null_members") != []
                        or fresh_census.get("running_count") != 0
                        or fresh_census.get("inventory_drift") is not False
                    ):
                        _reject(
                            "managed_restart_pre_dispatch_abort_fresh_census_invalid",
                            current,
                        )
                    manifest = current.manifest_payload
                    raw_members = (
                        manifest.get("members") if isinstance(manifest, Mapping) else None
                    )
                    if not isinstance(raw_members, list):
                        _reject(
                            "managed_restart_pre_dispatch_abort_manifest_unverified",
                            current,
                        )
                    manifest_execution_ids = [
                        str(member.get("execution_id") or "").strip()
                        for member in raw_members
                        if isinstance(member, Mapping)
                    ]
                    if (
                        len(manifest_execution_ids) != len(raw_members)
                        or any(not execution_id for execution_id in manifest_execution_ids)
                        or len(set(manifest_execution_ids)) != len(manifest_execution_ids)
                        or fresh_census.get("manifest_execution_ids")
                        != manifest_execution_ids
                    ):
                        _reject(
                            "managed_restart_pre_dispatch_abort_fresh_census_invalid",
                            current,
                        )
                    try:
                        normalized_census_digest = _normalize_digest(
                            fresh_census_digest,
                            field="fresh_census_digest",
                            required=True,
                        )
                    except ValueError as exc:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_pre_dispatch_abort_fresh_census_digest_invalid",
                            _operation_detail(current),
                        ) from exc
                    if canonical_managed_restart_payload_digest(fresh_census) != normalized_census_digest:
                        _reject(
                            "managed_restart_pre_dispatch_abort_fresh_census_digest_mismatch",
                            current,
                        )

                    blocking_members = normalized_proof.get("blocking_members")
                    if not isinstance(blocking_members, list) or not blocking_members:
                        _reject(
                            "managed_restart_pre_dispatch_abort_blocking_members_missing",
                            current,
                        )
                    manifest_execution_id_set = set(manifest_execution_ids)
                    manifest_members_by_execution_id = {
                        str(member.get("execution_id") or "").strip(): member
                        for member in raw_members
                        if isinstance(member, Mapping)
                    }
                    seen: set[str] = set()
                    terminal_statuses = {"completed", "failed", "interrupted", "timeout"}
                    for member in blocking_members:
                        member_fields = set(member) if isinstance(member, Mapping) else set()
                        normal_member_fields = {
                            "execution_id",
                            "terminal_status",
                            "request_ref",
                            "checkpoint_ref",
                            "ack_absent",
                            "terminal_evidence",
                        }
                        missing_checkpoint_fields = {
                            *normal_member_fields,
                            "checkpoint_absent",
                        }
                        if not isinstance(member, Mapping) or member_fields not in {
                            frozenset(normal_member_fields),
                            frozenset(missing_checkpoint_fields),
                        }:
                            _reject(
                                "managed_restart_pre_dispatch_abort_member_proof_invalid",
                                current,
                            )
                        execution_id = _normalize_text(
                            member.get("execution_id"),
                            field="blocking member execution_id",
                        )
                        terminal_status = str(
                            member.get("terminal_status") or ""
                        ).strip().lower()
                        if (
                            execution_id not in manifest_execution_id_set
                            or execution_id in seen
                            or terminal_status not in terminal_statuses
                            or member.get("ack_absent") is not True
                        ):
                            _reject(
                                "managed_restart_pre_dispatch_abort_member_proof_invalid",
                                current,
                                execution_id=execution_id,
                            )
                        seen.add(execution_id)
                        request_ref = member.get("request_ref")
                        checkpoint_ref = member.get("checkpoint_ref")
                        terminal_evidence = member.get("terminal_evidence")
                        checkpoint_absent = member.get("checkpoint_absent") is True
                        if (
                            not isinstance(request_ref, Mapping)
                            or not isinstance(terminal_evidence, Mapping)
                            or (
                                checkpoint_absent
                                and checkpoint_ref is not None
                            )
                            or (
                                not checkpoint_absent
                                and not isinstance(checkpoint_ref, Mapping)
                            )
                            or (
                                "checkpoint_absent" in member
                                and not checkpoint_absent
                            )
                        ):
                            _reject(
                                "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                current,
                                execution_id=execution_id,
                            )
                        try:
                            request_seq = int(request_ref.get("journal_seq"))
                            checkpoint_seq = (
                                request_seq
                                if checkpoint_absent
                                else int(checkpoint_ref.get("journal_seq"))
                            )
                        except (TypeError, ValueError) as exc:
                            raise ManagedRestartTransitionRejected(
                                "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                {
                                    **_operation_detail(current),
                                    "execution_id": execution_id,
                                },
                            ) from exc
                        if not (
                            request_seq > 0
                            and (checkpoint_absent or request_seq < checkpoint_seq)
                            and all(
                                str(value or "").strip()
                                for value in (
                                    request_ref.get("journal_id"),
                                    request_ref.get("idempotency_key"),
                                )
                            )
                            and (
                                checkpoint_absent
                                or all(
                                    str(value or "").strip()
                                    for value in (
                                        checkpoint_ref.get("journal_id"),
                                        checkpoint_ref.get("idempotency_key"),
                                    )
                                )
                            )
                        ):
                            _reject(
                                "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                current,
                                execution_id=execution_id,
                            )

                        evidence_kind = str(
                            terminal_evidence.get("kind") or ""
                        ).strip()
                        if evidence_kind == "execution_terminal_receipt":
                            if set(terminal_evidence) != {"kind", "receipt_ref"}:
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                            terminal_ref = terminal_evidence.get("receipt_ref")
                            if not isinstance(terminal_ref, Mapping):
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                            try:
                                terminal_seq = int(terminal_ref.get("committed_seq"))
                            except (TypeError, ValueError) as exc:
                                raise ManagedRestartTransitionRejected(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    {
                                        **_operation_detail(current),
                                        "execution_id": execution_id,
                                    },
                                ) from exc
                            if not (
                                checkpoint_seq < terminal_seq
                                and all(
                                    str(value or "").strip()
                                    for value in (
                                        terminal_ref.get("journal_event_id"),
                                        terminal_ref.get("idempotency_key"),
                                    )
                                )
                            ):
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                        elif evidence_kind == "status_transition_journal":
                            if set(terminal_evidence) != {
                                "kind",
                                "previous_status",
                                "terminalized_lease",
                                "status_changed_ref",
                                "terminal_detail_ref",
                            }:
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                            status_ref = terminal_evidence.get("status_changed_ref")
                            detail_ref = terminal_evidence.get("terminal_detail_ref")
                            terminalized_lease = terminal_evidence.get(
                                "terminalized_lease"
                            )
                            manifest_member = manifest_members_by_execution_id.get(
                                execution_id
                            )
                            expected_lease = {
                                "execution_id": execution_id,
                                "lease_owner": str(
                                    manifest_member.get("lease_owner") or ""
                                ).strip(),
                                "process_generation": str(
                                    manifest_member.get("process_generation") or ""
                                ).strip(),
                            }
                            if (
                                terminal_status != "failed"
                                or terminal_evidence.get("previous_status") != "running"
                                or terminalized_lease != expected_lease
                                or not all(
                                    isinstance(value, Mapping)
                                    for value in (status_ref, detail_ref)
                                )
                            ):
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                            try:
                                status_seq = int(status_ref.get("journal_seq"))
                                detail_seq = int(detail_ref.get("journal_seq"))
                            except (TypeError, ValueError) as exc:
                                raise ManagedRestartTransitionRejected(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    {
                                        **_operation_detail(current),
                                        "execution_id": execution_id,
                                    },
                                ) from exc
                            status_source = str(status_ref.get("source") or "")
                            detail_source = str(detail_ref.get("source") or "")
                            pipeline_reason = ""
                            if (
                                status_source == detail_source
                                == "execution_runner_status_update"
                            ):
                                expected_status_key = "status:running->failed:none"
                                expected_detail_key = "execution_failed:none"
                            elif (
                                status_source == detail_source
                                == "execution_runner_pipeline_interrupted"
                            ):
                                status_key = str(status_ref.get("idempotency_key") or "")
                                prefix = "status:running->failed:"
                                pipeline_reason = (
                                    status_key[len(prefix):]
                                    if status_key.startswith(prefix)
                                    else ""
                                )
                                expected_status_key = f"{prefix}{pipeline_reason}"
                                expected_detail_key = f"execution_failed:{pipeline_reason}"
                            else:
                                expected_status_key = ""
                                expected_detail_key = ""
                            expected_status_ref = {
                                "event_type": "execution_status_changed",
                                "idempotency_key": expected_status_key,
                            }
                            expected_detail_ref = {
                                "event_type": "execution_failed",
                                "idempotency_key": expected_detail_key,
                            }
                            if not (
                                expected_status_key
                                and expected_detail_key
                                and (
                                    status_source != "execution_runner_pipeline_interrupted"
                                    or bool(pipeline_reason)
                                )
                                and
                                checkpoint_seq < status_seq < detail_seq
                                and set(status_ref)
                                == {
                                    "journal_id",
                                    "journal_seq",
                                    "idempotency_key",
                                    "event_type",
                                    "source",
                                }
                                and set(detail_ref)
                                == {
                                    "journal_id",
                                    "journal_seq",
                                    "idempotency_key",
                                    "event_type",
                                    "source",
                                }
                                and all(
                                    status_ref.get(field) == value
                                    for field, value in expected_status_ref.items()
                                )
                                and all(
                                    detail_ref.get(field) == value
                                    for field, value in expected_detail_ref.items()
                                )
                                and str(status_ref.get("journal_id") or "").strip()
                                and str(detail_ref.get("journal_id") or "").strip()
                            ):
                                _reject(
                                    "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                    current,
                                    execution_id=execution_id,
                                )
                        else:
                            _reject(
                                "managed_restart_pre_dispatch_abort_member_ref_invalid",
                                current,
                                execution_id=execution_id,
                            )

                    completed_at = datetime.now(UTC)
                    status_detail = {
                        "reason": "managed_restart_pre_dispatch_abort_proven",
                        "proof": normalized_proof,
                    }
                    candidate = replace(
                        current,
                        status="failed",
                        active_slot=None,
                        status_detail=status_detail,
                        completed_at=completed_at,
                        updated_at=completed_at,
                    )
                    validate_managed_restart_operation_snapshot(candidate)
                    model.status = candidate.status
                    model.active_slot = candidate.active_slot
                    model.status_detail = status_detail
                    model.completed_at = completed_at
                    model.updated_at = completed_at
                    await db.flush()
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_transition_commit_unknown(
                            expected=candidate,
                            prior_status="verification_required",
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_pre_dispatch_abort_integrity_failure",
                        {"operation_id": str(normalized_operation_id)},
                    ) from exc
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_pre_dispatch_abort_failed",
                        {
                            "operation_id": str(normalized_operation_id),
                            "error": str(exc) or exc.__class__.__name__,
                        },
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if (
            fresh.status != "failed"
            or fresh.active_slot is not None
            or fresh.status_detail != status_detail
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_pre_dispatch_abort_verification_mismatch",
                _operation_detail(fresh),
            )
        return fresh


    async def abort_verification_required_precommit_timeout(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
    ) -> ManagedRestartOperationSnapshot:
        """Terminalize a never-dispatched precommit timeout whose members all ACKed.

        A precommit timeout parks the operation in ``verification_required``
        while every manifest member may already have committed its ACK. The
        pre-dispatch abort proof requires an ACK-absent blocker, so that
        combination had no settlement path and its ``active_slot`` fence blocked
        every new execution admission.

        This path proves the same never-dispatched fact from durable rows only:
        no dispatch binding is stored, no successor component ever reported,
        every manifest member committed both its request and its ACK, every
        member reached a durable terminal state with a terminal receipt, and no
        non-caller execution is still running.
        """
        from kait_os_main.crud.execution import crud_execution_event_journal
        from kait_os_main.db_models.execution_state import ExecutionState
        from kait_os_main.services.execution.managed_restart_transition_barrier import (
            MANAGED_RESTART_ACK_EVENT_TYPE,
            MANAGED_RESTART_REQUEST_EVENT_TYPE,
        )
        from kait_os_main.services.execution.terminal_transition_barrier import (
            execution_terminal_receipt_from_state,
        )

        request_prefix = MANAGED_RESTART_REQUEST_EVENT_TYPE.rsplit("_", 1)[0].replace(
            "_", "-"
        )
        ack_prefix = MANAGED_RESTART_ACK_EVENT_TYPE.rsplit("_", 1)[0].replace("_", "-")

        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(
            request_fingerprint, field="request_fingerprint", required=True
        )
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None

        def _reject(code: str, current: ManagedRestartOperationSnapshot, **detail: Any) -> None:
            raise ManagedRestartTransitionRejected(code, {**_operation_detail(current), **detail})

        terminal_statuses = {"completed", "failed", "interrupted", "timeout"}
        status_detail: dict[str, Any] | None = None

        async with self._session_factory() as db:
            try:
                await self._begin_serialized_write(db)
                rows = await self._rows(
                    db,
                    self._identity_query(
                        operation_id=normalized_operation_id,
                        for_update=_dialect_name(db) in {"postgresql", "postgres"},
                    ),
                )
                if not rows:
                    raise ManagedRestartOperationNotFound(
                        "managed_restart_operation_not_found",
                        {"operation_id": str(normalized_operation_id)},
                    )
                if len(rows) != 1:
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_operation_cardinality_invalid",
                        {"operation_id": str(normalized_operation_id), "row_count": len(rows)},
                    )
                model = rows[0]
                current = self._snapshot(model)
                if current.admission_generation != normalized_generation:
                    _reject(
                        "managed_restart_operation_generation_mismatch",
                        current,
                        requested_admission_generation=normalized_generation,
                    )
                if current.request_fingerprint != normalized_fingerprint:
                    _reject("managed_restart_operation_fingerprint_mismatch", current)
                if current.status == "failed":
                    detail = current.status_detail
                    if (
                        isinstance(detail, Mapping)
                        and detail.get("reason") == "managed_restart_pre_dispatch_abort_proven"
                        and isinstance(detail.get("proof"), Mapping)
                        and detail["proof"].get("kind")
                        == "managed_restart_precommit_timeout_all_acked_abort_proof"
                    ):
                        await db.rollback()
                        return current
                    _reject("managed_restart_pre_dispatch_abort_replay_conflict", current)
                if current.status != "verification_required":
                    _reject("managed_restart_pre_dispatch_abort_status_rejected", current)
                if any(
                    value is not None
                    for value in (
                        current.dispatch_id,
                        current.dispatch_binding,
                        current.dispatch_binding_digest,
                    )
                ):
                    _reject("managed_restart_pre_dispatch_abort_dispatch_present", current)
                detail = current.status_detail
                if (
                    not isinstance(detail, Mapping)
                    or detail.get("reason") != "managed_restart_precommit_timeout"
                ):
                    _reject("managed_restart_pre_dispatch_abort_reason_unverified", current)

                successor_rows = await self._rows(
                    db,
                    select(ManagedRestartSuccessorComponentEvidence)
                    .where(
                        ManagedRestartSuccessorComponentEvidence.operation_id
                        == normalized_operation_id
                    )
                    .limit(1),
                )
                if successor_rows:
                    _reject(
                        "managed_restart_precommit_timeout_successor_evidence_present",
                        current,
                    )

                manifest = current.manifest_payload
                raw_members = manifest.get("members") if isinstance(manifest, Mapping) else None
                if not isinstance(raw_members, list) or not raw_members:
                    _reject("managed_restart_pre_dispatch_abort_manifest_unverified", current)

                member_proofs: list[dict[str, Any]] = []
                for raw_member in raw_members:
                    execution_id = str(
                        (raw_member or {}).get("execution_id") or ""
                    ).strip()
                    if not execution_id:
                        _reject(
                            "managed_restart_pre_dispatch_abort_manifest_unverified", current
                        )
                    request_key = (
                        f"{request_prefix}:{normalized_operation_id}:"
                        f"{current.request_id}:{execution_id}"
                    )
                    ack_key = (
                        f"{ack_prefix}:{normalized_operation_id}:"
                        f"{current.request_id}:{execution_id}"
                    )
                    request_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                        db, execution_id=execution_id, idempotency_key=request_key
                    )
                    ack_row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                        db, execution_id=execution_id, idempotency_key=ack_key
                    )
                    if (
                        request_row is None
                        or str(getattr(request_row, "event_type", "") or "")
                        != MANAGED_RESTART_REQUEST_EVENT_TYPE
                    ):
                        _reject(
                            "managed_restart_precommit_timeout_request_unverified",
                            current,
                            execution_id=execution_id,
                        )
                    if (
                        ack_row is None
                        or str(getattr(ack_row, "event_type", "") or "")
                        != MANAGED_RESTART_ACK_EVENT_TYPE
                    ):
                        _reject(
                            "managed_restart_precommit_timeout_ack_unverified",
                            current,
                            execution_id=execution_id,
                        )
                    state = await db.get(ExecutionState, UUID(execution_id))
                    if state is None:
                        _reject(
                            "managed_restart_precommit_timeout_member_state_missing",
                            current,
                            execution_id=execution_id,
                        )
                    terminal_status = str(getattr(state, "status", "") or "").strip().lower()
                    if terminal_status not in terminal_statuses:
                        _reject(
                            "managed_restart_precommit_timeout_member_not_terminal",
                            current,
                            execution_id=execution_id,
                            observed_status=terminal_status,
                        )
                    receipt = execution_terminal_receipt_from_state(state)
                    if receipt is None:
                        _reject(
                            "managed_restart_precommit_timeout_terminal_receipt_missing",
                            current,
                            execution_id=execution_id,
                        )
                    member_proofs.append(
                        {
                            "execution_id": execution_id,
                            "terminal_status": terminal_status,
                            "request_ref": {
                                "journal_id": str(getattr(request_row, "journal_id", "") or ""),
                                "journal_seq": int(getattr(request_row, "seq", 0) or 0),
                            },
                            "ack_ref": {
                                "journal_id": str(getattr(ack_row, "journal_id", "") or ""),
                                "journal_seq": int(getattr(ack_row, "seq", 0) or 0),
                            },
                            "terminal_receipt_ref": {
                                "journal_event_id": str(
                                    getattr(receipt, "journal_event_id", "") or ""
                                ),
                                "committed_seq": int(
                                    getattr(receipt, "committed_seq", 0) or 0
                                ),
                                "idempotency_key": str(
                                    getattr(receipt, "idempotency_key", "") or ""
                                ),
                            },
                        }
                    )

                running_result = await db.execute(
                    select(ExecutionState).where(ExecutionState.status == "running")
                )
                caller_execution_id = (
                    str(current.caller_execution_id)
                    if current.caller_execution_id is not None
                    else None
                )
                other_running = [
                    str(getattr(state, "execution_id", "") or "")
                    for state in running_result.scalars().all()
                    if str(getattr(state, "execution_id", "") or "") != caller_execution_id
                ]
                if other_running:
                    _reject(
                        "managed_restart_precommit_timeout_running_execution_present",
                        current,
                        running_execution_ids=other_running[:8],
                    )

                proof = {
                    "schema_version": 1,
                    "kind": "managed_restart_precommit_timeout_all_acked_abort_proof",
                    "operation_id": str(current.operation_id),
                    "request_id": str(current.request_id),
                    "admission_generation": current.admission_generation,
                    "manifest_digest": current.manifest_digest,
                    "request_digest": current.request_digest,
                    "dispatch_absent": True,
                    "successor_component_evidence_count": 0,
                    "acked_member_count": len(member_proofs),
                    "running_execution_count": 0,
                    "members": member_proofs,
                }
                completed_at = datetime.now(UTC)
                status_detail = {
                    "reason": "managed_restart_pre_dispatch_abort_proven",
                    "proof": proof,
                }
                candidate = replace(
                    current,
                    status="failed",
                    active_slot=None,
                    status_detail=status_detail,
                    completed_at=completed_at,
                    updated_at=completed_at,
                )
                validate_managed_restart_operation_snapshot(candidate)
                model.status = candidate.status
                model.active_slot = candidate.active_slot
                model.status_detail = status_detail
                model.completed_at = completed_at
                model.updated_at = completed_at
                await db.flush()
                try:
                    await db.commit()
                except Exception as commit_exc:
                    await db.rollback()
                    return await self._reconcile_transition_commit_unknown(
                        expected=candidate,
                        prior_status="verification_required",
                        cause=commit_exc,
                    )
            except ManagedRestartOperationError:
                await db.rollback()
                raise
            except IntegrityError as exc:
                await db.rollback()
                raise ManagedRestartOperationVerificationRequired(
                    "managed_restart_pre_dispatch_abort_integrity_failure",
                    {"operation_id": str(normalized_operation_id)},
                ) from exc
            except Exception as exc:
                await db.rollback()
                raise ManagedRestartOperationVerificationRequired(
                    "managed_restart_pre_dispatch_abort_failed",
                    {
                        "operation_id": str(normalized_operation_id),
                        "error": str(exc) or exc.__class__.__name__,
                    },
                ) from exc

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if (
            fresh.status != "failed"
            or fresh.active_slot is not None
            or fresh.status_detail != status_detail
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_pre_dispatch_abort_verification_mismatch",
                _operation_detail(fresh),
            )
        return fresh

    async def fail_awaiting_successor_without_launcher_invocation(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        proof: Mapping[str, Any],
    ) -> ManagedRestartOperationSnapshot:
        """Fail one exact dispatch attempt proven not to have invoked its launcher.

        This is a deliberately narrow terminalization path.  It does not add an
        ``awaiting_successor -> failed`` edge to the general transition table.
        The caller must bind the operation, admission generation, dispatch, and
        launcher attempt, and the service independently proves that no durable
        successor component receipt exists.
        """

        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(
            request_fingerprint,
            field="request_fingerprint",
            required=True,
        )
        normalized_proof = _normalize_mapping(proof, field="proof")
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None
        assert normalized_proof is not None

        def _reject(
            code: str,
            current: ManagedRestartOperationSnapshot,
            **detail: Any,
        ) -> None:
            raise ManagedRestartTransitionRejected(
                code,
                {**_operation_detail(current), **detail},
            )

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if not rows:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    if len(rows) != 1:
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_operation_cardinality_invalid",
                            {
                                "operation_id": str(normalized_operation_id),
                                "row_count": len(rows),
                            },
                        )

                    model = rows[0]
                    current = self._snapshot(model)
                    if current.admission_generation != normalized_generation:
                        _reject(
                            "managed_restart_operation_generation_mismatch",
                            current,
                            requested_admission_generation=normalized_generation,
                        )
                    if current.request_fingerprint != normalized_fingerprint:
                        _reject(
                            "managed_restart_operation_fingerprint_mismatch",
                            current,
                        )

                    stopped_cohort_proof = normalized_proof.get("kind") == (
                        "managed_restart_post_launcher_stopped_cohort_proof"
                    )
                    pre_successor_failure_proof = normalized_proof.get("kind") == (
                        "managed_restart_post_launcher_pre_successor_failure_proof"
                    )
                    if current.status == "failed":
                        detail = current.status_detail
                        if (
                            isinstance(detail, Mapping)
                            and detail.get("reason")
                            in {
                                "managed_restart_awaiting_successor_launch_abort_proven",
                                "managed_restart_post_launcher_stopped_cohort_proven",
                                "managed_restart_post_launcher_pre_successor_failure_proven",
                            }
                            and detail.get("proof") == normalized_proof
                        ):
                            await db.rollback()
                            return current
                        _reject(
                            "managed_restart_launch_abort_replay_conflict",
                            current,
                        )

                    if current.status not in {
                        "awaiting_successor",
                        "verification_required",
                    }:
                        _reject(
                            "managed_restart_launch_abort_status_rejected",
                            current,
                        )
                    if current.status == "verification_required":
                        current_reason = (
                            current.status_detail.get("reason")
                            if isinstance(current.status_detail, Mapping)
                            else None
                        )
                        if current_reason not in {
                            "managed_restart_launcher_invocation_missing",
                            "managed_restart_native_launcher_not_invoked",
                            "managed_restart_supervisor_post_dispatch_pre_native_launch_failure",
                            # The supervisor records this reason when it dispatched but could
                            # not read acceptance, so on its own it cannot distinguish "the
                            # launcher never ran" from "the launcher ran and we lost the
                            # answer". Excluding it left that combination with no
                            # terminalization path at all: the dispatch binding refuses the
                            # pre-dispatch abort and this gate refuses the launch abort, so a
                            # single failed restart fenced every new execution until a human
                            # edited the database (2026-12-05). This gate only classifies the
                            # reason; the check that actually decides is the durable
                            # successor-component evidence below, which is empty exactly when
                            # no successor ever reported for this dispatch.
                            "acceptance_timeout_or_read_race",
                        }:
                            if not (
                                (stopped_cohort_proof or pre_successor_failure_proof)
                                and current_reason
                                == "managed_restart_post_launcher_completion_unverified"
                            ):
                                _reject(
                                    "managed_restart_launch_abort_status_rejected",
                                    current,
                                    verification_reason=current_reason,
                                )

                    expected_fields = {
                        "schema_version",
                        "kind",
                        "operation_id",
                        "request_id",
                        "admission_generation",
                        "request_fingerprint",
                        "dispatch_id",
                        "dispatch_binding_digest",
                        "launcher_run_id",
                        "successor_process_generation",
                        "launcher_invoked",
                        (
                            "observed_component_pids"
                            if (stopped_cohort_proof or pre_successor_failure_proof)
                            else "successor_component_evidence_count"
                        ),
                    }
                    if set(normalized_proof) != expected_fields:
                        _reject(
                            "managed_restart_launch_abort_proof_shape_invalid",
                            current,
                        )
                    if normalized_proof.get("launcher_invoked") is not (
                        stopped_cohort_proof or pre_successor_failure_proof
                    ):
                        _reject(
                            (
                                "managed_restart_launch_abort_launcher_already_invoked"
                                if not (stopped_cohort_proof or pre_successor_failure_proof)
                                else "managed_restart_stopped_cohort_launcher_invocation_conflict"
                            ),
                            current,
                        )

                    binding = _validate_dispatch_binding(
                        current,
                        current.dispatch_binding,
                    )
                    expected_binding = {
                        "schema_version": 1,
                        "kind": (
                            "managed_restart_post_launcher_stopped_cohort_proof"
                            if stopped_cohort_proof
                            else (
                                "managed_restart_post_launcher_pre_successor_failure_proof"
                                if pre_successor_failure_proof
                                else "managed_restart_awaiting_successor_launch_abort_proof"
                            )
                        ),
                        "operation_id": str(current.operation_id),
                        "request_id": str(current.request_id),
                        "admission_generation": current.admission_generation,
                        "request_fingerprint": current.request_fingerprint,
                        "dispatch_id": str(current.dispatch_id),
                        "dispatch_binding_digest": current.dispatch_binding_digest,
                        "launcher_run_id": binding["launcher_run_id"],
                        "successor_process_generation": binding[
                            "successor_process_generation"
                        ],
                    }
                    for field, expected_value in expected_binding.items():
                        if normalized_proof.get(field) != expected_value:
                            _reject(
                                "managed_restart_launch_abort_binding_mismatch",
                                current,
                                field=field,
                            )

                    component_rows = await self._rows(
                        db,
                        select(ManagedRestartSuccessorComponentEvidence).where(
                            ManagedRestartSuccessorComponentEvidence.operation_id
                            == normalized_operation_id
                        ),
                    )
                    if stopped_cohort_proof:
                        if current.status != "verification_required" or not (
                            isinstance(current.status_detail, Mapping)
                            and current.status_detail.get("reason")
                            == "managed_restart_post_launcher_completion_unverified"
                            and current.status_detail.get("launcher_invoked") is True
                            and isinstance(current.status_detail.get("diagnostics"), Mapping)
                            and current.status_detail["diagnostics"].get("launcher_exit_code") == 0
                        ):
                            _reject("managed_restart_stopped_cohort_status_rejected", current)
                        launch_requirements = binding.get("launch_requirements")
                        required_components = (
                            launch_requirements.get("required_components")
                            if isinstance(launch_requirements, Mapping)
                            else None
                        )
                        expected_components = set(required_components or ()) - {"launcher"}
                        observed_pids = normalized_proof.get("observed_component_pids")
                        durable_pids: dict[str, int] = {}
                        for row in component_rows:
                            receipt = self._component_snapshot(row, operation=current)
                            detail = receipt.evidence_payload.get("detail", {})
                            durable_pids[receipt.component] = int(detail["pid"])
                        if (
                            not isinstance(observed_pids, Mapping)
                            or any(
                                isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
                                for pid in observed_pids.values()
                            )
                            or set(observed_pids) != expected_components
                            or set(durable_pids) != expected_components
                            or dict(observed_pids) != durable_pids
                        ):
                            _reject(
                                "managed_restart_stopped_cohort_evidence_mismatch",
                                current,
                                required_components=sorted(expected_components),
                                observed_components=sorted(durable_pids),
                            )
                    elif pre_successor_failure_proof:
                        if current.status != "verification_required" or not (
                            isinstance(current.status_detail, Mapping)
                            and current.status_detail.get("reason")
                            == "managed_restart_post_launcher_completion_unverified"
                            and current.status_detail.get("launcher_invoked") is True
                        ):
                            _reject(
                                "managed_restart_pre_successor_failure_status_rejected",
                                current,
                            )
                        observed_pids = normalized_proof.get("observed_component_pids")
                        durable_pids: dict[str, int] = {}
                        for row in component_rows:
                            receipt = self._component_snapshot(row, operation=current)
                            detail = receipt.evidence_payload.get("detail", {})
                            durable_pids[receipt.component] = int(detail["pid"])
                        if (
                            not isinstance(observed_pids, Mapping)
                            or any(
                                isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
                                for pid in observed_pids.values()
                            )
                            or dict(observed_pids) != durable_pids
                        ):
                            _reject(
                                "managed_restart_pre_successor_failure_evidence_mismatch",
                                current,
                                observed_components=sorted(durable_pids),
                            )
                    else:
                        claimed_count = normalized_proof.get(
                            "successor_component_evidence_count"
                        )
                        if (
                            isinstance(claimed_count, bool)
                            or not isinstance(claimed_count, int)
                            or claimed_count != 0
                        ):
                            _reject(
                                "managed_restart_launch_abort_successor_evidence_present",
                                current,
                                claimed_count=claimed_count,
                            )
                        if component_rows:
                            _reject(
                                "managed_restart_launch_abort_successor_evidence_present",
                                current,
                                durable_count=len(component_rows),
                            )

                    completed_at = datetime.now(UTC)
                    status_detail = {
                        "reason": (
                            "managed_restart_post_launcher_stopped_cohort_proven"
                            if stopped_cohort_proof
                            else (
                                "managed_restart_post_launcher_pre_successor_failure_proven"
                                if pre_successor_failure_proof
                                else "managed_restart_awaiting_successor_launch_abort_proven"
                            )
                        ),
                        "proof": normalized_proof,
                    }
                    candidate = replace(
                        current,
                        status="failed",
                        active_slot=None,
                        status_detail=status_detail,
                        completed_at=completed_at,
                        updated_at=completed_at,
                    )
                    validate_managed_restart_operation_snapshot(candidate)
                    model.status = candidate.status
                    model.active_slot = candidate.active_slot
                    model.status_detail = status_detail
                    model.completed_at = completed_at
                    model.updated_at = completed_at
                    await db.flush()
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_transition_commit_unknown(
                            expected=candidate,
                            prior_status=current.status,
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_launch_abort_integrity_failure",
                        {"operation_id": str(normalized_operation_id)},
                    ) from exc
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_launch_abort_failed",
                        {
                            "operation_id": str(normalized_operation_id),
                            "error": str(exc) or exc.__class__.__name__,
                        },
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if (
            fresh.status != "failed"
            or fresh.active_slot is not None
            or fresh.status_detail != status_detail
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_launch_abort_verification_mismatch",
                _operation_detail(fresh),
            )
        return fresh


    async def fail_post_launcher_pre_successor_failure(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        proof: Mapping[str, Any],
    ) -> ManagedRestartOperationSnapshot:
        """Release a post-launcher fence when no successor component ever reported.

        A launcher that dies after the native boundary but before any successor
        component records readiness leaves ``verification_required`` with an
        empty observed-component list.  That state had no automatic exit: the
        stopped-cohort proof requires one durable receipt per required
        component, and ``-ResumeManagedRestart`` is an operator action, so one
        failed restart fenced every ordinary start until a human intervened
        (2026-12-18, operation e5710e45, admission_generation 175).
        """
        if proof.get("kind") != "managed_restart_post_launcher_pre_successor_failure_proof":
            raise ManagedRestartTransitionRejected(
                "managed_restart_pre_successor_proof_kind_invalid",
                {"operation_id": str(operation_id)},
            )
        return await self.fail_awaiting_successor_without_launcher_invocation(
            operation_id=operation_id,
            admission_generation=admission_generation,
            request_fingerprint=request_fingerprint,
            proof=proof,
        )

    async def fail_post_launcher_stopped_successor_cohort(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        proof: Mapping[str, Any],
    ) -> ManagedRestartOperationSnapshot:
        """Release a post-launch fence only after the exact old cohort is gone.

        The runtime adapter proves each persisted component PID is absent on
        the native Windows host. This owner then binds that observation to the
        exact durable receipt set and terminalizes the operation atomically.
        """
        if proof.get("kind") != "managed_restart_post_launcher_stopped_cohort_proof":
            raise ManagedRestartTransitionRejected(
                "managed_restart_stopped_cohort_proof_kind_invalid",
                {"operation_id": str(operation_id)},
            )
        return await self.fail_awaiting_successor_without_launcher_invocation(
            operation_id=operation_id,
            admission_generation=admission_generation,
            request_fingerprint=request_fingerprint,
            proof=proof,
        )


    async def mark_awaiting_successor_verification_required_after_launcher_invocation(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        dispatch_id: UUID | str,
        dispatch_binding_digest: str,
        launcher_run_id: str,
        successor_process_generation: UUID | str,
        diagnostics: Mapping[str, Any],
    ) -> ManagedRestartOperationSnapshot:
        """Durably expose uncertainty after the native launcher boundary.

        This transition deliberately preserves the active admission fence.  It
        never interprets launcher exit, health, state files, or filesystem
        receipts as terminal failure or durable completion.
        """

        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(
            request_fingerprint,
            field="request_fingerprint",
            required=True,
        )
        normalized_dispatch_id = _normalize_uuid(dispatch_id, field="dispatch_id")
        normalized_binding_digest = _normalize_digest(
            dispatch_binding_digest,
            field="dispatch_binding_digest",
            required=True,
        )
        normalized_launcher_run_id = _normalize_safe_identifier(
            launcher_run_id,
            field="launcher_run_id",
            max_length=160,
        )
        normalized_successor_generation = _normalize_uuid(
            successor_process_generation,
            field="successor_process_generation",
        )
        normalized_diagnostics = _normalize_mapping(diagnostics, field="diagnostics")
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None
        assert normalized_dispatch_id is not None
        assert normalized_binding_digest is not None
        assert normalized_successor_generation is not None
        assert normalized_diagnostics is not None
        if len(_canonical_json(normalized_diagnostics).encode("utf-8")) > 16_384:
            raise ValueError("diagnostics exceeds 16384 UTF-8 bytes")

        def _reject(
            code: str,
            current: ManagedRestartOperationSnapshot,
            **detail: Any,
        ) -> None:
            raise ManagedRestartTransitionRejected(
                code,
                {**_operation_detail(current), **detail},
            )

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if not rows:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    if len(rows) != 1:
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_operation_cardinality_invalid",
                            {
                                "operation_id": str(normalized_operation_id),
                                "row_count": len(rows),
                            },
                        )
                    model = rows[0]
                    current = self._snapshot(model)
                    if current.admission_generation != normalized_generation:
                        _reject(
                            "managed_restart_operation_generation_mismatch",
                            current,
                            requested_admission_generation=normalized_generation,
                        )
                    if current.request_fingerprint != normalized_fingerprint:
                        _reject("managed_restart_operation_fingerprint_mismatch", current)
                    binding = _validate_dispatch_binding(current, current.dispatch_binding)
                    exact_binding = {
                        "dispatch_id": str(normalized_dispatch_id),
                        "dispatch_binding_digest": normalized_binding_digest,
                        "launcher_run_id": normalized_launcher_run_id,
                        "successor_process_generation": str(normalized_successor_generation),
                    }
                    durable_binding = {
                        "dispatch_id": str(current.dispatch_id or ""),
                        "dispatch_binding_digest": current.dispatch_binding_digest,
                        "launcher_run_id": binding["launcher_run_id"],
                        "successor_process_generation": binding[
                            "successor_process_generation"
                        ],
                    }
                    for field, expected in exact_binding.items():
                        if durable_binding.get(field) != expected:
                            _reject(
                                "managed_restart_post_launcher_binding_mismatch",
                                current,
                                field=field,
                            )

                    if current.status == "completed":
                        await db.rollback()
                        return current
                    if current.status == "verification_required":
                        detail = current.status_detail
                        if not (
                            isinstance(detail, Mapping)
                            and detail.get("reason")
                            == "managed_restart_post_launcher_completion_unverified"
                            and detail.get("launcher_invoked") is True
                            and all(detail.get(field) == value for field, value in exact_binding.items())
                            and detail.get("diagnostics") == normalized_diagnostics
                        ):
                            _reject(
                                "managed_restart_post_launcher_verification_replay_conflict",
                                current,
                            )
                        await db.rollback()
                        return current
                    if current.status != "awaiting_successor":
                        _reject(
                            "managed_restart_post_launcher_status_rejected",
                            current,
                        )

                    component_rows = await self._rows(
                        db,
                        select(ManagedRestartSuccessorComponentEvidence.component)
                        .where(
                            ManagedRestartSuccessorComponentEvidence.operation_id
                            == normalized_operation_id
                        )
                        .order_by(ManagedRestartSuccessorComponentEvidence.component.asc()),
                    )
                    observed_components = [str(row) for row in component_rows]
                    status_detail = {
                        "schema_version": 1,
                        "reason": "managed_restart_post_launcher_completion_unverified",
                        "launcher_invoked": True,
                        **exact_binding,
                        "diagnostics": normalized_diagnostics,
                        "observed_components": observed_components,
                    }
                    updated_at = datetime.now(UTC)
                    candidate = replace(
                        current,
                        status="verification_required",
                        active_slot=1,
                        status_detail=status_detail,
                        completed_at=None,
                        updated_at=updated_at,
                    )
                    validate_managed_restart_operation_snapshot(candidate)
                    model.status = candidate.status
                    model.active_slot = candidate.active_slot
                    model.status_detail = status_detail
                    model.completed_at = None
                    model.updated_at = updated_at
                    await db.flush()
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_transition_commit_unknown(
                            expected=candidate,
                            prior_status="awaiting_successor",
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_post_launcher_verification_integrity_failure",
                        {"operation_id": str(normalized_operation_id)},
                    ) from exc
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_post_launcher_verification_failed",
                        {
                            "operation_id": str(normalized_operation_id),
                            "error": str(exc) or exc.__class__.__name__,
                        },
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if (
            fresh.status != "verification_required"
            or fresh.active_slot != 1
            or fresh.status_detail != status_detail
        ):
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_post_launcher_verification_mismatch",
                _operation_detail(fresh),
            )
        return fresh


    @staticmethod
    def _component_snapshot(
        row: ManagedRestartSuccessorComponentEvidence,
        *,
        operation: ManagedRestartOperationSnapshot,
    ) -> ManagedRestartSuccessorComponentEvidenceSnapshot:
        try:
            snapshot = ManagedRestartSuccessorComponentEvidenceSnapshot.from_model(row)
            if snapshot.operation_id != operation.operation_id:
                raise ValueError("successor component operation mismatch")
            if snapshot.dispatch_id != operation.dispatch_id:
                raise ValueError("successor component dispatch mismatch")
            if snapshot.ready is not True:
                raise ValueError("successor component is not ready")
            payload = snapshot.evidence_payload
            if not isinstance(payload, Mapping):
                raise ValueError("successor component evidence payload must be a mapping")
            binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
            expected = {
                "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
                "operation_id": str(operation.operation_id),
                "request_id": str(operation.request_id),
                "admission_generation": operation.admission_generation,
                "request_fingerprint": operation.request_fingerprint,
                "manifest_digest": operation.manifest_digest,
                "request_digest": operation.request_digest,
                "dispatch_id": str(operation.dispatch_id),
                "dispatch_binding_digest": operation.dispatch_binding_digest,
                "component": snapshot.component,
                "successor_process_generation": binding[
                    "successor_process_generation"
                ],
                "ready": True,
            }
            if set(payload) != set(expected) | {"detail"}:
                raise ValueError("successor component evidence fields are invalid")
            for field, value in expected.items():
                if payload.get(field) != value:
                    raise ValueError(f"successor component evidence {field} mismatch")
            if str(snapshot.successor_process_generation) != binding[
                "successor_process_generation"
            ]:
                raise ValueError("successor component cohort generation mismatch")
            _validate_successor_component_detail(
                component=snapshot.component,
                detail=payload.get("detail"),
                binding=binding,
            )
            if canonical_successor_component_evidence_digest(payload) != snapshot.evidence_digest:
                raise ValueError("successor component evidence digest mismatch")
            _normalize_datetime(snapshot.observed_at, field="observed_at")
            return snapshot
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_successor_component_invalid",
                {"operation_id": str(operation.operation_id), "error": str(exc)},
            ) from exc

    async def _fresh_component(
        self,
        *,
        operation: ManagedRestartOperationSnapshot,
        component: str,
    ) -> ManagedRestartSuccessorComponentEvidenceSnapshot | None:
        async with self._session_factory() as db:
            rows = await self._rows(
                db,
                select(ManagedRestartSuccessorComponentEvidence)
                .where(
                    ManagedRestartSuccessorComponentEvidence.operation_id == operation.operation_id,
                    ManagedRestartSuccessorComponentEvidence.component == component,
                )
                .limit(2),
            )
        if len(rows) > 1:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_successor_component_cardinality_invalid",
                {"operation_id": str(operation.operation_id), "component": component},
            )
        return self._component_snapshot(rows[0], operation=operation) if rows else None

    async def list_successor_component_evidence(
        self,
        *,
        operation_id: UUID | str,
    ) -> tuple[str, ...]:
        """Freshly list the components that already hold durable successor evidence."""

        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        assert normalized_operation_id is not None
        try:
            async with self._session_factory() as db:
                rows = await self._rows(
                    db,
                    select(ManagedRestartSuccessorComponentEvidence.component)
                    .where(
                        ManagedRestartSuccessorComponentEvidence.operation_id
                        == normalized_operation_id
                    )
                    .order_by(ManagedRestartSuccessorComponentEvidence.component.asc()),
                )
        except Exception as exc:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_successor_component_read_failed",
                {
                    "operation_id": str(normalized_operation_id),
                    "error": str(exc) or exc.__class__.__name__,
                },
            ) from exc
        return tuple(str(row) for row in rows)

    async def get_successor_component_evidence(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        component: str,
        dispatch_id: UUID | str,
    ) -> ManagedRestartSuccessorComponentEvidenceSnapshot:
        """Freshly load one exact component receipt under the v2 dispatch fence."""

        normalized_operation_id = _normalize_uuid(
            operation_id, field="operation_id"
        )
        normalized_generation = _normalize_generation(admission_generation)
        normalized_component = _normalize_text(
            component, field="component", max_length=120
        )
        normalized_dispatch_id = _normalize_uuid(dispatch_id, field="dispatch_id")
        assert normalized_operation_id is not None
        assert normalized_dispatch_id is not None

        operation = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if operation.admission_generation != normalized_generation:
            raise ManagedRestartTransitionRejected(
                "managed_restart_operation_generation_mismatch",
                {
                    **_operation_detail(operation),
                    "requested_admission_generation": normalized_generation,
                },
            )
        if operation.dispatch_id != normalized_dispatch_id:
            raise ManagedRestartTransitionRejected(
                "managed_restart_successor_dispatch_mismatch",
                _operation_detail(operation),
            )
        if operation.status not in {"awaiting_successor", "completed"} and not is_post_launcher_recovery(operation):
            raise ManagedRestartTransitionRejected(
                "managed_restart_successor_evidence_status_rejected",
                _operation_detail(operation),
            )
        binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
        if normalized_component not in binding["launch_requirements"][
            "required_components"
        ]:
            raise ManagedRestartTransitionRejected(
                "managed_restart_successor_component_not_required",
                {**_operation_detail(operation), "component": normalized_component},
            )
        receipt = await self._fresh_component(
            operation=operation,
            component=normalized_component,
        )
        if receipt is None:
            raise ManagedRestartOperationNotFound(
                "managed_restart_successor_component_not_found",
                {**_operation_detail(operation), "component": normalized_component},
            )
        return receipt

    async def record_successor_component_evidence(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
        component: str,
        dispatch_id: UUID | str,
        successor_process_generation: UUID | str,
        observed_at: datetime,
        detail: Mapping[str, Any] | None = None,
        evidence_id: UUID | str | None = None,
    ) -> ManagedRestartSuccessorComponentEvidenceSnapshot:
        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(request_fingerprint, field="request_fingerprint", required=True)
        normalized_component = _normalize_text(component, field="component", max_length=120)
        normalized_dispatch_id = _normalize_uuid(dispatch_id, field="dispatch_id")
        normalized_successor_generation = _normalize_uuid(
            successor_process_generation,
            field="successor_process_generation",
        )
        normalized_observed_at = _normalize_datetime(observed_at, field="observed_at")
        normalized_detail = _normalize_mapping(detail or {}, field="detail")
        normalized_evidence_id = _normalize_uuid(evidence_id or uuid4(), field="evidence_id")
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None
        assert normalized_dispatch_id is not None
        assert normalized_successor_generation is not None
        assert normalized_evidence_id is not None
        assert normalized_detail is not None

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if len(rows) != 1:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    operation = self._snapshot(rows[0])
                    if operation.admission_generation != normalized_generation:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_generation_mismatch",
                            _operation_detail(operation),
                        )
                    if operation.request_fingerprint != normalized_fingerprint:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_fingerprint_mismatch",
                            _operation_detail(operation),
                        )
                    post_launcher_recovery = is_post_launcher_recovery(operation)
                    if operation.status not in {"awaiting_successor", "completed"} and not post_launcher_recovery:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_evidence_status_rejected",
                            _operation_detail(operation),
                        )
                    if operation.dispatch_id != normalized_dispatch_id:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_dispatch_mismatch",
                            _operation_detail(operation),
                        )
                    binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
                    if str(normalized_successor_generation) != binding[
                        "successor_process_generation"
                    ]:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_generation_mismatch",
                            {**_operation_detail(operation), "component": normalized_component},
                        )
                    if normalized_component not in binding["launch_requirements"][
                        "required_components"
                    ]:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_component_not_required",
                            {**_operation_detail(operation), "component": normalized_component},
                        )
                    try:
                        normalized_detail = _validate_successor_component_detail(
                            component=normalized_component,
                            detail=normalized_detail,
                            binding=binding,
                        )
                    except ValueError as exc:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_component_detail_rejected",
                            {
                                **_operation_detail(operation),
                                "component": normalized_component,
                                "error": str(exc),
                            },
                        ) from exc
                    existing_rows = await self._rows(
                        db,
                        select(ManagedRestartSuccessorComponentEvidence)
                        .where(
                            ManagedRestartSuccessorComponentEvidence.operation_id == normalized_operation_id,
                            ManagedRestartSuccessorComponentEvidence.component == normalized_component,
                        )
                        .limit(2),
                    )
                    payload = {
                        "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
                        "operation_id": str(operation.operation_id),
                        "request_id": str(operation.request_id),
                        "admission_generation": operation.admission_generation,
                        "request_fingerprint": operation.request_fingerprint,
                        "manifest_digest": operation.manifest_digest,
                        "request_digest": operation.request_digest,
                        "dispatch_id": str(operation.dispatch_id),
                        "dispatch_binding_digest": operation.dispatch_binding_digest,
                        "component": normalized_component,
                        "successor_process_generation": str(normalized_successor_generation),
                        "ready": True,
                        "detail": normalized_detail,
                    }
                    digest = canonical_successor_component_evidence_digest(payload)
                    if existing_rows:
                        if len(existing_rows) != 1:
                            raise ManagedRestartOperationVerificationRequired(
                                "managed_restart_successor_component_cardinality_invalid",
                                {"operation_id": str(operation.operation_id), "component": normalized_component},
                            )
                        existing = self._component_snapshot(existing_rows[0], operation=operation)
                        if (
                            existing.successor_process_generation != normalized_successor_generation
                            or existing.evidence_payload != payload
                            or existing.evidence_digest != digest
                        ):
                            raise ManagedRestartTransitionRejected(
                                "managed_restart_successor_component_conflict",
                                {**_operation_detail(operation), "component": normalized_component},
                            )
                        await db.rollback()
                        return existing
                    if operation.status == "completed":
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_component_after_completion",
                            {**_operation_detail(operation), "component": normalized_component},
                        )
                    row = ManagedRestartSuccessorComponentEvidence(
                        evidence_id=normalized_evidence_id,
                        operation_id=normalized_operation_id,
                        component=normalized_component,
                        dispatch_id=normalized_dispatch_id,
                        successor_process_generation=normalized_successor_generation,
                        ready=True,
                        evidence_payload=payload,
                        evidence_digest=digest,
                        observed_at=normalized_observed_at,
                    )
                    db.add(row)
                    await db.flush()
                    candidate = self._component_snapshot(row, operation=operation)
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        fresh = await self._fresh_component(
                            operation=operation,
                            component=normalized_component,
                        )
                        if fresh == candidate:
                            return fresh
                        raise ManagedRestartOperationVerificationRequired(
                            "managed_restart_successor_component_commit_unverified",
                            {**_operation_detail(operation), "component": normalized_component},
                        ) from commit_exc
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    operation = await self._fresh_snapshot(operation_id=normalized_operation_id)
                    fresh = await self._fresh_component(operation=operation, component=normalized_component)
                    if fresh is not None:
                        if (
                            fresh.successor_process_generation == normalized_successor_generation
                            and fresh.evidence_payload.get("detail") == normalized_detail
                        ):
                            return fresh
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_component_conflict",
                            {**_operation_detail(operation), "component": normalized_component},
                        ) from exc
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_successor_component_integrity_failure",
                        {**_operation_detail(operation), "component": normalized_component},
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh_operation = await self._fresh_snapshot(operation_id=normalized_operation_id)
        fresh = await self._fresh_component(operation=fresh_operation, component=normalized_component)
        if fresh is None:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_successor_component_verification_missing",
                {"operation_id": str(normalized_operation_id), "component": normalized_component},
            )
        return fresh

    @staticmethod
    def _aggregate_successor_evidence(
        operation: ManagedRestartOperationSnapshot,
        receipts: Sequence[ManagedRestartSuccessorComponentEvidenceSnapshot],
    ) -> dict[str, Any]:
        binding = _validate_dispatch_binding(operation, operation.dispatch_binding)
        required = tuple(
            binding["launch_requirements"]["required_components"]
        )
        by_component = {receipt.component: receipt for receipt in receipts}
        if set(by_component) != set(required) or len(by_component) != len(receipts):
            raise ManagedRestartTransitionRejected(
                "managed_restart_successor_component_set_incomplete",
                {
                    **_operation_detail(operation),
                    "required_components": list(required),
                    "observed_components": sorted(by_component),
                },
            )
        expected_generation = UUID(binding["successor_process_generation"])
        if any(
            receipt.successor_process_generation != expected_generation
            for receipt in receipts
        ):
            raise ManagedRestartTransitionRejected(
                "managed_restart_successor_generation_ambiguous",
                _operation_detail(operation),
            )
        actual_generations = {
            component: str(
                by_component[component].evidence_payload["detail"][
                    "actual_process_generation"
                ]
            )
            for component in required
        }
        return {
            "schema_version": MANAGED_RESTART_DISPATCH_SCHEMA_VERSION,
            "operation_id": str(operation.operation_id),
            "request_id": str(operation.request_id),
            "admission_generation": operation.admission_generation,
            "request_fingerprint": operation.request_fingerprint,
            "manifest_digest": operation.manifest_digest,
            "request_digest": operation.request_digest,
            "dispatch_id": str(operation.dispatch_id),
            "dispatch_binding_digest": operation.dispatch_binding_digest,
            "challenge": binding["challenge"],
            "predecessor_process_generation": binding[
                "predecessor_process_generation"
            ],
            "successor_process_generation": binding["successor_process_generation"],
            "requirement_digest": binding["requirement_digest"],
            "expected_schema_revision": binding["expected_schema_revision"],
            "launcher_run_id": binding["launcher_run_id"],
            "launch_requirements": binding["launch_requirements"],
            "component_receipts": {
                component: {
                    "evidence_id": str(by_component[component].evidence_id),
                    "evidence_digest": by_component[component].evidence_digest,
                    "observed_at": by_component[component].observed_at.isoformat(),
                    "actual_process_generation": actual_generations[component],
                }
                for component in required
            },
            "ready": True,
        }


    async def complete_from_successor_components(
        self,
        *,
        operation_id: UUID | str,
        admission_generation: int,
        request_fingerprint: str,
    ) -> ManagedRestartOperationSnapshot:
        normalized_operation_id = _normalize_uuid(operation_id, field="operation_id")
        normalized_generation = _normalize_generation(admission_generation)
        normalized_fingerprint = _normalize_digest(request_fingerprint, field="request_fingerprint", required=True)
        assert normalized_operation_id is not None
        assert normalized_fingerprint is not None

        try:
            async with self._session_factory() as db:
                try:
                    await self._begin_serialized_write(db)
                    rows = await self._rows(
                        db,
                        self._identity_query(
                            operation_id=normalized_operation_id,
                            for_update=_dialect_name(db) in {"postgresql", "postgres"},
                        ),
                    )
                    if len(rows) != 1:
                        raise ManagedRestartOperationNotFound(
                            "managed_restart_operation_not_found",
                            {"operation_id": str(normalized_operation_id)},
                        )
                    model = rows[0]
                    operation = self._snapshot(model)
                    if operation.admission_generation != normalized_generation:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_generation_mismatch",
                            _operation_detail(operation),
                        )
                    if operation.request_fingerprint != normalized_fingerprint:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_operation_fingerprint_mismatch",
                            _operation_detail(operation),
                        )
                    post_launcher_recovery = is_post_launcher_recovery(operation)
                    if operation.status not in {"awaiting_successor", "completed"} and not post_launcher_recovery:
                        raise ManagedRestartTransitionRejected(
                            "managed_restart_successor_completion_status_rejected",
                            _operation_detail(operation),
                        )
                    evidence_rows = await self._rows(
                        db,
                        select(ManagedRestartSuccessorComponentEvidence)
                        .where(
                            ManagedRestartSuccessorComponentEvidence.operation_id == normalized_operation_id
                        )
                        .order_by(ManagedRestartSuccessorComponentEvidence.component.asc()),
                    )
                    receipts = [
                        self._component_snapshot(row, operation=operation)
                        for row in evidence_rows
                    ]
                    aggregate = self._aggregate_successor_evidence(operation, receipts)
                    aggregate_digest = canonical_successor_evidence_digest(aggregate)
                    if operation.status == "completed":
                        if (
                            operation.successor_evidence != aggregate
                            or operation.successor_evidence_digest != aggregate_digest
                        ):
                            raise ManagedRestartOperationVerificationRequired(
                                "managed_restart_successor_aggregate_mismatch",
                                _operation_detail(operation),
                            )
                        await db.rollback()
                        return operation
                    completed_at = datetime.now(UTC)
                    candidate = replace(
                        operation,
                        status="completed",
                        active_slot=None,
                        successor_evidence=aggregate,
                        successor_evidence_digest=aggregate_digest,
                        completed_at=completed_at,
                        updated_at=completed_at,
                    )
                    validate_managed_restart_operation_snapshot(candidate)
                    model.status = "completed"
                    model.active_slot = None
                    model.successor_evidence = aggregate
                    model.successor_evidence_digest = aggregate_digest
                    model.completed_at = completed_at
                    model.updated_at = completed_at
                    await db.flush()
                    try:
                        await db.commit()
                    except Exception as commit_exc:
                        await db.rollback()
                        return await self._reconcile_transition_commit_unknown(
                            expected=candidate,
                            prior_status=operation.status,
                            cause=commit_exc,
                        )
                except ManagedRestartOperationError:
                    await db.rollback()
                    raise
                except IntegrityError as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_successor_completion_integrity_failure",
                        {"operation_id": str(normalized_operation_id)},
                    ) from exc
                except Exception as exc:
                    await db.rollback()
                    raise ManagedRestartOperationVerificationRequired(
                        "managed_restart_successor_completion_failed",
                        {"operation_id": str(normalized_operation_id), "error": str(exc)},
                    ) from exc
        except ManagedRestartOperationError:
            raise

        fresh = await self._fresh_snapshot(operation_id=normalized_operation_id)
        if fresh.status != "completed" or fresh.active_slot is not None:
            raise ManagedRestartOperationVerificationRequired(
                "managed_restart_successor_completion_verification_mismatch",
                _operation_detail(fresh),
            )
        return fresh


__all__ = [
    "ACTIVE_MANAGED_RESTART_STATUSES",
    "TERMINAL_MANAGED_RESTART_STATUSES",
    "MANAGED_RESTART_STATUSES",
    "ManagedRestartOperationError",
    "ManagedRestartIdempotencyConflict",
    "ManagedRestartRequestIdentityConflict",
    "ManagedRestartActiveConflict",
    "ManagedRestartTransitionRejected",
    "ManagedRestartOperationNotFound",
    "ManagedRestartOperationVerificationRequired",
    "ManagedRestartOperationSnapshot",
    "ManagedRestartOperationCreateResult",
    "ManagedRestartSuccessorComponentEvidenceSnapshot",
    "ManagedRestartOperationService",
    "build_managed_restart_dispatch_binding",
    "canonical_dispatch_binding_digest",
    "canonical_managed_restart_requirement_digest",
    "canonical_managed_restart_payload_digest",
    "canonical_restart_request_fingerprint",
    "canonical_successor_component_evidence_digest",
    "canonical_successor_evidence_digest",
    "validate_managed_restart_operation_snapshot",
]
