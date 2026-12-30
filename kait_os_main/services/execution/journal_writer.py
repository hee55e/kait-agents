from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import event, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from kait_os_main.core.common.enums import runtime_transition_reason_value
from kait_os_main.core.common.events import EventType, ensure_event_trace_payload
from kait_os_main.core.common.observability import emit_execution_trace
from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload
from kait_os_main.core.common.tool_events import OWNER_AUTHORIZATION_SNAPSHOT_DENIED
from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    is_synthetic_meta_separator_row,
    require_verified_projection_coverage,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_obs_context,
    emit_delegate_obs,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    project_execution_journal_payload_for_public,
)
from kait_os_main.core.execution.tool_background_task_contract import TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE
from kait_os_main.crud.execution import crud_execution_event_journal
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible

logger = logging.getLogger(__name__)

JOURNAL_ENVELOPE_VERSION = 1
DEFAULT_JOURNAL_SOURCE = "execution_runtime"
_PENDING_JOURNAL_SIGNAL_EVENTS_KEY = "_pending_execution_journal_signal_events"
_PENDING_JOURNAL_SIGNAL_FLUSH_TASKS: set[asyncio.Task[Any]] = set()
_MAX_UNIQUE_SEQ_RETRY_ATTEMPTS = 3
_JOURNAL_SEQ_LOCK_DOMAIN = "kait.execution_journal.seq.v1"


_SENSOR_EVENT_TYPES = frozenset({"perception_update", "metabolic_pulse"})
_SENSOR_SOURCE_PREFIX = "context_sensor:"

_IDEMPOTENT_PROJECTION_DATA_FIELDS = frozenset(
    {
        "message_id",
        "projection_admission_receipt",
        "projection_coverage_receipt",
        "projection_coverage_receipts",
        # Per-attempt identity, not decision content. A restart recheck judges
        # the same execution more than once (each time the barrier that refused
        # it is repaired), so which actor ran an attempt must not make two
        # identical judgments look like a payload conflict.
        "successor_actor",
        "successor_slot_epoch",
    }
)

_JOURNAL_ROW_MAPPED_SNAPSHOT_FIELDS = (
    "journal_id",
    "execution_id",
    "session_id",
    "ai_instance_id",
    "user_id",
    "turn_id",
    "stream_id",
    "seq",
    "event_type",
    "source",
    "payload",
    "idempotency_key",
    "created_at",
)
_JOURNAL_ROW_TRANSIENT_SNAPSHOT_FIELDS = ("projected_message_id",)
_JOURNAL_ROW_SNAPSHOT_FIELDS = (
    *_JOURNAL_ROW_MAPPED_SNAPSHOT_FIELDS,
    *_JOURNAL_ROW_TRANSIENT_SNAPSHOT_FIELDS,
)


def _snapshot_execution_journal_row(row: ExecutionEventJournal | Any) -> dict[str, Any]:
    """Capture only already-loaded values before a savepoint can expire them.

    Reading a missing mapped attribute through ``getattr`` may itself issue
    lazy I/O. The journal row has just been flushed, so its ledger fields are
    loaded; any absent value is deliberately omitted instead of crossing that
    descriptor boundary.
    """

    orm_state = sa_inspect(row, raiseerr=False)
    row_state = orm_state.dict if orm_state is not None else vars(row)
    snapshot: dict[str, Any] = {}
    for field_name in _JOURNAL_ROW_SNAPSHOT_FIELDS:
        if field_name not in row_state:
            continue
        value = row_state[field_name]
        snapshot[field_name] = clone_json_value(value) if field_name == "payload" else value
    return snapshot


def _restore_execution_journal_row_snapshot(
    row: ExecutionEventJournal | Any,
    snapshot: Mapping[str, Any],
) -> None:
    """Restore loaded journal values without ORM descriptor reads or writes."""

    orm_state = sa_inspect(row, raiseerr=False)
    row_state = orm_state.dict if orm_state is not None else vars(row)
    for field_name in _JOURNAL_ROW_SNAPSHOT_FIELDS:
        if field_name not in snapshot:
            continue
        value = snapshot[field_name]
        if field_name == "payload":
            value = clone_json_value(value)
        if orm_state is not None and field_name in orm_state.manager:
            set_committed_value(row, field_name, value)
        else:
            row_state[field_name] = value


def _normalize_required_text(value: object, *, field_name: str) -> str:
    raw_value = getattr(value, "value", value)
    normalized = str(raw_value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _normalize_optional_text(value: object | None) -> str | None:
    if value is None:
        return None
    raw_value = getattr(value, "value", value)
    normalized = str(raw_value).strip()
    return normalized or None



def _execution_owner_world_session_id(owner_state: object) -> object | None:
    direct_value = getattr(owner_state, "world_session_id", None)
    if direct_value is not None:
        return direct_value
    input_data = getattr(owner_state, "input_data", None)
    if isinstance(input_data, Mapping):
        return input_data.get("world_session_id")
    return None


def _validate_explicit_execution_owner_identity(
    owner_state: object,
    *,
    session_id: object | None,
    user_id: object | None,
    ai_instance_id: object | None,
) -> None:
    for field_name, explicit_value in (
        ("user_id", user_id),
        ("ai_instance_id", ai_instance_id),
    ):
        if explicit_value is None:
            continue
        normalized_explicit = _normalize_optional_text(explicit_value)
        normalized_owner = _normalize_optional_text(getattr(owner_state, field_name, None))
        if normalized_explicit != normalized_owner:
            raise ValueError(f"execution_event_journal {field_name} does not match ExecutionState owner")

    if session_id is None:
        return
    normalized_explicit_session = _normalize_optional_text(session_id)
    allowed_session_ids = {
        normalized
        for normalized in (
            _normalize_optional_text(getattr(owner_state, "session_id", None)),
            _normalize_optional_text(_execution_owner_world_session_id(owner_state)),
        )
        if normalized is not None
    }
    if not allowed_session_ids or normalized_explicit_session not in allowed_session_ids:
        raise ValueError("execution_event_journal session_id does not match ExecutionState owner")


def _ensure_utc_datetime(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_unique_violation(exc: Exception) -> bool:
    candidates: list[object] = [exc]
    seen: set[int] = set()
    while candidates:
        candidate = candidates.pop(0)
        if candidate is None:
            continue
        marker = id(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if sqlstate == "23505":
            return True
        nested = getattr(candidate, "orig", None)
        cause = getattr(candidate, "__cause__", None)
        context = getattr(candidate, "__context__", None)
        if nested is not None:
            candidates.append(nested)
        if cause is not None:
            candidates.append(cause)
        if context is not None:
            candidates.append(context)

    return "unique" in str(exc).lower()


def _resolve_db_dialect_name(db: Any) -> str:
    bind = getattr(db, "bind", None)
    if bind is None:
        get_bind = getattr(db, "get_bind", None)
        if callable(get_bind):
            try:
                bind = get_bind()
            except Exception:
                bind = None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    return str(dialect_name).strip().lower()


def _execution_journal_seq_lock_key(execution_id: str) -> int:
    lock_identity = f"{_JOURNAL_SEQ_LOCK_DOMAIN}:{execution_id}"
    digest = hashlib.blake2b(
        lock_identity.encode("utf-8"),
        digest_size=8,
        usedforsecurity=False,
    ).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


async def _acquire_execution_journal_sequence_lock(db: Any, *, execution_id: str) -> bool:
    """Serialize sequence reservation for one execution inside a PostgreSQL transaction.

    The lock is transaction-scoped and therefore releases automatically on
    commit/rollback. Non-PostgreSQL runtimes keep the unique-constraint retry
    path without introducing a process-global serialization owner.
    """

    if _resolve_db_dialect_name(db) not in {"postgresql", "postgres"}:
        return False
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": _execution_journal_seq_lock_key(execution_id)},
    )
    return True


async def _rollback_if_supported(db: Any, *, context: str) -> None:
    rollback = getattr(db, "rollback", None)
    if not callable(rollback):
        return
    try:
        await rollback()
    except Exception as rollback_exc:  # pragma: no cover - defensive runtime fallback
        logger.warning("[ExecutionJournalWriter] rollback failed during %s: %s", context, rollback_exc)


def _resolve_session_info(db: Any) -> dict[str, Any] | None:
    sync_session = getattr(db, "sync_session", None)
    if sync_session is not None:
        session_info = getattr(sync_session, "info", None)
        if isinstance(session_info, dict):
            return session_info
    session_info = getattr(db, "info", None)
    return session_info if isinstance(session_info, dict) else None


def _queue_execution_journal_signal_event(
    db: AsyncSession,
    *,
    row: ExecutionEventJournal | Any,
) -> None:
    # A receipt closes a detached ACK without waking a replaced parent. It is
    # durable evidence, not a live input (including during savepoint release).
    if getattr(row, "event_type", None) == TOOL_BACKGROUND_TASK_RECEIPT_EVENT_TYPE:
        return
    session_info = _resolve_session_info(db)
    if session_info is None:
        return

    execution_id = _normalize_required_text(getattr(row, "execution_id", None), field_name="execution_id")
    payload = project_execution_journal_payload_for_public(
        event_type=getattr(row, "event_type", None),
        payload=getattr(row, "payload", None),
    )
    queued = session_info.setdefault(_PENDING_JOURNAL_SIGNAL_EVENTS_KEY, [])
    journal_id = _normalize_optional_text(getattr(row, "journal_id", None))
    journal_seq = int(getattr(row, "seq", 0) or 0)
    signal_event_type = _normalize_required_text(getattr(row, "event_type", None), field_name="event_type")
    projected_message_id = _normalize_optional_text(getattr(row, "projected_message_id", None))
    transition_reason = _normalize_optional_text(payload.get("transition_reason"))
    signal_data: dict[str, Any] = {
        "execution_id": execution_id,
        "journal_id": journal_id,
        "seq": journal_seq,
        "event_type": signal_event_type,
        "source": _normalize_optional_text(getattr(row, "source", None)) or DEFAULT_JOURNAL_SOURCE,
        "projected_message_id": projected_message_id,
        "payload": payload,
    }
    if transition_reason is not None:
        signal_data["transition_reason"] = transition_reason

    queued.append(
        {
            "execution_id": execution_id,
            "event": {
                "event": EventType.EXECUTION_JOURNAL_APPEND.value,
                "data": signal_data,
            },
        }
    )
    if signal_event_type == "worker_fact":
        delegate_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        obs_context = build_delegate_obs_context(
            {
                "parent_execution_id": execution_id,
                "ticket_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                "child_execution_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                "parent_tool_call_id": delegate_data.get("tool_call_id"),
                "parent_processor_id": delegate_data.get("processor_id"),
            },
            stage="journal_signal",
        )
        emit_delegate_obs(
            logger,
            "info",
            "delegate.journal_signal.queued_after_commit",
            obs_context,
            journal_id=journal_id,
            journal_seq=journal_seq,
            signal_event_type=signal_event_type,
            projected_message_id=projected_message_id,
            outcome="queued",
        )


async def _flush_pending_execution_journal_signal_events(pending_events: list[dict[str, Any]]) -> None:
    from kait_os_main.core.runtime.service_ports import get_event_bus

    if not pending_events:
        return

    current_execution_id: str | None = None
    current_signal_data: dict[str, Any] = {}
    try:
        bus = get_event_bus()
        async with bus:
            for item in pending_events:
                execution_id = _normalize_required_text(item.get("execution_id"), field_name="execution_id")
                event_payload = item.get("event") if isinstance(item.get("event"), dict) else None
                if event_payload is None:
                    continue
                current_execution_id = execution_id
                current_signal_data = event_payload.get("data") if isinstance(event_payload.get("data"), dict) else {}
                await bus.publish(execution_id, event_payload)
                signal_data = current_signal_data
                logger.debug(
                    "[ExecutionJournalWriter] Signal sent: execution_id=%s event_type=%s seq=%s",
                    execution_id,
                    _normalize_optional_text(signal_data.get("event_type")) or "unknown",
                    int(signal_data.get("seq", 0) or 0),
                )
                if str(signal_data.get("event_type") or "").strip().lower() == "worker_fact":
                    payload = signal_data.get("payload") if isinstance(signal_data.get("payload"), dict) else {}
                    delegate_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                    obs_context = build_delegate_obs_context(
                        {
                            "parent_execution_id": execution_id,
                            "ticket_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                            "child_execution_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                            "parent_tool_call_id": delegate_data.get("tool_call_id"),
                            "parent_processor_id": delegate_data.get("processor_id"),
                        },
                        stage="journal_signal",
                    )
                    emit_delegate_obs(
                        logger,
                        "info",
                        "delegate.journal_signal.published",
                        obs_context,
                        journal_id=signal_data.get("journal_id"),
                        journal_seq=int(signal_data.get("seq", 0) or 0),
                        signal_event_type=signal_data.get("event_type"),
                        outcome="published",
                    )
    except asyncio.CancelledError:
        logger.debug("[ExecutionJournalWriter] Journal signal flush cancelled before completion")
        raise
    except GeneratorExit:
        logger.debug("[ExecutionJournalWriter] Journal signal flush stopped by GeneratorExit")
        raise
    except Exception as exc:
        if str(current_signal_data.get("event_type") or "").strip().lower() == "worker_fact":
            payload = current_signal_data.get("payload") if isinstance(current_signal_data.get("payload"), dict) else {}
            delegate_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            obs_context = build_delegate_obs_context(
                {
                    "parent_execution_id": current_execution_id,
                    "ticket_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                    "child_execution_id": delegate_data.get("worker_execution_id") or delegate_data.get("ticket_id"),
                    "parent_tool_call_id": delegate_data.get("tool_call_id"),
                    "parent_processor_id": delegate_data.get("processor_id"),
                },
                stage="journal_signal",
            )
            emit_delegate_obs(
                logger,
                "error",
                "delegate.journal_signal.publish_failed",
                obs_context,
                journal_id=current_signal_data.get("journal_id"),
                journal_seq=int(current_signal_data.get("seq", 0) or 0),
                signal_event_type=current_signal_data.get("event_type"),
                error_class=type(exc).__name__,
                outcome="error",
            )
        raise


def _consume_execution_journal_signal_flush_result(task: asyncio.Task[Any]) -> None:
    _PENDING_JOURNAL_SIGNAL_FLUSH_TASKS.discard(task)
    try:
        task.result()
    except asyncio.CancelledError:
        logger.debug("[ExecutionJournalWriter] Background journal signal flush task cancelled")
    except GeneratorExit:
        logger.debug("[ExecutionJournalWriter] Background journal signal flush task closed by GeneratorExit")
    except Exception:
        logger.exception("[ExecutionJournalWriter] Background journal signal flush failed")


def _schedule_execution_journal_signal_flush(
    loop: asyncio.AbstractEventLoop,
    pending_events: list[dict[str, Any]],
) -> asyncio.Task[Any]:
    safe_pending_events = copy.deepcopy(list(pending_events))
    task = loop.create_task(
        _flush_pending_execution_journal_signal_events(safe_pending_events),
        name="execution_journal_signal_flush",
    )
    _PENDING_JOURNAL_SIGNAL_FLUSH_TASKS.add(task)
    task.add_done_callback(_consume_execution_journal_signal_flush_result)
    return task


async def wait_for_pending_execution_journal_signal_flushes(timeout: float | None = None) -> None:
    if not _PENDING_JOURNAL_SIGNAL_FLUSH_TASKS:
        return

    pending_tasks = list(_PENDING_JOURNAL_SIGNAL_FLUSH_TASKS)
    if timeout is None:
        await asyncio.gather(*pending_tasks, return_exceptions=True)
        return

    _done, pending = await asyncio.wait(pending_tasks, timeout=timeout)
    if pending:
        emit_delegate_obs(
            logger,
            "warning",
            "delegate.journal_signal.pending_after_timeout",
            build_delegate_obs_context({"stage": "journal_signal"}),
            pending_count=len(pending),
            timeout=timeout,
            outcome="pending_after_timeout",
        )
    for _task in pending:
        logger.debug("[ExecutionJournalWriter] Journal signal flush still pending after timeout")


@event.listens_for(Session, "after_commit")
def _publish_execution_journal_signal_events_after_commit(session: Session) -> None:
    pending_events = session.info.pop(_PENDING_JOURNAL_SIGNAL_EVENTS_KEY, None)
    if not pending_events:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("[ExecutionJournalWriter] No running loop while flushing journal signal events after commit")
        return

    if loop.is_closed():
        logger.debug("[ExecutionJournalWriter] Running loop already closed; skip journal signal flush scheduling")
        return

    _schedule_execution_journal_signal_flush(loop, list(pending_events))


@event.listens_for(Session, "after_rollback")
def _clear_execution_journal_signal_events_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_JOURNAL_SIGNAL_EVENTS_KEY, None)


class ExecutionJournalWriter:
    """Phase 1 writer facade for the append-only execution ledger."""

    def __init__(self, db: AsyncSession, *, default_source: str = DEFAULT_JOURNAL_SOURCE):
        self.db = db
        self.default_source = _normalize_required_text(default_source, field_name="default_source")

    @staticmethod
    def _extract_projection_message_id(row: ExecutionEventJournal | Any) -> Any:
        payload = row.payload if isinstance(getattr(row, "payload", None), dict) else {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        admission_receipt = (
            data.get("projection_admission_receipt")
            if isinstance(data.get("projection_admission_receipt"), dict)
            else {}
        )
        if str(admission_receipt.get("status") or "").strip().lower() == "skipped":
            return None
        return data.get("message_id")

    async def _skip_foreign_session_tail_projection(
        self,
        row: ExecutionEventJournal,
    ) -> bool:
        if str(getattr(row, "event_type", "") or "").strip() != "assistant_stream_progress":
            return False

        anchor_message_id = _normalize_optional_text(
            self._extract_projection_message_id(row)
        )
        session_id = getattr(row, "session_id", None)
        if not anchor_message_id or session_id is None:
            return False
        try:
            anchor_uuid = UUID(anchor_message_id)
        except (TypeError, ValueError):
            return False

        anchor_result = await self.db.execute(
            select(ChatMessage)
            .where(
                ChatMessage.message_id == anchor_uuid,
                ChatMessage.session_id == session_id,
            )
            .limit(1)
        )
        anchor_row = anchor_result.scalar_one_or_none()
        if anchor_row is None or not isinstance(anchor_row.message_order, int):
            return False

        row_execution_id = str(row.execution_id)
        anchor_metadata = (
            anchor_row.message_metadata
            if isinstance(anchor_row.message_metadata, dict)
            else {}
        )
        anchor_execution_id = _normalize_optional_text(
            anchor_metadata.get("execution_id")
        )
        if anchor_execution_id is None:
            return False

        reason: str | None = None
        tail_row: ChatMessage | None = None
        tail_execution_id: str | None = None
        if anchor_execution_id != row_execution_id:
            reason = "foreign_projection_anchor_owner"
        else:
            tail_result = await self.db.execute(
                select(ChatMessage)
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.message_order > anchor_row.message_order,
                )
                .order_by(ChatMessage.message_order.desc())
            )
            for candidate in tail_result.scalars().all():
                if is_synthetic_meta_separator_row(candidate):
                    continue
                tail_row = candidate
                tail_metadata = (
                    candidate.message_metadata
                    if isinstance(candidate.message_metadata, dict)
                    else {}
                )
                tail_execution_id = _normalize_optional_text(
                    tail_metadata.get("execution_id")
                )
                if (
                    tail_execution_id is not None
                    and tail_execution_id != row_execution_id
                ):
                    reason = "foreign_session_tail_owner"
                break

        if reason is None:
            return False

        updated_payload = copy.deepcopy(row.payload) if isinstance(row.payload, dict) else {}
        updated_data = (
            updated_payload.get("data")
            if isinstance(updated_payload.get("data"), dict)
            else {}
        )
        updated_data["projection_admission_receipt"] = {
            "version": 1,
            "status": "skipped",
            "decision": "ledger_only",
            "reason": reason,
            "checkpoint_seq": int(row.seq),
            "anchor_message_id": anchor_message_id,
            "anchor_execution_id": anchor_execution_id,
            "tail_message_id": (
                str(tail_row.message_id) if tail_row is not None else None
            ),
            "tail_message_order": (
                tail_row.message_order if tail_row is not None else None
            ),
            "tail_sender_type": (
                str(tail_row.sender_type) if tail_row is not None else None
            ),
            "tail_execution_id": tail_execution_id,
        }
        updated_payload["data"] = updated_data
        row.payload = updated_payload
        vars(row)["projected_message_id"] = None
        flush = getattr(self.db, "flush", None)
        if callable(flush):
            await flush()
        emit_execution_trace(
            "journal.transactional_projection_skipped",
            status="warning",
            execution_id=row_execution_id,
            event_type=str(row.event_type),
            source=str(row.source),
            checkpoint_seq=int(row.seq),
            reason=reason,
            anchor_message_id=anchor_message_id,
            anchor_execution_id=anchor_execution_id,
            tail_message_id=(
                str(tail_row.message_id) if tail_row is not None else None
            ),
            tail_message_order=(
                tail_row.message_order if tail_row is not None else None
            ),
            tail_sender_type=(
                str(tail_row.sender_type) if tail_row is not None else None
            ),
            tail_execution_id=tail_execution_id,
        )
        return True

    async def _apply_transactional_projection(
        self,
        row: ExecutionEventJournal,
    ) -> ExecutionEventJournal:
        from kait_os_main.core.common.repositories import MessageRepository

        payload = copy.deepcopy(row.payload) if isinstance(row.payload, dict) else {}
        if (
            str(getattr(row, "source", "") or "").strip()
            == "recursion_input_injection_flush"
            and self._extract_projection_message_id(row) in (None, "")
        ):
            unanchored_data = (
                payload.get("data") if isinstance(payload.get("data"), dict) else {}
            )
            unanchored_metadata = (
                unanchored_data.get("metadata")
                if isinstance(unanchored_data.get("metadata"), dict)
                else {}
            )
            row_execution_id = _normalize_optional_text(row.execution_id)
            execution_values = {
                value
                for value in (
                    row_execution_id,
                    _normalize_optional_text(payload.get("execution_id")),
                    _normalize_optional_text(unanchored_metadata.get("execution_id")),
                )
                if value
            }
            turn_values = {
                value
                for value in (
                    _normalize_optional_text(row.turn_id),
                    _normalize_optional_text(payload.get("turn_id")),
                    _normalize_optional_text(unanchored_metadata.get("turn_id")),
                )
                if value
            }
            if execution_values != {row_execution_id} or len(turn_values) != 1:
                raise ValueError(
                    "anchorless recursion flush requires one exact execution/turn trace"
                )
        if await self._skip_foreign_session_tail_projection(row):
            return row

        projection_coverage_receipts: list[dict[str, Any]] = []
        input_receipt: dict[str, str] = {}
        covered = None
        if (
            row.event_type == "assistant_stream_progress"
            and getattr(row, "source", None) == "conversation_stream_interrupt_boundary"
        ):
            from .interrupt_projection import covered_interrupt_flush

            covered = await covered_interrupt_flush(self.db, row)
        if covered is not None:
            # Keep the interruption event untouched; its projection is the
            # already durable block, not a second rendering of the UI log.
            projected_message_id = UUID(covered["persisted_rows"][0]["message_id"])
            projection_coverage_receipts.append(covered)
        else:
            # Only roll back the projection savepoint, never the ledger insert.
            projected_message_id = await MessageRepository(self.db).upsert_incremental_projection(
                event_type=row.event_type,
                payload=payload,
                rollback_on_error=False,
                projection_coverage_receipts=projection_coverage_receipts,
                **({"input_projection_receipt": input_receipt} if row.event_type == "input_injection" else {}),
            )

        updated_payload = copy.deepcopy(payload)
        updated_data = updated_payload.get("data") if isinstance(updated_payload.get("data"), dict) else {}
        payload_changed = False
        if input_receipt and projected_message_id and input_receipt.get("message_id") == str(projected_message_id):
            # Projection-owned, like message_id: keep event identity and raw text intact.
            updated_data["projection_admission_receipt"] = input_receipt
            payload_changed = True
        if projection_coverage_receipts:
            for coverage_receipt in projection_coverage_receipts:
                require_verified_projection_coverage(
                    coverage_receipt,
                    require_persisted_rows=True,
                )
            updated_data["projection_coverage_receipt"] = clone_json_value(
                projection_coverage_receipts[-1]
            )
            if row.event_type == "assistant_stream_progress" and len(projection_coverage_receipts) == 1:
                # The stream-progress consumer already reconstructs a singleton packet
                # from the final receipt. Avoid duplicating a large coverage proof in
                # every synchronous checkpoint journal payload.
                updated_data.pop("projection_coverage_receipts", None)
            else:
                updated_data["projection_coverage_receipts"] = clone_json_value(
                    projection_coverage_receipts
                )
            payload_changed = True

        if projected_message_id is None:
            existing_message_id = self._extract_projection_message_id(row)
            if existing_message_id not in (None, ""):
                row.projected_message_id = existing_message_id
        else:
            row.projected_message_id = projected_message_id
            normalized_existing_message_id = _normalize_optional_text(updated_data.get("message_id"))
            normalized_projected_message_id = _normalize_required_text(
                projected_message_id,
                field_name="projected_message_id",
            )
            if normalized_existing_message_id != normalized_projected_message_id:
                updated_data["message_id"] = normalized_projected_message_id
                payload_changed = True

        if payload_changed:
            updated_payload["data"] = updated_data
            row.payload = updated_payload
            flush = getattr(self.db, "flush", None)
            if callable(flush):
                await flush()

        return row

    async def _project_row_fail_open(
        self,
        row: ExecutionEventJournal,
    ) -> ExecutionEventJournal:
        """Apply the chat-row projection without letting its failure destroy the ledger fact.

        The journal row is the restart-continuity SSOT. A projection failure
        (e.g. the canonical tail-row guard after a mid-turn compaction
        separator) must degrade to a journal-only append: roll back only the
        projection savepoint, keep the insert, and surface the failure as a
        trace instead of an exception.

        SQLAlchemy may expire every mapped attribute on ``row`` when the nested
        transaction rolls back. The fail-open path therefore restores the
        pre-projection ledger snapshot before reading, logging, signalling, or
        returning the row; otherwise an innocent attribute read can attempt
        async lazy I/O and raise ``MissingGreenlet``.
        """
        row_snapshot = _snapshot_execution_journal_row(row)
        begin_nested = getattr(self.db, "begin_nested", None)
        try:
            if callable(begin_nested):
                async with begin_nested():
                    projected_row = await self._apply_transactional_projection(row)
            else:
                projected_row = await self._apply_transactional_projection(row)
            return projected_row
        except Exception as projection_exc:
            _restore_execution_journal_row_snapshot(row, row_snapshot)
            payload_snapshot = row_snapshot.get("payload")
            payload_data = (
                payload_snapshot.get("data")
                if isinstance(payload_snapshot, dict) and isinstance(payload_snapshot.get("data"), dict)
                else {}
            )
            existing_message_id = payload_data.get("message_id")
            if existing_message_id not in (None, ""):
                vars(row)["projected_message_id"] = existing_message_id
            execution_id = row_snapshot.get("execution_id")
            event_type = row_snapshot.get("event_type")
            logger.warning(
                "[ExecutionJournalWriter] Journal projection failed; keeping ledger fact without chat-row "
                "projection (execution_id=%s event_type=%s): %s",
                execution_id,
                event_type,
                projection_exc,
            )
            emit_execution_trace(
                "journal.transactional_projection_failed",
                status="warning",
                execution_id=str(execution_id),
                event_type=str(event_type),
                error_type=type(projection_exc).__name__,
                error_message=str(projection_exc)[:500],
            )
            return row

    @staticmethod
    def _build_normalized_event_data(
        *,
        execution_id: UUID | str,
        data: Mapping[str, Any] | None = None,
        turn_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        execution_id_text = _normalize_required_text(execution_id, field_name="execution_id")
        turn_id_text = _normalize_optional_text(turn_id)
        return sanitize_multimodal_payload(
            to_json_compatible(
                ensure_event_trace_payload(
                    data,
                    default_execution_id=execution_id_text,
                    default_turn_id=turn_id_text,
                )
            ),
            preserve_semantic_text=True,
        )

    @staticmethod
    def _canonical_idempotent_event_data(data: object) -> dict[str, Any]:
        canonical = clone_json_value(data) if isinstance(data, Mapping) else {}
        for field_name in _IDEMPOTENT_PROJECTION_DATA_FIELDS:
            canonical.pop(field_name, None)
        return canonical

    @classmethod
    def _validate_existing_idempotent_row(
        cls,
        row: ExecutionEventJournal,
        *,
        expected_event_type: str,
        expected_source: str,
        expected_data: Mapping[str, Any],
    ) -> None:
        payload = getattr(row, "payload", None)
        payload_mapping = payload if isinstance(payload, Mapping) else {}
        existing_data = payload_mapping.get("data")
        identity_matches = (
            _normalize_optional_text(getattr(row, "event_type", None)) == expected_event_type
            and _normalize_optional_text(payload_mapping.get("event_type")) == expected_event_type
            and _normalize_optional_text(getattr(row, "source", None)) == expected_source
            and _normalize_optional_text(payload_mapping.get("source")) == expected_source
        )
        payload_matches = cls._canonical_idempotent_event_data(
            existing_data
        ) == cls._canonical_idempotent_event_data(expected_data)
        if identity_matches and payload_matches:
            return
        raise RuntimeError(
            "execution journal idempotency identity/payload mismatch: "
            f"event_type={expected_event_type} source={expected_source}"
        )

    @staticmethod
    def build_event_payload(
        *,
        execution_id: UUID | str,
        event_type: str,
        seq: int,
        created_at: datetime,
        source: str,
        data: Mapping[str, Any] | None = None,
        session_id: UUID | str | None = None,
        ai_instance_id: UUID | str | None = None,
        user_id: UUID | str | None = None,
        turn_id: UUID | str | None = None,
        stream_id: str | None = None,
        transition_reason: object | None = None,
    ) -> dict[str, Any]:
        execution_id_text = _normalize_required_text(execution_id, field_name="execution_id")
        turn_id_text = _normalize_optional_text(turn_id)
        normalized_data = ExecutionJournalWriter._build_normalized_event_data(
            execution_id=execution_id_text,
            data=data,
            turn_id=turn_id_text,
        )
        normalized_transition_reason = runtime_transition_reason_value(transition_reason)
        payload: dict[str, Any] = {
            "version": JOURNAL_ENVELOPE_VERSION,
            "event_type": event_type,
            "execution_id": execution_id_text,
            "session_id": _normalize_optional_text(session_id),
            "ai_instance_id": _normalize_optional_text(ai_instance_id),
            "user_id": _normalize_optional_text(user_id),
            "turn_id": turn_id_text,
            "stream_id": _normalize_optional_text(stream_id),
            "seq": int(seq),
            "source": source,
            "created_at": created_at.isoformat(),
            "data": normalized_data,
        }
        if normalized_transition_reason:
            payload["transition_reason"] = normalized_transition_reason
        return payload

    async def _get_execution_owner_state(self, execution_id: str) -> ExecutionState | None:
        """Read live owner identity so every append observes deletion and rebinding.

        Journal append already performs ledger sequence/idempotency reads and an
        INSERT on its normal path. Keeping this owner lookup live is the
        cross-process authority boundary; an in-process cache cannot prove that
        a cascaded or independently committed ExecutionState still exists.
        """
        result = await self.db.execute(
            select(ExecutionState).where(ExecutionState.execution_id == execution_id).limit(1)
        )
        return result.scalar_one_or_none()

    async def _return_existing_idempotent_row(
        self,
        row: ExecutionEventJournal,
        *,
        expected_event_type: str,
        expected_source: str,
        expected_data: Mapping[str, Any],
    ) -> ExecutionEventJournal:
        """Validate and return an idempotent row, repairing input projection only after a match."""
        self._validate_existing_idempotent_row(
            row,
            expected_event_type=expected_event_type,
            expected_source=expected_source,
            expected_data=expected_data,
        )
        existing_message_id = self._extract_projection_message_id(row)
        if existing_message_id not in (None, ""):
            row.projected_message_id = existing_message_id
        elif str(getattr(row, "event_type", "") or "").strip() == "input_injection":
            row = await self._project_row_fail_open(row)
            repaired_message_id = self._extract_projection_message_id(row)
            if repaired_message_id not in (None, ""):
                row.projected_message_id = repaired_message_id
        row._kait_created = False
        return row

    async def append_event(
        self,
        *,
        execution_id: UUID | str,
        event_type: str,
        data: Mapping[str, Any] | None = None,
        session_id: UUID | str | None = None,
        ai_instance_id: UUID | str | None = None,
        user_id: UUID | str | None = None,
        turn_id: UUID | str | None = None,
        stream_id: str | None = None,
        source: str | None = None,
        seq: int | None = None,
        idempotency_key: str | None = None,
        created_at: datetime | None = None,
        transition_reason: object | None = None,
        retry_unique_conflicts: bool = True,
        acquire_sequence_lock: bool = True,
    ) -> ExecutionEventJournal:
        normalized_execution_id = _normalize_required_text(execution_id, field_name="execution_id")
        normalized_event_type = _normalize_required_text(event_type, field_name="event_type")
        normalized_source = _normalize_required_text(source or self.default_source, field_name="source")
        normalized_turn_id = _normalize_optional_text(turn_id)
        normalized_stream_id = _normalize_optional_text(stream_id)
        normalized_transition_reason = runtime_transition_reason_value(transition_reason)
        normalized_idempotency = _normalize_optional_text(idempotency_key)
        normalized_created_at = _ensure_utc_datetime(created_at)

        expected_idempotent_data = self._build_normalized_event_data(
            execution_id=normalized_execution_id,
            data=data,
            turn_id=normalized_turn_id,
        )

        owner_state = await self._get_execution_owner_state(normalized_execution_id)
        if owner_state is None:
            raise ValueError(
                f"execution_event_journal append requires existing ExecutionState: {normalized_execution_id}"
            )

        _validate_explicit_execution_owner_identity(
            owner_state,
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

        effective_session_id = (
            session_id if session_id is not None else getattr(owner_state, "session_id", None)
        )
        effective_ai_instance_id = (
            ai_instance_id
            if ai_instance_id is not None
            else getattr(owner_state, "ai_instance_id", None)
        )
        effective_user_id = (
            user_id if user_id is not None else getattr(owner_state, "user_id", None)
        )

        if acquire_sequence_lock:
            await _acquire_execution_journal_sequence_lock(
                self.db,
                execution_id=normalized_execution_id,
            )

        if normalized_idempotency:
            existing = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                self.db,
                execution_id=normalized_execution_id,
                idempotency_key=normalized_idempotency,
            )
            if existing is not None:
                existing_row = await self._return_existing_idempotent_row(
                    existing,
                    expected_event_type=normalized_event_type,
                    expected_source=normalized_source,
                    expected_data=expected_idempotent_data,
                )
                return existing_row

        if (
            normalized_event_type == "input_injection"
            and normalized_source == "execution_runner_input_injection_consumed"
            and normalized_idempotency is not None
            and normalized_idempotency.startswith("input_injection:")
        ):
            from kait_os_main.core.execution.input_injection_registry import PendingInputSettledByTerminal
            from kait_os_main.services.execution.actor_input_transition_barrier import (
                has_personal_steering_terminal_disposition,
            )

            if await has_personal_steering_terminal_disposition(
                self.db, normalized_execution_id, normalized_idempotency,
            ):
                raise PendingInputSettledByTerminal()

        resolved_seq = int(seq) if seq is not None else await crud_execution_event_journal.get_next_execution_event_seq(
            self.db,
            execution_id=normalized_execution_id,
        )
        if resolved_seq < 1:
            raise ValueError("seq must be >= 1")

        payload = self.build_event_payload(
            execution_id=normalized_execution_id,
            event_type=normalized_event_type,
            seq=resolved_seq,
            created_at=normalized_created_at,
            source=normalized_source,
            data=data,
            session_id=effective_session_id,
            ai_instance_id=effective_ai_instance_id,
            user_id=effective_user_id,
            turn_id=normalized_turn_id,
            stream_id=normalized_stream_id,
            transition_reason=normalized_transition_reason,
        )

        try:
            row = await crud_execution_event_journal.append_execution_event(
                self.db,
                execution_id=normalized_execution_id,
                session_id=effective_session_id,
                ai_instance_id=effective_ai_instance_id,
                user_id=effective_user_id,
                turn_id=normalized_turn_id,
                stream_id=normalized_stream_id,
                seq=resolved_seq,
                event_type=normalized_event_type,
                source=normalized_source,
                payload=payload,
                idempotency_key=normalized_idempotency,
                created_at=normalized_created_at,
            )
            projected_row = await self._project_row_fail_open(row)
            projected_row._kait_created = True
            _queue_execution_journal_signal_event(self.db, row=projected_row)
            return projected_row
        except IntegrityError as exc:
            if not _is_unique_violation(exc):
                raise

            # A batch owns the whole transaction and must retry the whole set;
            # rolling back only the current row here would silently discard
            # earlier rows from that same batch.
            if not retry_unique_conflicts:
                raise

            await _rollback_if_supported(
                self.db,
                context=f"execution_id={normalized_execution_id} unique_violation_retry",
            )
            if acquire_sequence_lock:
                await _acquire_execution_journal_sequence_lock(
                    self.db,
                    execution_id=normalized_execution_id,
                )

            if normalized_idempotency:
                existing = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                    self.db,
                    execution_id=normalized_execution_id,
                    idempotency_key=normalized_idempotency,
                )
                if existing is not None:
                    existing_row = await self._return_existing_idempotent_row(
                        existing,
                        expected_event_type=normalized_event_type,
                        expected_source=normalized_source,
                        expected_data=expected_idempotent_data,
                    )
                    return existing_row
            if seq is not None:
                raise

            last_conflicting_seq = resolved_seq
            last_unique_error: IntegrityError = exc
            for retry_attempt in range(1, _MAX_UNIQUE_SEQ_RETRY_ATTEMPTS + 1):
                retried_seq = await crud_execution_event_journal.get_next_execution_event_seq(
                    self.db,
                    execution_id=normalized_execution_id,
                )
                if retried_seq == last_conflicting_seq:
                    break
                retry_payload = self.build_event_payload(
                    execution_id=normalized_execution_id,
                    event_type=normalized_event_type,
                    seq=retried_seq,
                    created_at=normalized_created_at,
                    source=normalized_source,
                    data=data,
                    session_id=effective_session_id,
                    ai_instance_id=effective_ai_instance_id,
                    user_id=effective_user_id,
                    turn_id=normalized_turn_id,
                    stream_id=normalized_stream_id,
                    transition_reason=normalized_transition_reason,
                )
                logger.debug(
                    "[ExecutionJournalWriter] Retrying append for execution=%s with seq=%s after unique conflict (attempt=%s)",
                    normalized_execution_id,
                    retried_seq,
                    retry_attempt,
                )
                try:
                    row = await crud_execution_event_journal.append_execution_event(
                        self.db,
                        execution_id=normalized_execution_id,
                        session_id=effective_session_id,
                        ai_instance_id=effective_ai_instance_id,
                        user_id=effective_user_id,
                        turn_id=normalized_turn_id,
                        stream_id=normalized_stream_id,
                        seq=retried_seq,
                        event_type=normalized_event_type,
                        source=normalized_source,
                        payload=retry_payload,
                        idempotency_key=normalized_idempotency,
                        created_at=normalized_created_at,
                    )
                    projected_row = await self._project_row_fail_open(row)
                    projected_row._kait_created = True
                    _queue_execution_journal_signal_event(self.db, row=projected_row)
                    return projected_row
                except IntegrityError as retry_exc:
                    if not _is_unique_violation(retry_exc):
                        raise
                    last_unique_error = retry_exc
                    await _rollback_if_supported(
                        self.db,
                        context=(
                            f"execution_id={normalized_execution_id} "
                            f"unique_violation_retry_attempt={retry_attempt}"
                        ),
                    )
                    if acquire_sequence_lock:
                        await _acquire_execution_journal_sequence_lock(
                            self.db,
                            execution_id=normalized_execution_id,
                        )
                    if normalized_idempotency:
                        existing = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                            self.db,
                            execution_id=normalized_execution_id,
                            idempotency_key=normalized_idempotency,
                        )
                        if existing is not None:
                            existing_row = await self._return_existing_idempotent_row(
                                existing,
                                expected_event_type=normalized_event_type,
                                expected_source=normalized_source,
                                expected_data=expected_idempotent_data,
                            )
                            return existing_row
                    last_conflicting_seq = retried_seq

            raise last_unique_error from None

    async def list_events(
        self,
        *,
        execution_id: UUID | str,
        after_seq: int | None = None,
        limit: int = 1000,
    ) -> list[ExecutionEventJournal]:
        normalized_execution_id = _normalize_required_text(execution_id, field_name="execution_id")
        return await crud_execution_event_journal.list_execution_events(
            self.db,
            execution_id=normalized_execution_id,
            after_seq=after_seq,
            limit=limit,
        )


__all__ = [
    "ExecutionJournalWriter",
    "JOURNAL_ENVELOPE_VERSION",
    "DEFAULT_JOURNAL_SOURCE",
    "append_execution_event",
    "append_execution_event_isolated",
    "append_execution_events_isolated",
    "wait_for_pending_execution_journal_signal_flushes",
]


async def append_execution_event(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    event_type: str,
    data: Mapping[str, Any] | None = None,
    session_id: UUID | str | None = None,
    ai_instance_id: UUID | str | None = None,
    user_id: UUID | str | None = None,
    turn_id: UUID | str | None = None,
    stream_id: str | None = None,
    source: str | None = None,
    seq: int | None = None,
    idempotency_key: str | None = None,
    created_at: datetime | None = None,
    transition_reason: object | None = None,
) -> ExecutionEventJournal:
    writer = ExecutionJournalWriter(
        db,
        default_source=_normalize_required_text(source or DEFAULT_JOURNAL_SOURCE, field_name="source"),
    )
    return await writer.append_event(
        execution_id=execution_id,
        event_type=event_type,
        data=data,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        user_id=user_id,
        turn_id=turn_id,
        stream_id=stream_id,
        source=source,
        seq=seq,
        idempotency_key=idempotency_key,
        created_at=created_at,
        transition_reason=transition_reason,
    )


async def append_execution_event_isolated(
    *,
    execution_id: UUID | str,
    event_type: str,
    data: Mapping[str, Any] | None = None,
    session_id: UUID | str | None = None,
    ai_instance_id: UUID | str | None = None,
    user_id: UUID | str | None = None,
    turn_id: UUID | str | None = None,
    stream_id: str | None = None,
    source: str | None = None,
    seq: int | None = None,
    idempotency_key: str | None = None,
    created_at: datetime | None = None,
    transition_reason: object | None = None,
) -> ExecutionEventJournal | None:
    from kait_os_main.db_models.database import (
        AsyncSessionLocal,
        _safe_session_close,
        _safe_session_rollback,
    )

    async def _run_isolated_append() -> ExecutionEventJournal | None:
        db = AsyncSessionLocal()
        try:
            if sensor_running_gate_required:
                normalized_execution_id = _normalize_required_text(
                    execution_id,
                    field_name="execution_id",
                )
                # Match terminal mutation lock order: ExecutionState row first,
                # then the execution-local journal sequence lock. If terminal
                # commit wins, this observes non-RUNNING and drops the sensor;
                # if the sensor wins, its append commits before terminality.
                owner_result = await db.execute(
                    select(ExecutionState)
                    .where(ExecutionState.execution_id == normalized_execution_id)
                    .with_for_update()
                    .limit(1)
                    .execution_options(populate_existing=True)
                )
                owner_state = owner_result.scalar_one_or_none()
                if owner_state is None or owner_state.status != ExecutionStatus.RUNNING:
                    return None
                await _acquire_execution_journal_sequence_lock(
                    db,
                    execution_id=normalized_execution_id,
                )

            writer = ExecutionJournalWriter(
                db,
                default_source=normalized_source,
            )
            row = await writer.append_event(
                execution_id=execution_id,
                event_type=normalized_event_type,
                data=data,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                turn_id=turn_id,
                stream_id=stream_id,
                source=normalized_source,
                seq=seq,
                idempotency_key=idempotency_key,
                created_at=created_at,
                transition_reason=transition_reason,
                acquire_sequence_lock=not sensor_running_gate_required,
            )
            await db.commit()
            return row
        except BaseException:
            await _safe_session_rollback(db, context="append_execution_event_isolated")
            raise
        finally:
            await _safe_session_close(db, context="append_execution_event_isolated")

    normalized_event_type = _normalize_required_text(event_type, field_name="event_type")
    normalized_source = _normalize_required_text(
        source or DEFAULT_JOURNAL_SOURCE,
        field_name="source",
    )
    sensor_running_gate_required = (
        normalized_event_type in _SENSOR_EVENT_TYPES
        and normalized_source.startswith(_SENSOR_SOURCE_PREFIX)
    )

    task = asyncio.create_task(
        _run_isolated_append(),
        name="append_execution_event_isolated",
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except Exception:
            raise
        raise


def _is_journal_connection_loss(error: Exception) -> bool:
    if isinstance(error, ConnectionError):
        return True
    driver_error = error.orig if isinstance(error, DBAPIError) else error
    sqlstate = getattr(driver_error, "sqlstate", None) or getattr(driver_error, "pgcode", None)
    return (
        isinstance(error, DBAPIError) and error.connection_invalidated
    ) or sqlstate in {"08000", "08001", "08003", "08006", "08007"}


async def append_execution_events_isolated(
    *,
    events: Sequence[Mapping[str, Any]],
) -> list[ExecutionEventJournal]:
    """Append an ordered journal batch in one short isolated transaction.

    Every item uses the same keyword contract as ``append_execution_event``.
    Sequence numbers are reserved in-order per execution. PostgreSQL writers
    acquire transaction-scoped execution locks in sorted order before reading
    any sequence, so same-execution batches serialize without blocking unrelated
    executions. A residual unique conflict retries the whole transaction so no
    earlier item can be lost by a row-local rollback.
    """
    from kait_os_main.db_models.database import (
        AsyncSessionLocal,
        _safe_session_close,
        _safe_session_rollback,
    )

    event_specs = [dict(item) for item in events]
    if not event_specs:
        return []

    denial_batch = any(
        spec.get("event_type") == "tool_error"
        and spec.get("source") == "recursion_tool_barrier"
        and isinstance(spec.get("data"), Mapping)
        and spec["data"].get("server_pre_dispatch_denial") is True
        and spec["data"].get("error_code") == OWNER_AUTHORIZATION_SNAPSHOT_DENIED
        and spec["data"].get("tool_call_id")
        for spec in event_specs
    ) and all(
        spec.get(field)
        for spec in event_specs
        for field in ("execution_id", "session_id", "ai_instance_id", "user_id", "idempotency_key")
    ) and len({str(spec["execution_id"]) for spec in event_specs}) == 1
    commit_started = False
    rollback_completed = False

    async def _run_attempt(*, fence_retry: bool = False) -> list[ExecutionEventJournal]:
        nonlocal commit_started, rollback_completed
        commit_started = False
        rollback_completed = False
        try:
            db = AsyncSessionLocal(purpose="execution.journal_batch")
        except TypeError as exc:
            if "purpose" not in str(exc):
                raise
            db = AsyncSessionLocal()
        try:
            writer = ExecutionJournalWriter(db)
            execution_ids = sorted(
                {
                    _normalize_required_text(item.get("execution_id"), field_name="execution_id")
                    for item in event_specs
                }
            )
            if fence_retry:
                from kait_os_main.services.execution.process_identity import get_bound_execution_process_identity

                identity = get_bound_execution_process_identity()
                # Startup claims the execution before taking the journal lock.
                # Use the same order, never append from a retired generation.
                if identity is None or len(execution_ids) != 1:
                    raise RuntimeError("authorization denial journal retry requires its live runner")
                live = await db.scalar(
                    select(ExecutionState.execution_id).where(
                        ExecutionState.execution_id == execution_ids[0],
                        ExecutionState.status == ExecutionStatus.RUNNING,
                        ExecutionState.lease_owner == identity.lease_owner,
                        ExecutionState.process_generation == identity.process_generation,
                        ExecutionState.lease_expires_at > datetime.now(UTC),
                    ).with_for_update()
                )
                if live is None:
                    raise RuntimeError("authorization denial journal retry lost its runner lease")
            for locked_execution_id in execution_ids:
                await _acquire_execution_journal_sequence_lock(
                    db,
                    execution_id=locked_execution_id,
                )
            next_seq_by_execution: dict[str, int] = {}
            rows: list[ExecutionEventJournal] = []
            for raw_spec in event_specs:
                spec = dict(raw_spec)
                execution_id = _normalize_required_text(
                    spec.get("execution_id"),
                    field_name="execution_id",
                )
                if spec.get("seq") is None:
                    next_seq = next_seq_by_execution.get(execution_id)
                    if next_seq is None:
                        next_seq = await crud_execution_event_journal.get_next_execution_event_seq(
                            db,
                            execution_id=execution_id,
                        )
                    spec["seq"] = next_seq
                    next_seq_by_execution[execution_id] = next_seq
                row = await writer.append_event(
                    **spec,
                    retry_unique_conflicts=False,
                    acquire_sequence_lock=False,
                )
                # Idempotent replay returns the original row without inserting
                # the proposed sequence. Only the actual durable row may advance
                # our reservation; otherwise replay + new siblings leaves a hole.
                if execution_id in next_seq_by_execution:
                    next_seq_by_execution[execution_id] = max(
                        next_seq_by_execution[execution_id], int(row.seq) + 1
                    )
                rows.append(row)
            commit_started = True
            await db.commit()
            return rows
        except BaseException:
            await _safe_session_rollback(db, context="append_execution_events_isolated")
            rollback_completed = True
            raise
        finally:
            await _safe_session_close(db, context="append_execution_events_isolated")

    async def _read_back_denial_batch() -> list[ExecutionEventJournal]:
        # A lost COMMIT acknowledgement is not permission to write. Recover
        # only if every original row matches in a single fresh session.
        rows: list[ExecutionEventJournal] = []
        async with AsyncSessionLocal(purpose="execution.journal_denial_readback") as db:
            writer = ExecutionJournalWriter(db)
            for spec in event_specs:
                row = await crud_execution_event_journal.get_execution_event_by_idempotency_key(
                    db, execution_id=spec["execution_id"], idempotency_key=spec["idempotency_key"],
                )
                if row is None or any(
                    spec.get(field) is not None and str(getattr(row, field)) != str(spec[field])
                    for field in ("execution_id", "session_id", "ai_instance_id", "user_id", "turn_id")
                ):
                    raise RuntimeError("authorization denial journal commit requires verification")
                writer._validate_existing_idempotent_row(
                    row, expected_event_type=spec["event_type"], expected_source=spec["source"],
                    expected_data=writer._build_normalized_event_data(
                        execution_id=spec["execution_id"], turn_id=spec.get("turn_id"), data=spec.get("data"),
                    ),
                )
                row._kait_created = False
                rows.append(row)
        return rows

    async def _run_isolated_batch() -> list[ExecutionEventJournal]:
        last_error: IntegrityError | None = None
        retried_disconnect = False
        for _attempt in range(_MAX_UNIQUE_SEQ_RETRY_ATTEMPTS + 2):
            try:
                return await _run_attempt(fence_retry=retried_disconnect)
            except IntegrityError as exc:
                if not _is_unique_violation(exc) or (denial_batch and (commit_started or retried_disconnect)):
                    raise
                if _attempt >= _MAX_UNIQUE_SEQ_RETRY_ATTEMPTS:
                    raise
                last_error = exc
            except Exception as exc:
                if not denial_batch or not _is_journal_connection_loss(exc):
                    raise
                if commit_started:
                    return await _read_back_denial_batch()
                if not rollback_completed or retried_disconnect or _attempt > _MAX_UNIQUE_SEQ_RETRY_ATTEMPTS:
                    raise
                retried_disconnect = True
                # Repeat the journal write only; tool/authorization code is
                # already out of scope. One fresh checkout, no retry loop.
        assert last_error is not None
        raise last_error

    task = asyncio.create_task(
        _run_isolated_batch(),
        name="append_execution_events_isolated",
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except Exception:
            raise
        raise
