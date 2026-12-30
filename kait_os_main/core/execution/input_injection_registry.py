"""Runtime queue for graceful user input injection during active executions.

This registry is process-local and execution-scoped.
Cross-process delivery is handled by execution event bus messages.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Any
from uuid import uuid4

_MAX_QUEUE_SIZE_PER_EXECUTION = 32
_lock = Lock()
_pending_input_by_execution: dict[str, deque[dict[str, Any]]] = {}
_reserved_input_by_execution: dict[str, dict[str, Any]] = {}
_reserved_capacity_by_execution: dict[str, int] = {}


class PendingInputQueueFullError(RuntimeError):
    """Raised instead of silently discarding an unacknowledged pending input."""


class PendingInputIdentityConflictError(RuntimeError):
    """One stable injection identity was replayed with incompatible payload data."""


class PendingInputSettledByTerminal(RuntimeError):
    """A durable terminal disposition won before this input could be consumed."""

@dataclass(frozen=True, slots=True)
class PendingInputProjectionReservation:
    pending_count: int
    reserved: bool
    existing: bool


def ensure_execution_input_injection_id(payload: dict[str, Any] | None) -> str | None:
    """Attach one stable retry identity to a mutable pending-input payload."""
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        payload["metadata"] = metadata
    injection_id = str(
        metadata.get("injection_id")
        or metadata.get("input_injection_id")
        or payload.get("injection_id")
        or ""
    ).strip()
    if not injection_id:
        injection_id = str(uuid4())
        metadata["input_injection_id"] = injection_id
    return injection_id


def _normalize_injection_payload(
    payload: dict[str, Any] | None,
    *,
    ensure_identity: bool = True,
) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    if ensure_identity:
        ensure_execution_input_injection_id(data)
    user_message = data.get("user_message")
    if user_message is None:
        user_message = data.get("text", "")
    attachments = data.get("attachments")
    metadata = data.get("metadata")

    normalized_attachments = deepcopy(attachments) if isinstance(attachments, list) else []
    normalized_metadata = deepcopy(metadata) if isinstance(metadata, dict) else {}

    normalized: dict[str, Any] = {
        "user_message": deepcopy(user_message),
        "attachments": normalized_attachments,
        "metadata": normalized_metadata,
    }
    if isinstance(user_message, str):
        normalized["text"] = user_message
    return normalized


def _normalized_injection_identity(payload: dict[str, Any]) -> str:
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    return str(
        metadata.get("injection_id")
        or metadata.get("input_injection_id")
        or payload.get("injection_id")
        or ""
    ).strip()


def _pending_count_locked(execution_id: str) -> int:
    queue = _pending_input_by_execution.get(execution_id)
    return (
        (len(queue) if queue else 0)
        + (1 if execution_id in _reserved_input_by_execution else 0)
        + _reserved_capacity_by_execution.get(execution_id, 0)
    )


def _matching_payload_locked(
    execution_id: str,
    *,
    identity: str,
) -> dict[str, Any] | None:
    if not identity:
        return None
    reserved = _reserved_input_by_execution.get(execution_id)
    if isinstance(reserved, dict) and _normalized_injection_identity(reserved) == identity:
        return reserved
    queue = _pending_input_by_execution.get(execution_id)
    if queue:
        for item in queue:
            if _normalized_injection_identity(item) == identity:
                return item
    return None


def _release_capacity_locked(execution_id: str) -> bool:
    reserved_capacity = _reserved_capacity_by_execution.get(execution_id, 0)
    if reserved_capacity <= 0:
        return False
    if reserved_capacity == 1:
        _reserved_capacity_by_execution.pop(execution_id, None)
    else:
        _reserved_capacity_by_execution[execution_id] = reserved_capacity - 1
    return True


def prepare_execution_input_injection_projection(
    execution_id: str,
    payload: dict[str, Any] | None,
) -> PendingInputProjectionReservation:
    """Reserve local capacity unless the same stable identity is already mirrored."""
    if not execution_id:
        return PendingInputProjectionReservation(pending_count=0, reserved=False, existing=False)
    normalized = _normalize_injection_payload(payload, ensure_identity=True)
    identity = _normalized_injection_identity(normalized)
    with _lock:
        pending_count = _pending_count_locked(execution_id)
        existing = _matching_payload_locked(execution_id, identity=identity)
        if existing is not None:
            if existing != normalized:
                raise PendingInputIdentityConflictError(
                    "pending input identity already owns different local payload: "
                    f"execution_id={execution_id} identity={identity}"
                )
            return PendingInputProjectionReservation(
                pending_count=pending_count,
                reserved=False,
                existing=True,
            )
        if pending_count >= _MAX_QUEUE_SIZE_PER_EXECUTION:
            raise PendingInputQueueFullError(
                f"pending input queue is full: execution_id={execution_id} "
                f"capacity={_MAX_QUEUE_SIZE_PER_EXECUTION}"
            )
        _reserved_capacity_by_execution[execution_id] = (
            _reserved_capacity_by_execution.get(execution_id, 0) + 1
        )
        return PendingInputProjectionReservation(
            pending_count=pending_count + 1,
            reserved=True,
            existing=False,
        )


def release_execution_input_injection_projection(
    execution_id: str,
    preparation: PendingInputProjectionReservation | None,
) -> bool:
    if not execution_id or preparation is None or not preparation.reserved:
        return False
    with _lock:
        return _release_capacity_locked(execution_id)


def commit_execution_input_injection_projection(
    execution_id: str,
    payload: dict[str, Any] | None,
    *,
    preparation: PendingInputProjectionReservation,
) -> int:
    """Reconcile one validated durable payload into the process-local FIFO."""
    if not execution_id:
        return 0
    normalized = _normalize_injection_payload(payload, ensure_identity=True)
    identity = _normalized_injection_identity(normalized)
    with _lock:
        existing = _matching_payload_locked(execution_id, identity=identity)
        if existing is not None:
            if preparation.reserved:
                _release_capacity_locked(execution_id)
            if existing != normalized:
                raise PendingInputIdentityConflictError(
                    "pending input identity already owns different local payload: "
                    f"execution_id={execution_id} identity={identity}"
                )
            return _pending_count_locked(execution_id)

        if preparation.reserved:
            if not _release_capacity_locked(execution_id):
                raise RuntimeError(
                    f"pending input capacity reservation is missing: execution_id={execution_id}"
                )
        elif _pending_count_locked(execution_id) >= _MAX_QUEUE_SIZE_PER_EXECUTION:
            raise PendingInputQueueFullError(
                f"pending input queue is full: execution_id={execution_id} "
                f"capacity={_MAX_QUEUE_SIZE_PER_EXECUTION}"
            )

        queue = _pending_input_by_execution.get(execution_id)
        if queue is None:
            queue = deque(maxlen=_MAX_QUEUE_SIZE_PER_EXECUTION)
            _pending_input_by_execution[execution_id] = queue
        queue.append(normalized)
        return _pending_count_locked(execution_id)


def enqueue_execution_input_injection(
    execution_id: str,
    payload: dict[str, Any] | None,
    *,
    ensure_identity: bool = True,
) -> int:
    """Idempotently enqueue one process-local projection by stable injection identity."""
    if not execution_id:
        return 0
    normalized = _normalize_injection_payload(payload, ensure_identity=ensure_identity)
    preparation = prepare_execution_input_injection_projection(execution_id, normalized)
    try:
        return commit_execution_input_injection_projection(
            execution_id,
            normalized,
            preparation=preparation,
        )
    except BaseException:
        release_execution_input_injection_projection(execution_id, preparation)
        raise


def reserve_execution_input_injection_capacity(execution_id: str) -> int:
    """Reserve one non-consumable local queue slot before durable admission."""
    if not execution_id:
        return 0
    with _lock:
        queue = _pending_input_by_execution.get(execution_id)
        pending_count = (
            (len(queue) if queue else 0)
            + (1 if execution_id in _reserved_input_by_execution else 0)
            + _reserved_capacity_by_execution.get(execution_id, 0)
        )
        if pending_count >= _MAX_QUEUE_SIZE_PER_EXECUTION:
            raise PendingInputQueueFullError(
                f"pending input queue is full: execution_id={execution_id} "
                f"capacity={_MAX_QUEUE_SIZE_PER_EXECUTION}"
            )
        _reserved_capacity_by_execution[execution_id] = (
            _reserved_capacity_by_execution.get(execution_id, 0) + 1
        )
        return pending_count + 1


def commit_reserved_execution_input_injection_capacity(
    execution_id: str,
    payload: dict[str, Any] | None,
    *,
    ensure_identity: bool = False,
) -> int:
    """Publish a payload into a previously reserved local slot."""
    if not execution_id:
        return 0
    normalized = _normalize_injection_payload(payload, ensure_identity=ensure_identity)
    with _lock:
        reserved_capacity = _reserved_capacity_by_execution.get(execution_id, 0)
        if reserved_capacity <= 0:
            raise RuntimeError(
                f"pending input capacity reservation is missing: execution_id={execution_id}"
            )
        if reserved_capacity == 1:
            _reserved_capacity_by_execution.pop(execution_id, None)
        else:
            _reserved_capacity_by_execution[execution_id] = reserved_capacity - 1
        queue = _pending_input_by_execution.get(execution_id)
        if queue is None:
            queue = deque(maxlen=_MAX_QUEUE_SIZE_PER_EXECUTION)
            _pending_input_by_execution[execution_id] = queue
        queue.append(normalized)
        return (
            len(queue)
            + (1 if execution_id in _reserved_input_by_execution else 0)
        )


def release_execution_input_injection_capacity(execution_id: str) -> bool:
    """Release one uncommitted local capacity reservation after admission rejection."""
    if not execution_id:
        return False
    with _lock:
        return _release_capacity_locked(execution_id)


def list_execution_input_injections(execution_id: str) -> list[dict[str, Any]]:
    """Return a defensive FIFO snapshot, including the retryable head reservation."""
    if not execution_id:
        return []
    with _lock:
        reserved = _reserved_input_by_execution.get(execution_id)
        queue = _pending_input_by_execution.get(execution_id)
        items = ([reserved] if reserved is not None else []) + (list(queue) if queue else [])
        return [deepcopy(item) for item in items]


def reserve_next_execution_input_injection(execution_id: str) -> dict[str, Any] | None:
    """Lease the FIFO head without acknowledging/removing it from runtime ownership."""
    if not execution_id:
        return None
    with _lock:
        reserved = _reserved_input_by_execution.get(execution_id)
        if reserved is not None:
            return deepcopy(reserved)
        queue = _pending_input_by_execution.get(execution_id)
        if not queue:
            return None
        reserved = queue.popleft()
        _reserved_input_by_execution[execution_id] = reserved
        if not queue:
            _pending_input_by_execution.pop(execution_id, None)
        return deepcopy(reserved)


def acknowledge_reserved_execution_input_injection(
    execution_id: str,
    expected_payload: dict[str, Any] | None,
) -> bool:
    """Remove the leased head only after its durable actor-admission receipt exists."""
    if not execution_id:
        return False
    normalized_expected = _normalize_injection_payload(expected_payload, ensure_identity=False)
    with _lock:
        reserved = _reserved_input_by_execution.get(execution_id)
        if reserved is None or reserved != normalized_expected:
            return False
        _reserved_input_by_execution.pop(execution_id, None)
        return True


def restore_reserved_execution_input_injection(
    execution_id: str,
    expected_payload: dict[str, Any] | None,
) -> bool:
    """Keep a failed lease as the retryable FIFO head without copying/reordering it."""
    if not execution_id:
        return False
    normalized_expected = _normalize_injection_payload(expected_payload, ensure_identity=False)
    with _lock:
        reserved = _reserved_input_by_execution.get(execution_id)
        return reserved is not None and reserved == normalized_expected


def consume_next_execution_input_injection(execution_id: str) -> dict[str, Any] | None:
    """Consume the next pending injection (FIFO) for execution."""
    if not execution_id:
        return None
    with _lock:
        if execution_id in _reserved_input_by_execution:
            return None
        queue = _pending_input_by_execution.get(execution_id)
        if not queue:
            return None
        next_payload = queue.popleft()
        if not queue:
            _pending_input_by_execution.pop(execution_id, None)
    return deepcopy(next_payload)


def consume_latest_execution_input_injection(execution_id: str) -> dict[str, Any] | None:
    """Consume latest pending injection and clear queue for execution."""
    if not execution_id:
        return None
    with _lock:
        queue = _pending_input_by_execution.get(execution_id)
        if not queue:
            return None
        latest = queue[-1]
        _pending_input_by_execution.pop(execution_id, None)
    return deepcopy(latest)


def clear_execution_input_injections(execution_id: str) -> None:
    """Drop all pending and reserved injections for execution."""
    if not execution_id:
        return
    with _lock:
        _pending_input_by_execution.pop(execution_id, None)
        _reserved_input_by_execution.pop(execution_id, None)
        _reserved_capacity_by_execution.pop(execution_id, None)
