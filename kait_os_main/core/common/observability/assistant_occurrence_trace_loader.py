"""Bounded read-only loader for assistant occurrence trace receipts."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability.assistant_occurrence_trace import (
    build_assistant_occurrence_trace_receipt,
    normalize_assistant_occurrence_selector,
)
from kait_os_main.core.common.observability.trace_reader import resolve_trace_segments
from kait_os_main.core.common.observability.warning_trace_clusters import (
    resolve_warning_trace_runtime_root,
)
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.utils.text_coercion import coerce_optional_text

_MAX_JOURNAL_ROWS = 256
_MAX_CHAT_ROWS = 512
_MAX_TRACE_GROUPS = 128
_TRACE_IDENTITY_KEYS = (
    "timestamp",
    "phase",
    "status",
    "provider",
    "model",
    "attempt",
    "iteration",
    "response_id",
    "openai_response_id",
    "provider_event_type",
    "event_type",
    "event_id",
)
_JOURNAL_EVENT_TYPES = (
    "assistant_stream_progress",
    "partial_content",
    "terminal_projection_committed",
)
_COVERAGE_SCHEMA = "kait.canonical_turn_projection_coverage.v1"


class AssistantOccurrenceTraceNotFound(LookupError):
    """Raised when the execution or requested occurrence is not visible in scope."""


class AssistantOccurrenceTraceTruncated(RuntimeError):
    """Raised instead of silently classifying an incomplete bounded read."""


class AssistantOccurrenceTraceConflict(RuntimeError):
    """Raised when canonical and compatibility identity scalars disagree."""


class TraceIdentityAggregate(list[dict[str, Any]]):
    """Bounded phase groups with exact counts over captured JSONL prefixes."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        matching_record_count: int,
        source_scans: list[dict[str, Any]],
        malformed_candidate_line_count: int,
    ) -> None:
        super().__init__(rows)
        self.matching_record_count = matching_record_count
        self.source_scans = source_scans
        self.malformed_candidate_line_count = malformed_candidate_line_count


def _integer(value: object | None) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _sanitize_persisted_rows(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in value[:_MAX_CHAT_ROWS]:
        if not isinstance(item, Mapping):
            continue
        message_id = coerce_optional_text(item.get("message_id"))
        message_order = _integer(item.get("message_order"))
        if not message_id or message_order is None:
            continue
        row: dict[str, Any] = {
            "message_id": message_id,
            "message_order": message_order,
        }
        group = coerce_optional_text(item.get("recursion_occurrence_group"))
        index = _integer(item.get("recursion_occurrence_index"))
        if group:
            row["recursion_occurrence_group"] = group
        if index is not None:
            row["recursion_occurrence_index"] = index
        rows.append(row)
    return rows


def _sanitize_coverage_receipt(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    schema = coerce_optional_text(value.get("schema"))
    verified = value.get("coverage_verified") is True
    persisted_rows = _sanitize_persisted_rows(value.get("persisted_rows"))
    receipt: dict[str, Any] = {
        "schema": schema,
        "coverage_verified": verified,
        "persisted_row_count": _integer(value.get("persisted_row_count")),
        "persisted_rows": persisted_rows,
    }
    return receipt if schema == _COVERAGE_SCHEMA or persisted_rows else None


def _resolve_journal_text_identity(row: Mapping[str, Any], key: str) -> str | None:
    root = coerce_optional_text(row.get(f"{key}_root"))
    nested = coerce_optional_text(row.get(f"{key}_nested"))
    if root and nested and root != nested:
        raise AssistantOccurrenceTraceConflict(
            f"journal {key} root/nested identity conflict"
        )
    return root or nested or coerce_optional_text(row.get(key))


def _resolve_journal_integer_identity(row: Mapping[str, Any], key: str) -> int | None:
    root = _integer(row.get(f"{key}_root"))
    nested = _integer(row.get(f"{key}_nested"))
    if root is not None and nested is not None and root != nested:
        raise AssistantOccurrenceTraceConflict(
            f"journal {key} root/nested identity conflict"
        )
    resolved = root if root is not None else nested
    return resolved if resolved is not None else _integer(row.get(key))


def _journal_row_fact(row: Mapping[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    assistant_boundary_id = _resolve_journal_text_identity(
        row, "assistant_boundary_id"
    )
    recursion_occurrence_group = _resolve_journal_text_identity(
        row, "recursion_occurrence_group"
    )
    recursion_occurrence_index = _resolve_journal_integer_identity(
        row, "recursion_occurrence_index"
    )
    metadata = {
        key: value
        for key, value in (
            ("execution_id", row.get("execution_id")),
            ("turn_id", row.get("turn_id")),
            ("assistant_boundary_id", assistant_boundary_id),
            ("recursion_occurrence_group", recursion_occurrence_group),
            ("recursion_occurrence_index", recursion_occurrence_index),
        )
        if value is not None
    }
    if metadata:
        data["metadata"] = metadata
    message_id = coerce_optional_text(row.get("message_id"))
    if message_id:
        data["message_id"] = message_id
    coverage = _sanitize_coverage_receipt(row.get("projection_coverage_receipt"))
    if coverage is not None:
        data["projection_coverage_receipt"] = coverage
    raw_coverages = row.get("projection_coverage_receipts")
    if isinstance(raw_coverages, list):
        coverages = [
            sanitized
            for item in raw_coverages[:32]
            if (sanitized := _sanitize_coverage_receipt(item)) is not None
        ]
        if coverages:
            data["projection_coverage_receipts"] = coverages
    return {
        "journal_id": coerce_optional_text(row.get("journal_id")),
        "execution_id": coerce_optional_text(row.get("execution_id")),
        "seq": _integer(row.get("seq")),
        "event_type": coerce_optional_text(row.get("event_type")),
        "source": coerce_optional_text(row.get("source")),
        "turn_id": coerce_optional_text(row.get("turn_id")),
        "stream_id": coerce_optional_text(row.get("stream_id")),
        "idempotency_key": coerce_optional_text(row.get("idempotency_key")),
        "created_at": (
            row.get("created_at").isoformat()
            if row.get("created_at") is not None
            else None
        ),
        "payload": {"data": data},
    }


def _chat_row_fact(row: Mapping[str, Any]) -> dict[str, Any]:
    safe_metadata = {
        key: row.get(key)
        for key in (
            "execution_id",
            "turn_id",
            "assistant_boundary_id",
            "recursion_occurrence_group",
            "recursion_occurrence_index",
        )
        if row.get(key) is not None
    }
    expected_rows = _sanitize_persisted_rows(row.get("recursion_occurrence_expected_rows"))
    if expected_rows:
        safe_metadata["recursion_occurrence_expected_rows"] = expected_rows
    return {
        "message_id": coerce_optional_text(row.get("message_id")),
        "message_order": _integer(row.get("message_order")),
        "sender_type": coerce_optional_text(row.get("sender_type")),
        "metadata": safe_metadata,
    }


def _selector_chat_conditions(
    selector: Mapping[str, Any],
) -> list[Any]:
    conditions: list[Any] = []
    boundary = coerce_optional_text(selector.get("assistant_boundary_id"))
    if boundary:
        conditions.append(
            ChatMessage.message_metadata["assistant_boundary_id"].as_string() == boundary
        )
        return conditions
    group = coerce_optional_text(selector.get("recursion_occurrence_group"))
    if group:
        conditions.append(
            ChatMessage.message_metadata["recursion_occurrence_group"].as_string() == group
        )
    return conditions


async def _load_execution_state(
    db: AsyncSession,
    *,
    execution_id: UUID,
    expected_user_id: UUID | None,
) -> dict[str, Any]:
    statement = select(
        ExecutionState.execution_id.label("execution_id"),
        ExecutionState.session_id.label("session_id"),
        ExecutionState.user_id.label("user_id"),
    ).where(ExecutionState.execution_id == execution_id)
    if expected_user_id is not None:
        statement = statement.where(ExecutionState.user_id == expected_user_id)
    result = await db.execute(statement.limit(1))
    state = result.mappings().one_or_none()
    if state is None:
        raise AssistantOccurrenceTraceNotFound("execution not found")
    if state.get("session_id") is None:
        raise AssistantOccurrenceTraceNotFound("execution has no personal chat session")
    return dict(state)


async def _load_journal_identity_rows(
    db: AsyncSession,
    *,
    execution_id: UUID,
    selector: Mapping[str, Any],
) -> list[dict[str, Any]]:
    payload_data = ExecutionEventJournal.payload["data"]
    payload_metadata = payload_data["metadata"]
    boundary_root = payload_data["assistant_boundary_id"].as_string()
    boundary_nested = payload_metadata["assistant_boundary_id"].as_string()
    group_root = payload_data["recursion_occurrence_group"].as_string()
    group_nested = payload_metadata["recursion_occurrence_group"].as_string()
    index_root = payload_data["recursion_occurrence_index"].as_integer()
    index_nested = payload_metadata["recursion_occurrence_index"].as_integer()
    selector_conditions: list[Any] = []
    boundary = coerce_optional_text(selector.get("assistant_boundary_id"))
    if boundary:
        selector_conditions.append(
            or_(boundary_root == boundary, boundary_nested == boundary)
        )
    else:
        group = coerce_optional_text(selector.get("recursion_occurrence_group"))
        if group:
            selector_conditions.append(or_(group_root == group, group_nested == group))
        index = _integer(selector.get("recursion_occurrence_index"))
        if index is not None:
            selector_conditions.append(or_(index_root == index, index_nested == index))
    statement = (
        select(
            ExecutionEventJournal.journal_id.label("journal_id"),
            ExecutionEventJournal.execution_id.label("execution_id"),
            ExecutionEventJournal.seq.label("seq"),
            ExecutionEventJournal.event_type.label("event_type"),
            ExecutionEventJournal.source.label("source"),
            ExecutionEventJournal.turn_id.label("turn_id"),
            ExecutionEventJournal.stream_id.label("stream_id"),
            ExecutionEventJournal.idempotency_key.label("idempotency_key"),
            ExecutionEventJournal.created_at.label("created_at"),
            payload_data["message_id"].as_string().label("message_id"),
            boundary_root.label("assistant_boundary_id_root"),
            boundary_nested.label("assistant_boundary_id_nested"),
            func.coalesce(boundary_root, boundary_nested).label("assistant_boundary_id"),
            group_root.label("recursion_occurrence_group_root"),
            group_nested.label("recursion_occurrence_group_nested"),
            func.coalesce(group_root, group_nested).label("recursion_occurrence_group"),
            index_root.label("recursion_occurrence_index_root"),
            index_nested.label("recursion_occurrence_index_nested"),
            func.coalesce(index_root, index_nested).label("recursion_occurrence_index"),
            payload_data["projection_coverage_receipt"].label("projection_coverage_receipt"),
            payload_data["projection_coverage_receipts"].label("projection_coverage_receipts"),
        )
        .where(
            and_(
                ExecutionEventJournal.execution_id == execution_id,
                ExecutionEventJournal.event_type.in_(_JOURNAL_EVENT_TYPES),
                *selector_conditions,
            )
        )
        .order_by(ExecutionEventJournal.seq.asc())
        .limit(_MAX_JOURNAL_ROWS + 1)
    )
    result = await db.execute(statement)
    rows = [dict(row) for row in result.mappings().all()]
    if len(rows) > _MAX_JOURNAL_ROWS:
        raise AssistantOccurrenceTraceTruncated(
            f"journal identity read exceeded {_MAX_JOURNAL_ROWS} rows"
        )
    return rows


async def _load_chat_identity_rows(
    db: AsyncSession,
    *,
    state: Mapping[str, Any],
    execution_id: UUID,
    selector: Mapping[str, Any],
) -> list[dict[str, Any]]:
    metadata = ChatMessage.message_metadata
    statement = (
        select(
            ChatMessage.message_id.label("message_id"),
            ChatMessage.message_order.label("message_order"),
            ChatMessage.sender_type.label("sender_type"),
            metadata["execution_id"].as_string().label("execution_id"),
            metadata["turn_id"].as_string().label("turn_id"),
            metadata["assistant_boundary_id"].as_string().label("assistant_boundary_id"),
            metadata["recursion_occurrence_group"].as_string().label("recursion_occurrence_group"),
            metadata["recursion_occurrence_index"].as_integer().label("recursion_occurrence_index"),
            metadata["recursion_occurrence_expected_rows"].label("recursion_occurrence_expected_rows"),
        )
        .where(
            ChatMessage.session_id == state["session_id"],
            metadata["execution_id"].as_string() == str(execution_id),
            *_selector_chat_conditions(selector),
        )
        .order_by(ChatMessage.message_order.asc())
        .limit(_MAX_CHAT_ROWS + 1)
    )
    result = await db.execute(statement)
    rows = [dict(row) for row in result.mappings().all()]
    if len(rows) > _MAX_CHAT_ROWS:
        raise AssistantOccurrenceTraceTruncated(
            f"chat identity read exceeded {_MAX_CHAT_ROWS} rows"
        )
    if not rows:
        raise AssistantOccurrenceTraceNotFound("assistant occurrence chat rows not found")
    return rows


def resolve_current_observability_trace_paths(
    *,
    root: str | Path | None = None,
    explicit_paths: Sequence[str | Path] = (),
) -> list[Path]:
    runtime_root = resolve_warning_trace_runtime_root(root)
    state_path = runtime_root / ".kait-runtime" / "start-kait-state.json"
    candidates: list[Path] = [Path(path) for path in explicit_paths]
    if not explicit_paths and state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            state = {}
        logs = state.get("logs") if isinstance(state, Mapping) else {}
        if isinstance(logs, Mapping):
            for key in (
                "engine_observability_trace_run",
                "engine_observability_trace_latest",
            ):
                raw = coerce_optional_text(logs.get(key))
                if raw:
                    candidates.append(Path(raw))
    result: list[Path] = []
    seen: set[tuple[int, int] | str] = set()
    for candidate in resolve_trace_segments(candidates):
        try:
            info = candidate.stat()
            key = (info.st_dev, info.st_ino) if info.st_ino else os.path.normcase(str(candidate.resolve()))
            if key in seen or not candidate.is_file():
                continue
        except OSError:
            continue
        seen.add(key)
        result.append(candidate)
    if result or explicit_paths:
        return result

    pointer_path = runtime_root / ".kait-runtime" / "logs" / "engine-observability.latest.path"
    if pointer_path.is_file():
        try:
            pointed = Path(pointer_path.read_text(encoding="utf-8-sig").strip())
        except OSError:
            pointed = Path()
        pointed_segments = [path for path in resolve_trace_segments([pointed]) if path.is_file()]
        if pointed_segments:
            return pointed_segments
    legacy_latest = runtime_root / ".kait-runtime" / "logs" / "engine-observability.latest.jsonl"
    return [path for path in resolve_trace_segments([legacy_latest]) if path.is_file()]


def _trace_record_matches_selector(
    record: Mapping[str, Any],
    selector: Mapping[str, Any],
) -> bool:
    boundary = coerce_optional_text(selector.get("assistant_boundary_id"))
    if boundary:
        return coerce_optional_text(record.get("assistant_boundary_id")) == boundary
    # Current traces do not claim recursion row occurrence correlation. Those
    # provider/stream stages remain UNKNOWN in the pure classifier.
    return False


def load_trace_identity_records(
    *,
    execution_id: UUID | str,
    selector: Mapping[str, Any],
    trace_paths: Sequence[str | Path],
) -> TraceIdentityAggregate:
    execution_text = str(execution_id)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    matching_record_count = 0
    malformed_candidate_line_count = 0
    source_scans: list[dict[str, Any]] = []
    boundary_text = coerce_optional_text(selector.get("assistant_boundary_id"))
    for path_value in trace_paths:
        path = Path(path_value)
        try:
            before = path.stat()
            captured_end_offset = before.st_size
            lines_scanned = 0
            bytes_scanned = 0
            oversized_lines = 0
            partial_tail_lines = 0
            with path.open("rb") as handle:
                while bytes_scanned < captured_end_offset:
                    raw_line = handle.readline(min(captured_end_offset - bytes_scanned, 4 * 1024 * 1024 + 1))
                    if not raw_line:
                        break
                    bytes_scanned += len(raw_line)
                    lines_scanned += 1
                    if len(raw_line) > 4 * 1024 * 1024:
                        oversized_lines += 1
                        while not raw_line.endswith(b"\n") and bytes_scanned < captured_end_offset:
                            raw_line = handle.readline(min(captured_end_offset - bytes_scanned, 64 * 1024))
                            if not raw_line:
                                break
                            bytes_scanned += len(raw_line)
                        continue
                    if not raw_line.endswith(b"\n"):
                        partial_tail_lines += 1
                    if execution_text.encode() not in raw_line:
                        continue
                    try:
                        line = raw_line.decode("utf-8-sig")
                        record = json.loads(line)
                    except (ValueError, UnicodeError, RecursionError):
                        if boundary_text and boundary_text.encode() in raw_line:
                            malformed_candidate_line_count += 1
                        continue
                    if not isinstance(record, dict):
                        continue
                    if coerce_optional_text(record.get("execution_id")) != execution_text:
                        continue
                    if not _trace_record_matches_selector(record, selector):
                        continue
                    matching_record_count += 1
                    phase = coerce_optional_text(record.get("phase")) or "<none>"
                    event_type = coerce_optional_text(record.get("event_type")) or ""
                    group_key = (phase, event_type)
                    existing = grouped.get(group_key)
                    if existing is None:
                        if len(grouped) >= _MAX_TRACE_GROUPS:
                            raise AssistantOccurrenceTraceTruncated(
                                f"trace phase identity cardinality exceeded {_MAX_TRACE_GROUPS} groups"
                            )
                        compact = {
                            key: record.get(key)
                            for key in _TRACE_IDENTITY_KEYS
                            if record.get(key) is not None
                        }
                        compact.update(
                            {
                                "execution_id": execution_text,
                                **dict(selector),
                                "occurrence_trace_count": 1,
                            }
                        )
                        grouped[group_key] = compact
                    else:
                        existing["occurrence_trace_count"] = (
                            _integer(existing.get("occurrence_trace_count")) or 1
                        ) + 1
                        if record.get("timestamp") is not None:
                            existing["last_timestamp"] = record.get("timestamp")
            after = path.stat()
            source_scans.append(
                {
                    "path": str(path),
                    "captured_end_offset": captured_end_offset,
                    "bytes_scanned": bytes_scanned,
                    "lines_scanned": lines_scanned,
                    "oversized_lines": oversized_lines,
                    "partial_tail_lines": partial_tail_lines,
                    "integrity_scope": "identity_candidates_only_not_full_file_parse",
                    "file_identity_stable": (
                        before.st_ino == after.st_ino
                        and after.st_size >= captured_end_offset
                    ),
                }
            )
        except OSError as exc:
            source_scans.append({"path": str(path), "read_error": type(exc).__name__, "file_identity_stable": False})
    return TraceIdentityAggregate(
        list(grouped.values()),
        matching_record_count=matching_record_count,
        source_scans=source_scans,
        malformed_candidate_line_count=malformed_candidate_line_count,
    )


async def load_assistant_occurrence_trace_receipt(
    db: AsyncSession,
    *,
    execution_id: UUID | str,
    assistant_boundary_id: object | None = None,
    recursion_occurrence_group: object | None = None,
    recursion_occurrence_index: object | None = None,
    expected_user_id: UUID | None = None,
    root: str | Path | None = None,
    trace_paths: Sequence[str | Path] = (),
    studio_local_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load and classify one exact assistant occurrence with bounded reads."""

    normalized_execution_id = UUID(str(execution_id))
    selector = normalize_assistant_occurrence_selector(
        assistant_boundary_id=assistant_boundary_id,
        recursion_occurrence_group=recursion_occurrence_group,
        recursion_occurrence_index=recursion_occurrence_index,
    )
    state = await _load_execution_state(
        db,
        execution_id=normalized_execution_id,
        expected_user_id=expected_user_id,
    )
    journal_rows = await _load_journal_identity_rows(
        db,
        execution_id=normalized_execution_id,
        selector=selector,
    )
    chat_rows = await _load_chat_identity_rows(
        db,
        state=state,
        execution_id=normalized_execution_id,
        selector=selector,
    )
    resolved_trace_paths = resolve_current_observability_trace_paths(
        root=root,
        explicit_paths=trace_paths,
    )
    trace_records = load_trace_identity_records(
        execution_id=normalized_execution_id,
        selector=selector,
        trace_paths=resolved_trace_paths,
    )
    receipt = build_assistant_occurrence_trace_receipt(
        execution_id=str(normalized_execution_id),
        selector=selector,
        trace_records=trace_records,
        journal_rows=[_journal_row_fact(row) for row in journal_rows],
        chat_rows=[_chat_row_fact(row) for row in chat_rows],
        studio_local_receipt=studio_local_receipt,
    )
    receipt["sources"] = {
        "trace_files": [str(path) for path in resolved_trace_paths],
        "trace_scans": trace_records.source_scans,
        "journal_event_types": list(_JOURNAL_EVENT_TYPES),
        "session_id": str(state["session_id"]),
    }
    receipt["limits"].update(
        {
            "max_trace_groups": _MAX_TRACE_GROUPS,
            "trace_matching_rows": trace_records.matching_record_count,
            "trace_compacted_groups": len(trace_records),
            "trace_candidate_malformed_lines": trace_records.malformed_candidate_line_count,
            "max_journal_rows": _MAX_JOURNAL_ROWS,
            "max_chat_rows": _MAX_CHAT_ROWS,
        }
    )
    return receipt


__all__ = [
    "AssistantOccurrenceTraceConflict",
    "AssistantOccurrenceTraceNotFound",
    "AssistantOccurrenceTraceTruncated",
    "TraceIdentityAggregate",
    "load_assistant_occurrence_trace_receipt",
    "load_trace_identity_records",
    "resolve_current_observability_trace_paths",
]
