"""Stable incident fingerprints for the error ledger.

One logical failure fans out across several layers (provider -> recursion ->
processor -> graph), so a naive per-log-line grouping reports a single bug ten
times. This module collapses that fan-out into one incident and derives a
fingerprint that stays identical across days, so a recurrence after an owner
acknowledgement is detectable.

The fingerprint deliberately excludes timestamps, pids and counts. It is built
from the layer, the message with volatile identifiers removed, and the terminal
traceback frame. Host absolute paths are never retained in derived text: the
repo root and the user home must not leak through this surface.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Mapping, Sequence

from kait_os_main.core.common.error_taxonomy import ErrorCategory, classify_error_value
from kait_os_main.utils.json_utils import safe_json_dumps

CANONICAL_MESSAGE_MAX_CHARS = 200
FINGERPRINT_LENGTH = 12
DEFAULT_INCIDENT_WINDOW_SECONDS = 3.0
DEFAULT_MAX_RAW_RECORDS_PER_INCIDENT = 12
REPRESENTATIVE_TRACEBACK_MAX_CHARS = 20000

# Producers attach the untouched JSONL line under this key so the ledger can
# show byte-identical evidence. Without it we fall back to a re-serialization.
RAW_LINE_FIELD = "_raw"
_RAW_LINE_KEYS = (RAW_LINE_FIELD, "raw_line")

# Layers that merely re-report an upstream failure. Lowest rank = closest to
# the root cause, so the representative record of an incident is the minimum.
_LAYER_RANKS: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r"llm_direct\.providers\."), 0, "provider"),
    (re.compile(r"\.tools\.handlers\."), 0, "tool"),
    (re.compile(r"tool_handler_batch_execution"), 0, "tool"),
    (re.compile(r"recursion\.state"), 1, "recursion"),
    (re.compile(r"recursion\.loop_runner"), 2, "recursion"),
    (re.compile(r"processor_runner\.main"), 3, "processor"),
    (re.compile(r"nodes\.processor\.processor_node"), 4, "graph"),
    (re.compile(r"graph\.execution"), 5, "graph"),
    (re.compile(r"graph\.executor_mixins"), 6, "graph"),
)
_OTHER_LAYER_RANK = 9
_OTHER_LAYER_NAME = "other"

# Drive-rooted and home-rooted absolute paths. Both are host identity, never
# evidence, so they are replaced everywhere derived text is produced.
_DRIVE_PATH_PATTERN = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|)]*")
_POSIX_HOME_PATH_PATTERN = re.compile(r"/(?:home|Users|root|mnt)/[^\s\"'<>|)]*")

# Volatile identifiers, stripped in this exact order (later rules assume the
# earlier substitutions already happened).
_VOLATILE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
        "<uuid>",
    ),
    (re.compile(r"\bresp_[A-Za-z0-9]+"), "<respid>"),
    (re.compile(r"\bcall_[A-Za-z0-9]+"), "<callid>"),
    (re.compile(r"\bbatch_\d+_\d+"), "<batch>"),
    (re.compile(r"request ID [0-9a-fA-F-]+"), "request ID <id>"),
    (re.compile(r"0x[0-9a-fA-F]+"), "<addr>"),
    (re.compile(r"Task-\d+"), "Task-<n>"),
    (_DRIVE_PATH_PATTERN, "<path>"),
    (_POSIX_HOME_PATH_PATTERN, "<path>"),
    (re.compile(r"\b\d{4,}\b"), "<n>"),
    # Runs after the integer rule, so it also absorbs an already-masked count.
    (re.compile(r"(?:\b\d+(?:\.\d+)?|<n>(?:\.\d+)?)\s*(?:ms|s)\b"), "<ms>"),
)

_TRACEBACK_MARKERS = ("\nTraceback", "Full traceback")
_TRACEBACK_FILE_PATTERN = re.compile(r'(File ")([^"\n]+)(")')
_TRACEBACK_FRAME_PATTERN = re.compile(r'File "([^"\n]+)", line \d+, in (\S+)')
_EXCEPTION_TYPE_PATTERN = re.compile(
    r"^([A-Za-z_][\w.]*(?:Error|Exception|Timeout))\b",
    re.MULTILINE,
)

# Path segments that mark the start of a meaningful, host-independent tail.
_PATH_ANCHOR_SEGMENTS = (
    "kait_os_main",
    "kait_studio",
    "kait_plugins",
    "site-packages",
    "lib",
)

_MISSING_TIMESTAMP_SORT_KEY = datetime.min.replace(tzinfo=UTC)


def canonicalize_message(message: str) -> str:
    """Strip volatile identifiers so the same failure yields the same string."""

    text = _text_or_empty(message)
    for marker in _TRACEBACK_MARKERS:
        text = text.split(marker, 1)[0]
    for pattern, replacement in _VOLATILE_PATTERNS:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())[:CANONICAL_MESSAGE_MAX_CHARS]


def extract_terminal_frame(message: str, exception_text: str | None) -> str | None:
    """Last traceback frame + exception type, e.g. ``stream.py:_raise|ValueError``.

    Only the file basename is kept, so no host path can reach the fingerprint.
    """

    for source in (exception_text, message):
        text = _text_or_empty(source)
        if not text:
            continue
        parts: list[str] = []
        frames = _TRACEBACK_FRAME_PATTERN.findall(text)
        if frames:
            path, function = frames[-1]
            parts.append(f"{_path_basename(path)}:{function}")
        exception_types = _EXCEPTION_TYPE_PATTERN.findall(text)
        if exception_types:
            parts.append(exception_types[-1].split(".")[-1])
        if parts:
            return "|".join(parts)
    return None


def layer_of(logger_name: str) -> tuple[int, str]:
    """Map a logger name to ``(proximity rank, layer name)``; lower is closer."""

    text = _text_or_empty(logger_name)
    for pattern, rank, name in _LAYER_RANKS:
        if pattern.search(text):
            return rank, name
    return _OTHER_LAYER_RANK, _OTHER_LAYER_NAME


def compute_fingerprint(layer: str, canonical_message: str, terminal_frame: str | None) -> str:
    """Stable 12 hex chars over layer + canonical message + terminal frame."""

    source = build_fingerprint_source(layer, canonical_message, terminal_frame)
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:FINGERPRINT_LENGTH]


def build_fingerprint_source(
    layer: str,
    canonical_message: str,
    terminal_frame: str | None,
) -> str:
    """The exact string hashed by :func:`compute_fingerprint` (audit surface)."""

    frame = _text_or_empty(terminal_frame) or "-"
    return f"{_text_or_empty(layer)}::{_text_or_empty(canonical_message)}::{frame}"


@dataclass(frozen=True, slots=True)
class ErrorIncident:
    """One logical failure, with its multi-layer cascade already collapsed."""

    fingerprint: str
    fingerprint_source: str
    layer: str
    root_logger: str
    root_level: str
    canonical_message: str
    terminal_frame: str | None
    first_seen: str
    last_seen: str
    cascade_line_count: int
    layers_touched: tuple[str, ...]
    execution_id: str | None
    session_id: str | None
    ai_instance_id: str | None
    user_id: str | None
    provider: str | None
    model: str | None
    representative_traceback: str | None
    raw_records: tuple[str, ...]


def collapse_incidents(
    records: Sequence[Mapping[str, Any]],
    *,
    window_seconds: float = DEFAULT_INCIDENT_WINDOW_SECONDS,
    max_raw_records_per_incident: int = DEFAULT_MAX_RAW_RECORDS_PER_INCIDENT,
) -> list[ErrorIncident]:
    """Collapse the multi-layer fan-out of one failure into a single incident.

    Grouping key is ``execution_id`` when present, otherwise ``pid``. Inside a
    key, a gap larger than ``window_seconds`` from the previous record starts a
    new incident. Malformed records are skipped, never raised on.
    """

    window = _coerce_window_seconds(window_seconds)
    raw_limit = _coerce_raw_limit(max_raw_records_per_incident)

    prepared = _prepare_records(records)
    prepared.sort(key=lambda item: (item.sort_key, item.index))

    open_buckets: dict[tuple[str, str], list[_PreparedRecord]] = {}
    closed_buckets: list[list[_PreparedRecord]] = []
    for item in prepared:
        bucket = open_buckets.get(item.group_key)
        if bucket is None:
            open_buckets[item.group_key] = [item]
        elif _gap_exceeds(bucket[-1], item, window):
            closed_buckets.append(bucket)
            open_buckets[item.group_key] = [item]
        else:
            bucket.append(item)
    closed_buckets.extend(bucket for bucket in open_buckets.values() if bucket)

    incidents: list[ErrorIncident] = []
    for bucket in closed_buckets:
        incident = _build_incident(bucket, raw_limit)
        if incident is not None:
            incidents.append(incident)
    incidents.sort(key=lambda incident: (incident.first_seen, incident.fingerprint))
    return incidents


def incident_classification_payload(incident: ErrorIncident) -> dict[str, Any]:
    """Hook: the mapping an aggregator feeds to ``classify_error_value``.

    Kept here so the taxonomy stays the single classification authority; this
    module only decides *what* text describes the incident.
    """

    payload: dict[str, Any] = {
        "message": incident.canonical_message,
        "logger": incident.root_logger,
        "level": incident.root_level,
    }
    if incident.terminal_frame:
        exception_type = incident.terminal_frame.rsplit("|", 1)[-1]
        if exception_type and ":" not in exception_type:
            payload["error_type"] = exception_type
    if incident.provider:
        payload["provider"] = incident.provider
    return payload


def derive_error_category(incident: ErrorIncident) -> str:
    """Hook: read-time ``ErrorCategory`` value for an incident (never raises)."""

    try:
        return classify_error_value(incident_classification_payload(incident)).category.value
    except Exception:
        return ErrorCategory.UNKNOWN.value


@dataclass(slots=True)
class _PreparedRecord:
    """Normalized view of one JSONL row, built once per record."""

    index: int
    record: Mapping[str, Any]
    raw_line: str
    logger: str
    level: str
    message: str
    exception: str | None
    timestamp: datetime | None
    timestamp_text: str
    rank: int
    layer: str
    group_key: tuple[str, str]

    @property
    def sort_key(self) -> datetime:
        return self.timestamp or _MISSING_TIMESTAMP_SORT_KEY


def _prepare_records(records: Sequence[Mapping[str, Any]] | None) -> list[_PreparedRecord]:
    prepared: list[_PreparedRecord] = []
    for index, record in enumerate(records or ()):
        if not isinstance(record, Mapping):
            continue
        try:
            prepared.append(_prepare_record(index, record))
        except Exception:
            # A single malformed row must never take the aggregation down.
            continue
    return prepared


def _prepare_record(index: int, record: Mapping[str, Any]) -> _PreparedRecord:
    logger = _text_or_empty(record.get("logger"))
    rank, layer = layer_of(logger)
    execution_id = _optional_text(record.get("execution_id"))
    group_key = ("exec", execution_id) if execution_id else ("pid", _text_or_empty(record.get("pid")) or "unknown")
    timestamp_text = _text_or_empty(record.get("timestamp"))
    return _PreparedRecord(
        index=index,
        record=record,
        raw_line=_raw_line_of(record),
        logger=logger,
        level=_text_or_empty(record.get("level")),
        message=_text_or_empty(record.get("message")),
        exception=_optional_text(record.get("exception")),
        timestamp=_parse_timestamp(timestamp_text),
        timestamp_text=timestamp_text,
        rank=rank,
        layer=layer,
        group_key=group_key,
    )


def _build_incident(bucket: list[_PreparedRecord], raw_limit: int) -> ErrorIncident | None:
    if not bucket:
        return None
    representative = min(
        bucket,
        key=lambda item: (item.rank, 0 if item.exception else 1, item.sort_key, item.index),
    )
    canonical = canonicalize_message(representative.message)
    terminal_frame = _first_terminal_frame(representative, bucket)
    layer = representative.layer
    traceback_text = _representative_traceback(representative, bucket)
    first_seen, last_seen = _seen_bounds(bucket)
    return ErrorIncident(
        fingerprint=compute_fingerprint(layer, canonical, terminal_frame),
        fingerprint_source=build_fingerprint_source(layer, canonical, terminal_frame),
        layer=layer,
        root_logger=representative.logger,
        root_level=representative.level,
        canonical_message=canonical,
        terminal_frame=terminal_frame,
        first_seen=first_seen,
        last_seen=last_seen,
        cascade_line_count=len(bucket),
        layers_touched=tuple(sorted({item.layer for item in bucket})),
        execution_id=_bucket_field(representative, bucket, "execution_id"),
        session_id=_bucket_field(representative, bucket, "session_id"),
        ai_instance_id=_bucket_field(representative, bucket, "ai_instance_id"),
        user_id=_bucket_field(representative, bucket, "user_id"),
        provider=_bucket_field(representative, bucket, "provider"),
        model=_bucket_field(representative, bucket, "model"),
        representative_traceback=traceback_text,
        raw_records=tuple(item.raw_line for item in bucket[:raw_limit]),
    )


def _first_terminal_frame(
    representative: _PreparedRecord,
    bucket: list[_PreparedRecord],
) -> str | None:
    """Prefer the frame closest to the root cause, not merely the first one seen.

    When ``execution_id`` is absent the bucket falls back to a per-pid window,
    which can sweep an unrelated concurrent error (say an asyncio callback) into
    a real cascade. Scanning in arrival order then lets that stray record's frame
    label the whole incident. Ordering by layer rank keeps the attribution on the
    failure that actually originated the cascade.
    """

    ordered = sorted(bucket, key=lambda item: item.rank)
    for item in (representative, *ordered):
        frame = extract_terminal_frame(item.message, item.exception)
        if frame:
            return frame
    return None


def _representative_traceback(
    representative: _PreparedRecord,
    bucket: list[_PreparedRecord],
) -> str | None:
    for item in (representative, *bucket):
        if item.exception:
            return _scrub_host_paths(item.exception)[:REPRESENTATIVE_TRACEBACK_MAX_CHARS]
    return None


def _seen_bounds(bucket: list[_PreparedRecord]) -> tuple[str, str]:
    stamped = [item for item in bucket if item.timestamp is not None]
    if stamped:
        first = min(stamped, key=lambda item: item.timestamp)  # type: ignore[arg-type,return-value]
        last = max(stamped, key=lambda item: item.timestamp)  # type: ignore[arg-type,return-value]
        return _iso_z(first.timestamp), _iso_z(last.timestamp)
    return bucket[0].timestamp_text, bucket[-1].timestamp_text


def _bucket_field(
    representative: _PreparedRecord,
    bucket: list[_PreparedRecord],
    key: str,
) -> str | None:
    for item in (representative, *bucket):
        value = _optional_text(item.record.get(key))
        if value:
            return value
    return None


def _gap_exceeds(previous: _PreparedRecord, current: _PreparedRecord, window_seconds: float) -> bool:
    if previous.timestamp is None or current.timestamp is None:
        return False
    return (current.timestamp - previous.timestamp).total_seconds() > window_seconds


def _raw_line_of(record: Mapping[str, Any]) -> str:
    for key in _RAW_LINE_KEYS:
        raw = record.get(key)
        if isinstance(raw, str) and raw:
            return raw
    # No verbatim line attached: re-serialize the public fields so evidence is
    # still carried, and drop the private keys the reader added.
    public = {key: value for key, value in record.items() if not str(key).startswith("_")}
    try:
        return safe_json_dumps(public, ensure_ascii=False)
    except Exception:
        return ""


def _scrub_host_paths(text: str) -> str:
    """Remove host absolute paths from retained text (repo root, home, stdlib)."""

    scrubbed = _TRACEBACK_FILE_PATTERN.sub(
        lambda match: f"{match.group(1)}{_relativize_path(match.group(2))}{match.group(3)}",
        _text_or_empty(text),
    )
    scrubbed = _DRIVE_PATH_PATTERN.sub("<path>", scrubbed)
    return _POSIX_HOME_PATH_PATTERN.sub("<path>", scrubbed)


def _relativize_path(path: str) -> str:
    segments = [segment for segment in re.split(r"[\\/]+", path) if segment]
    if not segments:
        return "<path>"
    for position, segment in enumerate(segments):
        if segment.lower() in _PATH_ANCHOR_SEGMENTS:
            return "/".join(segments[position:])
    return f"<path>/{segments[-1]}"


def _path_basename(path: str) -> str:
    return _text_or_empty(path).replace("\\", "/").rsplit("/", 1)[-1]


def _parse_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _iso_z(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _coerce_window_seconds(value: Any) -> float:
    try:
        window = float(value)
    except (TypeError, ValueError):
        return DEFAULT_INCIDENT_WINDOW_SECONDS
    if window != window or window < 0:  # NaN or negative
        return DEFAULT_INCIDENT_WINDOW_SECONDS
    return window


def _coerce_raw_limit(value: Any) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_RAW_RECORDS_PER_INCIDENT
    return max(0, limit)


def _text_or_empty(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _optional_text(value: Any) -> str | None:
    text = _text_or_empty(value).strip()
    return text or None


__all__ = [
    "CANONICAL_MESSAGE_MAX_CHARS",
    "DEFAULT_INCIDENT_WINDOW_SECONDS",
    "DEFAULT_MAX_RAW_RECORDS_PER_INCIDENT",
    "FINGERPRINT_LENGTH",
    "RAW_LINE_FIELD",
    "REPRESENTATIVE_TRACEBACK_MAX_CHARS",
    "ErrorIncident",
    "build_fingerprint_source",
    "canonicalize_message",
    "collapse_incidents",
    "compute_fingerprint",
    "derive_error_category",
    "extract_terminal_frame",
    "incident_classification_payload",
    "layer_of",
]
