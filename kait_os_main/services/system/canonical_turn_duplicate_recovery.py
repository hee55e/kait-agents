"""Guarded recovery for one persisted canonical-turn duplicate incident.

This module is intentionally maintenance-only. Normal message writes remain owned
by MessageRepository and never delete durable rows. Recovery requires an exact
incident specification plus a dry-run fingerprint so the write behaves as a
compare-and-swap transaction rather than a broad cleanup heuristic.
"""

from __future__ import annotations

import hashlib

from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence
from kait_os_main.core.common.repositories.message_repository import MessageRepository
from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    build_projection_coverage_receipt,
    project_durable_turn_rows,
    require_verified_projection_coverage,
)
from kait_os_main.core.common.session_turn_search_projection import (
    SOURCE_VERSION,
    apply_session_turn_search_projection_to_document,
    build_session_turn_search_projection,
    list_projected_turn_rows_by_trace,
)
from kait_os_main.core.execution.semantic_durable_ledger import (
    JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
    JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
    build_semantic_checkpoint_metadata,
)
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.db_models.session_turn_search import SessionTurnSearchDocument
from kait_os_main.services.conversation.flow import resolve_assistant_content_from_canonical_turn_transcript
from kait_os_main.services.execution.canonical_turn_projection_recovery import (
    CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE,
    CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS,
    build_canonical_turn_projection_reconciliation_idempotency_key,
    verify_canonical_turn_projection_reconciliation,
)
from kait_os_main.services.execution.journal_writer import ExecutionJournalWriter
from kait_os_main.services.execution.recovery_contracts import RecoveredExecutionEventEnvelope
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

_REASONING_PART_TYPES = {"thinking", "reasoning", "reasoning_content", "analysis"}
_TERMINAL_PROJECTION_SOURCE = "conversation_terminal_persistence"
_FAILURE_STATUS_SOURCE = "execution_runner_status_update"


@dataclass(frozen=True, slots=True)
class CanonicalTurnDuplicateRecoverySpec:
    incident_id: str
    session_id: UUID
    execution_id: str
    turn_id: str
    boundary_message_id: UUID
    prefix_message_ids: tuple[UUID, UUID, UUID]
    survivor_message_id: UUID
    duplicate_message_ids: tuple[UUID, ...]
    terminal_message_id: UUID
    search_document_ids: tuple[UUID, ...]
    terminal_projection_seq: int
    failure_status_seq: int
    failure_terminal_seq: int

    @property
    def trace_selector(self) -> dict[str, str]:
        return {"execution_id": self.execution_id, "turn_id": self.turn_id}

    @property
    def canonical_message_ids_before(self) -> tuple[UUID, ...]:
        return (*self.prefix_message_ids, self.survivor_message_id, *self.duplicate_message_ids)

    @property
    def canonical_message_ids_after(self) -> tuple[UUID, ...]:
        return (*self.prefix_message_ids, self.survivor_message_id)


@dataclass(slots=True)
class CanonicalTurnDuplicateRecoveryReport:
    incident_id: str
    dry_run: bool
    applied: bool
    fingerprint: str
    session_id: str
    execution_id: str
    turn_id: str
    survivor_message_id: str
    terminal_message_id: str
    delete_message_ids: list[str]
    search_document_ids: list[str]
    before_message_orders: list[int]
    after_message_orders: list[int]
    final_text_length: int
    reasoning_part_count: int
    processing_time_ms: int | None
    expected_source_message_ids: list[str]
    search_documents_refreshed: int
    journal_correction_appended: bool = False
    journal_correction_seq: int | None = None
    journal_correction_idempotency_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CanonicalTurnProjectionCorrectionReport:
    incident_id: str
    dry_run: bool
    applied: bool
    idempotent: bool
    fingerprint: str
    session_id: str
    execution_id: str
    turn_id: str
    execution_status: str
    response_projection_status: str
    supersedes_seq: int
    prior_journal_seq: int
    correction_seq: int | None
    correction_idempotency_key: str
    persisted_message_ids: list[str]
    persisted_message_orders: list[int]
    search_document_ids: list[str]
    final_text_length: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class _ClassifiedIncident:
    fingerprint: str
    boundary_row: ChatMessage
    trace_rows: list[ChatMessage]
    prefix_rows: list[ChatMessage]
    survivor_row: ChatMessage
    duplicate_rows: list[ChatMessage]
    terminal_row: ChatMessage
    documents: list[SessionTurnSearchDocument]
    execution_state: ExecutionState
    journal_rows: list[ExecutionEventJournal]
    normalized_content: list[dict[str, Any]]
    merged_metadata: dict[str, Any]
    processing_time_ms: int | None
    final_text_length: int
    reasoning_part_count: int


@dataclass(slots=True)
class _PostRepairProjection:
    fingerprint: str
    boundary_row: ChatMessage
    trace_rows: list[ChatMessage]
    survivor_row: ChatMessage
    documents: list[SessionTurnSearchDocument]
    execution_state: ExecutionState
    journal_rows: list[ExecutionEventJournal]
    canonical_turn_transcript: list[dict[str, Any]]
    content: Any
    coverage_receipt: dict[str, Any]
    persisted_rows: list[dict[str, Any]]
    final_text_length: int
    existing_correction: ExecutionEventJournal | None


def _metadata(row: ChatMessage) -> dict[str, Any]:
    return row.message_metadata if isinstance(row.message_metadata, dict) else {}


def _stable_json(value: Any) -> str:
    return safe_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _state_fingerprint(
    *,
    spec: CanonicalTurnDuplicateRecoverySpec,
    boundary_row: ChatMessage,
    trace_rows: list[ChatMessage],
    documents: list[SessionTurnSearchDocument],
    execution_state: ExecutionState,
    journal_rows: list[ExecutionEventJournal],
) -> str:
    payload = {
        "incident_id": spec.incident_id,
        "session_id": str(spec.session_id),
        "execution_id": spec.execution_id,
        "turn_id": spec.turn_id,
        "boundary": {
            "message_id": str(boundary_row.message_id),
            "message_order": boundary_row.message_order,
            "sender_type": boundary_row.sender_type,
            "content": boundary_row.content,
            "metadata": boundary_row.message_metadata,
            "timestamp": boundary_row.timestamp,
        },
        "trace_rows": [
            {
                "message_id": str(row.message_id),
                "message_order": row.message_order,
                "sender_type": row.sender_type,
                "content": row.content,
                "metadata": row.message_metadata,
                "processing_time_ms": row.processing_time_ms,
                "tool_calls": row.tool_calls,
                "tool_call_id": row.tool_call_id,
                "timestamp": row.timestamp,
            }
            for row in trace_rows
        ],
        "documents": [
            {
                "document_id": str(document.document_id),
                "document_key": document.document_key,
                "user_id": str(document.user_id),
                "session_id": str(document.session_id),
                "execution_id": document.execution_id,
                "turn_id": document.turn_id,
                "trace_key": document.trace_key,
                "first_message_id": str(document.first_message_id) if document.first_message_id else None,
                "anchor_message_id": str(document.anchor_message_id) if document.anchor_message_id else None,
                "first_message_order": document.first_message_order,
                "last_message_order": document.last_message_order,
                "source_message_ids": document.source_message_ids,
                "search_metadata": document.search_metadata,
                "search_text": document.search_text,
                "body_text": document.body_text,
                "tool_text": document.tool_text,
                "updated_at": document.updated_at,
            }
            for document in documents
        ],
        "execution_state": {
            "execution_id": str(execution_state.execution_id),
            "session_id": str(execution_state.session_id) if execution_state.session_id else None,
            "ai_instance_id": str(execution_state.ai_instance_id),
            "user_id": str(execution_state.user_id),
            "status": execution_state.status,
            "current_node_id": execution_state.current_node_id,
            "current_step": execution_state.current_step,
            "total_steps": execution_state.total_steps,
            "input_data": execution_state.input_data,
            "run_cache": execution_state.run_cache,
            "final_output": execution_state.final_output,
            "error_info": execution_state.error_info,
            "error_traceback": execution_state.error_traceback,
            "retry_count": execution_state.retry_count,
            "retry_of": str(execution_state.retry_of) if execution_state.retry_of else None,
            "lease_owner": execution_state.lease_owner,
            "process_generation": execution_state.process_generation,
            "lease_expires_at": execution_state.lease_expires_at,
            "recovery_source_execution_id": (
                str(execution_state.recovery_source_execution_id)
                if execution_state.recovery_source_execution_id
                else None
            ),
            "recovery_disposition": execution_state.recovery_disposition,
            "created_at": execution_state.created_at,
            "updated_at": execution_state.updated_at,
            "started_at": execution_state.started_at,
            "completed_at": execution_state.completed_at,
        },
        "journal_rows": [
            {
                "journal_id": str(row.journal_id),
                "execution_id": str(row.execution_id),
                "session_id": str(row.session_id) if row.session_id else None,
                "ai_instance_id": str(row.ai_instance_id) if row.ai_instance_id else None,
                "user_id": str(row.user_id) if row.user_id else None,
                "turn_id": row.turn_id,
                "stream_id": row.stream_id,
                "seq": row.seq,
                "event_type": row.event_type,
                "source": row.source,
                "payload": row.payload,
                "idempotency_key": row.idempotency_key,
                "created_at": row.created_at,
            }
            for row in journal_rows
        ],
    }
    return hashlib.sha256(_stable_json(payload).encode("utf-8")).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class CanonicalTurnDuplicateRecoveryService:
    """Classify and atomically repair one exact canonical-turn duplicate incident."""

    @staticmethod
    async def _load_session_rows(
        db: AsyncSession,
        *,
        session_id: UUID,
        lock: bool,
    ) -> list[ChatMessage]:
        stmt = select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.message_order)
        if lock:
            stmt = stmt.with_for_update()
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def _load_documents(
        db: AsyncSession,
        *,
        session_id: UUID,
        lock: bool,
    ) -> list[SessionTurnSearchDocument]:
        stmt = (
            select(SessionTurnSearchDocument)
            .where(SessionTurnSearchDocument.session_id == session_id)
            .order_by(SessionTurnSearchDocument.document_id)
        )
        if lock:
            stmt = stmt.with_for_update()
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    def _normalized_text(value: Any) -> str:
        return str(value or "").strip()

    @classmethod
    def _require_journal_envelope_matches_row(cls, row: ExecutionEventJournal) -> dict[str, Any]:
        payload = row.payload if isinstance(row.payload, dict) else None
        _require(payload is not None, f"journal seq={row.seq} is missing its payload envelope")
        expected_identity = {
            "execution_id": row.execution_id,
            "session_id": row.session_id,
            "ai_instance_id": row.ai_instance_id,
            "user_id": row.user_id,
            "turn_id": row.turn_id,
        }
        for field_name, expected_value in expected_identity.items():
            _require(
                cls._normalized_text(payload.get(field_name)) == cls._normalized_text(expected_value),
                f"journal seq={row.seq} payload owner identity mismatch: field={field_name}",
            )
        _require(payload.get("seq") == row.seq, f"journal seq={row.seq} payload sequence mismatch")
        _require(payload.get("event_type") == row.event_type, f"journal seq={row.seq} payload event type mismatch")
        _require(payload.get("source") == row.source, f"journal seq={row.seq} payload source mismatch")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else None
        _require(data is not None, f"journal seq={row.seq} payload data is missing")
        return data

    async def _load_owner_and_journal_cas(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        lock: bool,
    ) -> tuple[ExecutionState, list[ExecutionEventJournal], ExecutionEventJournal | None]:
        _require(spec.terminal_projection_seq >= 1, "terminal projection seq must be positive")
        _require(
            spec.failure_status_seq == spec.terminal_projection_seq + 1,
            "failure status seq must immediately follow terminal projection seq",
        )
        _require(
            spec.failure_terminal_seq == spec.failure_status_seq + 1,
            "failure terminal seq must immediately follow failure status seq",
        )
        try:
            execution_uuid = UUID(spec.execution_id)
        except ValueError as exc:
            raise ValueError("execution_id must be a UUID") from exc

        state_stmt = select(ExecutionState).where(ExecutionState.execution_id == execution_uuid)
        if lock:
            state_stmt = state_stmt.with_for_update()
        execution_state = (await db.execute(state_stmt)).scalar_one_or_none()
        _require(execution_state is not None, "incident ExecutionState is missing")
        _require(str(execution_state.execution_id) == spec.execution_id, "ExecutionState execution_id diverged")
        _require(execution_state.session_id == spec.session_id, "ExecutionState session_id diverged")
        _require(execution_state.status == ExecutionStatus.FAILED, "ExecutionState lifecycle status is not failed")

        journal_stmt = (
            select(ExecutionEventJournal)
            .where(
                ExecutionEventJournal.execution_id == execution_uuid,
                ExecutionEventJournal.seq >= spec.terminal_projection_seq,
            )
            .order_by(ExecutionEventJournal.seq)
        )
        if lock:
            journal_stmt = journal_stmt.with_for_update()
        journal_rows = list((await db.execute(journal_stmt)).scalars().all())
        expected_base_seqs = [
            spec.terminal_projection_seq,
            spec.failure_status_seq,
            spec.failure_terminal_seq,
        ]
        actual_seqs = tuple(row.seq for row in journal_rows)
        _require(
            actual_seqs
            in {
                tuple(expected_base_seqs),
                tuple([*expected_base_seqs, spec.failure_terminal_seq + 1]),
            },
            "journal CAS requires exact terminal/failure rows with at most one correction row",
        )

        state_identity = {
            "session_id": execution_state.session_id,
            "ai_instance_id": execution_state.ai_instance_id,
            "user_id": execution_state.user_id,
        }
        for row in journal_rows:
            _require(str(row.execution_id) == spec.execution_id, f"journal seq={row.seq} execution_id diverged")
            for field_name, expected_value in state_identity.items():
                _require(
                    getattr(row, field_name) == expected_value,
                    f"journal seq={row.seq} owner identity mismatch: field={field_name}",
                )

        terminal_projection, failure_status, failure_terminal = journal_rows[:3]
        terminal_data = self._require_journal_envelope_matches_row(terminal_projection)
        _require(
            terminal_projection.event_type == JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
            "terminal projection CAS row has the wrong event type",
        )
        _require(terminal_projection.source == _TERMINAL_PROJECTION_SOURCE, "terminal projection CAS source diverged")
        _require(terminal_projection.turn_id == spec.turn_id, "terminal projection CAS turn_id diverged")
        _require(terminal_data.get("status") == ExecutionStatus.COMPLETED, "terminal projection CAS status is not completed")

        for row, expected_event_type in (
            (failure_status, "execution_status_changed"),
            (failure_terminal, "execution_failed"),
        ):
            data = self._require_journal_envelope_matches_row(row)
            _require(row.event_type == expected_event_type, f"journal seq={row.seq} failure event type diverged")
            _require(row.source == _FAILURE_STATUS_SOURCE, f"journal seq={row.seq} failure source diverged")
            _require(not self._normalized_text(row.turn_id), f"journal seq={row.seq} failure turn_id is not empty")
            _require(data.get("status") == ExecutionStatus.FAILED, f"journal seq={row.seq} failure status diverged")

        correction = journal_rows[3] if len(journal_rows) == 4 else None
        if correction is not None:
            expected_idempotency_key = build_canonical_turn_projection_reconciliation_idempotency_key(
                execution_id=spec.execution_id,
                turn_id=spec.turn_id,
                incident_id=spec.incident_id,
            )
            _require(
                correction.idempotency_key == expected_idempotency_key,
                "canonical projection correction idempotency key diverged",
            )
            verified = verify_canonical_turn_projection_reconciliation(
                RecoveredExecutionEventEnvelope.from_event(correction),
                expected_execution_id=spec.execution_id,
                expected_turn_id=spec.turn_id,
                expected_session_id=str(spec.session_id),
                current_execution_status=str(execution_state.status),
            )
            _require(verified is not None, "existing canonical projection correction is malformed")
            _require(verified.incident_id == spec.incident_id, "existing correction incident_id diverged")
            _require(verified.supersedes_seq == spec.terminal_projection_seq, "existing correction supersedes seq diverged")
            _require(verified.prior_journal_seq == spec.failure_terminal_seq, "existing correction prior journal seq diverged")

        return execution_state, journal_rows, correction

    async def _detect_phase(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        lock: bool,
    ) -> str:
        session_rows = await self._load_session_rows(db, session_id=spec.session_id, lock=lock)
        trace_ids = [
            row.message_id
            for row in session_rows
            if str(_metadata(row).get("execution_id") or "") == spec.execution_id
            or str(_metadata(row).get("turn_id") or "") == spec.turn_id
        ]
        if trace_ids == list(spec.canonical_message_ids_before):
            return "pre_repair"
        if trace_ids == list(spec.canonical_message_ids_after):
            return "post_repair"
        raise ValueError("incident rows match neither the exact pre-repair nor post-repair shape")

    @staticmethod
    def _normalize_tail_content(tail_rows: list[ChatMessage], terminal_row: ChatMessage) -> tuple[list[dict[str, Any]], int, int]:
        text_parts: list[dict[str, Any]] = []
        reasoning_parts: list[dict[str, Any]] = []
        previous_text = ""
        for row in tail_rows:
            for part in to_content_parts(row.content):
                _require(isinstance(part, dict), "duplicate tail contains a non-object content part")
                part_type = str(part.get("type") or "").strip().lower()
                if part_type == "text":
                    text = part.get("text")
                    _require(isinstance(text, str) and bool(text), "duplicate tail contains an empty/non-string text part")
                    _require(text.startswith(previous_text), "duplicate tail text revisions are not one cumulative prefix chain")
                    previous_text = text
                    text_parts.append(part)
                    continue
                _require(part_type in _REASONING_PART_TYPES, f"duplicate tail contains unsupported rich part type={part_type!r}")
                _require(row.message_id == terminal_row.message_id, "reasoning content exists outside the terminal duplicate row")
                reasoning_parts.append(part)

        _require(bool(text_parts), "duplicate tail has no visible text revisions")
        terminal_parts = to_content_parts(terminal_row.content)
        terminal_text_parts = [
            part
            for part in terminal_parts
            if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "text"
        ]
        _require(bool(terminal_text_parts), "terminal duplicate row has no visible text")
        _require(text_parts[-1] == terminal_text_parts[-1], "final cumulative text is not owned by the terminal duplicate row")
        _require(bool(reasoning_parts), "terminal duplicate row has no reasoning part to preserve")
        normalized = [clone_json_value(part) for part in reasoning_parts]
        normalized.append(clone_json_value(text_parts[-1]))
        return normalized, len(str(text_parts[-1].get("text") or "")), len(reasoning_parts)

    @staticmethod
    def _merge_tail_metadata(tail_rows: list[ChatMessage]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for row in tail_rows:
            merged = MessageRepository._merge_append_only_metadata(  # noqa: SLF001 - maintenance reuses persistence invariant
                existing_metadata=merged,
                incoming_metadata=_metadata(row),
            )
        return sanitize_message_metadata_for_persistence(merged)

    async def _classify(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        lock: bool,
    ) -> _ClassifiedIncident:
        _require(bool(spec.incident_id.strip()), "incident_id is required")
        _require(spec.terminal_message_id in spec.duplicate_message_ids, "terminal_message_id must be one of duplicate_message_ids")
        _require(len(set(spec.canonical_message_ids_before)) == len(spec.canonical_message_ids_before), "canonical message IDs must be unique")
        _require(len(set(spec.search_document_ids)) == len(spec.search_document_ids), "search document IDs must be unique")

        execution_state, journal_rows, existing_correction = await self._load_owner_and_journal_cas(
            db,
            spec=spec,
            lock=lock,
        )
        _require(existing_correction is None, "pre-repair chat state cannot already have a correction event")

        session_rows = await self._load_session_rows(db, session_id=spec.session_id, lock=lock)
        rows_by_id = {row.message_id: row for row in session_rows}
        expected_row_ids = {spec.boundary_message_id, *spec.canonical_message_ids_before}
        _require(expected_row_ids <= set(rows_by_id), "one or more exact incident message IDs are missing")

        boundary_row = rows_by_id[spec.boundary_message_id]
        trace_rows = [
            row
            for row in session_rows
            if str(_metadata(row).get("execution_id") or "") == spec.execution_id
            or str(_metadata(row).get("turn_id") or "") == spec.turn_id
        ]
        _require(
            [row.message_id for row in trace_rows] == list(spec.canonical_message_ids_before),
            "trace rows do not exactly match the incident message IDs/order",
        )
        _require(boundary_row.message_order == trace_rows[0].message_order - 1, "boundary row is not immediately before the trace")
        _require(str(boundary_row.sender_type or "").lower() == "user", "boundary row is not a user row")

        expected_orders = list(range(int(trace_rows[0].message_order), int(trace_rows[0].message_order) + len(trace_rows)))
        _require([row.message_order for row in trace_rows] == expected_orders, "incident trace rows are not contiguous")
        _require([str(row.sender_type or "").lower() for row in trace_rows[:4]] == ["assistant", "tool", "tool", "assistant"], "canonical prefix role shape changed")
        _require(all(str(row.sender_type or "").lower() == "assistant" for row in trace_rows[4:]), "duplicate tail contains a non-assistant row")

        identity = (boundary_row.user_id, boundary_row.ai_instance_id)
        for row in trace_rows:
            _require((row.user_id, row.ai_instance_id) == identity, "incident rows diverged from boundary user/AI identity")
            metadata = _metadata(row)
            _require(str(metadata.get("execution_id") or "") == spec.execution_id, "incident row execution_id diverged")
            _require(str(metadata.get("turn_id") or "") == spec.turn_id, "incident row turn_id diverged")

        prefix_rows = trace_rows[:3]
        survivor_row = rows_by_id[spec.survivor_message_id]
        duplicate_rows = [rows_by_id[message_id] for message_id in spec.duplicate_message_ids]
        terminal_row = rows_by_id[spec.terminal_message_id]
        tail_rows = [survivor_row, *duplicate_rows]
        _require([row.message_id for row in tail_rows] == list(spec.canonical_message_ids_before[3:]), "survivor/duplicate tail identity order changed")
        for row in tail_rows:
            _require(not row.tool_calls and not str(row.tool_call_id or "").strip(), "duplicate assistant tail unexpectedly contains tool identity")

        normalized_content, final_text_length, reasoning_part_count = self._normalize_tail_content(tail_rows, terminal_row)
        merged_metadata = self._merge_tail_metadata(tail_rows)
        processing_values = [row.processing_time_ms for row in tail_rows if isinstance(row.processing_time_ms, int)]
        processing_time_ms = max(processing_values) if processing_values else None

        all_documents = await self._load_documents(db, session_id=spec.session_id, lock=lock)
        matching_documents = [
            document
            for document in all_documents
            if document.execution_id == spec.execution_id or document.turn_id == spec.turn_id
        ]
        _require(
            {document.document_id for document in matching_documents} == set(spec.search_document_ids),
            "search documents do not exactly match the incident document IDs",
        )
        documents_by_id = {document.document_id: document for document in matching_documents}
        documents = [documents_by_id[document_id] for document_id in spec.search_document_ids]

        fingerprint = _state_fingerprint(
            spec=spec,
            boundary_row=boundary_row,
            trace_rows=trace_rows,
            documents=documents,
            execution_state=execution_state,
            journal_rows=journal_rows,
        )
        return _ClassifiedIncident(
            fingerprint=fingerprint,
            boundary_row=boundary_row,
            trace_rows=trace_rows,
            prefix_rows=prefix_rows,
            survivor_row=survivor_row,
            duplicate_rows=duplicate_rows,
            terminal_row=terminal_row,

            execution_state=execution_state,
            journal_rows=journal_rows,
            documents=documents,
            normalized_content=normalized_content,
            merged_metadata=merged_metadata,
            processing_time_ms=processing_time_ms,
            final_text_length=final_text_length,
            reasoning_part_count=reasoning_part_count,
        )

    @staticmethod
    def _persisted_row_identity(rows: list[ChatMessage]) -> list[dict[str, Any]]:
        return [
            {
                "message_id": str(row.message_id),
                "message_order": int(row.message_order),
            }
            for row in rows
        ]

    @staticmethod
    def _last_visible_text_length(row: ChatMessage) -> int:
        for part in reversed(to_content_parts(row.content)):
            if isinstance(part, dict) and str(part.get("type") or "").strip().lower() == "text":
                text = part.get("text")
                if isinstance(text, str):
                    return len(text)
        return 0

    @staticmethod
    def _require_documents_match_projection(
        documents: list[SessionTurnSearchDocument],
        *,
        projection: Any,
    ) -> None:
        expected_values = {
            "session_id": projection.session_id,
            "ai_instance_id": projection.ai_instance_id,
            "turn_id": projection.turn_id,
            "execution_id": projection.execution_id,
            "trace_key": projection.trace_key,
            "first_message_id": projection.first_message_id,
            "anchor_message_id": projection.anchor_message_id,
            "first_message_order": projection.first_message_order,
            "last_message_order": projection.last_message_order,
            "first_message_timestamp": projection.first_message_timestamp,
            "last_message_timestamp": projection.last_message_timestamp,
            "anchor_message_timestamp": projection.anchor_message_timestamp,
            "search_text": projection.search_text,
            "body_text": projection.body_text,
            "tool_text": projection.tool_text,
            "sender_types": projection.sender_types,
            "tools_used": projection.tools_used,
            "source_message_ids": projection.source_message_ids,
            "search_metadata": projection.search_metadata,
            "has_tool_activity": projection.has_tool_activity,
            "source_version": SOURCE_VERSION,
        }
        for document in documents:
            for field_name, expected_value in expected_values.items():
                _require(
                    getattr(document, field_name) == expected_value,
                    f"search document {document.document_id} diverged from exact post-repair projection: field={field_name}",
                )

    def _verify_correction_matches_projection(
        self,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        projection: _PostRepairProjection,
        correction: ExecutionEventJournal,
    ) -> None:
        expected_seq = spec.failure_terminal_seq + 1
        expected_idempotency_key = build_canonical_turn_projection_reconciliation_idempotency_key(
            execution_id=spec.execution_id,
            turn_id=spec.turn_id,
            incident_id=spec.incident_id,
        )
        _require(correction.seq == expected_seq, "canonical projection correction sequence diverged")
        _require(
            correction.event_type == JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
            "canonical projection correction event type diverged",
        )
        _require(
            correction.source == CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE,
            "canonical projection correction source diverged",
        )
        _require(correction.turn_id == spec.turn_id, "canonical projection correction turn_id diverged")
        _require(
            correction.idempotency_key == expected_idempotency_key,
            "canonical projection correction idempotency key diverged",
        )
        verified = verify_canonical_turn_projection_reconciliation(
            RecoveredExecutionEventEnvelope.from_event(correction),
            expected_execution_id=spec.execution_id,
            expected_turn_id=spec.turn_id,
            expected_session_id=str(spec.session_id),
            current_execution_status=str(projection.execution_state.status),
        )
        _require(verified is not None, "canonical projection correction payload is malformed")
        _require(verified.incident_id == spec.incident_id, "canonical projection correction incident_id diverged")
        _require(verified.message_id == str(spec.survivor_message_id), "canonical projection correction message_id diverged")
        _require(
            verified.supersedes_seq == spec.terminal_projection_seq,
            "canonical projection correction supersedes seq diverged",
        )
        _require(
            verified.prior_journal_seq == spec.failure_terminal_seq,
            "canonical projection correction prior journal seq diverged",
        )
        _require(
            verified.canonical_turn_transcript == projection.canonical_turn_transcript,
            "canonical projection correction transcript diverged from persisted chat authority",
        )
        _require(
            verified.content == projection.content,
            "canonical projection correction content diverged from persisted chat authority",
        )
        _require(
            verified.persisted_rows == projection.persisted_rows,
            "canonical projection correction persisted row identity diverged",
        )

    async def _classify_post_repair(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        lock: bool,
    ) -> _PostRepairProjection:
        _require(bool(spec.incident_id.strip()), "incident_id is required")
        execution_state, journal_rows, existing_correction = await self._load_owner_and_journal_cas(
            db,
            spec=spec,
            lock=lock,
        )

        session_rows = await self._load_session_rows(db, session_id=spec.session_id, lock=lock)
        rows_by_id = {row.message_id: row for row in session_rows}
        _require(spec.boundary_message_id in rows_by_id, "post-repair boundary row is missing")
        _require(spec.survivor_message_id in rows_by_id, "post-repair canonical survivor is missing")
        _require(
            not (set(spec.duplicate_message_ids) & set(rows_by_id)),
            "post-repair state still contains one or more duplicate rows",
        )
        boundary_row = rows_by_id[spec.boundary_message_id]
        trace_rows = [
            row
            for row in session_rows
            if str(_metadata(row).get("execution_id") or "") == spec.execution_id
            or str(_metadata(row).get("turn_id") or "") == spec.turn_id
        ]
        _require(
            [row.message_id for row in trace_rows] == list(spec.canonical_message_ids_after),
            "post-repair trace rows do not exactly match the canonical four-row turn",
        )
        _require(boundary_row.message_order == trace_rows[0].message_order - 1, "post-repair user boundary is not contiguous")
        _require(str(boundary_row.sender_type or "").lower() == "user", "post-repair boundary row is not a user row")
        _require(
            [str(row.sender_type or "").lower() for row in trace_rows] == ["assistant", "tool", "tool", "assistant"],
            "post-repair canonical role shape diverged",
        )
        expected_orders = list(range(int(trace_rows[0].message_order), int(trace_rows[0].message_order) + len(trace_rows)))
        _require([row.message_order for row in trace_rows] == expected_orders, "post-repair trace rows are not contiguous")
        expected_owner_identity = (execution_state.user_id, execution_state.ai_instance_id)
        _require(
            (boundary_row.user_id, boundary_row.ai_instance_id) == expected_owner_identity,
            "post-repair boundary owner identity diverged from ExecutionState",
        )
        for row in trace_rows:
            _require(
                (row.user_id, row.ai_instance_id) == expected_owner_identity,
                "post-repair chat owner identity diverged from ExecutionState",
            )
            metadata = _metadata(row)
            _require(str(metadata.get("execution_id") or "") == spec.execution_id, "post-repair execution_id diverged")
            _require(str(metadata.get("turn_id") or "") == spec.turn_id, "post-repair turn_id diverged")

        survivor_row = rows_by_id[spec.survivor_message_id]
        _require(not survivor_row.tool_calls and not str(survivor_row.tool_call_id or "").strip(), "canonical survivor contains tool identity")

        all_documents = await self._load_documents(db, session_id=spec.session_id, lock=lock)
        matching_documents = [
            document
            for document in all_documents
            if document.execution_id == spec.execution_id or document.turn_id == spec.turn_id
        ]
        _require(
            {document.document_id for document in matching_documents} == set(spec.search_document_ids),
            "post-repair search documents do not exactly match the incident document IDs",
        )
        documents_by_id = {document.document_id: document for document in matching_documents}
        documents = [documents_by_id[document_id] for document_id in spec.search_document_ids]

        projected_rows = await list_projected_turn_rows_by_trace(
            db,
            session_id=spec.session_id,
            selector=spec.trace_selector,
        )
        expected_search_source_ids = [
            str(spec.boundary_message_id),
            *[str(value) for value in spec.canonical_message_ids_after],
        ]
        _require(
            [str(row.message_id) for row in projected_rows] == expected_search_source_ids,
            "post-repair search source rows are not the exact five-row projection",
        )
        search_projection = build_session_turn_search_projection(projected_rows)
        _require(search_projection is not None, "post-repair search projection could not be built")
        _require(search_projection.source_message_ids == expected_search_source_ids, "post-repair search source IDs diverged")
        _require(search_projection.anchor_message_id == spec.survivor_message_id, "post-repair search anchor diverged")
        _require(search_projection.last_message_order == survivor_row.message_order, "post-repair search last order diverged")
        self._require_documents_match_projection(documents, projection=search_projection)

        canonical_turn_transcript = project_durable_turn_rows(trace_rows)
        _require(len(canonical_turn_transcript) == 4, "post-repair canonical transcript is not four rows")
        persisted_rows = self._persisted_row_identity(trace_rows)
        coverage_receipt = build_projection_coverage_receipt(
            durable_transcript=canonical_turn_transcript,
            incoming_transcript=canonical_turn_transcript,
            persisted_transcript=canonical_turn_transcript,
            persisted_rows=persisted_rows,
        )
        require_verified_projection_coverage(coverage_receipt, require_persisted_rows=True)
        content = resolve_assistant_content_from_canonical_turn_transcript(
            canonical_turn_transcript=canonical_turn_transcript,
            fallback_content=None,
        )
        _require(content not in (None, "", []), "post-repair canonical transcript has no assistant content")

        fingerprint = _state_fingerprint(
            spec=spec,
            boundary_row=boundary_row,
            trace_rows=trace_rows,
            documents=documents,
            execution_state=execution_state,
            journal_rows=journal_rows,
        )
        projection = _PostRepairProjection(
            fingerprint=fingerprint,
            boundary_row=boundary_row,
            trace_rows=trace_rows,
            survivor_row=survivor_row,
            documents=documents,
            execution_state=execution_state,
            journal_rows=journal_rows,
            canonical_turn_transcript=canonical_turn_transcript,
            content=clone_json_value(content),
            coverage_receipt=coverage_receipt,
            persisted_rows=persisted_rows,
            final_text_length=self._last_visible_text_length(survivor_row),
            existing_correction=existing_correction,
        )
        if existing_correction is not None:
            self._verify_correction_matches_projection(
                spec=spec,
                projection=projection,
                correction=existing_correction,
            )
        return projection

    @staticmethod
    def _build_correction_data(
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        projection: _PostRepairProjection,
    ) -> dict[str, Any]:
        receipt = clone_json_value(projection.coverage_receipt)
        return {
            "execution_id": spec.execution_id,
            "turn_id": spec.turn_id,
            "execution_status": str(projection.execution_state.status),
            "response_projection_status": CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS,
            "supersedes_seq": spec.terminal_projection_seq,
            "prior_journal_seq": spec.failure_terminal_seq,
            "superseded_event_type": JOURNAL_EVENT_TYPE_TERMINAL_PROJECTION_COMMITTED,
            "incident_id": spec.incident_id,
            "message_id": str(spec.survivor_message_id),
            "canonical_turn_transcript": clone_json_value(projection.canonical_turn_transcript),
            "content": clone_json_value(projection.content),
            "persisted_rows": clone_json_value(projection.persisted_rows),
            "projection_coverage_receipt": receipt,
            "projection_coverage_receipts": [clone_json_value(receipt)],
            "metadata": build_semantic_checkpoint_metadata(
                event_type=JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
            ),
        }

    async def _append_correction(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        projection: _PostRepairProjection,
    ) -> tuple[ExecutionEventJournal, bool]:
        idempotency_key = build_canonical_turn_projection_reconciliation_idempotency_key(
            execution_id=spec.execution_id,
            turn_id=spec.turn_id,
            incident_id=spec.incident_id,
        )
        writer = ExecutionJournalWriter(
            db,
            default_source=CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE,
        )
        correction = await writer.append_event(
            execution_id=spec.execution_id,
            event_type=JOURNAL_EVENT_TYPE_CANONICAL_TURN_PROJECTION_RECONCILED,
            data=self._build_correction_data(spec=spec, projection=projection),
            session_id=projection.execution_state.session_id,
            ai_instance_id=projection.execution_state.ai_instance_id,
            user_id=projection.execution_state.user_id,
            turn_id=spec.turn_id,
            source=CANONICAL_TURN_PROJECTION_RECONCILIATION_SOURCE,
            seq=spec.failure_terminal_seq + 1,
            idempotency_key=idempotency_key,
            retry_unique_conflicts=False,
        )
        await db.flush()
        self._verify_correction_matches_projection(
            spec=spec,
            projection=projection,
            correction=correction,
        )
        return correction, bool(getattr(correction, "_kait_created", False))

    @staticmethod
    def _build_report(
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        classified: _ClassifiedIncident,
        dry_run: bool,
        applied: bool,
        after_message_orders: list[int],
        search_documents_refreshed: int,
        correction: ExecutionEventJournal | None = None,
        correction_appended: bool = False,
    ) -> CanonicalTurnDuplicateRecoveryReport:
        expected_source_ids = [str(spec.boundary_message_id), *[str(value) for value in spec.canonical_message_ids_after]]
        return CanonicalTurnDuplicateRecoveryReport(
            incident_id=spec.incident_id,
            dry_run=dry_run,
            applied=applied,
            fingerprint=classified.fingerprint,
            session_id=str(spec.session_id),
            execution_id=spec.execution_id,
            turn_id=spec.turn_id,
            survivor_message_id=str(spec.survivor_message_id),
            terminal_message_id=str(spec.terminal_message_id),
            delete_message_ids=[str(value) for value in spec.duplicate_message_ids],
            search_document_ids=[str(value) for value in spec.search_document_ids],
            before_message_orders=[int(row.message_order) for row in classified.trace_rows],
            after_message_orders=after_message_orders,
            final_text_length=classified.final_text_length,
            reasoning_part_count=classified.reasoning_part_count,
            processing_time_ms=classified.processing_time_ms,
            expected_source_message_ids=expected_source_ids,
            search_documents_refreshed=search_documents_refreshed,
            journal_correction_appended=correction_appended,
            journal_correction_seq=int(correction.seq) if correction is not None else None,
            journal_correction_idempotency_key=(
                correction.idempotency_key if correction is not None else None
            ),
        )

    @staticmethod
    def _build_correction_report(
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        projection: _PostRepairProjection,
        dry_run: bool,
        applied: bool,
        idempotent: bool,
        correction: ExecutionEventJournal | None,
    ) -> CanonicalTurnProjectionCorrectionReport:
        return CanonicalTurnProjectionCorrectionReport(
            incident_id=spec.incident_id,
            dry_run=dry_run,
            applied=applied,
            idempotent=idempotent,
            fingerprint=projection.fingerprint,
            session_id=str(spec.session_id),
            execution_id=spec.execution_id,
            turn_id=spec.turn_id,
            execution_status=str(projection.execution_state.status),
            response_projection_status=CANONICAL_TURN_PROJECTION_RECONCILIATION_STATUS,
            supersedes_seq=spec.terminal_projection_seq,
            prior_journal_seq=spec.failure_terminal_seq,
            correction_seq=int(correction.seq) if correction is not None else None,
            correction_idempotency_key=build_canonical_turn_projection_reconciliation_idempotency_key(
                execution_id=spec.execution_id,
                turn_id=spec.turn_id,
                incident_id=spec.incident_id,
            ),
            persisted_message_ids=[row["message_id"] for row in projection.persisted_rows],
            persisted_message_orders=[row["message_order"] for row in projection.persisted_rows],
            search_document_ids=[str(value) for value in spec.search_document_ids],
            final_text_length=projection.final_text_length,
        )

    async def dry_run(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
    ) -> CanonicalTurnDuplicateRecoveryReport | CanonicalTurnProjectionCorrectionReport:
        phase = await self._detect_phase(db, spec=spec, lock=False)
        if phase == "pre_repair":
            classified = await self._classify(db, spec=spec, lock=False)
            report: CanonicalTurnDuplicateRecoveryReport | CanonicalTurnProjectionCorrectionReport = self._build_report(
                spec=spec,
                classified=classified,
                dry_run=True,
                applied=False,
                after_message_orders=[int(row.message_order) for row in classified.prefix_rows]
                + [int(classified.survivor_row.message_order)],
                search_documents_refreshed=0,
            )
        else:
            projection = await self._classify_post_repair(db, spec=spec, lock=False)
            report = self._build_correction_report(
                spec=spec,
                projection=projection,
                dry_run=True,
                applied=False,
                idempotent=projection.existing_correction is not None,
                correction=projection.existing_correction,
            )
        await db.rollback()
        return report

    async def apply(
        self,
        db: AsyncSession,
        *,
        spec: CanonicalTurnDuplicateRecoverySpec,
        expected_fingerprint: str,
    ) -> CanonicalTurnDuplicateRecoveryReport | CanonicalTurnProjectionCorrectionReport:
        _require(bool(expected_fingerprint.strip()), "expected_fingerprint is required for write mode")
        async with db.begin():
            phase = await self._detect_phase(db, spec=spec, lock=True)
            if phase == "post_repair":
                projection = await self._classify_post_repair(db, spec=spec, lock=True)
                _require(
                    projection.fingerprint == expected_fingerprint,
                    "incident state changed after dry-run; fingerprint mismatch blocks recovery",
                )
                if projection.existing_correction is not None:
                    return self._build_correction_report(
                        spec=spec,
                        projection=projection,
                        dry_run=False,
                        applied=False,
                        idempotent=True,
                        correction=projection.existing_correction,
                    )
                correction, created = await self._append_correction(
                    db,
                    spec=spec,
                    projection=projection,
                )
                return self._build_correction_report(
                    spec=spec,
                    projection=projection,
                    dry_run=False,
                    applied=created,
                    idempotent=not created,
                    correction=correction,
                )

            classified = await self._classify(db, spec=spec, lock=True)
            _require(
                classified.fingerprint == expected_fingerprint,
                "incident state changed after dry-run; fingerprint mismatch blocks recovery",
            )

            survivor = classified.survivor_row
            survivor.content = clone_json_value(classified.normalized_content)
            survivor.message_metadata = clone_json_value(classified.merged_metadata)
            survivor.processing_time_ms = classified.processing_time_ms
            for row in classified.duplicate_rows:
                await db.delete(row)
            await db.flush()

            projected_rows = await list_projected_turn_rows_by_trace(
                db,
                session_id=spec.session_id,
                selector=spec.trace_selector,
            )
            projection = build_session_turn_search_projection(projected_rows)
            _require(projection is not None, "search projection could not be rebuilt after duplicate deletion")
            expected_source_ids = [str(spec.boundary_message_id), *[str(value) for value in spec.canonical_message_ids_after]]
            _require(
                projection.source_message_ids == expected_source_ids,
                "rebuilt search projection source IDs do not match the canonical five-row search document",
            )
            _require(projection.anchor_message_id == spec.survivor_message_id, "rebuilt search projection anchor is not the canonical survivor")
            _require(projection.last_message_order == survivor.message_order, "rebuilt search projection last order is not the survivor order")

            for document in classified.documents:
                apply_session_turn_search_projection_to_document(document, projection)
            await db.flush()

            post_repair = await self._classify_post_repair(db, spec=spec, lock=False)
            _require(post_repair.existing_correction is None, "pre-repair transaction unexpectedly found an existing correction")
            correction, created = await self._append_correction(
                db,
                spec=spec,
                projection=post_repair,
            )
            _require(created, "pre-repair transaction unexpectedly reused an existing correction")

            return self._build_report(
                spec=spec,
                classified=classified,
                dry_run=False,
                applied=True,
                after_message_orders=[int(row.message_order) for row in classified.prefix_rows] + [int(survivor.message_order)],
                search_documents_refreshed=len(spec.search_document_ids),
                correction=correction,
                correction_appended=True,
            )


__all__ = [
    "CanonicalTurnDuplicateRecoveryReport",
    "CanonicalTurnDuplicateRecoveryService",
    "CanonicalTurnDuplicateRecoverySpec",
]
