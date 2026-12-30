from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import JSON, and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import flag_modified

from kait_os_main.core.execution.delegation_obligation import extract_delegation_obligation_metadata
from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.delegation_queue import DelegationQueueItem
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

# Bump when queue dispatch semantics require a live module refresh in long-running
# graph workers. The hot-reloaded network facade validates this sentinel before
# calling the service owner.

DELEGATION_QUEUE_STATUS_QUEUED = "queued"
DELEGATION_QUEUE_STATUS_LAUNCHING = "launching"
DELEGATION_QUEUE_STATUS_RUNNING = "running"
DELEGATION_QUEUE_STATUS_COMPLETED = "completed"
DELEGATION_QUEUE_STATUS_FAILED = "failed"
DELEGATION_QUEUE_STATUS_CANCELLED = "cancelled"

_TERMINAL_STATUSES = {
    str(ExecutionStatus.COMPLETED),
    str(ExecutionStatus.FAILED),
    str(ExecutionStatus.INTERRUPTED),
    str(ExecutionStatus.TIMEOUT),
}
_ACTIVE_STATUSES = {str(ExecutionStatus.PENDING), str(ExecutionStatus.RUNNING)}
_QUEUE_OCCUPIED_STATUSES = {
    DELEGATION_QUEUE_STATUS_LAUNCHING,
    DELEGATION_QUEUE_STATUS_RUNNING,
}
_MAX_SQLITE_POSITION_RETRIES = 16
_DELEGATION_QUEUE_LAUNCH_NAMESPACE = UUID("7d42f35e-026d-4c2d-b55a-01f3cb7e7ad8")
_DELEGATION_QUEUE_LAUNCH_LEASE_SECONDS = 120
_DELEGATION_QUEUE_PUBLISH_LEASE_SECONDS = 120
_LAUNCH_IDENTITY_METADATA_KEY = "launch_identity"
_LAUNCH_IDENTITY_CONTRACT = "delegation_queue_launch.v1"

_LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_CLAIMED = "queue_publish_claimed"
_LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED = "queue_publish_verified"

_FOLLOWUP_DISPATCH_METADATA_KEY = "followup_dispatch"
_FOLLOWUP_DISPATCH_CONTRACT = "delegation_queue_followup_dispatch.v1"
_FOLLOWUP_DISPATCH_STATE_REQUIRED = "required"
_FOLLOWUP_DISPATCH_STATE_CLAIMED = "claimed"
_FOLLOWUP_DISPATCH_STATE_CONSUMED = "consumed"
_FOLLOWUP_DISPATCH_CLAIM_LEASE_SECONDS = 120
_FOLLOWUP_DISPATCH_VERIFICATION_HOLD_REASON = (
    "delegation_queue_followup_dispatch_verification_hold"
)

_FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES = {
    DELEGATION_QUEUE_STATUS_COMPLETED,
    DELEGATION_QUEUE_STATUS_FAILED,
    DELEGATION_QUEUE_STATUS_CANCELLED,
}

# Enqueue-time AI_NETWORK_CONFIG admission receipt written by the ai_network
# facade (tools/handlers/agent/network_handler.py). Server-owned row metadata;
# never derived from model arguments.
QUEUE_POLICY_ADMISSION_METADATA_KEY = "policy_admission"
QUEUE_ATTACHMENT_TRANSPORT_CAPS_METADATA_KEY = "attachment_transport_caps"
_QUEUE_APPROVAL_POLICY_KEY = "delegate_task"

# A queued launch runs in the background, where no person can answer a HITL
# prompt. Policy tightened to ``ask`` after admission fails closed with this code.
DELEGATION_QUEUE_DISPATCH_APPROVAL_REQUIRED_CODE = "ai_network_policy_requires_approval_at_dispatch"
DELEGATION_QUEUE_LAUNCH_FAILURE_REASON = "delegation_queue_launch_failed"
# One dispatch call advances past at most this many consecutive launch failures
# (each failure is closed with its own failure ticket and parent notification).
_MAX_QUEUE_DISPATCH_ADVANCES = 20
# Allowlist: the dispatch loop advances past a launch failure only when the
# failure is a verdict about that follow-up under the current owner policy,
# target, attachments, or worker-session ownership. A later follow-up is then
# judged on its own and is either launched or closed with its own failure
# ticket. Every other failure -- the worker session is busy
# (``worker_session_busy``), the execution backend refused the enqueue
# (``enqueue_failed``), a server/context error, or an unknown code -- would fail
# every later follow-up the same way right now, so the advance stops and they
# stay ``queued`` instead of being closed irreversibly.
_ITEM_SCOPED_QUEUE_LAUNCH_FAILURE_CODES = frozenset(
    {
        # Launch-time approval: policy tightened to ``ask`` after admission.
        DELEGATION_QUEUE_DISPATCH_APPROVAL_REQUIRED_CODE,
        # AI_NETWORK_CONFIG verdicts (network_policy.py / delegation handler).
        "ai_network_policy_denied",
        "ai_network_delegation_disabled",
        "ai_network_target_denied",
        "ai_network_execution_mode_denied",
        "ai_network_attachment_mode_denied",
        "invalid_attachment_mode",
        # AI_NETWORK_CONFIG delegation limits (delegation_admission.py; string
        # literals because that owner imports this module): a limit tightened
        # below the worker session's recorded depth, or a pre-lineage session
        # whose target is an ancestor. Left queued, the later follow-ups would
        # keep holding the session's lane in the tree's concurrency cap with no
        # dispatch trigger left, so each is closed like any policy refusal.
        # The retryable concurrency verdict never occurs here (a queued launch
        # inherits its lane) and is deliberately absent.
        "ai_network_depth_exceeded",
        "ai_network_cycle_detected",
        # Attachment admission of this follow-up (delegation/runtime.py).
        "attachment_count_limit_exceeded",
        "attachment_file_bytes_limit_exceeded",
        "attachment_total_bytes_limit_exceeded",
        "attachment_inline_bytes_limit_exceeded",
        "attachment_parsed_chars_limit_incompatible",
        "delegation_source_required",
        "delegation_source_unavailable",
        # Target and worker-session ownership verdicts.
        "target_ai_not_found",
        "invalid_target_ai_id",
        "caller_ai_mismatch",
        "missing_caller_ai_provenance",
    }
)


def _coerce_text(value: Any) -> str:
    return str(value or "").strip()



def _coerce_bool(value: Any, *, default: bool) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _coerce_uuid_text(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        return text



def _queue_caller_ai_id(item: DelegationQueueItem) -> str | None:
    metadata = item.item_metadata if isinstance(item.item_metadata, dict) else {}
    caller_ai_id = _coerce_uuid_text(metadata.get("caller_ai_id"))
    return caller_ai_id or None


def _queue_metadata(item: DelegationQueueItem) -> dict[str, Any]:
    return item.item_metadata if isinstance(item.item_metadata, dict) else {}


def _clone_queue_json_object(value: dict[str, Any]) -> dict[str, Any]:
    cloned = clone_json_value(value)
    if not isinstance(cloned, dict):  # pragma: no cover - dict input invariant
        raise TypeError("queue JSON object clone must remain an object")
    return cloned


def _clone_optional_queue_json_object(value: Any) -> dict[str, Any] | None:
    return _clone_queue_json_object(value) if isinstance(value, dict) else None


def _queue_launch_execution_id(queue_item_id: UUID) -> UUID:
    return uuid5(_DELEGATION_QUEUE_LAUNCH_NAMESPACE, str(queue_item_id))


def _validated_queue_launch_execution_id(
    item: DelegationQueueItem,
) -> tuple[UUID | None, str | None]:
    identity = _queue_launch_identity(item)
    if not identity:
        return None, "missing_launch_identity"
    if _coerce_text(identity.get("contract")) != _LAUNCH_IDENTITY_CONTRACT:
        return None, "invalid_launch_identity_contract"
    execution_id_text = _coerce_uuid_text(identity.get("execution_id"))
    if not execution_id_text:
        return None, "missing_launch_execution_id"
    try:
        execution_id = UUID(execution_id_text)
    except (TypeError, ValueError):
        return None, "invalid_launch_execution_id"
    if execution_id != _queue_launch_execution_id(item.queue_item_id):
        return None, "non_deterministic_launch_execution_id"
    if item.launched_ticket_id is not None:
        try:
            launched_ticket_id = UUID(str(item.launched_ticket_id))
        except (TypeError, ValueError):
            return None, "invalid_launched_ticket_id"
        if launched_ticket_id != execution_id:
            return None, "launched_ticket_id_mismatch"
    return execution_id, None


def _queue_launch_identity(item: DelegationQueueItem) -> dict[str, Any]:
    metadata = _queue_metadata(item)
    value = metadata.get(_LAUNCH_IDENTITY_METADATA_KEY)
    return dict(value) if isinstance(value, dict) else {}


def _queue_followup_dispatch(item: DelegationQueueItem) -> dict[str, Any]:
    metadata = _queue_metadata(item)
    value = metadata.get(_FOLLOWUP_DISPATCH_METADATA_KEY)
    return dict(value) if isinstance(value, dict) else {}


def _validate_queue_followup_dispatch_marker(
    item: DelegationQueueItem,
    *,
    allow_consumed_replay: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    """Validate one follow-up marker against its authoritative queue row."""

    marker = _queue_followup_dispatch(item)
    if not marker:
        return None, "missing_followup_dispatch_marker"
    if item.status not in _FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES:
        return None, "followup_dispatch_nonterminal_queue_item"
    if _coerce_text(marker.get("contract")) != _FOLLOWUP_DISPATCH_CONTRACT:
        return None, "invalid_followup_dispatch_contract"
    expected_bindings = {
        "source_queue_item_id": str(item.queue_item_id),
        "user_id": str(item.user_id),
        "worker_session_id": str(item.worker_session_id),
    }
    for field, expected in expected_bindings.items():
        if _coerce_uuid_text(marker.get(field)) != expected:
            return None, f"followup_dispatch_{field}_mismatch"
    state = _coerce_text(marker.get("state"))
    if state in {
        _FOLLOWUP_DISPATCH_STATE_REQUIRED,
        _FOLLOWUP_DISPATCH_STATE_CLAIMED,
    }:
        return marker, "valid"
    if allow_consumed_replay and state == _FOLLOWUP_DISPATCH_STATE_CONSUMED:
        return marker, "already_consumed"
    return None, "invalid_followup_dispatch_state"


def _set_queue_followup_dispatch_required(
    item: DelegationQueueItem,
    *,
    now: datetime,
) -> dict[str, Any]:
    previous = _queue_followup_dispatch(item)
    if _coerce_text(previous.get("state")) == _FOLLOWUP_DISPATCH_STATE_CONSUMED:
        return previous
    marker = {
        "contract": _FOLLOWUP_DISPATCH_CONTRACT,
        "state": _FOLLOWUP_DISPATCH_STATE_REQUIRED,
        "source_queue_item_id": str(item.queue_item_id),
        "user_id": str(item.user_id),
        "worker_session_id": str(item.worker_session_id),
        "required_at": previous.get("required_at") or now.isoformat(),
    }
    if previous.get("attempt_count") is not None:
        marker["attempt_count"] = previous.get("attempt_count")
    metadata = dict(_queue_metadata(item))
    metadata[_FOLLOWUP_DISPATCH_METADATA_KEY] = marker
    item.item_metadata = metadata
    flag_modified(item, "item_metadata")
    return marker


def _queue_followup_dispatch_claim_is_live(
    marker: dict[str, Any],
    *,
    now: datetime,
) -> bool:
    if _coerce_text(marker.get("state")) != _FOLLOWUP_DISPATCH_STATE_CLAIMED:
        return False
    lease_expires_at = _parse_utc_datetime(marker.get("claim_lease_expires_at"))
    return lease_expires_at is not None and lease_expires_at > now


def _parse_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = _coerce_text(value)
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _queue_launch_lease_expired(item: DelegationQueueItem, *, now: datetime) -> bool:
    lease_expires_at = _parse_utc_datetime(_queue_launch_identity(item).get("lease_expires_at"))
    if lease_expires_at is None:
        return True
    return lease_expires_at <= now


def _update_queue_launch_identity_state(
    item: DelegationQueueItem,
    *,
    state: str,
    completed_at: datetime | None = None,
) -> None:
    identity = _queue_launch_identity(item)
    if not identity:
        return
    identity["state"] = state
    if completed_at is not None:
        identity["completed_at"] = completed_at.isoformat()
    metadata = dict(_queue_metadata(item))
    metadata[_LAUNCH_IDENTITY_METADATA_KEY] = identity
    item.item_metadata = metadata
    flag_modified(item, "item_metadata")


def _queue_lock_key(*, user_id: UUID, worker_session_id: UUID) -> str:
    return f"delegation_queue:{user_id}:{worker_session_id}"


def _queue_policy_admission(item: DelegationQueueItem) -> dict[str, Any]:
    value = _queue_metadata(item).get(QUEUE_POLICY_ADMISSION_METADATA_KEY)
    return dict(value) if isinstance(value, dict) else {}


def _queue_parent_context(item: DelegationQueueItem, *, db: Any, source: str) -> dict[str, Any]:
    metadata = _queue_metadata(item)
    context: dict[str, Any] = {
        "db": db,
        "user_id": str(item.user_id),
        "session_id": str(item.parent_session_id),
        "current_ai_id": _queue_caller_ai_id(item),
        "_delegation_queue_dispatch_source": source,
    }
    admission = _queue_policy_admission(item)
    if (
        _coerce_text(admission.get("policy_key")) == _QUEUE_APPROVAL_POLICY_KEY
        and _coerce_text(admission.get("decision")) == "approved"
    ):
        # The human approved this exact queue row when it was admitted; the
        # approval is bound to this one launch and never widened.
        context["approved_tool_names"] = [_QUEUE_APPROVAL_POLICY_KEY]
    for key in ("parent_execution_id", "parent_tool_call_id", "parent_processor_id"):
        value = _coerce_text(metadata.get(key))
        if not value:
            continue
        context_key = {
            "parent_execution_id": "execution_id",
            "parent_tool_call_id": "tool_call_id",
            "parent_processor_id": "processor_id",
        }[key]
        context[context_key] = value
    return context


def _queue_delegate_params(item: DelegationQueueItem) -> dict[str, Any]:
    metadata = _queue_metadata(item)
    launch_execution_id = _coerce_uuid_text(
        _queue_launch_identity(item).get("execution_id") or item.launched_ticket_id
    )
    effective_attachment_mode = _coerce_text(metadata.get("attachment_mode_effective")) or "inline"
    params = {
        "target_ai_id": str(item.worker_ai_id),
        "instruction": item.instruction,
        "attachments": item.attachments or [],
        "attachment_mode": effective_attachment_mode,
        "_attachment_mode_frozen": True,
        "session_mode": "explicit",
        "session_id": str(item.worker_session_id),
        "result_policy": _coerce_text(metadata.get("result_policy")) or "notify",
        "execution_mode": _coerce_text(metadata.get("execution_mode")) or "async",
        "await_notification": _coerce_bool(metadata.get("await_notification"), default=True),
        "track_in_parent_session": _coerce_bool(metadata.get("track_in_parent_session"), default=True),
        "continued_from_ticket_id": str(item.after_ticket_id or item.root_ticket_id or ""),
        "tracking_label": f"queued follow-up #{item.position}",
    }
    if launch_execution_id:
        params["_trusted_execution_id"] = launch_execution_id
        params["_delegation_queue_item_id"] = str(item.queue_item_id)
    if "attachment_mode_requested" in metadata:
        params["_attachment_mode_requested"] = metadata.get("attachment_mode_requested")
    frozen_caps = metadata.get(QUEUE_ATTACHMENT_TRANSPORT_CAPS_METADATA_KEY)
    if isinstance(frozen_caps, dict) and frozen_caps:
        # Use-site caps admitted at enqueue; delegate_task only tightens with them.
        params["_attachment_transport_caps_frozen"] = dict(frozen_caps)
    return params


def _queue_item_to_dict(item: DelegationQueueItem) -> dict[str, Any]:
    return {
        "queue_item_id": str(item.queue_item_id),
        "user_id": str(item.user_id),
        "parent_session_id": str(item.parent_session_id),
        "worker_session_id": str(item.worker_session_id),
        "worker_ai_id": str(item.worker_ai_id),
        "root_ticket_id": str(item.root_ticket_id) if item.root_ticket_id else None,
        "after_ticket_id": str(item.after_ticket_id) if item.after_ticket_id else None,
        "launched_ticket_id": str(item.launched_ticket_id) if item.launched_ticket_id else None,
        "position": item.position,
        "status": item.status,
        "instruction": item.instruction,
        "attachments": item.attachments or [],
        "metadata": item.item_metadata or {},
        "error_info": item.error_info,
        "created_at": item.created_at.isoformat() if hasattr(item.created_at, "isoformat") else None,
        "updated_at": item.updated_at.isoformat() if hasattr(item.updated_at, "isoformat") else None,
        "launched_at": item.launched_at.isoformat() if hasattr(item.launched_at, "isoformat") else None,
        "completed_at": item.completed_at.isoformat() if hasattr(item.completed_at, "isoformat") else None,
    }


async def _refresh_queue_item_if_supported(db: Any, item: DelegationQueueItem) -> None:
    refresh = getattr(db, "refresh", None)
    if callable(refresh):
        await refresh(item)


async def _reload_queue_item(
    *,
    db: Any,
    queue_item_id: UUID,
) -> DelegationQueueItem | None:
    result = await db.execute(
        select(DelegationQueueItem)
        .where(DelegationQueueItem.queue_item_id == queue_item_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def _commit_and_reload_queue_item(
    *,
    db: Any,
    item: DelegationQueueItem,
) -> DelegationQueueItem:
    queue_item_id = UUID(str(item.queue_item_id))
    await db.commit()
    reloaded = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    return reloaded if reloaded is not None else item


async def resolve_delegation_ticket_for_queue(
    *,
    db: Any,
    ticket_id: UUID,
    user_id: UUID,
) -> tuple[ExecutionState | None, dict[str, Any]]:
    state = await crud_execution_state.get_execution_state_for_user(db, ticket_id, user_id)
    if state is None:
        return None, {}
    delegation = extract_delegation_obligation_metadata(getattr(state, "input_data", None))
    return state, delegation


async def repair_legacy_queued_followup_parent_scope(
    *, db: Any, ticket_id: UUID, user_id: UUID, caller_ai_id: UUID,
) -> dict[str, Any]:
    """Explicit maintenance repair, never result consumption or fetch fallback.

    Correct only the known mixed old-ticket-session/current-execution capsule,
    proven by exact queued launch and the issuing parent's durable tool pair.
    Caller owns commit. Refuse ambiguous, delivered, or cross-owner evidence.
    """
    import hashlib
    import json
    from kait_os_main.db_models.chat_session import ChatSession
    from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

    def require(condition: Any, reason: str) -> None:
        if not condition:
            raise ValueError("queued_followup_parent_repair_refused:" + reason)

    queues = (await db.execute(select(DelegationQueueItem).where(
        DelegationQueueItem.launched_ticket_id == ticket_id,
        DelegationQueueItem.user_id == user_id,
    ))).scalars().all()
    require(len(queues) == 1, "exact_launch_missing")
    item = queues[0]
    # Share consumption/publication admission mutexes before locking rows. The
    # old and corrected scopes are both fenced; no wake/claim can race the repair.
    from kait_os_main.services.execution.session_continuation_admission import _lock_scope
    initial_parent_id = UUID(str(_queue_metadata(item).get("parent_execution_id")))
    initial_parent = await db.get(ExecutionState, initial_parent_id)
    require(initial_parent is not None and str(initial_parent.user_id) == str(user_id)
            and str(initial_parent.ai_instance_id) == str(caller_ai_id), "issuing_caller_mismatch")
    for scope_session in sorted({item.parent_session_id, initial_parent.session_id}, key=str):
        await _lock_scope(db, user_id=user_id, session_id=scope_session, ai_instance_id=caller_ai_id)
    item = (await db.execute(select(DelegationQueueItem).where(
        DelegationQueueItem.queue_item_id == item.queue_item_id,
        DelegationQueueItem.user_id == user_id,
    ).with_for_update().execution_options(populate_existing=True))).scalar_one()
    worker = (await db.execute(select(ExecutionState).where(
        ExecutionState.execution_id == ticket_id, ExecutionState.user_id == user_id,
    ).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    require(worker is not None, "worker_missing")
    delegation = extract_delegation_obligation_metadata(worker.input_data)
    existing = delegation.get("queued_parent_scope_repair")
    if isinstance(existing, dict):
        require(existing.get("caller_ai_id") == str(caller_ai_id), "repair_caller_mismatch")
        return {"repaired": False, "idempotent": True, "receipt": existing}
    metadata = _queue_metadata(item)
    parent_id = UUID(str(metadata.get("parent_execution_id")))
    parent = await db.get(ExecutionState, parent_id)
    root = await db.get(ExecutionState, item.root_ticket_id)
    require(parent is not None and root is not None, "parent_or_root_missing")
    root_delegation = extract_delegation_obligation_metadata(root.input_data)
    require(all(str(s.user_id) == str(user_id) for s in (worker, parent, root)), "user_mismatch")
    require(str(parent.ai_instance_id) == str(caller_ai_id), "issuing_caller_mismatch")
    require(all(str(d.get("caller_ai_id")) == str(caller_ai_id) for d in (delegation, root_delegation, metadata)), "ticket_caller_mismatch")
    require(str(worker.session_id) == str(root.session_id) == str(item.worker_session_id), "worker_session_mismatch")
    require(str(worker.ai_instance_id) == str(root.ai_instance_id) == str(item.worker_ai_id), "worker_ai_mismatch")
    require(str(delegation.get("parent_execution_id")) == str(parent_id), "parent_execution_mismatch")
    require(str(delegation.get("parent_session_id")) == str(item.parent_session_id) == str(root_delegation.get("parent_session_id")), "legacy_shape_mismatch")
    require(str(parent.session_id) != str(item.parent_session_id), "not_legacy_mismatch")
    require(_coerce_text(metadata.get("source")) == "ai_network_continue_ticket" and metadata.get("route") == "queue", "queue_source_mismatch")
    require(str(_queue_launch_identity(item).get("execution_id")) == str(ticket_id), "launch_identity_mismatch")
    require(str(delegation.get("continuation", {}).get("continued_from_ticket_id")) == str(item.root_ticket_id), "ancestry_mismatch")
    require(not any(delegation.get(k) for k in ("result_seen_at", "manual_result_consumption", "parent_completion_report_applied_at", "parent_completion_report_published_at", "terminal_parent_worker_fact_continuation_execution_id")), "delivery_already_claimed")
    require(str(worker.status) in _TERMINAL_STATUSES and item.status in _FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES, "not_terminal")
    linked = (await db.execute(select(ExecutionState.execution_id).where(
        ExecutionState.user_id == user_id,
        ExecutionState.input_data["source"].as_string() == "worker_fact_terminal_parent_continuation",
        ExecutionState.input_data["metadata"]["worker_fact_terminal_parent_continuation"]["worker_execution_id"].as_string() == str(ticket_id),
    ).limit(1))).scalar_one_or_none()
    require(linked is None, "continuation_already_exists")
    for session_id in (parent.session_id, item.parent_session_id):
        session = await db.get(ChatSession, session_id)
        require(session is not None and str(session.user_id) == str(user_id) and str(session.ai_instance_id) == str(caller_ai_id), "session_owner_mismatch")
    events = (await db.execute(select(ExecutionEventJournal).where(
        ExecutionEventJournal.execution_id == parent_id,
        ExecutionEventJournal.user_id == user_id,
        ExecutionEventJournal.session_id == parent.session_id,
        ExecutionEventJournal.ai_instance_id == caller_ai_id,
        ExecutionEventJournal.event_type.in_(("tool_call", "tool_result")),
    ))).scalars().all()
    proofs = {}
    for event in events:
        data = event.payload.get("data", {})
        args = data.get("tool_args", {})
        if (data.get("tool_call_id") != metadata.get("parent_tool_call_id")
                or data.get("tool_name") != "ai_network" or not isinstance(args, dict)
                or args.get("action") != "continue_ticket" or args.get("route") != "queue"
                or args.get("ticket_id") != str(item.root_ticket_id)
                or args.get("instruction") != item.instruction):
            continue
        require(event.event_type not in proofs, "duplicate_tool_proof")
        if event.event_type == "tool_result":
            result = data.get("result", {})
            require(data.get("status") == "completed" and result.get("success") is True
                    and result.get("queue", {}).get("queued") is True, "enqueue_not_committed")
        proofs[event.event_type] = event
    require(set(proofs) == {"tool_call", "tool_result"}, "exact_tool_pair_missing")
    require(proofs["tool_call"].seq < proofs["tool_result"].seq, "tool_order_mismatch")
    before_digest = hashlib.sha256(json.dumps(worker.input_data, sort_keys=True, default=str).encode()).hexdigest()
    receipt = {
        "schema": "kait.queued_parent_scope_repair.v1", "ticket_id": str(ticket_id),
        "queue_item_id": str(item.queue_item_id), "caller_ai_id": str(caller_ai_id),
        "parent_execution_id": str(parent_id), "old_parent_session_id": str(item.parent_session_id),
        "parent_session_id": str(parent.session_id), "before_input_digest": before_digest,
        "tool_call_journal_id": str(proofs["tool_call"].journal_id),
        "tool_result_journal_id": str(proofs["tool_result"].journal_id),
        "repaired_at": datetime.now(UTC).isoformat(), "result_consumed": False,
    }
    updated = clone_json_value(worker.input_data)
    updated["metadata"]["delegation"]["parent_session_id"] = str(parent.session_id)
    updated["metadata"]["delegation"]["queued_parent_scope_repair"] = receipt
    worker.input_data = updated
    item.parent_session_id = parent.session_id
    item.item_metadata = {**metadata, "queued_parent_scope_repair": receipt}
    await db.flush()
    return {"repaired": True, "receipt": receipt}


async def _lock_delegation_queue_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> None:
    """Serialize one worker-session queue in PostgreSQL.

    SQLite relies on the unique position constraint plus bounded retry because
    advisory transaction locks are unavailable there.
    """
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    dialect_name = str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
    if dialect_name in {"postgresql", "postgres"}:
        from sqlalchemy import text

        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": _queue_lock_key(user_id=user_id, worker_session_id=worker_session_id)},
        )


async def enqueue_delegation_queue_item(
    *,
    db: Any,
    user_id: UUID,
    parent_session_id: UUID,
    worker_session_id: UUID,
    worker_ai_id: UUID,
    root_ticket_id: UUID | None,
    after_ticket_id: UUID | None,
    instruction: str,
    attachments: list[Any] | None = None,
    metadata: dict[str, Any] | None = None,
    commit: bool = False,
) -> DelegationQueueItem:
    await _lock_delegation_queue_worker_session(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    dialect_name = str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
    attempts = _MAX_SQLITE_POSITION_RETRIES if dialect_name == "sqlite" and commit else 1

    for attempt in range(attempts):
        position_result = await db.execute(
            select(func.max(DelegationQueueItem.position)).where(
                DelegationQueueItem.user_id == user_id,
                DelegationQueueItem.worker_session_id == worker_session_id,
            )
        )
        max_position = position_result.scalar_one_or_none()
        item = DelegationQueueItem(
            queue_item_id=uuid4(),
            user_id=user_id,
            parent_session_id=parent_session_id,
            worker_session_id=worker_session_id,
            worker_ai_id=worker_ai_id,
            root_ticket_id=root_ticket_id,
            after_ticket_id=after_ticket_id,
            position=int(max_position or 0) + 1,
            status=DELEGATION_QUEUE_STATUS_QUEUED,
            instruction=instruction,
            attachments=attachments or [],
            item_metadata=metadata or {},
        )
        db.add(item)
        try:
            await db.flush()
            if commit and callable(getattr(db, "commit", None)):
                await db.commit()
            return item
        except (IntegrityError, OperationalError):
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                await rollback()
            if attempt + 1 >= attempts:
                raise
            if dialect_name == "sqlite":
                await asyncio.sleep(0.01 * (attempt + 1))

    raise RuntimeError("delegation queue position retry exhausted")


async def list_delegation_queue_items_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
    limit: int = 20,
) -> list[dict[str, Any]]:
    bounded_limit = max(1, min(int(limit or 20), 100))
    result = await db.execute(
        select(DelegationQueueItem)
        .where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
        )
        .order_by(DelegationQueueItem.position.asc(), DelegationQueueItem.created_at.asc())
        .limit(bounded_limit)
    )
    return [_queue_item_to_dict(item) for item in result.scalars().all()]


async def list_delegation_queue_items_for_parent_session(
    *,
    db: Any,
    user_id: UUID,
    parent_session_id: UUID,
    limit: int = 20,
) -> list[dict[str, Any]]:
    bounded_limit = max(1, min(int(limit or 20), 100))
    result = await db.execute(
        select(DelegationQueueItem)
        .where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.parent_session_id == parent_session_id,
        )
        .order_by(DelegationQueueItem.created_at.desc(), DelegationQueueItem.position.desc())
        .limit(bounded_limit)
    )
    return [_queue_item_to_dict(item) for item in result.scalars().all()]


async def _has_active_delegation_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> bool:
    result = await db.execute(
        select(ExecutionState.execution_id).where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == worker_session_id,
            ExecutionState.input_data["metadata"]["source"].as_string() == "agent_delegate_tool",
            ExecutionState.status.in_(tuple(_ACTIVE_STATUSES)),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _has_queue_dispatch_occupancy_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> bool:
    result = await db.execute(
        select(DelegationQueueItem.queue_item_id).where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
            DelegationQueueItem.status.in_(tuple(_QUEUE_OCCUPIED_STATUSES)),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _next_queued_item_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> DelegationQueueItem | None:
    result = await db.execute(
        select(DelegationQueueItem)
        .where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
            DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_QUEUED,
        )
        .order_by(DelegationQueueItem.position.asc(), DelegationQueueItem.created_at.asc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _claim_next_queued_item_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
    now: datetime | None = None,
) -> tuple[DelegationQueueItem | None, str]:
    item = await _next_queued_item_for_worker_session(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )
    if item is None:
        return None, "queue_empty"
    launched_at = now or datetime.now(UTC)
    launch_execution_id = _queue_launch_execution_id(item.queue_item_id)
    launch_attempt = int(_queue_launch_identity(item).get("attempt") or 0) + 1
    launch_lease_expires_at = launched_at + timedelta(seconds=_DELEGATION_QUEUE_LAUNCH_LEASE_SECONDS)
    launch_metadata = dict(_queue_metadata(item))
    launch_metadata[_LAUNCH_IDENTITY_METADATA_KEY] = {
        "contract": _LAUNCH_IDENTITY_CONTRACT,
        "execution_id": str(launch_execution_id),
        "attempt": launch_attempt,
        "claimed_at": launched_at.isoformat(),
        "lease_expires_at": launch_lease_expires_at.isoformat(),
        "state": DELEGATION_QUEUE_STATUS_LAUNCHING,
    }
    try:
        claim_result = await db.execute(
            update(DelegationQueueItem)
            .where(
                DelegationQueueItem.queue_item_id == item.queue_item_id,
                DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_QUEUED,
            )
            .values(
                status=DELEGATION_QUEUE_STATUS_LAUNCHING,
                launched_at=launched_at,
                launched_ticket_id=None,
                item_metadata=launch_metadata,
            )
            .execution_options(synchronize_session=False)
        )
    except OperationalError:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return None, "queue_claim_lost"
    if int(getattr(claim_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return None, "queue_claim_lost"
    await db.commit()
    item.status = DELEGATION_QUEUE_STATUS_LAUNCHING
    item.launched_at = launched_at
    item.launched_ticket_id = None
    item.item_metadata = launch_metadata
    await _refresh_queue_item_if_supported(db, item)
    return item, "claimed"


async def _renew_expired_queue_launch_claim(
    *,
    db: Any,
    item: DelegationQueueItem,
    now: datetime,
    _pre_cas_observation_hook: Any | None = None,
) -> tuple[bool, str | None]:
    launch_execution_id, ambiguity = _validated_queue_launch_execution_id(item)
    if ambiguity is not None or launch_execution_id is None:
        return False, ambiguity or "invalid_launch_identity"
    if item.launched_ticket_id is not None:
        return False, "launch_ticket_fk_without_child"
    identity = _queue_launch_identity(item)
    try:
        launch_attempt = int(identity.get("attempt") or 0) + 1
    except (TypeError, ValueError):
        return False, "invalid_launch_attempt"
    lease_expires_at = now + timedelta(seconds=_DELEGATION_QUEUE_LAUNCH_LEASE_SECONDS)
    renewed_identity = dict(identity)
    renewed_identity.update(
        {
            "contract": _LAUNCH_IDENTITY_CONTRACT,
            "execution_id": str(launch_execution_id),
            "attempt": launch_attempt,
            "claimed_at": now.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "state": DELEGATION_QUEUE_STATUS_LAUNCHING,
        }
    )
    previous_metadata = _clone_queue_json_object(_queue_metadata(item))
    previous_error_info = _clone_optional_queue_json_object(item.error_info)
    launch_metadata = _clone_queue_json_object(previous_metadata)
    launch_metadata[_LAUNCH_IDENTITY_METADATA_KEY] = renewed_identity
    previous_launched_at = item.launched_at
    previous_error_predicate = (
        or_(
            DelegationQueueItem.error_info.is_(None),
            DelegationQueueItem.error_info == JSON.NULL,
        )
        if previous_error_info is None
        else DelegationQueueItem.error_info == previous_error_info
    )
    if callable(_pre_cas_observation_hook):
        await _pre_cas_observation_hook()
    try:
        renew_result = await db.execute(
            update(DelegationQueueItem)
            .where(
                DelegationQueueItem.queue_item_id == item.queue_item_id,
                DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_LAUNCHING,
                DelegationQueueItem.user_id == item.user_id,
                DelegationQueueItem.worker_session_id == item.worker_session_id,
                DelegationQueueItem.launched_at == previous_launched_at,
                DelegationQueueItem.launched_ticket_id.is_(None),
                DelegationQueueItem.item_metadata == previous_metadata,
                previous_error_predicate,
            )
            .values(
                launched_at=now,
                item_metadata=launch_metadata,
                error_info={
                    "reason": "delegation_queue_launch_retry_after_expired_lease",
                    "execution_id": str(launch_execution_id),
                    "attempt": launch_attempt,
                },
            )
            .execution_options(synchronize_session=False)
        )
    except OperationalError:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return False, "launch_retry_claim_lost"
    if int(getattr(renew_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return False, "launch_retry_claim_lost"
    await db.commit()
    item.status = DELEGATION_QUEUE_STATUS_LAUNCHING
    item.launched_at = now
    item.launched_ticket_id = None
    item.item_metadata = launch_metadata
    item.error_info = {
        "reason": "delegation_queue_launch_retry_after_expired_lease",
        "execution_id": str(launch_execution_id),
        "attempt": launch_attempt,
    }
    await _refresh_queue_item_if_supported(db, item)
    return True, None


async def _find_queue_launch_child(
    *,
    db: Any,
    item: DelegationQueueItem,
) -> tuple[ExecutionState | None, str | None]:
    execution_uuid, ambiguity = _validated_queue_launch_execution_id(item)
    if ambiguity is not None or execution_uuid is None:
        return None, ambiguity or "invalid_launch_execution_id"
    result = await db.execute(
        select(ExecutionState).where(ExecutionState.execution_id == execution_uuid)
    )
    child = result.scalar_one_or_none()
    if child is None:
        return None, None
    if (
        getattr(child, "user_id", None) != item.user_id
        or getattr(child, "session_id", None) != item.worker_session_id
        or getattr(child, "ai_instance_id", None) != item.worker_ai_id
    ):
        return child, "launch_child_scope_mismatch"
    obligation = extract_delegation_obligation_metadata(getattr(child, "input_data", None))
    if obligation.get("parent_session_id") != str(item.parent_session_id):
        return child, "launch_child_parent_mismatch"
    return child, None


def _queue_publish_claim_is_live(item: DelegationQueueItem, *, now: datetime) -> bool:
    identity = _queue_launch_identity(item)
    if _coerce_text(identity.get("state")) != _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_CLAIMED:
        return False
    lease_expires_at = _parse_utc_datetime(identity.get("publish_lease_expires_at"))
    return lease_expires_at is not None and lease_expires_at > now


async def _claim_queue_child_publish(
    *,
    db: Any,
    item: DelegationQueueItem,
    child: ExecutionState,
    now: datetime,
    _pre_cas_observation_hook: Any | None = None,
) -> tuple[DelegationQueueItem | None, str]:
    if item.status != DELEGATION_QUEUE_STATUS_RUNNING:
        return None, "queue_not_running"
    if item.launched_ticket_id != child.execution_id:
        return None, "queue_child_link_mismatch"
    identity = _queue_launch_identity(item)
    previous_state = _coerce_text(identity.get("state"))
    if previous_state == _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED:
        return None, "queue_publish_already_verified"
    if _queue_publish_claim_is_live(item, now=now):
        return None, "queue_publish_claim_live"
    try:
        publish_attempt = int(identity.get("publish_attempt") or 0) + 1
    except (TypeError, ValueError):
        return None, "invalid_queue_publish_attempt"
    publish_identity = dict(identity)
    publish_identity.update(
        {
            "state": _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_CLAIMED,
            "publish_attempt": publish_attempt,
            "publish_claimed_at": now.isoformat(),
            "publish_lease_expires_at": (
                now + timedelta(seconds=_DELEGATION_QUEUE_PUBLISH_LEASE_SECONDS)
            ).isoformat(),
        }
    )
    publish_metadata = dict(_queue_metadata(item))
    previous_metadata = dict(publish_metadata)
    publish_metadata[_LAUNCH_IDENTITY_METADATA_KEY] = publish_identity
    if callable(_pre_cas_observation_hook):
        await _pre_cas_observation_hook()
    claim_result = await db.execute(
        update(DelegationQueueItem)
        .where(
            DelegationQueueItem.queue_item_id == item.queue_item_id,
            DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_RUNNING,
            DelegationQueueItem.launched_ticket_id == child.execution_id,
            DelegationQueueItem.item_metadata == previous_metadata,
        )
        .values(item_metadata=publish_metadata)
        .execution_options(synchronize_session=False)
    )
    if int(getattr(claim_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return None, "queue_publish_claim_lost"
    await db.commit()
    claimed = await _reload_queue_item(
        db=db,
        queue_item_id=UUID(str(item.queue_item_id)),
    )
    return claimed, "queue_publish_claimed"


def _new_delegation_queue_launch_reconciliation_report(*, candidate_count: int) -> dict[str, Any]:
    return {
        "candidate_count": candidate_count,
        "relinked_count": 0,
        "child_reenqueue_count": 0,
        "retry_claimed_count": 0,
        "terminal_settled_count": 0,
        "hold_count": 0,
        "dispatch_count": 0,
        "errors": [],
    }


async def _list_delegation_queue_launch_candidate_ids(
    *,
    db: Any,
    limit: int,
) -> list[UUID]:
    launch_identity_state = DelegationQueueItem.item_metadata[
        _LAUNCH_IDENTITY_METADATA_KEY
    ]["state"].as_string()
    candidate_result = await db.execute(
        select(DelegationQueueItem)
        .outerjoin(
            ExecutionState,
            ExecutionState.execution_id == DelegationQueueItem.launched_ticket_id,
        )
        .where(
            or_(
                DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_LAUNCHING,
                and_(
                    DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_RUNNING,
                    DelegationQueueItem.launched_ticket_id.is_not(None),
                    ExecutionState.status.in_(
                        (
                            str(ExecutionStatus.PENDING),
                            str(ExecutionStatus.COMPLETED),
                            str(ExecutionStatus.FAILED),
                            str(ExecutionStatus.INTERRUPTED),
                            str(ExecutionStatus.TIMEOUT),
                        )
                    ),
                    or_(
                        ExecutionState.status != str(ExecutionStatus.PENDING),
                        launch_identity_state.is_(None),
                        launch_identity_state != _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED,
                    ),
                ),
            )
        )
        .order_by(DelegationQueueItem.launched_at.asc(), DelegationQueueItem.created_at.asc())
        .limit(max(1, int(limit)))
    )
    return [UUID(str(item.queue_item_id)) for item in candidate_result.scalars().all()]


async def _persist_delegation_queue_followup_dispatch_verification_hold(
    *,
    db: Any,
    queue_item_id: UUID,
    status: str,
    user_id: UUID,
    worker_session_id: UUID,
    previous_metadata: dict[str, Any],
    previous_error_info: dict[str, Any] | None,
    validation_reason: str,
) -> bool:
    hold = {
        "reason": _FOLLOWUP_DISPATCH_VERIFICATION_HOLD_REASON,
        "detail": validation_reason,
        "queue_item_id": str(queue_item_id),
    }
    if previous_error_info == hold:
        return True
    error_predicate = (
        or_(
            DelegationQueueItem.error_info.is_(None),
            DelegationQueueItem.error_info == JSON.NULL,
        )
        if previous_error_info is None
        else DelegationQueueItem.error_info == previous_error_info
    )
    try:
        hold_result = await db.execute(
            update(DelegationQueueItem)
            .where(
                DelegationQueueItem.queue_item_id == queue_item_id,
                DelegationQueueItem.status == status,
                DelegationQueueItem.status.in_(
                    tuple(_FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES)
                ),
                DelegationQueueItem.user_id == user_id,
                DelegationQueueItem.worker_session_id == worker_session_id,
                DelegationQueueItem.item_metadata == previous_metadata,
                error_predicate,
            )
            .values(error_info=hold)
            .execution_options(synchronize_session=False)
        )
    except OperationalError:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return False
    if int(getattr(hold_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return False
    await db.commit()
    return True


async def _list_delegation_queue_followup_dispatch_candidate_ids(
    *,
    db: Any,
    limit: int,
    _post_page_scan_hook: Any | None = None,
) -> tuple[list[UUID], int]:
    normalized_limit = max(1, int(limit))
    page_size = normalized_limit
    marker_fields = [
        DelegationQueueItem.item_metadata[_FOLLOWUP_DISPATCH_METADATA_KEY][field].as_string()
        for field in (
            "contract",
            "state",
            "source_queue_item_id",
            "user_id",
            "worker_session_id",
        )
    ]
    candidate_ids: list[UUID] = []
    candidate_id_set: set[UUID] = set()
    invalid_items: list[dict[str, Any]] = []
    invalid_id_set: set[UUID] = set()
    seen_source_ids: set[UUID] = set()
    last_seen_id: UUID | None = None
    page_number = 0
    while len(candidate_ids) < normalized_limit:
        predicates = [
            DelegationQueueItem.status.in_(
                tuple(_FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES)
            ),
            or_(*(field.is_not(None) for field in marker_fields)),
        ]
        if last_seen_id is not None:
            predicates.append(DelegationQueueItem.queue_item_id > last_seen_id)
        result = await db.execute(
            select(DelegationQueueItem)
            .where(*predicates)
            .order_by(DelegationQueueItem.queue_item_id.asc())
            .limit(page_size)
        )
        page = list(result.scalars().all())
        if not page:
            break
        page_number += 1
        page_ids = [UUID(str(item.queue_item_id)) for item in page]
        next_last_seen_id = page_ids[-1]
        if last_seen_id is not None and next_last_seen_id.int <= last_seen_id.int:
            break
        last_seen_id = next_last_seen_id
        for item, queue_item_id in zip(page, page_ids, strict=True):
            if queue_item_id in seen_source_ids:
                continue
            seen_source_ids.add(queue_item_id)
            marker, validation_reason = _validate_queue_followup_dispatch_marker(
                item,
                allow_consumed_replay=True,
            )
            if marker is not None and validation_reason == "valid":
                if queue_item_id not in candidate_id_set:
                    candidate_ids.append(queue_item_id)
                    candidate_id_set.add(queue_item_id)
                if len(candidate_ids) >= normalized_limit:
                    break
                continue
            if validation_reason in {
                "missing_followup_dispatch_marker",
                "already_consumed",
            }:
                continue
            if queue_item_id in invalid_id_set:
                continue
            invalid_id_set.add(queue_item_id)
            invalid_items.append(
                {
                    "queue_item_id": queue_item_id,
                    "status": str(item.status),
                    "user_id": UUID(str(item.user_id)),
                    "worker_session_id": UUID(str(item.worker_session_id)),
                    "previous_metadata": _clone_queue_json_object(_queue_metadata(item)),
                    "previous_error_info": _clone_optional_queue_json_object(item.error_info),
                    "validation_reason": validation_reason,
                }
            )
        if len(candidate_ids) >= normalized_limit or len(page) < page_size:
            break
        if callable(_post_page_scan_hook):
            await _post_page_scan_hook(
                page_number=page_number,
                last_seen_id=last_seen_id,
                page_ids=tuple(page_ids),
            )
    for invalid_item in invalid_items:
        await _persist_delegation_queue_followup_dispatch_verification_hold(
            db=db,
            **invalid_item,
        )
    return candidate_ids, len(invalid_items)


async def _claim_delegation_queue_followup_dispatch(
    *,
    db: Any,
    queue_item_id: UUID,
    now: datetime,
) -> tuple[DelegationQueueItem | None, str]:
    item = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    if item is None:
        return None, "missing"
    marker, validation_reason = _validate_queue_followup_dispatch_marker(
        item,
        allow_consumed_replay=True,
    )
    if validation_reason == "already_consumed":
        return None, "already_consumed"
    if marker is None:
        if validation_reason == "missing_followup_dispatch_marker":
            return None, "noncandidate"
        await _persist_delegation_queue_followup_dispatch_verification_hold(
            db=db,
            queue_item_id=UUID(str(item.queue_item_id)),
            status=str(item.status),
            user_id=UUID(str(item.user_id)),
            worker_session_id=UUID(str(item.worker_session_id)),
            previous_metadata=dict(_queue_metadata(item)),
            previous_error_info=(
                dict(item.error_info) if isinstance(item.error_info, dict) else None
            ),
            validation_reason=validation_reason,
        )
        return None, f"validation_hold:{validation_reason}"
    if _queue_followup_dispatch_claim_is_live(marker, now=now):
        return None, "claim_live"
    try:
        attempt_count = int(marker.get("attempt_count") or 0) + 1
    except (TypeError, ValueError):
        attempt_count = 1
    claim_token = str(uuid4())
    claimed_marker = dict(marker)
    claimed_marker.update(
        {
            "state": _FOLLOWUP_DISPATCH_STATE_CLAIMED,
            "attempt_count": attempt_count,
            "claim_token": claim_token,
            "claimed_at": now.isoformat(),
            "claim_lease_expires_at": (
                now + timedelta(seconds=_FOLLOWUP_DISPATCH_CLAIM_LEASE_SECONDS)
            ).isoformat(),
        }
    )
    previous_metadata = dict(_queue_metadata(item))
    claimed_metadata = dict(previous_metadata)
    claimed_metadata[_FOLLOWUP_DISPATCH_METADATA_KEY] = claimed_marker
    claim_result = await db.execute(
        update(DelegationQueueItem)
        .where(
            DelegationQueueItem.queue_item_id == queue_item_id,
            DelegationQueueItem.status == item.status,
            DelegationQueueItem.status.in_(tuple(_FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES)),
            DelegationQueueItem.user_id == item.user_id,
            DelegationQueueItem.worker_session_id == item.worker_session_id,
            DelegationQueueItem.item_metadata == previous_metadata,
        )
        .values(item_metadata=claimed_metadata)
        .execution_options(synchronize_session=False)
    )
    if int(getattr(claim_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return None, "claim_lost"
    await db.commit()
    claimed = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    return claimed, "claimed"


async def _settle_observed_delegation_queue_followup_dispatch_claim(
    *,
    db: Any,
    item: DelegationQueueItem,
    queue_item_id: UUID,
    claim_token: str,
    dispatch: dict[str, Any] | None,
    error: BaseException | None,
    now: datetime,
    _pre_cas_observation_hook: Any | None = None,
) -> bool:
    marker, validation_reason = _validate_queue_followup_dispatch_marker(item)
    if (
        UUID(str(item.queue_item_id)) != queue_item_id
        or marker is None
        or validation_reason != "valid"
        or _coerce_text(marker.get("state")) != _FOLLOWUP_DISPATCH_STATE_CLAIMED
        or _coerce_text(marker.get("claim_token")) != claim_token
    ):
        return False
    previous_metadata = dict(_queue_metadata(item))
    settled_marker = dict(marker)
    settled_marker.pop("claim_token", None)
    settled_marker.pop("claim_lease_expires_at", None)
    if error is None:
        settled_marker.update(
            {
                "state": _FOLLOWUP_DISPATCH_STATE_CONSUMED,
                "consumed_at": now.isoformat(),
                "dispatch_outcome": dict(dispatch or {}),
            }
        )
        settled_marker.pop("last_error", None)
    else:
        settled_marker.update(
            {
                "state": _FOLLOWUP_DISPATCH_STATE_REQUIRED,
                "last_attempt_at": now.isoformat(),
                "last_error": {
                    "type": type(error).__name__,
                    "message": str(error),
                },
            }
        )
    settled_metadata = dict(previous_metadata)
    settled_metadata[_FOLLOWUP_DISPATCH_METADATA_KEY] = settled_marker
    followup_state = DelegationQueueItem.item_metadata[
        _FOLLOWUP_DISPATCH_METADATA_KEY
    ]["state"].as_string()
    followup_claim_token = DelegationQueueItem.item_metadata[
        _FOLLOWUP_DISPATCH_METADATA_KEY
    ]["claim_token"].as_string()
    if callable(_pre_cas_observation_hook):
        await _pre_cas_observation_hook()
    try:
        settle_result = await db.execute(
            update(DelegationQueueItem)
            .where(
                DelegationQueueItem.queue_item_id == queue_item_id,
                DelegationQueueItem.status == item.status,
                DelegationQueueItem.status.in_(
                    tuple(_FOLLOWUP_DISPATCH_TERMINAL_QUEUE_STATUSES)
                ),
                DelegationQueueItem.user_id == item.user_id,
                DelegationQueueItem.worker_session_id == item.worker_session_id,
                DelegationQueueItem.item_metadata == previous_metadata,
                followup_state == _FOLLOWUP_DISPATCH_STATE_CLAIMED,
                followup_claim_token == claim_token,
            )
            .values(item_metadata=settled_metadata)
            .execution_options(synchronize_session=False)
        )
    except OperationalError:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        await _reload_queue_item(db=db, queue_item_id=queue_item_id)
        return False
    if int(getattr(settle_result, "rowcount", 0) or 0) != 1:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        await _reload_queue_item(db=db, queue_item_id=queue_item_id)
        return False
    await db.commit()
    return True


async def _settle_delegation_queue_followup_dispatch_claim(
    *,
    db: Any,
    queue_item_id: UUID,
    claim_token: str,
    dispatch: dict[str, Any] | None,
    error: BaseException | None,
    now: datetime,
) -> bool:
    item = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    if item is None:
        return False
    return await _settle_observed_delegation_queue_followup_dispatch_claim(
        db=db,
        item=item,
        queue_item_id=queue_item_id,
        claim_token=claim_token,
        dispatch=dispatch,
        error=error,
        now=now,
    )


def _followup_dispatch_settlement_disposition(
    *,
    settled: bool,
    error: BaseException | None,
) -> str:
    if not settled:
        return "race_lost"
    return "retryable" if error is not None else "reconciled"


async def consume_delegation_queue_followup_dispatch(
    *,
    queue_item_id: UUID | str,
    session_factory: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Consume one durable terminal-settlement dispatch handoff by exact source id."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    try:
        target_queue_item_id = UUID(str(queue_item_id))
    except (TypeError, ValueError):
        return {
            "target_queue_item_id": _coerce_text(queue_item_id),
            "target_disposition": "invalid_id",
            "claimed": False,
            "consumed": False,
            "dispatch": None,
        }
    current_time = now or datetime.now(UTC)
    async with session_factory() as db:
        claimed_item, claim_reason = await _claim_delegation_queue_followup_dispatch(
            db=db,
            queue_item_id=target_queue_item_id,
            now=current_time,
        )
    if claimed_item is None:
        disposition = {
            "missing": "missing",
            "noncandidate": "noncandidate",
            "already_consumed": "already_reconciled",
            "claim_live": "claim_live",
            "claim_lost": "race_lost",
        }.get(claim_reason, "held")
        return {
            "target_queue_item_id": str(target_queue_item_id),
            "target_disposition": disposition,
            "claimed": False,
            "consumed": disposition == "already_reconciled",
            "dispatch": None,
        }
    marker = _queue_followup_dispatch(claimed_item)
    claim_token = _coerce_text(marker.get("claim_token"))
    if not claim_token:
        return {
            "target_queue_item_id": str(target_queue_item_id),
            "target_disposition": "held",
            "claimed": False,
            "consumed": False,
            "dispatch": None,
        }
    dispatch: dict[str, Any] | None = None
    try:
        async with session_factory() as db:
            dispatch = await dispatch_next_delegation_queue_item_if_idle(
                db=db,
                user_id=UUID(str(claimed_item.user_id)),
                worker_session_id=UUID(str(claimed_item.worker_session_id)),
                source="delegation_queue_followup_dispatch_reconciliation",
            )
    except Exception as exc:
        async with session_factory() as db:
            settled = await _settle_delegation_queue_followup_dispatch_claim(
                db=db,
                queue_item_id=target_queue_item_id,
                claim_token=claim_token,
                dispatch=None,
                error=exc,
                now=current_time,
            )
        return {
            "target_queue_item_id": str(target_queue_item_id),
            "target_disposition": _followup_dispatch_settlement_disposition(
                settled=settled,
                error=exc,
            ),
            "claimed": True,
            "consumed": False,
            "dispatch": None,
            "error": {
                "type": type(exc).__name__,
                "message": str(exc),
            },
        }
    async with session_factory() as db:
        settled = await _settle_delegation_queue_followup_dispatch_claim(
            db=db,
            queue_item_id=target_queue_item_id,
            claim_token=claim_token,
            dispatch=dispatch,
            error=None,
            now=current_time,
        )
    return {
        "target_queue_item_id": str(target_queue_item_id),
        "target_disposition": _followup_dispatch_settlement_disposition(
            settled=settled,
            error=None,
        ),
        "claimed": True,
        "consumed": settled,
        "dispatch": dispatch,
    }


async def _consume_delegation_queue_followup_dispatch_ids(
    *,
    queue_item_ids: list[UUID],
    session_factory: Any,
    now: datetime,
) -> dict[str, Any]:
    report = {
        "followup_candidate_count": len(queue_item_ids),
        "followup_consumed_count": 0,
        "followup_dispatch_count": 0,
        "followup_retryable_count": 0,
        "followup_results": [],
    }
    for queue_item_id in queue_item_ids:
        result = await consume_delegation_queue_followup_dispatch(
            queue_item_id=queue_item_id,
            session_factory=session_factory,
            now=now,
        )
        report["followup_results"].append(result)
        if result.get("consumed") and result.get("target_disposition") == "reconciled":
            report["followup_consumed_count"] += 1
        dispatch = result.get("dispatch")
        if isinstance(dispatch, dict) and dispatch.get("dispatched"):
            report["followup_dispatch_count"] += 1
        if result.get("target_disposition") == "retryable":
            report["followup_retryable_count"] += 1
    return report


async def _reconcile_delegation_queue_launch_ids(
    *,
    queue_item_ids: list[UUID],
    session_factory: Any,
    current_time: datetime,
    enqueue_execution: Any,
    dispatch_after_terminal_settlement: bool = True,
) -> dict[str, Any]:
    report = _new_delegation_queue_launch_reconciliation_report(
        candidate_count=len(queue_item_ids),
    )
    dispatch_scopes: set[tuple[UUID, UUID]] = set()
    durable_followup_dispatch_handoffs: list[dict[str, Any]] = []
    target_outcomes: dict[str, str] = {}

    def _record_target_outcome(queue_item_id: UUID, reason: str) -> None:
        target_outcomes[str(queue_item_id)] = reason
    for queue_item_id in queue_item_ids:
        try:
            async with session_factory() as db:
                result = await db.execute(
                    select(DelegationQueueItem)
                    .where(DelegationQueueItem.queue_item_id == queue_item_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                item = result.scalar_one_or_none()
                if item is None:
                    _record_target_outcome(queue_item_id, "missing")
                    continue
                if item.status not in {
                    DELEGATION_QUEUE_STATUS_LAUNCHING,
                    DELEGATION_QUEUE_STATUS_RUNNING,
                }:
                    _record_target_outcome(queue_item_id, "noncandidate")
                    continue
                child, ambiguity = await _find_queue_launch_child(db=db, item=item)
                if ambiguity is not None:
                    item.error_info = {
                        "reason": "delegation_queue_launch_reconciliation_hold",
                        "detail": ambiguity,
                    }
                    _update_queue_launch_identity_state(item, state="verification_required")
                    await db.commit()
                    report["hold_count"] += 1
                    _record_target_outcome(queue_item_id, "validation_hold")
                    continue
                if child is not None:
                    item.launched_ticket_id = child.execution_id
                    child_status = str(getattr(child, "status", "") or "").strip().lower()
                    if child_status in _TERMINAL_STATUSES:
                        existing_followup_marker = _queue_followup_dispatch(item)
                        if existing_followup_marker:
                            item.error_info = {
                                "reason": "delegation_queue_launch_reconciliation_hold",
                                "detail": "followup_dispatch_marker_on_nonterminal_queue_item",
                            }
                            _update_queue_launch_identity_state(
                                item,
                                state="verification_required",
                            )
                            await db.commit()
                            report["hold_count"] += 1
                            _record_target_outcome(queue_item_id, "validation_hold")
                            continue
                        item.status = _terminal_queue_status(child_status)
                        item.completed_at = current_time
                        # Same stop provenance as the ticket terminal hook
                        # (mark_queue_item_for_ticket_terminal); None otherwise.
                        item.error_info = _ticket_terminal_queue_error_info(
                            getattr(child, "error_info", None)
                        )
                        _update_queue_launch_identity_state(
                            item,
                            state=item.status,
                            completed_at=current_time,
                        )
                        followup_marker = _set_queue_followup_dispatch_required(
                            item,
                            now=current_time,
                        )
                        dispatch_scopes.add((UUID(str(item.user_id)), UUID(str(item.worker_session_id))))
                        report["terminal_settled_count"] += 1
                        durable_followup_dispatch_handoffs.append(dict(followup_marker))
                        _record_target_outcome(queue_item_id, "terminal_settled")
                    elif child_status == str(ExecutionStatus.PENDING):
                        if (
                            item.status == DELEGATION_QUEUE_STATUS_RUNNING
                            and _coerce_text(_queue_launch_identity(item).get("state"))
                            == _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED
                        ):
                            _record_target_outcome(queue_item_id, "queue_publish_already_verified")
                            continue
                        item.status = DELEGATION_QUEUE_STATUS_RUNNING
                        item.error_info = None
                        if item.launched_ticket_id is None:
                            _update_queue_launch_identity_state(
                                item,
                                state=DELEGATION_QUEUE_STATUS_RUNNING,
                            )
                            await db.commit()
                        claimed_item, publish_claim_reason = await _claim_queue_child_publish(
                            db=db,
                            item=item,
                            child=child,
                            now=current_time,
                        )
                        if claimed_item is None:
                            if publish_claim_reason in {
                                "queue_publish_already_verified",
                                "queue_publish_claim_live",
                                "queue_publish_claim_lost",
                            }:
                                _record_target_outcome(queue_item_id, publish_claim_reason)
                                continue
                            item.error_info = {
                                "reason": "delegation_queue_launch_reconciliation_hold",
                                "detail": publish_claim_reason,
                            }
                            _update_queue_launch_identity_state(
                                item,
                                state="verification_required",
                            )
                            await db.commit()
                            report["hold_count"] += 1
                            _record_target_outcome(queue_item_id, "validation_hold")
                            continue
                        item = claimed_item
                        try:
                            await enqueue_execution(str(child.execution_id))
                        except Exception as enqueue_exc:
                            reloaded = await _reload_queue_item(
                                db=db,
                                queue_item_id=queue_item_id,
                            )
                            if reloaded is not None:
                                item = reloaded
                                item.error_info = {
                                    "reason": "delegation_queue_launch_child_enqueue_retryable",
                                    "execution_id": str(child.execution_id),
                                    "error": str(enqueue_exc),
                                    "error_type": type(enqueue_exc).__name__,
                                }
                                _update_queue_launch_identity_state(item, state="child_enqueue_retryable")
                                await db.commit()
                            report["errors"].append(
                                {
                                    "queue_item_id": str(queue_item_id),
                                    "error": str(enqueue_exc),
                                    "error_type": type(enqueue_exc).__name__,
                                    "stage": "child_reenqueue",
                                }
                            )
                            _record_target_outcome(queue_item_id, "retryable")
                            continue
                        reloaded = await _reload_queue_item(
                            db=db,
                            queue_item_id=queue_item_id,
                        )
                        if reloaded is not None:
                            item = reloaded
                            item.status = DELEGATION_QUEUE_STATUS_RUNNING
                            item.error_info = None
                            _update_queue_launch_identity_state(
                                item,
                                state=_LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED,
                            )
                            await db.commit()
                        report["child_reenqueue_count"] += 1
                        report["relinked_count"] += 1
                        _record_target_outcome(queue_item_id, "reconciled")
                    elif child_status == str(ExecutionStatus.RUNNING):
                        item.status = DELEGATION_QUEUE_STATUS_RUNNING
                        item.error_info = None
                        _update_queue_launch_identity_state(item, state=DELEGATION_QUEUE_STATUS_RUNNING)
                        report["relinked_count"] += 1
                        _record_target_outcome(queue_item_id, "reconciled")
                    else:
                        item.error_info = {
                            "reason": "delegation_queue_launch_reconciliation_hold",
                            "detail": "launch_child_unknown_status",
                            "child_status": child_status,
                        }
                        _update_queue_launch_identity_state(item, state="verification_required")
                        report["hold_count"] += 1
                        _record_target_outcome(queue_item_id, "validation_hold")
                    await db.commit()
                    continue
                if item.launched_ticket_id is not None:
                    item.error_info = {
                        "reason": "delegation_queue_launch_reconciliation_hold",
                        "detail": "launch_ticket_fk_without_child",
                    }
                    _update_queue_launch_identity_state(item, state="verification_required")
                    await db.commit()
                    report["hold_count"] += 1
                    _record_target_outcome(queue_item_id, "validation_hold")
                    continue
                if not _queue_launch_lease_expired(item, now=current_time):
                    _record_target_outcome(queue_item_id, "launch_claim_live")
                    continue
                renewed, renew_error = await _renew_expired_queue_launch_claim(
                    db=db,
                    item=item,
                    now=current_time,
                )
                if not renewed:
                    if renew_error == "launch_retry_claim_lost":
                        _record_target_outcome(queue_item_id, renew_error)
                        continue
                    item.error_info = {
                        "reason": "delegation_queue_launch_reconciliation_hold",
                        "detail": renew_error or "launch_retry_claim_failed",
                    }
                    _update_queue_launch_identity_state(item, state="verification_required")
                    await db.commit()
                    report["hold_count"] += 1
                    _record_target_outcome(queue_item_id, "validation_hold")
                    continue
                report["retry_claimed_count"] += 1
                launch = await _launch_claimed_delegation_queue_item(
                    db=db,
                    item=item,
                    source="delegation_queue_launch_reconciliation_retry",
                )
                if launch.get("dispatched"):
                    report["dispatch_count"] += 1
                _record_target_outcome(queue_item_id, "reconciled")
        except Exception as exc:
            report["errors"].append(
                {
                    "queue_item_id": str(queue_item_id),
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                }
            )
            _record_target_outcome(queue_item_id, "retryable")

    if dispatch_after_terminal_settlement:
        for user_id, worker_session_id in sorted(
            dispatch_scopes,
            key=lambda scope: (str(scope[0]), str(scope[1])),
        ):
            source_queue_item_id = next(
                (
                    UUID(str(handoff["source_queue_item_id"]))
                    for handoff in durable_followup_dispatch_handoffs
                    if handoff.get("user_id") == str(user_id)
                    and handoff.get("worker_session_id") == str(worker_session_id)
                ),
                None,
            )
            if source_queue_item_id is None:
                continue
            consumed = await consume_delegation_queue_followup_dispatch(
                queue_item_id=source_queue_item_id,
                session_factory=session_factory,
                now=current_time,
            )
            dispatch = consumed.get("dispatch")
            if isinstance(dispatch, dict) and dispatch.get("dispatched"):
                report["dispatch_count"] += 1

    if not dispatch_after_terminal_settlement and durable_followup_dispatch_handoffs:
        report["durable_followup_dispatch_handoffs"] = durable_followup_dispatch_handoffs

    if not dispatch_after_terminal_settlement:
        report["_target_outcomes"] = target_outcomes

    return report


def _queue_launch_target_disposition(outcome: str | None) -> str:
    return {
        "launch_claim_live": "claim_live",
        "queue_publish_claim_live": "claim_live",
        "launch_retry_claim_lost": "race_lost",
        "queue_publish_claim_lost": "race_lost",
        "validation_hold": "held",
        "queue_publish_already_verified": "already_reconciled",
        "terminal_settled": "reconciled",
        "reconciled": "reconciled",
        "retryable": "retryable",
        "missing": "missing",
        "noncandidate": "noncandidate",
    }.get(outcome, "noncandidate")


async def reconcile_delegation_queue_launch(
    *,
    queue_item_id: UUID | str,
    session_factory: Any | None = None,
    now: datetime | None = None,
    enqueue_execution: Any | None = None,
) -> dict[str, Any]:
    """Reconcile one queue launch item without scanning any other queue item."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution
    try:
        target_queue_item_id = UUID(str(queue_item_id))
    except (TypeError, ValueError):
        report = _new_delegation_queue_launch_reconciliation_report(candidate_count=0)
        report["target_queue_item_id"] = _coerce_text(queue_item_id)
        report["target_disposition"] = "invalid_id"
        return report

    async with session_factory() as db:
        item = await _reload_queue_item(db=db, queue_item_id=target_queue_item_id)
        marker = _queue_followup_dispatch(item) if item is not None else {}
        validated_marker, marker_validation_reason = (
            _validate_queue_followup_dispatch_marker(item, allow_consumed_replay=True)
            if item is not None
            else (None, "missing")
        )
        marker_state = _coerce_text((validated_marker or {}).get("state"))
        launch_identity_state = _coerce_text(
            _queue_launch_identity(item).get("state") if item is not None else None
        )
        launch_already_reconciled = bool(
            item is not None
            and item.status == DELEGATION_QUEUE_STATUS_RUNNING
            and item.launched_ticket_id is not None
            and launch_identity_state == _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED
        )
        if launch_already_reconciled:
            verified_child = await db.get(
                ExecutionState,
                UUID(str(item.launched_ticket_id)),
            )
            verified_child_status = (
                str(getattr(verified_child, "status", "") or "").strip().lower()
                if verified_child is not None
                else None
            )
            if verified_child is None or verified_child_status in _TERMINAL_STATUSES:
                launch_already_reconciled = False
        if item is None or item.status not in {
            DELEGATION_QUEUE_STATUS_LAUNCHING,
            DELEGATION_QUEUE_STATUS_RUNNING,
        } or launch_already_reconciled:
            report = _new_delegation_queue_launch_reconciliation_report(candidate_count=0)
            report["target_queue_item_id"] = str(target_queue_item_id)
            if item is None:
                report["target_disposition"] = "missing"
            elif validated_marker is not None or marker_validation_reason == "already_consumed" or launch_already_reconciled:
                report["target_disposition"] = "already_reconciled"
                if marker_state in {
                    _FOLLOWUP_DISPATCH_STATE_REQUIRED,
                    _FOLLOWUP_DISPATCH_STATE_CLAIMED,
                }:
                    report["durable_followup_dispatch_handoffs"] = [dict(validated_marker or {})]
            elif marker:
                report["target_disposition"] = "held"
            else:
                report["target_disposition"] = "noncandidate"
            return report

    report = await _reconcile_delegation_queue_launch_ids(
        queue_item_ids=[target_queue_item_id],
        session_factory=session_factory,
        current_time=now or datetime.now(UTC),
        enqueue_execution=enqueue_execution,
        dispatch_after_terminal_settlement=False,
    )
    report["target_queue_item_id"] = str(target_queue_item_id)
    target_outcome = dict(report.pop("_target_outcomes", {})).get(str(target_queue_item_id))
    report["target_disposition"] = _queue_launch_target_disposition(target_outcome)
    return report


async def reconcile_delegation_queue_launches(
    *,
    session_factory: Any | None = None,
    batch_limit: int = 100,
    now: datetime | None = None,
    enqueue_execution: Any | None = None,
) -> dict[str, Any]:
    """Repair durable queue launches and consume durable settlement handoffs."""

    if session_factory is None:
        from kait_os_main.db_models.database import AsyncSessionLocal

        session_factory = AsyncSessionLocal
    if enqueue_execution is None:
        from kait_os_main.services.execution.execution_backend import enqueue_graph_execution

        enqueue_execution = enqueue_graph_execution
    normalized_limit = max(1, int(batch_limit or 1))
    current_time = now or datetime.now(UTC)
    async with session_factory() as db:
        candidate_ids = await _list_delegation_queue_launch_candidate_ids(
            db=db,
            limit=normalized_limit,
        )
        (
            followup_ids,
            followup_hold_count,
        ) = await _list_delegation_queue_followup_dispatch_candidate_ids(
            db=db,
            limit=normalized_limit,
        )
    report = await _reconcile_delegation_queue_launch_ids(
        queue_item_ids=candidate_ids,
        session_factory=session_factory,
        current_time=current_time,
        enqueue_execution=enqueue_execution,
    )
    followup_report = await _consume_delegation_queue_followup_dispatch_ids(
        queue_item_ids=followup_ids,
        session_factory=session_factory,
        now=current_time,
    )
    report["dispatch_count"] += followup_report["followup_dispatch_count"]
    report["hold_count"] += followup_hold_count
    idle_report = await _dispatch_stranded_queued_worker_sessions(
        session_factory=session_factory,
        limit=normalized_limit,
    )
    report["idle_sweep_session_count"] = idle_report["session_count"]
    report["idle_sweep_dispatch_count"] = idle_report["dispatch_count"]
    report["idle_sweep_hold_count"] = idle_report["hold_count"]
    report["dispatch_count"] += idle_report["dispatch_count"]
    report["errors"].extend(idle_report["errors"])
    return report


async def _list_stranded_queued_worker_sessions(
    *,
    db: Any,
    limit: int,
) -> list[tuple[UUID, UUID]]:
    """Worker sessions with ``queued`` follow-ups and nothing left that will dispatch them.

    The dispatch hold keeps follow-ups ``queued`` while a non-delegation turn of
    the worker runs or a HITL decision is pending, and relies on that turn's
    terminal hook (``dispatch_waiting_followups_after_session_turn``) to
    dispatch again. A turn that ends without the hook (closed by
    startup_recovery, an approval that can no longer be decided) would strand
    them. Candidates: queued items whose worker session has no active
    execution (any AI, any source) and no launching/running queue item.
    """

    occupied_item = aliased(DelegationQueueItem)
    active_turn = (
        select(ExecutionState.execution_id)
        .where(
            ExecutionState.user_id == DelegationQueueItem.user_id,
            ExecutionState.session_id == DelegationQueueItem.worker_session_id,
            ExecutionState.status.in_(tuple(_ACTIVE_STATUSES)),
        )
        .exists()
    )
    occupied = (
        select(occupied_item.queue_item_id)
        .where(
            occupied_item.user_id == DelegationQueueItem.user_id,
            occupied_item.worker_session_id == DelegationQueueItem.worker_session_id,
            occupied_item.status.in_(tuple(_QUEUE_OCCUPIED_STATUSES)),
        )
        .exists()
    )
    result = await db.execute(
        select(DelegationQueueItem.user_id, DelegationQueueItem.worker_session_id)
        .where(
            DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_QUEUED,
            ~active_turn,
            ~occupied,
        )
        .group_by(DelegationQueueItem.user_id, DelegationQueueItem.worker_session_id)
        .order_by(func.min(DelegationQueueItem.created_at).asc())
        .limit(max(1, int(limit)))
    )
    return [(UUID(str(user_id)), UUID(str(session_id))) for user_id, session_id in result.all()]


async def _dispatch_stranded_queued_worker_sessions(
    *,
    session_factory: Any,
    limit: int,
) -> dict[str, Any]:
    """Restart/periodic safety net: dispatch idle worker sessions whose queue is stranded.

    Reuses the single dispatch entrance (queue lock, explicit-stop gate, busy
    and approval-wait hold, claim), so it is idempotent: a session that is
    still busy or still waiting for an approval stays held, and one that is
    idle launches its next follow-up exactly as its terminal hook would have.
    """

    report: dict[str, Any] = {"session_count": 0, "dispatch_count": 0, "hold_count": 0, "errors": []}
    async with session_factory() as db:
        sessions = await _list_stranded_queued_worker_sessions(db=db, limit=limit)
    report["session_count"] = len(sessions)
    for user_id, worker_session_id in sessions:
        async with session_factory() as db:
            try:
                outcome = await dispatch_next_delegation_queue_item_if_idle(
                    db=db,
                    user_id=user_id,
                    worker_session_id=worker_session_id,
                    source="delegation_queue_idle_sweep",
                )
                await db.commit()
            except Exception as exc:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    try:
                        await rollback()
                    except Exception as rollback_exc:  # noqa: BLE001 - report the original error
                        logger.debug("[DelegationQueue] idle sweep rollback failed: %s", rollback_exc)
                report["errors"].append(
                    {
                        "worker_session_id": str(worker_session_id),
                        "stage": "idle_sweep_dispatch",
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    }
                )
                logger.warning(
                    "[DelegationQueue] Idle sweep dispatch failed for worker session %s: %s",
                    worker_session_id,
                    type(exc).__name__,
                )
                continue
        if isinstance(outcome, dict) and outcome.get("dispatched") is True:
            report["dispatch_count"] += 1
        else:
            report["hold_count"] += 1
    return report


def _terminal_queue_status(execution_status: Any) -> str:
    status = _coerce_text(execution_status)
    if status == str(ExecutionStatus.COMPLETED):
        return DELEGATION_QUEUE_STATUS_COMPLETED
    if status in {str(ExecutionStatus.INTERRUPTED), str(ExecutionStatus.TIMEOUT)}:
        return DELEGATION_QUEUE_STATUS_CANCELLED
    return DELEGATION_QUEUE_STATUS_FAILED


# --- Explicit stop gate -------------------------------------------------------
# An accepted stop of a delegation ticket (Owner or the delegating AI) also
# stops the follow-ups that were queued behind it in that worker session when
# the stop was requested: they are closed as ``cancelled`` with a recorded
# reason and never launched. The boundary is a queue *position* fence (never a
# timestamp comparison across DB/app clocks): the highest queued position when
# the stop was requested (recorded by the cancel owner), or, for a stop without
# a recorded fence, the highest position when this gate first sees the stop
# (persisted on the stopped row so later passes agree). A follow-up queued after
# the fence survives, e.g. an AI that cancels and deliberately re-queues. A
# backend-restart interruption or a HITL approval wait is not a stop.
EXPLICIT_STOP_QUEUE_CANCEL_REASON = "worker_session_explicitly_stopped"
# Same values as delegation/runtime.WORKER_SESSION_STOPPED_BY_OWNER_CODE and
# WORKER_SESSION_AWAITING_APPROVAL_CODE (that module is not imported at load time).
WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON = "worker_session_stopped_by_owner"
WORKER_SESSION_AWAITING_APPROVAL_QUEUE_HOLD_REASON = "worker_session_awaiting_approval"
_QUEUE_FENCE_POSITION_KEY = "queue_fence_position"
_QUEUE_FENCE_SOURCE_KEY = "queue_fence_source"
_STOP_SCAN_WINDOW = 50


def _coerce_queue_fence(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        position = int(value)
    except (TypeError, ValueError):
        return None
    return position if position >= 0 else None


async def current_delegation_queue_fence(
    db: Any,
    *,
    user_id: UUID,
    worker_session_id: UUID,
) -> int:
    """The highest follow-up position ever queued for one worker session (0 if none)."""

    result = await db.execute(
        select(func.max(DelegationQueueItem.position)).where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
        )
    )
    return int(result.scalar_one_or_none() or 0)


async def _latest_accepted_stop_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> ExecutionState | None:
    from kait_os_main.services.execution.liveness_policy import is_accepted_stop

    result = await db.execute(
        select(ExecutionState)
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == worker_session_id,
            ExecutionState.input_data["metadata"]["source"].as_string() == "agent_delegate_tool",
            ExecutionState.status == str(ExecutionStatus.INTERRUPTED),
        )
        .order_by(ExecutionState.completed_at.desc().nulls_last(), ExecutionState.created_at.desc())
        .limit(_STOP_SCAN_WINDOW)
    )
    for state in result.scalars().all():
        if is_accepted_stop(getattr(state, "error_info", None)):
            return state
    return None


def _explicit_stop_queue_error_info(
    *,
    reason: str,
    stopped_state: Any,
    fence: int | None,
) -> dict[str, Any]:
    from kait_os_main.services.execution.liveness_policy import explicit_stop_actor

    stop_error_info = getattr(stopped_state, "error_info", None)
    info: dict[str, Any] = {
        "reason": reason,
        "stopped_ticket_id": str(getattr(stopped_state, "execution_id", "") or "") or None,
    }
    actor = explicit_stop_actor(stop_error_info)
    if actor is not None:
        info["stop_actor"] = actor
    if fence is not None:
        info[_QUEUE_FENCE_POSITION_KEY] = fence
    completed_at = getattr(stopped_state, "completed_at", None)
    if hasattr(completed_at, "isoformat"):
        info["stopped_at"] = completed_at.isoformat()
    return info


async def _cancel_queued_items(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
    error_info: dict[str, Any],
    max_position: int | None,
) -> int:
    conditions = [
        DelegationQueueItem.user_id == user_id,
        DelegationQueueItem.worker_session_id == worker_session_id,
        DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_QUEUED,
    ]
    if max_position is not None:
        conditions.append(DelegationQueueItem.position <= max_position)
    result = await db.execute(
        select(DelegationQueueItem)
        .where(*conditions)
        .order_by(DelegationQueueItem.position.asc())
    )
    items = list(result.scalars().all())
    if not items:
        return 0
    now = datetime.now(UTC)
    for item in items:
        item.status = DELEGATION_QUEUE_STATUS_CANCELLED
        item.completed_at = now
        item.error_info = dict(error_info)
    await db.flush()
    return len(items)


async def _cancel_queued_items_behind_explicit_stop(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> dict[str, Any] | None:
    """Close the follow-ups queued behind the newest accepted stop (under the queue lock).

    Commits when it changed anything. Returns a receipt when items were closed.
    """

    stopped = await _latest_accepted_stop_for_worker_session(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )
    if stopped is None:
        return None
    stop_error_info = getattr(stopped, "error_info", None)
    fence = _coerce_queue_fence(
        stop_error_info.get(_QUEUE_FENCE_POSITION_KEY) if isinstance(stop_error_info, dict) else None
    )
    fence_persisted = False
    if fence is None:
        # A stop without a recorded fence (legacy row, bus-only or direct CRUD
        # stop) gets its fence the first time this gate sees it - normally the
        # stopped ticket's own terminal hook. If the worker session already ran
        # a newer turn, the stop is history: a fence taken now would void
        # follow-ups queued long after it, so it closes nothing.
        latest = await crud_execution_state.get_latest_execution_for_session(
            db,
            session_id=worker_session_id,
            user_id=user_id,
            ai_instance_id=getattr(stopped, "ai_instance_id", None),
        )
        if latest is not None and str(getattr(latest, "execution_id", "")) != str(
            getattr(stopped, "execution_id", "")
        ):
            return None
        fence = await current_delegation_queue_fence(
            db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        )
        updated_error_info = dict(stop_error_info) if isinstance(stop_error_info, dict) else {}
        updated_error_info[_QUEUE_FENCE_POSITION_KEY] = fence
        updated_error_info[_QUEUE_FENCE_SOURCE_KEY] = "delegation_queue_gate"
        stopped.error_info = updated_error_info
        flag_modified(stopped, "error_info")
        fence_persisted = True
    cancelled_count = await _cancel_queued_items(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
        error_info=_explicit_stop_queue_error_info(
            reason=EXPLICIT_STOP_QUEUE_CANCEL_REASON,
            stopped_state=stopped,
            fence=fence,
        ),
        max_position=fence,
    )
    if fence_persisted or cancelled_count:
        await db.commit()
    if not cancelled_count:
        return None
    return {
        "reason": EXPLICIT_STOP_QUEUE_CANCEL_REASON,
        "stopped_ticket_id": str(getattr(stopped, "execution_id", "") or "") or None,
        "queue_fence_position": fence,
        "cancelled_queue_item_count": cancelled_count,
    }


def _ticket_terminal_queue_error_info(execution_error_info: Any) -> dict[str, Any] | None:
    from kait_os_main.services.execution.liveness_policy import explicit_stop_actor, is_accepted_stop

    if not is_accepted_stop(execution_error_info):
        return None
    info: dict[str, Any] = {"reason": "ticket_explicitly_stopped"}
    actor = explicit_stop_actor(execution_error_info)
    if actor is not None:
        info["stop_actor"] = actor
    reason_text = execution_error_info.get("stop_reason_text") if isinstance(execution_error_info, dict) else None
    if isinstance(reason_text, str) and reason_text.strip():
        info["stop_reason_text"] = reason_text.strip()
    return info


async def mark_queue_item_for_ticket_terminal(
    *,
    db: Any,
    ticket_id: UUID,
    user_id: UUID,
    execution_status: Any,
    execution_error_info: Any = None,
) -> dict[str, Any] | None:
    result = await db.execute(
        select(DelegationQueueItem).where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.launched_ticket_id == ticket_id,
            DelegationQueueItem.status.in_((DELEGATION_QUEUE_STATUS_LAUNCHING, DELEGATION_QUEUE_STATUS_RUNNING)),
        )
    )
    item = result.scalar_one_or_none()
    if item is None:
        return None
    item.status = _terminal_queue_status(execution_status)
    item.completed_at = datetime.now(UTC)
    stop_provenance = _ticket_terminal_queue_error_info(execution_error_info)
    if stop_provenance is not None:
        item.error_info = stop_provenance
    _update_queue_launch_identity_state(
        item,
        state=item.status,
        completed_at=item.completed_at,
    )
    flag_modified(item, "item_metadata")
    await db.flush()
    item = await _commit_and_reload_queue_item(db=db, item=item)
    return _queue_item_to_dict(item)


def _queue_launch_failure_error_info(item: DelegationQueueItem, result: Any) -> dict[str, Any]:
    payload = result if isinstance(result, dict) else {}
    error_code = _coerce_text(payload.get("error_code")) or "delegate_launch_failed"
    raw_error = payload.get("error")
    message = raw_error.get("message") if isinstance(raw_error, dict) else raw_error
    message_text = _coerce_text(message) or "Delegation launch failed."
    return {
        "code": error_code,
        "message": f"Queued follow-up #{item.position} could not be launched: {message_text}",
        "reason": DELEGATION_QUEUE_LAUNCH_FAILURE_REASON,
        "retryable": False,
        "queue_position": item.position,
        "launch_error": {"code": error_code, "message": message_text},
    }


async def _best_effort_ai_identity(db: Any, ai_instance_id: UUID | None) -> tuple[str | None, str | None]:
    if ai_instance_id is None:
        return None, None
    from kait_os_main.tools.handlers.agent.delegation.runtime import resolve_caller_ai_identity

    try:
        return await resolve_caller_ai_identity(db, ai_instance_id)
    except Exception as exc:  # display metadata only; the failure ticket stays authoritative
        logger.warning(
            "[DelegationQueue] AI identity lookup for a launch-failure ticket failed: %s",
            type(exc).__name__,
        )
        return None, None


async def _build_queue_launch_failure_input_data(
    *,
    db: Any,
    item: DelegationQueueItem,
    error_info: dict[str, Any],
) -> dict[str, Any]:
    from kait_os_main.tools.handlers.agent.delegation.runtime import (
        build_delegation_metadata,
        build_input_data,
    )

    metadata = _queue_metadata(item)
    caller_text = _queue_caller_ai_id(item)
    caller_ai_id = UUID(caller_text) if caller_text else None
    worker_ai_id = UUID(str(item.worker_ai_id))
    caller_ai_name, caller_ai_category = await _best_effort_ai_identity(db, caller_ai_id)
    worker_ai_name, worker_ai_category = await _best_effort_ai_identity(db, worker_ai_id)
    delegation_metadata = build_delegation_metadata(
        caller_ai_id=caller_ai_id,
        caller_ai_name=caller_ai_name,
        caller_ai_category=caller_ai_category,
        target_ai_id=worker_ai_id,
        target_ai_name=worker_ai_name,
        target_ai_category=worker_ai_category,
        include_process_trace=False,
        requested_session_mode="explicit",
        parent_session_id=str(item.parent_session_id),
        parent_execution_id=_coerce_text(metadata.get("parent_execution_id")) or None,
        parent_tool_call_id=_coerce_text(metadata.get("parent_tool_call_id")) or None,
        parent_processor_id=_coerce_text(metadata.get("parent_processor_id")) or None,
        await_notification=_coerce_bool(metadata.get("await_notification"), default=True),
        execution_mode=_coerce_text(metadata.get("execution_mode")) or "async",
        track_in_parent_session=_coerce_bool(metadata.get("track_in_parent_session"), default=True),
        tracking_label=f"queued follow-up #{item.position}",
    )
    continued_from_ticket_id = _coerce_uuid_text(item.after_ticket_id or item.root_ticket_id)
    if continued_from_ticket_id:
        delegation_metadata["delegation"]["continuation"] = {
            "continued_from_ticket_id": continued_from_ticket_id,
        }
    delegation_metadata["delegation"]["queue_launch_failure"] = {
        "queue_position": item.position,
        "error_code": error_info.get("code"),
    }
    return build_input_data(
        target_ai_id=worker_ai_id,
        session_id=UUID(str(item.worker_session_id)),
        instruction=item.instruction,
        attachments=None,
        metadata=delegation_metadata,
    )


async def _materialize_queue_launch_failure_ticket(
    *,
    db: Any,
    item: DelegationQueueItem,
    result: Any,
) -> ExecutionState | None:
    """Close one failed queued follow-up as a durable FAILED delegation ticket.

    The ticket reuses the row's deterministic launch execution id. If
    delegate_task already created that ticket before failing (e.g. enqueue
    failure), it is reused. The ticket is what the parent sees: worker_fact wake,
    open_tickets/list_tickets obligations and fetch_result all read it.
    """

    execution_id, identity_error = _validated_queue_launch_execution_id(item)
    if identity_error is not None or execution_id is None:
        return None
    user_id = UUID(str(item.user_id))
    existing = await crud_execution_state.get_execution_state_for_user(db, execution_id, user_id)
    if existing is not None:
        if _coerce_text(getattr(existing, "status", None)) not in _TERMINAL_STATUSES:
            # A live child is owned by the execution runner, not by this path.
            return None
        state = existing
    else:
        error_info = _queue_launch_failure_error_info(item, result)
        input_data = await _build_queue_launch_failure_input_data(db=db, item=item, error_info=error_info)
        await crud_execution_state.create_execution_state(
            db=db,
            execution_id=execution_id,
            session_id=UUID(str(item.worker_session_id)),
            ai_instance_id=UUID(str(item.worker_ai_id)),
            user_id=user_id,
            input_data=input_data,
        )
        state = await crud_execution_state.update_execution_status(
            db,
            execution_id,
            ExecutionStatus.FAILED,
            error_info=error_info,
        )
        if state is None:  # pragma: no cover - created in this transaction
            return None
    item.launched_ticket_id = execution_id
    queue_error_info = dict(item.error_info) if isinstance(item.error_info, dict) else {}
    queue_error_info["failure_ticket_id"] = str(execution_id)
    item.error_info = queue_error_info
    flag_modified(item, "error_info")
    await db.flush()
    await db.commit()
    return state


async def _notify_parent_of_queue_launch_failure(
    *,
    db: Any,
    item: DelegationQueueItem,
    result: Any,
    enqueue_execution: Any | None = None,
) -> dict[str, Any]:
    """Tell the parent that a queued follow-up failed to launch.

    The failure becomes a FAILED delegation ticket, then the existing worker_fact
    publication owner delivers it exactly like any failed worker: a live parent
    is woken by the journal fact, a finished parent gets a same-session
    continuation. If publication fails, the tracked FAILED ticket still surfaces
    through open_tickets/list_tickets and the unchecked-worker guard.
    """

    try:
        failure_state = await _materialize_queue_launch_failure_ticket(db=db, item=item, result=result)
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        logger.warning(
            "[DelegationQueue] Failed to record the launch-failure ticket for queue item %s: %s",
            item.queue_item_id,
            type(exc).__name__,
        )
        return {"state": "failure_ticket_unavailable", "error_type": type(exc).__name__}
    if failure_state is None:
        return {"state": "failure_ticket_unavailable", "error_type": None}

    ticket_id = str(getattr(failure_state, "execution_id", "") or "")
    from kait_os_main.services.execution import worker_fact_publication

    try:
        receipt = await worker_fact_publication.append_parent_worker_fact_if_needed(
            db=db,
            execution_id=ticket_id,
            state=failure_state,
            enqueue_execution=enqueue_execution,
        )
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        logger.warning(
            "[DelegationQueue] worker_fact publication for launch-failure ticket %s failed: %s",
            ticket_id,
            type(exc).__name__,
        )
        return {
            "state": "publication_failed",
            "ticket_id": ticket_id,
            "error_type": type(exc).__name__,
            "fallback_surface": "unchecked_worker_obligation",
        }
    if receipt is None:
        return {
            "state": "not_published",
            "ticket_id": ticket_id,
            "fallback_surface": "unchecked_worker_obligation",
        }
    return {
        "state": "published",
        "ticket_id": ticket_id,
        "fact_state": receipt.get("fact_state"),
        "notification_state": receipt.get("notification_state"),
    }


async def _launch_claimed_delegation_queue_item(
    *,
    db: Any,
    item: DelegationQueueItem,
    source: str,
    enqueue_execution: Any | None = None,
) -> dict[str, Any]:
    from kait_os_main.tools.handlers.agent.delegation.handler import delegate_task

    queue_item_id = UUID(str(item.queue_item_id))
    delegate_kwargs = {
        "params": _queue_delegate_params(item),
        "context": _queue_parent_context(item, db=db, source=source),
    }
    if enqueue_execution is not None:
        delegate_kwargs["enqueue_execution_fn"] = enqueue_execution
    try:
        result = await delegate_task(**delegate_kwargs)
    except HITLInterrupt as exc:
        # Background launch: nobody can answer the prompt. Fail closed as an
        # ordinary launch failure instead of leaving the row LAUNCHING (which
        # would stall this worker-session queue and retry forever).
        result = {
            "success": False,
            "error": (
                "AI_NETWORK_CONFIG now requires approval for this queued follow-up, "
                "but a background queue launch cannot ask a person. Re-issue the follow-up "
                "so the approval is requested in the conversation."
            ),
            "error_code": DELEGATION_QUEUE_DISPATCH_APPROVAL_REQUIRED_CODE,
            "approval_tool_name": getattr(exc, "tool_name", None),
        }
    reloaded_item = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    if reloaded_item is not None:
        item = reloaded_item
    if not result.get("success"):
        error_code = _coerce_text(result.get("error_code"))
        if error_code == WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON:
            # A person stopped this worker session after the follow-up was
            # queued. Every queued AI follow-up of the session is void (the
            # Owner resumes the session by talking to it directly): close them
            # as cancelled with the reason, not as launch failures.
            return await _cancel_queue_after_owner_stop_refusal(db=db, item=item, result=result)
        if error_code == WORKER_SESSION_AWAITING_APPROVAL_QUEUE_HOLD_REASON:
            return await _return_claimed_item_to_queue_for_approval_wait(db=db, item=item, result=result)
        verification_required = error_code in {
            "trusted_execution_id_requires_queue_context",
            "invalid_delegation_queue_launch_identity",
            "delegate_failed",
        }
        if verification_required:
            item.error_info = {
                "reason": "delegation_queue_launch_verification_required_after_delegate_error",
                "error_code": error_code or None,
                "result": result,
            }
            _update_queue_launch_identity_state(item, state="verification_required")
            item = await _commit_and_reload_queue_item(db=db, item=item)
            return {
                "dispatched": False,
                "reason": "launch_verification_required",
                "queue_item": _queue_item_to_dict(item),
                "delegate_result": result,
            }
        item.status = DELEGATION_QUEUE_STATUS_FAILED
        item.error_info = {"reason": "delegate_task_failed", "result": result}
        item.completed_at = datetime.now(UTC)
        _update_queue_launch_identity_state(
            item,
            state=item.status,
            completed_at=item.completed_at,
        )
        await db.flush()
        item = await _commit_and_reload_queue_item(db=db, item=item)
        parent_notification = await _notify_parent_of_queue_launch_failure(
            db=db,
            item=item,
            result=result,
            enqueue_execution=enqueue_execution,
        )
        reloaded_failed_item = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
        if reloaded_failed_item is not None:
            item = reloaded_failed_item
        return {
            "dispatched": False,
            "reason": "launch_failed",
            "queue_item": _queue_item_to_dict(item),
            "delegate_result": result,
            "parent_notification": parent_notification,
        }

    expected_execution_id, identity_error = _validated_queue_launch_execution_id(item)
    if identity_error is not None or expected_execution_id is None:
        item.error_info = {
            "reason": "delegation_queue_launch_identity_invalid_after_delegate",
            "detail": identity_error or "invalid_launch_identity",
            "result": result,
        }
        _update_queue_launch_identity_state(item, state="verification_required")
        item = await _commit_and_reload_queue_item(db=db, item=item)
        return {
            "dispatched": False,
            "reason": "launch_verification_required",
            "queue_item": _queue_item_to_dict(item),
            "delegate_result": result,
        }

    if result.get("success"):
        launched_ticket_id = _coerce_uuid_text(result.get("ticket_id"))
        if launched_ticket_id != str(expected_execution_id):
            item.error_info = {
                "reason": "delegation_queue_launch_ticket_mismatch",
                "expected_execution_id": str(expected_execution_id),
                "delegate_result": result,
            }
            _update_queue_launch_identity_state(item, state="verification_required")
            item = await _commit_and_reload_queue_item(db=db, item=item)
            return {
                "dispatched": False,
                "reason": "launch_verification_required",
                "queue_item": _queue_item_to_dict(item),
                "delegate_result": result,
            }
        if (
            item.status != DELEGATION_QUEUE_STATUS_RUNNING
            or item.launched_ticket_id != expected_execution_id
        ):
            child, ambiguity = await _find_queue_launch_child(db=db, item=item)
            if ambiguity is not None or child is None:
                item.error_info = {
                    "reason": "delegation_queue_launch_response_without_durable_child",
                    "detail": ambiguity,
                    "execution_id": str(expected_execution_id),
                }
                _update_queue_launch_identity_state(item, state="verification_required")
                item = await _commit_and_reload_queue_item(db=db, item=item)
                return {
                    "dispatched": False,
                    "reason": "launch_verification_required",
                    "queue_item": _queue_item_to_dict(item),
                    "delegate_result": result,
                }
            item.launched_ticket_id = child.execution_id
            child_status = str(getattr(child, "status", "") or "").strip().lower()
            if child_status in _TERMINAL_STATUSES:
                item.status = _terminal_queue_status(child_status)
                item.completed_at = datetime.now(UTC)
            else:
                item.status = DELEGATION_QUEUE_STATUS_RUNNING
            item.error_info = None
        queue_launch_state = (
            _LAUNCH_IDENTITY_STATE_QUEUE_PUBLISH_VERIFIED
            if item.status == DELEGATION_QUEUE_STATUS_RUNNING
            else item.status
        )
        _update_queue_launch_identity_state(
            item,
            state=queue_launch_state,
            completed_at=item.completed_at if item.status in {
                DELEGATION_QUEUE_STATUS_COMPLETED,
                DELEGATION_QUEUE_STATUS_FAILED,
                DELEGATION_QUEUE_STATUS_CANCELLED,
            } else None,
        )
    await db.flush()
    item = await _commit_and_reload_queue_item(db=db, item=item)
    return {
        "dispatched": bool(result.get("success")),
        "reason": "launched" if result.get("success") else "launch_failed",
        "queue_item": _queue_item_to_dict(item),
        "delegate_result": result,
    }


async def _cancel_queue_after_owner_stop_refusal(
    *,
    db: Any,
    item: DelegationQueueItem,
    result: dict[str, Any],
) -> dict[str, Any]:
    queue_item_id = UUID(str(item.queue_item_id))
    user_id = item.user_id
    worker_session_id = item.worker_session_id
    error_info = {
        "reason": WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON,
        "launch_error": {
            "code": WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON,
            "message": _coerce_text(result.get("error")) or None,
        },
    }
    item.status = DELEGATION_QUEUE_STATUS_CANCELLED
    item.error_info = dict(error_info)
    item.completed_at = datetime.now(UTC)
    _update_queue_launch_identity_state(
        item,
        state=item.status,
        completed_at=item.completed_at,
    )
    await db.flush()
    other_cancelled = await _cancel_queued_items(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
        error_info=error_info,
        max_position=None,
    )
    await db.commit()
    reloaded = await _reload_queue_item(db=db, queue_item_id=queue_item_id)
    return {
        "dispatched": False,
        "reason": "launch_refused_worker_session_stopped_by_owner",
        "queue_item": _queue_item_to_dict(reloaded if reloaded is not None else item),
        "delegate_result": result,
        "cancelled_queue_item_count": other_cancelled + 1,
    }


# --- Dispatch hold -------------------------------------------------------------
# The launch owner (tools/handlers/agent/delegation/runtime.launch_delegation_execution)
# refuses a follow-up into a worker session that is busy or whose newest turn
# waits for a person's HITL decision, and an Owner stop voids AI follow-ups
# (find_worker_session_restart_block). The same rules are checked here before a
# claim, so the queue *waits* (items stay ``queued``) instead of closing a
# follow-up as a launch failure -- whose FAILED failure ticket would otherwise
# also bury the stop or approval wait it was refused for. The terminal of the
# turn the queue waited for (the approval's resumed turn included) dispatches
# again; see dispatch_waiting_followups_after_session_turn.
QUEUE_DISPATCH_HOLD_WORKER_SESSION_BUSY = "worker_session_busy"
_QUEUE_LAUNCH_IDENTITY_STATE_RELEASED_FOR_APPROVAL_WAIT = "released_awaiting_approval"


async def _queue_dispatch_hold(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> dict[str, Any] | None:
    """Why the next queued follow-up must not be claimed now, or None (under the queue lock)."""

    from kait_os_main.tools.handlers.agent.delegation.runtime import (
        WORKER_SESSION_STOPPED_BY_OWNER_CODE,
        find_worker_session_restart_block,
    )

    item = await _next_queued_item_for_worker_session(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )
    if item is None:
        return None
    worker_ai_id = UUID(str(item.worker_ai_id))
    active = await crud_execution_state.get_active_executions_for_session(
        db,
        session_id=worker_session_id,
        user_id=user_id,
    )
    if any(str(getattr(state, "ai_instance_id", "")) == str(worker_ai_id) for state in active):
        # A live turn of the worker that is not a delegation ticket (e.g. the
        # turn that resumes a HITL decision, or the Owner talking to it).
        return {"dispatched": False, "reason": QUEUE_DISPATCH_HOLD_WORKER_SESSION_BUSY}
    block = await find_worker_session_restart_block(
        db,
        session_id=worker_session_id,
        user_id=user_id,
        target_ai_id=worker_ai_id,
    )
    if block is None:
        return None
    if block.error_code != WORKER_SESSION_STOPPED_BY_OWNER_CODE:
        # A HITL approval wait: keep every follow-up queued.
        return {"dispatched": False, "reason": block.error_code, **block.details()}
    error_info: dict[str, Any] = {
        "reason": WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON,
        "stopped_ticket_id": block.blocking_execution_id,
    }
    if block.stop_actor is not None:
        error_info["stop_actor"] = dict(block.stop_actor)
    cancelled = await _cancel_queued_items(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
        error_info=error_info,
        max_position=None,
    )
    await db.commit()
    return {
        "dispatched": False,
        "reason": WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON,
        "cancelled_queue_item_count": cancelled,
        **block.details(),
    }


async def _return_claimed_item_to_queue_for_approval_wait(
    *,
    db: Any,
    item: DelegationQueueItem,
    result: dict[str, Any],
) -> dict[str, Any]:
    """The worker's newest turn began waiting for a HITL decision between the hold and the launch.

    The launch owner refuses before it creates a ticket, so nothing ran: the
    follow-up goes back to ``queued`` at its position instead of becoming a
    launch failure. The next claim writes a fresh launch identity.
    """

    item.status = DELEGATION_QUEUE_STATUS_QUEUED
    item.launched_at = None
    item.launched_ticket_id = None
    _update_queue_launch_identity_state(
        item,
        state=_QUEUE_LAUNCH_IDENTITY_STATE_RELEASED_FOR_APPROVAL_WAIT,
    )
    await db.flush()
    item = await _commit_and_reload_queue_item(db=db, item=item)
    return {
        "dispatched": False,
        "reason": _coerce_text(result.get("error_code")),
        "queue_item": _queue_item_to_dict(item),
        "delegate_result": result,
    }


async def _has_queued_items_for_worker_session(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> bool:
    result = await db.execute(
        select(DelegationQueueItem.queue_item_id).where(
            DelegationQueueItem.user_id == user_id,
            DelegationQueueItem.worker_session_id == worker_session_id,
            DelegationQueueItem.status == DELEGATION_QUEUE_STATUS_QUEUED,
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def dispatch_waiting_followups_after_session_turn(
    *,
    db: Any,
    state: Any,
) -> dict[str, Any] | None:
    """A turn of a worker session that is not a delegation ticket ended: dispatch its waiting queue.

    The turn that resumes a HITL decision (and an Owner turn in the worker
    session) is not a delegation ticket, so no ticket terminal hook follows it;
    follow-ups that the dispatch hold kept ``queued`` for it are dispatched
    here. Any other session costs one indexed probe.
    """

    user_id = getattr(state, "user_id", None)
    session_id = getattr(state, "session_id", None)
    if user_id is None or session_id is None:
        return None
    user_uuid = UUID(str(user_id))
    session_uuid = UUID(str(session_id))
    if not await _has_queued_items_for_worker_session(
        db=db,
        user_id=user_uuid,
        worker_session_id=session_uuid,
    ):
        return None
    return await dispatch_next_delegation_queue_item_if_idle(
        db=db,
        user_id=user_uuid,
        worker_session_id=session_uuid,
    )


def _queue_launch_failure_code(launch: dict[str, Any]) -> str:
    delegate_result = launch.get("delegate_result")
    if not isinstance(delegate_result, dict):
        return ""
    return _coerce_text(delegate_result.get("error_code"))


def _is_item_scoped_queue_launch_failure(launch: dict[str, Any]) -> bool:
    return _queue_launch_failure_code(launch) in _ITEM_SCOPED_QUEUE_LAUNCH_FAILURE_CODES


async def dispatch_next_delegation_queue_item_if_idle(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
    source: str = "delegation_queue_dispatch",
    enqueue_execution: Any | None = None,
) -> dict[str, Any] | None:
    """Launch the next queued follow-up of one idle worker session.

    A follow-up that fails to launch is closed (FAILED row + failure ticket +
    parent notification). When that failure is item-scoped (a policy,
    approval, attachment, target, or ownership verdict about that follow-up,
    see ``_ITEM_SCOPED_QUEUE_LAUNCH_FAILURE_CODES``) the next queued follow-up
    is tried, so one rejected follow-up never stalls the rest of the queue; the
    earlier failures are reported under ``advanced_past_launch_failures``. Any
    other failure (busy worker session, execution backend enqueue failure,
    server/context error, unknown code) stops the advance: later follow-ups
    stay queued and ``queue_advance_stopped`` says why.
    """

    launch_failures: list[dict[str, Any]] = []
    last_launch: dict[str, Any] | None = None
    idle_outcome: dict[str, Any] | None = None
    advance_stopped: dict[str, Any] | None = None
    explicit_stop_cancellation: dict[str, Any] | None = None
    for attempt in range(_MAX_QUEUE_DISPATCH_ADVANCES):
        await _lock_delegation_queue_worker_session(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        )
        if attempt == 0:
            # Single gate for every dispatch entrance (terminal hook, restart /
            # periodic reconcile, route=queue enqueue): follow-ups queued behind
            # an accepted stop are closed before anything can claim them.
            explicit_stop_cancellation = await _cancel_queued_items_behind_explicit_stop(
                db=db,
                user_id=user_id,
                worker_session_id=worker_session_id,
            )
            if explicit_stop_cancellation is not None:
                # The gate committed; take the transaction-scoped lock again.
                await _lock_delegation_queue_worker_session(
                    db=db,
                    user_id=user_id,
                    worker_session_id=worker_session_id,
                )
        if await _has_active_delegation_for_worker_session(db=db, user_id=user_id, worker_session_id=worker_session_id):
            idle_outcome = {"dispatched": False, "reason": "worker_session_has_active_delegation"}
            break
        if await _has_queue_dispatch_occupancy_for_worker_session(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        ):
            idle_outcome = {"dispatched": False, "reason": "worker_session_queue_dispatch_in_progress"}
            break
        hold = await _queue_dispatch_hold(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        )
        if hold is not None:
            idle_outcome = hold
            break

        item, claim_reason = await _claim_next_queued_item_for_worker_session(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
        )
        if item is None:
            idle_outcome = {"dispatched": False, "reason": claim_reason}
            break

        last_launch = await _launch_claimed_delegation_queue_item(
            db=db,
            item=item,
            source=source,
            enqueue_execution=enqueue_execution,
        )
        if not isinstance(last_launch, dict) or last_launch.get("reason") != "launch_failed":
            break
        launch_failures.append(last_launch)
        if not _is_item_scoped_queue_launch_failure(last_launch):
            # Not a verdict about this follow-up (e.g. a live non-delegation turn
            # in the worker session, or the execution backend is unavailable).
            # Every later follow-up would fail the same way right now, so keep
            # them queued instead of closing the whole queue irreversibly.
            advance_stopped = {
                "reason": "launch_failure_not_item_scoped",
                "error_code": _queue_launch_failure_code(last_launch) or None,
            }
            break
    else:
        if last_launch is not None and last_launch.get("reason") == "launch_failed":
            advance_stopped = {
                "reason": "advance_limit_reached",
                "limit": _MAX_QUEUE_DISPATCH_ADVANCES,
            }

    if last_launch is None:
        if explicit_stop_cancellation is None:
            return idle_outcome
        stopped_outcome = dict(idle_outcome or {"dispatched": False})
        if stopped_outcome.get("reason") in (None, "queue_empty"):
            stopped_outcome["reason"] = EXPLICIT_STOP_QUEUE_CANCEL_REASON
        stopped_outcome["explicit_stop_queue_cancellation"] = explicit_stop_cancellation
        return stopped_outcome
    # The primary outcome is the last launch attempt (launched, verification
    # hold, or the last failure); earlier failures ride along.
    earlier_failures = [failure for failure in launch_failures if failure is not last_launch]
    if not earlier_failures and advance_stopped is None and explicit_stop_cancellation is None:
        return last_launch
    result = dict(last_launch)
    if explicit_stop_cancellation is not None:
        result["explicit_stop_queue_cancellation"] = explicit_stop_cancellation
    if earlier_failures:
        result["advanced_past_launch_failures"] = [
            {
                "queue_item": failure.get("queue_item"),
                "parent_notification": failure.get("parent_notification"),
            }
            for failure in earlier_failures
        ]
    if advance_stopped is not None:
        result["queue_advance_stopped"] = advance_stopped
    return result


async def complete_ticket_and_dispatch_next_queue_item(
    *,
    db: Any,
    ticket_id: UUID,
    state: ExecutionState,
) -> dict[str, Any] | None:
    user_id = getattr(state, "user_id", None)
    worker_session_id = getattr(state, "session_id", None)
    if user_id is None or worker_session_id is None:
        return None
    marked = await mark_queue_item_for_ticket_terminal(
        db=db,
        ticket_id=ticket_id,
        user_id=user_id,
        execution_status=getattr(state, "status", None),
        execution_error_info=getattr(state, "error_info", None),
    )
    dispatch = await dispatch_next_delegation_queue_item_if_idle(
        db=db,
        user_id=user_id,
        worker_session_id=worker_session_id,
    )
    return {"completed_item": marked, "dispatch": dispatch}


__all__ = [
    "DELEGATION_QUEUE_STATUS_QUEUED",
    "EXPLICIT_STOP_QUEUE_CANCEL_REASON",
    "QUEUE_DISPATCH_HOLD_WORKER_SESSION_BUSY",
    "WORKER_SESSION_AWAITING_APPROVAL_QUEUE_HOLD_REASON",
    "WORKER_SESSION_STOPPED_BY_OWNER_QUEUE_CANCEL_REASON",
    "consume_delegation_queue_followup_dispatch",
    "complete_ticket_and_dispatch_next_queue_item",
    "current_delegation_queue_fence",
    "dispatch_next_delegation_queue_item_if_idle",
    "dispatch_waiting_followups_after_session_turn",
    "enqueue_delegation_queue_item",
    "list_delegation_queue_items_for_parent_session",
    "list_delegation_queue_items_for_worker_session",
    "reconcile_delegation_queue_launch",
    "reconcile_delegation_queue_launches",
    "resolve_delegation_ticket_for_queue",
]
