"""Admission owner for ai_network delegation launches: depth, cycle, concurrency.

Every AI-network launch path -- the ``ai_network`` facade (``delegate``,
``continue_ticket`` immediate/queue, ``delegate_batch``), queued follow-up
launches, the raw ``delegate_task`` primitive and the MCP bridge -- is decided
here before a delegated ticket exists:

* depth: a worker at depth N may delegate only while N + 1 stays within the
  tree's ``delegation.max_delegation_depth``. The hop count travels with the
  lineage (like IP TTL / HTTP Max-Forwards) instead of being re-derived.
* cycle: a target AI that is already on the caller's ancestor chain is refused
  (path-vector rule, like BGP AS_PATH). Self-delegation stays the target
  validator's ``invalid_target_ai_id``.
* concurrency: a new delegation is admitted while the tree's busy worker-session
  lanes (a session with a pending/running execution or a queued/launching
  follow-up) plus live planned batch reservations stay within
  ``delegation.max_concurrent_delegations``. Count under the tree mutex, create
  in the same transaction (TOCTOU-free, like subagent admission).

The limits are frozen into each worker session's lineage row when the tree
grows into it and a caller's current setting can only tighten them. The value is
a *new-delegation admission* limit: a continuation created by another owner
(worker_fact, goal, background task) re-occupies its lane without passing here,
so the momentary number of busy lanes can briefly exceed it.

Lineage is stored per worker session (``DelegationSessionLineage``): every
execution that later runs in that session, continuations included, inherits it
without any continuation owner being touched.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import and_, func, select, union

from kait_os_main.core.agents.worker_contract import (
    SUBAGENT_WORKER_PIPELINE_KEY,
    SubagentWorkerContractError,
    extract_worker_contract_from_pipeline_state,
)
from kait_os_main.core.execution.session_continuation_contract import runnable_execution_filter_expression
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.delegation_queue import DelegationQueueItem
from kait_os_main.db_models.delegation_session_lineage import DelegationSessionLineage
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.services.execution import session_continuation_admission
from kait_os_main.services.execution.delegation_evidence_cohort import (
    EvidenceCohortBinding,
    count_live_planned_batch_slots,
    load_live_planned_batch_slot_reservation,
)
from kait_os_main.services.execution.delegation_queue import (
    DELEGATION_QUEUE_STATUS_LAUNCHING,
    DELEGATION_QUEUE_STATUS_QUEUED,
)
from kait_os_main.services.execution.liveness_policy import ACTIVE_EXECUTION_STATUSES
from kait_os_main.services.system.config_provider.contracts import (
    AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_DEFAULT,
    AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_HARD_CAP,
    AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT,
    AI_NETWORK_MAX_DELEGATION_DEPTH_HARD_CAP,
)

logger = logging.getLogger(__name__)

DELEGATION_DEPTH_EXCEEDED_CODE = "ai_network_depth_exceeded"
DELEGATION_CYCLE_DETECTED_CODE = "ai_network_cycle_detected"
DELEGATION_CONCURRENCY_EXCEEDED_CODE = "ai_network_concurrency_exceeded"
DELEGATION_LINEAGE_UNVERIFIABLE_CODE = "ai_network_lineage_unverifiable"
DELEGATION_ADMISSION_ERROR_TYPE = "admission"
DELEGATION_ADMISSION_FAILURE_STAGE = "delegation_admission"

ROOT_SCOPE_KIND_CONVERSATION = "conversation"
ROOT_SCOPE_KIND_DIRECT = "direct"
CONCURRENCY_SCOPE_BY_ROOT_KIND = {
    ROOT_SCOPE_KIND_CONVERSATION: "conversation_tree",
    ROOT_SCOPE_KIND_DIRECT: "direct_surface",
}

# A queued or launching follow-up keeps its worker session's lane between tickets.
LANE_QUEUE_STATUSES: tuple[str, ...] = (DELEGATION_QUEUE_STATUS_QUEUED, DELEGATION_QUEUE_STATUS_LAUNCHING)

DELEGATION_DEPTH_EXCEEDED_HINT = (
    "이 worker는 더 위임할 수 없습니다. 직접 처리하거나, 필요한 하위 작업을 결과에 적어 부모에게 돌려주세요."
)
DELEGATION_CYCLE_DETECTED_HINT = (
    "위임 사슬 위쪽에서 이미 일하고 있는 AI에게 다시 맡길 수 없습니다. "
    "질문이나 요청은 결과에 담아 부모에게 돌려주세요."
)
DELEGATION_CONCURRENCY_EXCEEDED_HINT = (
    "바로 다시 시도하지 마세요. 진행 중인 위임의 결과(notify 깨움 또는 fetch_result)를 받은 뒤에 "
    "다시 위임하거나, 배치 항목 수를 줄이세요. 진행 중인 ticket은 open_tickets로 볼 수 있습니다."
)
DELEGATION_LINEAGE_UNVERIFIABLE_HINT = (
    "이 실행의 위임 계보를 확인할 수 없어 새 위임을 만들지 않았습니다. 직접 처리하세요."
)


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DelegationLineage:
    """Where one session sits in a delegation tree.

    ``depth`` is 0 for a root (a conversation or a session-less caller) and N
    for a worker session N levels below it. ``ancestor_ai_ids`` is the ordered AI
    chain from the AI that delegated at the root down to this session's AI;
    ``root_ai_instance_id`` (the root scope's owner AI) keys the tree mutex and
    is not itself an ancestor. The frozen limits are ``None`` for a root that
    has not frozen anything yet.
    """

    root_scope_id: UUID
    root_scope_kind: str
    root_ai_instance_id: UUID
    depth: int
    ancestor_ai_ids: tuple[str, ...]
    max_delegation_depth: int | None = None
    max_concurrent_delegations: int | None = None
    session_id: UUID | None = None
    recorded: bool = False


@dataclass(frozen=True, slots=True)
class DelegationAdmissionRejection:
    """One refused launch, shaped for the public tool error contract."""

    error_code: str
    message: str
    hint: str
    retryable: bool
    details: dict[str, Any]

    def error_fields(self) -> dict[str, Any]:
        """Flat primitive error fields; the ai_network facade lifts them into ``error``."""

        return {
            "hint": self.hint,
            "retryable": self.retryable,
            "type": DELEGATION_ADMISSION_ERROR_TYPE,
            "failure_stage": DELEGATION_ADMISSION_FAILURE_STAGE,
            "ticket_created": False,
            "error_detail": dict(self.details),
        }

    def facade_error_fields(self) -> dict[str, Any]:
        """Keyword arguments for the facade's structured ``_error`` builder."""

        return {
            "hint": self.hint,
            "retryable": self.retryable,
            "type": DELEGATION_ADMISSION_ERROR_TYPE,
            "failure_stage": DELEGATION_ADMISSION_FAILURE_STAGE,
            **self.details,
        }


@dataclass(frozen=True, slots=True)
class TreeOccupancy:
    active_lanes: int
    reserved_slots: int

    @property
    def used(self) -> int:
        return self.active_lanes + self.reserved_slots


class DelegationLineageUnverifiableError(Exception):
    """The caller's server-owned lineage evidence exists but cannot be read."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.rejection = DelegationAdmissionRejection(
            error_code=DELEGATION_LINEAGE_UNVERIFIABLE_CODE,
            message=f"위임 계보를 확인할 수 없어 새 위임을 만들지 않았습니다: {reason}",
            hint=DELEGATION_LINEAGE_UNVERIFIABLE_HINT,
            retryable=False,
            details={"reason": reason},
        )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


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


def _append_unique(chain: Iterable[str], *values: str) -> tuple[str, ...]:
    result: list[str] = []
    for value in (*chain, *values):
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


def _dialect_name(db: Any) -> str:
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()


def _configured_limit(config: Any, name: str, *, default: int, hard_cap: int) -> int:
    delegation = getattr(config, "delegation", None)
    raw = getattr(delegation, name, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, hard_cap))


def configured_max_delegation_depth(config: Any) -> int:
    return _configured_limit(
        config,
        "max_delegation_depth",
        default=AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT,
        hard_cap=AI_NETWORK_MAX_DELEGATION_DEPTH_HARD_CAP,
    )


def configured_max_concurrent_delegations(config: Any) -> int:
    return _configured_limit(
        config,
        "max_concurrent_delegations",
        default=AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_DEFAULT,
        hard_cap=AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_HARD_CAP,
    )


def effective_max_delegation_depth(lineage: DelegationLineage, config: Any) -> int:
    """Tighten-only: the tree's frozen limit and the caller's current setting."""

    configured = configured_max_delegation_depth(config)
    frozen = lineage.max_delegation_depth
    return min(configured, int(frozen)) if frozen else configured


def effective_max_concurrent_delegations(lineage: DelegationLineage, config: Any) -> int:
    configured = configured_max_concurrent_delegations(config)
    frozen = lineage.max_concurrent_delegations
    return min(configured, int(frozen)) if frozen else configured


def derive_direct_scope_id(*, user_id: UUID, caller_ai_id: UUID) -> UUID:
    """One tree per (user, caller AI) for callers without a session (MCP bridge, /utcp/execute)."""

    return uuid5(NAMESPACE_URL, f"kait:ai_network_direct_scope:{user_id}:{caller_ai_id}")


def _lineage_from_row(row: DelegationSessionLineage) -> DelegationLineage:
    raw_ancestors = row.ancestor_ai_ids if isinstance(row.ancestor_ai_ids, list) else []
    return DelegationLineage(
        root_scope_id=_coerce_uuid(row.root_scope_id) or row.session_id,
        root_scope_kind=str(row.root_scope_kind or ROOT_SCOPE_KIND_CONVERSATION),
        root_ai_instance_id=_coerce_uuid(row.root_ai_instance_id) or row.root_ai_instance_id,
        depth=int(row.depth or 1),
        ancestor_ai_ids=_append_unique(str(value) for value in raw_ancestors),
        max_delegation_depth=int(row.max_delegation_depth) if row.max_delegation_depth else None,
        max_concurrent_delegations=(
            int(row.max_concurrent_delegations) if row.max_concurrent_delegations else None
        ),
        session_id=_coerce_uuid(row.session_id),
        recorded=True,
    )


def _depth_rejection(*, attempted_depth: int, max_depth: int, caller_depth: int) -> DelegationAdmissionRejection:
    return DelegationAdmissionRejection(
        error_code=DELEGATION_DEPTH_EXCEEDED_CODE,
        message=(
            f"위임 깊이 한도({max_depth}단계)를 넘어 새 위임을 만들지 않았습니다. "
            f"이 실행은 이미 {caller_depth}단계 worker입니다."
        ),
        hint=DELEGATION_DEPTH_EXCEEDED_HINT,
        retryable=False,
        details={
            "attempted_depth": int(attempted_depth),
            "max_delegation_depth": int(max_depth),
        },
    )


def _cycle_rejection(*, target_ai_id: UUID, chain: tuple[str, ...]) -> DelegationAdmissionRejection:
    target = str(target_ai_id)
    return DelegationAdmissionRejection(
        error_code=DELEGATION_CYCLE_DETECTED_CODE,
        message="대상 AI가 이미 이 위임 사슬의 위쪽에 있어 새 위임을 만들지 않았습니다(순환 위임).",
        hint=DELEGATION_CYCLE_DETECTED_HINT,
        retryable=False,
        details={
            "target_ai_id": target,
            "chain_position": chain.index(target),
            "chain_length": len(chain),
        },
    )


def _concurrency_rejection(
    *,
    occupancy: TreeOccupancy,
    requested: int,
    cap: int,
    root_scope_kind: str,
) -> DelegationAdmissionRejection | None:
    if requested <= 0 or occupancy.used + requested <= cap:
        return None
    available = max(0, cap - occupancy.used)
    return DelegationAdmissionRejection(
        error_code=DELEGATION_CONCURRENCY_EXCEEDED_CODE,
        message=(
            f"이 위임 트리에서 동시에 진행 중인 위임이 한도({cap})에 찼습니다"
            f"(진행 중 {occupancy.active_lanes}, 배치 예약 {occupancy.reserved_slots}, 요청 {requested}). "
            "새 ticket은 만들지 않았습니다."
        ),
        hint=DELEGATION_CONCURRENCY_EXCEEDED_HINT,
        retryable=True,
        details={
            "active_lanes": occupancy.active_lanes,
            "reserved_slots": occupancy.reserved_slots,
            "requested": int(requested),
            "available": available,
            "max_concurrent_delegations": int(cap),
            "scope": CONCURRENCY_SCOPE_BY_ROOT_KIND.get(root_scope_kind, "conversation_tree"),
        },
    )


# ---------------------------------------------------------------------------
# Lineage resolution
# ---------------------------------------------------------------------------


def _caller_lineage_session_id(context: Mapping[str, Any]) -> UUID | None:
    """The session whose lineage the caller runs under.

    A subagent worker runs in its own session but belongs to its root
    conversation's tree (its server-owned contract carries that root, as the
    subagent admission owner uses it). Everyone else uses ``session_id``.
    """

    if context.get(SUBAGENT_WORKER_PIPELINE_KEY) is not None:
        try:
            contract = extract_worker_contract_from_pipeline_state(context)
        except SubagentWorkerContractError as exc:
            raise DelegationLineageUnverifiableError("invalid_subagent_worker_contract") from exc
        if contract is not None:
            root_session_id = _coerce_uuid(contract.effective_root_session_id)
            if root_session_id is None:
                raise DelegationLineageUnverifiableError("subagent_worker_contract_without_root_session")
            return root_session_id
    return _coerce_uuid(context.get("session_id"))


async def load_worker_session_lineage(
    db: Any,
    *,
    user_id: UUID,
    worker_session_id: UUID,
    for_update: bool = False,
) -> DelegationLineage | None:
    statement = select(DelegationSessionLineage).where(
        DelegationSessionLineage.session_id == worker_session_id,
        DelegationSessionLineage.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    row = (await db.execute(statement)).scalar_one_or_none()
    return _lineage_from_row(row) if row is not None else None


async def resolve_caller_delegation_lineage(
    db: Any,
    *,
    user_id: UUID,
    caller_ai_id: UUID,
    context: Mapping[str, Any] | None,
) -> DelegationLineage:
    """Restore the caller's lineage from server-owned evidence only.

    One primary-key read for a worker session; a root conversation costs one
    more read for its owner AI (the tree mutex key must be the same for every
    caller in the tree). Model arguments such as ``continued_from_ticket_id``
    are never lineage evidence.
    """

    lookup_session_id = _caller_lineage_session_id(context or {})
    caller = str(caller_ai_id)
    if lookup_session_id is None:
        return DelegationLineage(
            root_scope_id=derive_direct_scope_id(user_id=user_id, caller_ai_id=caller_ai_id),
            root_scope_kind=ROOT_SCOPE_KIND_DIRECT,
            root_ai_instance_id=caller_ai_id,
            depth=0,
            ancestor_ai_ids=(caller,),
        )
    recorded = await load_worker_session_lineage(db, user_id=user_id, worker_session_id=lookup_session_id)
    if recorded is not None:
        if not recorded.ancestor_ai_ids or recorded.ancestor_ai_ids[-1] != caller:
            # Someone other than the session's worker AI is calling from this
            # session. Keep the chain and add the caller (conservative).
            recorded = DelegationLineage(
                root_scope_id=recorded.root_scope_id,
                root_scope_kind=recorded.root_scope_kind,
                root_ai_instance_id=recorded.root_ai_instance_id,
                depth=recorded.depth,
                ancestor_ai_ids=_append_unique(recorded.ancestor_ai_ids, caller),
                max_delegation_depth=recorded.max_delegation_depth,
                max_concurrent_delegations=recorded.max_concurrent_delegations,
                session_id=recorded.session_id,
                recorded=True,
            )
        return recorded
    owner_result = await db.execute(
        select(ChatSession.ai_instance_id).where(
            ChatSession.session_id == lookup_session_id,
            ChatSession.user_id == user_id,
        )
    )
    session_owner_ai_id = _coerce_uuid(owner_result.scalar_one_or_none())
    return DelegationLineage(
        root_scope_id=lookup_session_id,
        root_scope_kind=ROOT_SCOPE_KIND_CONVERSATION,
        # The session owner AI only keys the tree mutex (shared by every caller
        # of this root). It delegated nothing, so the ancestor chain starts at
        # the caller: another AI calling from the owner's session may delegate
        # to the owner without a cycle.
        root_ai_instance_id=session_owner_ai_id or caller_ai_id,
        depth=0,
        ancestor_ai_ids=(caller,),
        session_id=lookup_session_id,
    )


def check_depth_and_cycle(
    lineage: DelegationLineage,
    *,
    target_ai_id: UUID,
    config: Any,
) -> DelegationAdmissionRejection | None:
    """Pure verdict for one new worker below ``lineage`` (no database)."""

    max_depth = effective_max_delegation_depth(lineage, config)
    attempted_depth = lineage.depth + 1
    if attempted_depth > max_depth:
        return _depth_rejection(
            attempted_depth=attempted_depth,
            max_depth=max_depth,
            caller_depth=lineage.depth,
        )
    if str(target_ai_id) in lineage.ancestor_ai_ids:
        return _cycle_rejection(target_ai_id=target_ai_id, chain=lineage.ancestor_ai_ids)
    return None


def check_worker_lane_depth(worker: DelegationLineage, *, config: Any) -> DelegationAdmissionRejection | None:
    """A follow-up in an existing worker session keeps that session's depth.

    The target is the session's own AI, so the chain is unchanged and no cycle
    check applies. Only a limit tightened since the tree grew can refuse it.
    """

    max_depth = effective_max_delegation_depth(worker, config)
    if worker.depth > max_depth:
        return _depth_rejection(
            attempted_depth=worker.depth,
            max_depth=max_depth,
            caller_depth=max(0, worker.depth - 1),
        )
    return None


def child_lineage(parent: DelegationLineage, *, target_ai_id: UUID, config: Any) -> DelegationLineage:
    """Lineage of a new worker session below ``parent``; limits only tighten."""

    return DelegationLineage(
        root_scope_id=parent.root_scope_id,
        root_scope_kind=parent.root_scope_kind,
        root_ai_instance_id=parent.root_ai_instance_id,
        depth=parent.depth + 1,
        ancestor_ai_ids=_append_unique(parent.ancestor_ai_ids, str(target_ai_id)),
        max_delegation_depth=effective_max_delegation_depth(parent, config),
        max_concurrent_delegations=effective_max_concurrent_delegations(parent, config),
    )


# ---------------------------------------------------------------------------
# Tree mutex and occupancy
# ---------------------------------------------------------------------------


async def lock_delegation_tree_scope(
    db: Any,
    *,
    user_id: UUID,
    lineage: DelegationLineage,
    fallback_ai_instance_id: UUID | None = None,
) -> None:
    """Serialize admission for one delegation tree.

    Reuses the cross-dialect session-continuation mutex keyed on the tree root
    scope and its owner AI (PostgreSQL advisory transaction lock; SQLite writer
    mutex), exactly as subagent admission locks its root conversation. Lock
    order is always tree root -> any session scope the same launch takes (the
    Parent-session snapshot scope, then the worker session). Taking it again in
    the same transaction is harmless (PostgreSQL advisory locks are re-entrant
    per session; SQLite repeats a self-update under the writer mutex it holds).
    """

    try:
        await session_continuation_admission.lock_session_continuation_scope(
            db,
            user_id=user_id,
            session_id=lineage.root_scope_id,
            ai_instance_id=lineage.root_ai_instance_id,
            allow_missing_session=True,
        )
    except RuntimeError:
        if (
            fallback_ai_instance_id is None
            or fallback_ai_instance_id == lineage.root_ai_instance_id
            or _dialect_name(db) != "sqlite"
        ):
            raise
        # SQLite only: the root conversation and its AI were deleted while this
        # tree's workers live on. Any SQLite write takes the database-wide writer
        # mutex, so lock through the caller's own AI row instead.
        await session_continuation_admission.lock_session_continuation_scope(
            db,
            user_id=user_id,
            session_id=lineage.root_scope_id,
            ai_instance_id=fallback_ai_instance_id,
            allow_missing_session=True,
        )


def _tree_session_ids(*, user_id: UUID, root_scope_id: UUID):
    return select(DelegationSessionLineage.session_id).where(
        DelegationSessionLineage.user_id == user_id,
        DelegationSessionLineage.root_scope_id == root_scope_id,
    )


def _active_lane_predicates(*, user_id: UUID) -> list[Any]:
    return [
        ExecutionState.user_id == user_id,
        ExecutionState.status.in_(list(ACTIVE_EXECUTION_STATUSES)),
        runnable_execution_filter_expression(),
    ]


async def count_tree_occupancy(
    db: Any,
    *,
    user_id: UUID,
    lineage: DelegationLineage,
    now: datetime | None = None,
) -> TreeOccupancy:
    """Busy worker-session lanes and live batch reservations of one tree.

    A lane is a worker session of the tree with a pending/running runnable
    execution or a queued/launching follow-up (deferred continuations are not
    runnable and do not count). Reservations are planned manual-batch slots
    whose batch lease is live (rule owned by delegation_evidence_cohort).
    """

    tree_sessions = _tree_session_ids(user_id=user_id, root_scope_id=lineage.root_scope_id)
    active = select(ExecutionState.session_id.label("lane_session_id")).where(
        and_(*_active_lane_predicates(user_id=user_id), ExecutionState.session_id.in_(tree_sessions))
    )
    queued = select(DelegationQueueItem.worker_session_id.label("lane_session_id")).where(
        DelegationQueueItem.user_id == user_id,
        DelegationQueueItem.worker_session_id.in_(tree_sessions),
        DelegationQueueItem.status.in_(LANE_QUEUE_STATUSES),
    )
    lanes = union(active, queued).subquery()
    active_lanes = int((await db.execute(select(func.count()).select_from(lanes))).scalar_one() or 0)
    reserved_slots = await count_live_planned_batch_slots(
        db=db,
        user_id=user_id,
        parent_session_ids=_tree_session_ids(user_id=user_id, root_scope_id=lineage.root_scope_id),
        include_parent_session_id=(
            lineage.root_scope_id if lineage.root_scope_kind == ROOT_SCOPE_KIND_CONVERSATION else None
        ),
        now=now,
    )
    return TreeOccupancy(active_lanes=active_lanes, reserved_slots=int(reserved_slots))


async def worker_session_lane_occupied(
    db: Any,
    *,
    user_id: UUID,
    worker_session_id: UUID,
    exclude_execution_id: UUID | None = None,
) -> bool:
    """Whether a worker session already holds a busy lane (same rule as the tree count)."""

    predicates = [*_active_lane_predicates(user_id=user_id), ExecutionState.session_id == worker_session_id]
    if exclude_execution_id is not None:
        predicates.append(ExecutionState.execution_id != exclude_execution_id)
    active = await db.execute(select(ExecutionState.execution_id).where(and_(*predicates)).limit(1))
    if active.scalar_one_or_none() is not None:
        return True
    queued = await db.execute(
        select(DelegationQueueItem.queue_item_id)
        .where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
            DelegationQueueItem.status.in_(LANE_QUEUE_STATUSES),
        )
        .limit(1)
    )
    return queued.scalar_one_or_none() is not None


async def _session_in_tree(db: Any, *, user_id: UUID, lineage: DelegationLineage, session_id: UUID) -> bool:
    if lineage.root_scope_kind == ROOT_SCOPE_KIND_CONVERSATION and session_id == lineage.root_scope_id:
        return True
    result = await db.execute(
        select(DelegationSessionLineage.session_id).where(
            DelegationSessionLineage.session_id == session_id,
            DelegationSessionLineage.user_id == user_id,
            DelegationSessionLineage.root_scope_id == lineage.root_scope_id,
        )
    )
    return result.scalar_one_or_none() is not None


# ---------------------------------------------------------------------------
# Lineage record
# ---------------------------------------------------------------------------


async def upsert_worker_session_lineage(
    db: Any,
    *,
    user_id: UUID,
    worker_session_id: UUID,
    lineage: DelegationLineage,
    parent_session_id: UUID | None,
    parent_ai_instance_id: UUID | None,
    ticket_id: UUID,
) -> None:
    """Record the lineage of the worker session a new ticket runs in.

    Idle session: the new ticket's lineage replaces the old one (a session is a
    lane and runs one ticket at a time). Busy session (another execution or a
    queued follow-up still holds the lane): tighten-only merge -- deeper depth,
    union of ancestors, smaller limits, the existing tree kept -- so a shallow
    ticket can never loosen a deeper tree's running worker. Runs inside the
    launch transaction, under the worker-session mutex for reused sessions.
    """

    row = (
        await db.execute(
            select(DelegationSessionLineage)
            .where(DelegationSessionLineage.session_id == worker_session_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    ancestors = list(lineage.ancestor_ai_ids)
    max_depth = int(lineage.max_delegation_depth or AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT)
    max_concurrent = int(lineage.max_concurrent_delegations or AI_NETWORK_MAX_CONCURRENT_DELEGATIONS_DEFAULT)
    if row is None:
        db.add(
            DelegationSessionLineage(
                session_id=worker_session_id,
                user_id=user_id,
                root_scope_id=lineage.root_scope_id,
                root_scope_kind=lineage.root_scope_kind,
                root_ai_instance_id=lineage.root_ai_instance_id,
                parent_session_id=parent_session_id,
                parent_ai_instance_id=parent_ai_instance_id,
                depth=int(lineage.depth),
                ancestor_ai_ids=ancestors,
                max_delegation_depth=max_depth,
                max_concurrent_delegations=max_concurrent,
                last_ticket_id=ticket_id,
            )
        )
        await db.flush()
        return
    busy = await worker_session_lane_occupied(
        db,
        user_id=user_id,
        worker_session_id=worker_session_id,
        exclude_execution_id=ticket_id,
    )
    if busy:
        existing = list(row.ancestor_ai_ids) if isinstance(row.ancestor_ai_ids, list) else []
        row.depth = max(int(row.depth or 1), int(lineage.depth))
        row.ancestor_ai_ids = list(_append_unique(existing, *ancestors))
        row.max_delegation_depth = min(int(row.max_delegation_depth or max_depth), max_depth)
        row.max_concurrent_delegations = min(
            int(row.max_concurrent_delegations or max_concurrent),
            max_concurrent,
        )
    else:
        row.user_id = user_id
        row.root_scope_id = lineage.root_scope_id
        row.root_scope_kind = lineage.root_scope_kind
        row.root_ai_instance_id = lineage.root_ai_instance_id
        row.parent_session_id = parent_session_id
        row.parent_ai_instance_id = parent_ai_instance_id
        row.depth = int(lineage.depth)
        row.ancestor_ai_ids = ancestors
        row.max_delegation_depth = max_depth
        row.max_concurrent_delegations = max_concurrent
    row.last_ticket_id = ticket_id
    await db.flush()


# ---------------------------------------------------------------------------
# Single-ticket launch admission
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DelegationLaunchAdmission:
    """Admission plan for one delegated ticket, applied inside the launch transaction.

    ``delegation/runtime.launch_delegation_execution`` calls :meth:`lock_tree`
    before the worker-session mutex (lock order root -> worker) and
    :meth:`confirm` after its busy and Owner-stop checks, then records the
    lineage (:meth:`record`) in the same transaction as the ticket row. A
    delegation carrying a Parent-session snapshot calls :meth:`lock_tree`
    earlier, before the snapshot takes the calling session's mutex (root ->
    Parent -> worker at every depth).
    """

    user_id: UUID
    tree: DelegationLineage
    child: DelegationLineage | None
    parent_session_id: UUID | None
    parent_ai_instance_id: UUID | None
    worker_session_id: UUID | None
    lane_succession: bool
    reservation_counted: bool
    max_concurrent_delegations: int
    caller_ai_id: UUID | None = None

    @property
    def counts_lanes(self) -> bool:
        # A queued follow-up already holds its lane since it was queued; a batch
        # item consuming a reservation counted in this tree is already counted.
        return not self.lane_succession and not self.reservation_counted

    def lineage_summary(self) -> dict[str, Any]:
        """Audit summary of *this ticket's* admission, written into its metadata.

        It is the lineage the ticket was admitted at (the child lineage, or the
        worker session's recorded lineage for a queued launch), fixed before the
        ticket row exists. It is not a projection of the worker session's lane
        row: a busy session's tighten-only merge (:func:`upsert_worker_session_lineage`)
        may leave that row deeper or with a smaller limit than this summary.
        Admission always reads the row, never this summary.
        """

        lineage = self.child or self.tree
        return {
            "depth": int(lineage.depth),
            "root_scope_kind": lineage.root_scope_kind,
            "max_delegation_depth": int(
                lineage.max_delegation_depth or AI_NETWORK_MAX_DELEGATION_DEPTH_DEFAULT
            ),
        }

    async def _requested_lanes(self, db: Any) -> int:
        if self.worker_session_id is not None and await worker_session_lane_occupied(
            db,
            user_id=self.user_id,
            worker_session_id=self.worker_session_id,
        ):
            return 0
        return 1

    async def _evaluate(self, db: Any) -> DelegationAdmissionRejection | None:
        if not self.counts_lanes:
            return None
        requested = await self._requested_lanes(db)
        if requested <= 0:
            return None
        occupancy = await count_tree_occupancy(db, user_id=self.user_id, lineage=self.tree)
        return _concurrency_rejection(
            occupancy=occupancy,
            requested=requested,
            cap=self.max_concurrent_delegations,
            root_scope_kind=self.tree.root_scope_kind,
        )

    async def precheck(self, db: Any) -> DelegationAdmissionRejection | None:
        """Unlocked early refusal before attachments, snapshots or sessions are made."""

        return await self._evaluate(db)

    async def lock_tree(self, db: Any) -> None:
        if self.counts_lanes:
            await lock_delegation_tree_scope(
                db,
                user_id=self.user_id,
                lineage=self.tree,
                fallback_ai_instance_id=self.caller_ai_id,
            )

    async def confirm(self, db: Any) -> DelegationAdmissionRejection | None:
        """Authoritative count; must run after :meth:`lock_tree` in the same transaction."""

        return await self._evaluate(db)

    async def record(self, db: Any, *, worker_session_id: UUID, ticket_id: UUID) -> None:
        if self.child is None:
            # Queued follow-up in a session that already carries its lineage:
            # the lane keeps it (never re-derived from the queue's parent context).
            return
        await upsert_worker_session_lineage(
            db,
            user_id=self.user_id,
            worker_session_id=worker_session_id,
            lineage=self.child,
            parent_session_id=self.parent_session_id,
            parent_ai_instance_id=self.parent_ai_instance_id,
            ticket_id=ticket_id,
        )


async def prepare_delegation_launch_admission(
    db: Any,
    *,
    user_id: UUID,
    caller_ai_id: UUID,
    target_ai_id: UUID,
    context: Mapping[str, Any] | None,
    config: Any,
    worker_session_id: UUID | None = None,
    lane_succession: bool = False,
    batch_binding: EvidenceCohortBinding | None = None,
    parent_execution_id: UUID | None = None,
) -> tuple[DelegationLaunchAdmission | None, DelegationAdmissionRejection | None]:
    """Decide depth/cycle and pre-check concurrency for one delegated ticket.

    ``lane_succession`` is a verified queued follow-up launch into
    ``worker_session_id``: it reuses that session's recorded lineage (never the
    queue row's parent context), rechecks only its depth against tightened
    limits and needs no new lane. Without a recorded row (a session from before
    lineage tracking) the caller's lineage is used and recorded.
    """

    context = context or {}
    try:
        recorded_lane: DelegationLineage | None = None
        if lane_succession and worker_session_id is not None:
            recorded_lane = await load_worker_session_lineage(
                db,
                user_id=user_id,
                worker_session_id=worker_session_id,
            )
        if recorded_lane is not None:
            rejection = check_worker_lane_depth(recorded_lane, config=config)
            if rejection is not None:
                return None, rejection
            tree = recorded_lane
            child: DelegationLineage | None = None
        else:
            tree = await resolve_caller_delegation_lineage(
                db,
                user_id=user_id,
                caller_ai_id=caller_ai_id,
                context=context,
            )
            rejection = check_depth_and_cycle(tree, target_ai_id=target_ai_id, config=config)
            if rejection is not None:
                return None, rejection
            child = child_lineage(tree, target_ai_id=target_ai_id, config=config)
    except DelegationLineageUnverifiableError as exc:
        return None, exc.rejection

    reservation_counted = False
    if not lane_succession and batch_binding is not None and parent_execution_id is not None:
        reservation = await load_live_planned_batch_slot_reservation(
            db=db,
            user_id=user_id,
            binding=batch_binding,
            parent_execution_id=parent_execution_id,
            worker_ai_id=target_ai_id,
        )
        if reservation is not None:
            reservation_counted = await _session_in_tree(
                db,
                user_id=user_id,
                lineage=tree,
                session_id=reservation.parent_session_id,
            )

    admission = DelegationLaunchAdmission(
        user_id=user_id,
        tree=tree,
        child=child,
        parent_session_id=_coerce_uuid(context.get("session_id")),
        parent_ai_instance_id=caller_ai_id,
        worker_session_id=worker_session_id,
        lane_succession=lane_succession,
        reservation_counted=reservation_counted,
        max_concurrent_delegations=effective_max_concurrent_delegations(tree, config),
        caller_ai_id=caller_ai_id,
    )
    if worker_session_id is None:
        # Early refusal only for a new worker session. Reusing a session is
        # decided entirely inside the launch's lock block, in the order busy
        # follow-up -> Owner stop / approval wait -> tree concurrency, so a
        # full tree never hides a verdict that no retry can change.
        rejection = await admission.precheck(db)
        if rejection is not None:
            return None, rejection
    return admission, None


# ---------------------------------------------------------------------------
# Queued follow-up admission (continue_ticket route=queue)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QueuedFollowUpAdmission:
    """Admission plan for one follow-up queued into an existing worker session.

    A queued item holds its worker session's lane from the moment it is queued
    (lanes count queued/launching follow-ups), so queueing into an idle session
    is a new lane and is counted here under the tree mutex, while the queued
    launch later needs no lane of its own.
    """

    user_id: UUID
    tree: DelegationLineage
    child: DelegationLineage | None
    worker_session_id: UUID
    caller_ai_id: UUID
    parent_session_id: UUID | None
    root_ticket_id: UUID | None
    max_concurrent_delegations: int

    async def confirm(self, db: Any) -> DelegationAdmissionRejection | None:
        """Count under the tree mutex right before the enqueue.

        Must run in the enqueue's transaction; the enqueue commit releases the
        mutex. Does not commit; on a refusal the caller must roll back. A
        session without a recorded lineage (created before lineage tracking)
        gets one here, so its queued lane is counted in this tree.

        The tree mutex is taken before the lane is inspected: a follow-up
        queued behind a running ticket keeps that lane, and no other admission
        may count the tree between the ticket ending and this enqueue commit.
        """

        await lock_delegation_tree_scope(
            db,
            user_id=self.user_id,
            lineage=self.tree,
            fallback_ai_instance_id=self.caller_ai_id,
        )
        lane_busy = await worker_session_lane_occupied(
            db,
            user_id=self.user_id,
            worker_session_id=self.worker_session_id,
        )
        if not lane_busy:
            occupancy = await count_tree_occupancy(db, user_id=self.user_id, lineage=self.tree)
            rejection = _concurrency_rejection(
                occupancy=occupancy,
                requested=1,
                cap=self.max_concurrent_delegations,
                root_scope_kind=self.tree.root_scope_kind,
            )
            if rejection is not None:
                return rejection
        if self.child is not None and self.root_ticket_id is not None:
            existing = await load_worker_session_lineage(
                db,
                user_id=self.user_id,
                worker_session_id=self.worker_session_id,
                for_update=True,
            )
            if existing is None:
                await upsert_worker_session_lineage(
                    db,
                    user_id=self.user_id,
                    worker_session_id=self.worker_session_id,
                    lineage=self.child,
                    parent_session_id=self.parent_session_id,
                    parent_ai_instance_id=self.caller_ai_id,
                    ticket_id=self.root_ticket_id,
                )
        return None


async def plan_queued_follow_up_admission(
    db: Any,
    *,
    user_id: UUID,
    caller_ai_id: UUID,
    worker_ai_id: UUID,
    worker_session_id: UUID,
    context: Mapping[str, Any] | None,
    config: Any,
    root_ticket_id: UUID | None,
) -> tuple[QueuedFollowUpAdmission | None, DelegationAdmissionRejection | None]:
    """Depth (and, without a recorded lineage, cycle) for a queued follow-up.

    Read-only, so it runs before the policy approval (``ask``). The follow-up
    runs at the worker session's recorded depth; only a limit tightened since
    the tree grew refuses it. Never derived from the queue row's parent context.
    """

    context = context or {}
    try:
        recorded_lane = await load_worker_session_lineage(
            db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        )
        if recorded_lane is not None:
            rejection = check_worker_lane_depth(recorded_lane, config=config)
            if rejection is not None:
                return None, rejection
            tree = recorded_lane
            child: DelegationLineage | None = None
        else:
            caller_lineage = await resolve_caller_delegation_lineage(
                db,
                user_id=user_id,
                caller_ai_id=caller_ai_id,
                context=context,
            )
            rejection = check_depth_and_cycle(caller_lineage, target_ai_id=worker_ai_id, config=config)
            if rejection is not None:
                return None, rejection
            tree = caller_lineage
            child = child_lineage(caller_lineage, target_ai_id=worker_ai_id, config=config)
    except DelegationLineageUnverifiableError as exc:
        return None, exc.rejection
    return (
        QueuedFollowUpAdmission(
            user_id=user_id,
            tree=tree,
            child=child,
            worker_session_id=worker_session_id,
            caller_ai_id=caller_ai_id,
            parent_session_id=_coerce_uuid(context.get("session_id")),
            root_ticket_id=root_ticket_id,
            max_concurrent_delegations=effective_max_concurrent_delegations(tree, config),
        ),
        None,
    )


# ---------------------------------------------------------------------------
# Batch admission (delegate_batch)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DelegationBatchAdmission:
    """All-or-nothing reservation of ``requested`` lanes for one delegate_batch."""

    user_id: UUID
    tree: DelegationLineage
    requested: int
    max_concurrent_delegations: int
    caller_ai_id: UUID

    async def _evaluate(self, db: Any) -> DelegationAdmissionRejection | None:
        occupancy = await count_tree_occupancy(db, user_id=self.user_id, lineage=self.tree)
        return _concurrency_rejection(
            occupancy=occupancy,
            requested=self.requested,
            cap=self.max_concurrent_delegations,
            root_scope_kind=self.tree.root_scope_kind,
        )

    async def confirm(self, db: Any) -> DelegationAdmissionRejection | None:
        """Lock the tree and count again; the batch registration must follow in
        the same transaction (its planned slots are the reservation). Does not
        commit; on a refusal the caller must roll back to release the mutex."""

        await lock_delegation_tree_scope(
            db,
            user_id=self.user_id,
            lineage=self.tree,
            fallback_ai_instance_id=self.caller_ai_id,
        )
        return await self._evaluate(db)


async def plan_delegation_batch_admission(
    db: Any,
    *,
    user_id: UUID,
    caller_ai_id: UUID,
    context: Mapping[str, Any] | None,
    config: Any,
    items: list[Mapping[str, Any]],
) -> tuple[DelegationBatchAdmission | None, DelegationAdmissionRejection | None, Mapping[str, Any] | None]:
    """Depth, cycle and an unlocked concurrency pre-check for a whole batch.

    Returns ``(admission, rejection, rejected_item)``. Every item is judged
    before registration; one refused item refuses the whole batch.
    """

    try:
        tree = await resolve_caller_delegation_lineage(
            db,
            user_id=user_id,
            caller_ai_id=caller_ai_id,
            context=context,
        )
    except DelegationLineageUnverifiableError as exc:
        return None, exc.rejection, None
    for item in items:
        target_ai_id = _coerce_uuid(item.get("target_ai_id"))
        if target_ai_id is None:
            continue
        rejection = check_depth_and_cycle(tree, target_ai_id=target_ai_id, config=config)
        if rejection is not None:
            return None, rejection, item
    admission = DelegationBatchAdmission(
        user_id=user_id,
        tree=tree,
        requested=len(items),
        max_concurrent_delegations=effective_max_concurrent_delegations(tree, config),
        caller_ai_id=caller_ai_id,
    )
    rejection = await admission._evaluate(db)
    if rejection is not None:
        return None, rejection, None
    return admission, None, None


__all__ = [
    "CONCURRENCY_SCOPE_BY_ROOT_KIND",
    "DELEGATION_ADMISSION_ERROR_TYPE",
    "DELEGATION_ADMISSION_FAILURE_STAGE",
    "DELEGATION_CONCURRENCY_EXCEEDED_CODE",
    "DELEGATION_CONCURRENCY_EXCEEDED_HINT",
    "DELEGATION_CYCLE_DETECTED_CODE",
    "DELEGATION_CYCLE_DETECTED_HINT",
    "DELEGATION_DEPTH_EXCEEDED_CODE",
    "DELEGATION_DEPTH_EXCEEDED_HINT",
    "DELEGATION_LINEAGE_UNVERIFIABLE_CODE",
    "LANE_QUEUE_STATUSES",
    "ROOT_SCOPE_KIND_CONVERSATION",
    "ROOT_SCOPE_KIND_DIRECT",
    "DelegationAdmissionRejection",
    "DelegationBatchAdmission",
    "DelegationLaunchAdmission",
    "DelegationLineage",
    "DelegationLineageUnverifiableError",
    "TreeOccupancy",
    "QueuedFollowUpAdmission",
    "plan_queued_follow_up_admission",
    "check_depth_and_cycle",
    "check_worker_lane_depth",
    "child_lineage",
    "configured_max_concurrent_delegations",
    "configured_max_delegation_depth",
    "count_tree_occupancy",
    "derive_direct_scope_id",
    "effective_max_concurrent_delegations",
    "effective_max_delegation_depth",
    "load_worker_session_lineage",
    "lock_delegation_tree_scope",
    "plan_delegation_batch_admission",
    "prepare_delegation_launch_admission",
    "resolve_caller_delegation_lineage",
    "upsert_worker_session_lineage",
    "worker_session_lane_occupied",
]
