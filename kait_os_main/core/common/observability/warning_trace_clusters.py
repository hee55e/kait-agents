"""Aggregate warning/problem trace clusters into daily diagnostic receipts.

This module consumes existing append-only JSONL traces. It does not introduce a
new storage authority; callers can write the returned Markdown to an operations
folder when they want a human-readable daily receipt.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kait_os_main.core.common.observability.trace_reader import (
    resolve_trace_segments,
    TraceReadStats,
    iter_trace_records,
    source_integrity_summary,
)
from kait_os_main.utils.text_coercion import coerce_optional_text


@dataclass(slots=True)
class WarningTraceCluster:
    """One repeated warning/error cluster keyed by phase + operation."""

    phase: str
    operation: str
    count: int = 0
    trace_events: Counter[str] = field(default_factory=Counter)
    error_categories: Counter[str] = field(default_factory=Counter)
    statuses: Counter[str] = field(default_factory=Counter)
    levels: Counter[str] = field(default_factory=Counter)
    providers: Counter[str] = field(default_factory=Counter)
    process_names: Counter[str] = field(default_factory=Counter)
    limits: Counter[str] = field(default_factory=Counter)
    performance_budgets: Counter[str] = field(default_factory=Counter)
    tool_actions: Counter[str] = field(default_factory=Counter)
    dispatch_occupancy_classes: Counter[str] = field(default_factory=Counter)
    durations_ms: list[float] = field(default_factory=list)
    max_pending_after: int | None = None
    max_active_after: int | None = None
    first_seen: str | None = None
    last_seen: str | None = None

    def observe(self, record: Mapping[str, Any]) -> None:
        self.count += 1
        timestamp = coerce_optional_text(record.get("timestamp"))
        if timestamp:
            if self.first_seen is None or timestamp < self.first_seen:
                self.first_seen = timestamp
            if self.last_seen is None or timestamp > self.last_seen:
                self.last_seen = timestamp

        for key, counter in (
            ("trace_event", self.trace_events),
            ("error_category", self.error_categories),
            ("status", self.statuses),
            ("level", self.levels),
            ("provider", self.providers),
            ("process_name", self.process_names),
            ("limit", self.limits),
        ):
            value = coerce_optional_text(record.get(key))
            if value:
                counter[value] += 1

        budget = coerce_optional_text(record.get("performance_budget_name")) or coerce_optional_text(
            record.get("performance_budget")
        )
        if budget:
            self.performance_budgets[budget] += 1

        tool_action = coerce_optional_text(record.get("tool_action"))
        if tool_action:
            self.tool_actions[tool_action] += 1

        dispatch_occupancy_class = coerce_optional_text(record.get("dispatch_occupancy_class"))
        if dispatch_occupancy_class:
            self.dispatch_occupancy_classes[dispatch_occupancy_class] += 1

        duration = _coerce_float(record.get("duration_ms"))
        if duration is not None:
            self.durations_ms.append(duration)

        pending_after = _coerce_int(record.get("pending_after"))
        if pending_after is not None:
            self.max_pending_after = max(self.max_pending_after or 0, pending_after)
        active_after = _coerce_int(record.get("active_after"))
        if active_after is not None:
            self.max_active_after = max(self.max_active_after or 0, active_after)

    @property
    def max_duration_ms(self) -> float | None:
        if not self.durations_ms:
            return None
        return max(self.durations_ms)

    @property
    def average_duration_ms(self) -> float | None:
        if not self.durations_ms:
            return None
        return sum(self.durations_ms) / len(self.durations_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "operation": self.operation,
            "count": self.count,
            "trace_events": dict(self.trace_events),
            "error_categories": dict(self.error_categories),
            "statuses": dict(self.statuses),
            "tool_actions": dict(self.tool_actions),
            "dispatch_occupancy_classes": dict(self.dispatch_occupancy_classes),
            "levels": dict(self.levels),
            "providers": dict(self.providers),
            "process_names": dict(self.process_names),
            "limits": dict(self.limits),
            "performance_budgets": dict(self.performance_budgets),
            "max_pending_after": self.max_pending_after,
            "max_active_after": self.max_active_after,
            "max_duration_ms": _round_or_none(self.max_duration_ms),
            "average_duration_ms": _round_or_none(self.average_duration_ms),
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
        }


_FALSEY_PATH_VALUES = {"", "0", "false", "off", "none", "disabled", "no"}
_TRACE_FILE_ENV_NAMES = (
    "KAIT_ENGINE_PROBLEM_TRACE_FILE",
    "KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE",
    "KAIT_ENGINE_OBSERVABILITY_TRACE_FILE",
    "KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE",
)
_RUNTIME_TRACE_PATTERNS = ("engine-problems-*.jsonl", "engine-observability-*.jsonl")
_DEFAULT_RECEIPT_TIMEZONE = "UTC"
_DEFAULT_PROVIDER_LEASE_HOLD_WARNING_MS = 30000.0
_DEFAULT_PROVIDER_QUEUE_WAIT_WARNING_MS = 1000.0
_FIXTURE_PHASE_PREFIXES = ("test_",)
_FIXTURE_OPERATIONS = {"probe_tool", "failing_filter", "slow_filter"}
# Known synthetic validation/workbench phase+operation pairs that can leak into
# runtime traces when local validation is executed against the live tool gate.
# Keep this as receipt hygiene only: the receipt remains a derived read model
# and does not mutate the append-only trace authority.
_FIXTURE_PHASE_OPERATIONS = {
    ("tool_approval_policy", "calc_add"),
    ("tool_handler_dispatch", "sleepy_tool"),
}
_FIXTURE_KEY_MARKERS = ("acct_same", "acct_trace_lease")

_LATENCY_MIRROR_MAX_SKEW_SECONDS = 1.0


def _round_or_none(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 3)


def _coerce_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_warning_trace_receipt_timezone(timezone_name: str | None = None) -> tzinfo:
    """Resolve the timezone used for daily receipt date boundaries."""

    raw_name = (
        coerce_optional_text(timezone_name)
        or coerce_optional_text(os.getenv("KAIT_WARNING_TRACE_RECEIPT_TIMEZONE"))
        or _DEFAULT_RECEIPT_TIMEZONE
    )
    if raw_name.upper() in {"UTC", "Z"}:
        return UTC
    try:
        return ZoneInfo(raw_name)
    except ZoneInfoNotFoundError:
        return UTC


def resolve_warning_trace_lease_hold_threshold_ms(raw_value: float | str | None = None) -> float:
    if raw_value is None:
        raw_value = os.getenv("KAIT_PROVIDER_STREAM_LEASE_HOLD_WARNING_MS")
    if raw_value is None or raw_value == "":
        return _DEFAULT_PROVIDER_LEASE_HOLD_WARNING_MS
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return _DEFAULT_PROVIDER_LEASE_HOLD_WARNING_MS
    return max(0.0, value)


def resolve_warning_trace_provider_queue_wait_threshold_ms(raw_value: float | str | None = None) -> float:
    if raw_value is None:
        raw_value = os.getenv("KAIT_PROVIDER_CONCURRENCY_WAIT_WARNING_MS")
    if raw_value is None or raw_value == "":
        return _DEFAULT_PROVIDER_QUEUE_WAIT_WARNING_MS
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return _DEFAULT_PROVIDER_QUEUE_WAIT_WARNING_MS
    return max(0.0, value)


def _parse_timestamp_date(value: Any, *, receipt_tz: tzinfo | None = None) -> date | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if receipt_tz is not None:
        parsed = parsed.astimezone(receipt_tz)
    return parsed.date()


def _parse_timestamp_datetime(value: Any) -> datetime | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _record_matches_receipt_scope(record: Mapping[str, Any]) -> bool:
    trace_event = coerce_optional_text(record.get("trace_event"))
    if trace_event == "latency_bottleneck":
        return True
    if coerce_optional_text(record.get("error_category")):
        return True
    return False


def _record_phase(record: Mapping[str, Any]) -> str:
    return (
        coerce_optional_text(record.get("bottleneck_phase"))
        or coerce_optional_text(record.get("phase"))
        or "unknown"
    )


def _record_operation(record: Mapping[str, Any]) -> str:
    return (
        coerce_optional_text(record.get("operation"))
        or coerce_optional_text(record.get("event_type"))
        or coerce_optional_text(record.get("trace_event"))
        or "unknown"
    )


def iter_jsonl_trace_records(
    paths: Iterable[str | Path], *, stats: TraceReadStats | None = None,
) -> Iterable[dict[str, Any]]:
    """Compatibility facade; user-facing builders must project read integrity."""
    return iter_trace_records(paths, stats=stats if stats is not None else TraceReadStats())


def aggregate_warning_trace_clusters(
    records: Iterable[Mapping[str, Any]],
    *,
    target_date: date | None = None,
    receipt_timezone: tzinfo | None = None,
    include_fixtures: bool = False,
    lease_hold_warning_ms: float | str | None = None,
    provider_queue_wait_warning_ms: float | str | None = None,
) -> list[dict[str, Any]]:
    """Aggregate latency/error warning records by phase and operation.

    Latency bottlenecks are intentionally mirrored into both the engine problem
    trace and the observability trace.  The receipt is a daily read model over
    those sources, so it de-duplicates mirrored latency rows before counting a
    cluster while merging richer fields such as provider limit/pending metadata.
    """

    eligible_records: list[Mapping[str, Any]] = []
    date_scoped_records: list[Mapping[str, Any]] = []
    lease_pairing_records: list[Mapping[str, Any]] = []
    pairing_dates = {target_date, target_date - timedelta(days=1)} if target_date is not None else None
    for record in records:
        if not include_fixtures and _record_is_fixture(record):
            continue
        eligible_records.append(record)
        if target_date is None:
            date_scoped_records.append(record)
            lease_pairing_records.append(record)
            continue
        record_date = _parse_timestamp_date(record.get("timestamp"), receipt_tz=receipt_timezone)
        if record_date == target_date:
            date_scoped_records.append(record)
        if record_date in pairing_dates:
            lease_pairing_records.append(record)

    receipt_scoped_records = date_scoped_records if target_date is not None else eligible_records
    matched_records: list[Mapping[str, Any]] = []
    identity_latency_records: dict[
        tuple[Any, ...],
        dict[str, list[tuple[datetime, dict[str, Any]]]],
    ] = {}
    generic_latency_records: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add_matched_record(record: Mapping[str, Any]) -> None:
        identity_key = _latency_mirror_pairing_key(record)
        source = _latency_mirror_source(record)
        timestamp = _parse_timestamp_datetime(record.get("timestamp"))
        if identity_key is not None and source is not None and timestamp is not None:
            source_records = identity_latency_records.setdefault(
                identity_key,
                {"problem": [], "observability": []},
            )
            opposite_source = "observability" if source == "problem" else "problem"
            opposite_records = source_records[opposite_source]
            nearest_index: int | None = None
            nearest_skew_seconds: float | None = None
            for index, (candidate_timestamp, candidate) in enumerate(opposite_records):
                if not _latency_mirror_identities_compatible(candidate, record):
                    continue
                skew_seconds = abs((timestamp - candidate_timestamp).total_seconds())
                if skew_seconds > _LATENCY_MIRROR_MAX_SKEW_SECONDS:
                    continue
                if nearest_skew_seconds is None or skew_seconds < nearest_skew_seconds:
                    nearest_index = index
                    nearest_skew_seconds = skew_seconds
            if nearest_index is not None:
                _, existing = opposite_records.pop(nearest_index)
                _merge_trace_record_fields(existing, record)
                return

            merged = dict(record)
            source_records[source].append((timestamp, merged))
            matched_records.append(merged)
            return

        dedupe_key = _latency_mirror_dedupe_key(record)
        if dedupe_key is None:
            matched_records.append(record)
            return
        existing = generic_latency_records.get(dedupe_key)
        if existing is None:
            merged = dict(record)
            generic_latency_records[dedupe_key] = merged
            matched_records.append(merged)
        else:
            _merge_trace_record_fields(existing, record)

    for record in receipt_scoped_records:
        if _record_matches_receipt_scope(record):
            add_matched_record(record)
    for record in derive_provider_queue_wait_records(
        receipt_scoped_records,
        warning_threshold_ms=resolve_warning_trace_provider_queue_wait_threshold_ms(provider_queue_wait_warning_ms),
    ):
        add_matched_record(record)
    for record in derive_provider_lease_hold_records(
        lease_pairing_records,
        warning_threshold_ms=resolve_warning_trace_lease_hold_threshold_ms(lease_hold_warning_ms),
    ):
        if target_date is not None:
            record_date = _parse_timestamp_date(record.get("timestamp"), receipt_tz=receipt_timezone)
            if record_date != target_date:
                continue
        add_matched_record(record)

    clusters: dict[tuple[str, str], WarningTraceCluster] = {}
    for record in matched_records:
        key = (_record_phase(record), _record_operation(record))
        cluster = clusters.get(key)
        if cluster is None:
            cluster = WarningTraceCluster(phase=key[0], operation=key[1])
            clusters[key] = cluster
        cluster.observe(record)

    return [
        cluster.to_dict()
        for cluster in sorted(
            clusters.values(),
            key=lambda item: (-item.count, item.phase, item.operation),
        )
    ]


def _record_is_fixture(record: Mapping[str, Any]) -> bool:
    phase = (coerce_optional_text(record.get("bottleneck_phase")) or coerce_optional_text(record.get("phase")) or "").lower()
    operation = (coerce_optional_text(record.get("operation")) or "").lower()
    key = (coerce_optional_text(record.get("key")) or "").lower()
    if any(phase.startswith(prefix) for prefix in _FIXTURE_PHASE_PREFIXES):
        return True
    if operation in _FIXTURE_OPERATIONS:
        return True
    if (phase, operation) in _FIXTURE_PHASE_OPERATIONS:
        return True
    return any(marker in key for marker in _FIXTURE_KEY_MARKERS)


def _provider_concurrency_identity(record: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        coerce_optional_text(record.get("provider")) or "unknown",
        coerce_optional_text(record.get("operation")) or "unknown",
        coerce_optional_text(record.get("key")) or "unknown",
    )


def derive_provider_queue_wait_records(
    records: Iterable[Mapping[str, Any]],
    *,
    warning_threshold_ms: float | None = None,
) -> list[dict[str, Any]]:
    threshold_ms = (
        _DEFAULT_PROVIDER_QUEUE_WAIT_WARNING_MS
        if warning_threshold_ms is None
        else max(0.0, float(warning_threshold_ms))
    )
    derived: list[dict[str, Any]] = []

    for record in records:
        if coerce_optional_text(record.get("phase")) != "provider.concurrency.acquired":
            continue
        queue_wait_seconds = _coerce_float(record.get("queue_wait_seconds"))
        if queue_wait_seconds is None:
            continue
        duration_ms = max(0.0, queue_wait_seconds * 1000)
        if duration_ms < threshold_ms:
            continue

        derived.append(
            {
                "timestamp": coerce_optional_text(record.get("timestamp")),
                "trace_event": "latency_bottleneck",
                "phase": "provider_concurrency_gate",
                "operation": coerce_optional_text(record.get("operation")) or "unknown",
                "status": "warning",
                "duration_ms": round(duration_ms, 3),
                "warning_threshold_ms": round(threshold_ms, 3),
                "latency_severity": "warning",
                "provider": coerce_optional_text(record.get("provider")) or "unknown",
                "key": coerce_optional_text(record.get("key")),
                "limit": coerce_optional_text(record.get("limit")),
                "active_after": coerce_optional_text(record.get("active_after")),
                "pending_after": coerce_optional_text(record.get("pending_after")),
                "process_name": coerce_optional_text(record.get("process_name")),
                "lease_id": coerce_optional_text(record.get("lease_id")),
                "queue_wait_seconds": round(queue_wait_seconds, 4),
                "provider_queue_wait_ms": round(duration_ms, 3),
            }
        )
    return derived


def derive_provider_lease_hold_records(
    records: Iterable[Mapping[str, Any]],
    *,
    warning_threshold_ms: float | None = None,
) -> list[dict[str, Any]]:
    """Derive slow provider lease-hold facts from acquired/released trace pairs.

    New traces include ``lease_id`` and pair exactly. Legacy traces are paired by
    FIFO within the same provider/operation/key bucket.
    """

    threshold_ms = _DEFAULT_PROVIDER_LEASE_HOLD_WARNING_MS if warning_threshold_ms is None else max(0.0, float(warning_threshold_ms))
    fifo_acquired: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    exact_acquired: dict[str, Mapping[str, Any]] = {}
    derived: list[dict[str, Any]] = []

    for record in records:
        phase = coerce_optional_text(record.get("phase"))
        if phase not in {"provider.concurrency.acquired", "provider.concurrency.released"}:
            continue
        lease_id = coerce_optional_text(record.get("lease_id"))
        if phase == "provider.concurrency.acquired":
            if lease_id:
                exact_acquired[lease_id] = record
            else:
                fifo_acquired.setdefault(_provider_concurrency_identity(record), []).append(record)
            continue

        acquired: Mapping[str, Any] | None = None
        pairing = "unknown"
        if lease_id:
            acquired = exact_acquired.pop(lease_id, None)
            pairing = "lease_id"
        if acquired is None:
            bucket = fifo_acquired.get(_provider_concurrency_identity(record)) or []
            if bucket:
                acquired = bucket.pop(0)
                pairing = "fifo_legacy"
        if acquired is None:
            continue

        acquired_at = _parse_timestamp_datetime(acquired.get("timestamp"))
        released_at = _parse_timestamp_datetime(record.get("timestamp"))
        if acquired_at is None or released_at is None:
            continue
        duration_ms = max(0.0, (released_at - acquired_at).total_seconds() * 1000)
        if duration_ms < threshold_ms:
            continue

        provider = coerce_optional_text(record.get("provider")) or coerce_optional_text(acquired.get("provider")) or "unknown"
        operation = coerce_optional_text(record.get("operation")) or coerce_optional_text(acquired.get("operation")) or "unknown"
        derived_record: dict[str, Any] = {
            "timestamp": coerce_optional_text(record.get("timestamp")) or coerce_optional_text(acquired.get("timestamp")),
            "trace_event": "latency_bottleneck",
            "phase": "provider_stream_lease_hold",
            "operation": operation,
            "status": "warning",
            "duration_ms": round(duration_ms, 3),
            "warning_threshold_ms": round(threshold_ms, 3),
            "latency_severity": "warning",
            "provider": provider,
            "key": coerce_optional_text(record.get("key")) or coerce_optional_text(acquired.get("key")),
            "limit": coerce_optional_text(record.get("limit")) or coerce_optional_text(acquired.get("limit")),
            "active_after": coerce_optional_text(record.get("active_after")),
            "pending_after": coerce_optional_text(record.get("pending_after")),
            "process_name": coerce_optional_text(record.get("process_name")) or coerce_optional_text(acquired.get("process_name")),
            "lease_id": lease_id,
            "lease_hold_pairing": pairing,
            "acquired_at": acquired_at.isoformat(),
            "released_at": released_at.isoformat(),
        }
        derived.append(derived_record)
    return derived


def _timestamp_second(value: Any, *, receipt_tz: tzinfo | None = None) -> str | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if receipt_tz is not None:
        parsed = parsed.astimezone(receipt_tz)
    return parsed.replace(microsecond=0).isoformat()


def _latency_mirror_source(record: Mapping[str, Any]) -> str | None:
    phase = coerce_optional_text(record.get("phase"))
    if phase == "latency_probe" and coerce_optional_text(record.get("bottleneck_phase")):
        return "observability"
    if coerce_optional_text(record.get("logger")) or coerce_optional_text(record.get("level")):
        return "problem"
    return None


def _latency_mirror_pairing_key(record: Mapping[str, Any]) -> tuple[Any, ...] | None:
    if coerce_optional_text(record.get("trace_event")) != "latency_bottleneck":
        return None
    duration = _coerce_float(record.get("duration_ms"))
    stable_identity_fields = ("run_id", "pid", "execution_id", "session_id")
    if duration is None or not any(coerce_optional_text(record.get(field_name)) for field_name in stable_identity_fields):
        return None
    return (
        "latency_bottleneck",
        _record_phase(record),
        _record_operation(record),
        round(duration, 3),
    )


def _latency_mirror_identities_compatible(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> bool:
    shared_stable_identity = False
    for field_name in ("run_id", "pid", "execution_id", "session_id"):
        left_value = coerce_optional_text(left.get(field_name))
        right_value = coerce_optional_text(right.get(field_name))
        if left_value is None or right_value is None:
            continue
        if left_value != right_value:
            return False
        shared_stable_identity = True

    if not shared_stable_identity:
        return False

    for field_name in (
        "provider",
        "process_name",
        "tool_action",
        "performance_budget_name",
        "performance_budget",
    ):
        left_value = coerce_optional_text(left.get(field_name))
        right_value = coerce_optional_text(right.get(field_name))
        if left_value is not None and right_value is not None and left_value != right_value:
            return False
    return True


def _latency_mirror_dedupe_key(record: Mapping[str, Any]) -> tuple[Any, ...] | None:
    if coerce_optional_text(record.get("trace_event")) != "latency_bottleneck":
        return None
    duration = _coerce_float(record.get("duration_ms"))
    timestamp_second = _timestamp_second(record.get("timestamp"))
    if duration is None or timestamp_second is None:
        return None
    return (
        "latency_bottleneck",
        timestamp_second,
        _record_phase(record),
        _record_operation(record),
        coerce_optional_text(record.get("provider")) or "",
        round(duration, 3),
    )


def _merge_trace_record_fields(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    for key, value in source.items():
        if value is None or value == "":
            continue
        existing = target.get(key)
        if existing is None or existing == "":
            target[key] = value


def _timezone_display_name(receipt_tz: tzinfo) -> str:
    return getattr(receipt_tz, "key", None) or str(receipt_tz)


def _normalize_trace_file_path(raw_path: str | os.PathLike[str] | None) -> Path | None:
    if raw_path is None:
        return None
    text = str(raw_path).strip().strip('"')
    if text.lower() in _FALSEY_PATH_VALUES:
        return None
    return Path(text) if text else None


def _resolve_trace_pointer(pointer_path: Path) -> Path | None:
    try:
        raw_target = pointer_path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    target = _normalize_trace_file_path(raw_target)
    if target is None:
        return None
    if not target.is_absolute():
        target = pointer_path.parent / target
    return target


def _dedupe_paths(paths: Iterable[Path]) -> list[Path]:
    ordered: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = os.path.normcase(str(path.absolute()))
        if key in seen:
            continue
        seen.add(key)
        ordered.append(path)
    return ordered


def resolve_warning_trace_runtime_root(root: str | Path | None = None) -> Path:
    """Resolve the KAIT root used for runtime logs and receipt output."""

    explicit = _normalize_trace_file_path(root) or _normalize_trace_file_path(os.getenv("KAIT_ROOT"))
    if explicit is not None:
        return explicit

    current = Path.cwd()
    for candidate in (current, *current.parents):
        if (candidate / ".kait-runtime").exists() or (candidate / "KAIT DOCS").exists():
            return candidate
    return current


def _path_mtime_receipt_date(path: Path, receipt_tz: tzinfo) -> date | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=receipt_tz).date()
    except OSError:
        return None


def _collect_env_trace_files() -> list[Path]:
    run_paths: list[Path] = []
    latest_paths: list[Path] = []
    for env_name in _TRACE_FILE_ENV_NAMES:
        path = _normalize_trace_file_path(os.getenv(env_name))
        if path is None:
            continue
        if env_name.endswith("_RUN_FILE"):
            run_paths.append(path)
        else:
            latest_paths.append(path)
    if run_paths:
        return _dedupe_paths(run_paths)
    return _dedupe_paths(latest_paths)


def resolve_default_warning_trace_files(
    *,
    root: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
) -> list[Path]:
    """Resolve runtime JSONL traces for the daily receipt automation.

    Run-specific JSONL files are the physical trace authority. Environment-owned
    run paths are preferred; when they are unavailable, launcher-owned
    ``*.latest.path`` pointers resolve the current run without requiring a second
    mirrored JSONL file. When a receipt date is known, run files whose mtime falls
    on that date or the following date are included so an after-midnight job can
    still cover the previous operational day.
    """

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    runtime_root = resolve_warning_trace_runtime_root(root)
    logs_dir = runtime_root / ".kait-runtime" / "logs"

    dated_run_files: list[Path] = []
    if receipt_date is not None and logs_dir.exists():
        accepted_mtime_dates = {receipt_date, receipt_date + timedelta(days=1)}
        for pattern in _RUNTIME_TRACE_PATTERNS:
            for path in sorted(logs_dir.glob(pattern)):
                if path.name.endswith("latest.jsonl"):
                    continue
                if _path_mtime_receipt_date(path, receipt_tz) in accepted_mtime_dates:
                    dated_run_files.append(path)

    if dated_run_files:
        return _dedupe_paths(dated_run_files)

    env_paths = [path for path in resolve_trace_segments(_collect_env_trace_files()) if path.exists()]
    if env_paths:
        return env_paths

    pointer_candidates = [
        logs_dir / "engine-problems.latest.path",
        logs_dir / "engine-observability.latest.path",
    ]
    pointed_paths = [
        target
        for pointer_path in pointer_candidates
        if (pointed := _resolve_trace_pointer(pointer_path)) is not None
        for target in resolve_trace_segments([pointed])
        if target.exists()
    ]
    if pointed_paths:
        return _dedupe_paths(pointed_paths)

    latest_candidates = [
        logs_dir / "engine-problems.latest.jsonl",
        logs_dir / "engine-observability.latest.jsonl",
    ]
    return _dedupe_paths(path for path in latest_candidates if path.exists())


def resolve_warning_trace_receipt_output_path(
    *,
    root: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
) -> Path:
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = receipt_date or datetime.now(receipt_tz).date()
    runtime_root = resolve_warning_trace_runtime_root(root)
    return runtime_root / ".kait-runtime" / "evidence" / "receipts" / "performance" / f"{day.isoformat()}_warning_trace_receipt.md"


def aggregate_warning_trace_files(
    paths: Sequence[str | Path],
    *,
    read_stats: TraceReadStats | None = None,
    target_date: date | None = None,
    receipt_timezone: tzinfo | None = None,
    include_fixtures: bool = False,
    lease_hold_warning_ms: float | str | None = None,
    provider_queue_wait_warning_ms: float | str | None = None,
) -> list[dict[str, Any]]:
    return aggregate_warning_trace_clusters(
        iter_jsonl_trace_records(paths, stats=read_stats),
        target_date=target_date,
        receipt_timezone=receipt_timezone,
        include_fixtures=include_fixtures,
        lease_hold_warning_ms=lease_hold_warning_ms,
        provider_queue_wait_warning_ms=provider_queue_wait_warning_ms,
    )


def build_daily_warning_trace_receipt(
    clusters: Sequence[Mapping[str, Any]],
    *,
    receipt_date: date | None = None,
    source_paths: Sequence[str | Path] = (),
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    source_integrity: dict[str, int | str] | None = None,
) -> str:
    """Build a Markdown receipt for daily warning/latency clusters."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = receipt_date or datetime.now(receipt_tz).date()
    total_records = sum(int(cluster.get("count") or 0) for cluster in clusters)
    lines = [
        f"# Runtime Warning Trace Receipt — {day.isoformat()}",
        "",
        "## Scope",
        "- Inputs: existing engine problem/observability JSONL traces only.",
        "- Aggregation key: `phase` + `operation`; tool action is preserved as a sub-counter when present.",
        "- Included records: `trace_event=latency_bottleneck`, records with `error_category`, or derived provider concurrency queue/lease warnings.",
        "- Performance budget grouping: optional `performance_budget_name` / `performance_budget` trace fields.",
        "- Storage authority: none; this is a derived receipt over existing append-only traces.",
        f"- Receipt timezone: `{_timezone_display_name(receipt_tz)}`.",
        f"- Fixture/test-like records: `{'included' if include_fixtures else 'excluded'}`.",
        "",
        "## Summary",
        f"- Cluster count: {len(clusters)}",
        f"- Matched record count: {total_records}",
    ]
    if source_integrity is not None:
        lines.append(f"- {source_integrity_summary(source_integrity)}")
    if source_paths:
        lines.append("- Sources:")
        for path in source_paths:
            lines.append(f"  - `{Path(path)}`")
    lines.extend(["", "## Clusters", ""])

    if not clusters:
        lines.append("No matching latency/error warning clusters found for this day.")
        return "\n".join(lines).rstrip() + "\n"

    lines.append(
        "| Count | Phase | Operation | Tool actions | Dispatch occupancy | Performance budgets | Providers | Limits | Max pending | Error categories | Trace events | Max ms | Avg ms | First seen | Last seen |"
    )
    lines.append("|---:|---|---|---|---|---|---|---|---:|---|---|---:|---:|---|---|")
    for cluster in clusters:
        lines.append(
            "| {count} | `{phase}` | `{operation}` | {tool_actions} | {dispatch_occupancy} | {budgets} | {providers} | {limits} | {max_pending} | {categories} | {events} | {max_ms} | {avg_ms} | {first} | {last} |".format(
                count=int(cluster.get("count") or 0),
                phase=_escape_table_text(cluster.get("phase")),
                operation=_escape_table_text(cluster.get("operation")),
                budgets=_format_counter(cluster.get("performance_budgets")),
                tool_actions=_format_counter(cluster.get("tool_actions")),
                dispatch_occupancy=_format_counter(cluster.get("dispatch_occupancy_classes")),
                providers=_format_counter(cluster.get("providers")),
                limits=_format_counter(cluster.get("limits")),
                max_pending=_format_int_or_dash(cluster.get("max_pending_after")),
                categories=_format_counter(cluster.get("error_categories")),
                events=_format_counter(cluster.get("trace_events")),
                max_ms=_format_number(cluster.get("max_duration_ms")),
                avg_ms=_format_number(cluster.get("average_duration_ms")),
                first=_escape_table_text(cluster.get("first_seen")) or "-",
                last=_escape_table_text(cluster.get("last_seen")) or "-",
            )
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_daily_warning_trace_receipt(
    *,
    trace_paths: Sequence[str | Path],
    output_path: str | Path,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    lease_hold_warning_ms: float | str | None = None,
    provider_queue_wait_warning_ms: float | str | None = None,
) -> dict[str, Any]:
    """Aggregate trace files and write a Markdown receipt."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    read_stats = TraceReadStats()
    clusters = aggregate_warning_trace_files(
        trace_paths,
        read_stats=read_stats,
        target_date=receipt_date,
        receipt_timezone=receipt_tz,
        include_fixtures=include_fixtures,
        lease_hold_warning_ms=lease_hold_warning_ms,
        provider_queue_wait_warning_ms=provider_queue_wait_warning_ms,
    )
    markdown = build_daily_warning_trace_receipt(
        clusters,
        receipt_date=receipt_date,
        source_paths=trace_paths,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        source_integrity=read_stats.as_dict(),
    )
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(markdown, encoding="utf-8")
    return {
        "output_path": str(destination),
        "trace_file_count": read_stats.files_read,
        "source_integrity": read_stats.as_dict(),
        "timezone": _timezone_display_name(receipt_tz),
        "include_fixtures": include_fixtures,
        "cluster_count": len(clusters),
        "record_count": sum(int(cluster.get("count") or 0) for cluster in clusters),
        "clusters": list(clusters),
    }


def _format_counter(value: Any) -> str:
    if not isinstance(value, Mapping) or not value:
        return "-"
    parts = [f"`{_escape_table_text(key)}`×{count}" for key, count in sorted(value.items())]
    return ", ".join(parts)


def _escape_table_text(value: Any) -> str:
    text = coerce_optional_text(value) or ""
    return text.replace("|", "\\|")


def _format_int_or_dash(value: Any) -> str:
    number = _coerce_int(value)
    if number is None:
        return "-"
    return str(number)


def _format_number(value: Any) -> str:
    number = _coerce_float(value)
    if number is None:
        return "-"
    return f"{number:.1f}"


__all__ = [
    "WarningTraceCluster",
    "aggregate_warning_trace_clusters",
    "aggregate_warning_trace_files",
    "derive_provider_lease_hold_records",
    "derive_provider_queue_wait_records",
    "resolve_default_warning_trace_files",
    "resolve_warning_trace_receipt_output_path",
    "resolve_warning_trace_lease_hold_threshold_ms",
    "resolve_warning_trace_provider_queue_wait_threshold_ms",
    "resolve_warning_trace_receipt_timezone",
    "resolve_warning_trace_runtime_root",
    "build_daily_warning_trace_receipt",
    "iter_jsonl_trace_records",
    "write_daily_warning_trace_receipt",
]
