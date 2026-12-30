"""Startup successor recovery for expired execution leases.

This service does not replay the original input and never reuses the orphaned
execution row as a runnable execution. It terminalizes the orphan as durable
interrupted truth, then creates at most one linked continuation from committed
journal evidence. Unresolved or unknown tool barriers fail closed in HOLD.
"""

import hashlib
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from kait_os_main.crud.execution import crud_execution_event_journal, crud_execution_state
from kait_os_main.db_models.checkpoint_record import CheckpointRecord
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionRecoveryDisposition, ExecutionState, ExecutionStatus
from kait_os_main.services.execution import background_task_fact_recovery
from kait_os_main.services.execution import execution_recovery, execution_recovery_continuations, restart_admission
from kait_os_main.services.execution.background_task_fact_recovery import SessionFactory
from kait_os_main.services.execution.durable_transition_barrier import (
    transition_receipt_from_committed_journal_row,
    transition_receipt_from_dict,
)
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.hitl_runtime_state import validate_recursion_hitl_wait_receipt
from kait_os_main.services.execution.journal_writer import append_execution_event
from kait_os_main.services.execution.liveness_policy import RUNNER_LEASE_TTL_SECONDS, SHUTDOWN_RESUME_WINDOW_SECONDS
from kait_os_main.services.execution.orchestration_uow import SQLAlchemyOrchestrationUnitOfWork
from kait_os_main.services.execution.process_identity import (
    ExecutionProcessIdentity,
    build_execution_process_identity,
)
from kait_os_main.services.execution.recursion_hitl_decision import RECURSION_HITL_DECISION_EVENT_TYPE
from kait_os_main.services.execution.recursion_hitl_resume_admission import (
    RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE,
    coordinate_recursion_hitl_decision_resume,
    current_recursion_hitl_transition_clause,
)
from kait_os_main.services.execution.restart_recovery_classification import (
    RESTART_STOP_AUTHORITY_EVENT_TYPES,
    RestartRecoveryDecision,
    STARTUP_RECOVERY_EVENT_TYPE,
    STARTUP_RECOVERY_SOURCE,
    _TOOL_INTENT_EVENT_TYPES,
    classify_restart_recovery,
    event_data,
    is_managed_restart_process_restart_call,
    is_resumable_backend_interruption,
    normalize_text,
    recursion_hitl_wait_barrier_identity,
    restart_hold_categories,
    tool_barrier_identity,
)
from kait_os_main.services.execution.runtime_continuity import (
    RUNTIME_CONTINUITY_CHECKPOINT_EVENT,
    build_runtime_resume_capsule,
)
from kait_os_main.services.execution.session_continuation_admission import (
    get_session_continuation_admission,
    mark_session_continuation_candidate,
    recover_session_continuations_on_startup,
)
from kait_os_main.services.execution.tool_occurrence_settlement import TOOL_CLIENT_EVENT_TYPE as _TOOL_CLIENT_EVENT_TYPE
from kait_os_main.services.execution.tool_occurrence_settlement import TOOL_SETTLEMENT_POLICY, shell_background_terminal_settlements
from kait_os_main.services.execution.tool_occurrence_settlement import TOOL_TERMINAL_EVENT_TYPES as _TOOL_TERMINAL_EVENT_TYPES
from kait_os_main.services.execution.tool_occurrence_settlement import client_tool_event_is_terminal as _client_tool_event_is_terminal
from kait_os_main.services.execution.tool_occurrence_settlement import tool_terminal_event_is_semantically_settled as _tool_terminal_event_is_semantically_settled

logger = logging.getLogger(__name__)

STARTUP_RECOVERY_INPUT_SOURCE = "restart_continuation"
STARTUP_RECOVERY_ERROR_CODE = "EXECUTION_INTERRUPTED_BY_BACKEND_RESTART"
RESTART_HOLD_RECHECK_SOURCE_KIND = "restart_hold_recheck"
MANAGED_RESTART_CALLER_SOURCE_KIND = "managed_restart_caller"
DEFAULT_RECOVERY_BATCH_LIMIT = 100
MAX_RECOVERY_JOURNAL_EVENTS = 5000
# Interruption facts block continuation unless their recorded reason is a
# backend-caused stop. A user cancel or HITL pause in the journal must never be
# auto-resumed (resurrection vector), while a graceful backend shutdown writes
# exactly these facts and is the case restart continuity exists for.
EnqueueExecution = Callable[[str], Awaitable[None]]


def _managed_restart_deferred_report(
    report: dict[str, Any],
    *,
    deferred_reason: str = "managed_restart_operation_fenced",
) -> dict[str, Any]:
    """Return the shared quiet defer shape while preserving prior batch effects."""

    return {
        "actor_component": report.get("actor_component"),
        "lease_owner": report.get("lease_owner"),
        "process_generation": report.get("process_generation"),
        "deferred": True,
        "deferred_reason": deferred_reason,
        "status": "awaiting_managed_restart_completion",
        "reason": deferred_reason,
        "pending_reenqueue_attempts": int(
            report.get("pending_reenqueue_attempts", 0) or 0
        ),
        "direct_pending_candidate_count": int(
            report.get("direct_pending_candidate_count", 0) or 0
        ),
        "direct_pending_settled_count": int(
            report.get("direct_pending_settled_count", 0) or 0
        ),
        "direct_pending_skipped_count": int(
            report.get("direct_pending_skipped_count", 0) or 0
        ),
        "candidate_count": int(report.get("candidate_count", 0) or 0),
        "resume_candidate_count": int(report.get("resume_candidate_count", 0) or 0),
        "hold_recheck_candidate_count": int(
            report.get("hold_recheck_candidate_count", 0) or 0
        ),
        "hold_recheck_claimed_count": int(
            report.get("hold_recheck_claimed_count", 0) or 0
        ),
        "claimed_count": int(report.get("claimed_count", 0) or 0),
        "hold_count": int(report.get("hold_count", 0) or 0),
        "continuation_count": int(report.get("continuation_count", 0) or 0),
        "enqueued_count": int(report.get("enqueued_count", 0) or 0),
        "enqueue_failures": list(report.get("enqueue_failures") or []),
        "errors": list(report.get("errors") or []),
    }


def _verified_restart_hold_cut(source_state: Any) -> tuple[int, tuple[str, ...], tuple[str, ...]] | None:
    """Recover the exact journal cut and unresolved identities from a prior HOLD receipt."""

    error_info = getattr(source_state, "error_info", None)
    capsule = error_info.get("runtime_resume_capsule") if isinstance(error_info, dict) else None
    boundary = capsule.get("durable_boundary") if isinstance(capsule, dict) else None
    decision = capsule.get("recovery_decision") if isinstance(capsule, dict) else None
    cut_seq = boundary.get("latest_event_seq") if isinstance(boundary, dict) else None
    if isinstance(cut_seq, bool) or not isinstance(cut_seq, int) or cut_seq <= 0:
        return None
    if not isinstance(decision, dict):
        return None
    unresolved = tuple(
        str(value).strip()
        for value in decision.get("unresolved_tool_barriers") or []
        if str(value).strip()
    )
    unknown = tuple(
        str(value).strip()
        for value in decision.get("unknown_tool_barriers") or []
        if str(value).strip()
    )
    return cut_seq, unresolved, unknown


def _restart_hold_recheck_decision_digest(data: Mapping[str, Any]) -> str:
    """Digest of one recheck decision, used as part of its idempotency identity.

    A restart recheck is a judgment, not a one-shot transition: the same
    execution is judged again whenever the barrier that refused it is repaired.
    Keying it by path alone made the first refusal permanent - the repaired
    recheck then tried to write a different payload under the same idempotency
    key and was rejected as an identity/payload mismatch, so the row could never
    leave the refusal even after the barrier itself was fixed.

    Keying by the full decision payload keeps a retry of the same attempt
    idempotent while letting a changed judgment become a new durable fact. The
    digest covers exactly the payload that the idempotency check compares, so the
    key and the payload comparison can never disagree.
    """

    encoded = json.dumps(dict(data), sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


async def _list_restart_recovery_events(
    *,
    db: Any,
    source_state: Any,
    source_execution_id: UUID,
    is_restart_hold_recheck: bool,
) -> tuple[list[Any], bool, tuple[str, ...], tuple[str, ...]]:
    """Read a bounded classification window without hiding pre-cut unresolved facts."""

    verified_cut = _verified_restart_hold_cut(source_state) if is_restart_hold_recheck else None
    if verified_cut is None:
        rows = await crud_execution_event_journal.list_execution_events(
            db,
            execution_id=source_execution_id,
            limit=MAX_RECOVERY_JOURNAL_EVENTS + 1,
        )
        return rows[:MAX_RECOVERY_JOURNAL_EVENTS], len(rows) > MAX_RECOVERY_JOURNAL_EVENTS, (), ()

    # Small journals can be reclassified from actual producer evidence, including
    # pre-cut shell completions that an older policy did not understand. Keep
    # the established suffix paging path for journals exceeding the scan bound.
    full_rows = await crud_execution_event_journal.list_execution_events(
        db, execution_id=source_execution_id, limit=MAX_RECOVERY_JOURNAL_EVENTS + 1,
    )
    if len(full_rows) <= MAX_RECOVERY_JOURNAL_EVENTS:
        contiguous = [getattr(r, "seq", None) for r in full_rows] == list(range(1, len(full_rows) + 1))
        if not contiguous:
            return full_rows, True, verified_cut[1], verified_cut[2]
        return full_rows, False, (), ()

    cut_seq, unresolved, unknown = verified_cut
    cut_rows = await crud_execution_event_journal.list_execution_events(
        db,
        execution_id=source_execution_id,
        after_seq=cut_seq - 1,
        limit=1,
    )
    if len(cut_rows) != 1 or int(getattr(cut_rows[0], "seq", 0) or 0) != cut_seq:
        return [], True, unresolved, unknown
    suffix = await crud_execution_event_journal.list_execution_events(
        db,
        execution_id=source_execution_id,
        after_seq=cut_seq,
        limit=MAX_RECOVERY_JOURNAL_EVENTS + 1,
    )
    # The capsule carries only tool barriers. Stopping authority recorded at or
    # before the cut (an accepted stop, a non-resumable interruption, a
    # conflicting terminal) is re-read as the actual rows, in journal order, so
    # the recheck decides exactly what the full journal would.
    authority = list(
        (
            await db.execute(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.execution_id == source_execution_id,
                    ExecutionEventJournal.seq <= cut_seq,
                    ExecutionEventJournal.event_type.in_(sorted(RESTART_STOP_AUTHORITY_EVENT_TYPES)),
                )
                .order_by(ExecutionEventJournal.seq.asc())
                .limit(MAX_RECOVERY_JOURNAL_EVENTS + 1)
            )
        )
        .scalars()
        .all()
    )
    return (
        [*authority[:MAX_RECOVERY_JOURNAL_EVENTS], *suffix[:MAX_RECOVERY_JOURNAL_EVENTS]],
        len(suffix) > MAX_RECOVERY_JOURNAL_EVENTS or len(authority) > MAX_RECOVERY_JOURNAL_EVENTS,
        unresolved,
        unknown,
    )


async def _verified_managed_caller_hold_ids(
    *,
    db: Any,
    source_state: Any,
    events: list[Any],
    journal_truncated: bool,
) -> frozenset[str]:
    """Verify exact server-authored HOLD against its original cut and DB operation.

    No journal/state repair occurs here. Digest checks bind existing operation
    evidence; they are not transition receipts and do not authorize tool replay.
    """
    if journal_truncated or len(events) > MAX_RECOVERY_JOURNAL_EVENTS:
        return frozenset()
    if [getattr(r, "seq", None) for r in events] != list(range(1, len(events) + 1)):
        return frozenset()
    from kait_os_main.db_models.managed_restart_operation import ManagedRestartOperation
    from kait_os_main.services.execution.managed_restart_operation_service import (
        ManagedRestartOperationSnapshot,
        canonical_dispatch_binding_digest,
        canonical_managed_restart_payload_digest,
        canonical_successor_evidence_digest,
        validate_managed_restart_operation_snapshot,
    )
    from kait_os_main.services.execution.runtime_continuity import canonical_runtime_continuity_digest

    info = source_state.error_info if isinstance(source_state.error_info, dict) else {}
    current = info.get("runtime_resume_capsule")
    if (
        not isinstance(current, dict)
        or info.get("code") != STARTUP_RECOVERY_ERROR_CODE
        or info.get("explicit_user_action") is True
        or info.get("reason_category") == "hitl"
        or info.get("reason") != "backend_restart_orphaned_execution"
    ):
        return frozenset()
    candidates = [
        r
        for r in events
        if getattr(r, "event_type", None) == STARTUP_RECOVERY_EVENT_TYPE
        and event_data(r).get("reason") == "managed_restart_caller_resume"
    ]
    if len(candidates) != 1:
        return frozenset()
    row = candidates[0]
    data = event_data(row)
    capsule = data.get("runtime_resume_capsule")
    if (
        not isinstance(capsule, dict)
        or capsule.get("schema_version") != "runtime_resume_capsule.v1"
        or capsule.get("interrupt_mode") != "save"
        or not isinstance(capsule.get("scope"), dict)
        or not isinstance(current.get("scope"), dict)
    ):
        return frozenset()
    expected_scope = {
        "source_execution_id": str(source_state.execution_id),
        "session_id": str(source_state.session_id),
        "ai_instance_id": str(source_state.ai_instance_id),
    }
    if any(not getattr(source_state, k, None) for k in ("execution_id", "session_id", "ai_instance_id", "user_id")):
        return frozenset()
    if any(
        capsule.get("scope", {}).get(k) != v or current.get("scope", {}).get(k) != v for k, v in expected_scope.items()
    ):
        return frozenset()
    if any(
        str(getattr(r, key, "")) != str(getattr(source_state, key))
        for r in events
        for key in ("execution_id", "session_id", "ai_instance_id", "user_id")
    ):
        return frozenset()
    try:
        op_id = UUID(str(capsule["managed_restart_operation_id"]))
    except (KeyError, ValueError, TypeError):
        return frozenset()
    if current.get("managed_restart_operation_id") != str(op_id) or data.get("managed_restart_operation_id") != str(
        op_id
    ):
        return frozenset()
    origin = {"journal_id": str(row.journal_id), "capsule_digest": canonical_runtime_continuity_digest(capsule)}
    if current != capsule and current.get("managed_caller_hold_origin") != origin:
        return frozenset()
    boundary, recorded = capsule.get("durable_boundary"), capsule.get("recovery_decision")
    if not isinstance(boundary, dict) or not isinstance(recorded, dict):
        return frozenset()
    cut = boundary.get("latest_event_seq")
    if type(cut) is not int or not 0 < cut < row.seq or boundary.get("journal_event_count") != cut:
        return frozenset()
    prefix = events[:cut]
    if len(prefix) != cut or prefix[-1].event_type != boundary.get("latest_event_type"):
        return frozenset()
    provenance = capsule.get("provenance")
    if not isinstance(provenance, dict):
        return frozenset()
    checkpoint = next((r for r in prefix if r.seq == provenance.get("checkpoint_seq")), None)
    if checkpoint is None or str(checkpoint.journal_id) != provenance.get("checkpoint_event_id"):
        return frozenset()
    if not (
        row.source == STARTUP_RECOVERY_SOURCE
        and row.idempotency_key == f"startup_recovery_managed_restart_caller:{op_id}:{source_state.execution_id}"
        and data.get("terminalized") is True
        and data.get("previous_status") == ExecutionStatus.RUNNING
        and data.get("explicit_user_action") is not True
        and data.get("reason_category") != "hitl"
        and data.get("status") == ExecutionStatus.INTERRUPTED
        and data.get("recovery_disposition")
        == recorded.get("disposition")
        == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
        and recorded.get("automatic_continuation_admitted") is False
        and recorded.get("unknown_tool_barriers") == []
        and isinstance(recorded.get("unresolved_tool_barriers"), list)
        and recorded["unresolved_tool_barriers"]
        and data.get("continuation_execution_id") is None
    ):
        return frozenset()
    observed_calls = {
        tool_barrier_identity(event_data(r)) for r in prefix
        if r.event_type in _TOOL_INTENT_EVENT_TYPES
    }
    recorded_calls = recorded["unresolved_tool_barriers"]
    if any(not isinstance(identity, str) or identity not in observed_calls for identity in recorded_calls):
        return frozenset()
    if len(set(recorded_calls)) != len(recorded_calls):
        return frozenset()
    operation = (
        await db.execute(select(ManagedRestartOperation).where(ManagedRestartOperation.operation_id == op_id))
    ).scalar_one_or_none()
    if operation is None or operation.status != "completed" or operation.completed_at is None:
        return frozenset()
    if str(operation.caller_execution_id) != str(source_state.execution_id) or operation.active_slot is not None:
        return frozenset()
    # Digests prove self-consistency, not canonical operation semantics. Reuse
    # the lifecycle owner's complete manifest/request/dispatch/successor gate.
    try:
        validate_managed_restart_operation_snapshot(ManagedRestartOperationSnapshot.from_model(operation))
    except (TypeError, ValueError):
        return frozenset()
    manifest, binding, successor = operation.manifest_payload, operation.dispatch_binding, operation.successor_evidence
    if not all(isinstance(v, dict) and v for v in (manifest, binding, successor)):
        return frozenset()
    if not (
        canonical_managed_restart_payload_digest(manifest) == operation.manifest_digest
        and canonical_dispatch_binding_digest(binding) == operation.dispatch_binding_digest
        and canonical_successor_evidence_digest(successor) == operation.successor_evidence_digest
        and manifest.get("caller_execution_id") == str(source_state.execution_id)
        and all(
            manifest.get(k) == v
            for k, v in {
                "operation_id": str(op_id),
                "request_id": str(operation.request_id),
                "admission_generation": operation.admission_generation,
            }.items()
        )
        and all(
            binding.get(k) == v
            for k, v in {
                "operation_id": str(op_id),
                "request_id": str(operation.request_id),
                "dispatch_id": str(operation.dispatch_id),
                "admission_generation": operation.admission_generation,
                "manifest_digest": operation.manifest_digest,
                "request_digest": operation.request_digest,
                "request_fingerprint": operation.request_fingerprint,
            }.items()
        )
    ):
        return frozenset()
    # Bind the original restart receipt, not merely a later HOLD's operation ID.
    restart_results = []
    for candidate in prefix:
        item = event_data(candidate)
        result = item.get("result")
        detail = result.get("data") if isinstance(result, dict) else None
        if (candidate.event_type == "tool_result" and is_managed_restart_process_restart_call(item)
                and isinstance(result, dict) and result.get("success") is True
                and isinstance(detail, dict) and detail.get("action") == "process_restart"
                and detail.get("operation_id") == str(op_id)):
            restart_results.append(candidate)
    if len(restart_results) != 1:
        return frozenset()
    restart_result = restart_results[0]
    restart_identity = tool_barrier_identity(event_data(restart_result))
    if restart_identity is None or not restart_identity.startswith("call:"):
        return frozenset()
    restart_calls = [r for r in prefix if r.event_type in _TOOL_INTENT_EVENT_TYPES
                     and tool_barrier_identity(event_data(r)) == restart_identity]
    same_results = [r for r in prefix if r.event_type in _TOOL_TERMINAL_EVENT_TYPES
                    and tool_barrier_identity(event_data(r)) == restart_identity]
    if (not restart_calls or len(restart_calls) > 2 or len(same_results) != 1
            or len({r.event_type for r in restart_calls}) != len(restart_calls)
            or max(r.seq for r in restart_calls) >= restart_result.seq
            or any(r.source != "recursion_tool_barrier" or not is_managed_restart_process_restart_call(event_data(r))
                   for r in restart_calls)):
        return frozenset()
    if restart_result.source != "recursion_tool_barrier" and not (
        restart_result.source == STARTUP_RECOVERY_SOURCE
        and restart_result.idempotency_key == f"managed_restart_caller_tool_result:{op_id}:{restart_identity[5:]}"
    ):
        return frozenset()
    return frozenset({str(row.journal_id)})


async def _reconcile_completed_managed_restart_tool_result(
    *,
    db: Any,
    source_state: Any,
    events: list[Any],
    managed_restart_operation_id: UUID,
    now: datetime,
) -> Any | None:
    """Close the one caller-owned restart tool occurrence after successor completion."""

    pending_by_identity: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in events:
        event_type = str(getattr(row, "event_type", "") or "").strip()
        data = event_data(row)
        identity = tool_barrier_identity(data)
        if identity is None:
            continue
        if event_type in _TOOL_INTENT_EVENT_TYPES:
            pending_by_identity[identity].append(data)
            continue
        if (
            event_type in _TOOL_TERMINAL_EVENT_TYPES
            and _tool_terminal_event_is_semantically_settled(event_type, data)
        ) or (
            event_type == _TOOL_CLIENT_EVENT_TYPE
            and _client_tool_event_is_terminal(data)
        ):
            pending = pending_by_identity.get(identity)
            if pending:
                pending.pop(0)
                if not pending:
                    pending_by_identity.pop(identity, None)

    candidates = [
        data
        for pending in pending_by_identity.values()
        for data in pending
        if is_managed_restart_process_restart_call(data)
    ]
    if len(candidates) != 1:
        return None
    call_data = candidates[0]
    tool_call_id = normalize_text(
        call_data.get("tool_call_id")
        or call_data.get("tool_use_id")
        or call_data.get("id")
    )
    if tool_call_id is None:
        return None
    tool_name = normalize_text(
        call_data.get("tool_name") or call_data.get("name")
    ) or "admin"
    tool_args = call_data.get("tool_args")
    if not isinstance(tool_args, dict):
        tool_args = call_data.get("arguments")
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except (TypeError, ValueError, json.JSONDecodeError):
            tool_args = {}
    if not isinstance(tool_args, dict):
        tool_args = {}

    return await append_execution_event(
        db,
        execution_id=getattr(source_state, "execution_id"),
        event_type="tool_result",
        data={
            # This result settles the original occurrence, not a new tool step.
            # Preserve only scope fields witnessed by that exact durable call.
            **{
                key: call_data[key]
                for key in (
                    "execution_id", "turn_id", "iteration", "step",
                    "recursion_occurrence_group", "recursion_occurrence_index", "group_id",
                )
                if call_data.get(key) is not None
            },
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "tool_args": tool_args,
            "status": "completed",
            "completed": True,
            "result": {
                "success": True,
                "data": {
                    "action": "process_restart",
                    "operation_id": str(managed_restart_operation_id),
                    "operation_status": "completed",
                    "restart_completed": True,
                    "continuation_delivery": STARTUP_RECOVERY_INPUT_SOURCE,
                },
            },
        },
        session_id=getattr(source_state, "session_id", None),
        ai_instance_id=getattr(source_state, "ai_instance_id", None),
        user_id=getattr(source_state, "user_id", None),
        turn_id=getattr(_latest_checkpoint(events), "turn_id", None),
        source=STARTUP_RECOVERY_SOURCE,
        idempotency_key=(
            f"managed_restart_caller_tool_result:"
            f"{managed_restart_operation_id}:{tool_call_id}"
        ),
        created_at=now,
    )


async def _summarize_restart_hold_inventory(
    *,
    session_factory: SessionFactory,
    limit: int,
) -> dict[str, Any]:
    """Return bounded active HOLD inventory grouped by durable cause and owner signal."""

    async with session_factory() as db:
        states = await execution_recovery.list_restart_recovery_holds(
            db,
            recovery_error_code=STARTUP_RECOVERY_ERROR_CODE,
            limit=max(1, int(limit)),
        )
        execution_ids = [UUID(str(state.execution_id)) for state in states]
        events_by_execution: dict[UUID, list[ExecutionEventJournal]] = defaultdict(list)
        if execution_ids:
            result = await db.execute(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.execution_id.in_(execution_ids),
                    ExecutionEventJournal.event_type.in_(tuple(_TOOL_INTENT_EVENT_TYPES)),
                )
                .order_by(
                    ExecutionEventJournal.execution_id.asc(),
                    ExecutionEventJournal.seq.asc(),
                )
            )
            for row in result.scalars().all():
                events_by_execution[UUID(str(row.execution_id))].append(row)

    reason_counts: Counter[str] = Counter()
    category_counts: Counter[str] = Counter()
    samples: list[dict[str, Any]] = []
    for state in states:
        execution_id = UUID(str(state.execution_id))
        events = events_by_execution.get(execution_id, [])
        error_info = state.error_info if isinstance(state.error_info, dict) else {}
        capsule = (
            error_info.get("runtime_resume_capsule")
            if isinstance(error_info.get("runtime_resume_capsule"), dict)
            else {}
        )
        recovery_decision = (
            capsule.get("recovery_decision")
            if isinstance(capsule.get("recovery_decision"), dict)
            else {}
        )
        decision = RestartRecoveryDecision(
            disposition=str(
                recovery_decision.get("disposition")
                or ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
            ),
            should_continue=False,
            reason=str(recovery_decision.get("reason") or "unclassified_restart_hold"),
            unresolved_tool_barriers=tuple(
                str(value)
                for value in recovery_decision.get("unresolved_tool_barriers") or []
            ),
            unknown_tool_barriers=tuple(
                str(value)
                for value in recovery_decision.get("unknown_tool_barriers") or []
            ),
            dispatched_tool_barriers=tuple(
                str(value)
                for value in recovery_decision.get("dispatched_tool_barriers") or []
            ),
        )
        reason_counts[decision.reason] += 1
        categories = restart_hold_categories(events, decision)
        category_counts.update(categories)
        if len(samples) < 10:
            input_data = state.input_data if isinstance(state.input_data, dict) else {}
            samples.append(
                {
                    "execution_id": str(execution_id),
                    "input_source": normalize_text(input_data.get("source")),
                    "reason": decision.reason,
                    "categories": list(categories),
                    "unresolved_barrier_count": len(decision.unresolved_tool_barriers),
                    "unknown_barrier_count": len(decision.unknown_tool_barriers),
                }
            )
    return {
        "active_count": len(states),
        "reason_counts": dict(sorted(reason_counts.items())),
        "category_counts": dict(sorted(category_counts.items())),
        "samples": samples,
        "inventory_limit": max(1, int(limit)),
    }


async def _validate_pending_recursion_hitl_wait_candidate(
    *,
    db: Any,
    session_factory: SessionFactory,
    source_state: Any,
    events: list[Any],
) -> dict[str, Any] | None:
    """Validate the exact parked wait checkpoint against committed DB evidence."""

    if not events:
        return None
    source_execution_id = normalize_text(getattr(source_state, "execution_id", None))
    source_session_id = normalize_text(getattr(source_state, "session_id", None))
    source_user_id = normalize_text(getattr(source_state, "user_id", None))
    source_ai_instance_id = normalize_text(getattr(source_state, "ai_instance_id", None))
    if not all(
        (
            source_execution_id,
            source_session_id,
            source_user_id,
            source_ai_instance_id,
        )
    ):
        return None

    terminal_identities: set[str] = set()
    for row in events:
        event_type = str(getattr(row, "event_type", "") or "").strip()
        if event_type not in _TOOL_TERMINAL_EVENT_TYPES:
            continue
        data = event_data(row)
        identity = tool_barrier_identity(data)
        if identity and _tool_terminal_event_is_semantically_settled(event_type, data):
            terminal_identities.add(identity)

    wait_rows = [
        row
        for row in events
        if str(getattr(row, "event_type", "") or "").strip()
        == "recursion_hitl_wait_admission"
    ]
    for wait_row in reversed(wait_rows):
        wait_data = event_data(wait_row)
        barrier_identity = recursion_hitl_wait_barrier_identity(wait_data)
        if barrier_identity is None or barrier_identity in terminal_identities:
            continue
        checkpoint_id = normalize_text(wait_data.get("checkpoint_id"))
        if checkpoint_id is None:
            continue
        checkpoint = await db.get(CheckpointRecord, checkpoint_id)
        if checkpoint is None or str(getattr(checkpoint, "namespace", "") or "") != "recursion":
            continue
        payload = getattr(checkpoint, "payload", None)
        if not isinstance(payload, dict):
            continue
        receipt_data = payload.get("durable_transition_receipt")
        hitl_info = payload.get("hitl_info")
        if not isinstance(receipt_data, dict) or not isinstance(hitl_info, dict):
            continue
        if (
            normalize_text(payload.get("execution_id")) != source_execution_id
            or normalize_text(getattr(checkpoint, "session_id", None)) != source_session_id
            or normalize_text(getattr(checkpoint, "user_id", None)) != source_user_id
            or normalize_text(getattr(checkpoint, "ai_instance_id", None))
            != source_ai_instance_id
            or normalize_text(hitl_info.get("tool_call_id"))
            != normalize_text(wait_data.get("tool_call_id"))
        ):
            continue
        try:
            receipt = transition_receipt_from_dict(receipt_data)
        except Exception:
            logger.warning(
                "Startup recovery rejected malformed recursion HITL transition receipt "
                "for execution %s checkpoint %s",
                source_execution_id,
                checkpoint_id,
                exc_info=True,
            )
            continue
        validation = await validate_recursion_hitl_wait_receipt(
            receipt,
            unit_of_work=SQLAlchemyOrchestrationUnitOfWork(
                session_factory=lambda **_kwargs: session_factory()
            ),
        )
        if not validation.accepted or validation.receipt is None:
            continue
        current_tail_seq = validation.current_tail_seq
        if not isinstance(current_tail_seq, int) or current_tail_seq < receipt.committed_seq:
            continue
        return {
            "checkpoint_id": checkpoint_id,
            "transition_id": validation.receipt.transition_id,
            "committed_seq": validation.receipt.committed_seq,
            "journal_watermark": current_tail_seq,
            "validation_status": validation.status.value,
            "tool_call_id": normalize_text(hitl_info.get("tool_call_id")),
            "tool_name": normalize_text(hitl_info.get("tool_name")) or "ask",
            "interrupt_type": normalize_text(hitl_info.get("interrupt_type")) or "approval",
            "recursion_id": normalize_text(payload.get("recursion_id")),
            "step": payload.get("step"),
            "iteration": payload.get("iteration"),
        }
    return None


def _latest_checkpoint(events: list[Any]) -> Any | None:
    for row in reversed(events):
        if str(getattr(row, "event_type", "") or "").strip() == RUNTIME_CONTINUITY_CHECKPOINT_EVENT:
            return row
    return events[-1] if events else None


def _build_recovery_capsule(
    *,
    source_state: Any,
    events: list[Any],
    decision: RestartRecoveryDecision,
    managed_restart_operation_id: UUID | None = None,
) -> dict[str, Any]:
    checkpoint = _latest_checkpoint(events)
    checkpoint_data = event_data(checkpoint) if checkpoint is not None else {}
    turn_id = normalize_text(getattr(checkpoint, "turn_id", None)) if checkpoint is not None else None
    if turn_id is None:
        for row in reversed(events):
            turn_id = normalize_text(getattr(row, "turn_id", None))
            if turn_id:
                break

    capsule = build_runtime_resume_capsule(
        execution_id=getattr(source_state, "execution_id", None),
        turn_id=turn_id,
        session_id=getattr(source_state, "session_id", None),
        ai_instance_id=getattr(source_state, "ai_instance_id", None),
        message_id=checkpoint_data.get("message_id") or checkpoint_data.get("projected_message_id"),
        reason="backend_restart_orphaned_execution",
        interrupt_mode="save",
        checkpoint_id=getattr(checkpoint, "journal_id", None) if checkpoint is not None else None,
        checkpoint_seq=getattr(checkpoint, "seq", 0) if checkpoint is not None else 0,
    )
    capsule["recovery_decision"] = {
        "disposition": decision.disposition,
        "reason": decision.reason,
        "automatic_continuation_admitted": decision.should_continue,
        "unresolved_tool_barriers": list(decision.unresolved_tool_barriers),
        "unknown_tool_barriers": list(decision.unknown_tool_barriers),
        "dispatched_tool_barriers": list(decision.dispatched_tool_barriers),
    }
    if decision.should_continue and any(row.event_type == "shell_background_task" and event_data(row).get("status") == "failed" for row in events):
        settled = shell_background_terminal_settlements(events, include_failed_exit=True)
        failures = [
            {"seq": row.seq, "tool_call_id": event_data(row)["tool_call_id"], "exit_code": event_data(row)["exit_code"]}
            for row in events if row.seq in settled and row.event_type == "shell_background_task" and event_data(row).get("status") == "failed"
        ]
        if failures:
            capsule["observed_shell_failures"] = failures[-16:]
    capsule["durable_boundary"] = {
        "journal_event_count": len(events),
        "latest_event_type": normalize_text(getattr(events[-1], "event_type", None)) if events else None,
        "latest_event_seq": int(getattr(events[-1], "seq", 0) or 0) if events else 0,
    }
    if managed_restart_operation_id is not None:
        capsule["managed_restart_operation_id"] = str(managed_restart_operation_id)
    if decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED:
        capsule["recursion_hitl_wait_pending"] = True
    return capsule


def _build_restart_continuation_input(
    *,
    source_state: Any,
    continuation_execution_id: UUID,
    capsule: dict[str, Any],
    managed_restart_operation_id: UUID | None = None,
) -> dict[str, Any]:
    source_execution_id = str(getattr(source_state, "execution_id", "") or "")
    capsule_json = json.dumps(capsule, ensure_ascii=False, sort_keys=True)
    return mark_session_continuation_candidate(
        {
            "source": STARTUP_RECOVERY_INPUT_SOURCE,
            "ai_instance_id": str(getattr(source_state, "ai_instance_id", "") or ""),
            "session_id": str(getattr(source_state, "session_id", "") or "") or None,
            "user_message": (
                "A predecessor execution was interrupted. "
                "An observed_shell_failures entry is a finished failure, not a successful change or a retry request. "
                "A tool call listed in recovery_decision.dispatched_tool_barriers had already started when the cut "
                "happened, so its outcome is unknown rather than failed. A call in unresolved_tool_barriers or "
                "unknown_tool_barriers was not confirmed to have started and was not replayed. "
                "Inspect any partial effects before further action. Do not repeat an already attempted command blindly. "
                "Do not replay the original input and do not rerun any tool without a durable terminal result. "
                "First verify the last committed boundary in the restart capsule, then continue only the unfinished work "
                f"and produce the pending response. Restart capsule: {capsule_json}"
            ),
            "input_type": "text",
            "attachments": [],
            "metadata": {
                "source": STARTUP_RECOVERY_INPUT_SOURCE,
                "restart_continuation": True,
                "continuation_execution_id": str(continuation_execution_id),
                "source_execution_id": source_execution_id,
                "managed_restart_operation_id": (
                    str(managed_restart_operation_id)
                    if managed_restart_operation_id is not None
                    else None
                ),
                "runtime_resume_capsule": capsule,
                "actor": {
                    "kind": "owner_user",
                    "origin": "supervisor_injection",
                    "id": str(getattr(source_state, "user_id", "") or ""),
                    "account_id": str(getattr(source_state, "user_id", "") or ""),
                },
                "restart_recovery_actor": {
                    "kind": "restart_recovery",
                    "origin": STARTUP_RECOVERY_SOURCE,
                    "id": source_execution_id,
                },
                "is_meta": True,
                "visibility": "model_context",
                "user_visible_projection": False,
                "exclude_from_compaction_original_user_prompt": True,
            },
            "interrupt_mode": "save",
        },
        source=STARTUP_RECOVERY_INPUT_SOURCE,
    )


def _build_source_error_info(
    *,
    decision: RestartRecoveryDecision,
    capsule: dict[str, Any],
    continuation_execution_id: UUID | None,
) -> dict[str, Any]:
    return {
        "message": (
            "Execution lease expired. Automatic continuation is on hold because a tool call "
            "could not be safely settled; the call was not replayed by recovery."
            if decision.disposition == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
            else "Execution interrupted after its process lease expired"
        ),
        "code": STARTUP_RECOVERY_ERROR_CODE,
        "reason": (
            "hitl"
            if decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
            else "backend_restart_orphaned_execution"
        ),
        "reason_category": (
            "hitl"
            if decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
            else "restart_recovery"
        ),
        "recoverable": (
            decision.should_continue
            or decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED
        ),
        "recovery_disposition": decision.disposition,
        "continuation_execution_id": str(continuation_execution_id) if continuation_execution_id else None,
        "unresolved_tool_barriers": list(decision.unresolved_tool_barriers),
        "unknown_tool_barriers": list(decision.unknown_tool_barriers),
        "dispatched_tool_barriers": list(decision.dispatched_tool_barriers),
        "runtime_resume_capsule": capsule,
    }


def _merge_accepted_stop_into_recovery_error_info(
    error_info: dict[str, Any],
    *,
    events: list[Any],
) -> dict[str, Any]:
    """Keep an accepted stop visible when restart recovery ends its RUNNING row.

    The stop intent (and its actor) outranks the backend-restart reason for every
    reason-only consumer (worker_fact parent wake, delegation queue gate, AI
    restart gates). The recovery fields stay, and ``code`` stays the restart
    code: restart worker_fact reconciliation selects its candidates by it.
    """
    from kait_os_main.services.execution.execution_cancel_request import (
        explicit_stop_error_info,
        resolve_effective_stop_intent,
    )
    from kait_os_main.services.execution.restart_recovery_classification import (
        EXPLICIT_STOP_REQUESTED_EVENT_TYPE,
    )

    intent = resolve_effective_stop_intent(
        event_data(row)
        for row in events
        if str(getattr(row, "event_type", "") or "").strip() == EXPLICIT_STOP_REQUESTED_EVENT_TYPE
    )
    if intent is None:
        return error_info
    merged = explicit_stop_error_info(intent, superseded=error_info)
    merged["code"] = STARTUP_RECOVERY_ERROR_CODE
    return merged


def _build_resumed_interrupted_error_info(
    *,
    source_state: Any,
    decision: RestartRecoveryDecision,
    capsule: dict[str, Any],
    continuation_execution_id: UUID | None,
) -> dict[str, Any]:
    """Keep the original interruption truth; append the resume judgement."""
    error_info = dict(getattr(source_state, "error_info", None) or {})
    error_info.update(
        {
            "recoverable": decision.should_continue,
            "recovery_disposition": decision.disposition,
            "recovery_source": "shutdown_interrupted_resume",
            "continuation_execution_id": str(continuation_execution_id) if continuation_execution_id else None,
            "unresolved_tool_barriers": list(decision.unresolved_tool_barriers),
            "unknown_tool_barriers": list(decision.unknown_tool_barriers),
            "dispatched_tool_barriers": list(decision.dispatched_tool_barriers),
            "runtime_resume_capsule": capsule,
        }
    )
    return error_info


async def _record_pending_enqueue_result(
    *,
    session_factory: SessionFactory,
    execution_id: UUID,
    error: BaseException | None,
) -> None:
    error_info = None
    if error is not None:
        error_info = {
            "message": str(error) or error.__class__.__name__,
            "code": "RESTART_CONTINUATION_ENQUEUE_FAILED",
            "source": STARTUP_RECOVERY_SOURCE,
            "recoverable": True,
        }
    async with session_factory() as db:
        await execution_recovery_continuations.set_pending_recovery_continuation_enqueue_error(
            db,
            execution_id=execution_id,
            error_info=error_info,
        )
        await db.commit()


async def _recover_one_source(
    *,
    session_factory: SessionFactory,
    enqueue_execution: EnqueueExecution,
    process_identity: ExecutionProcessIdentity,
    source_execution_id: UUID,
    now: datetime,
    source_kind: str = "expired_running",
    managed_restart_operation_id: UUID | None = None,
    preserve_only: bool = False,
) -> dict[str, Any]:
    continuation_execution_id: UUID | None = None
    continuation_status: str | None = None
    decision: RestartRecoveryDecision | None = None
    is_shutdown_resume = source_kind == "shutdown_interrupted"
    is_restart_hold_recheck = source_kind == RESTART_HOLD_RECHECK_SOURCE_KIND
    is_managed_restart_caller = source_kind == MANAGED_RESTART_CALLER_SOURCE_KIND

    async with session_factory() as db:
        if is_restart_hold_recheck:
            source_state = await execution_recovery.claim_restart_recovery_hold_for_recheck(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
                recovery_error_code=STARTUP_RECOVERY_ERROR_CODE,
                eligible_before=now,
                now=now,
            )
        elif is_managed_restart_caller:
            source_state = await execution_recovery.claim_managed_restart_caller_execution_for_resume(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
                now=now,
            )
        elif is_shutdown_resume:
            source_state = await execution_recovery.claim_shutdown_interrupted_execution_for_resume(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
                now=now,
            )
        else:
            source_state = await execution_recovery.claim_expired_execution_for_recovery(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                lease_ttl_seconds=RUNNER_LEASE_TTL_SECONDS,
                now=now,
            )
        if source_state is None:
            return {"claimed": False, "source_execution_id": str(source_execution_id)}
        recovery_slot_receipt = getattr(
            source_state,
            "_session_runnable_slot_receipt",
            None,
        )
        if (
            getattr(source_state, "session_id", None) is not None
            and recovery_slot_receipt is None
        ):
            raise RuntimeError(
                "session-bound recovery claim omitted slot epoch receipt for "
                f"{source_execution_id}"
            )

        (
            events,
            journal_truncated,
            initial_unresolved_tool_barriers,
            initial_unknown_tool_barriers,
        ) = await _list_restart_recovery_events(
            db=db,
            source_state=source_state,
            source_execution_id=source_execution_id,
            is_restart_hold_recheck=is_restart_hold_recheck,
        )
        if is_managed_restart_caller and managed_restart_operation_id is not None:
            reconciled_result = await _reconcile_completed_managed_restart_tool_result(
                db=db,
                source_state=source_state,
                events=events,
                managed_restart_operation_id=managed_restart_operation_id,
                now=now,
            )
            if reconciled_result is not None:
                events = [*events, reconciled_result]
        verified_managed_holds = await _verified_managed_caller_hold_ids(
            db=db, source_state=source_state, events=events, journal_truncated=journal_truncated,
        ) if is_restart_hold_recheck else frozenset()
        decision = classify_restart_recovery(
            events,
            journal_truncated=journal_truncated,
            managed_restart_operation_id=(
                managed_restart_operation_id if is_managed_restart_caller else None
            ),
            initial_unresolved_tool_barriers=initial_unresolved_tool_barriers,
            initial_unknown_tool_barriers=initial_unknown_tool_barriers,
            verified_managed_caller_hold_journal_ids=verified_managed_holds,
        )
        # A person's stop is recorded on the source row, not always replayed as a
        # journal event. Classification reads the journal, so re-assert the
        # Owner's stop here: an interrupted row that declares explicit user
        # action or a HITL pause must never be auto-resumed, whatever the journal
        # says about the in-flight tool. This is the one precedence the resume
        # policy keeps - the human said stop.
        source_error_info = (
            source_state.error_info if isinstance(source_state.error_info, dict) else {}
        )
        if decision.should_continue and (
            source_error_info.get("explicit_user_action") is True
            or str(source_error_info.get("reason_category") or "").strip().lower() == "hitl"
        ):
            decision = RestartRecoveryDecision(
                disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
                should_continue=False,
                reason="explicit_stop_requested",
                unresolved_tool_barriers=decision.unresolved_tool_barriers,
                unknown_tool_barriers=decision.unknown_tool_barriers,
            )
        # A login follow-up turn is a one-shot successor: once a runner starts it the
        # offer is consumed, so generic orphan recovery must not mint a second model
        # turn. This is not a GitHub rule; it holds for every login follow-up source,
        # current and legacy names alike.
        from kait_os_main.services.execution.owner_login_offer import LOGIN_FOLLOWUP_SOURCES

        if ((source_state.input_data or {}).get("source") in LOGIN_FOLLOWUP_SOURCES
                and decision.reason != "explicit_stop_requested"):
            decision = RestartRecoveryDecision(
                disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
                should_continue=False, reason="login_followup_already_started",
                unresolved_tool_barriers=decision.unresolved_tool_barriers,
                unknown_tool_barriers=decision.unknown_tool_barriers,
            )
        recursion_hitl_wait_evidence: dict[str, Any] | None = None
        if decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED:
            recursion_hitl_wait_evidence = (
                await _validate_pending_recursion_hitl_wait_candidate(
                    db=db,
                    session_factory=session_factory,
                    source_state=source_state,
                    events=events,
                )
            )
            if recursion_hitl_wait_evidence is None:
                decision = RestartRecoveryDecision(
                    disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
                    should_continue=False,
                    reason="recursion_hitl_wait_evidence_invalid",
                )

        existing_continuation = await execution_recovery_continuations.get_recovery_continuation_for_source(
            db,
            source_execution_id=source_execution_id,
        )
        if preserve_only:
            # Preservation-only reconciliation records a HOLD/verification state
            # and nothing else. The fresh in-transaction decision is the
            # authority, not whatever an outside precheck saw. Existing children
            # are refused before any work. A continuing classification gets a
            # read-only history preflight below: only its rejection can turn
            # this request into a durable verification HOLD.
            refused_reason: str | None = None
            if existing_continuation is not None:
                refused_reason = "preserve_only_existing_continuation"
            if refused_reason is not None:
                await db.rollback()
                return {
                    "claimed": False,
                    "source_execution_id": str(source_execution_id),
                    "refused": True,
                    "refused_reason": refused_reason,
                    "classified_disposition": str(decision.disposition),
                }
        if decision.should_continue and existing_continuation is None:
            # The claimed runnable slot fences later Owner work.  Persist the
            # closed recovery tail in this transaction before a child can read
            # normal (durable-only) history. A read-only preflight rejection is
            # durable verification HOLD, not an endlessly rolled-back claim.
            # Writer/DB failures still roll back the entire transaction.
            from kait_os_main.services.execution.journal_recovery import (
                RestartJournalTailVerificationRequired,
                persist_closed_restart_journal_tail,
            )

            try:
                await persist_closed_restart_journal_tail(
                    db, source_state=source_state, events=events,
                    **({"allow_materialization": False} if preserve_only else {}),
                )
            except RestartJournalTailVerificationRequired as exc:
                decision = RestartRecoveryDecision(
                    disposition=ExecutionRecoveryDisposition.VERIFICATION_REQUIRED,
                    should_continue=False,
                    reason=exc.reason,
                )

        if preserve_only and decision.should_continue:
            # Preflight proved no quarantine reason. Preservation may neither
            # materialize history nor create/admit even a covered continuation.
            await db.rollback()
            return {
                "claimed": False,
                "source_execution_id": str(source_execution_id),
                "refused": True,
                "refused_reason": "preserve_only_source_would_continue",
                "classified_disposition": str(decision.disposition),
            }

        if decision.should_continue:
            continuation_execution_id = (
                getattr(existing_continuation, "execution_id", None) if existing_continuation is not None else uuid4()
            )
            continuation_status = (
                str(getattr(existing_continuation, "status", "") or "").strip().lower()
                if existing_continuation is not None
                else ExecutionStatus.PENDING
            )

        capsule = _build_recovery_capsule(
            source_state=source_state,
            events=events,
            decision=decision,
            managed_restart_operation_id=(
                managed_restart_operation_id if is_managed_restart_caller else None
            ),
        )
        if is_restart_hold_recheck:
            capsule["tool_settlement_policy"] = TOOL_SETTLEMENT_POLICY
            if verified_managed_holds:
                from kait_os_main.services.execution.runtime_continuity import canonical_runtime_continuity_digest
                origin_row = next(r for r in events if str(r.journal_id) in verified_managed_holds)
                origin_capsule = event_data(origin_row)["runtime_resume_capsule"]
                capsule["managed_restart_operation_id"] = origin_capsule["managed_restart_operation_id"]
                capsule["managed_caller_hold_origin"] = {
                    "journal_id": str(origin_row.journal_id),
                    "capsule_digest": canonical_runtime_continuity_digest(origin_capsule),
                }
            else:
                previous_info = source_state.error_info if isinstance(source_state.error_info, dict) else {}
                previous_capsule = previous_info.get("runtime_resume_capsule") or {}
                if previous_capsule.get("managed_restart_operation_id"):
                    capsule["managed_restart_operation_id"] = previous_capsule["managed_restart_operation_id"]
        if recursion_hitl_wait_evidence is not None:
            capsule["recursion_hitl_wait"] = recursion_hitl_wait_evidence
        source_was_interrupted = (
            str(getattr(source_state, "status", "") or "").strip().lower()
            == ExecutionStatus.INTERRUPTED
        )
        if source_was_interrupted:
            error_info = _build_resumed_interrupted_error_info(
                source_state=source_state,
                decision=decision,
                capsule=capsule,
                continuation_execution_id=continuation_execution_id,
            )
        else:
            error_info = _build_source_error_info(
                decision=decision,
                capsule=capsule,
                continuation_execution_id=continuation_execution_id,
            )
            if decision.reason == "explicit_stop_requested":
                error_info = _merge_accepted_stop_into_recovery_error_info(
                    error_info,
                    events=events,
                )
        should_record_decision = not (
            is_restart_hold_recheck
            and decision.disposition == ExecutionRecoveryDisposition.HOLD_UNRESOLVED_TOOL
        )
        if should_record_decision:
            if is_managed_restart_caller:
                decision_reason = "managed_restart_caller_resume"
            elif is_shutdown_resume:
                decision_reason = "backend_shutdown_interrupted_resume"
            elif is_restart_hold_recheck:
                decision_reason = "backend_restart_hold_recheck"
            else:
                decision_reason = "backend_restart_orphaned_execution"
            decision_data: dict[str, Any] = {
                "status": ExecutionStatus.INTERRUPTED,
                "previous_status": (
                    ExecutionStatus.INTERRUPTED
                    if source_was_interrupted or is_restart_hold_recheck
                    else ExecutionStatus.RUNNING
                ),
                "reason": decision_reason,
                "terminalized": not (
                    source_was_interrupted or is_restart_hold_recheck
                ),
                "recovery_disposition": decision.disposition,
                "continuation_execution_id": (
                    str(continuation_execution_id) if continuation_execution_id else None
                ),
                "runtime_resume_capsule": capsule,
                "managed_restart_operation_id": (
                    str(managed_restart_operation_id)
                    if is_managed_restart_caller
                    and managed_restart_operation_id is not None
                    else None
                ),
                "successor_actor": {
                    "lease_owner": process_identity.lease_owner,
                    "process_generation": process_identity.process_generation,
                },
                "successor_slot_epoch": getattr(
                    recovery_slot_receipt,
                    "owner_epoch",
                    None,
                ),
            }
            if is_managed_restart_caller:
                idempotency_key = (
                    f"startup_recovery_managed_restart_caller:"
                    f"{managed_restart_operation_id}:{source_execution_id}"
                )
            elif is_shutdown_resume:
                idempotency_key = f"startup_recovery_resume:{source_execution_id}"
            elif is_restart_hold_recheck:
                # A recheck is a judgment, not a one-shot transition: the same
                # execution is judged again after the barrier that refused it is
                # repaired. A path-only key made the first refusal permanent by
                # colliding with the next, different judgment.
                idempotency_key = (
                    f"startup_recovery_hold_recheck:{source_execution_id}:"
                    f"{_restart_hold_recheck_decision_digest(decision_data)}"
                )
            else:
                idempotency_key = f"startup_recovery_terminal:{source_execution_id}"
            await append_execution_event(
                db,
                execution_id=source_execution_id,
                event_type=(
                    "restart_recovery_decision"
                    if source_was_interrupted or is_restart_hold_recheck
                    else STARTUP_RECOVERY_EVENT_TYPE
                ),
                data=decision_data,
                session_id=getattr(source_state, "session_id", None),
                ai_instance_id=getattr(source_state, "ai_instance_id", None),
                user_id=getattr(source_state, "user_id", None),
                turn_id=getattr(_latest_checkpoint(events), "turn_id", None),
                source=STARTUP_RECOVERY_SOURCE,
                idempotency_key=idempotency_key,
                created_at=now,
            )
        if source_was_interrupted or is_restart_hold_recheck:
            recovery_recorded = await execution_recovery.finalize_interrupted_execution_recovery(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                recovery_disposition=decision.disposition,
                error_info=error_info,
                slot_receipt=recovery_slot_receipt,
                now=now,
            )
        elif decision.disposition == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED:
            recovery_recorded = (
                await execution_recovery.park_claimed_execution_for_recursion_hitl(
                    db,
                    execution_id=source_execution_id,
                    lease_owner=process_identity.lease_owner,
                    process_generation=process_identity.process_generation,
                    error_info=error_info,
                    slot_receipt=recovery_slot_receipt,
                    now=now,
                )
            )
        else:
            recovery_recorded = await execution_recovery.terminalize_claimed_execution_for_recovery(
                db,
                execution_id=source_execution_id,
                lease_owner=process_identity.lease_owner,
                process_generation=process_identity.process_generation,
                recovery_disposition=decision.disposition,
                error_info=error_info,
                slot_receipt=recovery_slot_receipt,
                now=now,
            )
        if not recovery_recorded:
            raise RuntimeError(f"lost startup recovery claim for execution {source_execution_id}")

        created = False
        if decision.should_continue and existing_continuation is None and continuation_execution_id is not None:
            input_data = _build_restart_continuation_input(
                source_state=source_state,
                continuation_execution_id=continuation_execution_id,
                capsule=capsule,
                managed_restart_operation_id=(
                    managed_restart_operation_id if is_managed_restart_caller else None
                ),
            )
            try:
                await crud_execution_state.create_execution_state(
                    db=db,
                    execution_id=continuation_execution_id,
                    session_id=getattr(source_state, "session_id", None),
                    ai_instance_id=source_state.ai_instance_id,
                    user_id=source_state.user_id,
                    input_data=input_data,
                    recovery_source_execution_id=source_execution_id,
                )
            except restart_admission.RestartAdmissionBlockedError as exc:
                deferred_fence_reason = restart_admission.transient_admission_fence_reason(
                    exc.detail
                )
                if deferred_fence_reason is None:
                    raise
                # The fence may close after the central preflight but before the
                # linked continuation insert. All recovery effects share this
                # transaction, so rollback restores the exact predecessor.
                await db.rollback()
                return {
                    "claimed": False,
                    "source_execution_id": str(source_execution_id),
                    "deferred": True,
                    "deferred_reason": deferred_fence_reason,
                    "status": "awaiting_managed_restart_completion",
                    "reason": deferred_fence_reason,
                }
            created = True

        elif (
            decision.should_continue
            and existing_continuation is not None
            and continuation_execution_id is not None
            and continuation_status in {"", ExecutionStatus.PENDING}
            and not get_session_continuation_admission(existing_continuation)
        ):
            existing_continuation.input_data = mark_session_continuation_candidate(
                existing_continuation.input_data
                if isinstance(getattr(existing_continuation, "input_data", None), dict)
                else {},
                source=STARTUP_RECOVERY_INPUT_SOURCE,
            )
        await db.commit()

    enqueued = False
    deferred = False
    deferred_reason: str | None = None
    enqueue_error = None
    admission_recovery: dict[str, Any] | None = None
    if continuation_execution_id is not None and continuation_status in {"", ExecutionStatus.PENDING}:
        admission_recovery = await recover_session_continuations_on_startup(
            session_factory=session_factory,
            enqueue_execution=enqueue_execution,
            batch_limit=1,
            now=now,
            execution_ids=[continuation_execution_id],
        )
        enqueued = str(continuation_execution_id) in set(
            admission_recovery.get("enqueued_execution_ids") or []
        )
        enqueue_failures = list(admission_recovery.get("enqueue_failures") or [])
        if enqueue_failures:
            enqueue_error = str(enqueue_failures[0].get("error") or "queue unavailable")
            await _record_pending_enqueue_result(
                session_factory=session_factory,
                execution_id=continuation_execution_id,
                error=RuntimeError(enqueue_error),
            )
        else:
            await _record_pending_enqueue_result(
                session_factory=session_factory,
                execution_id=continuation_execution_id,
                error=None,
            )
            deferred = not enqueued
            if deferred:
                deferred_reason = "session_scope_blocked"

    return {
        "claimed": True,
        "source_execution_id": str(source_execution_id),
        "disposition": decision.disposition if decision is not None else None,
        "continuation_execution_id": str(continuation_execution_id) if continuation_execution_id else None,
        "continuation_created": created,
        "enqueued": enqueued,
        "deferred": deferred,
        "deferred_reason": deferred_reason,
        "enqueue_error": enqueue_error,
        "admission_recovery": admission_recovery,
    }


async def _bridge_committed_recursion_hitl_decisions_on_startup(
    *,
    session_factory: SessionFactory,
    enqueue_execution: EnqueueExecution,
    process_identity: ExecutionProcessIdentity,
    batch_limit: int,
) -> dict[str, Any]:
    """Admit committed decisions on parked sources through the normal coordinator."""

    report: dict[str, Any] = {
        "candidate_count": 0,
        "admitted_count": 0,
        "enqueued_count": 0,
        "continuation_execution_ids": [],
        "stale_skipped_count": 0,
        "errors": [],
    }
    # A parked source whose session already moved on to a later execution is
    # history: the owner's answer was consumed by that later turn. Re-admitting
    # it would fork a second continuation for an already-answered wait, and
    # every startup logged the refusal as an error. Staleness is decided by the
    # session's own history, exactly as the HOLD capsule guard in
    # execution_recovery does, and applied before LIMIT so stale rows cannot
    # starve a genuinely answered wait.
    newer_state = aliased(ExecutionState)
    stale_clause = (
        select(newer_state.execution_id)
        .where(
            newer_state.session_id == ExecutionState.session_id,
            newer_state.created_at > ExecutionState.created_at,
        )
        .exists()
    )
    parked_scope = (
        ExecutionState.status == ExecutionStatus.INTERRUPTED,
        ExecutionState.recovery_disposition
        == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED,
        # Apply current-phase eligibility before LIMIT: historical
        # answers must not fill the batch ahead of genuinely answered waits.
        select(ExecutionEventJournal.execution_id).where(
            current_recursion_hitl_transition_clause(ExecutionState.execution_id),
        ).exists(),
    )
    async with session_factory() as db:
        result = await db.execute(
            select(ExecutionState)
            .where(*parked_scope, ~stale_clause)
            .order_by(ExecutionState.updated_at.asc(), ExecutionState.execution_id.asc())
            .limit(max(1, int(batch_limit)))
        )
        parked = list(result.scalars().all())
        stale_count = await db.scalar(
            select(func.count()).select_from(ExecutionState).where(*parked_scope, stale_clause)
        )
    report["stale_skipped_count"] = int(stale_count or 0)

    for source_state in parked:
        source_execution_id = UUID(str(source_state.execution_id))
        async with session_factory() as db:
            journal_result = await db.execute(
                select(ExecutionEventJournal)
                .where(
                    current_recursion_hitl_transition_clause(source_execution_id),
                )
                .order_by(ExecutionEventJournal.seq.asc())
            )
            transition_rows = list(journal_result.scalars().all())
        decision_rows = [
            row
            for row in transition_rows
            if row.event_type == RECURSION_HITL_DECISION_EVENT_TYPE
        ]
        admission_rows = [
            row
            for row in transition_rows
            if row.event_type == RECURSION_HITL_RESUME_ADMISSION_EVENT_TYPE
        ]
        if not decision_rows:
            if admission_rows:
                report["errors"].append(
                    {
                        "execution_id": str(source_execution_id),
                        "error": "recursion_hitl_resume_admission_without_committed_decision",
                    }
                )
            continue
        report["candidate_count"] += 1
        try:
            decision_receipt = transition_receipt_from_committed_journal_row(
                decision_rows[-1]
            )
            coordinated = await coordinate_recursion_hitl_decision_resume(
                source_execution_id=source_execution_id,
                decision_receipt=decision_receipt,
                session_factory=session_factory,
                enqueue_execution=enqueue_execution,
                process_identity=process_identity,
            )
        except Exception as exc:
            logger.exception(
                "[StartupRecovery] Committed recursion HITL decision bridge failed for %s",
                source_execution_id,
            )
            report["errors"].append(
                {
                    "execution_id": str(source_execution_id),
                    "error": str(exc) or exc.__class__.__name__,
                }
            )
            continue
        admission = coordinated["admission"]
        report["admitted_count"] += 1
        report["enqueued_count"] += 1 if coordinated.get("enqueued") else 0
        report["continuation_execution_ids"].append(
            admission.continuation_execution_id
        )
    return report


async def recover_startup_execution(
    *,
    actor_component: str,
    source_execution_id: UUID,
    source_kind: str = "expired_running",
    session_factory: SessionFactory | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
    preserve_only: bool = False,
) -> dict[str, Any]:
    """Recover exactly one eligible source without global pending/candidate scans.

    ``preserve_only`` is the conservative single-source mode: the source is
    reconciled only when its fresh classification is a HOLD/verification state;
    a source that would continue, or one with a linked continuation, is refused
    inside the claim transaction with ``refused_reason`` and no effects.
    History preflight is read-only in this mode; a proven unsafe tail may instead
    commit a verification HOLD. Select ``restart_hold_recheck`` explicitly for
    an interrupted restart HOLD; the default remains expired RUNNING recovery.
    """

    if source_kind not in {"expired_running", RESTART_HOLD_RECHECK_SOURCE_KIND}:
        raise ValueError("unsupported exact-source recovery source_kind")
    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    identity = process_identity or build_execution_process_identity(
        component=f"startup-recovery:{str(actor_component or '').strip() or 'unknown'}"
    )
    enqueue = enqueue_execution or enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    normalized_source_execution_id = UUID(str(source_execution_id))
    report: dict[str, Any] = {
        "actor_component": actor_component,
        "lease_owner": identity.lease_owner,
        "process_generation": identity.process_generation,
        "source_execution_id": str(normalized_source_execution_id),
        "candidate_count": 1,
        "claimed_count": 0,
        "hold_count": 0,
        "continuation_count": 0,
        "enqueued_count": 0,
        "enqueue_failures": [],
        "errors": [],
    }
    try:
        outcome = await _recover_one_source(
            session_factory=session_factory,
            enqueue_execution=enqueue,
            process_identity=identity,
            source_execution_id=normalized_source_execution_id,
            now=now_ts,
            source_kind=source_kind,
            preserve_only=preserve_only,
        )
    except Exception as exc:
        logger.exception(
            "[StartupRecovery] Exact-source recovery failed for execution %s",
            normalized_source_execution_id,
        )
        report["errors"].append(
            {
                "execution_id": str(normalized_source_execution_id),
                "error": str(exc) or exc.__class__.__name__,
            }
        )
        return report

    report["claimed_count"] = 1 if outcome.get("claimed") else 0
    if not outcome.get("claimed"):
        if outcome.get("refused"):
            report["refused_reason"] = outcome.get("refused_reason")
            report["classified_disposition"] = outcome.get("classified_disposition")
        return report
    if outcome.get("continuation_execution_id"):
        report["continuation_count"] = 1
    else:
        report["hold_count"] = 1
    if outcome.get("enqueued"):
        report["enqueued_count"] = 1
    if outcome.get("enqueue_error"):
        report["enqueue_failures"].append(
            {
                "execution_id": outcome.get("continuation_execution_id"),
                "error": outcome.get("enqueue_error"),
            }
        )
    report["outcome"] = outcome
    return report


async def recover_managed_restart_caller_execution(
    *,
    actor_component: str,
    source_execution_id: UUID,
    managed_restart_operation_id: UUID,
    session_factory: SessionFactory | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Recover one operation-bound caller excluded from the restart manifest."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    identity = process_identity or build_execution_process_identity(
        component=(
            f"startup-recovery:{str(actor_component or '').strip() or 'managed-restart-caller'}"
        )
    )
    enqueue = enqueue_execution or enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    normalized_source_execution_id = UUID(str(source_execution_id))
    normalized_operation_id = UUID(str(managed_restart_operation_id))
    report: dict[str, Any] = {
        "actor_component": actor_component,
        "lease_owner": identity.lease_owner,
        "process_generation": identity.process_generation,
        "source_execution_id": str(normalized_source_execution_id),
        "managed_restart_operation_id": str(normalized_operation_id),
        "candidate_count": 1,
        "claimed_count": 0,
        "hold_count": 0,
        "continuation_count": 0,
        "enqueued_count": 0,
        "enqueue_failures": [],
        "errors": [],
    }
    try:
        outcome = await _recover_one_source(
            session_factory=session_factory,
            enqueue_execution=enqueue,
            process_identity=identity,
            source_execution_id=normalized_source_execution_id,
            now=now_ts,
            source_kind=MANAGED_RESTART_CALLER_SOURCE_KIND,
            managed_restart_operation_id=normalized_operation_id,
        )
    except Exception as exc:
        logger.exception(
            "[StartupRecovery] Managed restart caller recovery failed for %s operation %s",
            normalized_source_execution_id,
            normalized_operation_id,
        )
        report["errors"].append(
            {
                "execution_id": str(normalized_source_execution_id),
                "managed_restart_operation_id": str(normalized_operation_id),
                "error": str(exc) or exc.__class__.__name__,
            }
        )
        return report

    report["claimed_count"] = 1 if outcome.get("claimed") else 0
    if not outcome.get("claimed"):
        return report
    if outcome.get("continuation_execution_id"):
        report["continuation_count"] = 1
    else:
        report["hold_count"] = 1
    if outcome.get("enqueued"):
        report["enqueued_count"] = 1
    if outcome.get("enqueue_error"):
        report["enqueue_failures"].append(
            {
                "execution_id": outcome.get("continuation_execution_id"),
                "error": outcome.get("enqueue_error"),
            }
        )
    report["outcome"] = outcome
    return report


async def recover_startup_executions(
    *,
    actor_component: str,
    session_factory: SessionFactory | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
    batch_limit: int = DEFAULT_RECOVERY_BATCH_LIMIT,
    include_hold_inventory: bool = True,
) -> dict[str, Any]:
    """Recover pending linked continuations, then claim expired RUNNING sources.

    The full HOLD inventory is operator observability, not recovery admission.
    Startup callers keep it enabled; the minutely graph-worker hot path disables
    it so unchanged historical HOLDs do not extend the fleet-wide recovery lock.
    """

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    identity = process_identity or build_execution_process_identity(
        component=f"startup-recovery:{str(actor_component or '').strip() or 'unknown'}"
    )
    enqueue = enqueue_execution or enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    normalized_limit = max(1, int(batch_limit))

    report: dict[str, Any] = {
        "actor_component": actor_component,
        "lease_owner": identity.lease_owner,
        "process_generation": identity.process_generation,
        "pending_reenqueue_attempts": 0,
        "direct_pending_candidate_count": 0,
        "direct_pending_settled_count": 0,
        "direct_pending_skipped_count": 0,
        "candidate_count": 0,
        "resume_candidate_count": 0,
        "hold_recheck_candidate_count": 0,
        "hold_recheck_claimed_count": 0,
        "claimed_count": 0,
        "hold_count": 0,
        "continuation_count": 0,
        "enqueued_count": 0,
        "enqueue_failures": [],
        "errors": [],
    }

    async with session_factory() as db:
        try:
            await restart_admission.assert_managed_restart_operation_admission_open(db)
        except restart_admission.RestartAdmissionBlockedError as exc:
            deferred_fence_reason = restart_admission.transient_admission_fence_reason(
                exc.detail
            )
            if deferred_fence_reason is None:
                raise
            await db.rollback()
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )

    # The migration-owned runnable-slot fence starts in HOLD whenever legacy
    # ownership is not yet provable.  Run its conservative, DB-serialized
    # reconciler before any general recovery scan.  This function is also the
    # graph-worker periodic recovery seam, so a still-live legacy TTL is
    # rechecked after expiry instead of leaving the deployment in permanent
    # HOLD.  Ambiguous evidence is diagnostic, not a boot failure.
    try:
        from kait_os_main.services.execution.session_runnable_slot_reconciliation import (
            run_session_runnable_slot_reconciliation,
        )

        report["session_runnable_slot_reconciliation"] = (
            await run_session_runnable_slot_reconciliation(
                session_factory,
                process_identity=identity,
                resolution_owner=(
                    f"startup-recovery:{str(actor_component or '').strip() or 'unknown'}"
                ),
                dry_run=False,
                now=now_ts,
            )
        )
    except Exception as exc:
        logger.exception(
            "[StartupRecovery] Session runnable-slot rollout reconciliation failed"
        )
        report["session_runnable_slot_reconciliation"] = {
            "status": "error",
            "committed": False,
            "resolved_execution_ids": [],
            "blockers": [
                {
                    "code": "reconciliation_error",
                    "message": str(exc) or exc.__class__.__name__,
                    "error_type": exc.__class__.__name__,
                }
            ],
        }
        report.setdefault("observability_errors", []).append(
            {
                "scope": "session_runnable_slot_reconciliation",
                "error": str(exc) or exc.__class__.__name__,
            }
        )

    recursion_hitl_decision_bridge = (
        await _bridge_committed_recursion_hitl_decisions_on_startup(
            session_factory=session_factory,
            enqueue_execution=enqueue,
            process_identity=identity,
            batch_limit=normalized_limit,
        )
    )
    report["recursion_hitl_decision_bridge"] = recursion_hitl_decision_bridge
    report["continuation_count"] += int(
        recursion_hitl_decision_bridge.get("admitted_count") or 0
    )
    report["enqueued_count"] += int(
        recursion_hitl_decision_bridge.get("enqueued_count") or 0
    )
    report["errors"].extend(
        list(recursion_hitl_decision_bridge.get("errors") or [])
    )

    from kait_os_main.services.execution.worker_fact_continuation_scheduler import (
        recover_recoverable_terminal_parent_worker_fact_continuations,
    )

    worker_fact_recovery = await recover_recoverable_terminal_parent_worker_fact_continuations(
        session_factory=session_factory,
        enqueue_execution=enqueue,
        batch_limit=normalized_limit,
    )
    report["worker_fact_continuation_recovery"] = worker_fact_recovery
    report["enqueued_count"] += int(worker_fact_recovery.get("enqueued_count") or 0)
    report["enqueue_failures"].extend(list(worker_fact_recovery.get("enqueue_failures") or []))

    background_task_reconciliation = (
        await background_task_fact_recovery.reconcile_background_task_terminal_fact_continuations(
            session_factory=session_factory,
            batch_limit=normalized_limit,
        )
    )
    report["background_task_continuation_reconciliation"] = background_task_reconciliation
    report["errors"].extend(list(background_task_reconciliation.get("errors") or []))

    from kait_os_main.services.execution.direct_personal_pending_recovery import (
        recover_stale_direct_personal_pending_executions,
    )

    try:
        direct_pending_recovery = await recover_stale_direct_personal_pending_executions(
            session_factory=session_factory,
            process_identity=identity,
            now=now_ts,
            batch_limit=normalized_limit,
        )
    except Exception as exc:
        logger.exception("[StartupRecovery] Direct personal PENDING recovery failed")
        direct_pending_recovery = {
            "candidate_count": 0,
            "settled_count": 0,
            "skipped_count": 0,
            "settled_execution_ids": [],
            "errors": [
                {
                    "stage": "direct_personal_pending_recovery",
                    "error": str(exc) or exc.__class__.__name__,
                }
            ],
        }
    report["direct_personal_pending_recovery"] = direct_pending_recovery
    report["direct_pending_candidate_count"] = int(
        direct_pending_recovery.get("candidate_count") or 0
    )
    report["direct_pending_settled_count"] = int(
        direct_pending_recovery.get("settled_count") or 0
    )
    report["direct_pending_skipped_count"] = int(
        direct_pending_recovery.get("skipped_count") or 0
    )
    report["candidate_count"] += report["direct_pending_candidate_count"]
    report["errors"].extend(list(direct_pending_recovery.get("errors") or []))

    async with session_factory() as db:
        pending = await execution_recovery_continuations.list_pending_recovery_continuations(
            db,
            limit=normalized_limit,
        )
        pending_ids = [UUID(str(state.execution_id)) for state in pending]
        for state in pending:
            if get_session_continuation_admission(state):
                continue
            state.input_data = mark_session_continuation_candidate(
                state.input_data
                if isinstance(getattr(state, "input_data", None), dict)
                else {},
                source=STARTUP_RECOVERY_INPUT_SOURCE,
            )
        await db.commit()

    report["pending_reenqueue_attempts"] = len(pending_ids)
    session_continuation_recovery = await recover_session_continuations_on_startup(
        session_factory=session_factory,
        enqueue_execution=enqueue,
        batch_limit=normalized_limit,
        now=now_ts,
    )
    report["session_continuation_recovery"] = session_continuation_recovery
    report["enqueued_count"] += int(session_continuation_recovery.get("enqueued_count") or 0)
    report["enqueue_failures"].extend(
        list(session_continuation_recovery.get("enqueue_failures") or [])
    )

    for execution_id_text in session_continuation_recovery.get("enqueued_execution_ids") or []:
        execution_id = UUID(str(execution_id_text))
        if execution_id not in pending_ids:
            continue
        await _record_pending_enqueue_result(
            session_factory=session_factory,
            execution_id=execution_id,
            error=None,
        )

    # Expired foreign-generation RUNNING executions are the primary safety
    # recovery boundary. Do not let a slow or malformed HOLD recheck inventory
    # starve this scan.
    candidate_ids: list[UUID] = []
    try:
        async with session_factory() as db:
            candidates = await execution_recovery.list_expired_execution_recovery_candidates(
                db,
                process_generation=identity.process_generation,
                now=now_ts,
                limit=normalized_limit,
            )
            candidate_ids = [UUID(str(state.execution_id)) for state in candidates]
    except Exception as exc:
        logger.exception("[StartupRecovery] Expired execution candidate scan failed")
        report["errors"].append(
            {
                "stage": "expired_execution_scan",
                "error": str(exc) or exc.__class__.__name__,
            }
        )
    report["candidate_count"] += len(candidate_ids)

    for source_execution_id in candidate_ids:
        try:
            outcome = await _recover_one_source(
                session_factory=session_factory,
                enqueue_execution=enqueue,
                process_identity=identity,
                source_execution_id=source_execution_id,
                now=now_ts,
            )
        except Exception as exc:
            logger.exception("[StartupRecovery] Recovery failed for execution %s", source_execution_id)
            report["errors"].append(
                {"execution_id": str(source_execution_id), "error": str(exc) or exc.__class__.__name__}
            )
            continue
        deferred_fence_reason = str(outcome.get("deferred_reason") or "").strip()
        if deferred_fence_reason in restart_admission.TRANSIENT_ADMISSION_FENCE_REASONS:
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )
        if not outcome.get("claimed"):
            # A listed row whose atomic claim was refused (slot/control row lock
            # contention, or a concurrent owner) is retried by the next periodic
            # pass. Record it: a silent skip is how five rows stayed RUNNING for
            # a day with nothing in any log.
            report.setdefault("claim_skipped_execution_ids", []).append(
                str(source_execution_id)
            )
            continue
        report["claimed_count"] += 1
        if outcome.get("continuation_execution_id"):
            report["continuation_count"] += 1
        else:
            report["hold_count"] += 1
        if outcome.get("enqueued"):
            report["enqueued_count"] += 1
        if outcome.get("enqueue_error"):
            report["enqueue_failures"].append(
                {
                    "execution_id": outcome.get("continuation_execution_id"),
                    "error": outcome.get("enqueue_error"),
                }
            )

    hold_recheck_ids: list[UUID] = []
    try:
        async with session_factory() as db:
            hold_recheck_rows = await execution_recovery.list_restart_recovery_hold_recheck_candidates(
                db,
                recovery_error_code=STARTUP_RECOVERY_ERROR_CODE,
                eligible_before=now_ts,
                limit=normalized_limit,
            )
            hold_recheck_ids = [UUID(str(state.execution_id)) for state in hold_recheck_rows]
    except Exception as exc:
        logger.exception("[StartupRecovery] Restart HOLD candidate scan failed")
        report["errors"].append(
            {
                "stage": "hold_recheck_scan",
                "error": str(exc) or exc.__class__.__name__,
            }
        )
    report["hold_recheck_candidate_count"] = len(hold_recheck_ids)
    report["candidate_count"] += len(hold_recheck_ids)

    for source_execution_id in hold_recheck_ids:
        try:
            outcome = await _recover_one_source(
                session_factory=session_factory,
                enqueue_execution=enqueue,
                process_identity=identity,
                source_execution_id=source_execution_id,
                now=now_ts,
                source_kind=RESTART_HOLD_RECHECK_SOURCE_KIND,
            )
        except Exception as exc:
            logger.exception(
                "[StartupRecovery] Restart HOLD recheck failed for execution %s",
                source_execution_id,
            )
            report["errors"].append(
                {"execution_id": str(source_execution_id), "error": str(exc) or exc.__class__.__name__}
            )
            continue
        deferred_fence_reason = str(outcome.get("deferred_reason") or "").strip()
        if deferred_fence_reason in restart_admission.TRANSIENT_ADMISSION_FENCE_REASONS:
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )
        if not outcome.get("claimed"):
            # A listed row whose atomic claim was refused (slot/control row lock
            # contention, or a concurrent owner) is retried by the next periodic
            # pass. Record it: a silent skip is how five rows stayed RUNNING for
            # a day with nothing in any log.
            report.setdefault("claim_skipped_execution_ids", []).append(
                str(source_execution_id)
            )
            continue
        report["claimed_count"] += 1
        report["hold_recheck_claimed_count"] += 1
        if outcome.get("continuation_execution_id"):
            report["continuation_count"] += 1
        else:
            report["hold_count"] += 1
        if outcome.get("enqueued"):
            report["enqueued_count"] += 1
        if outcome.get("enqueue_error"):
            report["enqueue_failures"].append(
                {
                    "execution_id": outcome.get("continuation_execution_id"),
                    "error": outcome.get("enqueue_error"),
                }
            )

    # Shutdown-interrupted resume pass: a graceful shutdown save-stops running
    # executions to INTERRUPTED before exit, so they never appear in the
    # expired-RUNNING scan above — yet they are exactly the executions the
    # restart-continuity goal promises to resume. Reason-level admission keeps
    # user cancels and HITL pauses out.
    async with session_factory() as db:
        resume_rows = await execution_recovery.list_shutdown_interrupted_resume_candidates(
            db,
            now=now_ts,
            window_seconds=SHUTDOWN_RESUME_WINDOW_SECONDS,
            limit=normalized_limit,
        )
        resume_candidate_ids = [
            UUID(str(state.execution_id))
            for state in resume_rows
            if is_resumable_backend_interruption(getattr(state, "error_info", None))
        ]
    report["resume_candidate_count"] = len(resume_candidate_ids)
    report["candidate_count"] += len(resume_candidate_ids)

    for source_execution_id in resume_candidate_ids:
        try:
            outcome = await _recover_one_source(
                session_factory=session_factory,
                enqueue_execution=enqueue,
                process_identity=identity,
                source_execution_id=source_execution_id,
                now=now_ts,
                source_kind="shutdown_interrupted",
            )
        except Exception as exc:
            logger.exception(
                "[StartupRecovery] Shutdown-interrupted resume failed for execution %s",
                source_execution_id,
            )
            report["errors"].append(
                {"execution_id": str(source_execution_id), "error": str(exc) or exc.__class__.__name__}
            )
            continue
        deferred_fence_reason = str(outcome.get("deferred_reason") or "").strip()
        if deferred_fence_reason in restart_admission.TRANSIENT_ADMISSION_FENCE_REASONS:
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )
        if not outcome.get("claimed"):
            # A listed row whose atomic claim was refused (slot/control row lock
            # contention, or a concurrent owner) is retried by the next periodic
            # pass. Record it: a silent skip is how five rows stayed RUNNING for
            # a day with nothing in any log.
            report.setdefault("claim_skipped_execution_ids", []).append(
                str(source_execution_id)
            )
            continue
        report["claimed_count"] += 1
        if outcome.get("continuation_execution_id"):
            report["continuation_count"] += 1
        else:
            report["hold_count"] += 1
        if outcome.get("enqueued"):
            report["enqueued_count"] += 1
        if outcome.get("enqueue_error"):
            report["enqueue_failures"].append(
                {
                    "execution_id": outcome.get("continuation_execution_id"),
                    "error": outcome.get("enqueue_error"),
                }
            )

    if include_hold_inventory:
        try:
            report["hold_inventory"] = await _summarize_restart_hold_inventory(
                session_factory=session_factory,
                limit=max(1000, normalized_limit),
            )
        except Exception as exc:
            logger.exception("[StartupRecovery] HOLD inventory summarization failed")
            report["hold_inventory"] = {
                "active_count": None,
                "reason_counts": {},
                "category_counts": {},
                "samples": [],
                "error": str(exc) or exc.__class__.__name__,
            }
            report.setdefault("observability_errors", []).append(
                {"scope": "hold_inventory", "error": str(exc) or exc.__class__.__name__}
            )
    else:
        report["hold_inventory"] = {
            "active_count": None,
            "reason_counts": {},
            "category_counts": {},
            "samples": [],
            "skipped": True,
            "reason": "periodic_hot_path",
        }

    return report


async def recover_expired_lease_tail(
    *,
    actor_component: str,
    session_factory: SessionFactory | None = None,
    process_identity: ExecutionProcessIdentity | None = None,
    enqueue_execution: EnqueueExecution | None = None,
    now: datetime | None = None,
    batch_limit: int = DEFAULT_RECOVERY_BATCH_LIMIT,
) -> dict[str, Any]:
    """Run only the expired-lease recovery scan, without startup side effects.

    ``recover_startup_executions`` is the one-shot startup owner and performs
    fleet-wide reconciliation side effects (session slot rollout, recursion HITL
    bridge, worker-fact/background-task/direct-pending recovery, session
    continuation recovery, HOLD inventory). Repeating that whole sequence after
    a short delay would re-run unrelated startup work.

    This entry point is the narrow tail for a predecessor lease that was still
    live when the post-ready startup scan ran. It lists the same expired
    foreign-generation RUNNING candidates and recovers each through the same
    atomic claim and continuation path, and nothing else. The claim predicate
    still requires ``lease_expires_at <= now`` and a foreign generation, so a
    live owner is never disturbed and a second pass cannot duplicate a
    continuation.
    """

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    identity = process_identity or build_execution_process_identity(
        component=f"startup-recovery:{str(actor_component or '').strip() or 'unknown'}"
    )
    enqueue = enqueue_execution or enqueue_graph_execution
    now_ts = now or datetime.now(UTC)
    normalized_limit = max(1, int(batch_limit))

    report: dict[str, Any] = {
        "actor_component": actor_component,
        "lease_owner": identity.lease_owner,
        "process_generation": identity.process_generation,
        "mode": "expired_lease_tail",
        "candidate_count": 0,
        "claimed_count": 0,
        "hold_count": 0,
        "continuation_count": 0,
        "enqueued_count": 0,
        "enqueue_failures": [],
        "errors": [],
    }

    async with session_factory() as db:
        try:
            await restart_admission.assert_managed_restart_operation_admission_open(db)
        except restart_admission.RestartAdmissionBlockedError as exc:
            deferred_fence_reason = restart_admission.transient_admission_fence_reason(
                exc.detail
            )
            if deferred_fence_reason is None:
                raise
            await db.rollback()
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )

    candidate_ids: list[UUID] = []
    try:
        async with session_factory() as db:
            candidates = await execution_recovery.list_expired_execution_recovery_candidates(
                db,
                process_generation=identity.process_generation,
                now=now_ts,
                limit=normalized_limit,
            )
            candidate_ids = [UUID(str(state.execution_id)) for state in candidates]
    except Exception as exc:
        logger.exception("[StartupRecovery] Lease tail expired candidate scan failed")
        report["errors"].append(
            {
                "stage": "expired_execution_scan",
                "error": str(exc) or exc.__class__.__name__,
            }
        )
    report["candidate_count"] = len(candidate_ids)

    for source_execution_id in candidate_ids:
        try:
            outcome = await _recover_one_source(
                session_factory=session_factory,
                enqueue_execution=enqueue,
                process_identity=identity,
                source_execution_id=source_execution_id,
                now=now_ts,
            )
        except Exception as exc:
            logger.exception(
                "[StartupRecovery] Lease tail recovery failed for execution %s",
                source_execution_id,
            )
            report["errors"].append(
                {
                    "execution_id": str(source_execution_id),
                    "error": str(exc) or exc.__class__.__name__,
                }
            )
            continue
        deferred_fence_reason = str(outcome.get("deferred_reason") or "").strip()
        if deferred_fence_reason in restart_admission.TRANSIENT_ADMISSION_FENCE_REASONS:
            return _managed_restart_deferred_report(
                report, deferred_reason=deferred_fence_reason
            )
        if not outcome.get("claimed"):
            report.setdefault("claim_skipped_execution_ids", []).append(
                str(source_execution_id)
            )
            continue
        report["claimed_count"] += 1
        if outcome.get("continuation_execution_id"):
            report["continuation_count"] += 1
        else:
            report["hold_count"] += 1
        if outcome.get("enqueued"):
            report["enqueued_count"] += 1
        if outcome.get("enqueue_error"):
            report["enqueue_failures"].append(
                {
                    "execution_id": outcome.get("continuation_execution_id"),
                    "error": outcome.get("enqueue_error"),
                }
            )

    return report


__all__ = [
    "DEFAULT_RECOVERY_BATCH_LIMIT",
    "MAX_RECOVERY_JOURNAL_EVENTS",
    "STARTUP_RECOVERY_EVENT_TYPE",
    "STARTUP_RECOVERY_INPUT_SOURCE",
    "STARTUP_RECOVERY_ERROR_CODE",
    "STARTUP_RECOVERY_SOURCE",
    "recover_expired_lease_tail",
    "recover_managed_restart_caller_execution",
    "recover_startup_execution",
    "recover_startup_executions",
]
