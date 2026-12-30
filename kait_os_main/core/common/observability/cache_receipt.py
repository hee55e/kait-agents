"""Prompt-cache receipt: read-model over ``llm.cache.invocation`` traces.

Derived evidence only. It never becomes runtime authority and never mutates the
append-only trace files. The receipt answers one question per call path: how much
of the prompt was served from the provider's cache, and which cold calls were
avoidable (a shared prefix existed and then broke) versus a genuinely new session.

The trace stream is consumed once; only compact per-invocation tuples are kept so
a full-day trace does not have to be materialized in memory.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from kait_os_main.core.common.observability.operational_metrics_common import (
    ReceiptData,
    _coerce_int,
    _record_in_date_scope,
    _record_is_fixture,
    _safe_text,
    _window_dict,
)
from kait_os_main.core.common.observability.operational_metrics_receipts import (
    resolve_operational_metrics_receipt_output_path,
)
from kait_os_main.core.common.observability.trace_reader import TraceReadStats
from kait_os_main.core.common.observability.warning_trace_clusters import (
    iter_jsonl_trace_records,
    resolve_warning_trace_receipt_timezone,
)

CACHE_CALL_PHASE = "llm.cache.invocation"
COLD_RATIO_THRESHOLD = 0.6
SHARED_PREFIX_MIN_INPUT = 20000
# A compaction rewrites the history the prompt is built from, so the next call
# necessarily misses the previous prefix. The summary phases carry the turn_id,
# which is what lets the receipt tell that structural break from an unexplained one.
COMPACTION_FINISH_PHASES = frozenset(
    {
        "compaction.summary_generation.finished",
        "compaction.post_summary_convergence.finished",
    }
)


def _ratio(read: int | None, total: int | None) -> float | None:
    if not total or total <= 0:
        return None
    return round((read or 0) / total, 4)


def _percentile_nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int(-(-len(ordered) * percentile // 100))))
    return ordered[rank - 1]


def _call_kind(record: Mapping[str, Any]) -> str:
    iteration = _coerce_int(record.get("iteration"))
    return "first_call" if iteration in (0, None) else "tool_loop"


def aggregate_cache_records(
    records: Iterable[Mapping[str, Any]],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    source_paths: Sequence[str | Path] = (),
    cold_threshold: float = COLD_RATIO_THRESHOLD,
) -> dict[str, Any]:
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    # ``llm.cache.invocation`` carries turn_id but not session_id; sibling trace
    # phases carry both. A cold first call is only a *broken* prefix when the
    # previous call belonged to the SAME session — a different session sharing
    # the process/model is an unavoidable new session, not a loss.
    turn_to_session: dict[str, str] = {}
    # A compaction rewrites history, so the next turn's prefix necessarily
    # changes. Sibling phases report summary_found per turn; separating those
    # breaks from unexplained ones keeps the receipt actionable.
    compacted_turns: dict[str, bool] = {}
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    # Keyed by (session, model): the provider cache prefix is per model and is
    # shared across worker processes, so a session that moves to another worker
    # still has a previous call to compare against.
    calls_by_session: dict[tuple[str, str], list[tuple[str | None, str | None, int, float]]] = {}
    first_call_rows: list[dict[str, Any]] = []
    cold_rows: list[dict[str, Any]] = []
    # Compaction finish timestamps per turn, and every main-wire call timestamp
    # per turn, so a cold call can be attributed to the rewrite that caused it.
    compaction_finished_at: dict[str, list[str]] = {}
    call_timestamps_by_turn: dict[str, list[str]] = {}
    scoped_counts: dict[str, int] = {}
    malformed = 0
    fixture_excluded = 0
    invocation_count = 0

    for record in records:
        if not isinstance(record, Mapping):
            continue
        turn_id = _safe_text(record.get("turn_id"))
        session_id = _safe_text(record.get("session_id"))
        if turn_id and session_id:
            turn_to_session[turn_id] = session_id
        summary_found = record.get("summary_found")
        if turn_id and isinstance(summary_found, bool):
            compacted_turns[turn_id] = summary_found
        if turn_id and record.get("phase") in COMPACTION_FINISH_PHASES:
            finished_at = _safe_text(record.get("timestamp"))
            if finished_at:
                compaction_finished_at.setdefault(turn_id, []).append(finished_at)
        if record.get("phase") != CACHE_CALL_PHASE:
            continue
        if not include_fixtures and _record_is_fixture(record):
            fixture_excluded += 1
            continue
        if not _record_in_date_scope(record, target_date=receipt_date, receipt_tz=receipt_tz):
            continue
        total = _coerce_int(record.get("reported_input"))
        read = _coerce_int(record.get("reported_read"))
        ratio = _ratio(read, total)
        if ratio is None:
            malformed += 1
            continue
        invocation_count += 1
        process = _safe_text(record.get("process_name")) or "unknown"
        # A scoped call (for example the compaction summary) owns a different
        # prompt and cache namespace. It is metered, but it must not enter the
        # main-wire first-call / previous-call comparison.
        call_scope = _safe_text(record.get("call_scope"))
        kind = call_scope or _call_kind(record)
        if call_scope:
            scoped_counts[call_scope] = scoped_counts.get(call_scope, 0) + 1
        group = groups.setdefault(
            (process, kind),
            {
                "process_name": process,
                "call_kind": kind,
                "ratios": [],
                "input_tokens": 0,
                "cached_tokens": 0,
                "cold_count": 0,
                "providers": set(),
                "models": set(),
                "first_seen": None,
                "last_seen": None,
            },
        )
        group["ratios"].append(ratio)
        group["input_tokens"] += total or 0
        group["cached_tokens"] += read or 0
        timestamp = _safe_text(record.get("timestamp"))
        provider = _safe_text(record.get("provider"))
        model = _safe_text(record.get("model"))
        if provider:
            group["providers"].add(provider)
        if model:
            group["models"].add(model)
        if timestamp:
            if group["first_seen"] is None or timestamp < group["first_seen"]:
                group["first_seen"] = timestamp
            if group["last_seen"] is None or timestamp > group["last_seen"]:
                group["last_seen"] = timestamp
        stream = (process, model or "unknown")
        sess_ref = turn_to_session.get(turn_id or "") or turn_id or "unknown"
        if not call_scope:
            calls_by_session.setdefault((sess_ref, model or "unknown"), []).append((timestamp, turn_id, total or 0, ratio))
            if turn_id and timestamp:
                call_timestamps_by_turn.setdefault(turn_id, []).append(timestamp)
        if ratio < cold_threshold:
            group["cold_count"] += 1
            cold_rows.append(
                {
                    "timestamp": timestamp,
                    "process_name": process,
                    "pid": _coerce_int(record.get("pid")),
                    "turn_id": turn_id,
                    "iteration": _coerce_int(record.get("iteration")),
                    "call_kind": kind,
                    "provider": provider,
                    "model": model,
                    "input_tokens": total,
                    "cached_tokens": read,
                    "cache_ratio": ratio,
                }
            )
        if kind == "first_call" and not call_scope:
            first_call_rows.append(
                {
                    "stream": stream,
                    "session_ref": sess_ref,
                    "timestamp": timestamp,
                    "process_name": process,
                    "turn_id": turn_id,
                    "input_tokens": total,
                    "cached_tokens": read,
                    "cache_ratio": ratio,
                    "pid": _coerce_int(record.get("pid")),
                    "model": model,
                }
            )

    for calls in calls_by_session.values():
        calls.sort(key=lambda item: item[0] or "")

    # A cold call is structural when it is the first call of its turn after a
    # compaction finished. This applies to tool_loop calls too: in practice the
    # post-compaction call is almost always a continuation of the same turn, not
    # a `first_call`, so classifying only first calls hid most of these breaks
    # (2026-12-17: 8 of 27 cold calls, only 2 classified).
    cold_after_compaction = 0
    for row in cold_rows:
        turn_id = row.get("turn_id") or ""
        row_ts = row.get("timestamp") or ""
        finishes = [ts for ts in compaction_finished_at.get(turn_id, []) if ts <= row_ts]
        is_post_compaction = False
        if finishes:
            latest = max(finishes)
            earlier_calls = [
                ts
                for ts in call_timestamps_by_turn.get(turn_id, [])
                if latest < ts < row_ts
            ]
            is_post_compaction = not earlier_calls
        # A compaction that finished during the PREVIOUS turn still rewrites the
        # wire of this turn's first call: the turn loads the compacted history
        # (summary + tail) instead of the in-flight prompt. Compaction finish
        # events carry the turn that was running, so the same-turn rule above
        # cannot see this case. ``summary_found`` is recorded at turn start for
        # exactly this condition, and the first-call classifier already uses it.
        if not is_post_compaction and row.get("call_kind") == "first_call":
            is_post_compaction = bool(compacted_turns.get(turn_id))
        row["post_compaction"] = is_post_compaction
        if is_post_compaction:
            cold_after_compaction += 1

    first_calls = {
        "warm": 0,
        "broken_prefix": 0,
        "unavoidable_new_session": 0,
        "post_compaction": 0,
    }
    broken_rows: list[dict[str, Any]] = []
    for event in first_call_rows:
        if event["cache_ratio"] >= cold_threshold:
            first_calls["warm"] += 1
            continue
        if compacted_turns.get(event["turn_id"] or ""):
            first_calls["post_compaction"] += 1
            continue
        sess_ref = event["session_ref"]
        previous: tuple[str | None, str | None, int, float] | None = None
        for earlier in calls_by_session.get((sess_ref, event.get("model") or "unknown"), []):
            earlier_ts, earlier_turn, earlier_total, earlier_ratio = earlier
            if event["timestamp"] and earlier_ts and earlier_ts >= event["timestamp"]:
                continue
            previous = earlier
        prev_input = previous[2] if previous else 0
        prev_ratio = previous[3] if previous else 0.0
        if previous is not None and prev_input >= SHARED_PREFIX_MIN_INPUT and prev_ratio >= cold_threshold:
            first_calls["broken_prefix"] += 1
            broken_rows.append(
                {
                    **{k: v for k, v in event.items() if k != "stream"},
                    "session_ref": sess_ref,
                    "previous_input_tokens": prev_input,
                    "previous_cache_ratio": prev_ratio,
                    "previous_turn_id": previous[1],
                }
            )
        else:
            first_calls["unavoidable_new_session"] += 1

    call_groups: list[dict[str, Any]] = []
    for group in groups.values():
        ratios = sorted(group["ratios"])
        call_groups.append(
            {
                "process_name": group["process_name"],
                "call_kind": group["call_kind"],
                "sample_count": len(ratios),
                "median_cache_ratio": _percentile_nearest_rank(ratios, 50),
                "p10_cache_ratio": _percentile_nearest_rank(ratios, 10),
                "cold_count": group["cold_count"],
                "cold_rate": round(group["cold_count"] / len(ratios), 4) if ratios else None,
                "input_tokens": group["input_tokens"],
                "cached_tokens": group["cached_tokens"],
                "providers": sorted(group["providers"]),
                "models": sorted(group["models"]),
                "first_seen": group["first_seen"],
                "last_seen": group["last_seen"],
            }
        )
    call_groups.sort(key=lambda item: (-int(item["sample_count"]), item["process_name"], item["call_kind"]))

    cold_rows.sort(key=lambda item: item["timestamp"] or "")
    broken_rows.sort(key=lambda item: item["timestamp"] or "")
    total_input = sum(item["input_tokens"] for item in call_groups)
    total_cached = sum(item["cached_tokens"] for item in call_groups)
    return {
        "receipt_type": "llm_prompt_cache",
        "schema_version": 1,
        "window": _window_dict(receipt_date=receipt_date, receipt_tz=receipt_tz),
        "sources": [str(Path(path)) for path in source_paths],
        "filters": {
            "include_fixtures": include_fixtures,
            "cold_ratio_threshold": cold_threshold,
            "shared_prefix_min_input": SHARED_PREFIX_MIN_INPUT,
        },
        "summary": {
            "invocation_count": invocation_count,
            "malformed_record_count": malformed,
            "fixture_excluded_count": fixture_excluded,
            "input_tokens": total_input,
            "cached_tokens": total_cached,
            "cache_ratio": _ratio(total_cached, total_input),
            "cold_count": len(cold_rows),
            "cold_rate": round(len(cold_rows) / invocation_count, 4) if invocation_count else None,
            "cold_after_compaction": cold_after_compaction,
            "first_call_classification": first_calls,
            "scoped_call_counts": scoped_counts,
        },
        "call_groups": call_groups,
        "cold_invocations": cold_rows[:50],
        "broken_prefix_first_calls": broken_rows[:50],
    }


def aggregate_cache_files(
    trace_paths: Sequence[str | Path],
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    cold_threshold: float = COLD_RATIO_THRESHOLD,
) -> dict[str, Any]:
    read_stats = TraceReadStats()
    receipt = aggregate_cache_records(
        iter_jsonl_trace_records(trace_paths, stats=read_stats),
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        source_paths=trace_paths,
        cold_threshold=cold_threshold,
    )
    receipt["source_integrity"] = read_stats.as_dict()
    return receipt


def _source_integrity_is_incomplete(integrity: Mapping[str, Any]) -> bool:
    # trace_reader.as_dict() emits exactly one of incomplete / readable / no_data.
    status = str(integrity.get("status") or "").strip().lower()
    if status == "incomplete":
        return True
    if status and status not in ("readable", "complete", "no_data"):
        return True
    for key in (
        "segment_prune_markers",
        "segment_gaps",
        "segment_open_markers",
        "writer_loss_markers",
    ):
        try:
            if int(integrity.get(key) or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def build_cache_receipt_markdown(receipt: Mapping[str, Any]) -> str:
    summary = receipt.get("summary") or {}
    window = receipt.get("window") or {}
    lines = [
        "# LLM 프롬프트 캐시 영수증",
        "",
        f"- 기간: {window.get('started_at') or '(전체)'} ~ {window.get('ended_at') or '(전체)'} ({window.get('timezone')})",
        f"- 호출 수: {summary.get('invocation_count')} / 콜드(<{int(COLD_RATIO_THRESHOLD * 100)}%) {summary.get('cold_count')}",
        f"- 콜드 중 컴팩션 직후: {summary.get('cold_after_compaction', 0)}",
        f"- 전체 캐시 비율: {(summary.get('cache_ratio') or 0) * 100:.2f}%",
        f"- 첫 호출 분류: warm={summary.get('first_call_classification', {}).get('warm', 0)} "
        f"broken_prefix={summary.get('first_call_classification', {}).get('broken_prefix', 0)} "
        f"post_compaction={summary.get('first_call_classification', {}).get('post_compaction', 0)} "
        f"unavoidable={summary.get('first_call_classification', {}).get('unavoidable_new_session', 0)}",
    ]
    scoped = summary.get("scoped_call_counts") or {}
    if scoped:
        lines.append(
            "- 별도 스코프 호출: "
            + ", ".join(f"{scope}={count}" for scope, count in sorted(scoped.items()))
        )
    integrity = receipt.get("source_integrity") or {}
    if integrity and _source_integrity_is_incomplete(integrity):
        lines.append(
            "- 소스 불완전: status={} segment_prune_markers={} segment_gaps={} "
            "segment_open_markers={} writer_loss_markers={} (누락 구간이 있어 호출 수·비율은 하한)".format(
                integrity.get("status"),
                integrity.get("segment_prune_markers", 0),
                integrity.get("segment_gaps", 0),
                integrity.get("segment_open_markers", 0),
                integrity.get("writer_loss_markers", 0),
            )
        )
    lines += [
        "",
        "## 호출 경로별",
        "",
        "| 프로세스 | 경로 | 표본 | 중앙값 | p10 | 콜드 | 콜드율 |",
        "|---|---|---|---|---|---|---|",
    ]
    for group in receipt.get("call_groups") or []:
        lines.append(
            f"| {group['process_name']} | {group['call_kind']} | {group['sample_count']} | "
            f"{(group['median_cache_ratio'] or 0) * 100:.1f}% | {(group['p10_cache_ratio'] or 0) * 100:.1f}% | "
            f"{group['cold_count']} | {(group['cold_rate'] or 0) * 100:.1f}% |"
        )
    broken = receipt.get("broken_prefix_first_calls") or []
    if broken:
        lines += ["", "## 프리픽스가 깨진 첫 호출", ""]
        for row in broken:
            lines.append(
                f"- {row.get('timestamp')} {row.get('process_name')} turn={str(row.get('turn_id'))[:8]} "
                f"in={row.get('input_tokens')} rd={row.get('cached_tokens')} "
                f"{(row.get('cache_ratio') or 0) * 100:.1f}% "
                f"(직전 {(row.get('previous_cache_ratio') or 0) * 100:.1f}%)"
            )
    return "\n".join(lines) + "\n"


def write_cache_receipt(
    *,
    trace_paths: Sequence[str | Path],
    output_path: str | Path,
    json_output_path: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    include_fixtures: bool = False,
    cold_threshold: float = COLD_RATIO_THRESHOLD,
) -> dict[str, Any]:
    receipt: ReceiptData = aggregate_cache_files(
        trace_paths,
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        include_fixtures=include_fixtures,
        cold_threshold=cold_threshold,
    )
    markdown = build_cache_receipt_markdown(receipt)
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(markdown, encoding="utf-8")
    json_destination = Path(json_output_path) if json_output_path is not None else destination.with_suffix(".json")
    json_destination.parent.mkdir(parents=True, exist_ok=True)
    json_destination.write_text(json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return {
        "output_path": str(destination),
        "json_output_path": str(json_destination),
        "receipt_type": receipt.get("receipt_type"),
        "summary": receipt.get("summary"),
    }


def resolve_cache_receipt_output_path(
    *,
    root: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
) -> Path:
    return resolve_operational_metrics_receipt_output_path(
        metric_name="llm_prompt_cache_receipt",
        root=root,
        receipt_date=receipt_date,
        timezone_name=timezone_name,
        directory_name="performance",
    )


__all__ = [
    "CACHE_CALL_PHASE",
    "COLD_RATIO_THRESHOLD",
    "aggregate_cache_files",
    "aggregate_cache_records",
    "build_cache_receipt_markdown",
    "resolve_cache_receipt_output_path",
    "write_cache_receipt",
]
