"""Read-only audit for historical raw-plus-model-projection TOOL rows.

The authority fix prevents new rows from merging raw journal evidence with the
model-facing projection. This auditor identifies historical rows without
mutating chat history, the append-only journal, or search projections.

A row is recovery-eligible only when all of these facts are proven:

* it is an unmarked TOOL/FUNCTION row with at least two content parts;
* the first part is JSON text;
* that JSON is exactly equal, after canonical JSON normalization, to the raw
  ``result`` in a ``recursion_tool_barrier`` journal event for the same
  execution and tool-call occurrence;
* occurrence multiplicity/order is unambiguous; and
* exactly one non-empty text projection part remains after the raw prefix.

Everything else is reported as blocked/ambiguous. There is intentionally no
write/apply mode in this script.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import select, text

from kait_os_main.core.common.tool_content_authority import (
    MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY,
)
from kait_os_main.db_models.database import AsyncSessionLocal, engine
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal

AUDIT_SCHEMA = "kait.tool_content_authority_contamination_audit.v1"
CONFIRMED_CLASSIFICATION = "confirmed_raw_plus_single_text_projection"


def _parse_timestamptz(value: str) -> datetime:
    normalized = str(value or "").strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid ISO-8601 timestamptz: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("timestamp bounds must include an explicit UTC offset")
    return parsed


def _timestamp_bound_report_value(value: datetime | str | None) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    normalized = str(value or "").strip()
    return normalized or None


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _json_sha256(value: Any) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _bounded_preview(value: str, *, max_chars: int = 160) -> str:
    compact = " ".join(str(value or "").split())
    if len(compact) <= max_chars:
        return compact
    return f"{compact[:max_chars]}…"


def _text_part(value: Any) -> str | None:
    if not isinstance(value, dict) or str(value.get("type") or "").strip().lower() != "text":
        return None
    text_value = value.get("text")
    return text_value if isinstance(text_value, str) else None


def _normalize_uuid(value: Any) -> str | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        return str(UUID(normalized))
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class CandidateRow:
    message_id: str
    session_id: str
    execution_id: str | None
    turn_id: str | None
    trace_key: str | None
    message_order: int | None
    timestamp: str | None
    sender_type: str
    tool_call_id: str
    content_part_count: int
    suffix_part_count: int
    suffix_kind: str
    raw_sha256: str | None
    raw_canonical_bytes: int | None
    projection_sha256: str | None
    projection_preview: str | None
    content_sha256: str
    metadata_sha256: str
    parse_error: str | None = None
    classification: str | None = None
    journal_seq: int | None = None
    journal_id: str | None = None
    journal_payload_sha256: str | None = None
    occurrence_index: int | None = None
    occurrence_count: int | None = None

    @property
    def signature(self) -> tuple[str, str] | None:
        if not self.tool_call_id or not self.raw_sha256:
            return None
        return self.tool_call_id, self.raw_sha256

    @property
    def order_key(self) -> tuple[int, str, str]:
        order = self.message_order if isinstance(self.message_order, int) else 2**63 - 1
        return order, self.timestamp or "", self.message_id


@dataclass(frozen=True, slots=True)
class JournalResult:
    journal_id: str
    execution_id: str
    seq: int
    event_type: str
    source: str
    tool_call_id: str
    raw_sha256: str
    raw_canonical_bytes: int
    payload_sha256: str
    created_at: str | None

    @property
    def signature(self) -> tuple[str, str]:
        return self.tool_call_id, self.raw_sha256


def classify_candidate_shape(row: dict[str, Any]) -> CandidateRow:
    metadata = row.get("message_metadata") if isinstance(row.get("message_metadata"), dict) else {}
    content = row.get("content") if isinstance(row.get("content"), list) else []
    first_text = _text_part(content[0]) if content else None
    suffix = content[1:] if len(content) >= 2 else []

    raw_sha256: str | None = None
    raw_canonical_bytes: int | None = None
    parse_error: str | None = None
    if first_text is None:
        parse_error = "first_part_is_not_text"
    else:
        try:
            raw_object = json.loads(first_text)
        except (TypeError, json.JSONDecodeError) as exc:
            parse_error = f"first_part_json_parse_error:{type(exc).__name__}"
        else:
            if not isinstance(raw_object, (dict, list)):
                parse_error = "first_part_json_is_not_object_or_array"
            else:
                canonical_raw = _json_bytes(raw_object)
                raw_sha256 = hashlib.sha256(canonical_raw).hexdigest()
                raw_canonical_bytes = len(canonical_raw)

    suffix_texts = [_text_part(part) for part in suffix]
    if len(suffix) == 1 and suffix_texts[0] is not None and suffix_texts[0].strip():
        suffix_kind = "single_nonempty_text"
    elif suffix and all(text_value is not None for text_value in suffix_texts):
        if any(str(text_value or "").strip() for text_value in suffix_texts):
            suffix_kind = "multiple_text_parts"
        else:
            suffix_kind = "empty_text_parts"
    elif suffix:
        suffix_kind = "rich_or_mixed_parts"
    else:
        suffix_kind = "missing_suffix"

    projection_text = suffix_texts[0] if suffix_kind == "single_nonempty_text" else None
    execution_id = _normalize_uuid(metadata.get("execution_id"))
    timestamp = row.get("timestamp")

    return CandidateRow(
        message_id=str(row.get("message_id") or ""),
        session_id=str(row.get("session_id") or ""),
        execution_id=execution_id,
        turn_id=str(metadata.get("turn_id") or "").strip() or None,
        trace_key=str(metadata.get("trace_key") or "").strip() or None,
        message_order=row.get("message_order") if isinstance(row.get("message_order"), int) else None,
        timestamp=timestamp.isoformat() if hasattr(timestamp, "isoformat") else (str(timestamp) if timestamp else None),
        sender_type=str(row.get("sender_type") or "").strip().lower(),
        tool_call_id=str(row.get("tool_call_id") or "").strip(),
        content_part_count=len(content),
        suffix_part_count=len(suffix),
        suffix_kind=suffix_kind,
        raw_sha256=raw_sha256,
        raw_canonical_bytes=raw_canonical_bytes,
        projection_sha256=_text_sha256(projection_text) if projection_text is not None else None,
        projection_preview=_bounded_preview(projection_text) if projection_text is not None else None,
        content_sha256=_json_sha256(content),
        metadata_sha256=_json_sha256(metadata),
        parse_error=parse_error,
    )


def journal_result_from_row(row: Any) -> JournalResult | None:
    mapping = row if isinstance(row, dict) else row._mapping
    payload = mapping.get("payload") if isinstance(mapping.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if "result" not in data:
        return None
    tool_call_id = str(data.get("tool_call_id") or "").strip()
    if not tool_call_id:
        return None
    raw_result = data.get("result")
    canonical_raw = _json_bytes(raw_result)
    execution_id = _normalize_uuid(mapping.get("execution_id"))
    if execution_id is None:
        return None
    created_at = mapping.get("created_at")
    return JournalResult(
        journal_id=str(mapping.get("journal_id") or ""),
        execution_id=execution_id,
        seq=int(mapping.get("seq")),
        event_type=str(mapping.get("event_type") or ""),
        source=str(mapping.get("source") or ""),
        tool_call_id=tool_call_id,
        raw_sha256=hashlib.sha256(canonical_raw).hexdigest(),
        raw_canonical_bytes=len(canonical_raw),
        payload_sha256=_json_sha256(payload),
        created_at=created_at.isoformat() if hasattr(created_at, "isoformat") else (str(created_at) if created_at else None),
    )


def classify_execution_candidates(
    candidates: Iterable[CandidateRow],
    journals: Iterable[JournalResult],
) -> list[CandidateRow]:
    """Classify one execution using exact raw identity and occurrence order.

    Equal counts for one ``(tool_call_id, raw_sha256)`` signature let repeated
    IDs/results pair by occurrence order. Unequal multiplicity is blocked rather
    than guessed. A final monotonic sequence check rejects cross-signature order
    contradictions.
    """

    candidate_list = sorted(list(candidates), key=lambda item: item.order_key)
    journal_list = sorted(list(journals), key=lambda item: item.seq)
    candidates_by_signature: dict[tuple[str, str], list[CandidateRow]] = defaultdict(list)
    journals_by_signature: dict[tuple[str, str], list[JournalResult]] = defaultdict(list)

    for candidate in candidate_list:
        if candidate.execution_id is None:
            candidate.classification = "missing_or_invalid_execution_id"
        elif candidate.parse_error:
            candidate.classification = candidate.parse_error
        elif not candidate.tool_call_id:
            candidate.classification = "missing_tool_call_id"
        elif candidate.signature is not None:
            candidates_by_signature[candidate.signature].append(candidate)

    for journal in journal_list:
        journals_by_signature[journal.signature].append(journal)

    assigned: list[tuple[CandidateRow, JournalResult]] = []
    for signature, signature_candidates in candidates_by_signature.items():
        signature_journals = journals_by_signature.get(signature, [])
        if not signature_journals:
            for candidate in signature_candidates:
                candidate.classification = "journal_raw_exact_match_missing"
            continue
        if len(signature_candidates) != len(signature_journals):
            for candidate in signature_candidates:
                candidate.classification = "journal_occurrence_multiplicity_ambiguous"
                candidate.occurrence_count = len(signature_journals)
            continue

        occurrence_count = len(signature_candidates)
        for occurrence_index, (candidate, journal) in enumerate(
            zip(signature_candidates, signature_journals, strict=True),
            start=1,
        ):
            candidate.journal_seq = journal.seq
            candidate.journal_id = journal.journal_id
            candidate.journal_payload_sha256 = journal.payload_sha256
            candidate.occurrence_index = occurrence_index
            candidate.occurrence_count = occurrence_count
            assigned.append((candidate, journal))

    ordered_assignments = sorted(assigned, key=lambda pair: pair[0].order_key)
    sequence_values = [journal.seq for _candidate, journal in ordered_assignments]
    order_is_monotonic = all(
        left < right for left, right in zip(sequence_values, sequence_values[1:], strict=False)
    )
    if not order_is_monotonic:
        for candidate, _journal in ordered_assignments:
            candidate.classification = "journal_occurrence_order_conflict"
        return candidate_list

    for candidate, _journal in ordered_assignments:
        if candidate.suffix_kind == "single_nonempty_text":
            candidate.classification = CONFIRMED_CLASSIFICATION
        elif candidate.suffix_kind == "multiple_text_parts":
            candidate.classification = "exact_raw_prefix_but_multiple_text_suffix_parts"
        elif candidate.suffix_kind == "rich_or_mixed_parts":
            candidate.classification = "exact_raw_prefix_but_rich_or_mixed_suffix"
        else:
            candidate.classification = "exact_raw_prefix_but_no_usable_projection_suffix"
    return candidate_list


def _build_candidate_sql(
    *,
    since: datetime | str | None,
    until: datetime | str | None,
    max_candidates: int | None,
) -> tuple[str, dict[str, Any]]:
    predicates = [
        "tool_call_id IS NOT NULL",
        "sender_type IN ('tool', 'function')",
        "COALESCE(message_metadata->>'tool_content_authority', '') <> :authority",
        "jsonb_typeof(content) = 'array'",
        "jsonb_array_length(content) >= 2",
        "content->0->>'type' = 'text'",
        "left(ltrim(content->0->>'text'), 1) IN ('{', '[')",
    ]
    params: dict[str, Any] = {"authority": MODEL_PROJECTION_TOOL_CONTENT_AUTHORITY}
    if since:
        predicates.append('"timestamp" >= :since')
        params["since"] = _parse_timestamptz(since) if isinstance(since, str) else since
    if until:
        predicates.append('"timestamp" < :until')
        params["until"] = _parse_timestamptz(until) if isinstance(until, str) else until

    limit_clause = ""
    if isinstance(max_candidates, int) and max_candidates > 0:
        limit_clause = " LIMIT :max_candidates"
        params["max_candidates"] = max_candidates

    return (
        """
        SELECT message_id, session_id, message_order, "timestamp", sender_type,
               tool_call_id, message_metadata, content
        FROM chat_messages
        WHERE {predicates}
        ORDER BY message_id
        {limit_clause}
        """.format(predicates=" AND ".join(predicates), limit_clause=limit_clause),
        params,
    )


async def _load_candidates(
    *,
    since: datetime | str | None,
    until: datetime | str | None,
    max_candidates: int | None,
    batch_size: int,
) -> list[CandidateRow]:
    sql, params = _build_candidate_sql(since=since, until=until, max_candidates=max_candidates)
    candidates: list[CandidateRow] = []
    async with engine.connect() as connection:
        await connection.execute(text("SET TRANSACTION READ ONLY"))
        result = await connection.stream(text(sql), params)
        async for partition in result.partitions(max(1, batch_size)):
            candidates.extend(classify_candidate_shape(dict(row._mapping)) for row in partition)
        await connection.rollback()
    return candidates


async def _load_journals(
    execution_ids: Iterable[str],
    *,
    execution_chunk_size: int,
) -> list[JournalResult]:
    normalized_ids = sorted({UUID(value) for value in execution_ids if _normalize_uuid(value)})
    journals: list[JournalResult] = []
    async with AsyncSessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        for start in range(0, len(normalized_ids), max(1, execution_chunk_size)):
            chunk = normalized_ids[start : start + max(1, execution_chunk_size)]
            statement = (
                select(
                    ExecutionEventJournal.journal_id,
                    ExecutionEventJournal.execution_id,
                    ExecutionEventJournal.seq,
                    ExecutionEventJournal.event_type,
                    ExecutionEventJournal.source,
                    ExecutionEventJournal.payload,
                    ExecutionEventJournal.created_at,
                )
                .where(
                    ExecutionEventJournal.execution_id.in_(chunk),
                    ExecutionEventJournal.source == "recursion_tool_barrier",
                    ExecutionEventJournal.event_type.in_(("tool_result", "tool_error")),
                )
                .order_by(ExecutionEventJournal.execution_id, ExecutionEventJournal.seq)
            )
            stream = await db.stream(statement)
            async for row in stream:
                journal = journal_result_from_row(row)
                if journal is not None:
                    journals.append(journal)
        await db.rollback()
    return journals


def _row_report(candidate: CandidateRow) -> dict[str, Any]:
    return {key: value for key, value in asdict(candidate).items() if value is not None}


def build_report(
    candidates: list[CandidateRow],
    journals: list[JournalResult],
    *,
    since: datetime | str | None,
    until: datetime | str | None,
    max_candidates: int | None,
) -> dict[str, Any]:
    candidates_by_execution: dict[str, list[CandidateRow]] = defaultdict(list)
    journals_by_execution: dict[str, list[JournalResult]] = defaultdict(list)
    unscoped_candidates: list[CandidateRow] = []

    for candidate in candidates:
        if candidate.execution_id:
            candidates_by_execution[candidate.execution_id].append(candidate)
        else:
            candidate.classification = "missing_or_invalid_execution_id"
            unscoped_candidates.append(candidate)
    for journal in journals:
        journals_by_execution[journal.execution_id].append(journal)

    classified: list[CandidateRow] = list(unscoped_candidates)
    for execution_id, execution_candidates in candidates_by_execution.items():
        classified.extend(
            classify_execution_candidates(
                execution_candidates,
                journals_by_execution.get(execution_id, []),
            )
        )
    classified.sort(key=lambda item: (item.timestamp or "", item.session_id, item.order_key))

    classification_counts = Counter(candidate.classification or "unclassified" for candidate in classified)
    confirmed = [candidate for candidate in classified if candidate.classification == CONFIRMED_CLASSIFICATION]
    blocked = [candidate for candidate in classified if candidate.classification != CONFIRMED_CLASSIFICATION]

    execution_summaries: list[dict[str, Any]] = []
    for execution_id, execution_candidates in sorted(candidates_by_execution.items()):
        counts = Counter(candidate.classification or "unclassified" for candidate in execution_candidates)
        execution_summaries.append(
            {
                "execution_id": execution_id,
                "session_ids": sorted({candidate.session_id for candidate in execution_candidates}),
                "turn_ids": sorted({candidate.turn_id for candidate in execution_candidates if candidate.turn_id}),
                "first_timestamp": min((candidate.timestamp for candidate in execution_candidates if candidate.timestamp), default=None),
                "last_timestamp": max((candidate.timestamp for candidate in execution_candidates if candidate.timestamp), default=None),
                "candidate_count": len(execution_candidates),
                "journal_result_count": len(journals_by_execution.get(execution_id, [])),
                "classification_counts": dict(sorted(counts.items())),
            }
        )

    fingerprint_rows = [
        {
            "message_id": candidate.message_id,
            "classification": candidate.classification,
            "content_sha256": candidate.content_sha256,
            "metadata_sha256": candidate.metadata_sha256,
            "journal_id": candidate.journal_id,
            "journal_seq": candidate.journal_seq,
            "journal_payload_sha256": candidate.journal_payload_sha256,
        }
        for candidate in classified
    ]
    audit_fingerprint = _json_sha256(fingerprint_rows)

    return {
        "schema": AUDIT_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "read_only": True,
        "database_mutations": 0,
        "scope": {
            "since": _timestamp_bound_report_value(since),
            "until": _timestamp_bound_report_value(until),
            "max_candidates": max_candidates,
            "candidate_contract": (
                "unmarked tool/function row; multipart content; first part JSON text; "
                "journal raw exact equality required before recovery eligibility"
            ),
        },
        "summary": {
            "structural_candidate_count": len(classified),
            "candidate_execution_count": len(candidates_by_execution),
            "journal_result_count": len(journals),
            "confirmed_recovery_eligible_count": len(confirmed),
            "confirmed_execution_count": len({candidate.execution_id for candidate in confirmed}),
            "blocked_or_ambiguous_count": len(blocked),
            "classification_counts": dict(sorted(classification_counts.items())),
            "first_candidate_timestamp": min((candidate.timestamp for candidate in classified if candidate.timestamp), default=None),
            "last_candidate_timestamp": max((candidate.timestamp for candidate in classified if candidate.timestamp), default=None),
            "audit_fingerprint": audit_fingerprint,
        },
        "recovery_gate": {
            "eligible_classification": CONFIRMED_CLASSIFICATION,
            "requires_exact_journal_raw_equality": True,
            "requires_execution_and_tool_call_identity": True,
            "requires_occurrence_multiplicity_and_order": True,
            "requires_single_nonempty_text_projection_suffix": True,
            "journal_remains_append_only_owner": True,
            "automatic_repair_allowed_for_blocked_rows": False,
        },
        "execution_summaries": execution_summaries,
        "confirmed_rows": [_row_report(candidate) for candidate in confirmed],
        "blocked_rows": [_row_report(candidate) for candidate in blocked],
    }


async def run_audit(args: argparse.Namespace) -> dict[str, Any]:
    candidates = await _load_candidates(
        since=args.since,
        until=args.until,
        max_candidates=args.max_candidates,
        batch_size=args.batch_size,
    )
    journals = await _load_journals(
        [candidate.execution_id for candidate in candidates if candidate.execution_id],
        execution_chunk_size=args.execution_chunk_size,
    )
    return build_report(
        candidates,
        journals,
        since=args.since,
        until=args.until,
        max_candidates=args.max_candidates,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default=".kait-runtime/tool_content_authority_full_audit_20260721.json",
        help="Local JSON report path. Database state is never changed.",
    )
    parser.add_argument(
        "--since",
        type=_parse_timestamptz,
        default=None,
        help="Optional inclusive ISO-8601 timestamptz lower bound; UTC offset required.",
    )
    parser.add_argument(
        "--until",
        type=_parse_timestamptz,
        default=None,
        help="Optional exclusive ISO-8601 timestamptz upper bound; UTC offset required.",
    )
    parser.add_argument("--max-candidates", type=int, default=None, help="Optional diagnostic cap; omit for full audit.")
    parser.add_argument("--batch-size", type=int, default=250, help="Streaming chat-row partition size.")
    parser.add_argument("--execution-chunk-size", type=int, default=25, help="Journal query execution-ID chunk size.")
    parser.add_argument("--stdout-full", action="store_true", help="Print the complete report in addition to writing it.")
    return parser


def main() -> int:
    args = build_parser().parse_args()

    async def _main() -> dict[str, Any]:
        try:
            return await run_audit(args)
        finally:
            await engine.dispose()

    report = asyncio.run(_main())
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=str),
        encoding="utf-8",
    )
    printable = report if args.stdout_full else {
        "schema": report["schema"],
        "read_only": report["read_only"],
        "output": str(output_path),
        "summary": report["summary"],
        "recovery_gate": report["recovery_gate"],
    }
    print(json.dumps(printable, ensure_ascii=False, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
