"""Identity-only assistant occurrence trace receipts over existing owner facts.

This module is a pure derived read model. It does not write journal facts, chat
rows, provider traces, or Studio delivery acknowledgements, and it deliberately
omits transcript/content payloads from its output.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from kait_os_main.utils.text_coercion import coerce_optional_text

_STATUS_OBSERVED = "OBSERVED"
_STATUS_COMMITTED = "COMMITTED"
_STATUS_VERIFIED = "VERIFIED"
_STATUS_MISSING = "MISSING"
_STATUS_AMBIGUOUS = "AMBIGUOUS"
_STATUS_CONFLICT = "CONFLICT"
_STATUS_UNKNOWN = "UNKNOWN"
_STATUS_NOT_APPLICABLE = "NOT_APPLICABLE"
_COVERAGE_SCHEMA = "kait.canonical_turn_projection_coverage.v1"


def _integer(value: object | None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _mapping(value: object | None) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _iter_mappings(value: object, *, max_nodes: int = 5000) -> Iterable[Mapping[str, Any]]:
    """Yield bounded nested mappings without materializing copies."""

    queue: list[object] = [value]
    visited: set[int] = set()
    emitted = 0
    while queue and emitted < max_nodes:
        current = queue.pop(0)
        if isinstance(current, Mapping):
            marker = id(current)
            if marker in visited:
                continue
            visited.add(marker)
            emitted += 1
            yield current
            queue.extend(current.values())
        elif isinstance(current, (list, tuple)):
            queue.extend(current[:500])


def _nested_values(value: object, key: str, *, max_items: int = 100) -> list[object]:
    result: list[object] = []
    for record in _iter_mappings(value):
        if key in record and record[key] is not None:
            result.append(record[key])
            if len(result) >= max_items:
                break
    return result


def _nested_texts(value: object, key: str, *, max_items: int = 100) -> list[str]:
    result: list[str] = []
    for candidate in _nested_values(value, key, max_items=max_items):
        normalized = coerce_optional_text(candidate)
        if normalized is not None and normalized not in result:
            result.append(normalized)
    return result


def _nested_ints(value: object, key: str, *, max_items: int = 100) -> list[int]:
    result: list[int] = []
    for candidate in _nested_values(value, key, max_items=max_items):
        normalized = _integer(candidate)
        if normalized is not None and normalized not in result:
            result.append(normalized)
    return result


def normalize_assistant_occurrence_selector(
    *,
    assistant_boundary_id: object | None = None,
    recursion_occurrence_group: object | None = None,
    recursion_occurrence_index: object | None = None,
) -> dict[str, Any]:
    """Normalize exactly one canonical assistant-occurrence selector family."""

    boundary = coerce_optional_text(assistant_boundary_id)
    group = coerce_optional_text(recursion_occurrence_group)
    index = _integer(recursion_occurrence_index)
    if boundary and group:
        raise ValueError("assistant boundary and recursion occurrence selectors are mutually exclusive")
    if boundary:
        if recursion_occurrence_index is not None:
            raise ValueError("recursion occurrence index requires recursion occurrence group")
        return {"assistant_boundary_id": boundary}
    if group:
        selector: dict[str, Any] = {"recursion_occurrence_group": group}
        if index is not None:
            if index < 0:
                raise ValueError("recursion occurrence index must be non-negative")
            selector["recursion_occurrence_index"] = index
        return selector
    if recursion_occurrence_index is not None:
        raise ValueError("recursion occurrence index requires recursion occurrence group")
    raise ValueError("an assistant boundary or recursion occurrence selector is required")


def _occurrence_kind(selector: Mapping[str, Any]) -> str:
    return "assistant_boundary" if coerce_optional_text(selector.get("assistant_boundary_id")) else "recursion_occurrence"


def _record_execution_matches(record: Mapping[str, Any], execution_id: str) -> bool:
    candidate = coerce_optional_text(record.get("execution_id"))
    return candidate is None or candidate == execution_id


def _record_selector_matches(record: Mapping[str, Any], selector: Mapping[str, Any]) -> bool:
    boundary = coerce_optional_text(selector.get("assistant_boundary_id"))
    if boundary:
        return boundary in _nested_texts(record, "assistant_boundary_id")

    group = coerce_optional_text(selector.get("recursion_occurrence_group"))
    if not group or group not in _nested_texts(record, "recursion_occurrence_group"):
        return False
    index = _integer(selector.get("recursion_occurrence_index"))
    if index is None:
        return True
    return index in _nested_ints(record, "recursion_occurrence_index")


def _identity_only_trace_rows(records: list[Mapping[str, Any]], *, limit: int = 12) -> list[dict[str, Any]]:
    """Project bounded samples from raw or loader-compacted trace groups."""
    result: list[dict[str, Any]] = []
    for record in records[:limit]:
        row = {
            key: record.get(key)
            for key in (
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
                "occurrence_trace_count",
                "last_timestamp",
            )
            if record.get(key) is not None
        }
        result.append(row)
    return result


def _trace_record_weight(record: Mapping[str, Any]) -> int:
    value = _integer(record.get("occurrence_trace_count"))
    return value if value is not None and value > 0 else 1


def _provider_receipts(
    *,
    occurrence_kind: str,
    matching_trace_rows: list[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if occurrence_kind == "recursion_occurrence":
        unknown = {"status": _STATUS_UNKNOWN, "reason": "no_occurrence_specific_provider_binding"}
        return unknown, dict(unknown), dict(unknown)

    invocation_rows: list[Mapping[str, Any]] = []
    transport_rows: list[Mapping[str, Any]] = []
    stream_rows: list[Mapping[str, Any]] = []
    for row in matching_trace_rows:
        phase = (coerce_optional_text(row.get("phase")) or "").lower()
        if phase in {
            "recursion.ai_response.pump_started",
            "conversation.stream_turn.started",
        } or phase.startswith("llm.provider"):
            invocation_rows.append(row)
        if phase.startswith("provider.") and not phase.startswith("provider.concurrency."):
            transport_rows.append(row)
        if phase.startswith(("recursion.ai_response.first_event", "llm.streaming_handler")):
            stream_rows.append(row)
        elif coerce_optional_text(row.get("event_type")) in {
            "thinking",
            "new_paragraph",
            "token_grid_update",
            "reasoning_start",
            "reasoning_end",
        }:
            stream_rows.append(row)

    invocation = {
        "status": _STATUS_OBSERVED if invocation_rows else _STATUS_MISSING,
        "observed_count": sum(_trace_record_weight(row) for row in invocation_rows),
        "evidence": _identity_only_trace_rows(invocation_rows),
    }
    transport = {
        "status": _STATUS_OBSERVED if transport_rows else _STATUS_MISSING,
        "observed_count": sum(_trace_record_weight(row) for row in transport_rows),
        "evidence": _identity_only_trace_rows(transport_rows),
    }
    stream = {
        "status": _STATUS_OBSERVED if stream_rows else _STATUS_MISSING,
        "observed_count": sum(_trace_record_weight(row) for row in stream_rows),
        "evidence": _identity_only_trace_rows(stream_rows),
    }
    if not invocation_rows and transport_rows:
        invocation["status"] = _STATUS_OBSERVED
        invocation["inferred_from"] = "provider_transport_evidence"
    return invocation, transport, stream


def _identity_only_journal_rows(rows: list[Mapping[str, Any]], *, limit: int = 20) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows[:limit]:
        result.append(
            {
                key: row.get(key)
                for key in (
                    "journal_id",
                    "seq",
                    "event_type",
                    "source",
                    "turn_id",
                    "stream_id",
                    "idempotency_key",
                    "created_at",
                )
                if row.get(key) is not None
            }
        )
    return result


def _journal_receipt(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "status": _STATUS_MISSING,
            "row_count": 0,
            "first_seq": None,
            "last_seq": None,
            "evidence": [],
        }
    seqs = sorted(seq for row in rows if (seq := _integer(row.get("seq"))) is not None)
    journal_ids = sorted(
        {
            value
            for row in rows
            if (value := coerce_optional_text(row.get("journal_id"))) is not None
        }
    )
    return {
        "status": _STATUS_COMMITTED,
        "row_count": len(rows),
        "first_seq": seqs[0] if seqs else None,
        "last_seq": seqs[-1] if seqs else None,
        "journal_ids": journal_ids[:20],
        "evidence": _identity_only_journal_rows(rows),
    }


def _normalize_row_identity(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    message_id = coerce_optional_text(value.get("message_id"))
    message_order = _integer(value.get("message_order"))
    if not message_id or message_order is None:
        return None
    return {"message_id": message_id, "message_order": message_order}


def _unique_ordered_row_identities(values: Iterable[object]) -> list[dict[str, Any]]:
    rows: dict[tuple[int, str], dict[str, Any]] = {}
    for value in values:
        normalized = _normalize_row_identity(value)
        if normalized is None:
            continue
        key = (normalized["message_order"], normalized["message_id"])
        rows[key] = normalized
    return [rows[key] for key in sorted(rows)]


def _verified_coverage_receipts(
    journal_rows: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    receipts: list[Mapping[str, Any]] = []
    for row in journal_rows:
        for candidate in _nested_values(row, "projection_coverage_receipt", max_items=20):
            if isinstance(candidate, Mapping):
                receipts.append(candidate)
        for candidate in _nested_values(row, "projection_coverage_receipts", max_items=20):
            if isinstance(candidate, list):
                receipts.extend(item for item in candidate if isinstance(item, Mapping))
    return [
        receipt
        for receipt in receipts
        if receipt.get("schema") == _COVERAGE_SCHEMA
        and receipt.get("coverage_verified") is True
    ]


def _coverage_row_identities(journal_rows: list[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    verified_receipts = _verified_coverage_receipts(journal_rows)
    rows: list[object] = []
    for receipt in verified_receipts:
        persisted_rows = receipt.get("persisted_rows")
        if isinstance(persisted_rows, list):
            rows.extend(persisted_rows)
    return _unique_ordered_row_identities(rows), bool(verified_receipts)


def _terminal_message_coverage_row_identities(
    journal_rows: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[object] = []
    verified_receipts = _verified_coverage_receipts(journal_rows)
    for row in journal_rows:
        payload = _mapping(row.get("payload"))
        data = _mapping(payload.get("data"))
        message_id = coerce_optional_text(data.get("message_id"))
        if not message_id:
            continue
        for receipt in verified_receipts:
            persisted_rows = receipt.get("persisted_rows")
            if not isinstance(persisted_rows, list):
                continue
            rows.extend(
                candidate
                for candidate in persisted_rows
                if isinstance(candidate, Mapping)
                and coerce_optional_text(candidate.get("message_id")) == message_id
            )
    return _unique_ordered_row_identities(rows)


def _chat_row_metadata(row: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("metadata", "message_metadata"):
        candidate = row.get(key)
        if isinstance(candidate, Mapping):
            return candidate
    return {}


def _chat_row_selector_matches(row: Mapping[str, Any], selector: Mapping[str, Any]) -> bool:
    metadata = _chat_row_metadata(row)
    boundary = coerce_optional_text(selector.get("assistant_boundary_id"))
    if boundary:
        return coerce_optional_text(metadata.get("assistant_boundary_id")) == boundary
    group = coerce_optional_text(selector.get("recursion_occurrence_group"))
    if coerce_optional_text(metadata.get("recursion_occurrence_group")) != group:
        return False
    index = _integer(selector.get("recursion_occurrence_index"))
    return index is None or _integer(metadata.get("recursion_occurrence_index")) == index


def _recursion_expected_rows(chat_rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[list[dict[str, Any]]] = []
    for row in chat_rows:
        expected = _chat_row_metadata(row).get("recursion_occurrence_expected_rows")
        if not isinstance(expected, list):
            continue
        normalized = _unique_ordered_row_identities(expected)
        if normalized:
            candidates.append(normalized)
    if not candidates:
        return []
    baseline = candidates[0]
    if any(candidate != baseline for candidate in candidates[1:]):
        return []
    return baseline


def _chat_projection_receipt(
    *,
    occurrence_kind: str,
    all_matching_group_rows: list[Mapping[str, Any]],
    selected_chat_rows: list[Mapping[str, Any]],
    matching_journal_rows: list[Mapping[str, Any]],
) -> dict[str, Any]:
    actual_rows = _unique_ordered_row_identities(selected_chat_rows)
    if occurrence_kind == "recursion_occurrence":
        expected_rows = _recursion_expected_rows(all_matching_group_rows)
        group_actual_rows = _unique_ordered_row_identities(all_matching_group_rows)
        if expected_rows and expected_rows == group_actual_rows:
            return {
                "status": _STATUS_VERIFIED,
                "receipt_source": "recursion_occurrence_expected_rows",
                "message_rows": expected_rows,
                "selected_message_rows": actual_rows,
            }
        if not group_actual_rows:
            return {"status": _STATUS_MISSING, "message_rows": []}
        return {
            "status": _STATUS_CONFLICT if expected_rows else _STATUS_UNKNOWN,
            "reason": "occurrence_row_receipt_mismatch" if expected_rows else "missing_occurrence_row_receipt",
            "message_rows": group_actual_rows,
            "selected_message_rows": actual_rows,
            "expected_message_rows": expected_rows,
        }

    expected_rows, has_verified_coverage = _coverage_row_identities(matching_journal_rows)
    if has_verified_coverage and expected_rows == actual_rows and actual_rows:
        return {
            "status": _STATUS_VERIFIED,
            "receipt_source": "projection_coverage_receipt",
            "coverage_schema": _COVERAGE_SCHEMA,
            "message_rows": actual_rows,
        }
    terminal_message_rows = _terminal_message_coverage_row_identities(
        matching_journal_rows
    )
    if (
        occurrence_kind == "assistant_boundary"
        and has_verified_coverage
        and terminal_message_rows == actual_rows
        and actual_rows
    ):
        return {
            "status": _STATUS_VERIFIED,
            "receipt_source": "terminal_message_projection_coverage_receipt",
            "coverage_schema": _COVERAGE_SCHEMA,
            "message_rows": actual_rows,
        }
    if has_verified_coverage:
        return {
            "status": _STATUS_CONFLICT,
            "reason": "verified_projection_rows_do_not_match_chat_rows",
            "expected_message_rows": expected_rows,
            "message_rows": actual_rows,
        }
    if actual_rows:
        return {
            "status": _STATUS_UNKNOWN,
            "reason": "chat_rows_present_without_verified_projection_receipt",
            "message_rows": actual_rows,
        }
    return {"status": _STATUS_MISSING, "message_rows": []}


def _classification_for_status(status: str) -> str:
    return {
        _STATUS_MISSING: "MISSING_EVIDENCE",
        _STATUS_AMBIGUOUS: "AMBIGUOUS_OCCURRENCE",
        _STATUS_CONFLICT: "CONFLICTING_EVIDENCE",
        _STATUS_UNKNOWN: "UNKNOWN_NOT_FAILED",
    }.get(status, "NOT_APPLICABLE")


def _first_divergence(stages: list[tuple[str, Mapping[str, Any]]]) -> dict[str, Any] | None:
    for stage_name, receipt in stages:
        status = coerce_optional_text(receipt.get("status")) or _STATUS_UNKNOWN
        if status in {
            _STATUS_OBSERVED,
            _STATUS_COMMITTED,
            _STATUS_VERIFIED,
            _STATUS_NOT_APPLICABLE,
        }:
            continue
        return {
            "stage": stage_name,
            "classification": _classification_for_status(status),
            "status": status,
        }
    return None


def build_assistant_occurrence_trace_receipt(
    *,
    execution_id: object,
    selector: Mapping[str, Any],
    trace_records: Iterable[Mapping[str, Any]],
    journal_rows: Iterable[Mapping[str, Any]],
    chat_rows: Iterable[Mapping[str, Any]],
    studio_local_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one compact identity-only cross-layer assistant occurrence receipt."""

    normalized_execution_id = coerce_optional_text(execution_id)
    if not normalized_execution_id:
        raise ValueError("execution_id is required")
    normalized_selector = normalize_assistant_occurrence_selector(
        assistant_boundary_id=selector.get("assistant_boundary_id"),
        recursion_occurrence_group=selector.get("recursion_occurrence_group"),
        recursion_occurrence_index=selector.get("recursion_occurrence_index"),
    )
    occurrence_kind = _occurrence_kind(normalized_selector)

    trace_candidates = [
        record
        for record in trace_records
        if isinstance(record, Mapping)
        and _record_execution_matches(record, normalized_execution_id)
        and _record_selector_matches(record, normalized_selector)
    ]
    journal_candidates = [
        row
        for row in journal_rows
        if isinstance(row, Mapping)
        and _record_execution_matches(row, normalized_execution_id)
        and _record_selector_matches(row, normalized_selector)
    ]
    all_chat_candidates = [
        row
        for row in chat_rows
        if isinstance(row, Mapping)
        and coerce_optional_text(_chat_row_metadata(row).get("execution_id")) in {None, normalized_execution_id}
    ]
    selected_chat_candidates = [
        row for row in all_chat_candidates if _chat_row_selector_matches(row, normalized_selector)
    ]
    if occurrence_kind == "recursion_occurrence":
        group_selector = {
            "recursion_occurrence_group": normalized_selector["recursion_occurrence_group"]
        }
        all_matching_group_rows = [
            row for row in all_chat_candidates if _chat_row_selector_matches(row, group_selector)
        ]
    else:
        all_matching_group_rows = selected_chat_candidates

    provider_invocation, provider_transport, stream = _provider_receipts(
        occurrence_kind=occurrence_kind,
        matching_trace_rows=trace_candidates,
    )
    journal = _journal_receipt(journal_candidates)
    chat_projection = _chat_projection_receipt(
        occurrence_kind=occurrence_kind,
        all_matching_group_rows=all_matching_group_rows,
        selected_chat_rows=selected_chat_candidates,
        matching_journal_rows=journal_candidates,
    )
    if studio_local_receipt is None:
        studio_delivery: dict[str, Any] = {
            "status": _STATUS_UNKNOWN,
            "reason": "no_client_local_receipt_supplied",
        }
    else:
        studio_status = coerce_optional_text(studio_local_receipt.get("status")) or _STATUS_UNKNOWN
        studio_delivery = {
            "status": studio_status,
            "first_event_id": coerce_optional_text(studio_local_receipt.get("first_event_id")),
            "last_event_id": coerce_optional_text(studio_local_receipt.get("last_event_id")),
            "last_journal_seq": _integer(studio_local_receipt.get("last_journal_seq")),
            "terminal_event_seen": studio_local_receipt.get("terminal_event_seen") is True,
            "terminal_finalized": studio_local_receipt.get("terminal_finalized") is True,
            "event_count": _integer(studio_local_receipt.get("event_count")),
        }

    stages = [
        ("provider_invocation", provider_invocation),
        ("provider_transport", provider_transport),
        ("stream", stream),
        ("journal", journal),
        ("chat_projection", chat_projection),
        ("studio_delivery", studio_delivery),
    ]
    return {
        "receipt_type": "assistant_occurrence_trace",
        "schema_version": 1,
        "execution_id": normalized_execution_id,
        "selector": dict(normalized_selector),
        "occurrence_kind": occurrence_kind,
        "provider_invocation": provider_invocation,
        "provider_transport": provider_transport,
        "stream": stream,
        "journal": journal,
        "chat_projection": chat_projection,
        "studio_delivery": studio_delivery,
        "first_divergence": _first_divergence(stages),
        "limits": {
            "trace_evidence_rows": 12,
            "journal_evidence_rows": 20,
            "content_included": False,
        },
    }


__all__ = [
    "build_assistant_occurrence_trace_receipt",
    "normalize_assistant_occurrence_selector",
]
