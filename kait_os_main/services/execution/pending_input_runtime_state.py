from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.execution.input_injection_registry import (
    PendingInputQueueFullError,
    PendingInputProjectionReservation,
    commit_execution_input_injection_projection,
    ensure_execution_input_injection_id,
)
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.services.execution.run_cache_store import (
    PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY,
    PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY,
    PENDING_INPUT_PROJECTION_VERSION_KEY,
    pending_input_projection,
    resolve_run_cache_for_response,
)
MAX_PENDING_INPUT_INJECTIONS = 32


class PendingInputHeadMismatchError(RuntimeError):
    """Raised when an acknowledgement no longer owns the durable FIFO head."""


class PendingInputIdentityConflictError(RuntimeError):
    """One stable injection identity was replayed with incompatible durable payload."""


class PendingInputProjectionDisposition(str, Enum):
    APPENDED = "appended"
    REPLAYED = "replayed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class PendingInputProjectionResult:
    pending_count: int
    revision: int
    disposition: PendingInputProjectionDisposition


def _pending_input_injection_identity(payload: dict[str, Any] | None) -> str:
    data = payload if isinstance(payload, dict) else {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    return str(
        metadata.get("injection_id")
        or metadata.get("input_injection_id")
        or data.get("injection_id")
        or ""
    ).strip()


def pending_input_injection_head_matches(
    current_head: dict[str, Any] | None,
    expected_payload: dict[str, Any] | None,
) -> bool:
    """Compare one durable FIFO head against the locally reserved admission payload."""
    normalized_current = normalize_pending_input_injection_snapshot(current_head)
    normalized_expected = normalize_pending_input_injection_snapshot(expected_payload)
    if normalized_current is None or normalized_expected is None:
        return False
    current_identity = _pending_input_injection_identity(normalized_current)
    expected_identity = _pending_input_injection_identity(normalized_expected)
    if current_identity or expected_identity:
        return bool(current_identity and current_identity == expected_identity)
    return normalized_current == normalized_expected


def normalize_pending_input_injection_snapshot(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    data = payload if isinstance(payload, dict) else {}
    user_message = data.get("user_message")
    if user_message is None:
        user_message = data.get("text", "")

    metadata = data.get("metadata")
    normalized_metadata = copy.deepcopy(metadata) if isinstance(metadata, dict) else {}

    attachments = data.get("attachments")
    attachments_present = isinstance(attachments, list)
    normalized_attachments = copy.deepcopy(attachments) if attachments_present else []
    if attachments_present:
        attachment_count = len(normalized_attachments)
    else:
        raw_attachment_count = data.get("attachment_count")
        attachment_count = (
            max(0, int(raw_attachment_count))
            if isinstance(raw_attachment_count, (int, float))
            else 0
        )

    has_payload = user_message not in (None, "", []) or attachment_count > 0 or bool(normalized_metadata)
    if not has_payload:
        return None

    normalized = {
        "user_message": copy.deepcopy(user_message),
        "text": extract_text(user_message),
        "attachments": normalized_attachments,
        "metadata": normalized_metadata,
        "attachment_count": attachment_count,
    }
    if attachment_count > 0 and not attachments_present:
        normalized["replayable"] = False
        normalized["replay_error"] = "legacy_attachment_payload_missing"
    return normalized


def read_pending_input_projection(run_cache: Any) -> tuple[list[dict[str, Any]], int]:
    """Read one authoritative FIFO snapshot; v1 never depends on an external blob."""
    if run_cache is None:
        return [], 0
    if not isinstance(run_cache, dict):
        raise ValueError("invalid pending input cache")
    projection = pending_input_projection(run_cache)
    resolved = projection if projection is not None else resolve_run_cache_for_response(run_cache, expand_external=True)
    if not isinstance(resolved, dict) or resolved.get("_run_cache_load_error"):
        raise ValueError("pending input legacy cache is unavailable")
    raw_entries = resolved.get(PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY, [])
    if not isinstance(raw_entries, list) or len(raw_entries) > MAX_PENDING_INPUT_INJECTIONS:
        raise ValueError("invalid pending input queue")
    entries = []
    for entry in raw_entries:
        normalized = normalize_pending_input_injection_snapshot(entry)
        if normalized is None:
            raise ValueError("invalid pending input queue entry")
        entries.append(normalized)
    revision = resolved.get(PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY)
    # Legacy rows predate explicit revisions; v1 types were already validated above.
    return entries, max(0, int(revision)) if isinstance(revision, (int, float)) else int(bool(entries))


def extract_execution_pending_input_injections(run_cache: Any) -> list[dict[str, Any]]:
    return read_pending_input_projection(run_cache)[0]


def extract_execution_pending_input_injection_revision(run_cache: Any) -> int:
    return read_pending_input_projection(run_cache)[1]


def build_run_cache_with_pending_input_injections(
    run_cache: Any,
    pending_input_injections: list[dict[str, Any]],
    *,
    revision: int | None = None,
) -> dict[str, Any]:
    next_revision = read_pending_input_projection(run_cache)[1] if revision is None else revision
    if type(next_revision) is not int or next_revision < 0:
        raise ValueError("invalid pending input revision")
    entries = [normalize_pending_input_injection_snapshot(entry) for entry in pending_input_injections]
    if len(entries) > MAX_PENDING_INPUT_INJECTIONS or any(entry is None for entry in entries):
        raise ValueError("invalid pending input queue")
    return {
        **(run_cache or {}),
        PENDING_INPUT_PROJECTION_VERSION_KEY: 1,
        PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY: entries,
        PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY: max(next_revision, int(bool(entries))),
    }


def _is_terminal_execution_state(status: str | None) -> bool:
    return status in (
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.INTERRUPTED,
        ExecutionStatus.TIMEOUT,
    )


async def _get_execution_state_for_update(db, execution_id: str | UUID) -> ExecutionState | None:
    execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    result = await db.execute(
        select(ExecutionState)
        .where(ExecutionState.execution_id == execution_uuid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def project_execution_pending_input_injection_state(
    execution_id: str | UUID,
    payload: dict[str, Any] | None,
    *,
    personal_steering: bool = False,
) -> PendingInputProjectionResult:
    """Idempotently project one validated actor-input command into the durable FIFO."""
    ensure_execution_input_injection_id(payload)
    normalized = normalize_pending_input_injection_snapshot(payload)
    if normalized is None:
        return PendingInputProjectionResult(
            pending_count=0,
            revision=0,
            disposition=PendingInputProjectionDisposition.SKIPPED,
        )

    identity = _pending_input_injection_identity(normalized)
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        state = await _get_execution_state_for_update(db, execution_id)
        if not state or _is_terminal_execution_state(state.status):
            return PendingInputProjectionResult(
                pending_count=0,
                revision=0,
                disposition=PendingInputProjectionDisposition.SKIPPED,
            )

        if personal_steering:
            from kait_os_main.services.execution.actor_input_transition_barrier import (
                consumed_input_injection_idempotency_key,
                has_actor_input_consumption,
                has_personal_steering_terminal_disposition,
            )
            from kait_os_main.services.execution.journal_writer import _acquire_execution_journal_sequence_lock

            await _acquire_execution_journal_sequence_lock(db, execution_id=str(execution_id))
            consumed_key = consumed_input_injection_idempotency_key(normalized)
            if await has_actor_input_consumption(db, str(execution_id), consumed_key) or (
                await has_personal_steering_terminal_disposition(db, str(execution_id), consumed_key)
            ):
                return PendingInputProjectionResult(
                    pending_count=0, revision=0, disposition=PendingInputProjectionDisposition.SKIPPED,
                )

        current_pending, current_revision = read_pending_input_projection(state.run_cache)
        if identity:
            for existing in current_pending:
                if _pending_input_injection_identity(existing) != identity:
                    continue
                if existing != normalized:
                    raise PendingInputIdentityConflictError(
                        "pending input identity already owns different durable payload: "
                        f"execution_id={execution_id} identity={identity}"
                    )
                return PendingInputProjectionResult(
                    pending_count=len(current_pending),
                    revision=current_revision,
                    disposition=PendingInputProjectionDisposition.REPLAYED,
                )

        if len(current_pending) >= MAX_PENDING_INPUT_INJECTIONS:
            raise PendingInputQueueFullError(
                f"pending input durable queue is full: execution_id={execution_id} "
                f"capacity={MAX_PENDING_INPUT_INJECTIONS}"
            )
        current_pending.append(normalized)
        next_revision = current_revision + 1
        next_run_cache = build_run_cache_with_pending_input_injections(
            state.run_cache,
            current_pending,
            revision=next_revision,
        )
        state.run_cache = next_run_cache
        state.updated_at = datetime.now(UTC)
        await db.commit()
        return PendingInputProjectionResult(
            pending_count=len(current_pending),
            revision=next_revision,
            disposition=PendingInputProjectionDisposition.APPENDED,
        )


async def reconcile_personal_steering_local_projection(
    execution_id: UUID,
    payload: dict[str, Any] | None,
    preparation: PendingInputProjectionReservation,
) -> int | None:
    """Mirror only a still-pending command, serialized with its durable ACK."""
    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution.actor_input_transition_barrier import (
        consumed_input_injection_idempotency_key,
        has_actor_input_consumption,
        has_personal_steering_terminal_disposition,
    )
    from kait_os_main.services.execution.journal_writer import _acquire_execution_journal_sequence_lock

    normalized = normalize_pending_input_injection_snapshot(payload)
    if normalized is None:
        return None
    async with AsyncSessionLocal() as db:
        state = await _get_execution_state_for_update(db, execution_id)
        if state is None or _is_terminal_execution_state(state.status):
            return None
        pending, _ = read_pending_input_projection(state.run_cache)
        if normalized not in pending:
            return None
        execution_key = str(execution_id)
        await _acquire_execution_journal_sequence_lock(db, execution_id=execution_key)
        key = consumed_input_injection_idempotency_key(normalized)
        if await has_actor_input_consumption(db, execution_key, key) or (
            await has_personal_steering_terminal_disposition(db, execution_key, key)
        ):
            return None
        commit_execution_input_injection_projection(execution_key, payload, preparation=preparation)
        return len(pending)

async def append_execution_pending_input_injection_state(
    execution_id: str | UUID,
    payload: dict[str, Any] | None,
) -> int:
    """Compatibility wrapper returning only the durable FIFO count."""
    result = await project_execution_pending_input_injection_state(execution_id, payload)
    return result.pending_count


async def consume_execution_pending_input_injection_state(
    execution_id: str | UUID,
    expected_payload: dict[str, Any] | None = None,
) -> int:
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        state = await _get_execution_state_for_update(db, execution_id)
        if not state:
            return 0

        current_pending, current_revision = read_pending_input_projection(state.run_cache)
        if not current_pending:
            if expected_payload is not None:
                raise PendingInputHeadMismatchError(
                    f"pending input durable head is missing: execution_id={execution_id}"
                )
            return 0
        if expected_payload is not None and not pending_input_injection_head_matches(
            current_pending[0],
            expected_payload,
        ):
            raise PendingInputHeadMismatchError(
                f"pending input durable head changed before acknowledgement: execution_id={execution_id}"
            )

        remaining_pending = current_pending[1:]
        next_run_cache = build_run_cache_with_pending_input_injections(
            state.run_cache,
            remaining_pending,
            revision=current_revision + 1,
        )
        state.run_cache = next_run_cache
        state.updated_at = datetime.now(UTC)
        await db.commit()
        return len(remaining_pending)


async def clear_execution_pending_input_injection_state(
    execution_id: str | UUID,
) -> bool:
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        state = await _get_execution_state_for_update(db, execution_id)
        if not state:
            return False

        current_pending, current_revision = read_pending_input_projection(state.run_cache)
        if not current_pending:
            return False

        next_run_cache = build_run_cache_with_pending_input_injections(
            state.run_cache,
            [],
            revision=current_revision + 1,
        )
        state.run_cache = next_run_cache
        state.updated_at = datetime.now(UTC)
        await db.commit()
        return True


async def load_execution_pending_input_snapshot(
    execution_id: str | UUID,
) -> dict[str, Any]:
    """Load the durable pending-input revision and replayable FIFO queue.

    The returned queue is a defensive normalized copy. Legacy rows that retained
    only ``attachment_count`` stay visible with ``replayable=False`` so runtime
    catch-up can fail closed instead of silently consuming missing attachments.
    """

    from kait_os_main.db_models.database import AsyncSessionLocal

    execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    async with AsyncSessionLocal(purpose="execution_pending_input_snapshot") as db:
        # Only run_cache carries the pending-input projection. Selecting the whole
        # ExecutionState row also transfers input_data/final_output, which for a
        # large turn is megabytes (measured 11.6MB -> 132ms vs 0.3ms for run_cache).
        result = await db.execute(
            select(ExecutionState.run_cache).where(ExecutionState.execution_id == execution_uuid)
        )
        run_cache = result.scalar_one_or_none()
    if run_cache is None:
        return {"revision": 0, "pending_input_injections": []}
    entries, revision = read_pending_input_projection(run_cache)
    return {"revision": revision, "pending_input_injections": entries}
