"""Pure manifest and coverage contracts for distributed managed restart precommit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kait_os_main.services.execution.managed_restart_transition_barrier import (
    ManagedRestartTargetLease,
    canonical_managed_restart_digest,
)


class ManagedRestartCoverageError(RuntimeError):
    """A restart manifest or coverage observation is unsafe or malformed."""


@dataclass(frozen=True, slots=True)
class ManagedRestartManifestMember:
    execution_id: str
    lease_owner: str
    process_generation: str

    @property
    def lease_key(self) -> tuple[str, str, str]:
        return (self.execution_id, self.lease_owner, self.process_generation)

    def as_target(self) -> ManagedRestartTargetLease:
        return ManagedRestartTargetLease(
            execution_id=self.execution_id,
            lease_owner=self.lease_owner,
            process_generation=self.process_generation,
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "execution_id": self.execution_id,
            "lease_owner": self.lease_owner,
            "process_generation": self.process_generation,
        }


@dataclass(frozen=True, slots=True)
class ManagedRestartManifest:
    operation_id: str
    request_id: str
    admission_generation: int
    caller_execution_id: str | None
    members: tuple[ManagedRestartManifestMember, ...]
    manifest_digest: str
    request_digest: str


@dataclass(frozen=True, slots=True)
class ManagedRestartTargetObservation:
    request_committed: bool
    wake_hint_published: bool
    ack_committed: bool
    terminal_before_request: bool
    terminal_after_request: bool
    current_lease_owner: str | None
    current_process_generation: str | None
    ack_request_digest: str | None = None
    ack_lease_owner: str | None = None
    ack_process_generation: str | None = None
    request_digest_verified: bool = False
    request_lease_verified: bool = False
    checkpoint_committed: bool = False
    checkpoint_digest_verified: bool = False
    capsule_digest_verified: bool = False


@dataclass(frozen=True, slots=True)
class ManagedRestartCoverageMember:
    execution_id: str
    lease_owner: str
    process_generation: str
    classification: str
    safe: bool


@dataclass(frozen=True, slots=True)
class ManagedRestartCoverage:
    safe: bool
    members: tuple[ManagedRestartCoverageMember, ...]
    inventory_drift: bool


def _required_text(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ManagedRestartCoverageError(f"{field_name} is required")
    return text


def _status_text(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip().lower()


def _normalize_generation(value: Any) -> int:
    if isinstance(value, bool):
        raise ManagedRestartCoverageError("admission generation is invalid")
    try:
        generation = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedRestartCoverageError("admission generation is invalid") from exc
    if generation <= 0:
        raise ManagedRestartCoverageError("admission generation is invalid")
    return generation


def build_managed_restart_manifest(
    *,
    states: list[Any] | tuple[Any, ...],
    caller_execution_id: str | None,
    admission_generation: int,
    request_id: str,
    operation_id: str,
) -> ManagedRestartManifest:
    normalized_operation_id = _required_text(operation_id, field_name="operation_id")
    normalized_request_id = _required_text(request_id, field_name="request_id")
    normalized_generation = _normalize_generation(admission_generation)
    normalized_caller = str(caller_execution_id or "").strip() or None
    members: list[ManagedRestartManifestMember] = []
    seen_execution_ids: set[str] = set()

    for state in states:
        status = _status_text(getattr(state, "status", None))
        if status != "running":
            continue
        if getattr(state, "recovery_disposition", None) is not None:
            continue
        execution_id = str(getattr(state, "execution_id", None) or "").strip()
        if not execution_id:
            raise ManagedRestartCoverageError("malformed lease identity: missing execution_id")
        if execution_id == normalized_caller:
            continue
        lease_owner = str(getattr(state, "lease_owner", None) or "").strip()
        process_generation = str(
            getattr(state, "process_generation", None) or ""
        ).strip()
        if (
            not lease_owner
            or not process_generation
            or getattr(state, "lease_expires_at", None) is None
        ):
            raise ManagedRestartCoverageError(
                f"malformed lease identity for execution {execution_id}"
            )
        if execution_id in seen_execution_ids:
            raise ManagedRestartCoverageError(
                f"ambiguous running lease identity for execution {execution_id}"
            )
        seen_execution_ids.add(execution_id)
        members.append(
            ManagedRestartManifestMember(
                execution_id=execution_id,
                lease_owner=lease_owner,
                process_generation=process_generation,
            )
        )

    members.sort(key=lambda member: member.execution_id)
    manifest_payload = {
        "schema_version": 1,
        "operation_id": normalized_operation_id,
        "request_id": normalized_request_id,
        "admission_generation": normalized_generation,
        "caller_execution_id": normalized_caller,
        "members": [member.to_dict() for member in members],
    }
    manifest_digest = canonical_managed_restart_digest(manifest_payload)
    request_digest = canonical_managed_restart_digest(
        {**manifest_payload, "manifest_digest": manifest_digest}
    )
    return ManagedRestartManifest(
        operation_id=normalized_operation_id,
        request_id=normalized_request_id,
        admission_generation=normalized_generation,
        caller_execution_id=normalized_caller,
        members=tuple(members),
        manifest_digest=manifest_digest,
        request_digest=request_digest,
    )


def _classify_member(
    *,
    manifest: ManagedRestartManifest,
    member: ManagedRestartManifestMember,
    observation: ManagedRestartTargetObservation | None,
) -> str:
    if observation is None:
        return "UNREACHABLE"
    if observation.terminal_before_request:
        if observation.request_committed or observation.ack_committed:
            return "ACK_VERIFICATION_REQUIRED"
        return "TERMINAL_BEFORE_ACK"

    current_owner = str(observation.current_lease_owner or "").strip() or None
    current_generation = str(observation.current_process_generation or "").strip() or None
    if (
        current_owner not in (None, member.lease_owner)
        or current_generation not in (None, member.process_generation)
    ):
        return "LEASE_IDENTITY_CHANGED"
    if not observation.request_digest_verified or not observation.request_lease_verified:
        return "ACK_VERIFICATION_REQUIRED"
    if observation.terminal_after_request and not observation.ack_committed:
        return "UNREACHABLE"
    if not observation.request_committed:
        return "REQUEST_NOT_COMMITTED"
    if not observation.ack_committed:
        return "REQUEST_COMMITTED_DELIVERY_PENDING"
    if str(observation.ack_request_digest or "").strip() != manifest.request_digest:
        return "ACK_VERIFICATION_REQUIRED"
    if str(observation.ack_lease_owner or "").strip() != member.lease_owner:
        return "ACK_VERIFICATION_REQUIRED"
    if (
        str(observation.ack_process_generation or "").strip()
        != member.process_generation
    ):
        return "ACK_VERIFICATION_REQUIRED"
    if not observation.checkpoint_committed:
        return "MISSING_CHECKPOINT"
    if not observation.checkpoint_digest_verified or not observation.capsule_digest_verified:
        return "ACK_VERIFICATION_REQUIRED"
    return "ACK_COMMITTED"


def evaluate_managed_restart_coverage(
    *,
    manifest: ManagedRestartManifest,
    observations: dict[str, ManagedRestartTargetObservation],
    fresh_running_lease_keys: set[tuple[str, str, str]] | None = None,
) -> ManagedRestartCoverage:
    manifest_by_execution = {member.execution_id: member for member in manifest.members}
    fresh_keys = set(fresh_running_lease_keys) if fresh_running_lease_keys is not None else None
    fresh_by_execution: dict[str, set[tuple[str, str, str]]] = {}
    if fresh_keys is not None:
        for lease_key in fresh_keys:
            fresh_by_execution.setdefault(lease_key[0], set()).add(lease_key)
    unmanifested_fresh_keys = (
        {
            lease_key
            for lease_key in fresh_keys or set()
            if lease_key[0] not in manifest_by_execution
        }
        if fresh_keys is not None
        else set()
    )
    inventory_drift = bool(unmanifested_fresh_keys)
    coverage_members: list[ManagedRestartCoverageMember] = []

    for member in manifest.members:
        classification = _classify_member(
            manifest=manifest,
            member=member,
            observation=observations.get(member.execution_id),
        )
        if fresh_keys is not None:
            current_keys = fresh_by_execution.get(member.execution_id, set())
            if current_keys and member.lease_key not in current_keys:
                classification = "LEASE_IDENTITY_CHANGED"
                inventory_drift = True
        coverage_members.append(
            ManagedRestartCoverageMember(
                execution_id=member.execution_id,
                lease_owner=member.lease_owner,
                process_generation=member.process_generation,
                classification=classification,
                safe=classification in {"ACK_COMMITTED", "TERMINAL_BEFORE_ACK"},
            )
        )

    safe = not inventory_drift and all(member.safe for member in coverage_members)
    return ManagedRestartCoverage(
        safe=safe,
        members=tuple(coverage_members),
        inventory_drift=inventory_drift,
    )


__all__ = [
    "ManagedRestartCoverage",
    "ManagedRestartCoverageError",
    "ManagedRestartCoverageMember",
    "ManagedRestartManifest",
    "ManagedRestartManifestMember",
    "ManagedRestartTargetObservation",
    "build_managed_restart_manifest",
    "evaluate_managed_restart_coverage",
]
