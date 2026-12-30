"""Shared primitives for derived operational-metrics receipt construction.

This internal module centralizes JSON-like trace coercion, redaction, date-window,
and formatting semantics. It has no runtime or storage authority.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from collections.abc import Buffer, Mapping, Sequence
from typing import SupportsFloat, SupportsIndex, TypeAlias, TypeGuard, TypedDict

from kait_os_main.core.common.observability.warning_trace_clusters import (
    resolve_warning_trace_receipt_timezone,
)
from kait_os_main.utils.logger import redact_sensitive_text
from kait_os_main.utils.text_coercion import coerce_optional_text

_FALSEY_VALUES = {"", "0", "false", "off", "none", "disabled", "no"}
_TRUE_VALUES = {"1", "true", "yes", "on", "y"}
_ERROR_STATUSES = {"error", "failed", "failure", "exception", "timeout", "cancelled", "canceled"}
_SUCCESS_STATUSES = {"ok", "success", "succeeded", "completed", "complete", "finished"}
_TIMEOUT_CATEGORIES = {"timeout", "provider_timeout", "stream_timeout"}
_RATE_LIMIT_CATEGORIES = {"rate_limit", "rate_limited", "provider_rate_limit"}
_PROVIDER_ERROR_CATEGORIES = {"provider", "timeout", "rate_limit", "safety", "filter", "network"}
_EXPECTED_POLICY_DENY_CATEGORIES = {"permission", "authorization", "authentication", "scope", "policy_deny"}
_FIXTURE_PHASE_PREFIXES = ("test_",)
_FIXTURE_OPERATIONS = {"probe_tool", "failing_filter", "slow_filter"}
_FIXTURE_KEY_MARKERS = ("acct_same", "acct_trace_lease", "fixture", "test_")
_LATENCY_DURATION_KEYS = (
    "duration_ms",
    "latency_ms",
    "elapsed_ms",
    "total_ms",
    "processing_ms",
    "backend_duration_ms",
    "provider_queue_wait_ms",
)

# Trace/receipt builders consume previously serialized JSON-like read-model rows.
# Keep dynamic ingress at aggregate boundaries, validate once, then pass a named
# local contract into private helpers instead of propagating raw generic mappings
# through internal runtime code. These aliases deliberately describe a derived
# read-model surface, not a new storage authority.
TraceRecord: TypeAlias = Mapping[str, object]
ReceiptData: TypeAlias = Mapping[str, object]


def _is_trace_record(value: object) -> TypeGuard[TraceRecord]:
    return isinstance(value, Mapping)


def _safe_text(value: object) -> str | None:
    text = coerce_optional_text(value)
    if not text:
        return None
    return redact_sensitive_text(text)


def _coerce_float(value: object) -> float | None:
    if not isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex)) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _coerce_int(value: object) -> int | None:
    if not isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex)) or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _coerce_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = coerce_optional_text(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSEY_VALUES:
        return False
    return None


def _parse_datetime(value: object, *, receipt_tz: tzinfo | None = None) -> datetime | None:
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
    return parsed


def _timestamp_date(value: object, *, receipt_tz: tzinfo | None = None) -> date | None:
    parsed = _parse_datetime(value, receipt_tz=receipt_tz)
    return parsed.date() if parsed is not None else None


def _primary_record_datetime(record: TraceRecord, *, receipt_tz: tzinfo | None = None) -> datetime | None:
    for key in (
        "timestamp",
        "detected_at",
        "verified_recovered_at",
        "recovered_at",
        "started_at",
        "ended_at",
        "created_at",
    ):
        parsed = _parse_datetime(record.get(key), receipt_tz=receipt_tz)
        if parsed is not None:
            return parsed
    return None


def _record_in_date_scope(record: TraceRecord, *, target_date: date | None, receipt_tz: tzinfo | None) -> bool:
    if target_date is None:
        return True
    parsed = _primary_record_datetime(record, receipt_tz=receipt_tz)
    return parsed is not None and parsed.date() == target_date


def _timezone_display_name(receipt_tz: tzinfo) -> str:
    return getattr(receipt_tz, "key", None) or str(receipt_tz)


def _window_dict(*, receipt_date: date | None, receipt_tz: tzinfo) -> dict[str, str | None]:
    timezone_name = _timezone_display_name(receipt_tz)
    if receipt_date is None:
        return {"timezone": timezone_name, "started_at": None, "ended_at": None}
    started = datetime.combine(receipt_date, time.min, tzinfo=receipt_tz)
    ended = started + timedelta(days=1)
    return {
        "timezone": timezone_name,
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
    }


def _record_phase(record: TraceRecord) -> str:
    return (
        _safe_text(record.get("bottleneck_phase"))
        or _safe_text(record.get("phase"))
        or _safe_text(record.get("event_type"))
        or "unknown"
    )


def _record_operation(record: TraceRecord) -> str:
    return (
        _safe_text(record.get("operation"))
        or _safe_text(record.get("action"))
        or _safe_text(record.get("route"))
        or _safe_text(record.get("api_route"))
        or _safe_text(record.get("trace_event"))
        or "unknown"
    )


def _record_status(record: TraceRecord) -> str | None:
    return (
        _safe_text(record.get("status"))
        or _safe_text(record.get("outcome"))
        or _safe_text(record.get("result"))
        or _safe_text(record.get("call_outcome"))
        or _safe_text(record.get("provider_call_outcome"))
    )


def _record_is_fixture(record: TraceRecord) -> bool:
    explicit = _coerce_bool(record.get("fixture"))
    if explicit is True:
        return True
    environment = (coerce_optional_text(record.get("environment")) or "").lower()
    if environment in {"test", "fixture", "fixtures"}:
        return True
    phase = (coerce_optional_text(record.get("bottleneck_phase")) or coerce_optional_text(record.get("phase")) or "").lower()
    operation = (coerce_optional_text(record.get("operation")) or "").lower()
    key = (coerce_optional_text(record.get("key")) or "").lower()
    if any(phase.startswith(prefix) for prefix in _FIXTURE_PHASE_PREFIXES):
        return True
    if operation in _FIXTURE_OPERATIONS:
        return True
    return any(marker in key for marker in _FIXTURE_KEY_MARKERS)


def _latency_duration_ms(record: TraceRecord) -> float | None:
    for key in _LATENCY_DURATION_KEYS:
        value = _coerce_float(record.get(key))
        if value is not None:
            return max(0.0, value)
    queue_wait_seconds = _coerce_float(record.get("queue_wait_seconds"))
    if queue_wait_seconds is not None:
        return max(0.0, queue_wait_seconds * 1000.0)
    return None


def _timestamp_second(value: object) -> str | None:
    parsed = _parse_datetime(value, receipt_tz=None)
    if parsed is None:
        return None
    return parsed.astimezone(UTC).replace(microsecond=0).isoformat()


def _latency_dedupe_key(record: TraceRecord, duration_ms: float) -> tuple[str, str, str, str, str, float] | None:
    if coerce_optional_text(record.get("trace_event")) != "latency_bottleneck":
        return None
    timestamp_second = _timestamp_second(record.get("timestamp"))
    if timestamp_second is None:
        return None
    return (
        "latency_bottleneck",
        timestamp_second,
        _record_phase(record),
        _record_operation(record),
        _safe_text(record.get("provider")) or "",
        round(duration_ms, 3),
    )


def _percentile_nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    sorted_values = sorted(values)
    rank = max(1, math.ceil((percentile / 100.0) * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 3)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


class MetricStatistics(TypedDict):
    count: int
    p50: float | None
    p95: float | None
    p99: float | None
    avg: float | None
    max: float | None


def _stats(values: Sequence[float]) -> MetricStatistics:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "avg": None, "max": None}
    return {
        "count": len(values),
        "p50": _round(_percentile_nearest_rank(values, 50)),
        "p95": _round(_percentile_nearest_rank(values, 95)),
        "p99": _round(_percentile_nearest_rank(values, 99)),
        "avg": _round(sum(values) / len(values)),
        "max": _round(max(values)),
    }


def _format_number(value: object) -> str:
    number = _coerce_float(value)
    if number is None:
        return "-"
    return f"{number:.1f}"


def _format_rate(value: object) -> str:
    number = _coerce_float(value)
    if number is None:
        return "-"
    return f"{number:.4%}"


def _format_counter(value: object) -> str:
    if not isinstance(value, Mapping) or not value:
        return "-"
    return ", ".join(f"`{_escape_table_text(key)}`×{count}" for key, count in sorted(value.items()))


def _escape_table_text(value: object) -> str:
    text = _safe_text(value) or ""
    return text.replace("|", "\\|")


def _mask_identifier(value: object) -> str | None:
    text = _safe_text(value)
    if not text:
        return None
    if len(text) <= 8:
        return text
    return f"{text[:8]}…"


def _safe_string_list(value: object, *, max_items: int = 8) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    result: list[str] = []
    for item in list(value)[:max_items]:
        text = _safe_text(item)
        if text:
            result.append(text)
    return result


def _json_dump_receipt(receipt: ReceiptData) -> str:
    return json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


