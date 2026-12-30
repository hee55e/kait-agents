"""Expired-owner cleanup and generation-fenced recovery for Computer Use."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from dataclasses import replace
from types import ModuleType
from typing import TYPE_CHECKING
from uuid import uuid4

from kait_os_main.services.runtime.computer_use_local_coordination import owner_atomic

if TYPE_CHECKING:
    from .computer_use_owner_runtime import ComputerUseOwnerRegistry, SessionOwnershipRecord

_RECOVERY_LEASE_SECONDS = 30.0
_RECOVERY_MAX_ATTEMPTS = 3
_RECORD_TTL_SECONDS = 86_400
_LINEAGE_CREATE_TIME_TOLERANCE_SECONDS = 1.0


def _runtime_dependencies() -> ModuleType:
    """Resolve cleanup dependencies through the compatibility owner module."""

    from . import computer_use_owner_runtime

    return computer_use_owner_runtime


def _record_has_resource_authority(record: SessionOwnershipRecord) -> bool:
    return any(
        value is not None
        for value in (
            record.process_identity,
            record.windows_job_authority,
            record.manager_generation,
            record.supervisor_identity,
            record.native_activation_owner_identity,
        )
    )


# A process identity check that proves the recorded process is gone: none
# runs under that pid, or the pid now belongs to a process created later.
_PROCESS_GONE_REASONS = frozenset({"process_not_found", "create_time_mismatch"})


def release_supervisor_exit_proven(record: SessionOwnershipRecord) -> bool:
    """Whether the record's release supervisor (if any) has provably exited.

    The supervisor is a separate process that breaks away from the owner's
    job and outlives a crashed owner on purpose: it keeps releasing the
    session's held input (retrying across a secure desktop) and exits when its
    ledger is empty. It is never a kill target. While it may still run, the
    crashed session's cleanup is not proven, so neither recovery nor the host
    lease release happens.
    """
    return _process_exit_proven(record.supervisor_identity)


def _process_exit_proven(identity: Mapping[str, object] | None) -> bool:
    if identity is None:
        return True
    try:
        verdict = _runtime_dependencies().verify_process_identity(identity)
    except Exception:
        return False
    return isinstance(verdict, Mapping) and verdict.get("reason") in _PROCESS_GONE_REASONS


def _manual_no_resource_reconcile_eligible(
    record: SessionOwnershipRecord,
    verification: Mapping[str, object],
    *,
    now: float,
) -> bool:
    matching_count = verification.get("matching_process_count")
    if (
        record.native_activation_owner_identity is not None
        or
        verification.get("scope") != "cua_driver_pinned_command"
        or not isinstance(matching_count, int)
        or isinstance(matching_count, bool)
        or matching_count != 0
    ):
        return False
    recovery_lease_current = (
        record.recovery_epoch is not None
        and record.recovery_lease_expires_at is not None
        and record.recovery_lease_expires_at > now
    )
    return bool(
        record.state == "cleanup_pending"
        and record.cleanup_complete is False
        and record.lease_expires_at <= now
        and not recovery_lease_current
        and record.startup_outcome is None
        and not _record_has_resource_authority(record)
    )

async def reconcile_verified_no_resource(
    registry: ComputerUseOwnerRegistry,
    expected: SessionOwnershipRecord,
    *,
    verification: Mapping[str, object],
) -> tuple[bool, SessionOwnershipRecord | None]:
    """Exactly reconcile one legacy cleanup obligation after an external zero-process proof.

    This is intentionally not generic recovery: manager-proven startup outcomes use
    recover_expired_owner(). This repair path requires a caller-supplied pinned-command
    zero-process observation and compares the exact durable bytes plus owner, boot,
    generation, and recovery epoch fences before writing an ended tombstone.
    """

    key = registry._key_tuple(expected.user_id, expected.kait_session_id)
    now = time.time()
    if not _manual_no_resource_reconcile_eligible(
        expected,
        verification,
        now=now,
    ):
        return False, await registry.lookup(*key)

    ended = replace(
        expected,
        state="ended",
        cleanup_complete=True,
        cleanup_error=None,
        lease_expires_at=now,
        recovery_lease_expires_at=now,
        updated_at=now,
    )
    redis = await registry._get_coordination()
    if redis is not None:
        snapshot = registry._record_raw_snapshots.get(key)
        if snapshot is None or snapshot[0] != expected:
            current = await registry.lookup(*key)
            if current != expected:
                return False, current
            snapshot = registry._record_raw_snapshots.get(key)
        if snapshot is None or snapshot[0] != expected:
            return False, await registry.lookup(*key)
        expected_raw = snapshot[1]
        expected_has_recovery = expected.recovery_epoch is not None
        script = """
-- reconcile_verified_no_resource_v1
local current = redis.call('GET', KEYS[1])
if not current then return {0, ''} end
if current ~= ARGV[1] then return {0, current} end
local decoded = cjson.decode(current)
local process_identity = decoded['process_identity']
local job_authority = decoded['windows_job_authority']
local manager_generation = decoded['manager_generation']
local startup_outcome = decoded['startup_outcome']
local recovery_epoch = decoded['recovery_epoch']
local recovery_lease = decoded['recovery_lease_expires_at']
local has_process_identity = process_identity ~= nil and process_identity ~= cjson.null
local has_job_authority = job_authority ~= nil and job_authority ~= cjson.null
local has_manager_generation = manager_generation ~= nil and manager_generation ~= cjson.null
local has_startup_outcome = startup_outcome ~= nil and startup_outcome ~= cjson.null
local supervisor_identity = decoded['supervisor_identity']
local has_supervisor_identity = supervisor_identity ~= nil and supervisor_identity ~= cjson.null
local has_recovery = recovery_epoch ~= nil and recovery_epoch ~= cjson.null
local expected_has_recovery = ARGV[8] == '1'
if decoded['state'] ~= 'cleanup_pending'
  or decoded['cleanup_complete'] ~= false
  or decoded['owner_id'] ~= ARGV[4]
  or decoded['owner_boot_id'] ~= ARGV[5]
  or tonumber(decoded['generation']) ~= tonumber(ARGV[6])
  or tonumber(decoded['lease_expires_at']) > tonumber(ARGV[3])
  or (has_recovery and recovery_lease ~= nil and recovery_lease ~= cjson.null and tonumber(recovery_lease) > tonumber(ARGV[3]))
  or has_process_identity
  or has_job_authority
  or has_manager_generation
  or has_startup_outcome
  or has_supervisor_identity
  or has_recovery ~= expected_has_recovery
  or (has_recovery and recovery_epoch ~= ARGV[9])
then return {0, current} end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[7])
return {1, ARGV[2]}
"""
        reconciled, current_raw = await owner_atomic(
            redis, "reconcile", script,
            1,
            registry._record_key(*key),
            expected_raw,
            registry._encode(ended),
            now,
            expected.owner_id,
            expected.owner_boot_id,
            expected.generation,
            _RECORD_TTL_SECONDS,
            "1" if expected_has_recovery else "0",
            expected.recovery_epoch or "",
        )
        current = (
            type(expected).from_mapping(json.loads(current_raw))
            if current_raw
            else None
        )
        if int(reconciled) != 1:
            if current is None:
                registry._records.pop(key, None)
                registry._record_raw_snapshots.pop(key, None)
            else:
                registry._records[key] = current
                registry._record_raw_snapshots[key] = (current, str(current_raw))
            return False, current

    async with registry._lock:
        current = registry._records.get(key)
        if current != expected or not _manual_no_resource_reconcile_eligible(
            current,
            verification,
            now=now,
        ):
            return False, current
        registry._records[key] = ended
        registry._record_raw_snapshots[key] = (ended, registry._encode(ended))
        registry._owned_keys.setdefault(ended.owner_id, set()).add(key)
    return True, ended


async def claim_expired_recovery(
    registry: ComputerUseOwnerRegistry,
    record: SessionOwnershipRecord,
) -> tuple[bool, SessionOwnershipRecord | None]:
    if record.state == "ended":
        return False, record
    key = registry._key_tuple(record.user_id, record.kait_session_id)
    now = time.time()
    has_recovery = record.recovery_epoch is not None
    recovery_lease_current = (
        has_recovery
        and record.recovery_lease_expires_at is not None
        and record.recovery_lease_expires_at > now
    )
    if (not has_recovery and record.lease_current) or recovery_lease_current:
        return False, record
    attempts = max(0, record.recovery_attempts)
    if attempts >= _RECOVERY_MAX_ATTEMPTS and record.startup_outcome is None:
        return False, record
    same_claimant_resume = (
        has_recovery and record.recovery_owner_id == registry._recovery_owner_id
    )
    pending = replace(
        record,
        state="cleanup_pending",
        cleanup_complete=False,
        cleanup_error="owner_lease_expired",
        recovery_epoch=(
            record.recovery_epoch
            if same_claimant_resume
            else f"cuarecovery_{uuid4().hex}"
        ),
        recovery_owner_id=registry._recovery_owner_id,
        recovery_lease_expires_at=now + _RECOVERY_LEASE_SECONDS,
        recovery_attempts=attempts + 1,
        updated_at=now,
    )
    redis = await registry._get_coordination()
    if redis is not None:
        script = """
local current = redis.call('GET', KEYS[1])
if not current then return {0, ''} end
if current ~= ARGV[1] then return {0, current} end
local decoded = cjson.decode(current)
local recovery = decoded['recovery_epoch']
local has_recovery = recovery ~= nil and recovery ~= cjson.null
local recovery_lease = decoded['recovery_lease_expires_at']
local recovery_lease_current = has_recovery
  and recovery_lease ~= nil
  and recovery_lease ~= cjson.null
  and tonumber(recovery_lease) > tonumber(ARGV[3])
local attempts = tonumber(decoded['recovery_attempts']) or 0
local startup_outcome = decoded['startup_outcome']
local has_startup_outcome = startup_outcome ~= nil and startup_outcome ~= cjson.null
if decoded['state'] == 'ended'
  or (attempts >= tonumber(ARGV[4]) and not has_startup_outcome)
  or recovery_lease_current
  or (not has_recovery and tonumber(decoded['lease_expires_at']) > tonumber(ARGV[3]))
then return {0, current} end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[5])
return {1, ARGV[2]}
"""
        acquired, current_raw = await owner_atomic(
            redis, "recover", script,
            1,
            registry._record_key(*key),
            (
                registry._record_raw_snapshots[key][1]
                if (
                    key in registry._record_raw_snapshots
                    and registry._record_raw_snapshots[key][0] == record
                )
                else registry._encode(record)
            ),
            registry._encode(pending),
            now,
            _RECOVERY_MAX_ATTEMPTS,
            _RECORD_TTL_SECONDS,
        )
        current = (
            type(record).from_mapping(json.loads(current_raw))
            if current_raw
            else None
        )
        if int(acquired) != 1:
            if current is None:
                registry._records.pop(key, None)
                registry._record_raw_snapshots.pop(key, None)
            else:
                registry._records[key] = current
                registry._record_raw_snapshots[key] = (current, str(current_raw))
            return False, current
        registry._records[key] = pending
        registry._record_raw_snapshots[key] = (pending, registry._encode(pending))
        registry._owned_keys.setdefault(pending.owner_id, set()).add(key)
        return True, pending
    async with registry._lock:
        current = registry._records.get(key)
        if current != record:
            return False, current
        current_has_recovery = current.recovery_epoch is not None
        current_recovery_lease = current.recovery_lease_expires_at or 0.0
        if (
            current.state == "ended"
            or (
                current.recovery_attempts >= _RECOVERY_MAX_ATTEMPTS
                and current.startup_outcome is None
            )
            or (current_has_recovery and current_recovery_lease > now)
            or (not current_has_recovery and current.lease_current)
        ):
            return False, current
        registry._records[key] = pending
        registry._record_raw_snapshots[key] = (pending, registry._encode(pending))
        registry._owned_keys.setdefault(pending.owner_id, set()).add(key)
        return True, pending

async def publish_recovery_failure(
    registry: ComputerUseOwnerRegistry,
    pending: SessionOwnershipRecord,
    error: str,
) -> SessionOwnershipRecord:
    bounded_error = str(error)[:500]
    if pending.recovery_attempts >= _RECOVERY_MAX_ATTEMPTS:
        bounded_error = f"recovery_attempts_exhausted:{bounded_error}"[:500]
    failed = replace(
        pending,
        state="cleanup_pending",
        cleanup_complete=False,
        cleanup_error=bounded_error,
        recovery_lease_expires_at=time.time(),
    )
    if await registry.update(failed):
        latest = await registry.lookup(failed.user_id, failed.kait_session_id)
        return latest or pending
    latest = await registry.lookup(failed.user_id, failed.kait_session_id)
    return latest or pending

def _escaped_candidate_identity(candidate: Mapping[str, object]) -> dict[str, object] | None:
    try:
        pid = int(candidate.get("pid") or 0)
        create_time = float(candidate["create_time"])
    except (KeyError, TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    identity: dict[str, object] = {
        "identity_version": 1,
        "pid": pid,
        "create_time": create_time,
    }
    exe = candidate.get("exe")
    if isinstance(exe, str) and exe:
        identity["exe"] = exe
    cmdline = candidate.get("cmdline")
    if isinstance(cmdline, list) and cmdline:
        identity["cmdline"] = [str(item) for item in cmdline]
    return identity

def _eligible_escaped_candidates(
    scan: Mapping[str, object],
    *,
    lineage_deadline: float,
) -> list[Mapping[str, object]]:
    candidates: list[Mapping[str, object]] = []
    for candidate in scan.get("escaped_processes") or []:
        if not isinstance(candidate, Mapping) or candidate.get("parent_pid_match") is not True:
            continue
        create_time = candidate.get("create_time")
        if not isinstance(create_time, (int, float)):
            candidates.append(candidate)
            continue
        if float(create_time) <= lineage_deadline:
            candidates.append(candidate)
    return candidates

async def recover_expired_owner(
    registry: ComputerUseOwnerRegistry,
    record: SessionOwnershipRecord,
) -> SessionOwnershipRecord:
    if record.lease_current or record.state == "ended":
        return record
    # The driver's Job does not own the authority's synchronous activation
    # worker. A live/unmeasured controller must settle its own guard cleanup;
    # lease expiry and a dead release child cannot erase that obligation.
    if not _process_exit_proven(record.native_activation_owner_identity):
        return record
    if not release_supervisor_exit_proven(record):
        # The session's release supervisor may still hold input: nothing is
        # claimed, killed or ended until it has exited (the host lease stays).
        # No recovery attempt is spent; the next lookup, start or owner kill
        # checks again.
        return record

    claimed, pending = await registry._claim_expired_recovery(record)
    if not claimed:
        return pending or record
    if pending is None:  # Defensive: a successful claim always returns its durable record.
        return record


    if pending.startup_outcome is not None:
        if _record_has_resource_authority(pending):
            return await registry._publish_recovery_failure(
                pending,
                "startup_outcome_resource_conflict",
            )
        ended = replace(
            pending,
            state="ended",
            cleanup_complete=True,
            cleanup_error=None,
            lease_expires_at=time.time(),
            recovery_lease_expires_at=time.time(),
        )
        if not await registry.update(ended):
            latest = await registry.lookup(ended.user_id, ended.kait_session_id)
            return latest or pending
        latest = await registry.lookup(ended.user_id, ended.kait_session_id)
        return latest or ended

    identity = pending.process_identity
    dependencies = _runtime_dependencies()
    job_authority = dependencies.project_windows_job_authority(
        pending.windows_job_authority
    )
    if dependencies.sys.platform != "win32":
        return await registry._publish_recovery_failure(
            pending,
            "owner_loss_cleanup_requires_windows",
        )

    if job_authority is not None:
        try:
            job = dependencies.WindowsJobOwnership.try_open(job_authority)
            if job is None:
                if not identity:
                    return await registry._publish_recovery_failure(
                        pending,
                        "missing_process_identity_for_destroyed_job",
                    )
                verification = dependencies.verify_process_identity(identity)
                # A destroyed job whose root pid now belongs to a later process
                # is the same proof as a missing pid: the recorded root is gone
                # (``create_time_mismatch``). Accepting only ``process_not_found``
                # here left pid reuse as a permanent ``cleanup_pending`` block:
                # measured live after a managed restart, the old backend pid was
                # reused and every status/cancel/end/start refused forever with
                # ``destroyed_job_without_root_gone_evidence:create_time_mismatch``.
                # Nothing is killed on this path (kill_allowed is False for a
                # reused pid); only the record's own cleanup is settled.
                if verification.get("reason") not in _PROCESS_GONE_REASONS:
                    return await registry._publish_recovery_failure(
                        pending,
                        "destroyed_job_without_root_gone_evidence:"
                        f"{str(verification.get('reason') or 'verification_failed')[:420]}",
                    )
            else:
                try:
                    cleanup = await asyncio.to_thread(
                        job.terminate,
                        exit_code=1,
                        timeout_seconds=10.0,
                    )
                finally:
                    job.close()
                if cleanup.get("cleanup_complete") is not True:
                    return await registry._publish_recovery_failure(
                        pending,
                        str(cleanup.get("status") or "job_cleanup_incomplete"),
                    )
        except Exception as exc:
            return await registry._publish_recovery_failure(
                pending,
                f"windows_job_cleanup_failed:{exc}",
            )
    else:
        if not identity:
            return await registry._publish_recovery_failure(
                pending,
                "missing_process_identity",
            )
        legacy_failure = await _recover_legacy_process_identity(registry, 
            pending,
            identity,
            source_record=record,
        )
        if legacy_failure is not None:
            return legacy_failure

    ended = replace(
        pending,
        state="ended",
        cleanup_complete=True,
        cleanup_error=None,
        lease_expires_at=time.time(),
        recovery_lease_expires_at=time.time(),
    )
    if not await registry.update(ended):
        latest = await registry.lookup(ended.user_id, ended.kait_session_id)
        return latest or pending
    latest = await registry.lookup(ended.user_id, ended.kait_session_id)
    if not (
        latest is not None
        and latest.owner_id == ended.owner_id
        and latest.owner_boot_id == ended.owner_boot_id
        and latest.generation == ended.generation
        and latest.recovery_epoch == ended.recovery_epoch
        and latest.state == "ended"
        and latest.cleanup_complete is True
    ):
        return latest or pending
    return latest

async def _recover_legacy_process_identity(
    registry: ComputerUseOwnerRegistry,
    pending: SessionOwnershipRecord,
    identity: Mapping[str, object],
    *,
    source_record: SessionOwnershipRecord,
) -> SessionOwnershipRecord | None:
    lineage_deadline = max(
        float(source_record.updated_at),
        float(source_record.lease_expires_at),
        float(identity.get("create_time") or 0.0),
    ) + _LINEAGE_CREATE_TIME_TOLERANCE_SECONDS
    try:
        dependencies = _runtime_dependencies()
        verification = dependencies.verify_process_identity(identity)
        root_missing = verification.get("reason") == "process_not_found"
        if not root_missing and not (
            verification.get("matched") is True
            and verification.get("kill_allowed") is True
        ):
            return await registry._publish_recovery_failure(
                pending,
                "process_identity_mismatch:"
                f"{str(verification.get('reason') or 'verification_failed')[:440]}",
            )

        if not root_missing:
            cleanup = await dependencies.terminate_owned_process_tree(
                process=None,
                identity=identity,
                force=True,
                platform=dependencies.sys.platform,
            )
            if not cleanup.get("cleanup_complete"):
                cleanup_verification = cleanup.get("root_identity_verification")
                cleanup_reason = (
                    cleanup_verification.get("reason")
                    if isinstance(cleanup_verification, Mapping)
                    else None
                )
                if cleanup_reason != "process_not_found":
                    return await registry._publish_recovery_failure(
                        pending,
                        str(cleanup.get("status") or "cleanup_incomplete"),
                    )

        escaped = dependencies.collect_potential_escaped_processes(
            identity,
            limit=20,
            settle_seconds=0.2,
        )
        if escaped.get("available") is not True:
            return await registry._publish_recovery_failure(
                pending,
                "escaped_process_scan_unavailable:"
                f"{str(escaped.get('reason') or 'unknown')[:430]}",
            )
        if escaped.get("truncated") is True:
            return await registry._publish_recovery_failure(
                pending,
                "escaped_process_scan_truncated",
            )

        for candidate in _eligible_escaped_candidates(
            escaped,
            lineage_deadline=lineage_deadline,
        ):
            child_identity = _escaped_candidate_identity(candidate)
            if child_identity is None:
                return await registry._publish_recovery_failure(
                    pending,
                    "escaped_process_identity_incomplete",
                )
            child_verification = dependencies.verify_process_identity(child_identity)
            if child_verification.get("reason") == "process_not_found":
                continue
            if not (
                child_verification.get("matched") is True
                and child_verification.get("kill_allowed") is True
            ):
                return await registry._publish_recovery_failure(
                    pending,
                    "escaped_process_identity_mismatch:"
                    f"{str(child_verification.get('reason') or 'verification_failed')[:430]}",
                )
            child_cleanup = await dependencies.terminate_owned_process_tree(
                process=None,
                identity=child_identity,
                force=True,
                platform=dependencies.sys.platform,
            )
            if not child_cleanup.get("cleanup_complete"):
                child_cleanup_verification = child_cleanup.get(
                    "root_identity_verification"
                )
                child_cleanup_reason = (
                    child_cleanup_verification.get("reason")
                    if isinstance(child_cleanup_verification, Mapping)
                    else None
                )
                if child_cleanup_reason != "process_not_found":
                    return await registry._publish_recovery_failure(
                        pending,
                        "escaped_process_cleanup_incomplete",
                    )

        residual_scan = dependencies.collect_potential_escaped_processes(
            identity,
            limit=20,
            settle_seconds=0.2,
        )
        if residual_scan.get("available") is not True:
            return await registry._publish_recovery_failure(
                pending,
                "escaped_process_residual_scan_unavailable:"
                f"{str(residual_scan.get('reason') or 'unknown')[:420]}",
            )
        if residual_scan.get("truncated") is True:
            return await registry._publish_recovery_failure(
                pending,
                "escaped_process_residual_scan_truncated",
            )
        residuals = _eligible_escaped_candidates(
            residual_scan,
            lineage_deadline=lineage_deadline,
        )
        if residuals:
            return await registry._publish_recovery_failure(
                pending,
                f"escaped_process_residual:{len(residuals)}",
            )
    except Exception as exc:
        return await registry._publish_recovery_failure(pending, str(exc))

    return None


__all__ = [
    "claim_expired_recovery",
    "publish_recovery_failure",
    "reconcile_verified_no_resource",
    "recover_expired_owner",
    "release_supervisor_exit_proven",
]
