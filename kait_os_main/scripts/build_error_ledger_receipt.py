"""Build a human-readable Korean error ledger receipt from the engine problem traces.

The receipt is written for someone reading it *during* an outage, so the first
screen answers one question only: what is on fire, and did we already try
something that failed. `✅` means the owner looked at it, never that it is
solved; `⚠️ 재발` means an acknowledged action did not hold.

Examples:
    # Use KAIT runtime defaults (.kait-runtime/logs + KAIT DOCS output)
    python -m kait_os_main.scripts.build_error_ledger_receipt

    # Only the last 6 hours, ERROR/CRITICAL tier, top 20 groups
    python -m kait_os_main.scripts.build_error_ledger_receipt --since-hours 6 --errors-only --limit 20
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Sequence

from kait_os_main.core.common.observability.error_explanation import (
    CONFIDENCE_CONFIRMED,
    FAULT_OURS,
    FAULT_PROVIDER,
    FAULT_UNKNOWN,
    FAULT_USER,
    SEVERITY_BENIGN,
    SEVERITY_BLOCKING,
    SEVERITY_DEGRADED,
    SEVERITY_WATCH,
)
from kait_os_main.core.common.observability.error_ledger import (
    DEFAULT_GROUP_LIMIT,
    STATUS_ACKNOWLEDGED,
    STATUS_NEW,
    STATUS_RECURRED_AFTER_ACK,
    ErrorGroup,
    LedgerResult,
    build_error_ledger,
)
from kait_os_main.core.common.observability.trace_reader import source_integrity_summary
from kait_os_main.core.common.observability.warning_trace_clusters import (
    resolve_default_warning_trace_files,
    resolve_warning_trace_receipt_timezone,
    resolve_warning_trace_runtime_root,
)

# Spec 1: v1 reads the problem traces only. The observability files truncate
# strings at 1000 chars and cannot carry a traceback.
LEDGER_TRACE_PREFIX = "engine-problems"

# One glance == one line per severity. Order is the reading order, worst first.
_SEVERITY_LABELS: tuple[tuple[str, str], ...] = (
    (SEVERITY_BLOCKING, "🔴 막힘"),
    (SEVERITY_DEGRADED, "🟠 성능저하"),
    (SEVERITY_WATCH, "🟡 지켜볼 것"),
    (SEVERITY_BENIGN, "⚪ 무해"),
)
_SEVERITY_LABEL_BY_KEY = dict(_SEVERITY_LABELS)

# `✅` is deliberately *not* a "fixed" marker (spec 0.5).
_STATUS_MARKERS = {
    STATUS_RECURRED_AFTER_ACK: "⚠️ 재발",
    STATUS_ACKNOWLEDGED: "✅ 확인함",
    STATUS_NEW: "· 새로 남",
}

_FAULT_LABELS = {
    FAULT_OURS: "우리 코드",
    FAULT_PROVIDER: "외부 서비스",
    FAULT_USER: "사용자 조작",
    FAULT_UNKNOWN: "아직 모름",
}

_ROOT_PLACEHOLDER = "<KAIT_ROOT>"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trace-file",
        action="append",
        default=[],
        help="JSONL engine problem trace file. Can be passed multiple times. Defaults to KAIT runtime logs.",
    )
    parser.add_argument(
        "--root",
        help="KAIT repository/runtime root. Defaults to KAIT_ROOT or nearest parent containing .kait-runtime/KAIT DOCS.",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        help="Receipt date timezone, e.g. UTC or Asia/Seoul. Defaults to KAIT_WARNING_TRACE_RECEIPT_TIMEZONE or UTC.",
    )
    parser.add_argument(
        "--date",
        help="Receipt date in YYYY-MM-DD. Selects the runtime trace files of that operational day and names the output file.",
    )
    parser.add_argument(
        "--previous-day",
        action="store_true",
        help="Use yesterday in the selected timezone. Useful for after-midnight daily automation.",
    )
    parser.add_argument(
        "--all-dates",
        action="store_true",
        help="Do not restrict the default trace file lookup to one operational day.",
    )
    parser.add_argument(
        "--since-hours",
        type=float,
        default=None,
        help="Only consider records newer than this many hours. Defaults to no time window.",
    )
    parser.add_argument(
        "--errors-only",
        action="store_true",
        help="Drop the WARNING tier and report ERROR/CRITICAL only.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_GROUP_LIMIT,
        help=f"Maximum error groups rendered. Defaults to {DEFAULT_GROUP_LIMIT}.",
    )
    parser.add_argument(
        "--detail",
        choices=("full", "compact"),
        default="full",
        help="'compact' drops the raw log lines, the traceback and the fix brief evidence.",
    )
    parser.add_argument(
        "--raw-verbatim",
        action="store_true",
        help="Keep host absolute paths inside the raw log lines. Off by default: the KAIT root is replaced with <KAIT_ROOT>.",
    )
    parser.add_argument(
        "--include-all-trace-files",
        action="store_true",
        help="Do not restrict the resolved trace files to engine-problems-*.jsonl.",
    )
    parser.add_argument(
        "--output",
        help="Markdown receipt path. Defaults under .kait-runtime/evidence/receipts/performance/.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the Markdown to stdout instead of writing a file.",
    )
    return parser


def _parse_date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def _resolve_receipt_date(
    *,
    all_dates: bool,
    explicit_date: str | None,
    previous_day: bool,
    timezone_name: str | None,
) -> date | None:
    if all_dates:
        return None
    parsed = _parse_date(explicit_date)
    if parsed is not None:
        if previous_day:
            raise ValueError("--date and --previous-day cannot be combined")
        return parsed
    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = datetime.now(receipt_tz).date()
    if previous_day:
        return day - timedelta(days=1)
    return day


def resolve_error_ledger_receipt_output_path(
    *,
    root: str | Path | None = None,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
) -> Path:
    """Sibling of the warning receipt path, under the same operations folder."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = receipt_date or datetime.now(receipt_tz).date()
    runtime_root = resolve_warning_trace_runtime_root(root)
    return runtime_root / ".kait-runtime" / "evidence" / "receipts" / "performance" / f"{day.isoformat()}_error_ledger_receipt.md"


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        receipt_date = _resolve_receipt_date(
            all_dates=bool(args.all_dates),
            explicit_date=args.date,
            previous_day=bool(args.previous_day),
            timezone_name=args.timezone,
        )
    except ValueError as exc:
        parser.error(str(exc))

    trace_files = [Path(path) for path in (args.trace_file or [])]
    if not trace_files:
        trace_files = resolve_default_warning_trace_files(
            root=args.root,
            receipt_date=receipt_date,
            timezone_name=args.timezone,
        )
        if not args.include_all_trace_files:
            problem_traces = [path for path in trace_files if path.name.startswith(LEDGER_TRACE_PREFIX)]
            # Only narrow when something survives: an empty narrowing would be a
            # silent "no errors today", which is the one report we must never fake.
            trace_files = problem_traces or trace_files
    if not trace_files:
        parser.error("No trace files provided and no KAIT runtime trace files were found.")

    since_seconds = None if args.since_hours is None else max(0, int(args.since_hours * 3600))
    result = build_error_ledger(
        since_seconds=since_seconds,
        include_warning_tier=not args.errors_only,
        trace_files=trace_files,
        limit=max(0, int(args.limit)),
    )

    runtime_root = resolve_warning_trace_runtime_root(args.root)
    markdown = render_error_ledger_receipt(
        result,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
        detail=args.detail,
        redact_root=None if args.raw_verbatim else runtime_root,
    )

    if args.stdout:
        print(markdown)
        return 0

    output_path = Path(args.output) if args.output else resolve_error_ledger_receipt_output_path(
        root=args.root,
        receipt_date=receipt_date,
        timezone_name=args.timezone,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown, encoding="utf-8")

    print(
        "error ledger receipt written: "
        f"{_display_path(output_path, runtime_root)} groups={result.group_count} "
        f"incidents={result.incident_count} considered={result.considered_count} "
        f"suppressed={result.suppressed_count} scanned={result.scanned_count} "
        f"trace_files={len(trace_files)} detail={args.detail}"
    )
    return 0


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------


def render_error_ledger_receipt(
    result: LedgerResult,
    *,
    receipt_date: date | None = None,
    timezone_name: str | None = None,
    detail: str = "full",
    redact_root: Path | None = None,
) -> str:
    """Render the ledger as the Korean Markdown receipt."""

    receipt_tz = resolve_warning_trace_receipt_timezone(timezone_name)
    day = receipt_date or datetime.now(receipt_tz).date()
    compact = detail == "compact"

    lines: list[str] = [
        f"# KAIT 에러 원장 — {day.isoformat()}",
        "",
    ]
    lines.extend(_render_status_line(result))
    lines.extend(_render_reading_guide())
    lines.extend(_render_scope(result, receipt_tz=receipt_tz, redacted=redact_root is not None))
    lines.extend(_render_suppression(result))
    lines.extend(_render_group_table(result, receipt_tz))
    lines.extend(_render_group_details(result, receipt_tz=receipt_tz, compact=compact, redact_root=redact_root))
    return "\n".join(lines).rstrip() + "\n"


def _render_status_line(result: LedgerResult) -> list[str]:
    """The one-glance block. Recurrences first — a failed fix outranks volume."""

    groups = result.groups
    recurred = [group for group in groups if group.status == STATUS_RECURRED_AFTER_ACK]
    acknowledged = [group for group in groups if group.status == STATUS_ACKNOWLEDGED]
    new = [group for group in groups if group.status == STATUS_NEW]
    counts = {key: sum(1 for group in groups if group.explanation.severity == key) for key, _ in _SEVERITY_LABELS}

    lines = ["## 한눈에", ""]
    if not groups:
        lines += ["**에러 없음.** 이 범위에서 올라온 에러가 없습니다.", ""]
        return lines

    if recurred:
        lines.append(
            f"### ⚠️ 조치했는데 또 났습니다 — {len(recurred)}건 (여기부터 보세요)"
        )
        lines.append("")
        for group in recurred:
            note = (group.recurrence.ack_note if group.recurrence else "") or "기록 없음"
            lines.append(
                f"- **{_inline(group.explanation.title)}** "
                f"(`{group.fingerprint}`) — 시도했던 조치: {_inline(note)}"
            )
        lines.append("")
    else:
        lines.append("- ⚠️ 조치 후 재발: **0건**")

    severity_cells = " · ".join(
        f"{label} **{counts[key]}**" for key, label in _SEVERITY_LABELS
    )
    lines.append(f"- 심각도: {severity_cells}")
    lines.append(
        f"- 상태: ⚠️ 재발 **{len(recurred)}** · ✅ 확인함 **{len(acknowledged)}** · 새로 남 **{len(new)}**"
    )
    lines.append(
        f"- 흐름: 로그 {result.scanned_count}줄 읽음 → 노이즈 {result.suppressed_count}줄 접음 → "
        f"대상 {result.considered_count}줄 → 사건 {result.incident_count}건 → 에러 {result.group_count}종"
    )
    if result.truncated:
        lines.append(
            f"- ⚠️ 에러 {result.group_count}종 중 상위 {len(groups)}종만 실었습니다 (`--limit`으로 늘릴 수 있습니다)."
        )
    lines.append("")
    return lines


def _render_reading_guide() -> list[str]:
    return [
        "## 표시 읽는 법",
        "",
        "- `✅ 확인함` = 오너가 이 에러를 **들여다봤다**는 뜻입니다. **고쳐졌다는 뜻이 아닙니다.**",
        "- `⚠️ 재발` = 확인하고 조치까지 했는데 **같은 에러가 다시 났습니다.** 그 조치가 틀렸다는 증거입니다.",
        "- `· 새로 남` = 아직 아무도 확인하지 않은 에러입니다.",
        "",
    ]


def _render_scope(result: LedgerResult, *, receipt_tz: tzinfo, redacted: bool) -> list[str]:
    window = "전체 기간" if result.since_seconds is None else f"최근 {result.since_seconds // 3600}시간"
    tier = "ERROR/CRITICAL + WARNING" if result.include_warning_tier else "ERROR/CRITICAL"
    lines = [
        "## 이 리포트의 범위",
        "",
        f"- 생성 시각: `{_local(result.generated_at, receipt_tz)}`",
        f"- 대상 기간: {window} / 대상 등급: {tier}",
        f"- 원본 파일: {', '.join(f'`{name}`' for name in result.trace_files) or '없음'}",
        "- 저장 권위 없음: 이 문서는 append-only 로그에서 파생된 리포트입니다.",
        f"- {source_integrity_summary(result.source_integrity)}",
    ]
    if redacted:
        lines.append(
            f"- 원본 줄의 설치 경로는 `{_ROOT_PLACEHOLDER}`로 바꿔 실었습니다 "
            "(바이트 그대로 보려면 `--raw-verbatim`)."
        )
    lines.append("")
    return lines


def _render_suppression(result: LedgerResult) -> list[str]:
    if not result.suppression_breakdown:
        return []
    lines = [
        "## 접어둔 노이즈",
        "",
        f"조용히 버리지 않고 개수만 접었습니다. 합계 {result.suppressed_count}줄.",
        "",
        "| 패턴 | 줄 수 |",
        "|---|---:|",
    ]
    lines.extend(
        f"| `{_cell(item.pattern)}` | {item.count} |" for item in result.suppression_breakdown
    )
    lines.append("")
    return lines


def _render_group_table(result: LedgerResult, receipt_tz: tzinfo) -> list[str]:
    if not result.groups:
        return []
    lines = [
        "## 에러 목록",
        "",
        "| # | 상태 | 심각도 | 무슨 에러인가 | 로그 줄 | 사건 | 처음 | 마지막 | 지문 |",
        "|---:|---|---|---|---:|---:|---|---|---|",
    ]
    for index, group in enumerate(result.groups, start=1):
        lines.append(
            "| {index} | {status} | {severity} | {title} | {occurrences} | {incidents} | {first} | {last} | `{fingerprint}` |".format(
                index=index,
                status=_STATUS_MARKERS.get(group.status, group.status),
                severity=_SEVERITY_LABEL_BY_KEY.get(
                    group.explanation.severity, group.explanation.severity
                ),
                title=_cell(group.explanation.title),
                occurrences=group.occurrence_count,
                incidents=group.incident_count,
                first=_cell(_local(group.first_seen, receipt_tz)),
                last=_cell(_local(group.last_seen, receipt_tz)),
                fingerprint=_cell(group.fingerprint),
            )
        )
    lines.append("")
    return lines


def _render_group_details(
    result: LedgerResult,
    *,
    receipt_tz: tzinfo,
    compact: bool,
    redact_root: Path | None,
) -> list[str]:
    if not result.groups:
        return []
    lines = ["## 하나씩 자세히", ""]
    for index, group in enumerate(result.groups, start=1):
        lines.extend(
            _render_group(
                group,
                index=index,
                receipt_tz=receipt_tz,
                compact=compact,
                redact_root=redact_root,
            )
        )
    return lines


def _render_group(
    group: ErrorGroup,
    *,
    index: int,
    receipt_tz: tzinfo,
    compact: bool,
    redact_root: Path | None,
) -> list[str]:
    explanation = group.explanation
    marker = _STATUS_MARKERS.get(group.status, group.status)
    severity = _SEVERITY_LABEL_BY_KEY.get(explanation.severity, explanation.severity)
    confidence = "확인됨" if explanation.confidence == CONFIDENCE_CONFIRMED else "추정"

    lines = [
        f"### {index}. {marker} · {severity} — {explanation.title}",
        "",
        f"`지문 {group.fingerprint}` · 로그 {group.occurrence_count}줄 / 사건 {group.incident_count}건 · "
        f"{_local(group.first_seen, receipt_tz)} ~ {_local(group.last_seen, receipt_tz)}",
        "",
        f"- **무슨 일이 났나**: {explanation.what_happened}",
        f"- **왜 그런가**: {explanation.why}",
        f"- **무엇이 영향받았나**: {explanation.impact}",
        f"- **다음에 무엇을 볼까**: {explanation.where_to_look}",
        f"- **누구 탓인가**: {_FAULT_LABELS.get(explanation.whose_fault, explanation.whose_fault)} "
        f"(판단 근거: {confidence}, 규칙 `{explanation.rule_id}`)",
        f"- **번진 범위**: 세션 {group.affected_sessions}개 · AI {group.affected_ai_instances}개 · "
        f"실행 {group.affected_executions}개 · 레이어 {_join_or_dash(group.layers_touched)}",
        f"- **기계 분류**: `{group.error_category}` · 프로바이더 {_join_or_dash(group.providers)} / "
        f"모델 {_join_or_dash(group.models)}",
        "",
    ]

    if group.recurrence is not None:
        recurrence = group.recurrence
        lines += [
            f"#### ⚠️ {recurrence.verdict}",
            "",
            f"- 확인한 시각: `{_local(recurrence.acknowledged_at, receipt_tz)}`",
            f"- 그때 시도한 조치: {recurrence.ack_note}",
            f"- 그 뒤로 다시 난 횟수: {recurrence.occurrences_after_ack}회 "
            f"(첫 재발 `{_local(recurrence.first_recurrence_at, receipt_tz)}`)",
            "",
        ]

    if group.ack is not None:
        ack = group.ack
        lines += [
            "#### 이미 해본 것",
            "",
            f"- 확인: `{_local(ack.acknowledged_at, receipt_tz)}` · {ack.acknowledged_by}",
            f"- 시도한 조치: {ack.ack_note}",
        ]
        if ack.ack_action_taken:
            lines.append(f"- 조치 라벨: `{ack.ack_action_taken}`")
        if ack.prior_ack_count:
            lines.append(f"- 이 지문에 남은 이전 확인 기록: {ack.prior_ack_count}건")
        lines.append(
            f"- 확인 당시 기준선: 마지막 발생 `{_local(ack.seen_through_last_seen_at, receipt_tz)}` / "
            f"누적 {ack.seen_through_occurrence_count}줄"
        )
        lines.append("")

    if not compact and group.raw_sample:
        lines += ["#### 원본 기록 (로그에 남은 그대로)", ""]
        for raw in group.raw_sample:
            lines.extend(_fenced(_redact(raw, redact_root), language="json"))
        lines.append("")

    if not compact and group.representative_traceback:
        lines += ["#### 트레이스백", ""]
        lines.extend(_fenced(_redact(group.representative_traceback, redact_root), language="text"))
        lines.append("")

    if group.fix_brief is not None:
        lines.extend(_render_fix_brief(group, compact=compact, redact_root=redact_root))

    return lines


def _render_fix_brief(group: ErrorGroup, *, compact: bool, redact_root: Path | None) -> list[str]:
    brief = group.fix_brief
    assert brief is not None  # callers check; keeps the type narrow
    lines = ["#### 수리 브리프 (생성만 됨 — 위임은 오너 승인 후)", ""]
    if brief.suspect_files:
        lines.append("- 의심 위치:")
        lines.extend(f"  - `{entry}`" for entry in brief.suspect_files)
    else:
        lines.append("- 의심 위치: 트레이스백이 남지 않아 좁히지 못했습니다. 위치 특정이 첫 과제입니다.")
    if brief.prior_attempts:
        lines.append("- 이미 시도했고 실패한 조치 (반복 금지):")
        lines.extend(f"  - {attempt}" for attempt in brief.prior_attempts)
    lines.append("- 해야 할 점검:")
    lines.extend(f"  - {check}" for check in brief.proposed_checks)
    if not compact and brief.evidence:
        lines.append("- 근거로 쓸 원본 줄:")
        lines.extend(f"  - `{_inline(_redact(line, redact_root))}`" for line in brief.evidence)
    lines += [
        "",
        "<details><summary>위임 프롬프트 (승인 시 그대로 넣으면 됩니다)</summary>",
        "",
    ]
    lines.extend(_fenced(_redact(brief.delegation_prompt, redact_root), language="markdown"))
    lines += ["", "</details>", ""]
    return lines


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _cell(value: str | None) -> str:
    """Table cell text: pipes would otherwise split the row."""

    return (value or "").replace("|", "\\|").replace("\n", " ")


def _inline(value: str | None) -> str:
    """Single-line text for a bullet: newlines and backticks break the line."""

    return (value or "").replace("\n", " ").replace("`", "'")


def _join_or_dash(values: Sequence[str]) -> str:
    return ", ".join(f"`{_cell(value)}`" for value in values) if values else "기록 없음"


def _fenced(body: str, *, language: str) -> list[str]:
    """Fence long enough that a fence inside the payload cannot close it early."""

    longest = 0
    run = 0
    for char in body:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}{language}", body, fence]


def _redact(text: str, root: Path | None) -> str:
    """Replace the install root with a placeholder, JSON-escaped form included."""

    if root is None or not text:
        return text
    literal = str(root)
    variants = (
        literal.replace("\\", "\\\\"),  # JSON-escaped Windows path, longest first
        literal,
        literal.replace("\\", "/"),
    )
    for variant in variants:
        if variant:
            text = text.replace(variant, _ROOT_PLACEHOLDER)
    return text


def _local(iso_text: str, receipt_tz: tzinfo) -> str:
    """ISO-8601 Z -> receipt timezone, trimmed to what a human scans."""

    text = (iso_text or "").strip()
    if not text:
        return "-"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return parsed.astimezone(receipt_tz).strftime("%m-%d %H:%M:%S")


def _display_path(path: Path, root: Path) -> str:
    """Never print the host absolute path; show it relative to the KAIT root."""

    try:
        return str(path.relative_to(root))
    except ValueError:
        return path.name


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
