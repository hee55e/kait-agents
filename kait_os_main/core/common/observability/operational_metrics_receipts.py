"""Derived operational-metrics receipt builders over existing runtime traces.

These helpers intentionally consume append-only JSONL traces and emit read-model
receipts. They do **not** create a new runtime authority for latency, API
success/failure, provider reliability, or recovery state.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from kait_os_main.core.common.observability.operational_metrics_common import (
    _ERROR_STATUSES,
    _EXPECTED_POLICY_DENY_CATEGORIES,
    _PROVIDER_ERROR_CATEGORIES,
    _RATE_LIMIT_CATEGORIES,
    _SUCCESS_STATUSES,
    _TIMEOUT_CATEGORIES,
    ReceiptData,
    TraceRecord,
    _coerce_bool,
    _coerce_int,
    _escape_table_text,
    _format_counter,
    _format_number,
    _format_rate,
    _is_trace_record,
    _json_dump_receipt,
    _latency_dedupe_key,
    _latency_duration_ms,
    _rate,
    _record_in_date_scope,
    _record_is_fixture,
    _record_operation,
    _record_phase,
    _record_status,
    _safe_text,
    _stats,
    _window_dict,
)
from kait_os_main.core.common.observability.operational_metrics_recovery import (
    aggregate_mttr_recovery_files,
    aggregate_mttr_recovery_records,
)
from kait_os_main.core.common.observability.trace_reader import TraceReadStats, source_integrity_summary
from kait_os_main.core.common.observability.warning_trace_clusters import (
    iter_jsonl_trace_records,
    resolve_default_warning_trace_files,
    resolve_warning_trace_receipt_timezone,
    resolve_warning_trace_runtime_root,
)
from kait_os_main.utils.text_coercion import coerce_optional_text


def aggregate_latency_percentile_records(
    records: Iterable[Mapping[str, Any]],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    source_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """Build a p50/p95/p99 latency percentile receipt dictionary.

    Percentiles use nearest-rank semantics so the result is stable for compact
    daily operational receipts and easy to verify in contract tests.
    """

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    all_durations: list[float] = []
    fixture_excluded_count = 0
    malformed_record_count = 0
    dedupe_seen: set[tuple[Any, ...]] = set()

    for record in records:
        if not _is_trace_record(record):
            malformed_record_count += 1
            continue
        if not include_fixtures and _record_is_fixture(record):
            fixture_excluded_count += 1
            continue
        if not _record_in_date_scope(record, target_date=receipt_date, receipt_tz=receipt_tz):
            continue
        duration_ms = _latency_duration_ms(record)
        if duration_ms is None:
            continue
        dedupe_key = _latency_dedupe_key(record, duration_ms)
        if dedupe_key is not None:
            if dedupe_key in dedupe_seen:
                continue
            dedupe_seen.add(dedupe_key)
        phase = _record_phase(record)
        operation = _record_operation(record)
        key = (phase, operation)
        group = groups.setdefault(
            key,
            {
                "phase": phase,
                "operation": operation,
                "durations": [],
                "providers": Counter(),
                "statuses": Counter(),
                "trace_events": Counter(),
                "performance_budgets": Counter(),
                "first_seen": None,
                "last_seen": None,
            },
        )
        group["durations"].append(duration_ms)
        all_durations.append(duration_ms)
        for field_name, counter_name in (
            ("provider", "providers"),
            ("status", "statuses"),
            ("trace_event", "trace_events"),
        ):
            value = _safe_text(record.get(field_name))
            if value:
                group[counter_name][value] += 1
        budget = _safe_text(record.get("performance_budget_name")) or _safe_text(record.get("performance_budget"))
        if budget:
            group["performance_budgets"][budget] += 1
        timestamp = _safe_text(record.get("timestamp"))
        if timestamp:
            if group["first_seen"] is None or timestamp < group["first_seen"]:
                group["first_seen"] = timestamp
            if group["last_seen"] is None or timestamp > group["last_seen"]:
                group["last_seen"] = timestamp

    latency_groups: list[dict[str, Any]] = []
    for group in groups.values():
        stats = _stats(group["durations"])
        latency_groups.append(
            {
                "phase": group["phase"],
                "operation": group["operation"],
                "sample_count": stats["count"],
                "p50_ms": stats["p50"],
                "p95_ms": stats["p95"],
                "p99_ms": stats["p99"],
                "avg_ms": stats["avg"],
                "max_ms": stats["max"],
                "providers": dict(group["providers"]),
                "statuses": dict(group["statuses"]),
                "trace_events": dict(group["trace_events"]),
                "performance_budgets": dict(group["performance_budgets"]),
                "first_seen": group["first_seen"],
                "last_seen": group["last_seen"],
            }
        )
    latency_groups.sort(key=lambda item: (-int(item["sample_count"]), str(item["phase"]), str(item["operation"])))
    summary_stats = _stats(all_durations)
    return {
        "receipt_type": "operational_latency_percentile",
        "schema_version": 1,
        "window": _window_dict(receipt_date=receipt_date, receipt_tz=receipt_tz),
        "sources": [str(Path(path)) for path in source_paths],
        "filters": {"include_fixtures": include_fixtures, "percentile_method": "nearest_rank"},
        "summary": {
            "latency_sample_count": summary_stats["count"],
            "latency_group_count": len(latency_groups),
            "p50_ms": summary_stats["p50"],
            "p95_ms": summary_stats["p95"],
            "p99_ms": summary_stats["p99"],
            "avg_ms": summary_stats["avg"],
            "max_ms": summary_stats["max"],
            "fixture_excluded_count": fixture_excluded_count,
            "malformed_record_count": malformed_record_count,
        },
        "latency_groups": latency_groups,
    }


def aggregate_latency_percentile_files(
    trace_paths: Sequence[str | Path],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    read_stats = TraceReadStats()
    receipt = aggregate_latency_percentile_records(
        iter_jsonl_trace_records(trace_paths, stats=read_stats),
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        source_paths=trace_paths,
    )
    receipt["source_integrity"] = read_stats.as_dict()
    return receipt


def _http_status_code(record: TraceRecord) -> int | None:
    for key in ("http_status", "http_status_code", "status_code", "response_status"):
        value = _coerce_int(record.get(key))
        if value is not None:
            return value
    return None


def _route_or_action(record: TraceRecord) -> str:
    return (
        _safe_text(record.get("route_or_action"))
        or _safe_text(record.get("route"))
        or _safe_text(record.get("api_route"))
        or _safe_text(record.get("path"))
        or _record_operation(record)
    )


def _is_provider_phase(record: TraceRecord) -> bool:
    phase = (coerce_optional_text(record.get("phase")) or "").lower()
    return phase.startswith("provider.") or phase.startswith("llm.provider") or phase == "provider_retry_state_machine"


def _is_api_record(record: TraceRecord) -> bool:
    if _is_provider_phase(record):
        return False
    if any(key in record for key in ("route_or_action", "route", "api_route", "http_status", "http_status_code")):
        return True
    phase = (coerce_optional_text(record.get("phase")) or "").lower()
    trace_event = (coerce_optional_text(record.get("trace_event")) or "").lower()
    return phase.startswith(("api.", "http.", "router.")) or trace_event.startswith("api_")


def _is_expected_policy_deny(record: TraceRecord) -> bool:
    explicit = _coerce_bool(record.get("expected_policy_deny"))
    if explicit is not None:
        return explicit
    explicit = _coerce_bool(record.get("policy_deny_expected"))
    if explicit is not None:
        return explicit
    if _coerce_bool(record.get("expected_deny")) is True:
        return True
    category = (coerce_optional_text(record.get("error_category")) or "").lower()
    status_code = _http_status_code(record)
    return status_code in {401, 403} and category in _EXPECTED_POLICY_DENY_CATEGORIES


def _api_record_flags(record: TraceRecord) -> dict[str, bool]:
    status_code = _http_status_code(record)
    status = (_record_status(record) or "").lower()
    category = (coerce_optional_text(record.get("error_category")) or "").lower()
    trace_event = (coerce_optional_text(record.get("trace_event")) or "").lower()
    timeout = category in _TIMEOUT_CATEGORIES or "timeout" in status or "timeout" in trace_event
    client_error = status_code is not None and 400 <= status_code < 500
    server_error = status_code is not None and status_code >= 500
    status_error = status in _ERROR_STATUSES or status.startswith("error")
    success = (status_code is not None and 200 <= status_code < 400) or status in _SUCCESS_STATUSES
    error = bool(client_error or server_error or timeout or status_error or (category and category not in {"none", "ok", "success"}))
    if success and not (client_error or server_error or timeout or status_error):
        error = False
    expected = _is_expected_policy_deny(record)
    return {
        "success": bool(success and not error),
        "client_error": bool(client_error),
        "server_error": bool(server_error),
        "timeout": bool(timeout),
        "error": bool(error),
        "expected_policy_deny": bool(expected),
    }


def _provider_name(record: TraceRecord) -> str:
    provider = _safe_text(record.get("provider")) or _safe_text(record.get("provider_name"))
    if provider:
        return provider
    phase = coerce_optional_text(record.get("phase")) or ""
    parts = phase.split(".")
    if len(parts) >= 2 and parts[0] == "provider":
        return _safe_text(parts[1]) or "unknown"
    return "unknown"


def _provider_action(record: TraceRecord) -> str:
    action = _safe_text(record.get("provider_action")) or _safe_text(record.get("action"))
    if action:
        return action
    operation = _safe_text(record.get("operation"))
    if operation:
        return operation
    phase = coerce_optional_text(record.get("phase")) or ""
    if "responses_stream" in phase:
        return "responses_stream"
    if "chat" in phase:
        return "chat"
    return "unknown"


def _provider_model(record: TraceRecord) -> str:
    return _safe_text(record.get("model")) or _safe_text(record.get("model_name")) or "unknown"


def _is_provider_call_record(record: TraceRecord) -> bool:
    explicit = _coerce_bool(record.get("provider_call"))
    if explicit is not None:
        return explicit
    if coerce_optional_text(record.get("provider_call_outcome")) or coerce_optional_text(record.get("call_outcome")):
        return True
    phase = (coerce_optional_text(record.get("phase")) or "").lower()
    if not _is_provider_phase(record):
        return False
    if phase.startswith("provider.concurrency."):
        return False
    terminal_markers = (
        "finished",
        "exception",
        "timeout",
        "ended_without_terminal_response",
        "terminal_failure",
        "final_failure",
        "completed",
    )
    return any(marker in phase for marker in terminal_markers)


def _provider_record_flags(record: TraceRecord) -> dict[str, bool | int]:
    status = (_record_status(record) or "").lower()
    phase = (coerce_optional_text(record.get("phase")) or "").lower()
    category = (coerce_optional_text(record.get("error_category")) or "").lower()
    error_type = (coerce_optional_text(record.get("error_type")) or coerce_optional_text(record.get("exception_type")) or "").lower()
    code = (coerce_optional_text(record.get("code")) or "").lower()
    status_code = _http_status_code(record)

    timeout = category in _TIMEOUT_CATEGORIES or "timeout" in status or "timeout" in phase or "timeout" in error_type
    rate_limit = (
        category in _RATE_LIMIT_CATEGORIES
        or status_code == 429
        or "rate_limit" in status
        or "ratelimit" in status
        or "rate_limit" in error_type
        or "429" == code
    )
    phase_error = any(marker in phase for marker in ("exception", "timeout", "ended_without_terminal_response", "terminal_failure", "final_failure"))
    status_error = status in _ERROR_STATUSES or status.startswith("error")
    category_error = category in _PROVIDER_ERROR_CATEGORIES
    explicit_success = _coerce_bool(record.get("success"))
    success = bool(explicit_success is True or status in _SUCCESS_STATUSES or phase.endswith(".finished"))
    error = bool(explicit_success is False or timeout or rate_limit or phase_error or status_error or category_error)
    if success and not (timeout or rate_limit or phase_error or status_error or category_error or explicit_success is False):
        error = False

    retry_attempt_count = _coerce_int(record.get("retry_attempt_count")) or _coerce_int(record.get("retry_attempts")) or 0
    if _coerce_bool(record.get("retry_attempted")) is True and retry_attempt_count <= 0:
        retry_attempt_count = 1
    retry_success = _coerce_bool(record.get("retry_success")) is True or _coerce_bool(record.get("retry_eventual_success")) is True
    retry_final_failure = _coerce_bool(record.get("retry_final_failure")) is True
    if retry_attempt_count > 0 and error and not retry_success:
        retry_final_failure = True
    return {
        "success": success and not error,
        "error": error,
        "timeout": timeout,
        "rate_limit": rate_limit,
        "retry_attempt_count": retry_attempt_count,
        "retry_success": retry_success,
        "retry_final_failure": retry_final_failure,
    }


def aggregate_api_provider_error_rate_records(
    records: Iterable[Mapping[str, Any]],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    include_expected_policy_denies_in_error_rate: bool = False,
    source_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """Build API/provider error-rate receipt data with explicit denominators."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    fixture_excluded_count = 0
    malformed_record_count = 0
    api_groups: dict[str, dict[str, Any]] = {}
    provider_groups: dict[tuple[str, str, str], dict[str, Any]] = {}

    for record in records:
        if not _is_trace_record(record):
            malformed_record_count += 1
            continue
        if not include_fixtures and _record_is_fixture(record):
            fixture_excluded_count += 1
            continue
        if not _record_in_date_scope(record, target_date=receipt_date, receipt_tz=receipt_tz):
            continue

        if _is_api_record(record):
            route_or_action = _route_or_action(record)
            group = api_groups.setdefault(
                route_or_action,
                {
                    "route_or_action": route_or_action,
                    "owner_rule": _safe_text(record.get("owner_rule")) or "unknown",
                    "total_count": 0,
                    "success_count": 0,
                    "client_error_count": 0,
                    "server_error_count": 0,
                    "timeout_count": 0,
                    "expected_policy_deny_count": 0,
                    "error_count": 0,
                    "top_error_categories": Counter(),
                },
            )
            flags = _api_record_flags(record)
            group["total_count"] += 1
            if flags["success"]:
                group["success_count"] += 1
            if flags["client_error"]:
                group["client_error_count"] += 1
            if flags["server_error"]:
                group["server_error_count"] += 1
            if flags["timeout"]:
                group["timeout_count"] += 1
            if flags["expected_policy_deny"]:
                group["expected_policy_deny_count"] += 1
            counted_error = flags["error"] and (
                include_expected_policy_denies_in_error_rate or not flags["expected_policy_deny"]
            )
            if counted_error:
                group["error_count"] += 1
            category = _safe_text(record.get("error_category"))
            if category:
                group["top_error_categories"][category] += 1

        if _is_provider_call_record(record):
            provider = _provider_name(record)
            model = _provider_model(record)
            action = _provider_action(record)
            key = (provider, model, action)
            group = provider_groups.setdefault(
                key,
                {
                    "provider": provider,
                    "model": model,
                    "action": action,
                    "call_count": 0,
                    "success_count": 0,
                    "error_count": 0,
                    "timeout_count": 0,
                    "rate_limit_count": 0,
                    "retry_attempt_count": 0,
                    "retry_success_count": 0,
                    "retry_final_failure_count": 0,
                    "error_categories": Counter(),
                    "redaction_checked": True,
                },
            )
            flags = _provider_record_flags(record)
            group["call_count"] += 1
            if flags["success"]:
                group["success_count"] += 1
            if flags["error"]:
                group["error_count"] += 1
            if flags["timeout"]:
                group["timeout_count"] += 1
            if flags["rate_limit"]:
                group["rate_limit_count"] += 1
            retry_attempt_count = int(flags["retry_attempt_count"] or 0)
            group["retry_attempt_count"] += retry_attempt_count
            if flags["retry_success"]:
                group["retry_success_count"] += 1
            if flags["retry_final_failure"]:
                group["retry_final_failure_count"] += 1
            category = _safe_text(record.get("error_category"))
            if category:
                group["error_categories"][category] += 1

    api_group_rows: list[dict[str, Any]] = []
    for group in api_groups.values():
        row = dict(group)
        row["error_rate"] = _rate(int(row["error_count"]), int(row["total_count"]))
        row["top_error_categories"] = [
            {"category": category, "count": count} for category, count in row["top_error_categories"].most_common(8)
        ]
        api_group_rows.append(row)
    api_group_rows.sort(key=lambda item: (-int(item["total_count"]), str(item["route_or_action"])))

    provider_group_rows: list[dict[str, Any]] = []
    for group in provider_groups.values():
        row = dict(group)
        row["error_rate"] = _rate(int(row["error_count"]), int(row["call_count"]))
        row["retry_success_rate"] = _rate(int(row["retry_success_count"]), int(row["retry_attempt_count"]))
        row["error_categories"] = [
            {"category": category, "count": count} for category, count in row["error_categories"].most_common(8)
        ]
        provider_group_rows.append(row)
    provider_group_rows.sort(
        key=lambda item: (-int(item["call_count"]), str(item["provider"]), str(item["model"]), str(item["action"]))
    )

    api_total_count = sum(int(row["total_count"]) for row in api_group_rows)
    api_error_count = sum(int(row["error_count"]) for row in api_group_rows)
    server_error_count = sum(int(row["server_error_count"]) for row in api_group_rows)
    client_error_count = sum(int(row["client_error_count"]) for row in api_group_rows)
    provider_call_count = sum(int(row["call_count"]) for row in provider_group_rows)
    provider_error_count = sum(int(row["error_count"]) for row in provider_group_rows)
    provider_timeout_count = sum(int(row["timeout_count"]) for row in provider_group_rows)
    provider_retry_attempted_count = sum(int(row["retry_attempt_count"]) for row in provider_group_rows)
    provider_retry_final_failure_count = sum(int(row["retry_final_failure_count"]) for row in provider_group_rows)

    return {
        "receipt_type": "api_provider_error_rate",
        "schema_version": 1,
        "window": _window_dict(receipt_date=receipt_date, receipt_tz=receipt_tz),
        "sources": [str(Path(path)) for path in source_paths],
        "filters": {
            "include_fixtures": include_fixtures,
            "include_expected_policy_denies_in_error_rate": include_expected_policy_denies_in_error_rate,
        },
        "summary": {
            "api_total_count": api_total_count,
            "api_error_count": api_error_count,
            "api_error_rate": _rate(api_error_count, api_total_count),
            "server_error_count": server_error_count,
            "server_error_rate": _rate(server_error_count, api_total_count),
            "client_error_count": client_error_count,
            "client_error_rate": _rate(client_error_count, api_total_count),
            "provider_call_count": provider_call_count,
            "provider_error_count": provider_error_count,
            "provider_error_rate": _rate(provider_error_count, provider_call_count),
            "provider_timeout_count": provider_timeout_count,
            "provider_timeout_rate": _rate(provider_timeout_count, provider_call_count),
            "provider_retry_attempted_count": provider_retry_attempted_count,
            "provider_retry_final_failure_count": provider_retry_final_failure_count,
            "provider_retry_final_failure_rate": _rate(
                provider_retry_final_failure_count,
                provider_retry_attempted_count,
            ),
            "fixture_excluded_count": fixture_excluded_count,
            "malformed_record_count": malformed_record_count,
        },
        "api_groups": api_group_rows,
        "provider_groups": provider_group_rows,
    }


def aggregate_api_provider_error_rate_files(
    trace_paths: Sequence[str | Path],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    include_expected_policy_denies_in_error_rate: bool = False,
) -> dict[str, Any]:
    read_stats = TraceReadStats()
    receipt = aggregate_api_provider_error_rate_records(
        iter_jsonl_trace_records(trace_paths, stats=read_stats),
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        include_expected_policy_denies_in_error_rate=include_expected_policy_denies_in_error_rate,
        source_paths=trace_paths,
    )
    receipt["source_integrity"] = read_stats.as_dict()
    return receipt


def build_latency_percentile_receipt_markdown(receipt: ReceiptData) -> str:
    window = receipt.get("window") if isinstance(receipt.get("window"), Mapping) else {}
    summary = receipt.get("summary") if isinstance(receipt.get("summary"), Mapping) else {}
    lines = [
        "# Operational Latency Percentile Receipt",
        "",
        "## Scope",
        "- Inputs: existing engine problem/observability JSONL traces only.",
        "- Metrics: p50/p95/p99/avg/max latency over records that expose duration fields.",
        "- Percentile method: nearest-rank.",
        "- Storage authority: none; this is a derived receipt over existing append-only traces.",
        f"- Receipt timezone: `{_escape_table_text(window.get('timezone'))}`.",
        f"- {source_integrity_summary(receipt.get('source_integrity'))}",
        "",
        "## Summary",
        f"- Latency sample count: {int(summary.get('latency_sample_count') or 0)}",
        f"- Latency group count: {int(summary.get('latency_group_count') or 0)}",
        f"- p50 / p95 / p99 ms: {_format_number(summary.get('p50_ms'))} / {_format_number(summary.get('p95_ms'))} / {_format_number(summary.get('p99_ms'))}",
        f"- avg / max ms: {_format_number(summary.get('avg_ms'))} / {_format_number(summary.get('max_ms'))}",
        f"- Fixture excluded count: {int(summary.get('fixture_excluded_count') or 0)}",
        "",
        "## Sources",
    ]
    sources = receipt.get("sources") if isinstance(receipt.get("sources"), Sequence) else []
    if sources:
        for source in sources:
            lines.append(f"- `{_escape_table_text(source)}`")
    else:
        lines.append("- none recorded")
    lines.extend(["", "## Latency Groups", ""])
    groups = receipt.get("latency_groups") if isinstance(receipt.get("latency_groups"), Sequence) else []
    if not groups:
        lines.append("No latency samples matched the selected window.")
        return "\n".join(lines).rstrip() + "\n"
    lines.append("| Samples | Phase | Operation | Providers | Budgets | p50 ms | p95 ms | p99 ms | Avg ms | Max ms | First seen | Last seen |")
    lines.append("|---:|---|---|---|---|---:|---:|---:|---:|---:|---|---|")
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        lines.append(
            "| {count} | `{phase}` | `{operation}` | {providers} | {budgets} | {p50} | {p95} | {p99} | {avg} | {max_ms} | {first} | {last} |".format(
                count=int(group.get("sample_count") or 0),
                phase=_escape_table_text(group.get("phase")),
                operation=_escape_table_text(group.get("operation")),
                providers=_format_counter(group.get("providers")),
                budgets=_format_counter(group.get("performance_budgets")),
                p50=_format_number(group.get("p50_ms")),
                p95=_format_number(group.get("p95_ms")),
                p99=_format_number(group.get("p99_ms")),
                avg=_format_number(group.get("avg_ms")),
                max_ms=_format_number(group.get("max_ms")),
                first=_escape_table_text(group.get("first_seen")) or "-",
                last=_escape_table_text(group.get("last_seen")) or "-",
            )
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_api_provider_error_rate_receipt_markdown(receipt: ReceiptData) -> str:
    window = receipt.get("window") if isinstance(receipt.get("window"), Mapping) else {}
    summary = receipt.get("summary") if isinstance(receipt.get("summary"), Mapping) else {}
    lines = [
        "# API / Provider Error-Rate Receipt",
        "",
        "## Scope",
        "- Inputs: existing API-equivalent and provider terminal JSONL trace facts.",
        "- Numerators and denominators are emitted together; rates are null when denominators are zero.",
        "- Expected policy denies are counted separately unless explicitly included in API error rate.",
        "- Storage authority: none; this is a derived receipt over existing append-only traces.",
        f"- Receipt timezone: `{_escape_table_text(window.get('timezone'))}`.",
        f"- {source_integrity_summary(receipt.get('source_integrity'))}",
        "",
        "## Summary",
        f"- API total/error/rate: {int(summary.get('api_total_count') or 0)} / {int(summary.get('api_error_count') or 0)} / {_format_rate(summary.get('api_error_rate'))}",
        f"- Server error rate: {_format_rate(summary.get('server_error_rate'))}",
        f"- Client error rate: {_format_rate(summary.get('client_error_rate'))}",
        f"- Provider calls/errors/rate: {int(summary.get('provider_call_count') or 0)} / {int(summary.get('provider_error_count') or 0)} / {_format_rate(summary.get('provider_error_rate'))}",
        f"- Provider timeout rate: {_format_rate(summary.get('provider_timeout_rate'))}",
        f"- Provider retry final failure rate: {_format_rate(summary.get('provider_retry_final_failure_rate'))}",
        f"- Fixture excluded count: {int(summary.get('fixture_excluded_count') or 0)}",
        "",
        "## API Groups",
        "",
    ]
    api_groups = receipt.get("api_groups") if isinstance(receipt.get("api_groups"), Sequence) else []
    if not api_groups:
        lines.append("No API-equivalent records matched the selected window.")
    else:
        lines.append("| Total | Route/action | Owner rule | Success | Client errors | Server errors | Timeouts | Expected denies | Counted errors | Error rate |")
        lines.append("|---:|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for group in api_groups:
            if not isinstance(group, Mapping):
                continue
            lines.append(
                "| {total} | `{route}` | `{owner}` | {success} | {client} | {server} | {timeout} | {expected} | {errors} | {rate} |".format(
                    total=int(group.get("total_count") or 0),
                    route=_escape_table_text(group.get("route_or_action")),
                    owner=_escape_table_text(group.get("owner_rule")),
                    success=int(group.get("success_count") or 0),
                    client=int(group.get("client_error_count") or 0),
                    server=int(group.get("server_error_count") or 0),
                    timeout=int(group.get("timeout_count") or 0),
                    expected=int(group.get("expected_policy_deny_count") or 0),
                    errors=int(group.get("error_count") or 0),
                    rate=_format_rate(group.get("error_rate")),
                )
            )
    lines.extend(["", "## Provider Groups", ""])
    provider_groups = receipt.get("provider_groups") if isinstance(receipt.get("provider_groups"), Sequence) else []
    if not provider_groups:
        lines.append("No provider terminal call records matched the selected window.")
    else:
        lines.append("| Calls | Provider | Model | Action | Success | Errors | Timeouts | Rate limits | Retry attempts | Retry final failures | Error rate | Retry success rate |")
        lines.append("|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for group in provider_groups:
            if not isinstance(group, Mapping):
                continue
            lines.append(
                "| {calls} | `{provider}` | `{model}` | `{action}` | {success} | {errors} | {timeouts} | {rate_limits} | {retry_attempts} | {retry_failures} | {error_rate} | {retry_success_rate} |".format(
                    calls=int(group.get("call_count") or 0),
                    provider=_escape_table_text(group.get("provider")),
                    model=_escape_table_text(group.get("model")),
                    action=_escape_table_text(group.get("action")),
                    success=int(group.get("success_count") or 0),
                    errors=int(group.get("error_count") or 0),
                    timeouts=int(group.get("timeout_count") or 0),
                    rate_limits=int(group.get("rate_limit_count") or 0),
                    retry_attempts=int(group.get("retry_attempt_count") or 0),
                    retry_failures=int(group.get("retry_final_failure_count") or 0),
                    error_rate=_format_rate(group.get("error_rate")),
                    retry_success_rate=_format_rate(group.get("retry_success_rate")),
                )
            )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_mttr_recovery_receipt_markdown(receipt: ReceiptData) -> str:
    window = receipt.get("window") if isinstance(receipt.get("window"), Mapping) else {}
    summary = receipt.get("summary") if isinstance(receipt.get("summary"), Mapping) else {}
    mttr = summary.get("mttr_ms") if isinstance(summary.get("mttr_ms"), Mapping) else {}
    lines = [
        "# MTTR / Recovery Receipt",
        "",
        "## Scope",
        "- Inputs: existing incident/recovery lifecycle JSONL trace facts.",
        "- MTTR definition: `detected_at` → `verified_recovered_at`.",
        "- Recovery success requires a verified recovered timestamp, not only a retry attempt.",
        "- Storage authority: none; this is a derived receipt over existing append-only traces.",
        f"- Receipt timezone: `{_escape_table_text(window.get('timezone'))}`.",
        f"- {source_integrity_summary(receipt.get('source_integrity'))}",
        "",
        "## Summary",
        f"- Incidents: {int(summary.get('incident_count') or 0)}",
        f"- Recovery attempts/successes/failures: {int(summary.get('recovery_attempt_count') or 0)} / {int(summary.get('recovery_success_count') or 0)} / {int(summary.get('recovery_terminal_failure_count') or 0)}",
        f"- Recovery success rate: {_format_rate(summary.get('recovery_success_rate'))}",
        f"- Retry attempts/eventual successes/terminal failures: {int(summary.get('retry_attempt_count') or 0)} / {int(summary.get('retry_eventual_success_count') or 0)} / {int(summary.get('retry_terminal_failure_count') or 0)}",
        f"- Retry success rate: {_format_rate(summary.get('retry_success_rate'))}",
        f"- MTTR p50 / p95 / p99 ms: {_format_number(mttr.get('p50'))} / {_format_number(mttr.get('p95'))} / {_format_number(mttr.get('p99'))}",
        f"- MTTR avg / max ms: {_format_number(mttr.get('avg'))} / {_format_number(mttr.get('max'))}",
        f"- Fixture excluded count: {int(summary.get('fixture_excluded_count') or 0)}",
        "",
        "## Incidents",
        "",
    ]
    incidents = receipt.get("incidents") if isinstance(receipt.get("incidents"), Sequence) else []
    if not incidents:
        lines.append("No incident lifecycle records matched the selected window.")
        return "\n".join(lines).rstrip() + "\n"
    lines.append("| Incident | Class | Strategy | Attempts | Success | Terminal failure | MTTR ms | Detected | Verified recovered | Notes |")
    lines.append("|---|---|---|---:|---|---|---:|---|---|---|")
    for incident in incidents:
        if not isinstance(incident, Mapping):
            continue
        lines.append(
            "| `{incident}` | `{klass}` | `{strategy}` | {attempts} | {success} | {failure} | {mttr_ms} | {detected} | {verified} | {notes} |".format(
                incident=_escape_table_text(incident.get("incident_id")),
                klass=_escape_table_text(incident.get("incident_class")),
                strategy=_escape_table_text(incident.get("recovery_strategy")),
                attempts=int(incident.get("attempt_count") or 0),
                success="yes" if incident.get("success") is True else "no",
                failure="yes" if incident.get("terminal_failure") is True else "no",
                mttr_ms=_format_number(incident.get("mttr_ms")),
                detected=_escape_table_text(incident.get("detected_at")) or "-",
                verified=_escape_table_text(incident.get("verified_recovered_at")) or "-",
                notes=_escape_table_text(incident.get("notes")) or "-",
            )
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def resolve_operational_metrics_receipt_output_path(
    *,
    metric_name: str,
    root: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    directory_name: str = "performance",
    extension: str = ".md",
) -> Path:
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = receipt_date or datetime.now(receipt_tz).date()
    runtime_root = resolve_warning_trace_runtime_root(root)
    safe_metric_name = "_".join(part for part in metric_name.strip().lower().split() if part) or "operational_metrics"
    return runtime_root / ".kait-runtime" / "evidence" / "receipts" / directory_name / f"{day.isoformat()}_{safe_metric_name}{extension}"


def _write_receipt_files(
    *,
    receipt: ReceiptData,
    markdown: str,
    output_path: str | Path,
    json_output_path: str | Path | None = None,
) -> dict[str, Any]:
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(markdown, encoding="utf-8")
    json_destination = Path(json_output_path) if json_output_path is not None else destination.with_suffix(".json")
    json_destination.parent.mkdir(parents=True, exist_ok=True)
    json_destination.write_text(_json_dump_receipt(receipt), encoding="utf-8")
    return {
        "output_path": str(destination),
        "json_output_path": str(json_destination),
        "receipt_type": receipt.get("receipt_type"),
        "summary": receipt.get("summary"),
    }


def write_latency_percentile_receipt(
    *,
    trace_paths: Sequence[str | Path],
    output_path: str | Path,
    json_output_path: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    receipt = aggregate_latency_percentile_files(
        trace_paths,
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
    )
    markdown = build_latency_percentile_receipt_markdown(receipt)
    result = _write_receipt_files(
        receipt=receipt,
        markdown=markdown,
        output_path=output_path,
        json_output_path=json_output_path,
    )
    result["latency_group_count"] = len(receipt.get("latency_groups") or [])
    result["latency_sample_count"] = int((receipt.get("summary") or {}).get("latency_sample_count") or 0)
    return result


def write_api_provider_error_rate_receipt(
    *,
    trace_paths: Sequence[str | Path],
    output_path: str | Path,
    json_output_path: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    include_expected_policy_denies_in_error_rate: bool = False,
) -> dict[str, Any]:
    receipt = aggregate_api_provider_error_rate_files(
        trace_paths,
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        include_expected_policy_denies_in_error_rate=include_expected_policy_denies_in_error_rate,
    )
    markdown = build_api_provider_error_rate_receipt_markdown(receipt)
    result = _write_receipt_files(
        receipt=receipt,
        markdown=markdown,
        output_path=output_path,
        json_output_path=json_output_path,
    )
    result["api_group_count"] = len(receipt.get("api_groups") or [])
    result["provider_group_count"] = len(receipt.get("provider_groups") or [])
    return result


def write_mttr_recovery_receipt(
    *,
    trace_paths: Sequence[str | Path],
    output_path: str | Path,
    json_output_path: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
) -> dict[str, Any]:
    receipt = aggregate_mttr_recovery_files(
        trace_paths,
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
    )
    markdown = build_mttr_recovery_receipt_markdown(receipt)
    result = _write_receipt_files(
        receipt=receipt,
        markdown=markdown,
        output_path=output_path,
        json_output_path=json_output_path,
    )
    result["incident_count"] = len(receipt.get("incidents") or [])
    return result


__all__ = [
    "aggregate_api_provider_error_rate_files",
    "aggregate_api_provider_error_rate_records",
    "aggregate_latency_percentile_files",
    "aggregate_latency_percentile_records",
    "aggregate_mttr_recovery_files",
    "aggregate_mttr_recovery_records",
    "build_api_provider_error_rate_receipt_markdown",
    "build_latency_percentile_receipt_markdown",
    "build_mttr_recovery_receipt_markdown",
    "resolve_default_warning_trace_files",
    "resolve_operational_metrics_receipt_output_path",
    "write_api_provider_error_rate_receipt",
    "write_latency_percentile_receipt",
    "write_mttr_recovery_receipt",
]
