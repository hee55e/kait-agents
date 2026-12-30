"""In-memory backend log buffer for dashboard developer tooling."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import deque
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from kait_os_main.services.system.dashboard_logs_contracts import (
    LOG_CORRELATION_IDENTITY_FIELDS as LOG_CORRELATION_IDENTITY_FIELDS,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    LOG_CORRELATION_REF_FIELDS as LOG_CORRELATION_REF_FIELDS,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    LOG_CORRELATION_SCOPE_FIELDS as LOG_CORRELATION_SCOPE_FIELDS,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    PROBLEM_LOG_LEVELS as PROBLEM_LOG_LEVELS,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    VALID_LOG_LEVELS,
    DashboardLogEntry,
    DashboardLogQuery,
    is_unified_cursor_value,
    resolve_entry_pagination_key,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    build_log_correlation_ref as build_log_correlation_ref,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    classify_log_correlation_relation as classify_log_correlation_relation,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    classify_log_correlation_scope as classify_log_correlation_scope,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    normalize_correlation_value as _normalize_correlation_value,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    normalize_log_level_filter as normalize_log_level_filter,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    parse_log_levels as parse_log_levels,
)
from kait_os_main.utils.logger import (
    enrich_log_record_with_correlation_context,
    redact_sensitive_text,
)

DEFAULT_MAX_LOG_ENTRIES = 5000
MAX_LOG_ENTRIES_CAP = 50000
MAX_QUERY_LIMIT = 200
STORAGE_KIND_PROCESS_LOCAL_MEMORY = "process_local_memory"
STORAGE_KIND_REDIS_SHARED = "redis_shared"
PROCESS_SCOPE_CURRENT_PROCESS_ONLY = "current_process_only"
PROCESS_SCOPE_MULTI_PROCESS_SHARED = "multi_process_shared"
READ_PATH_SHARED = "shared"
READ_PATH_LOCAL = "local"
READ_PATH_LOCAL_FALLBACK = "local_fallback"
SHARED_COVERAGE_NOTICE = (
    "Covers every KAIT backend process that writes to the shared log sink, "
    "including arq graph-worker processes that run executions."
)
LOCAL_COVERAGE_NOTICE = (
    "Covers only the current process. The shared log sink is unavailable, so log "
    "records emitted by other backend processes -- including arq graph-worker "
    "processes that run executions -- are not included in this result."
)
DASHBOARD_LOG_SHARED_SINK_MODE_ENV = "DASHBOARD_LOG_SHARED_SINK"
DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY_ENV = "DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY"
DASHBOARD_LOG_SHARED_SINK_SEQ_KEY_ENV = "DASHBOARD_LOG_SHARED_SINK_SEQ_KEY"
DEFAULT_DASHBOARD_LOG_SHARED_SINK_MODE = "auto"
DEFAULT_DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY = "kait:dashboard_logs:entries"
DEFAULT_DASHBOARD_LOG_SHARED_SINK_SEQ_KEY = "kait:dashboard_logs:entry_seq"
_SHARED_SINK_CIRCUIT_OPEN_SECONDS = 30.0
# Head elements inspected when resolving the newest cursor for a stream connection.
_LATEST_CURSOR_HEAD_WINDOW = 32
DEFAULT_SHARED_SINK_REDIS_CONNECT_TIMEOUT_SECONDS = 0.25
DEFAULT_SHARED_SINK_REDIS_SOCKET_TIMEOUT_SECONDS = 0.25
# Dashboard-only rules layered on top of `redact_sensitive_text`, which owns the
# shared credential vocabulary. Each rule carries its necessary-condition
# triggers -- lowercase substrings that MUST appear (case-insensitively) in any
# text the pattern can match -- so a record whose triggers are all absent skips
# the substitution passes entirely. Same contract as `_REDACTION_RULES` in
# utils/logger.py: editing a pattern requires revisiting its triggers, and a
# stale trigger silently leaks a credential into the dashboard buffer. Triggers
# may over-approximate (a false trigger only costs a pass that finds nothing).
_EXTRA_REDACTION_RULES: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    (
        re.compile(r"(?i)\b(set-cookie\s*[:=]\s*)([^;\s\"']+)"),
        r"\1***REDACTED***",
        ("set-cookie",),
    ),
    (
        re.compile(r"(?i)\b(cookie\s*[:=]\s*)([^;\s\"']+)"),
        r"\1***REDACTED***",
        ("cookie",),
    ),
    (
        re.compile(r"(?i)\b(x-api-key\s*[:=]\s*)(\S+)"),
        r"\1***REDACTED***",
        ("x-api-key",),
    ),
    (
        re.compile(
            r"(?i)\b(client_secret|refresh_token|access_token|api_key|secret|token)\b\s*[:=]\s*([^\s,;\"']+)"
        ),
        r"\1=***REDACTED***",
        ("secret", "token", "api_key"),
    ),
)


def _sanitize_message(message: str) -> str:
    # Gate only, no memo cache: `redact_sensitive_text` caches because tool-result
    # history is re-projected into every LLM request build, but a log record is
    # sanitized exactly once on its way into the buffer, so a cache would only add
    # a lock plus dict bookkeeping per record on near-unique strings.
    redacted = redact_sensitive_text(message)
    # One lowered pass gates all four rules. It is taken before the loop and not
    # refreshed between rules on purpose: a replacement can only delete trigger
    # text (the replacements themselves contain no trigger, and they are inserted
    # between the preserved prefix and suffix so they cannot splice a new one into
    # existence). So the pre-loop snapshot holds a superset of the triggers any
    # later rule would see -- the gate can only ever run a rule needlessly, never
    # skip one that would have matched.
    lowered = redacted.lower()
    # `any(map(...))` rather than the `any(x in lowered for x in ...)` genexp used
    # in utils/logger.py: the genexp builds a frame per rule and measured 1.43us
    # against 1.00us here, which is ~9% of a gated record's total sanitize cost.
    # Keep the C-level form on this path.
    contains = lowered.__contains__
    for pattern, replacement, triggers in _EXTRA_REDACTION_RULES:
        if not any(map(contains, triggers)):
            continue
        redacted = pattern.sub(replacement, redacted)
    return redacted


def _derive_service_name(logger_name: str) -> str:
    normalized = logger_name.strip() or "root"
    parts = normalized.split(".")
    if len(parts) <= 3:
        return normalized
    return ".".join(parts[:3])


_REQUEST_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(?i)\brequest[_\s-]?id\b["\']?\s*[:=]\s*["\']?([A-Za-z0-9._:-]+)'),
    re.compile(r'(?i)\brequest[_\s-]?id\b\s+([A-Za-z0-9._:-]+)'),
)

_RESPONSE_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(?i)\b(?:openai_)?response[_\s-]?id\b["\']?\s*[:=]\s*["\']?([A-Za-z0-9._:-]+)'),
    re.compile(r'(?i)\bresp_[A-Za-z0-9._:-]+\b'),
)

_EXECUTION_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(?i)\bexecution[_\s-]?id\b["\']?\s*[:=]\s*["\']?([A-Za-z0-9._:-]+)'),
)

_RESPONSE_STATUS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(?i)\bresponse[_\s-]?status\b["\']?\s*[:=]\s*["\']?([A-Za-z0-9._:-]+)'),
    re.compile(r'(?i)\bstatus\b["\']?\s*[:=]\s*["\']?(in_progress|completed|failed|incomplete|queued|cancelled|canceled)\b'),
)


def _extract_correlation_value(message: str, patterns: tuple[re.Pattern[str], ...]) -> str | None:
    for pattern in patterns:
        match = pattern.search(message)
        if not match:
            continue
        if match.groups():
            candidate = match.group(1)
        else:
            candidate = match.group(0)
        normalized = _normalize_correlation_value(candidate)
        if normalized:
            return normalized
    return None


def extract_log_correlation_ids(message: str) -> tuple[str | None, str | None, str | None, str | None]:
    request_id = _extract_correlation_value(message, _REQUEST_ID_PATTERNS)
    response_id = _extract_correlation_value(message, _RESPONSE_ID_PATTERNS)
    execution_id = _extract_correlation_value(message, _EXECUTION_ID_PATTERNS)
    response_status = _extract_correlation_value(message, _RESPONSE_STATUS_PATTERNS)
    if isinstance(response_status, str):
        response_status = response_status.strip().lower() or None
    return request_id, response_id, execution_id, response_status


def _extract_log_record_correlation_fields(
    record: logging.LogRecord,
    *,
    sanitized_message: str,
) -> tuple[
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
]:
    fallback_request_id, fallback_response_id, fallback_execution_id, fallback_response_status = extract_log_correlation_ids(
        sanitized_message
    )

    direct_request_id = _normalize_correlation_value(getattr(record, "request_id", None))
    direct_response_id = _normalize_correlation_value(getattr(record, "response_id", None))
    direct_openai_response_id = _normalize_correlation_value(getattr(record, "openai_response_id", None))
    direct_execution_id = _normalize_correlation_value(getattr(record, "execution_id", None))
    direct_response_status = _normalize_correlation_value(getattr(record, "response_status", None))
    direct_session_id = _normalize_correlation_value(getattr(record, "session_id", None))
    direct_ai_instance_id = _normalize_correlation_value(getattr(record, "ai_instance_id", None))
    direct_user_id = _normalize_correlation_value(getattr(record, "user_id", None))
    direct_turn_id = _normalize_correlation_value(getattr(record, "turn_id", None))
    direct_provider = _normalize_correlation_value(getattr(record, "provider", None))
    direct_model = _normalize_correlation_value(getattr(record, "model", None)) or _normalize_correlation_value(
        getattr(record, "model_name", None)
    )
    if isinstance(direct_response_status, str):
        direct_response_status = direct_response_status.lower() or None

    openai_response_id = direct_openai_response_id or direct_response_id or fallback_response_id
    response_id = direct_response_id or openai_response_id or fallback_response_id

    return (
        direct_request_id or fallback_request_id,
        response_id,
        direct_execution_id or fallback_execution_id,
        openai_response_id,
        direct_response_status or fallback_response_status,
        direct_session_id,
        direct_ai_instance_id,
        direct_user_id,
        direct_turn_id,
        direct_provider,
        direct_model,
    )


def resolve_max_log_entries(explicit: int | None = None) -> int:
    if explicit is not None:
        return max(1, min(int(explicit), MAX_LOG_ENTRIES_CAP))

    raw_env = os.getenv("DASHBOARD_LOG_BUFFER_SIZE", "").strip()
    if raw_env:
        try:
            parsed = int(raw_env)
            return max(100, min(parsed, MAX_LOG_ENTRIES_CAP))
        except ValueError:
            pass
    return DEFAULT_MAX_LOG_ENTRIES


def _resolve_shared_sink_mode() -> str:
    raw = os.getenv(DASHBOARD_LOG_SHARED_SINK_MODE_ENV, DEFAULT_DASHBOARD_LOG_SHARED_SINK_MODE).strip().lower()
    if raw in {"off", "disabled", "none", "false", "0"}:
        return "disabled"
    if raw in {"on", "enabled", "true", "1", "redis", "shared"}:
        return "redis"
    return "auto"


def _resolve_shared_sink_entries_key() -> str:
    return str(os.getenv(DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY_ENV, DEFAULT_DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY) or DEFAULT_DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY).strip() or DEFAULT_DASHBOARD_LOG_SHARED_SINK_ENTRIES_KEY


def _resolve_shared_sink_seq_key() -> str:
    return str(os.getenv(DASHBOARD_LOG_SHARED_SINK_SEQ_KEY_ENV, DEFAULT_DASHBOARD_LOG_SHARED_SINK_SEQ_KEY) or DEFAULT_DASHBOARD_LOG_SHARED_SINK_SEQ_KEY).strip() or DEFAULT_DASHBOARD_LOG_SHARED_SINK_SEQ_KEY


def _resolve_redis_url() -> str:
    raw = os.getenv("REDIS_URL", "").strip()
    return raw or "redis://localhost:6379/0"


def _entry_to_payload(entry: "DashboardLogEntry") -> dict[str, Any]:
    return {
        "entry_id": int(entry.entry_id),
        "process_id": int(entry.process_id),
        "created_at": str(entry.created_at),
        "created_at_ms": int(entry.created_at_ms),
        "level": str(entry.level),
        "logger": str(entry.logger),
        "service": str(entry.service),
        "message": str(entry.message),
        "request_id": entry.request_id,
        "response_id": entry.response_id,
        "execution_id": entry.execution_id,
        "session_id": entry.session_id,
        "ai_instance_id": entry.ai_instance_id,
        "user_id": entry.user_id,
        "turn_id": entry.turn_id,
        "provider": entry.provider,
        "model": entry.model,
        "openai_response_id": entry.openai_response_id,
        "response_status": entry.response_status,
    }


def _entry_from_payload(payload: dict[str, Any]) -> DashboardLogEntry | None:
    try:
        request_id_raw = payload.get("request_id")
        response_id_raw = payload.get("response_id")
        execution_id_raw = payload.get("execution_id")
        openai_response_id_raw = payload.get("openai_response_id")
        response_status_raw = payload.get("response_status")
        session_id_raw = payload.get("session_id")
        ai_instance_id_raw = payload.get("ai_instance_id")
        user_id_raw = payload.get("user_id")
        turn_id_raw = payload.get("turn_id")
        provider_raw = payload.get("provider")
        model_raw = payload.get("model")
        normalized_response_id = _normalize_correlation_value(response_id_raw) if isinstance(response_id_raw, str) else None
        normalized_openai_response_id = (
            _normalize_correlation_value(openai_response_id_raw) if isinstance(openai_response_id_raw, str) else None
        ) or normalized_response_id
        normalized_response_status = (
            _normalize_correlation_value(response_status_raw).lower()
            if isinstance(response_status_raw, str) and _normalize_correlation_value(response_status_raw)
            else None
        )
        return DashboardLogEntry(
            entry_id=int(payload.get("entry_id", 0) or 0),
            process_id=max(0, int(payload.get("process_id", 0) or 0)),
            created_at=str(payload.get("created_at") or ""),
            created_at_ms=int(payload.get("created_at_ms", 0) or 0),
            level=str(payload.get("level") or "INFO"),
            logger=str(payload.get("logger") or "root"),
            service=str(payload.get("service") or "root"),
            message=str(payload.get("message") or ""),
            request_id=_normalize_correlation_value(request_id_raw) if isinstance(request_id_raw, str) else None,
            response_id=normalized_response_id,
            execution_id=_normalize_correlation_value(execution_id_raw) if isinstance(execution_id_raw, str) else None,
            session_id=_normalize_correlation_value(session_id_raw) if isinstance(session_id_raw, str) else None,
            ai_instance_id=_normalize_correlation_value(ai_instance_id_raw) if isinstance(ai_instance_id_raw, str) else None,
            user_id=_normalize_correlation_value(user_id_raw) if isinstance(user_id_raw, str) else None,
            turn_id=_normalize_correlation_value(turn_id_raw) if isinstance(turn_id_raw, str) else None,
            provider=_normalize_correlation_value(provider_raw) if isinstance(provider_raw, str) else None,
            model=_normalize_correlation_value(model_raw) if isinstance(model_raw, str) else None,
            openai_response_id=normalized_openai_response_id,
            response_status=normalized_response_status,
        )
    except Exception:
        return None


class DashboardLogCaptureHandler(logging.Handler):
    """Logging handler that projects records into the dashboard log service."""

    def __init__(self, service: "DashboardLogStreamService") -> None:
        super().__init__(level=logging.NOTSET)
        self.dashboard_log_service = service

    def emit(self, record: logging.LogRecord) -> None:  # pragma: no cover - defensive (must not fail logging)
        try:
            self.dashboard_log_service.append_record(record)
        except Exception:
            self.dashboard_log_service.capture_failures_total += 1


class DashboardLogStreamService:
    """Thread-safe backend log buffer with optional Redis-backed shared sink."""

    def __init__(self, *, max_entries: int | None = None) -> None:
        self._max_entries = resolve_max_log_entries(max_entries)
        self._entries: deque[DashboardLogEntry] = deque(maxlen=self._max_entries)
        self._next_entry_id = 1
        self._lock = Lock()
        self._shared_sink_mode = _resolve_shared_sink_mode()
        self._shared_sink_entries_key = _resolve_shared_sink_entries_key()
        self._shared_sink_seq_key = _resolve_shared_sink_seq_key()
        self._redis_url = _resolve_redis_url()
        self._shared_sink_client: Any = None
        self._shared_sink_last_error: str | None = None
        self._shared_sink_available: bool | None = None
        self._shared_sink_circuit_open_until = 0.0
        self.shared_parse_rejections_total = 0
        self.capture_failures_total = 0

    def _shared_entry(self, raw_item: object) -> DashboardLogEntry | None:
        try:
            payload = json.loads(raw_item) if isinstance(raw_item, str) else None
        except (ValueError, RecursionError):
            payload = None
        entry = _entry_from_payload(payload) if isinstance(payload, dict) else None
        if entry is None:
            self.shared_parse_rejections_total += 1
        return entry

    def _shared_sink_enabled(self) -> bool:
        return self._shared_sink_mode in {"auto", "redis"}

    def _get_shared_sink_client(self):
        if not self._shared_sink_enabled():
            self._shared_sink_available = False
            return None
        now = time.monotonic()
        if now < self._shared_sink_circuit_open_until:
            self._shared_sink_available = False
            return None
        if self._shared_sink_client is not None:
            return self._shared_sink_client
        try:
            import redis

            client = redis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=DEFAULT_SHARED_SINK_REDIS_CONNECT_TIMEOUT_SECONDS,
                socket_timeout=DEFAULT_SHARED_SINK_REDIS_SOCKET_TIMEOUT_SECONDS,
                retry_on_timeout=False,
            )
            client.ping()
            self._shared_sink_client = client
            self._shared_sink_available = True
            self._shared_sink_last_error = None
            return client
        except Exception as exc:
            self._shared_sink_client = None
            self._shared_sink_available = False
            self._shared_sink_last_error = str(exc)
            self._shared_sink_circuit_open_until = time.monotonic() + _SHARED_SINK_CIRCUIT_OPEN_SECONDS
            return None

    def _write_entry_to_shared_sink(self, entry: DashboardLogEntry) -> bool:
        client = self._get_shared_sink_client()
        if client is None:
            return False
        payload = _entry_to_payload(entry)
        try:
            shared_entry_id = int(client.incr(self._shared_sink_seq_key))
            payload["entry_id"] = shared_entry_id
            client.lpush(self._shared_sink_entries_key, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            client.ltrim(self._shared_sink_entries_key, 0, max(0, self._max_entries - 1))
            self._shared_sink_available = True
            self._shared_sink_last_error = None
            return True
        except Exception as exc:
            self._shared_sink_client = None
            self._shared_sink_available = False
            self._shared_sink_last_error = str(exc)
            self._shared_sink_circuit_open_until = time.monotonic() + _SHARED_SINK_CIRCUIT_OPEN_SECONDS
            return False

    def _list_entries_from_shared_sink(
        self,
        *,
        query: DashboardLogQuery,
        limit: int,
        before_id: int | None,
    ) -> tuple[list[DashboardLogEntry], bool] | None:
        client = self._get_shared_sink_client()
        if client is None:
            return None
        # Scan the whole retained list, in batches. The window used to stop at
        # max(limit * 5, MAX_QUERY_LIMIT) items while the list itself retains
        # `self._max_entries`, and `has_more` was then reported as False when the WINDOW
        # ran out rather than when the list did — reporting "no further matches" for
        # "I stopped looking", and disagreeing with the local path, which scans it all.
        scan_batch = max(limit * 5, MAX_QUERY_LIMIT)
        scan_ceiling = max(scan_batch, int(getattr(self, "_max_entries", scan_batch) or scan_batch))
        try:
            raw_items: list[str] = []
            offset = 0
            while offset < scan_ceiling:
                chunk = client.lrange(
                    self._shared_sink_entries_key,
                    offset,
                    min(offset + scan_batch, scan_ceiling) - 1,
                )
                if not chunk:
                    break
                raw_items.extend(item for item in chunk if isinstance(item, str))
                if len(chunk) < scan_batch:
                    break
                offset += scan_batch
        except Exception as exc:
            self._shared_sink_client = None
            self._shared_sink_available = False
            self._shared_sink_last_error = str(exc)
            self._shared_sink_circuit_open_until = time.monotonic() + _SHARED_SINK_CIRCUIT_OPEN_SECONDS
            return None

        matched: list[DashboardLogEntry] = []
        safe_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        unified_before = is_unified_cursor_value(before_id)
        for raw_item in raw_items:
            entry = self._shared_entry(raw_item)
            if entry is None:
                continue
            if before_id is not None and resolve_entry_pagination_key(
                entry, unified_cursor_domain=unified_before
            ) >= before_id:
                continue
            if not query.matches(entry):
                continue
            matched.append(entry)

        # The retained list is in LPUSH arrival order, which is NOT cursor order:
        # records from different processes can be pushed slightly out of timestamp
        # order, and a process whose shared writes were interrupted backfills out of
        # order entirely. The page contract is newest-first by unified cursor, and
        # `before_id` pagination depends on it -- an unordered page hands back a
        # next-cursor from the middle of the range and silently strands the rows on
        # the wrong side of it. So order explicitly rather than trusting arrival.
        matched.sort(key=lambda entry: entry.cursor, reverse=True)
        has_more = len(matched) > safe_limit
        if has_more:
            matched = matched[:safe_limit]
        self._shared_sink_available = True
        self._shared_sink_last_error = None
        return matched, has_more

    def append_record(self, record: logging.LogRecord) -> None:
        enrich_log_record_with_correlation_context(record)
        raw_message = str(record.getMessage() or "").strip()
        if not raw_message:
            return

        sanitized_message = _sanitize_message(raw_message)
        if not sanitized_message:
            return

        (
            request_id,
            response_id,
            execution_id,
            openai_response_id,
            response_status,
            session_id,
            ai_instance_id,
            user_id,
            turn_id,
            provider,
            model,
        ) = _extract_log_record_correlation_fields(record, sanitized_message=sanitized_message)

        logger_name = str(record.name or "root").strip() or "root"
        level = str(record.levelname or "INFO").upper()
        if level not in VALID_LOG_LEVELS:
            level = "INFO"

        created_at = datetime.fromtimestamp(record.created, tz=UTC)
        created_at_ms = int(record.created * 1000)

        # Stamped per record rather than cached at import time so a forked child
        # is attributed to itself instead of inheriting its parent's pid.
        process_id = os.getpid()

        with self._lock:
            entry = DashboardLogEntry(
                entry_id=self._next_entry_id,
                process_id=process_id,
                created_at=created_at.isoformat().replace("+00:00", "Z"),
                created_at_ms=created_at_ms,
                level=level,
                logger=logger_name,
                service=_derive_service_name(logger_name),
                message=sanitized_message,
                request_id=request_id,
                response_id=response_id,
                execution_id=execution_id,
                openai_response_id=openai_response_id,
                session_id=session_id,
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                turn_id=turn_id,
                provider=provider,
                model=model,
                response_status=response_status,
            )
            self._entries.append(entry)
            self._next_entry_id += 1

        self._write_entry_to_shared_sink(entry)

    def get_latest_entry_id(self) -> int:
        with self._lock:
            if not self._entries:
                return 0
            return self._entries[-1].entry_id

    def get_entry_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def has_capture_handler_attached(self, root_logger: logging.Logger | None = None) -> bool:
        root = root_logger or logging.getLogger()
        for handler in root.handlers:
            if (
                isinstance(handler, DashboardLogCaptureHandler)
                and getattr(handler, "dashboard_log_service", None) is self
            ):
                return True
        return False

    def get_capture_handler_attached_logger_names(self) -> list[str]:
        attached_names: list[str] = []
        if self.has_capture_handler_attached(logging.getLogger()):
            attached_names.append("root")
        for logger_name, logger_obj in logging.Logger.manager.loggerDict.items():
            if not isinstance(logger_obj, logging.Logger):
                continue
            if self.has_capture_handler_attached(logger_obj):
                attached_names.append(str(logger_name))
        return sorted(set(attached_names))

    def build_runtime_diagnostics(self, root_logger: logging.Logger | None = None) -> dict[str, Any]:
        root = root_logger or logging.getLogger()
        shared_enabled = self._shared_sink_enabled()
        shared_available = bool(self._shared_sink_available) if self._shared_sink_available is not None else False
        capture_logger_names = self.get_capture_handler_attached_logger_names()
        return {
            "storage_kind": STORAGE_KIND_REDIS_SHARED if shared_enabled and shared_available else STORAGE_KIND_PROCESS_LOCAL_MEMORY,
            "process_scope": PROCESS_SCOPE_MULTI_PROCESS_SHARED if shared_enabled and shared_available else PROCESS_SCOPE_CURRENT_PROCESS_ONLY,
            "buffer_entry_count": self.get_entry_count(),
            "buffer_max_entries": self._max_entries,
            "latest_entry_id": self.get_latest_entry_id(),
            "latest_cursor": self.get_latest_cursor(),
            "capture_handler_attached": self.has_capture_handler_attached(root),
            "capture_handler_attached_logger_count": len(capture_logger_names),
            "capture_handler_attached_logger_names": capture_logger_names,
            "root_logger_handler_count": len(root.handlers),
            "root_logger_handler_types": [type(handler).__name__ for handler in root.handlers],
            "shared_sink_mode": self._shared_sink_mode,
            "shared_sink_enabled": shared_enabled,
            "shared_sink_available": shared_available,
            "shared_sink_last_error": self._shared_sink_last_error,
            "shared_parse_rejections_total": self.shared_parse_rejections_total,
            "capture_failures_total": self.capture_failures_total,
            "shared_sink_entries_key": self._shared_sink_entries_key if shared_enabled else None,
            "shared_sink_seq_key": self._shared_sink_seq_key if shared_enabled else None,
        }

    def list_entries(
        self,
        *,
        query: DashboardLogQuery,
        limit: int = 100,
        before_id: int | None = None,
    ) -> tuple[list[DashboardLogEntry], bool]:
        safe_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        with self._lock:
            snapshot = tuple(self._entries)

        matched: list[DashboardLogEntry] = []
        unified_before = is_unified_cursor_value(before_id)
        for entry in reversed(snapshot):
            if before_id is not None and resolve_entry_pagination_key(
                entry, unified_cursor_domain=unified_before
            ) >= before_id:
                continue
            if not query.matches(entry):
                continue
            matched.append(entry)
            if len(matched) >= safe_limit + 1:
                break

        has_more = len(matched) > safe_limit
        if has_more:
            matched = matched[:safe_limit]
        return matched, has_more

    def build_read_coverage(
        self,
        *,
        read_path: str,
        entries: list[DashboardLogEntry] | tuple[DashboardLogEntry, ...] = (),
    ) -> dict[str, Any]:
        """Describe which processes the accompanying result actually covers.

        ``covers_all_processes`` is a property of the store that answered, not of
        the returned page: the shared sink is the only store every backend process
        writes to, so a shared read covers all of them even when the page happens
        to contain rows from one process. ``process_ids_in_result`` reports what is
        literally in the page.
        """

        shared_read = read_path == READ_PATH_SHARED
        process_ids_in_result = sorted(
            {
                int(getattr(entry, "process_id", 0) or 0)
                for entry in entries
                if int(getattr(entry, "process_id", 0) or 0) > 0
            }
        )
        return {
            "read_path": read_path,
            "storage_kind": STORAGE_KIND_REDIS_SHARED if shared_read else STORAGE_KIND_PROCESS_LOCAL_MEMORY,
            "process_scope": PROCESS_SCOPE_MULTI_PROCESS_SHARED if shared_read else PROCESS_SCOPE_CURRENT_PROCESS_ONLY,
            "covers_all_processes": shared_read,
            "current_process_id": os.getpid(),
            "process_ids_in_result": process_ids_in_result,
            "shared_sink_enabled": self._shared_sink_enabled(),
            "shared_sink_available": bool(self._shared_sink_available) if self._shared_sink_available is not None else False,
            "shared_sink_last_error": self._shared_sink_last_error,
            "shared_parse_rejections_total": self.shared_parse_rejections_total,
            "capture_failures_total": self.capture_failures_total,
            "coverage_notice": SHARED_COVERAGE_NOTICE if shared_read else LOCAL_COVERAGE_NOTICE,
            "source_integrity": "incomplete" if self.shared_parse_rejections_total or self.capture_failures_total else "unknown",
            "integrity_scope": "current_process_cumulative_parse_attempts_not_unique_records",
        }

    def list_entries_with_diagnostics(
        self,
        *,
        query: DashboardLogQuery,
        limit: int = 100,
        before_id: int | None = None,
    ) -> tuple[list[DashboardLogEntry], bool, dict[str, Any]]:
        # The shared sink is authoritative whenever it can be read. It previously
        # only won when it returned a non-empty page, which meant an empty shared
        # result silently fell back to this process's own buffer -- switching id
        # spaces mid-pagination and, on the router, making worker-process records
        # unreachable in normal operation.
        shared_result = self._list_entries_from_shared_sink(query=query, limit=limit, before_id=before_id)
        if shared_result is not None:
            entries, has_more = shared_result
            diagnostics = self.build_read_coverage(read_path=READ_PATH_SHARED, entries=entries)
            diagnostics["fallback_used"] = False
            return entries, has_more, diagnostics

        local_entries, local_has_more = self.list_entries(query=query, limit=limit, before_id=before_id)
        read_path = READ_PATH_LOCAL_FALLBACK if self._shared_sink_enabled() else READ_PATH_LOCAL
        diagnostics = self.build_read_coverage(read_path=read_path, entries=local_entries)
        diagnostics["fallback_used"] = read_path == READ_PATH_LOCAL_FALLBACK
        return local_entries, local_has_more, diagnostics

    def list_entries_after(
        self,
        *,
        query: DashboardLogQuery,
        after_id: int,
        limit: int = 120,
    ) -> list[DashboardLogEntry]:
        safe_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        with self._lock:
            snapshot = tuple(self._entries)

        matched: list[DashboardLogEntry] = []
        unified_after = is_unified_cursor_value(after_id)
        for entry in snapshot:
            if resolve_entry_pagination_key(entry, unified_cursor_domain=unified_after) <= after_id:
                continue
            if not query.matches(entry):
                continue
            matched.append(entry)
            if len(matched) >= safe_limit:
                break
        return matched

    def _list_entries_after_from_shared_sink(
        self,
        *,
        query: DashboardLogQuery,
        after_id: int,
        limit: int,
    ) -> list[DashboardLogEntry] | None:
        client = self._get_shared_sink_client()
        if client is None:
            return None

        safe_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        # New records are LPUSHed, so the tail of the stream lives at the head of
        # the list. This is polled per connected client, so it reads a bounded head
        # window instead of the whole retained list. The window is not truncated
        # early on the first old-looking record: entries from different processes
        # can be pushed slightly out of timestamp order, so the whole window is
        # scanned and filtered by cursor.
        head_window = min(
            max(safe_limit * 2, MAX_QUERY_LIMIT),
            max(1, int(getattr(self, "_max_entries", MAX_QUERY_LIMIT) or MAX_QUERY_LIMIT)),
        )
        try:
            raw_items = client.lrange(self._shared_sink_entries_key, 0, head_window - 1)
        except Exception as exc:
            self._shared_sink_client = None
            self._shared_sink_available = False
            self._shared_sink_last_error = str(exc)
            self._shared_sink_circuit_open_until = time.monotonic() + _SHARED_SINK_CIRCUIT_OPEN_SECONDS
            return None

        matched: list[DashboardLogEntry] = []
        unified_after = is_unified_cursor_value(after_id)
        for raw_item in raw_items or ():
            entry = self._shared_entry(raw_item)
            if entry is None:
                continue
            if resolve_entry_pagination_key(entry, unified_cursor_domain=unified_after) <= after_id:
                continue
            if not query.matches(entry):
                continue
            matched.append(entry)

        self._shared_sink_available = True
        self._shared_sink_last_error = None
        # Head-first scan yields newest-first; the stream contract is ascending.
        matched.sort(key=lambda entry: entry.cursor)
        return matched[:safe_limit]

    def list_entries_after_with_diagnostics(
        self,
        *,
        query: DashboardLogQuery,
        after_id: int,
        limit: int = 120,
    ) -> tuple[list[DashboardLogEntry], dict[str, Any]]:
        shared_entries = self._list_entries_after_from_shared_sink(
            query=query,
            after_id=after_id,
            limit=limit,
        )
        if shared_entries is not None:
            return shared_entries, self.build_read_coverage(read_path=READ_PATH_SHARED, entries=shared_entries)

        local_entries = self.list_entries_after(query=query, after_id=after_id, limit=limit)
        read_path = READ_PATH_LOCAL_FALLBACK if self._shared_sink_enabled() else READ_PATH_LOCAL
        return local_entries, self.build_read_coverage(read_path=read_path, entries=local_entries)

    def get_latest_cursor(self) -> int:
        """Newest unified cursor in this process's buffer."""

        with self._lock:
            if not self._entries:
                return 0
            return self._entries[-1].cursor

    def get_latest_cursor_with_diagnostics(self) -> tuple[int, dict[str, Any]]:
        """Newest unified cursor across every process, when the shared sink answers.

        Called once per stream connection to pick the point to start tailing from.
        It scans a short head window rather than a single element: the head is the
        last record PUSHED, which is not necessarily the record with the highest
        cursor when processes interleave, and starting below the true maximum makes
        the first poll replay entries the client did not ask for.
        """

        client = self._get_shared_sink_client()
        if client is not None:
            try:
                head_items = client.lrange(
                    self._shared_sink_entries_key,
                    0,
                    _LATEST_CURSOR_HEAD_WINDOW - 1,
                )
            except Exception as exc:
                self._shared_sink_client = None
                self._shared_sink_available = False
                self._shared_sink_last_error = str(exc)
                self._shared_sink_circuit_open_until = time.monotonic() + _SHARED_SINK_CIRCUIT_OPEN_SECONDS
            else:
                self._shared_sink_available = True
                self._shared_sink_last_error = None
                observed: list[DashboardLogEntry] = []
                for raw_item in head_items or ():
                    entry = self._shared_entry(raw_item)
                    if entry is not None:
                        observed.append(entry)
                # A record this process just wrote is also "already seen", so the
                # local buffer participates in the maximum.
                latest_cursor = max(
                    [entry.cursor for entry in observed] + [self.get_latest_cursor()],
                    default=0,
                )
                return latest_cursor, self.build_read_coverage(
                    read_path=READ_PATH_SHARED,
                    entries=observed,
                )

        read_path = READ_PATH_LOCAL_FALLBACK if self._shared_sink_enabled() else READ_PATH_LOCAL
        return self.get_latest_cursor(), self.build_read_coverage(read_path=read_path)

    def attach_to_logger(self, logger: logging.Logger) -> None:
        for handler in logger.handlers:
            if (
                isinstance(handler, DashboardLogCaptureHandler)
                and getattr(handler, "dashboard_log_service", None) is self
            ):
                return
        logger.addHandler(DashboardLogCaptureHandler(self))

    def attach_to_named_loggers(self, logger_names: list[str] | tuple[str, ...] | set[str] | frozenset[str]) -> list[str]:
        attached: list[str] = []
        for logger_name in sorted({str(name).strip() for name in logger_names if str(name).strip()}):
            logger = logging.getLogger(logger_name)
            was_attached = self.has_capture_handler_attached(logger)
            self.attach_to_logger(logger)
            if not was_attached:
                attached.append(logger_name)
        return attached

    def attach_to_root_logger(self, root_logger: logging.Logger | None = None) -> None:
        root = root_logger or logging.getLogger()
        self.attach_to_logger(root)


_dashboard_log_stream_service: DashboardLogStreamService | None = None


def get_dashboard_log_stream_service() -> DashboardLogStreamService:
    global _dashboard_log_stream_service
    if _dashboard_log_stream_service is None:
        _dashboard_log_stream_service = DashboardLogStreamService()
    return _dashboard_log_stream_service
