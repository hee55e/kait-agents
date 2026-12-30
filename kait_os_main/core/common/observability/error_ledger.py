"""Owner-facing error ledger over the engine problem traces.

This is the aggregation layer of the ledger: it reads the JSONL problem traces,
drops the measured WARNING-tier noise, collapses each failure cascade into an
incident, groups incidents by fingerprint, and attaches a plain-Korean
explanation plus the owner's acknowledgement state.

Three rules drive the shape of everything below.

* **Nothing is dropped silently.** Suppressed rows are counted and reported per
  pattern (`LedgerResult.suppressed_count` / `suppression_breakdown`). A quiet
  filter is the one failure mode the owner explicitly rejected.
* **An ack is not a fix.** Acknowledging a fingerprint only changes
  `ErrorGroup.status`; the group stays in the listing forever. When the failure
  reappears past the ack watermark the group flips to `recurred_after_ack` and
  echoes the note back, because the recurrence is evidence that the recorded
  action was wrong.
* **A fix brief never repeats a failed attempt.** `FixBrief.prior_attempts`
  carries every previous `ack_note` for the fingerprint, superseded ones
  included. Generating the brief is automatic; delegating it is not.

The module has no database dependency: acks arrive as a plain sequence of
:class:`AckRecord`, so the markdown receipt and the contract tests can run
standalone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from kait_os_main.core.common.observability.error_explanation import (
    SEVERITY_BENIGN,
    SEVERITY_BLOCKING,
    SEVERITY_DEGRADED,
    SEVERITY_WATCH,
    ErrorExplanation,
    explain,
)
from kait_os_main.core.common.observability.error_fingerprint import (
    DEFAULT_INCIDENT_WINDOW_SECONDS,
    RAW_LINE_FIELD,
    ErrorIncident,
    collapse_incidents,
    derive_error_category,
)
from kait_os_main.core.common.observability.trace_reader import TraceReadStats, iter_trace_records
from kait_os_main.core.common.observability.warning_trace_clusters import (
    _record_is_fixture,
    resolve_default_warning_trace_files,
)

DEFAULT_GROUP_LIMIT = 50

# Levels that reach the ledger at all. INFO/DEBUG rows share the problem trace
# file but are not failures, so they never enter the aggregation.
ERROR_TIER_LEVELS = frozenset({"ERROR", "CRITICAL"})
WARNING_TIER_LEVELS = frozenset({"WARNING"})

STATUS_NEW = "new"
STATUS_ACKNOWLEDGED = "acknowledged"
STATUS_RECURRED_AFTER_ACK = "recurred_after_ack"

# Fixed wording (spec 3.4). The verdict is about the *action*, not the owner.
RECURRENCE_VERDICT = "이 조치는 재발을 막지 못했습니다"

# Measured WARNING-tier noise (84.5% of the tier). Suppression is scoped to the
# WARNING tier on purpose: the same phrase at ERROR level is a real failure.
# '[OpenAI Stream] Retrying after provider API error' and 'Reconnecting stream
# transport' are deliberately absent -- they are the leading indicators of the
# provider outage and must stay in the listing as severity='watch'.
SUPPRESSION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("[LatencyProbe]", re.compile(r"\[LatencyProbe\]")),
    ("checkpoint_skipped", re.compile(r"checkpoint_skipped")),
    ("Skipping Skill directory", re.compile(r"Skipping Skill directory")),
    ("REST template not found", re.compile(r"REST template not found")),
    (
        "search concurrency slot",
        re.compile(r"waited .* for a search concurrency slot"),
    ),
)
FIXTURE_SUPPRESSION_LABEL = "fixture"

# v1 reads the problem traces only (spec 1). `resolve_default_warning_trace_files`
# also returns `engine-observability-*.jsonl`, which the latency receipt wants but
# the ledger must not read: those rows are truncated at `_MAX_STRING_LENGTH` so they
# cannot carry a traceback, and a cut message would fingerprint as a different bug.
# Measured on this machine, they were 192,735 of 193,626 scanned rows.
PROBLEM_TRACE_FILENAME_PREFIX = "engine-problems"

# Verbatim evidence is capped by line count, never by content: spec 3.1 requires
# `raw_sample` rows to be byte-identical to the input line.
MAX_RAW_SAMPLE_LINES = 3
MAX_EVIDENCE_LINES = 3
EVIDENCE_LINE_MAX_CHARS = 1200
MAX_SUSPECT_FILES = 8
MAX_PRIOR_ATTEMPTS = 12

_SEVERITY_ORDER = {
    SEVERITY_BLOCKING: 0,
    SEVERITY_DEGRADED: 1,
    SEVERITY_WATCH: 2,
    SEVERITY_BENIGN: 3,
}
_STATUS_ORDER = {
    STATUS_RECURRED_AFTER_ACK: 0,
    STATUS_NEW: 1,
    STATUS_ACKNOWLEDGED: 2,
}

_TRACEBACK_FRAME_PATTERN = re.compile(r'File "([^"\n]+)", line (\d+), in (\S+)')
_BOM = "﻿"


# ---------------------------------------------------------------------------
# acknowledgement input
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AckRecord:
    """One acknowledgement row, detached from the database.

    Mirrors ``db_models.ErrorLedgerAck`` field for field. Superseded rows are
    accepted and wanted: they are the `prior_attempts` history that stops a fix
    task from repeating an action that already failed.
    """

    fingerprint: str
    acknowledged_at: datetime
    acknowledged_by: str
    ack_note: str
    seen_through_last_seen_at: datetime
    seen_through_occurrence_count: int = 0
    ack_action_taken: str | None = None
    superseded_at: datetime | None = None
    id: str | None = None

    def __post_init__(self) -> None:
        # ISO strings are accepted so a test or a receipt script can build an
        # ack without importing the ORM.
        object.__setattr__(self, "fingerprint", str(self.fingerprint).strip())
        object.__setattr__(self, "acknowledged_at", _require_datetime(self.acknowledged_at))
        object.__setattr__(
            self,
            "seen_through_last_seen_at",
            _require_datetime(self.seen_through_last_seen_at),
        )
        object.__setattr__(self, "superseded_at", _coerce_datetime(self.superseded_at))

    @classmethod
    def from_row(cls, row: Any) -> AckRecord:
        """Build from an ``ErrorLedgerAck`` ORM row or a plain mapping."""

        read = row.get if isinstance(row, Mapping) else lambda key, default=None: getattr(row, key, default)
        identifier = read("id")
        return cls(
            fingerprint=str(read("fingerprint") or ""),
            acknowledged_at=read("acknowledged_at"),
            acknowledged_by=str(read("acknowledged_by") or ""),
            ack_note=str(read("ack_note") or ""),
            seen_through_last_seen_at=read("seen_through_last_seen_at"),
            seen_through_occurrence_count=int(read("seen_through_occurrence_count") or 0),
            ack_action_taken=_optional_text(read("ack_action_taken")),
            superseded_at=read("superseded_at"),
            id=None if identifier is None else str(identifier),
        )


@dataclass(frozen=True, slots=True)
class AckView:
    """The active ack as rendered next to a group."""

    fingerprint: str
    acknowledged_at: str
    acknowledged_by: str
    ack_note: str
    ack_action_taken: str | None
    seen_through_last_seen_at: str
    seen_through_occurrence_count: int
    prior_ack_count: int


@dataclass(frozen=True, slots=True)
class RecurrenceView:
    """Evidence that the acknowledged action did not hold."""

    acknowledged_at: str
    ack_note: str
    occurrences_after_ack: int
    first_recurrence_at: str
    verdict: str = RECURRENCE_VERDICT


# ---------------------------------------------------------------------------
# ledger output
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FixBrief:
    """Everything a repair task needs, assembled but not dispatched."""

    fingerprint: str
    summary: str
    evidence: tuple[str, ...]
    suspect_files: tuple[str, ...]
    prior_attempts: tuple[str, ...]
    proposed_checks: tuple[str, ...]
    delegation_prompt: str
    # Same prompt with the verbatim-evidence block replaced by a pointer. The
    # prompt is synthesized prose, not preserved evidence, so compact surfaces
    # may render this variant without breaking the raw-preservation contract.
    delegation_prompt_compact: str


@dataclass(frozen=True, slots=True)
class ErrorGroup:
    """All incidents sharing one fingerprint, plus the owner's state on it."""

    fingerprint: str
    explanation: ErrorExplanation
    error_category: str
    occurrence_count: int
    incident_count: int
    first_seen: str
    last_seen: str
    affected_sessions: int
    affected_ai_instances: int
    affected_executions: int
    layers_touched: tuple[str, ...]
    providers: tuple[str, ...]
    models: tuple[str, ...]
    status: str
    ack: AckView | None
    recurrence: RecurrenceView | None
    representative_traceback: str | None
    raw_sample: tuple[str, ...]
    fix_brief: FixBrief | None


@dataclass(frozen=True, slots=True)
class SuppressionCount:
    """One suppressed pattern and how many rows it removed."""

    pattern: str
    count: int


@dataclass(frozen=True, slots=True)
class LedgerResult:
    """One ledger read, with the accounting of everything it decided to drop."""

    generated_at: str
    trace_files: tuple[str, ...]
    since_seconds: int | None
    include_warning_tier: bool
    scanned_count: int
    considered_count: int
    suppressed_count: int
    suppression_breakdown: tuple[SuppressionCount, ...]
    out_of_scope_count: int
    outside_window_count: int
    incident_count: int
    group_count: int
    groups: tuple[ErrorGroup, ...] = ()
    truncated: bool = False
    source_integrity: dict[str, int | str] | None = None


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


def iter_ledger_trace_records(
    paths: Iterable[str | Path], *, stats: TraceReadStats | None = None,
) -> Iterator[dict[str, Any]]:
    """Read source rows with trimmed raw evidence and explicit parse accounting."""
    return iter_trace_records(
        paths, stats=stats if stats is not None else TraceReadStats(), raw_field=RAW_LINE_FIELD,
    )


def resolve_default_problem_trace_files() -> list[Path]:
    """Default input paths: the problem traces, and only those.

    Path resolution stays owned by ``warning_trace_clusters``; this narrows the
    result to the files spec 1 admits for v1.
    """

    resolved = resolve_default_warning_trace_files()
    problem_traces = [
        path for path in resolved if path.name.startswith(PROBLEM_TRACE_FILENAME_PREFIX)
    ]
    # Only narrow when something survives: an empty narrowing would read as a
    # silent "no errors", which is the one answer this ledger must never fake.
    # Same guard as `scripts/build_error_ledger_receipt.py`.
    return problem_traces or resolved


def suppression_label(record: Mapping[str, Any]) -> str | None:
    """Return the noise pattern this record matches, or ``None`` to keep it."""

    if _record_is_fixture(record):
        return FIXTURE_SUPPRESSION_LABEL
    if _text(record.get("level")).upper() not in WARNING_TIER_LEVELS:
        return None
    message = _text(record.get("message"))
    for label, pattern in SUPPRESSION_PATTERNS:
        if pattern.search(message):
            return label
    return None


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------


def build_error_ledger(
    *,
    since_seconds: int | None = None,
    include_warning_tier: bool = True,
    trace_files: Sequence[Path] | None = None,
    acks: Sequence[AckRecord] = (),
    limit: int = DEFAULT_GROUP_LIMIT,
    now: datetime | None = None,
    incident_window_seconds: float = DEFAULT_INCIDENT_WINDOW_SECONDS,
) -> LedgerResult:
    """Read the problem traces and return grouped, explained, ack-aware errors.

    Works without a database: `acks` is a plain sequence, so the markdown
    receipt and the contract tests can build a ledger standalone. Suppressed
    rows are counted rather than dropped, and an acknowledged group is still
    returned -- an ack only changes `status`.
    """

    generated_at = _as_utc(now) if now is not None else datetime.now(UTC)
    paths = list(trace_files) if trace_files is not None else resolve_default_problem_trace_files()
    accepted_levels = set(ERROR_TIER_LEVELS)
    if include_warning_tier:
        accepted_levels |= WARNING_TIER_LEVELS
    window_start = (
        generated_at - timedelta(seconds=max(0, int(since_seconds))) if since_seconds is not None else None
    )

    scanned = 0
    out_of_scope = 0
    outside_window = 0
    suppressed: dict[str, int] = {}
    considered: list[Mapping[str, Any]] = []

    read_stats = TraceReadStats()
    for record in iter_ledger_trace_records(paths, stats=read_stats):
        scanned += 1
        if _text(record.get("level")).upper() not in accepted_levels:
            out_of_scope += 1
            continue
        if window_start is not None and not _within_window(record.get("timestamp"), window_start):
            outside_window += 1
            continue
        label = suppression_label(record)
        if label is not None:
            suppressed[label] = suppressed.get(label, 0) + 1
            continue
        considered.append(record)

    incidents = collapse_incidents(considered, window_seconds=incident_window_seconds)
    ack_index = _index_acks(acks)

    groups = [
        _build_group(fingerprint, bucket, ack_index.get(fingerprint, ()))
        for fingerprint, bucket in _bucket_by_fingerprint(incidents).items()
    ]
    groups.sort(key=lambda group: (group.last_seen, group.fingerprint), reverse=True)
    groups.sort(key=_group_priority)

    effective_limit = max(0, int(limit))
    visible = tuple(groups[:effective_limit])

    return LedgerResult(
        generated_at=_iso_z(generated_at),
        # File names only: the host path is not evidence and must not leak.
        trace_files=tuple(Path(path).name for path in paths),
        since_seconds=since_seconds,
        include_warning_tier=include_warning_tier,
        scanned_count=scanned,
        considered_count=len(considered),
        suppressed_count=sum(suppressed.values()),
        suppression_breakdown=tuple(
            SuppressionCount(pattern=label, count=count)
            for label, count in sorted(suppressed.items(), key=lambda item: (-item[1], item[0]))
        ),
        out_of_scope_count=out_of_scope,
        outside_window_count=outside_window,
        incident_count=len(incidents),
        group_count=len(groups),
        groups=visible,
        truncated=len(visible) < len(groups),
        source_integrity=read_stats.as_dict(),
    )


def detect_recurrence_after_ack(
    group: Any,
    acks: Sequence[AckRecord],
    *,
    incidents: Sequence[ErrorIncident] = (),
) -> RecurrenceView | None:
    """Report a recurrence when the acknowledged action did not hold.

    Recurred iff ``group.last_seen`` is later than the ack watermark
    (``seen_through_last_seen_at``) **and** at least one occurrence falls after
    ``acknowledged_at``. The returned view echoes the original `ack_note`, so
    the owner reads back the action that has now been disproven.

    `incidents` is optional: with it the recurrence count and the first
    recurrence timestamp are exact; without it they are derived from the ack's
    occurrence watermark and the group's own bounds.
    """

    ack = active_ack(getattr(group, "fingerprint", ""), acks)
    if ack is None:
        return None

    last_seen = _parse_iso(getattr(group, "last_seen", ""))
    if last_seen is None or last_seen <= ack.seen_through_last_seen_at:
        return None

    scoped = [
        incident
        for incident in incidents
        if _after(incident.first_seen, ack.acknowledged_at)
    ]
    if scoped:
        occurrences = sum(max(1, incident.cascade_line_count) for incident in scoped)
        first_recurrence = min(incident.first_seen for incident in scoped)
    else:
        if incidents:
            # Incidents were supplied and none of them start after the ack:
            # the later last_seen is a still-open incident, not a recurrence.
            return None
        if last_seen <= ack.acknowledged_at:
            return None
        occurrence_count = int(getattr(group, "occurrence_count", 0) or 0)
        occurrences = max(1, occurrence_count - ack.seen_through_occurrence_count)
        first_recurrence = _iso_z(last_seen)

    return RecurrenceView(
        acknowledged_at=_iso_z(ack.acknowledged_at),
        ack_note=ack.ack_note,
        occurrences_after_ack=occurrences,
        first_recurrence_at=first_recurrence,
        verdict=RECURRENCE_VERDICT,
    )


def active_ack(fingerprint: str, acks: Sequence[AckRecord]) -> AckRecord | None:
    """The ack in force for a fingerprint: newest non-superseded row."""

    scoped = [ack for ack in acks if ack.fingerprint == str(fingerprint).strip()]
    if not scoped:
        return None
    live = [ack for ack in scoped if ack.superseded_at is None]
    pool = live or scoped
    return max(pool, key=lambda ack: ack.acknowledged_at)


def build_fix_brief(
    group: ErrorGroup,
    incidents: Sequence[ErrorIncident],
    acks: Sequence[AckRecord],
) -> FixBrief:
    """Assemble a repair brief. Generation is automatic; delegation is not."""

    prior_attempts = _prior_attempts(group.fingerprint, acks)
    suspect_files = _suspect_files(group, incidents)
    evidence = _evidence_lines(group, incidents)
    summary = _fix_summary(group)
    proposed_checks = _proposed_checks(group, suspect_files, prior_attempts)
    prompt = _delegation_prompt(group, summary, evidence, suspect_files, prior_attempts, proposed_checks)
    compact_prompt = _delegation_prompt(
        group,
        summary,
        (),
        suspect_files,
        prior_attempts,
        proposed_checks,
        evidence_withheld=bool(evidence),
    )

    return FixBrief(
        fingerprint=group.fingerprint,
        summary=summary,
        evidence=evidence,
        suspect_files=suspect_files,
        prior_attempts=prior_attempts,
        proposed_checks=proposed_checks,
        delegation_prompt=prompt,
        delegation_prompt_compact=compact_prompt,
    )


# ---------------------------------------------------------------------------
# group construction
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _GroupProbe:
    """Minimal duck-type so recurrence is decided before the group exists."""

    fingerprint: str
    last_seen: str
    occurrence_count: int = 0


def _bucket_by_fingerprint(incidents: Sequence[ErrorIncident]) -> dict[str, list[ErrorIncident]]:
    buckets: dict[str, list[ErrorIncident]] = {}
    for incident in incidents:
        buckets.setdefault(incident.fingerprint, []).append(incident)
    return buckets


def _build_group(
    fingerprint: str,
    incidents: list[ErrorIncident],
    acks: Sequence[AckRecord],
) -> ErrorGroup:
    ordered = sorted(incidents, key=lambda incident: (incident.last_seen, incident.first_seen))
    latest = ordered[-1]
    category = derive_error_category(latest)
    explanation = explain(latest, category=category)

    # Prefer the newest incident that actually carried a traceback; the newest
    # incident overall is only a fallback for the raw sample.
    with_traceback = [incident for incident in ordered if incident.representative_traceback]
    representative = with_traceback[-1] if with_traceback else latest

    recurrence = detect_recurrence_after_ack(
        _GroupProbe(fingerprint=fingerprint, last_seen=ordered[-1].last_seen),
        acks,
        incidents=ordered,
    )
    ack = active_ack(fingerprint, acks)
    ack_view = _build_ack_view(fingerprint, ack, acks) if ack is not None else None
    if ack is None:
        status = STATUS_NEW
    elif recurrence is not None:
        status = STATUS_RECURRED_AFTER_ACK
    else:
        status = STATUS_ACKNOWLEDGED

    group = ErrorGroup(
        fingerprint=fingerprint,
        explanation=explanation,
        error_category=category,
        occurrence_count=sum(incident.cascade_line_count for incident in ordered),
        incident_count=len(ordered),
        first_seen=min(incident.first_seen for incident in ordered),
        last_seen=ordered[-1].last_seen,
        affected_sessions=_distinct_count(ordered, "session_id"),
        affected_ai_instances=_distinct_count(ordered, "ai_instance_id"),
        affected_executions=_distinct_count(ordered, "execution_id"),
        layers_touched=_union_tuple(incident.layers_touched for incident in ordered),
        providers=_union_tuple(((incident.provider,) for incident in ordered)),
        models=_union_tuple(((incident.model,) for incident in ordered)),
        status=status,
        ack=ack_view,
        recurrence=recurrence,
        representative_traceback=representative.representative_traceback,
        raw_sample=representative.raw_records[:MAX_RAW_SAMPLE_LINES],
        fix_brief=None,
    )

    if not _deserves_fix_brief(group):
        return group
    return _replace_fix_brief(group, build_fix_brief(group, ordered, acks))


def _replace_fix_brief(group: ErrorGroup, brief: FixBrief) -> ErrorGroup:
    # `dataclasses.replace` on a slotted frozen dataclass is fine, but building
    # explicitly keeps the field list visible at the one place it is written.
    return ErrorGroup(
        fingerprint=group.fingerprint,
        explanation=group.explanation,
        error_category=group.error_category,
        occurrence_count=group.occurrence_count,
        incident_count=group.incident_count,
        first_seen=group.first_seen,
        last_seen=group.last_seen,
        affected_sessions=group.affected_sessions,
        affected_ai_instances=group.affected_ai_instances,
        affected_executions=group.affected_executions,
        layers_touched=group.layers_touched,
        providers=group.providers,
        models=group.models,
        status=group.status,
        ack=group.ack,
        recurrence=group.recurrence,
        representative_traceback=group.representative_traceback,
        raw_sample=group.raw_sample,
        fix_brief=brief,
    )


def _deserves_fix_brief(group: ErrorGroup) -> bool:
    """A recurrence always gets a brief; a benign stop button never does."""

    if group.status == STATUS_RECURRED_AFTER_ACK:
        return True
    return group.explanation.severity != SEVERITY_BENIGN


def _build_ack_view(
    fingerprint: str,
    ack: AckRecord,
    acks: Sequence[AckRecord],
) -> AckView:
    prior = sum(1 for item in acks if item.fingerprint == fingerprint and item is not ack)
    return AckView(
        fingerprint=fingerprint,
        acknowledged_at=_iso_z(ack.acknowledged_at),
        acknowledged_by=ack.acknowledged_by,
        ack_note=ack.ack_note,
        ack_action_taken=ack.ack_action_taken,
        seen_through_last_seen_at=_iso_z(ack.seen_through_last_seen_at),
        seen_through_occurrence_count=ack.seen_through_occurrence_count,
        prior_ack_count=prior,
    )


def _group_priority(group: ErrorGroup) -> tuple[int, int, int]:
    return (
        _STATUS_ORDER.get(group.status, 9),
        _SEVERITY_ORDER.get(group.explanation.severity, 9),
        -group.occurrence_count,
    )


def _index_acks(acks: Sequence[AckRecord]) -> dict[str, tuple[AckRecord, ...]]:
    index: dict[str, list[AckRecord]] = {}
    for ack in acks or ():
        index.setdefault(ack.fingerprint, []).append(ack)
    return {key: tuple(value) for key, value in index.items()}


def _distinct_count(incidents: Sequence[ErrorIncident], attribute: str) -> int:
    return len({value for incident in incidents if (value := getattr(incident, attribute, None))})


def _union_tuple(groups: Iterable[Iterable[str | None]]) -> tuple[str, ...]:
    merged = {value for values in groups for value in values if value}
    return tuple(sorted(merged))


# ---------------------------------------------------------------------------
# fix brief assembly
# ---------------------------------------------------------------------------


def _prior_attempts(fingerprint: str, acks: Sequence[AckRecord]) -> tuple[str, ...]:
    """Every recorded attempt for this fingerprint, oldest first.

    The active ack is included: if the error recurred, that note describes an
    action that has already been proven insufficient.
    """

    scoped = sorted(
        (ack for ack in acks if ack.fingerprint == fingerprint),
        key=lambda ack: ack.acknowledged_at,
    )
    attempts = [
        f"{_iso_z(ack.acknowledged_at)} · {ack.acknowledged_by}: {ack.ack_note}"
        + (f" (조치 라벨: {ack.ack_action_taken})" if ack.ack_action_taken else "")
        for ack in scoped
    ]
    return tuple(attempts[-MAX_PRIOR_ATTEMPTS:])


def _suspect_files(group: ErrorGroup, incidents: Sequence[ErrorIncident]) -> tuple[str, ...]:
    """`file.py:line` candidates pulled from the retained traceback frames.

    The traceback was already relativized by `error_fingerprint`, so no host
    absolute path can reach this list.
    """

    ordered: list[str] = []
    seen: set[str] = set()

    for incident in reversed(list(incidents)):
        text = incident.representative_traceback or ""
        for path, line, function in _TRACEBACK_FRAME_PATTERN.findall(text):
            entry = f"{path}:{line} ({function})"
            if entry not in seen:
                seen.add(entry)
                ordered.append(entry)

    if not ordered and group.explanation.rule_id and incidents:
        frame = incidents[-1].terminal_frame
        if frame:
            ordered.append(frame)

    return tuple(ordered[-MAX_SUSPECT_FILES:])


def _evidence_lines(group: ErrorGroup, incidents: Sequence[ErrorIncident]) -> tuple[str, ...]:
    """Raw log lines for the brief, truncated so a prompt stays readable.

    `ErrorGroup.raw_sample` keeps the untouched line; this list is the reading
    copy and says so when it cut something off.
    """

    lines: list[str] = []
    for raw in group.raw_sample[:MAX_EVIDENCE_LINES]:
        if len(raw) > EVIDENCE_LINE_MAX_CHARS:
            lines.append(f"{raw[:EVIDENCE_LINE_MAX_CHARS]}… (원본 {len(raw)}자 중 앞부분만)")
        else:
            lines.append(raw)

    executions = sorted({incident.execution_id for incident in incidents if incident.execution_id})
    if executions:
        lines.append(f"execution_id: {', '.join(executions[:5])}")
    return tuple(lines)


def _fix_summary(group: ErrorGroup) -> str:
    explanation = group.explanation
    parts = [
        f"[{explanation.title}] {explanation.what_happened}",
        f"판정: 책임={explanation.whose_fault}, 심각도={explanation.severity}, "
        f"규칙={explanation.rule_id}, 확신={explanation.confidence}.",
        f"지금까지 로그 {group.occurrence_count}줄 / 사건 {group.incident_count}건, "
        f"{group.first_seen} ~ {group.last_seen}.",
    ]
    if group.status == STATUS_RECURRED_AFTER_ACK:
        parts.append(f"{RECURRENCE_VERDICT}. 이전 조치 이후에도 같은 지문이 다시 나왔습니다.")
    return " ".join(parts)


def _proposed_checks(
    group: ErrorGroup,
    suspect_files: tuple[str, ...],
    prior_attempts: tuple[str, ...],
) -> tuple[str, ...]:
    checks = [
        "원본 로그 줄을 그대로 읽고, 아래 설명이 실제 기록과 맞는지 먼저 대조한다.",
        group.explanation.where_to_look,
    ]
    if suspect_files:
        checks.append(f"트레이스백에 남은 자리부터 연다: {suspect_files[-1]}.")
    if prior_attempts:
        checks.append(
            f"이전 조치 {len(prior_attempts)}건은 이미 시도했고 실패했다. 같은 조치를 반복하지 않는다."
        )
    if group.explanation.confidence != "confirmed":
        checks.append("원인이 아직 확정되지 않았다. 고치기 전에 원인을 먼저 증거로 확정한다.")
    checks.append(
        f"고친 뒤에는 지문 {group.fingerprint}이 원장에 다시 나타나는지로 확인한다. "
        "재발하면 그 조치도 틀린 것이다."
    )
    return tuple(checks)


def _delegation_prompt(
    group: ErrorGroup,
    summary: str,
    evidence: tuple[str, ...],
    suspect_files: tuple[str, ...],
    prior_attempts: tuple[str, ...],
    proposed_checks: tuple[str, ...],
    *,
    evidence_withheld: bool = False,
) -> str:
    """A complete, self-contained Korean prompt. The owner approves before it is sent."""

    explanation = group.explanation
    sections = [
        f"# 에러 수리 요청 — 지문 {group.fingerprint}",
        "",
        "## 무엇이 났는가",
        summary,
        "",
        "## 사람 말 설명",
        f"- 제목: {explanation.title}",
        f"- 무슨 일: {explanation.what_happened}",
        f"- 왜: {explanation.why}",
        f"- 영향: {explanation.impact}",
        f"- 다음에 볼 곳: {explanation.where_to_look}",
        f"- 기계 분류: {group.error_category}",
        "",
        "## 범위",
        f"- 레이어: {', '.join(group.layers_touched) or '기록 없음'}",
        f"- 프로바이더/모델: {', '.join(group.providers) or '기록 없음'} / "
        f"{', '.join(group.models) or '기록 없음'}",
        f"- 영향 세션 {group.affected_sessions}개, AI {group.affected_ai_instances}개, "
        f"실행 {group.affected_executions}개",
        "",
        "## 원본 증거 (로그 그대로)",
    ]
    if evidence:
        sections.extend(f"- {line}" for line in evidence)
    elif evidence_withheld:
        sections.append(
            f"- 이 요약본에는 원본 줄을 싣지 않았다. "
            f"admin{{action:error_ledger, ledger:{{detail:'full', fingerprint:'{group.fingerprint}'}}}}로 조회하면 원본이 나온다."
        )
    else:
        sections.append("- 원본 줄이 남아 있지 않다.")

    sections += ["", "## 의심 위치"]
    if suspect_files:
        sections.extend(f"- {entry}" for entry in suspect_files)
    else:
        sections.append("- 트레이스백이 남지 않아 위치를 좁히지 못했다. 위치 특정이 첫 과제다.")

    sections += ["", "## 이미 시도했고 실패한 조치 (반복 금지)"]
    if prior_attempts:
        sections.extend(f"- {attempt}" for attempt in prior_attempts)
        sections.append(
            "위 조치들은 이미 적용됐는데도 같은 에러가 다시 났다. 같은 접근을 다시 제안하지 마라."
        )
    else:
        sections.append("- 없음 (이 지문에 대한 이전 조치 기록이 없다)")

    sections += ["", "## 해야 할 일"]
    sections.extend(f"{index}. {check}" for index, check in enumerate(proposed_checks, start=1))

    sections += [
        "",
        "## 규칙",
        "- 검증하지 않은 것을 고쳤다고 쓰지 마라. 실행한 명령과 그 출력을 그대로 보고한다.",
        "- 원인을 모르면 모른다고 쓴다. 추측을 단정으로 쓰지 않는다.",
        "- 증상만 가리는 수정(로그 숨기기, except pass)은 반려된다.",
    ]
    return "\n".join(sections)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _within_window(value: Any, window_start: datetime) -> bool:
    parsed = _parse_iso(value)
    # An undated row cannot be proven old, so it is kept rather than hidden.
    return True if parsed is None else parsed >= window_start


def _after(value: str, moment: datetime) -> bool:
    parsed = _parse_iso(value)
    return parsed is not None and parsed > moment


def _parse_iso(value: Any) -> datetime | None:
    text = _text(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _iso_z(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _require_datetime(value: Any) -> datetime:
    parsed = _coerce_datetime(value)
    if parsed is None:
        raise ValueError("a datetime (or ISO-8601 string) is required")
    return parsed


def _coerce_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _as_utc(value)
    return _parse_iso(value)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _optional_text(value: Any) -> str | None:
    return _text(value).strip() or None


__all__ = [
    "DEFAULT_GROUP_LIMIT",
    "ERROR_TIER_LEVELS",
    "FIXTURE_SUPPRESSION_LABEL",
    "MAX_RAW_SAMPLE_LINES",
    "PROBLEM_TRACE_FILENAME_PREFIX",
    "RECURRENCE_VERDICT",
    "STATUS_ACKNOWLEDGED",
    "STATUS_NEW",
    "STATUS_RECURRED_AFTER_ACK",
    "SUPPRESSION_PATTERNS",
    "WARNING_TIER_LEVELS",
    "AckRecord",
    "AckView",
    "ErrorGroup",
    "FixBrief",
    "LedgerResult",
    "RecurrenceView",
    "SuppressionCount",
    "active_ack",
    "build_error_ledger",
    "build_fix_brief",
    "detect_recurrence_after_ack",
    "iter_ledger_trace_records",
    "resolve_default_problem_trace_files",
    "suppression_label",
]
