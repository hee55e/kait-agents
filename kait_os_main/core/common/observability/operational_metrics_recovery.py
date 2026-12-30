"""MTTR and recovery receipt aggregation over existing incident trace facts.

This internal implementation remains exposed through operational_metrics_receipts,
the single public import seam for operational metric receipts.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from pathlib import Path
from typing import NotRequired, TypedDict

from kait_os_main.core.common.observability.operational_metrics_common import (
    TraceRecord,
    _coerce_bool,
    _coerce_float,
    _coerce_int,
    _is_trace_record,
    _mask_identifier,
    _parse_datetime,
    _rate,
    _record_in_date_scope,
    _record_is_fixture,
    _safe_string_list,
    _safe_text,
    _stats,
    _window_dict,
)
from kait_os_main.core.common.observability.trace_reader import TraceReadStats
from kait_os_main.core.common.observability.warning_trace_clusters import (
    iter_jsonl_trace_records,
    resolve_warning_trace_receipt_timezone,
)
from kait_os_main.utils.text_coercion import coerce_optional_text


class IncidentCorrelation(TypedDict):
    execution_id: str | None
    session_id_masked: str | None
    trace_ids: list[str]
    journal_seq_range: str | None


class IncidentRecord(TypedDict):
    incident_id: str
    incident_class: str
    owner_rule: str
    started_at: str | None
    detected_at: str | None
    mitigation_started_at: str | None
    recovered_at: str | None
    verified_recovered_at: str | None
    mttr_ms: float | None
    time_to_detect_ms: float | None
    time_to_mitigate_ms: float | None
    recovery_strategy: str
    attempt_count: int
    success: bool
    terminal_failure: bool
    retry_attempt_count: int
    retry_eventual_success_count: int
    retry_terminal_failure_count: int
    correlation_refs: IncidentCorrelation
    regression_tests: list[str]
    redaction_checked: bool
    notes: str | None


class RecoverySummary(TypedDict):
    incident_count: int
    recovery_attempt_count: int
    recovery_success_count: int
    recovery_terminal_failure_count: int
    retry_attempt_count: int
    retry_eventual_success_count: int
    retry_terminal_failure_count: int
    recovery_success_rate: float | None
    retry_success_rate: float | None
    mttr_ms: dict[str, float | None]
    time_to_detect_ms: dict[str, float | None]
    time_to_mitigate_ms: dict[str, float | None]
    fixture_excluded_count: int
    malformed_record_count: int


class RecoveryReceipt(TypedDict):
    receipt_type: str
    schema_version: int
    window: dict[str, str | None]
    sources: list[str]
    filters: dict[str, bool]
    summary: RecoverySummary
    incidents: list[IncidentRecord]
    source_integrity: NotRequired[dict[str, int | str]]


class _IncidentAccumulator:
    def __init__(self, incident_id: str) -> None:
        self.incident_id = incident_id
        self.incident_class = "unknown"
        self.owner_rule = "unknown"
        self.started_at: str | None = None
        self.detected_at: str | None = None
        self.mitigation_started_at: str | None = None
        self.recovered_at: str | None = None
        self.verified_recovered_at: str | None = None
        self.recovery_strategy = "none"
        self.attempt_count = 0
        self.success = False
        self.terminal_failure = False
        self.retry_attempt_count = 0
        self.retry_eventual_success_count = 0
        self.retry_terminal_failure_count = 0
        self.execution_id: str | None = None
        self.session_id_masked: str | None = None
        self.trace_ids: list[str] = []
        self.journal_seq_range: str | None = None
        self.regression_tests: list[str] = []
        self.redaction_checked = True
        self.notes: str | None = None

    @staticmethod
    def _min_timestamp(current: str | None, candidate: str | None) -> str | None:
        if not candidate:
            return current
        if current is None or candidate < current:
            return candidate
        return current

    @staticmethod
    def _max_timestamp(current: str | None, candidate: str | None) -> str | None:
        if not candidate:
            return current
        if current is None or candidate > current:
            return candidate
        return current

    def observe(self, record: TraceRecord) -> None:
        incident_class = _safe_text(record.get("incident_class"))
        if incident_class and self.incident_class == "unknown":
            self.incident_class = incident_class
        owner_rule = _safe_text(record.get("owner_rule"))
        if owner_rule and self.owner_rule == "unknown":
            self.owner_rule = owner_rule
        strategy = _safe_text(record.get("recovery_strategy"))
        if strategy and strategy != "none":
            self.recovery_strategy = strategy

        self.started_at = self._min_timestamp(
            self.started_at,
            _safe_text(record.get("started_at")) or _safe_text(record.get("incident_started_at")),
        )
        self.detected_at = self._min_timestamp(self.detected_at, _safe_text(record.get("detected_at")))
        self.mitigation_started_at = self._min_timestamp(
            self.mitigation_started_at,
            _safe_text(record.get("mitigation_started_at")),
        )
        self.recovered_at = self._max_timestamp(self.recovered_at, _safe_text(record.get("recovered_at")))
        self.verified_recovered_at = self._max_timestamp(
            self.verified_recovered_at,
            _safe_text(record.get("verified_recovered_at")),
        )

        timestamp = _safe_text(record.get("timestamp"))
        event = (
            coerce_optional_text(record.get("recovery_event"))
            or coerce_optional_text(record.get("incident_event"))
            or coerce_optional_text(record.get("event"))
            or coerce_optional_text(record.get("trace_event"))
            or coerce_optional_text(record.get("phase"))
            or ""
        ).lower()
        if timestamp:
            if any(marker in event for marker in ("incident_started", "started")):
                self.started_at = self._min_timestamp(self.started_at, timestamp)
            if "detected" in event or "incident_opened" in event:
                self.detected_at = self._min_timestamp(self.detected_at, timestamp)
            if "mitigation_started" in event:
                self.mitigation_started_at = self._min_timestamp(self.mitigation_started_at, timestamp)
            if "verified_recovered" in event or "recovery_verified" in event:
                self.verified_recovered_at = self._max_timestamp(self.verified_recovered_at, timestamp)
            elif "recovered" in event:
                self.recovered_at = self._max_timestamp(self.recovered_at, timestamp)

        attempt_count = _coerce_int(record.get("attempt_count")) or _coerce_int(record.get("recovery_attempt_count"))
        if attempt_count is not None:
            self.attempt_count = max(self.attempt_count, attempt_count)
        if any(marker in event for marker in ("recovery_attempt", "retry_attempted", "retry_attempt")):
            self.attempt_count += 1
        if _coerce_bool(record.get("recovery_attempted")) is True and self.attempt_count <= 0:
            self.attempt_count = 1

        retry_attempt_count = _coerce_int(record.get("retry_attempt_count")) or 0
        if retry_attempt_count:
            self.retry_attempt_count += retry_attempt_count
        if _coerce_bool(record.get("retry_attempted")) is True or "retry_attempt" in event:
            self.retry_attempt_count += 1 if retry_attempt_count <= 0 else 0
        if _coerce_bool(record.get("retry_eventual_success")) is True or "retry_succeeded" in event:
            self.retry_eventual_success_count += 1
        if _coerce_bool(record.get("retry_terminal_failure")) is True or "retry_terminal_failure" in event:
            self.retry_terminal_failure_count += 1

        explicit_success = _coerce_bool(record.get("success"))
        if explicit_success is True and self.verified_recovered_at:
            self.success = True
        if self.verified_recovered_at:
            self.success = True
        if _coerce_bool(record.get("terminal_failure")) is True or "terminal_failure" in event:
            self.terminal_failure = True
        if explicit_success is False and self.attempt_count > 0:
            self.terminal_failure = True

        execution_id = _safe_text(record.get("execution_id"))
        if execution_id and self.execution_id is None:
            self.execution_id = execution_id
        session_id = record.get("session_id") or record.get("session_id_masked")
        if session_id and self.session_id_masked is None:
            self.session_id_masked = _mask_identifier(session_id)
        trace_id = _safe_text(record.get("trace_id")) or _safe_text(record.get("correlation_id"))
        if trace_id and trace_id not in self.trace_ids and len(self.trace_ids) < 8:
            self.trace_ids.append(trace_id)
        journal_seq_range = _safe_text(record.get("journal_seq_range"))
        if journal_seq_range and self.journal_seq_range is None:
            self.journal_seq_range = journal_seq_range
        for test_name in _safe_string_list(record.get("regression_tests")):
            if test_name not in self.regression_tests:
                self.regression_tests.append(test_name)
        notes = _safe_text(record.get("notes")) or _safe_text(record.get("message"))
        if notes and self.notes is None:
            self.notes = notes

    def _duration_ms(self, start_value: str | None, end_value: str | None) -> float | None:
        started = _parse_datetime(start_value)
        ended = _parse_datetime(end_value)
        if started is None or ended is None:
            return None
        duration = (ended - started).total_seconds() * 1000.0
        if duration < 0:
            return None
        return round(duration, 3)

    def to_dict(self) -> IncidentRecord:
        mttr_ms = self._duration_ms(self.detected_at, self.verified_recovered_at)
        return {
            "incident_id": self.incident_id,
            "incident_class": self.incident_class,
            "owner_rule": self.owner_rule,
            "started_at": self.started_at,
            "detected_at": self.detected_at,
            "mitigation_started_at": self.mitigation_started_at,
            "recovered_at": self.recovered_at,
            "verified_recovered_at": self.verified_recovered_at,
            "mttr_ms": mttr_ms,
            "time_to_detect_ms": self._duration_ms(self.started_at, self.detected_at),
            "time_to_mitigate_ms": self._duration_ms(self.detected_at, self.mitigation_started_at),
            "recovery_strategy": self.recovery_strategy,
            "attempt_count": self.attempt_count,
            "success": bool(self.success and self.verified_recovered_at),
            "terminal_failure": bool(self.terminal_failure),
            "retry_attempt_count": self.retry_attempt_count,
            "retry_eventual_success_count": self.retry_eventual_success_count,
            "retry_terminal_failure_count": self.retry_terminal_failure_count,
            "correlation_refs": {
                "execution_id": self.execution_id,
                "session_id_masked": self.session_id_masked,
                "trace_ids": list(self.trace_ids),
                "journal_seq_range": self.journal_seq_range,
            },
            "regression_tests": list(self.regression_tests),
            "redaction_checked": self.redaction_checked,
            "notes": self.notes,
        }


def _is_recovery_incident_record(record: TraceRecord) -> bool:
    if _safe_text(record.get("incident_id")) or _safe_text(record.get("recovery_incident_id")):
        return True
    if any(key in record for key in ("detected_at", "verified_recovered_at", "recovery_strategy", "incident_class")):
        return True
    phase = (coerce_optional_text(record.get("phase")) or "").lower()
    trace_event = (coerce_optional_text(record.get("trace_event")) or "").lower()
    return any(marker in phase or marker in trace_event for marker in ("recovery", "incident", "mttr"))


def _incident_id(record: TraceRecord) -> str | None:
    explicit = _safe_text(record.get("incident_id")) or _safe_text(record.get("recovery_incident_id"))
    if explicit:
        return explicit
    execution_id = _safe_text(record.get("execution_id"))
    incident_class = _safe_text(record.get("incident_class")) or "unknown"
    if execution_id:
        return f"{incident_class}:{execution_id}"
    trace_id = _safe_text(record.get("trace_id")) or _safe_text(record.get("correlation_id"))
    if trace_id:
        return f"{incident_class}:{trace_id}"
    return None


def aggregate_mttr_recovery_records(
    records: Iterable[TraceRecord],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    source_paths: Sequence[str | Path] = (),
) -> RecoveryReceipt:
    """Build MTTR/recovery receipt data from incident lifecycle trace facts."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    fixture_excluded_count = 0
    malformed_record_count = 0
    accumulators: dict[str, _IncidentAccumulator] = {}

    for record in records:
        if not _is_trace_record(record):
            malformed_record_count += 1
            continue
        if not include_fixtures and _record_is_fixture(record):
            fixture_excluded_count += 1
            continue
        if not _record_in_date_scope(record, target_date=receipt_date, receipt_tz=receipt_tz):
            continue
        if not _is_recovery_incident_record(record):
            continue
        incident_id = _incident_id(record)
        if not incident_id:
            malformed_record_count += 1
            continue
        accumulator = accumulators.setdefault(incident_id, _IncidentAccumulator(incident_id))
        accumulator.observe(record)

    incidents = [accumulator.to_dict() for accumulator in accumulators.values()]
    incidents.sort(key=lambda item: (str(item.get("detected_at") or item.get("started_at") or ""), str(item.get("incident_id"))))
    mttr_values = [_coerce_float(incident.get("mttr_ms")) for incident in incidents]
    mttr_values = [value for value in mttr_values if value is not None]
    detect_values = [_coerce_float(incident.get("time_to_detect_ms")) for incident in incidents]
    detect_values = [value for value in detect_values if value is not None]
    mitigate_values = [_coerce_float(incident.get("time_to_mitigate_ms")) for incident in incidents]
    mitigate_values = [value for value in mitigate_values if value is not None]

    recovery_attempt_count = sum(incident["attempt_count"] for incident in incidents)
    recovery_success_count = sum(1 for incident in incidents if incident.get("success") is True)
    recovery_terminal_failure_count = sum(1 for incident in incidents if incident.get("terminal_failure") is True)
    retry_attempt_count = sum(incident["retry_attempt_count"] for incident in incidents)
    retry_eventual_success_count = sum(incident["retry_eventual_success_count"] for incident in incidents)
    retry_terminal_failure_count = sum(incident["retry_terminal_failure_count"] for incident in incidents)

    mttr_stats = _stats(mttr_values)
    mttr_summary = {key: mttr_stats[key] for key in ("p50", "p95", "p99", "avg", "max")}
    detect_stats = _stats(detect_values)
    mitigate_stats = _stats(mitigate_values)
    return {
        "receipt_type": "mttr_recovery",
        "schema_version": 1,
        "window": _window_dict(receipt_date=receipt_date, receipt_tz=receipt_tz),
        "sources": [str(Path(path)) for path in source_paths],
        "filters": {"include_fixtures": include_fixtures},
        "summary": {
            "incident_count": len(incidents),
            "recovery_attempt_count": recovery_attempt_count,
            "recovery_success_count": recovery_success_count,
            "recovery_terminal_failure_count": recovery_terminal_failure_count,
            "retry_attempt_count": retry_attempt_count,
            "retry_eventual_success_count": retry_eventual_success_count,
            "retry_terminal_failure_count": retry_terminal_failure_count,
            "recovery_success_rate": _rate(recovery_success_count, recovery_attempt_count),
            "retry_success_rate": _rate(retry_eventual_success_count, retry_attempt_count),
            "mttr_ms": mttr_summary,
            "time_to_detect_ms": {key: detect_stats[key] for key in ("p50", "p95", "p99", "avg", "max")},
            "time_to_mitigate_ms": {key: mitigate_stats[key] for key in ("p50", "p95", "p99", "avg", "max")},
            "fixture_excluded_count": fixture_excluded_count,
            "malformed_record_count": malformed_record_count,
        },
        "incidents": incidents,
    }


def aggregate_mttr_recovery_files(
    trace_paths: Sequence[str | Path],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
) -> RecoveryReceipt:
    read_stats = TraceReadStats()
    receipt = aggregate_mttr_recovery_records(
        iter_jsonl_trace_records(trace_paths, stats=read_stats),
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        source_paths=trace_paths,
    )
    receipt["source_integrity"] = read_stats.as_dict()
    return receipt


