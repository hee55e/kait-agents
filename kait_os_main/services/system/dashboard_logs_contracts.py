"""Stateless backend-log entry, query, and correlation contracts.

Keep these models and helpers separate from ``dashboard_logs_service`` so native
handler hot-reload can import current query semantics without replacing the
process-local log buffer or its attached logging handlers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from kait_os_main.utils.logger import mask_identifier

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
PROBLEM_LOG_LEVELS = frozenset({"WARNING", "ERROR", "CRITICAL"})
_LOG_LEVEL_ALIASES: dict[str, str] = {
    "WARN": "WARNING",
    "WARNNING": "WARNING",
}
_LOG_LEVEL_GROUP_ALIASES: dict[str, frozenset[str]] = {
    "PROBLEM": PROBLEM_LOG_LEVELS,
    "PROBLEMS": PROBLEM_LOG_LEVELS,
    "ISSUE": PROBLEM_LOG_LEVELS,
    "ISSUES": PROBLEM_LOG_LEVELS,
    "WARNING_AND_ABOVE": PROBLEM_LOG_LEVELS,
    "WARN_AND_ABOVE": PROBLEM_LOG_LEVELS,
    "WARNINGS_AND_ERRORS": PROBLEM_LOG_LEVELS,
    "WARNING_PLUS": PROBLEM_LOG_LEVELS,
    "WARN_PLUS": PROBLEM_LOG_LEVELS,
    "WARNING+": PROBLEM_LOG_LEVELS,
    "WARN+": PROBLEM_LOG_LEVELS,
}
LOG_CORRELATION_IDENTITY_FIELDS = (
    "session_id",
    "ai_instance_id",
    "user_id",
    "execution_id",
    "turn_id",
    "provider",
    "model",
)
LOG_CORRELATION_REF_FIELDS = (
    "session_id",
    "ai_instance_id",
    "execution_id",
    "turn_id",
    "provider",
    "model",
)
LOG_CORRELATION_SCOPE_FIELDS = ("session_id", "ai_instance_id", "execution_id")

# Unified, store-independent ordering key.
#
# The process-local ring buffer numbers entries with a per-process counter while
# the Redis shared sink numbers them with a global INCR, so the same record has a
# different ``entry_id`` depending on which store answered the request. A cursor
# minted in one space therefore pages incorrectly in the other. The unified
# cursor orders primarily by wall-clock milliseconds -- intrinsic to the record
# instead of assigned by the store -- and carries a per-store tiebreak in the low
# order digits for records that share a millisecond.
CURSOR_TIEBREAK_MODULUS = 1000
# Cursors are ``created_at_ms * CURSOR_TIEBREAK_MODULUS``, i.e. >= ~1.7e15 for any
# real timestamp, while per-store entry ids stay far below this (the process-local
# buffer is capped at MAX_LOG_ENTRIES_CAP=5e4 and a fresh Redis INCR starts at 1).
# A pagination value below the threshold is therefore a legacy per-store entry id
# rather than a unified cursor, and is compared in the id space of whichever store
# answers the request. This keeps cursors handed out before this contract existed
# (and hand-written ones from the admin log tool) working instead of silently
# returning the wrong page.
LEGACY_ENTRY_ID_CURSOR_THRESHOLD = 10**12
# Cursors must survive JSON round-trip through a JS client, which loses integer
# precision above Number.MAX_SAFE_INTEGER (2**53 - 1).
MAX_JS_SAFE_INTEGER = 2**53 - 1


def build_log_entry_cursor(created_at_ms: int | None, entry_id: int | None) -> int:
    """Build the unified orderable key for one entry, in either id space."""

    safe_created_at_ms = max(0, int(created_at_ms or 0))
    safe_entry_id = max(0, int(entry_id or 0))
    return safe_created_at_ms * CURSOR_TIEBREAK_MODULUS + (safe_entry_id % CURSOR_TIEBREAK_MODULUS)


def is_unified_cursor_value(value: int | None) -> bool:
    """True when a pagination value is a unified cursor, not a legacy entry id."""

    if value is None:
        return False
    try:
        return int(value) >= LEGACY_ENTRY_ID_CURSOR_THRESHOLD
    except (TypeError, ValueError):
        return False


def resolve_entry_pagination_key(entry: Any, *, unified_cursor_domain: bool) -> int:
    """Read the comparison key for an entry in the domain the cursor belongs to."""

    if unified_cursor_domain:
        return int(getattr(entry, "cursor", 0) or 0)
    return int(getattr(entry, "entry_id", 0) or 0)


def normalize_correlation_value(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip().strip('"\'')
    return trimmed or None


# Compatibility alias for service-internal callers that historically used the
# private helper name.
_normalize_correlation_value = normalize_correlation_value


def normalize_log_level_filter(raw_level_filter: Any) -> tuple[frozenset[str] | None, tuple[str, ...]]:
    """Normalize strict and grouped backend-log level filters."""

    if raw_level_filter is None:
        return None, ()

    if isinstance(raw_level_filter, (list, tuple, set, frozenset)):
        tokens = [str(item).strip().upper() for item in raw_level_filter if str(item).strip()]
    else:
        tokens = [token.strip().upper() for token in str(raw_level_filter).split(",") if token.strip()]

    if not tokens:
        return None, ()

    normalized: set[str] = set()
    invalid: list[str] = []
    for token in tokens:
        canonical_token = token.replace("-", "_").replace(" ", "_")
        canonical_token = _LOG_LEVEL_ALIASES.get(canonical_token, canonical_token)
        if canonical_token in {"ALL", "*"}:
            return None, ()
        grouped_levels = _LOG_LEVEL_GROUP_ALIASES.get(canonical_token)
        if grouped_levels:
            normalized.update(grouped_levels)
            continue
        if canonical_token in VALID_LOG_LEVELS:
            normalized.add(canonical_token)
            continue
        invalid.append(token)

    return (frozenset(normalized) if normalized else None), tuple(invalid)


def parse_log_levels(raw_level_filter: Any) -> frozenset[str] | None:
    levels, _invalid = normalize_log_level_filter(raw_level_filter)
    return levels


@dataclass(frozen=True, slots=True)
class DashboardLogEntry:
    entry_id: int
    created_at: str
    created_at_ms: int
    level: str
    logger: str
    service: str
    message: str
    request_id: str | None = None
    response_id: str | None = None
    execution_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    turn_id: str | None = None
    provider: str | None = None
    model: str | None = None
    openai_response_id: str | None = None
    response_status: str | None = None
    # OS process that emitted the record. 0 means unknown -- an entry restored
    # from a shared-sink payload written before this field existed.
    process_id: int = 0

    @property
    def cursor(self) -> int:
        """Unified orderable key, comparable across both entry-id spaces."""

        return build_log_entry_cursor(self.created_at_ms, self.entry_id)


@dataclass(frozen=True, slots=True)
class DashboardLogQuery:
    levels: frozenset[str] | None = None
    service: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    request_id: str | None = None
    response_id: str | None = None
    execution_id: str | None = None
    session_id: str | None = None
    ai_instance_id: str | None = None
    user_id: str | None = None
    turn_id: str | None = None
    provider: str | None = None
    model: str | None = None
    openai_response_id: str | None = None
    response_status: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "since", _normalize_datetime(self.since))
        object.__setattr__(self, "until", _normalize_datetime(self.until))
        normalized_service = self.service.strip().lower() if isinstance(self.service, str) and self.service.strip() else None
        object.__setattr__(self, "service", normalized_service)
        normalized_request_id = self.request_id.strip().lower() if isinstance(self.request_id, str) and self.request_id.strip() else None
        object.__setattr__(self, "request_id", normalized_request_id)
        normalized_response_id = self.response_id.strip().lower() if isinstance(self.response_id, str) and self.response_id.strip() else None
        object.__setattr__(self, "response_id", normalized_response_id)
        normalized_execution_id = self.execution_id.strip().lower() if isinstance(self.execution_id, str) and self.execution_id.strip() else None
        object.__setattr__(self, "execution_id", normalized_execution_id)
        for field_name in ("session_id", "ai_instance_id", "user_id", "turn_id", "provider", "model"):
            raw_value = getattr(self, field_name)
            normalized_value = raw_value.strip().lower() if isinstance(raw_value, str) and raw_value.strip() else None
            object.__setattr__(self, field_name, normalized_value)
        normalized_openai_response_id = (
            self.openai_response_id.strip().lower()
            if isinstance(self.openai_response_id, str) and self.openai_response_id.strip()
            else None
        )
        object.__setattr__(self, "openai_response_id", normalized_openai_response_id)
        normalized_response_status = (
            self.response_status.strip().lower()
            if isinstance(self.response_status, str) and self.response_status.strip()
            else None
        )
        object.__setattr__(self, "response_status", normalized_response_status)

    def matches(self, entry: DashboardLogEntry) -> bool:
        if self.levels and entry.level not in self.levels:
            return False
        if self.service:
            logger_value = entry.logger.lower()
            service_value = entry.service.lower()
            if self.service not in logger_value and self.service not in service_value:
                return False

        if self.request_id and str(entry.request_id or "").strip().lower() != self.request_id:
            return False
        if self.response_id and str(entry.response_id or "").strip().lower() != self.response_id:
            return False
        if self.execution_id and str(entry.execution_id or "").strip().lower() != self.execution_id:
            return False
        for field_name in ("session_id", "ai_instance_id", "user_id", "turn_id", "provider", "model"):
            expected = getattr(self, field_name)
            if not expected:
                continue
            actual = str(getattr(entry, field_name, "") or "").strip().lower()
            if actual != expected:
                return False
        if self.openai_response_id:
            actual_response_id = str(entry.openai_response_id or entry.response_id or "").strip().lower()
            if actual_response_id != self.openai_response_id:
                return False
        if self.response_status and str(entry.response_status or "").strip().lower() != self.response_status:
            return False

        if self.since or self.until:
            entry_dt = datetime.fromtimestamp(entry.created_at_ms / 1000, tz=UTC)
            if self.since and entry_dt < self.since:
                return False
            if self.until and entry_dt > self.until:
                return False

        return True


def _normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def classify_log_correlation_scope(entry: Any) -> str:
    present = sum(
        bool(normalize_correlation_value(getattr(entry, field_name, None)))
        for field_name in LOG_CORRELATION_SCOPE_FIELDS
    )
    if present == len(LOG_CORRELATION_SCOPE_FIELDS):
        return "scoped"
    if present:
        return "partial"
    return "unscoped"


def build_log_correlation_ref(entry: Any) -> str | None:
    labels = {
        "session_id": "ses",
        "ai_instance_id": "ai",
        "execution_id": "exe",
        "turn_id": "turn",
        "provider": "provider",
        "model": "model",
    }
    parts: list[str] = []
    for field_name in LOG_CORRELATION_REF_FIELDS:
        value = normalize_correlation_value(getattr(entry, field_name, None))
        if not value:
            continue
        rendered = value if field_name in {"provider", "model"} else mask_identifier(value, keep_start=8)
        parts.append(f"{labels[field_name]}={rendered}")
    return " ".join(parts) or None


def classify_log_correlation_relation(entry: Any, target: Any) -> str:
    requested: list[tuple[str, str]] = []
    for field_name in LOG_CORRELATION_IDENTITY_FIELDS:
        expected = normalize_correlation_value(getattr(target, field_name, None))
        if expected:
            requested.append((field_name, expected))
    if not requested:
        return "insufficient"

    missing = False
    for field_name, expected in requested:
        actual = normalize_correlation_value(getattr(entry, field_name, None))
        if not actual:
            missing = True
            continue
        if actual.casefold() != expected.casefold():
            return "conflict"
    return "insufficient" if missing else "match"


__all__ = [
    "CURSOR_TIEBREAK_MODULUS",
    "DashboardLogEntry",
    "DashboardLogQuery",
    "LEGACY_ENTRY_ID_CURSOR_THRESHOLD",
    "LOG_CORRELATION_IDENTITY_FIELDS",
    "LOG_CORRELATION_REF_FIELDS",
    "LOG_CORRELATION_SCOPE_FIELDS",
    "MAX_JS_SAFE_INTEGER",
    "PROBLEM_LOG_LEVELS",
    "VALID_LOG_LEVELS",
    "build_log_correlation_ref",
    "build_log_entry_cursor",
    "is_unified_cursor_value",
    "resolve_entry_pagination_key",
    "classify_log_correlation_relation",
    "classify_log_correlation_scope",
    "normalize_correlation_value",
    "normalize_log_level_filter",
    "parse_log_levels",
]
