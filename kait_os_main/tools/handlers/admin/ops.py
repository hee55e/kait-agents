"""Admin runtime lifecycle control tool."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import UUID, uuid4

from sqlalchemy import select

from kait_os_main.contracts.api_routes import HEALTH_PATH
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.events import get_event_trace_context
from kait_os_main.core.common.tool_result_presentation import prune_null_values
from kait_os_main.db_models.user import User
from kait_os_main.logging_config import get_logging_runtime_diagnostics
from kait_os_main.services.runtime.restart_handoff_state import (
    build_restart_handoff_payload,
    mark_restart_handoff_ready,
)
from kait_os_main.services.runtime.restart_handoff_state import (
    load_restart_state as _load_shared_restart_state,
)
from kait_os_main.services.runtime.restart_handoff_state import (
    save_restart_state as _save_shared_restart_state,
)
from kait_os_main.services.system.dashboard_logs_contracts import (
    VALID_LOG_LEVELS,
    DashboardLogQuery,
    build_log_correlation_ref,
    classify_log_correlation_relation,
    classify_log_correlation_scope,
    normalize_log_level_filter,
)
from kait_os_main.services.system.dashboard_logs_service import get_dashboard_log_stream_service
from kait_os_main.tools.handlers.admin.runtime_control import (
    emergency_stop_all_runtime,
    restart_backend_runtime_refresh,
    resume_messenger_ingress_runtime,
    runtime_process_identity,
    runtime_refresh_scope,
)
from kait_os_main.tools.handlers.common.handler_io import extract_trace_id
from kait_os_main.utils.logger import redact_sensitive_text

ADMIN_CONTEXT_MISSING = "ADMIN_CONTEXT_MISSING"
ADMIN_PERMISSION_DENIED = "ADMIN_PERMISSION_DENIED"
ADMIN_VALIDATION_FAILED = "ADMIN_VALIDATION_FAILED"
ADMIN_RUNTIME_FAILED = "ADMIN_RUNTIME_FAILED"
ADMIN_RESTART_NOT_CONFIGURED = "ADMIN_RESTART_NOT_CONFIGURED"

_RESTART_DISPATCH_LOCK_TTL_SECONDS = 180
_SUPERVISOR_RESTART_COMMAND_MODE = "supervisor_deferred"
_SUPERVISOR_RESTART_COMMAND_SOURCE = "env_supervisor"
_DEFAULT_SERVER_PROFILE = "server"
_DEFAULT_CLIENT_PROFILE = "client_local"
_PROFILE_ENV_KEYS = ("KAIT_RUN_PROFILE", "KAIT_RUNTIME_PROFILE")
_AUTO_SERVER_PORT_RELEASE_TIMEOUT_SECONDS = 20.0
_AUTO_SERVER_SOFT_KILL_WAIT_SECONDS = 4.0
_AUTO_SERVER_FORCE_KILL_WAIT_SECONDS = 2.0
_AUTO_SERVER_SPAWN_RETRY_COUNT = 2
_AUTO_SERVER_SPAWN_RETRY_DELAY_SECONDS = 1.2

logger = logging.getLogger(__name__)


def _now_utc() -> datetime:
    return datetime.now(tz=UTC)


def _duration_ms(started_at: float) -> int:
    return max(0, int((time.perf_counter() - started_at) * 1000))


def _build_envelope(
    *,
    started_at: float,
    success: bool,
    data: dict[str, Any],
    trace_id: str | None,
    error_code: str | None = None,
    error_message: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
        "success": bool(success),
        "data": data,
        "meta": {
            "duration_ms": _duration_ms(started_at),
            "truncated": False,
            "warnings": list(warnings or []),
        },
    }
    if isinstance(data.get("summary"), str):
        envelope["summary"] = data["summary"]
    if not success:
        envelope["error_code"] = error_code or ADMIN_RUNTIME_FAILED
        envelope["error_message"] = error_message or "admin operation failed"
    if trace_id is not None:
        envelope["meta"]["trace_id"] = trace_id
    return prune_null_values(envelope)


def _public_error(
    envelope: dict[str, Any],
    *,
    preserve_legacy_fields: bool = True,
) -> dict[str, Any]:
    """Attach the canonical public error owner, optionally retaining compatibility fields."""

    if bool(envelope.get("success")):
        return envelope
    existing_error = envelope.get("error")
    if isinstance(existing_error, dict):
        code = str(existing_error.get("code") or envelope.get("error_code") or ADMIN_RUNTIME_FAILED)
        message = str(existing_error.get("message") or envelope.get("error_message") or "admin operation failed")
    else:
        code = str(envelope.get("error_code") or ADMIN_RUNTIME_FAILED)
        message = str(envelope.get("error_message") or "admin operation failed")
    envelope["error"] = {"code": code, "message": message}
    if not preserve_legacy_fields:
        envelope.pop("error_code", None)
        envelope.pop("error_message", None)
    return envelope


def _delegated_admin_data(action: str, delegated_result: Any) -> dict[str, Any]:
    projected: dict[str, Any] = {"action": action}
    if isinstance(delegated_result, dict):
        inner_data = delegated_result.get("data")
        if isinstance(inner_data, dict):
            projected.update(inner_data)
    projected["action"] = action
    return projected


def _delegated_admin_warnings(delegated_result: Any) -> list[str]:
    if not isinstance(delegated_result, dict):
        return []
    inner_meta = delegated_result.get("meta")
    if not isinstance(inner_meta, dict):
        return []
    return [str(item) for item in (inner_meta.get("warnings") or []) if str(item).strip()]


def _coerce_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(parsed, maximum))


def _coerce_float(value: Any, *, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed < minimum:
        return minimum
    if parsed > maximum:
        return maximum
    return parsed


_MAX_LOG_LIMIT = 1000

_LOG_BATCH_SIZE = 200

_MAX_LOG_POST_FILTER_SCAN_BUDGET = _MAX_LOG_LIMIT * 5

_DEFAULT_ADMIN_TEXT_FIELD_CHARS = 1200

_MAX_ADMIN_TEXT_FIELD_CHARS = 200_000

_MAX_LOG_FILE_SCAN_LINES = 5000

_MAX_PROBLEM_TRACE_RETAINED_SCAN_FILES = 64

_MAX_PROBLEM_TRACE_RETAINED_SCAN_BYTES = 32 * 1024 * 1024

_MAX_PROBLEM_TRACE_RETAINED_SCAN_LINES = 250_000

_PROBLEM_TRACE_FILE_PATTERN = "engine-problems-*.jsonl"

_ADMIN_TEXT_REDACTION_NOTICE = "[redacted: provider safety filter text]"

_TRACEBACK_REDACTION_NOTICE = "[redacted: traceback omitted; use focused filters or source logs for details]"

_QUERY_ECHO_MARKERS = (
    "admin_backend_logs",
    "last_tool_call_signature",
    "tool_call_signature",
    "source_tool",
)

_LOG_SOURCE_VALUES = frozenset({"dashboard", "problem_trace", "all", "auto"})


_DEFAULT_LOG_SOURCE = "problem_trace"

_LOG_DETAIL_VALUES = frozenset({"compact", "full"})

_PROVIDER_SAFETY_FILTER_MARKERS = (
    "flagged for possible cybersecurity risk",
    "Trusted Access for Cyber",
)

_TRACEBACK_MARKERS = (
    "Traceback (most recent call last):",
    "Full traceback:",
)

_TRACEBACK_FRAME_FILE_PATTERN = re.compile(r"File\s+([\"'])([^\"'\n]+)\1")

_ABSOLUTE_PATH_OR_URL_PATTERN = re.compile(
    r"https?://[^\s\"']+|file://[^\s\"']+|[A-Za-z]:[\\/][^\s\"']+|(?<![A-Za-z0-9_.-])/(?:[^\s\"']+)"
)

_ABSOLUTE_PATH_TRAILING_PUNCTUATION = ".,;:)]}"

_MAX_ADMIN_EXCEPTION_CHARS = 20_000

def _normalize_level_filter(raw_level: Any) -> tuple[frozenset[str] | None, str | None]:
    levels, invalid = normalize_log_level_filter(raw_level)
    if invalid:
        return None, f"invalid level filter: {', '.join(sorted(set(invalid)))}"
    return levels, None

def _normalize_optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None

def _sanitize_admin_text(value: Any, *, max_chars: int = _MAX_ADMIN_TEXT_FIELD_CHARS) -> tuple[str, bool]:
    """Keep admin diagnostic payloads safe and compact for LLM context ingestion."""

    text = str(value or "")
    redacted = False
    provider_filter_hit = any(marker in text for marker in _PROVIDER_SAFETY_FILTER_MARKERS)
    if any(marker in text for marker in _TRACEBACK_MARKERS):
        first_line = text.splitlines()[0] if text.splitlines() else ""
        text = f"{first_line}\n{_TRACEBACK_REDACTION_NOTICE}"
        redacted = True
    if provider_filter_hit:
        text = _ADMIN_TEXT_REDACTION_NOTICE
        redacted = True
    secret_redacted_text = redact_sensitive_text(text)
    if secret_redacted_text != text:
        text = secret_redacted_text
        redacted = True
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
        redacted = True
    return text, redacted

def _public_source_name(path_text: str) -> str:
    """Project a traceback frame path to a repo-relative (or bare) file name.

    Same policy as ``source_file``: the owner needs to know which file failed,
    never where the machine keeps it.
    """

    normalized = str(path_text or "").replace("\\", "/")
    if not normalized:
        return ""
    root = _project_root().as_posix().rstrip("/")
    if root and normalized.lower().startswith(f"{root.lower()}/"):
        return normalized[len(root) + 1 :]
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:/", normalized):
        return normalized.rsplit("/", 1)[-1]
    return normalized

def _public_file_uri_source_name(uri_text: str) -> str:
    """Treat file URIs as local paths and remove host filesystem prefixes."""

    parsed = urlparse(str(uri_text or ""))
    decoded_path = unquote(parsed.path or "").replace("\\", "/")
    if re.match(r"^/[A-Za-z]:/", decoded_path):
        decoded_path = decoded_path[1:]
    elif parsed.netloc and parsed.netloc.lower() != "localhost":
        decoded_path = f"//{unquote(parsed.netloc)}{decoded_path}"
    return _public_source_name(decoded_path or unquote(parsed.netloc))

def _scrub_absolute_paths(text: str) -> tuple[str, bool]:
    """Remove host filesystem prefixes while preserving URLs and relative paths."""

    def project(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.lower().startswith(("http://", "https://")):
            return token
        core = token.rstrip(_ABSOLUTE_PATH_TRAILING_PUNCTUATION)
        suffix = token[len(core) :]
        if core.lower().startswith("file://"):
            return f"{_public_file_uri_source_name(core)}{suffix}"
        return f"{_public_source_name(core)}{suffix}"

    scrubbed = _ABSOLUTE_PATH_OR_URL_PATTERN.sub(project, text)
    return scrubbed, scrubbed != text

def _sanitize_exception_text(value: Any, *, max_chars: int = _MAX_ADMIN_EXCEPTION_CHARS) -> tuple[str, bool]:
    """Keep the traceback body but strip host paths and secrets.

    ``message`` collapses tracebacks to protect the caller's context budget. The
    dedicated exception field makes the opposite trade: it is the only way the
    traceback already written to disk reaches the owner, so the frames survive
    and only the absolute path prefix is removed.
    """

    text = str(value or "")
    if not text.strip():
        return "", False
    redacted = False
    scrubbed = _TRACEBACK_FRAME_FILE_PATTERN.sub(
        lambda match: f"File {match.group(1)}{_public_source_name(match.group(2))}{match.group(1)}",
        text,
    )
    if scrubbed != text:
        text = scrubbed
        redacted = True
    text, absolute_path_redacted = _scrub_absolute_paths(text)
    if absolute_path_redacted:
        redacted = True
    if any(marker in text for marker in _PROVIDER_SAFETY_FILTER_MARKERS):
        return _ADMIN_TEXT_REDACTION_NOTICE, True
    secret_redacted_text = redact_sensitive_text(text)
    if secret_redacted_text != text:
        text = secret_redacted_text
        redacted = True
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
        redacted = True
    return text, redacted

def _serialize_log_entry(
    entry: Any,
    *,
    detail: str = "compact",
    max_message_chars: int = _MAX_ADMIN_TEXT_FIELD_CHARS,
    correlation_target: DashboardLogQuery | None = None,
) -> dict[str, Any]:
    message, message_redacted = _sanitize_admin_text(
        getattr(entry, "message", ""),
        max_chars=max_message_chars,
    )
    source = str(getattr(entry, "source", "dashboard") or "dashboard")
    serialized = {
        "entry_id": int(getattr(entry, "entry_id", 0) or 0),
        "created_at": str(getattr(entry, "created_at", "")),
        "level": str(getattr(entry, "level", "")),
        "logger": str(getattr(entry, "logger", "")),
        "message": message,
    }

    source_path = _normalize_optional_text(getattr(entry, "source_path", None))
    line_number = getattr(entry, "line_number", None)
    if detail == "full":
        target = correlation_target or DashboardLogQuery()
        serialized.update(
            {
                "created_at_ms": int(getattr(entry, "created_at_ms", 0) or 0),
                # Store-independent pagination key; pass back as before_id.
                "cursor": int(getattr(entry, "cursor", 0) or 0),
                # Which backend process emitted the line (0 = unknown).
                "process_id": int(getattr(entry, "process_id", 0) or 0),
                "service": str(getattr(entry, "service", "")),
                "request_id": _normalize_optional_text(getattr(entry, "request_id", None)),
                "response_id": _normalize_optional_text(getattr(entry, "response_id", None)),
                "execution_id": _normalize_optional_text(getattr(entry, "execution_id", None)),
                "session_id": _normalize_optional_text(getattr(entry, "session_id", None)),
                "ai_instance_id": _normalize_optional_text(getattr(entry, "ai_instance_id", None)),
                "user_id": _normalize_optional_text(getattr(entry, "user_id", None)),
                "turn_id": _normalize_optional_text(getattr(entry, "turn_id", None)),
                "provider": _normalize_optional_text(getattr(entry, "provider", None)),
                "model": _normalize_optional_text(getattr(entry, "model", None)),
                "openai_response_id": _normalize_optional_text(getattr(entry, "openai_response_id", None)),
                "response_status": _normalize_optional_text(getattr(entry, "response_status", None)),
                "correlation_ref": build_log_correlation_ref(entry),
                "correlation_scope": classify_log_correlation_scope(entry),
                "correlation_relation": classify_log_correlation_relation(entry, target),
                "source": source,
            }
        )
        source_entry_id = getattr(entry, "source_entry_id", None)
        if source_entry_id is not None:
            serialized["source_entry_id"] = source_entry_id
        # The traceback is on disk but used to be dropped on the way here, which
        # left the owner reading "something failed" with no frames. full detail
        # is the explicit evidence opt-in, so it ships there.
        exception_text, exception_redacted = _sanitize_exception_text(getattr(entry, "exception", None))
        if exception_text:
            serialized["exception"] = exception_text
            if exception_redacted:
                serialized["exception_redacted"] = True
    elif source != "dashboard":
        serialized["source"] = source

    if source_path:
        serialized["source_file"] = Path(source_path).name
    if line_number is not None and (detail == "full" or source != "dashboard"):
        serialized["line_number"] = int(line_number)
    if message_redacted:
        serialized["message_redacted"] = True
    return serialized

def _deduplicate_log_entries(entries: list[Any]) -> tuple[list[Any], int]:
    """Collapse mirrored events across distinct sinks while preserving source-local repeats."""

    unique: list[Any] = []
    seen_sink_ids: dict[tuple[Any, ...], set[str]] = {}
    duplicate_count = 0
    for entry in entries:
        created_at_ms = int(getattr(entry, "created_at_ms", 0) or 0)
        if created_at_ms <= 0:
            created_at_ms = _parse_iso_timestamp_to_ms(getattr(entry, "created_at", None))
        if created_at_ms <= 0:
            unique.append(entry)
            continue
        identity = (
            created_at_ms,
            str(getattr(entry, "level", "") or "").upper(),
            str(getattr(entry, "logger", "") or ""),
            str(getattr(entry, "message", "") or ""),
            _normalize_optional_text(getattr(entry, "session_id", None)),
            _normalize_optional_text(getattr(entry, "ai_instance_id", None)),
            _normalize_optional_text(getattr(entry, "user_id", None)),
            _normalize_optional_text(getattr(entry, "execution_id", None)),
            _normalize_optional_text(getattr(entry, "turn_id", None)),
            _normalize_optional_text(getattr(entry, "provider", None)),
            _normalize_optional_text(getattr(entry, "model", None)),
            _normalize_optional_text(getattr(entry, "request_id", None)),
            _normalize_optional_text(getattr(entry, "response_id", None)),
            _normalize_optional_text(getattr(entry, "openai_response_id", None)),
            _normalize_optional_text(getattr(entry, "response_status", None)),
        )
        source = str(getattr(entry, "source", "dashboard") or "dashboard").strip().lower()
        source_path = _normalize_optional_text(getattr(entry, "source_path", None))
        sink_id = f"{source}:{Path(source_path).name}" if source_path else source
        identity_sinks = seen_sink_ids.setdefault(identity, set())
        if sink_id in identity_sinks:
            unique.append(entry)
            continue
        if identity_sinks:
            duplicate_count += 1
            identity_sinks.add(sink_id)
            continue
        identity_sinks.add(sink_id)
        unique.append(entry)
    return unique, duplicate_count

def _matches_log_filters(
    entry: Any,
    *,
    logger_prefix: str,
    contains: str,
    request_id: str,
    response_id: str,
    execution_id: str,
    openai_response_id: str,
    response_status: str,
) -> bool:
    logger_name = str(getattr(entry, "logger", ""))
    message = str(getattr(entry, "message", ""))
    entry_request_id = str(getattr(entry, "request_id", "") or "")
    entry_response_id = str(getattr(entry, "response_id", "") or "")
    entry_execution_id = str(getattr(entry, "execution_id", "") or "")
    entry_openai_response_id = str(getattr(entry, "openai_response_id", "") or getattr(entry, "response_id", "") or "")
    entry_response_status = str(getattr(entry, "response_status", "") or "")
    if logger_prefix and not logger_name.startswith(logger_prefix):
        return False
    if contains and contains.lower() not in message.lower():
        return False
    if request_id and entry_request_id.lower() != request_id.lower():
        return False
    if response_id and entry_response_id.lower() != response_id.lower():
        return False
    if execution_id and entry_execution_id.lower() != execution_id.lower():
        return False
    if openai_response_id and entry_openai_response_id.lower() != openai_response_id.lower():
        return False
    if response_status and entry_response_status.lower() != response_status.lower():
        return False
    return True

def _coerce_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off", "none", "disabled"}:
        return False
    return default

def _coerce_log_source(value: Any) -> str:
    source = str(value or _DEFAULT_LOG_SOURCE).strip().lower()
    return source if source in _LOG_SOURCE_VALUES else _DEFAULT_LOG_SOURCE

def _coerce_log_detail(value: Any) -> str:
    detail = str(value or "compact").strip().lower()
    return detail if detail in _LOG_DETAIL_VALUES else "compact"

def _coerce_message_limit(value: Any) -> int:
    return _coerce_int(
        value,
        default=_DEFAULT_ADMIN_TEXT_FIELD_CHARS,
        minimum=256,
        maximum=_MAX_ADMIN_TEXT_FIELD_CHARS,
    )

def _is_likely_query_echo_entry(entry: Any) -> bool:
    message = str(getattr(entry, "message", "") or "").lower()
    if not message:
        return False
    return "admin_backend_logs" in message and any(marker in message for marker in _QUERY_ECHO_MARKERS)

def _entry_matches_full_filters(
    entry: Any,
    *,
    logger_prefix: str,
    contains: str,
    request_id: str,
    response_id: str,
    execution_id: str,
    openai_response_id: str,
    response_status: str,
    exclude_query_echoes: bool,
) -> tuple[bool, str | None]:
    if exclude_query_echoes and _is_likely_query_echo_entry(entry):
        return False, "query_echo"
    if not _matches_log_filters(
        entry,
        logger_prefix=logger_prefix,
        contains=contains,
        request_id=request_id,
        response_id=response_id,
        execution_id=execution_id,
        openai_response_id=openai_response_id,
        response_status=response_status,
    ):
        return False, "post_filter"
    return True, None

def _parse_iso_timestamp_to_ms(value: Any) -> int:
    if not value:
        return 0
    try:
        text = str(value).strip()
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp() * 1000)
    except Exception:
        return 0

def _read_tail_lines(file_path: str, *, max_lines: int) -> tuple[list[tuple[int, str]], bool, int, str | None]:
    """Read a bounded suffix without walking the file from byte zero."""

    try:
        path = Path(file_path)
        if not path.is_file():
            return [], False, 0, "not_file"
        line_limit = max(1, int(max_lines))
        chunk_size = 64 * 1024
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            file_size = handle.tell()
            position = file_size
            buffer = b""
            while position > 0 and buffer.count(b"\n") <= line_limit and len(buffer) < _MAX_PROBLEM_TRACE_RETAINED_SCAN_BYTES:
                read_size = min(chunk_size, position, _MAX_PROBLEM_TRACE_RETAINED_SCAN_BYTES - len(buffer))
                position -= read_size
                handle.seek(position)
                buffer = handle.read(read_size) + buffer
        raw_lines = buffer.splitlines()
        truncated = position > 0 or len(raw_lines) > line_limit
        selected = raw_lines[-line_limit:]
        first_line_number = 1 if not truncated else 0
        lines = [
            (first_line_number + index if first_line_number else 0, raw.decode("utf-8", errors="replace"))
            for index, raw in enumerate(selected)
        ]
        return lines, truncated, file_size - position, None
    except Exception as exc:
        return [], False, 0, str(exc)

def _discover_problem_trace_files(files: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    candidates: dict[str, Path] = {}
    discovery_errors: list[dict[str, Any]] = []
    for file_path in files:
        path = Path(file_path)
        candidates[str(path)] = path
        try:
            for candidate in path.parent.glob(_PROBLEM_TRACE_FILE_PATTERN):
                if candidate.is_file():
                    candidates[str(candidate)] = candidate
        except Exception as exc:
            safe_error, _ = _sanitize_admin_text(str(exc).replace(str(path.parent), path.parent.name or "."))
            discovery_errors.append({"directory": path.parent.name or ".", "error": safe_error})

    def newest_first(path: Path) -> tuple[int, str]:
        try:
            return int(path.stat().st_mtime_ns), path.name
        except OSError:
            return 0, path.name

    ordered = sorted(candidates.values(), key=newest_first, reverse=True)
    return [str(path) for path in ordered], discovery_errors

def _is_exact_problem_trace_lookup(
    *,
    request_id: str,
    response_id: str,
    execution_id: str,
    openai_response_id: str,
) -> bool:
    return any((request_id, response_id, execution_id, openai_response_id))

def _read_problem_trace_lines(
    file_path: str,
    *,
    max_lines: int,
    full_scan: bool,
    byte_budget: int,
    line_budget: int,
) -> tuple[list[tuple[int, str]], dict[str, Any], str | None]:
    if not full_scan:
        lines, truncated, bytes_read, error = _read_tail_lines(file_path, max_lines=max_lines)
        return lines, {
            "bytes_scanned": bytes_read,
            "truncated": truncated,
            "partial": False,
            "line_budget_exhausted": False,
        }, error

    scan: dict[str, Any] = dict(bytes_scanned=0, truncated=False, partial=False, line_budget_exhausted=False)
    lines: list[tuple[int, str]] = []
    try:
        with Path(file_path).open("rb") as handle:
            captured_size = os.fstat(handle.fileno()).st_size
            if captured_size > byte_budget:
                scan["required_bytes"] = captured_size
                return [], scan, "byte_budget"
            while scan["bytes_scanned"] < captured_size:
                if len(lines) >= line_budget:
                    scan.update(truncated=True, partial=True, line_budget_exhausted=True)
                    break
                raw_line = handle.readline(captured_size - scan["bytes_scanned"])
                if not raw_line:
                    scan.update(truncated=True, partial=True)
                    break
                scan["bytes_scanned"] += len(raw_line)
                lines.append((len(lines) + 1, raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace")))
        return lines, scan, None
    except OSError as exc:
        return [], scan, str(exc)

def _build_problem_trace_entry(raw_line: str, *, file_path: str, line_number: int) -> Any | None:
    normalized_line = raw_line.lstrip("\ufeff")
    if not normalized_line.strip():
        return None
    try:
        payload = json.loads(normalized_line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None

    timestamp = payload.get("timestamp") or payload.get("created_at") or payload.get("time")
    created_at_ms = _parse_iso_timestamp_to_ms(timestamp)
    if created_at_ms <= 0:
        created_at_ms = int(_now_utc().timestamp() * 1000)
    created_at = str(timestamp or datetime.fromtimestamp(created_at_ms / 1000, tz=UTC).isoformat().replace("+00:00", "Z"))
    logger_name = str(payload.get("logger") or "engine_problem_trace")
    message = str(payload.get("message") or payload.get("msg") or normalized_line)
    public_line_number = int(line_number) if int(line_number) > 0 else None
    return SimpleNamespace(
        entry_id=public_line_number or 0,
        created_at=created_at,
        created_at_ms=created_at_ms,
        level=str(payload.get("level") or "INFO").upper(),
        logger=logger_name,
        service=".".join(logger_name.split(".")[:3]) if logger_name else "engine_problem_trace",
        message=message,
        # Preserved verbatim here; redaction/path scrubbing happens at serialize
        # time so the in-process entry stays a faithful view of the JSONL row.
        exception=_normalize_optional_text(payload.get("exception")),
        request_id=_normalize_optional_text(payload.get("request_id")),
        response_id=_normalize_optional_text(payload.get("response_id")),
        execution_id=_normalize_optional_text(payload.get("execution_id")),
        session_id=_normalize_optional_text(payload.get("session_id")),
        ai_instance_id=_normalize_optional_text(payload.get("ai_instance_id")),
        user_id=_normalize_optional_text(payload.get("user_id")),
        turn_id=_normalize_optional_text(payload.get("turn_id")),
        provider=_normalize_optional_text(payload.get("provider")),
        model=_normalize_optional_text(payload.get("model") or payload.get("model_name")),
        openai_response_id=_normalize_optional_text(payload.get("openai_response_id") or payload.get("response_id")),
        response_status=_normalize_optional_text(payload.get("response_status")),
        source="problem_trace",
        source_path=file_path,
        source_entry_id=public_line_number,
        line_number=public_line_number,
    )

def _read_problem_trace_entries(
    *,
    diagnostics: dict[str, Any],
    query: DashboardLogQuery,
    logger_prefix: str,
    contains: str,
    request_id: str,
    response_id: str,
    execution_id: str,
    openai_response_id: str,
    response_status: str,
    exclude_query_echoes: bool,
    max_lines: int,
) -> tuple[list[Any], dict[str, Any]]:
    engine_problem_trace = diagnostics.get("engine_problem_trace")
    if not isinstance(engine_problem_trace, dict):
        return [], {"enabled": False, "files": [], "read_files": [], "errors": []}
    configured_files = [str(path) for path in (engine_problem_trace.get("files") or []) if str(path).strip()]
    public_files = [Path(file_path).name for file_path in configured_files]
    exact_lookup = _is_exact_problem_trace_lookup(
        request_id=request_id,
        response_id=response_id,
        execution_id=execution_id,
        openai_response_id=openai_response_id,
    )
    discovered_files, discovery_errors = _discover_problem_trace_files(configured_files)
    scan_files = discovered_files if exact_lookup else configured_files
    discovered_public_files = [Path(file_path).name for file_path in discovered_files]
    read_files: list[str] = []
    searched_files: list[str] = []
    skipped_files: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = list(discovery_errors)
    entries: list[Any] = []
    scanned_lines = 0
    scanned_bytes = 0
    malformed_lines = 0
    skipped_query_echoes = 0
    skipped_post_filter = 0
    truncated_files: list[str] = []
    remaining_bytes = _MAX_PROBLEM_TRACE_RETAINED_SCAN_BYTES
    remaining_lines = _MAX_PROBLEM_TRACE_RETAINED_SCAN_LINES
    budget_exhausted = False

    for file_index, file_path in enumerate(scan_files):
        source_file = Path(file_path).name
        if file_index >= _MAX_PROBLEM_TRACE_RETAINED_SCAN_FILES:
            skipped_files.extend({"file": Path(path).name, "reason": "file_budget"} for path in scan_files[file_index:])
            budget_exhausted = True
            break
        if remaining_bytes <= 0 or remaining_lines <= 0:
            skipped_files.extend({"file": Path(path).name, "reason": "scan_budget"} for path in scan_files[file_index:])
            budget_exhausted = True
            break

        lines, file_scan, error = _read_problem_trace_lines(
            file_path,
            max_lines=max_lines,
            full_scan=exact_lookup,
            byte_budget=remaining_bytes,
            line_budget=remaining_lines,
        )
        if error == "byte_budget":
            skipped_files.append(
                {"file": source_file, "reason": "byte_budget", "required_bytes": int(file_scan.get("required_bytes", 0) or 0)}
            )
            skipped_files.extend({"file": Path(path).name, "reason": "scan_budget"} for path in scan_files[file_index + 1 :])
            budget_exhausted = True
            break
        if error:
            safe_error, _ = _sanitize_admin_text(str(error).replace(file_path, source_file))
            errors.append({"file": source_file, "error": safe_error})
            continue

        read_files.append(source_file)
        searched_files.append(source_file)
        file_bytes = int(file_scan.get("bytes_scanned", 0) or 0)
        scanned_bytes += file_bytes
        remaining_bytes = max(0, remaining_bytes - file_bytes)
        if file_scan.get("truncated"):
            truncated_files.append(source_file)
        if file_scan.get("line_budget_exhausted"):
            budget_exhausted = True

        for line_number, raw_line in lines:
            scanned_lines += 1
            remaining_lines = max(0, remaining_lines - 1)
            entry = _build_problem_trace_entry(raw_line, file_path=file_path, line_number=line_number)
            if entry is None:
                malformed_lines += int(bool(raw_line.strip().lstrip("\ufeff")))
                continue
            if not query.matches(entry):
                skipped_post_filter += 1
                continue
            matches, reason = _entry_matches_full_filters(
                entry,
                logger_prefix=logger_prefix,
                contains=contains,
                request_id=request_id,
                response_id=response_id,
                execution_id=execution_id,
                openai_response_id=openai_response_id,
                response_status=response_status,
                exclude_query_echoes=exclude_query_echoes,
            )
            if not matches:
                if reason == "query_echo":
                    skipped_query_echoes += 1
                else:
                    skipped_post_filter += 1
                continue
            entries.append(entry)

        if budget_exhausted:
            skipped_files.extend({"file": Path(path).name, "reason": "scan_budget"} for path in scan_files[file_index + 1 :])
            break

    entries.sort(key=lambda item: (int(getattr(item, "created_at_ms", 0) or 0), int(getattr(item, "entry_id", 0) or 0)), reverse=True)
    coverage_complete = (
        not budget_exhausted
        and not errors
        and not truncated_files
        and not malformed_lines
        and bool(searched_files)
        and len(searched_files) == len(scan_files)
    )
    return entries, {
        "enabled": bool(engine_problem_trace.get("enabled")),
        "files": public_files,
        "discovered_files": discovered_public_files,
        "read_files": read_files,
        "searched_files": searched_files,
        "skipped_files": skipped_files,
        "errors": errors,
        "scanned_lines": scanned_lines,
        "scanned_bytes": scanned_bytes,
        "malformed_lines": malformed_lines,
        "skipped_post_filter": skipped_post_filter,
        "skipped_query_echoes": skipped_query_echoes,
        "truncated_files": truncated_files,
        "max_lines_per_file": max_lines,
        "coverage": {
            "mode": "retained_exact_id" if exact_lookup else "configured_tail",
            "complete": coverage_complete,
            "budget_exhausted": budget_exhausted,
            "files_discovered": len(discovered_files),
            "files_searched": len(searched_files),
            "file_budget": _MAX_PROBLEM_TRACE_RETAINED_SCAN_FILES,
            "bytes_scanned": scanned_bytes,
            "byte_budget": _MAX_PROBLEM_TRACE_RETAINED_SCAN_BYTES,
            "lines_scanned": scanned_lines,
            "line_budget": _MAX_PROBLEM_TRACE_RETAINED_SCAN_LINES,
        },
    }

async def admin_backend_logs(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    started_at = time.perf_counter()
    trace_id = extract_trace_id(params, context)

    is_admin, admin_error_code, admin_error = await _is_admin_context(context)
    if not is_admin:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=admin_error_code or ADMIN_PERMISSION_DENIED,
            error_message=admin_error or "admin permission required",
            data={"action": "backend_logs"},
        )

    level_set, level_error = _normalize_level_filter(params.get("level", "ALL"))
    if level_error:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message=level_error,
            data={
                "action": "backend_logs",
                "allowed_levels": [
                    "ALL",
                    *sorted(VALID_LOG_LEVELS),
                    "WARN",
                    "WARNNING",
                    "PROBLEMS",
                    "WARNING_AND_ABOVE",
                ],
            },
        )

    filters = params.get("filters")
    if not isinstance(filters, dict):
        filters = {}

    limit = _coerce_int(params.get("limit"), default=100, minimum=1, maximum=_MAX_LOG_LIMIT)

    detail = _coerce_log_detail(params.get("detail"))
    source = _coerce_log_source(params.get("source", filters.get("source")))
    exclude_query_echoes = _coerce_bool(
        params.get("exclude_query_echoes", filters.get("exclude_query_echoes")),
        default=True,
    )
    max_message_chars = _coerce_message_limit(params.get("max_message_chars", filters.get("max_message_chars")))
    logger_prefix = str(params.get("logger_prefix") or filters.get("logger_prefix") or "").strip()
    contains = str(params.get("contains") or filters.get("contains") or "").strip()
    since_seconds = _coerce_int(
        params.get("since_seconds", filters.get("since_seconds")),
        default=0,
        minimum=0,
        maximum=7 * 24 * 60 * 60,
    )
    before_id = params.get("before_id", filters.get("before_id"))
    before_id_value = None
    if before_id is not None:
        try:
            before_id_value = max(1, int(before_id))
        except (TypeError, ValueError):
            before_id_value = None

    request_id = str(params.get("request_id") or filters.get("request_id") or "").strip()
    response_id = str(params.get("response_id") or filters.get("response_id") or "").strip()
    execution_id = str(params.get("execution_id") or filters.get("execution_id") or "").strip()
    session_id = str(params.get("session_id") or filters.get("session_id") or "").strip()
    ai_instance_id = str(params.get("ai_instance_id") or filters.get("ai_instance_id") or "").strip()
    user_id = str(params.get("user_id") or filters.get("user_id") or "").strip()
    turn_id = str(params.get("turn_id") or filters.get("turn_id") or "").strip()
    provider = str(params.get("provider") or filters.get("provider") or "").strip()
    model = str(params.get("model") or filters.get("model") or "").strip()
    openai_response_id = str(
        params.get("openai_response_id") or filters.get("openai_response_id") or response_id or ""
    ).strip()
    response_status = str(params.get("response_status") or filters.get("response_status") or "").strip().lower()

    since = _now_utc() - timedelta(seconds=since_seconds) if since_seconds > 0 else None
    query = DashboardLogQuery(
        levels=level_set,
        service=logger_prefix or None,
        since=since,
        until=None,
        request_id=request_id or None,
        response_id=response_id or None,
        execution_id=execution_id or None,
        session_id=session_id or None,
        ai_instance_id=ai_instance_id or None,
        user_id=user_id or None,
        turn_id=turn_id or None,
        provider=provider or None,
        model=model or None,
        openai_response_id=openai_response_id or None,
        response_status=response_status or None,
    )

    log_service = get_dashboard_log_stream_service()
    runtime_diagnostics = get_logging_runtime_diagnostics()
    dashboard_log_diagnostics = (
        runtime_diagnostics.get("dashboard_log_service")
        if isinstance(runtime_diagnostics.get("dashboard_log_service"), dict)
        else {}
    )

    dashboard_entries: list[Any] = []
    has_more = False
    read_path_diagnostics: dict[str, Any] = {}
    pagination_cursor: int | None = None
    scan_budget = _MAX_LOG_POST_FILTER_SCAN_BUDGET
    scanned_dashboard_entries = 0
    skipped_post_filter = 0
    skipped_query_echoes = 0
    warnings: list[str] = []

    if before_id_value == 1:
        warnings.append(
            "before_id=1 is the oldest possible exclusive cursor and normally returns an empty range; "
            "omit before_id for latest logs or use next_cursor from a previous response."
        )

    if source in {"dashboard", "all", "auto"}:
        cursor = before_id_value
        list_with_diagnostics = getattr(log_service, "list_entries_with_diagnostics", None)
        if callable(list_with_diagnostics):
            while len(dashboard_entries) < limit and scan_budget > 0:
                batch_limit = min(max(_LOG_BATCH_SIZE, limit - len(dashboard_entries)), scan_budget)
                chunk, chunk_has_more, chunk_diagnostics = list_with_diagnostics(
                    query=query,
                    limit=batch_limit,
                    before_id=cursor,
                )
                if chunk_diagnostics:
                    read_path_diagnostics.update(chunk_diagnostics)
                if not chunk:
                    has_more = False
                    break

                scanned_dashboard_entries += len(chunk)
                limit_reached = False
                for entry in chunk:
                    matches, reason = _entry_matches_full_filters(
                        entry,
                        logger_prefix=logger_prefix,
                        contains=contains,
                        request_id=request_id,
                        response_id=response_id,
                        execution_id=execution_id,
                        openai_response_id=openai_response_id,
                        response_status=response_status,
                        exclude_query_echoes=exclude_query_echoes,
                    )
                    if not matches:
                        if reason == "query_echo":
                            skipped_query_echoes += 1
                        else:
                            skipped_post_filter += 1
                        continue
                    dashboard_entries.append(entry)
                    if len(dashboard_entries) >= limit:
                        limit_reached = True
                        break

                # Unified cursor, not entry_id: the shared sink and the process-local
                # buffer number entries in different id spaces, so an entry_id cursor
                # pages incorrectly whenever the next batch is served by the other one.
                pagination_cursor = int(getattr(chunk[-1], "cursor", 0) or 0) or chunk[-1].entry_id
                cursor = pagination_cursor
                scan_budget -= len(chunk)
                has_more = bool(chunk_has_more or limit_reached)
                if limit_reached or not chunk_has_more:
                    break
        else:
            while len(dashboard_entries) < limit and scan_budget > 0:
                batch_limit = min(max(_LOG_BATCH_SIZE, limit - len(dashboard_entries)), scan_budget)
                chunk, chunk_has_more = log_service.list_entries(
                    query=query,
                    limit=batch_limit,
                    before_id=cursor,
                )
                if not chunk:
                    has_more = False
                    break

                scanned_dashboard_entries += len(chunk)
                limit_reached = False
                for entry in chunk:
                    matches, reason = _entry_matches_full_filters(
                        entry,
                        logger_prefix=logger_prefix,
                        contains=contains,
                        request_id=request_id,
                        response_id=response_id,
                        execution_id=execution_id,
                        openai_response_id=openai_response_id,
                        response_status=response_status,
                        exclude_query_echoes=exclude_query_echoes,
                    )
                    if not matches:
                        if reason == "query_echo":
                            skipped_query_echoes += 1
                        else:
                            skipped_post_filter += 1
                        continue
                    dashboard_entries.append(entry)
                    if len(dashboard_entries) >= limit:
                        limit_reached = True
                        break

                pagination_cursor = chunk[-1].entry_id
                cursor = pagination_cursor
                scan_budget -= len(chunk)
                has_more = bool(chunk_has_more or limit_reached)
                if limit_reached or not chunk_has_more:
                    break

    include_problem_trace = source in {"problem_trace", "all"} or (
        source == "auto"
        and (
            bool(level_set and level_set.intersection({"WARNING", "ERROR", "CRITICAL"}))
            or bool(contains)
            or logger_prefix == "py.warnings"
            or _is_exact_problem_trace_lookup(
                request_id=request_id,
                response_id=response_id,
                execution_id=execution_id,
                openai_response_id=openai_response_id,
            )
        )
    )
    problem_trace_entries: list[Any] = []
    problem_trace_diagnostics: dict[str, Any] = {"enabled": False, "files": [], "read_files": [], "errors": []}
    if include_problem_trace:
        problem_trace_entries, problem_trace_diagnostics = _read_problem_trace_entries(
            diagnostics=runtime_diagnostics,
            query=query,
            logger_prefix=logger_prefix,
            contains=contains,
            request_id=request_id,
            response_id=response_id,
            execution_id=execution_id,
            openai_response_id=openai_response_id,
            response_status=response_status,
            exclude_query_echoes=exclude_query_echoes,
            max_lines=_MAX_LOG_FILE_SCAN_LINES,
        )

    combined_entries = [*dashboard_entries, *problem_trace_entries]
    combined_entries.sort(
        key=lambda item: (
            int(getattr(item, "created_at_ms", 0) or 0),
            0 if str(getattr(item, "source", "dashboard")) == "problem_trace" else 1,
            int(getattr(item, "entry_id", 0) or 0),
        ),
        reverse=True,
    )
    combined_entries, deduplicated_entries = _deduplicate_log_entries(combined_entries)
    combined_has_more = len(combined_entries) > limit
    page_entries = combined_entries[:limit]
    serialized_entries = [
        _serialize_log_entry(
            entry,
            detail=detail,
            max_message_chars=max_message_chars,
            correlation_target=query,
        )
        for entry in page_entries
    ]

    dashboard_page_entries = [
        entry for entry in page_entries if str(getattr(entry, "source", "dashboard") or "dashboard") == "dashboard"
    ]
    dashboard_returned = len(dashboard_page_entries)
    problem_trace_returned = sum(
        1 for entry in page_entries if str(getattr(entry, "source", "dashboard") or "dashboard") == "problem_trace"
    )
    source_counts = {
        "dashboard": dashboard_returned,
        "problem_trace": problem_trace_returned,
    }

    next_cursor = None
    if source != "problem_trace" and has_more:
        if dashboard_page_entries:
            next_cursor = (
                int(getattr(dashboard_page_entries[-1], "cursor", 0) or 0)
                or int(getattr(dashboard_page_entries[-1], "entry_id", 0) or 0)
                or pagination_cursor
            )
        else:
            next_cursor = pagination_cursor

    diagnostics = {
        "storage_kind": dashboard_log_diagnostics.get("storage_kind"),
        "process_scope": dashboard_log_diagnostics.get("process_scope"),
        "capture_handler_attached": bool(dashboard_log_diagnostics.get("capture_handler_attached", False)),
        "capture_handler_attached_logger_count": int(
            dashboard_log_diagnostics.get("capture_handler_attached_logger_count", 0) or 0
        ),
        "capture_handler_attached_logger_names": list(
            dashboard_log_diagnostics.get("capture_handler_attached_logger_names") or []
        ),
        "buffer_entry_count": int(dashboard_log_diagnostics.get("buffer_entry_count", 0) or 0),
        "buffer_max_entries": int(dashboard_log_diagnostics.get("buffer_max_entries", 0) or 0),
        "latest_entry_id": int(dashboard_log_diagnostics.get("latest_entry_id", 0) or 0),
        "root_logger_level": runtime_diagnostics.get("root_logger_level"),
        "root_logger_handler_count": int(runtime_diagnostics.get("root_logger_handler_count", 0) or 0),
        "root_logger_handler_types": list(runtime_diagnostics.get("root_logger_handler_types") or []),
        "reader_scope_note": (
            "admin_backend_logs defaults to the bounded engine_problem_trace (KAIT Problems) view. "
            "Use source=dashboard for the shared/current raw log stream or source=all to combine both."
        ),
        "scan": {
            "dashboard_scanned_entries": scanned_dashboard_entries,
            "dashboard_skipped_post_filter": skipped_post_filter,
            "dashboard_skipped_query_echoes": skipped_query_echoes,
            "dashboard_scan_budget": _MAX_LOG_POST_FILTER_SCAN_BUDGET,

            "deduplicated_entries": deduplicated_entries,
            "dashboard_scan_budget_remaining": max(0, scan_budget),
            "dashboard_scan_budget_exhausted": bool(scan_budget <= 0 and has_more and len(dashboard_entries) < limit),
            "exclude_query_echoes": exclude_query_echoes,
            "source_counts": source_counts,
        },
        "problem_trace": problem_trace_diagnostics,
        "execution_trace_writer": runtime_diagnostics.get("engine_observability_trace"),
        "query_help": {
            "latest_page": "omit before_id",
            "older_page": "pass data.next_cursor as filters.before_id",
            "before_id_1": "empty exclusive range; use only to prove there are no older dashboard entries",
            "self_echo": "contains/execution searches can match this tool call's own logged arguments; exclude_query_echoes defaults to true",
            "default_problem_view": "omit source to read the KAIT Problems engine_problem_trace view",
            "raw_log_drilldown": "use source=dashboard for the shared/current raw log stream",
            "combined_view": "use source=all only when problem-trace evidence is insufficient",
            "complete_warning_error_view": "use level=WARNING_AND_ABOVE and a concrete since_seconds window; source defaults to problem_trace",
        },
    }
    if read_path_diagnostics:
        diagnostics.update(read_path_diagnostics)
        if diagnostics.get("read_path") == "shared":
            diagnostics["reader_scope_note"] = (
                "admin_backend_logs is reading from the Redis-backed shared sink for dashboard entries, "
                "plus optional engine_problem_trace files."
            )
        elif diagnostics.get("read_path") == "local_fallback":
            diagnostics["reader_scope_note"] = (
                "admin_backend_logs attempted the shared sink first and fell back to the current process-local buffer."
            )
    if not serialized_entries and diagnostics["buffer_entry_count"] == 0 and source == "dashboard":
        diagnostics["empty_reason"] = "current_process_dashboard_log_buffer_empty"
    elif not serialized_entries and diagnostics["buffer_entry_count"] == 0 and not problem_trace_entries:
        diagnostics["empty_reason"] = "dashboard_buffer_and_problem_trace_empty_or_unavailable"
    elif not serialized_entries:
        diagnostics["empty_reason"] = "logs_filtered_or_out_of_range"

    if skipped_query_echoes:
        warnings.append(
            f"excluded {skipped_query_echoes} likely admin_backend_logs query-echo entr"
            f"{'y' if skipped_query_echoes == 1 else 'ies'}; set exclude_query_echoes=false to inspect them."
        )
    if problem_trace_diagnostics.get("errors"):
        warnings.append(
            "one or more engine_problem_trace files could not be read; "
            + (
                "inspect data.diagnostics.problem_trace.errors"
                if detail == "full"
                else "rerun with detail=full for file diagnostics"
            )
        )
    malformed_lines = int(problem_trace_diagnostics.get("malformed_lines", 0))
    if malformed_lines:
        warnings.append(f"problem-trace source has {malformed_lines} malformed/non-object lines; no-match does not prove absence of errors.")
    problem_trace_coverage = problem_trace_diagnostics.get("coverage") or {}
    if problem_trace_coverage.get("budget_exhausted"):
        warnings.append(
            "problem-trace coverage scan budget was exhausted; a no-match result is incomplete. "
            + (
                "Inspect data.diagnostics.problem_trace.coverage and skipped_files."
                if detail == "full"
                else "Rerun with detail=full for coverage diagnostics."
            )
        )

    full_filters = {
        "logger_prefix": logger_prefix or None,
        "contains": contains or None,
        "request_id": request_id or None,
        "response_id": response_id or None,
        "execution_id": execution_id or None,
        "session_id": session_id or None,
        "ai_instance_id": ai_instance_id or None,
        "user_id": user_id or None,
        "turn_id": turn_id or None,
        "provider": provider or None,
        "model": model or None,
        "openai_response_id": openai_response_id or None,
        "response_status": response_status or None,
        "since_seconds": since_seconds if since_seconds > 0 else None,
        "before_id": before_id_value,
        "exclude_query_echoes": exclude_query_echoes,
        "max_message_chars": max_message_chars,
    }
    data: dict[str, Any] = {
        "action": "backend_logs",
        "detail": detail,
        "count": len(serialized_entries),
        "entries": serialized_entries,
        "truncated": bool(has_more or combined_has_more),
        "next_cursor": next_cursor,
    }
    if detail == "full":
        data.update(
            {
                "level": "ALL" if level_set is None else ",".join(sorted(level_set)),
                "source": source,
                "limit": limit,
                "filters": full_filters,
                "diagnostics": diagnostics,
            }
        )
    else:
        if level_set is not None:
            data["level"] = ",".join(sorted(level_set))
        if source != "dashboard":
            data["source"] = source
        if limit != 100:
            data["limit"] = limit
        compact_filters = {
            "logger_prefix": logger_prefix or None,
            "contains": contains or None,
            "request_id": request_id or None,
            "response_id": response_id or None,
            "execution_id": execution_id or None,
            "session_id": session_id or None,
            "ai_instance_id": ai_instance_id or None,
            "user_id": user_id or None,
            "turn_id": turn_id or None,
            "provider": provider or None,
            "model": model or None,
            "openai_response_id": openai_response_id if openai_response_id and openai_response_id != response_id else None,
            "response_status": response_status or None,
            "since_seconds": since_seconds if since_seconds > 0 else None,
            "before_id": before_id_value,
            "exclude_query_echoes": False if not exclude_query_echoes else None,
            "max_message_chars": max_message_chars if max_message_chars != _DEFAULT_ADMIN_TEXT_FIELD_CHARS else None,
        }
        compact_filters = prune_null_values(compact_filters)
        if compact_filters:
            data["filters"] = compact_filters
        empty_reason = diagnostics.get("empty_reason")
        if empty_reason:
            data["empty_reason"] = empty_reason

    return _build_envelope(
        started_at=started_at,
        success=True,
        trace_id=trace_id,
        warnings=warnings,
        data=data,
    )

async def _is_admin_context(context: dict[str, Any] | None) -> tuple[bool, str | None, str | None]:
    if not isinstance(context, dict):
        return False, ADMIN_CONTEXT_MISSING, "context is not available"

    current_user = context.get("current_user") or context.get("user")
    if current_user is not None and hasattr(current_user, "is_admin"):
        if bool(getattr(current_user, "is_admin", False)):
            return True, None, None
        return False, ADMIN_PERMISSION_DENIED, "admin permission required"

    db = context.get("db")
    user_id = context.get("user_id")
    if db is None or user_id is None:
        return False, ADMIN_CONTEXT_MISSING, "db or user_id is missing"

    try:
        normalized_user_id = UUID(str(user_id))
    except Exception:
        return False, ADMIN_CONTEXT_MISSING, "invalid user_id format"

    try:
        result = await db.execute(select(User.is_admin).where(User.user_id == normalized_user_id))
        is_admin = result.scalar_one_or_none()
    except Exception as exc:
        return False, ADMIN_RUNTIME_FAILED, f"admin lookup failed: {exc}"

    if is_admin is None:
        return False, ADMIN_CONTEXT_MISSING, "user not found"
    if bool(is_admin):
        return True, None, None
    return False, ADMIN_PERMISSION_DENIED, "admin permission required"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _project_root() -> Path:
    return _repo_root().parent


def _resolve_active_profile_name_for_restart() -> str:
    try:
        from kait_os_main.core.permissions.capability_profile import (
            PROFILE_SERVER,
            get_active_capability_profile,
            normalize_profile_name,
        )

        return normalize_profile_name(get_active_capability_profile().name, default=PROFILE_SERVER)
    except Exception:
        raw_profile = ""
        for env_key in _PROFILE_ENV_KEYS:
            candidate = str(os.getenv(env_key) or "").strip()
            if candidate:
                raw_profile = candidate
                break

        normalized = raw_profile.lower() if raw_profile else _DEFAULT_SERVER_PROFILE
        if normalized == "cloud":
            return _DEFAULT_SERVER_PROFILE
        if normalized in {_DEFAULT_SERVER_PROFILE, _DEFAULT_CLIENT_PROFILE, "cloud_strict"}:
            return normalized
        return _DEFAULT_SERVER_PROFILE


def _stringify_process_command(command: list[str]) -> str:
    if not command:
        return ""
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return shlex.join(command)


def _redact_restart_command(command: Any) -> str:
    text = redact_sensitive_text(str(command or "").strip())
    return re.sub(
        r"(?i)((?:--|/)(?:token|api[-_]?key|access[-_]?token|refresh[-_]?token|secret|password|passwd)(?:=|\s+))([^\s\"']+)",
        r"\1***REDACTED***",
        text,
    )


def _restart_command_digest(command: Any) -> str:
    raw = str(command or "").encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()


def _normalize_idempotency_key(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text[:160]


def _build_profile_restart_command(*, profile_name: str) -> list[str]:
    default_host = "127.0.0.1" if profile_name == _DEFAULT_CLIENT_PROFILE else "0.0.0.0"
    default_port = "17801" if profile_name == _DEFAULT_CLIENT_PROFILE else "8000"
    host = str(os.getenv("HOST") or default_host).strip() or default_host
    port = str(os.getenv("PORT") or default_port).strip() or default_port
    log_level = str(os.getenv("LOG_LEVEL") or "info").strip() or "info"

    command = [
        sys.executable,
        "-m",
        "kait_os_main.run",
        "--profile",
        profile_name,
        "--host",
        host,
        "--port",
        port,
        "--log-level",
        log_level,
    ]
    if profile_name == _DEFAULT_CLIENT_PROFILE:
        command.append("--restart")
    if coerce_bool_value(os.getenv("RELOAD"), default=False):
        command.append("--reload")
    return command


def _build_frozen_client_local_restart_command() -> list[str]:
    host = str(os.getenv("HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = str(os.getenv("PORT") or "17801").strip() or "17801"
    log_level = str(os.getenv("LOG_LEVEL") or "info").strip() or "info"
    return [
        sys.executable,
        "--host",
        host,
        "--port",
        port,
        "--log-level",
        log_level,
        "--restart",
    ]


def _auto_server_restart_owner_mismatch_reason() -> str | None:
    """Reject generated server restarts from a non-backend runtime process.

    In ARQ deployments the admin tool may execute inside a graph/memory worker.
    Treating that worker's PID as the server PID kills the wrong process and can
    spawn a second API listener beside the launcher-owned backend. Explicit
    operator restart commands remain a separate supervisor-owned escape hatch.
    """

    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()
    if process_name == "backend":
        return None
    current_owner = process_name or "<unset>"
    return (
        "Auto-generated server restart is only available from the backend owner process; "
        f"current KAIT_PROCESS_NAME={current_owner!r}. Configure "
        "KAIT_ADMIN_PROCESS_RESTART_COMMAND for a supervisor-owned restart path."
    )


def _resolve_process_restart_command_spec() -> dict[str, Any]:
    configured = str(os.getenv("KAIT_ADMIN_PROCESS_RESTART_COMMAND") or "").strip()
    if configured:
        configured_mode = str(os.getenv("KAIT_ADMIN_PROCESS_RESTART_COMMAND_MODE") or "").strip().lower()
        supervisor_deferred = configured_mode == _SUPERVISOR_RESTART_COMMAND_MODE
        return {
            "available": True,
            "source": _SUPERVISOR_RESTART_COMMAND_SOURCE if supervisor_deferred else "env",
            "command": configured,
            "restart_command": configured,
            "shell": True,
            "cwd": str(_repo_root()),
            "reason": None,
            "profile": _resolve_active_profile_name_for_restart(),
            "requires_terminate_current": supervisor_deferred,
        }

    profile_name = _resolve_active_profile_name_for_restart()
    if profile_name in {_DEFAULT_CLIENT_PROFILE, _DEFAULT_SERVER_PROFILE}:
        if getattr(sys, "frozen", False):
            if profile_name != _DEFAULT_CLIENT_PROFILE:
                return {
                    "available": False,
                    "source": "unconfigured",
                    "command": None,
                    "restart_command": None,
                    "shell": True,
                    "cwd": str(_repo_root()),
                    "reason": (
                        "KAIT_ADMIN_PROCESS_RESTART_COMMAND is not configured. "
                        f"Frozen runtime requires explicit restart command for profile={profile_name}."
                    ),
                    "profile": profile_name,
                    "requires_terminate_current": True,
                }
            command = _build_frozen_client_local_restart_command()
            source = "auto_client_local"
        else:
            if profile_name == _DEFAULT_SERVER_PROFILE:
                owner_mismatch_reason = _auto_server_restart_owner_mismatch_reason()
                if owner_mismatch_reason is not None:
                    return {
                        "available": False,
                        "source": "unconfigured",
                        "command": None,
                        "restart_command": None,
                        "shell": False,
                        "cwd": str(_project_root()),
                        "reason": owner_mismatch_reason,
                        "profile": profile_name,
                        "requires_terminate_current": True,
                    }
            command = _build_profile_restart_command(profile_name=profile_name)
            source = f"auto_{profile_name}"
        return {
            "available": True,
            "source": source,
            "command": command,
            "restart_command": _stringify_process_command(command),
            "shell": False,
            "cwd": str(_project_root()),
            "reason": None,
            "profile": profile_name,
            "requires_terminate_current": profile_name == _DEFAULT_SERVER_PROFILE,
        }

    return {
        "available": False,
        "source": "unconfigured",
        "command": None,
        "restart_command": None,
        "shell": True,
        "cwd": str(_repo_root()),
        "reason": (
            "KAIT_ADMIN_PROCESS_RESTART_COMMAND is not configured. "
            f"Set restart command for profile={profile_name} before using process_restart."
        ),
        "profile": profile_name,
        "requires_terminate_current": True,
    }


def _supervisor_restart_receipt_dir() -> Path:
    configured = str(os.getenv("KAIT_ADMIN_RESTART_RECEIPT_DIR") or "").strip()
    path = Path(configured) if configured else _project_root() / ".kait-runtime" / "admin-restart" / "receipts"
    return path


def _load_supervisor_restart_receipt(operation_id: Any) -> dict[str, Any] | None:
    normalized_operation_id = str(operation_id or "").strip()
    if not normalized_operation_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,160}", normalized_operation_id):
        return None
    path = _supervisor_restart_receipt_dir() / f"{normalized_operation_id}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("operation_id") or "") != normalized_operation_id:
        return None
    return payload


def _restart_dispatch_lock_path() -> Path:
    from kait_os_main.services.execution.restart_admission import restart_dispatch_lock_path

    path = restart_dispatch_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _load_restart_dispatch_lock() -> dict[str, Any] | None:
    path = _restart_dispatch_lock_path()
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _restart_dispatch_lock_ttl_seconds() -> int:
    return _coerce_int(
        os.getenv("KAIT_ADMIN_RESTART_DISPATCH_LOCK_TTL_SECONDS"),
        default=_RESTART_DISPATCH_LOCK_TTL_SECONDS,
        minimum=30,
        maximum=3600,
    )


def _auto_server_port_release_timeout_seconds() -> float:
    return _coerce_float(
        os.getenv("KAIT_ADMIN_AUTO_SERVER_PORT_RELEASE_TIMEOUT_SECONDS"),
        default=_AUTO_SERVER_PORT_RELEASE_TIMEOUT_SECONDS,
        minimum=1.0,
        maximum=120.0,
    )


def _auto_server_soft_kill_wait_seconds() -> float:
    return _coerce_float(
        os.getenv("KAIT_ADMIN_AUTO_SERVER_SOFT_KILL_WAIT_SECONDS"),
        default=_AUTO_SERVER_SOFT_KILL_WAIT_SECONDS,
        minimum=0.5,
        maximum=30.0,
    )


def _auto_server_force_kill_wait_seconds() -> float:
    return _coerce_float(
        os.getenv("KAIT_ADMIN_AUTO_SERVER_FORCE_KILL_WAIT_SECONDS"),
        default=_AUTO_SERVER_FORCE_KILL_WAIT_SECONDS,
        minimum=0.5,
        maximum=30.0,
    )


def _auto_server_spawn_retry_count() -> int:
    return _coerce_int(
        os.getenv("KAIT_ADMIN_AUTO_SERVER_SPAWN_RETRY_COUNT"),
        default=_AUTO_SERVER_SPAWN_RETRY_COUNT,
        minimum=0,
        maximum=10,
    )


def _auto_server_spawn_retry_delay_seconds() -> float:
    return _coerce_float(
        os.getenv("KAIT_ADMIN_AUTO_SERVER_SPAWN_RETRY_DELAY_SECONDS"),
        default=_AUTO_SERVER_SPAWN_RETRY_DELAY_SECONDS,
        minimum=0.1,
        maximum=10.0,
    )


def _coerce_epoch_seconds(raw_value: Any) -> float | None:
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return parsed


def _is_restart_dispatch_lock_stale(payload: dict[str, Any]) -> bool:
    now_epoch = time.time()
    source = str(payload.get("source") or "").strip().lower()
    status = str(payload.get("status") or "").strip().lower()

    # ``verification_required`` is not a transient process-owned dispatch
    # lease.  It is the exact diagnostic capability required by
    # _recover_managed_restart_pre_dispatch to prove and terminalize a durable
    # active DB fence.  Expiring it by age or requester PID makes the DB fence
    # impossible to recover through the public proof-constrained path.
    if source == _SUPERVISOR_RESTART_COMMAND_SOURCE and status == "verification_required":
        token = str(payload.get("token") or "").strip()
        operation_id = str(payload.get("operation_id") or "").strip()
        try:
            UUID(token)
            UUID(operation_id)
        except (TypeError, ValueError):
            return True
        return False

    created_epoch = _coerce_epoch_seconds(payload.get("created_at_epoch"))
    if created_epoch is None:
        created_text = str(payload.get("created_at") or "").strip()
        if created_text:
            try:
                created_dt = datetime.fromisoformat(created_text.replace("Z", "+00:00"))
                created_epoch = created_dt.timestamp()
            except Exception:
                created_epoch = None

    if created_epoch is None:
        return True

    if (now_epoch - created_epoch) >= _restart_dispatch_lock_ttl_seconds():
        return True

    # A supervisor-deferred restart intentionally outlives the graph worker that
    # requested it. Keep the lock authoritative until the external supervisor
    # releases it after readiness verification (or the bounded TTL expires).
    if source == _SUPERVISOR_RESTART_COMMAND_SOURCE and status in {
        "",
        "dispatching",
        "dispatched",
        "awaiting_post_restart",
    }:
        return False

    owner_pid = _coerce_int(payload.get("owner_pid"), default=0, minimum=0, maximum=2_147_483_647)
    if owner_pid > 0 and not _is_pid_alive(owner_pid):
        return True
    return False


def _release_restart_dispatch_lock(*, expected_token: str | None = None) -> bool:
    path = _restart_dispatch_lock_path()
    if not path.exists():
        return False

    if expected_token:
        payload = _load_restart_dispatch_lock()
        token = str((payload or {}).get("token") or "")
        if not isinstance(payload, dict) or token != str(expected_token):
            return False

    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except Exception:
        return False
    return True


def _acquire_restart_dispatch_lock(*, context: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    path = _restart_dispatch_lock_path()
    existing = _load_restart_dispatch_lock()
    if path.exists() and existing is None:
        return False, {
            "reason": "restart_lock_state_corrupt",
            "lock": {},
        }
    if existing is not None and not _is_restart_dispatch_lock_stale(existing):
        return False, {
            "reason": "restart_already_in_progress",
            "lock": existing,
        }

    if existing is not None and _is_restart_dispatch_lock_stale(existing):
        _release_restart_dispatch_lock()

    token = str(uuid4())
    payload = {
        "token": token,
        "owner_pid": int(os.getpid()),
        "created_at": _now_utc().isoformat(),
        "created_at_epoch": time.time(),
        "profile": str(context.get("profile") or ""),
        "source": str(context.get("source") or ""),
        "operation_id": str(context.get("operation_id") or ""),
    }

    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        locked_payload = _load_restart_dispatch_lock() or {}
        return False, {
            "reason": "restart_already_in_progress",
            "lock": locked_payload,
        }
    except Exception as exc:
        return False, {
            "reason": f"restart_lock_create_failed:{exc}",
            "lock": {},
        }

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    except Exception as exc:
        try:
            path.unlink()
        except OSError as cleanup_exc:
            logger.warning(
                "Failed to remove incomplete restart dispatch lock %s: %s",
                path,
                type(cleanup_exc).__name__,
            )
        return False, {
            "reason": f"restart_lock_write_failed:{exc}",
            "lock": {},
        }

    return True, {
        "reason": None,
        "lock": payload,
    }


def _update_restart_dispatch_lock(*, token: str, patch: dict[str, Any]) -> None:
    if not token:
        return
    payload = _load_restart_dispatch_lock()
    if not isinstance(payload, dict):
        return
    if str(payload.get("token") or "") != str(token):
        return
    payload.update(patch or {})
    payload["updated_at"] = _now_utc().isoformat()
    path = _restart_dispatch_lock_path()
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        return


def _load_restart_state() -> dict[str, Any]:
    return _load_shared_restart_state()


def _save_restart_state(state: dict[str, Any]) -> None:
    _save_shared_restart_state(state)


def _create_restart_operation(
    *,
    payload: dict[str, Any],
    operation_id: Any | None = None,
) -> dict[str, Any]:
    """Write the compatibility filesystem projection using the DB-owned identity."""

    state = _load_restart_state()
    normalized_operation_id = str(operation_id or "").strip()
    if not normalized_operation_id:
        normalized_operation_id = str(uuid4())
    operation = {
        "operation_id": normalized_operation_id,
        "created_at": _now_utc().isoformat(),
        "updated_at": _now_utc().isoformat(),
        **payload,
    }
    operations = state.setdefault("operations", [])
    if not isinstance(operations, list):
        operations = []
        state["operations"] = operations
    for index, existing in enumerate(operations):
        if not isinstance(existing, dict):
            continue
        if str(existing.get("operation_id") or "") != normalized_operation_id:
            continue
        operation["created_at"] = existing.get("created_at") or operation["created_at"]
        operations[index] = operation
        _save_restart_state(state)
        return dict(operation)
    operations.append(operation)
    _save_restart_state(state)
    return dict(operation)


def _update_restart_operation(operation_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    if not operation_id:
        return None

    state = _load_restart_state()
    operations = state.get("operations")
    if not isinstance(operations, list):
        return None

    updated: dict[str, Any] | None = None
    for item in reversed(operations):
        if not isinstance(item, dict):
            continue
        if str(item.get("operation_id") or "") != str(operation_id):
            continue
        item.update(patch or {})
        item["updated_at"] = _now_utc().isoformat()
        updated = dict(item)
        break

    if updated is not None:
        _save_restart_state(state)
    return updated


def _get_restart_operation(operation_id: str) -> dict[str, Any] | None:
    if not operation_id:
        return None

    state = _load_restart_state()
    operations = state.get("operations")
    if not isinstance(operations, list):
        return None

    for item in reversed(operations):
        if isinstance(item, dict) and str(item.get("operation_id") or "") == str(operation_id):
            return dict(item)
    return None


def _project_restart_operation(operation: dict[str, Any]) -> dict[str, Any]:
    """Bounded historical diagnostics; only the durable service owns lifecycle truth."""
    projected = {
        "operation_id": operation.get("operation_id"),
        "recorded_status": operation.get("status"),
        "recorded_ready": operation.get("ready"),
        "recorded_updated_at": operation.get("updated_at"),
        "db_authoritative": False,
        "source": "compatibility_filesystem_projection",
    }
    if str(operation.get("restart_command_source") or "") == _SUPERVISOR_RESTART_COMMAND_SOURCE:
        receipt = _load_supervisor_restart_receipt(operation.get("operation_id"))
        if isinstance(receipt, dict):
            receipt_success = bool(receipt.get("success"))
            projected["supervisor_receipt"] = {
                "status": str(receipt.get("status") or ("ready" if receipt_success else "failed")),
                "success": receipt_success,
                "completed_at": receipt.get("completed_at"),
                "launcher_exit_code": receipt.get("launcher_exit_code"),
                "readiness": receipt.get("readiness"),
            }
    return prune_null_values(projected)


def _restart_active_stream_preflight(
    *,
    caller_execution_id: Any = None,
    caller_turn_id: Any = None,
    caller_session_id: Any = None,
) -> dict[str, Any]:
    from kait_os_main.services.conversation.interaction import list_active_conversation_streams

    streams = list_active_conversation_streams()
    normalized_execution_id = _normalize_optional_text(caller_execution_id)
    normalized_turn_id = _normalize_optional_text(caller_turn_id)
    normalized_session_id = _normalize_optional_text(caller_session_id)
    if not streams:
        return {
            "decision": "allow",
            "active_stream_count": 0,
            "active_stream_ids": [],
            "caller_stream_id": None,
            "caller_execution_id": None,
            "blockers": [],
        }

    if not normalized_session_id or not (normalized_execution_id or normalized_turn_id):
        return {
            "decision": "block",
            "active_stream_count": len(streams),
            "active_stream_ids": sorted(str(getattr(stream, "stream_id", "") or "") for stream in streams),
            "caller_stream_id": None,
            "caller_execution_id": None,
            "blockers": [{"code": "restart_preflight_caller_binding_missing"}],
        }

    caller_matches = [
        stream
        for stream in streams
        if _normalize_optional_text(getattr(stream, "session_id", None)) == normalized_session_id
        and (
            normalized_execution_id is None
            or _normalize_optional_text(getattr(stream, "execution_id", None)) == normalized_execution_id
        )
        and (
            normalized_turn_id is None
            or _normalize_optional_text(getattr(stream, "turn_id", None)) == normalized_turn_id
        )
    ]
    if len(caller_matches) != 1:
        blocker_code = (
            "restart_preflight_caller_stream_not_found"
            if not caller_matches
            else "restart_preflight_caller_stream_ambiguous"
        )
        return {
            "decision": "block",
            "active_stream_count": len(streams),
            "active_stream_ids": sorted(str(getattr(stream, "stream_id", "") or "") for stream in streams),
            "caller_stream_id": None,
            "caller_execution_id": None,
            "blockers": [
                {
                    "code": blocker_code,
                    "matching_stream_count": len(caller_matches),
                }
            ],
        }

    caller_stream = caller_matches[0]
    caller_stream_id = str(getattr(caller_stream, "stream_id", "") or "")
    caller_execution_id = _normalize_optional_text(getattr(caller_stream, "execution_id", None))
    remaining_streams = [stream for stream in streams if stream is not caller_stream]
    blockers = []
    for stream in remaining_streams:
        execution_id = _normalize_optional_text(getattr(stream, "execution_id", None))
        if execution_id:
            continue
        blockers.append(
            {
                "code": "restart_preflight_unbound_stream",
                "stream_id": str(getattr(stream, "stream_id", "") or ""),
                "session_id": _normalize_optional_text(getattr(stream, "session_id", None)),
                "turn_id": _normalize_optional_text(getattr(stream, "turn_id", None)),
            }
        )
    return {
        "decision": "block" if blockers else "allow",
        "active_stream_count": len(remaining_streams),
        "active_stream_ids": sorted(str(getattr(stream, "stream_id", "") or "") for stream in remaining_streams),
        "caller_stream_id": caller_stream_id or None,
        "caller_execution_id": caller_execution_id,
        "blockers": blockers,
    }


async def _prepare_managed_restart_continuity(
    *,
    timeout_seconds: float,
    excluded_stream_ids: set[str] | None = None,
    excluded_execution_ids: set[str] | None = None,
) -> dict[str, Any]:
    from kait_os_main.services.execution.shutdown_interrupt import interrupt_active_executions_for_backend_shutdown

    result = await interrupt_active_executions_for_backend_shutdown(
        timeout=max(0.0, float(timeout_seconds)),
        excluded_active_stream_ids=excluded_stream_ids,
        excluded_execution_ids=excluded_execution_ids,
    )
    active_stream_interrupt = result.get("active_stream_interrupt") if isinstance(result, dict) else None
    gate = active_stream_interrupt.get("state_preservation_gate") if isinstance(active_stream_interrupt, dict) else None
    active_count = int((active_stream_interrupt or {}).get("active_count", 0) or 0)
    result_status = str((result or {}).get("status") or "").strip().lower()
    failure_reason = str(
        (result or {}).get("blocked_reason")
        or (result or {}).get("skipped_reason")
        or ""
    ).strip().lower()
    gate_status = str((gate or {}).get("status") or ("ok" if active_count == 0 else "missing_evidence"))
    if result_status != "ok":
        gate_status = failure_reason or result_status or "execution_inventory_unverified"
    safe = (
        result_status == "ok"
        and gate_status == "ok"
        and int((result or {}).get("event_publish_failures", 0) or 0) == 0
    )
    return {
        "safe": safe,
        "gate_status": gate_status,
        "result": result,
    }


def _observe_deferred_restart_operations_on_startup(*, current_pid: int) -> int:
    state = _load_restart_state()
    operations = state.get("operations")
    if not isinstance(operations, list):
        lock_payload = _load_restart_dispatch_lock()
        if isinstance(lock_payload, dict) and _is_restart_dispatch_lock_stale(lock_payload):
            _release_restart_dispatch_lock()
        return 0

    finalized = 0
    now_iso = _now_utc().isoformat()
    for item in operations:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        completion_mode = str(item.get("completion_mode") or "").strip().lower()
        if status not in {"awaiting_post_restart", "dispatched"}:
            continue
        if completion_mode not in {"deferred_after_restart", "deferred"}:
            continue

        item["status"] = "restart_observed"
        item["restart_observed_at"] = now_iso
        item["completion_source"] = "startup_observation"
        item["completion_gate"] = "restart_reconcile_incomplete"
        item["recovered_pid"] = int(current_pid)
        item["updated_at"] = now_iso
        mark_restart_handoff_ready(item, current_pid=current_pid)
        finalized += 1

    if finalized > 0:
        _save_restart_state(state)
        supervisor_restart_pending = any(
            isinstance(item, dict)
            and str(item.get("status") or "").strip().lower() == "restart_observed"
            and str(item.get("restart_command_source") or "").strip().lower()
            == _SUPERVISOR_RESTART_COMMAND_SOURCE
            and not isinstance(_load_supervisor_restart_receipt(item.get("operation_id")), dict)
            for item in operations
        )
        if not supervisor_restart_pending:
            _release_restart_dispatch_lock()
    else:
        lock_payload = _load_restart_dispatch_lock()
        if isinstance(lock_payload, dict) and _is_restart_dispatch_lock_stale(lock_payload):
            _release_restart_dispatch_lock()
    return finalized


async def _recover_pre_dispatch_aborted_restarts_on_startup(
    *, expected_operation_id: str | None = None,
) -> dict[str, Any]:
    """Settle a never-dispatched managed restart that a failed precommit left fenced.

    A restart that dies in precommit leaves its operation in ``verification_required``
    and its dispatch lock in place. ``_is_restart_dispatch_lock_stale`` deliberately
    never ages out that combination, so the fence outlives every TTL and blocks all new
    execution admission. Recovery existed only as a manual ``process_restart`` carrying
    the exact operation id, which is unreachable precisely because the fence blocks the
    turn that would issue it -- one failed restart therefore locked the host until a
    human intervened (2026-12-02). This settles only aborts that the coordinator can
    *prove* were never dispatched; when the proof does not hold the exception is logged
    and the fence stays exactly as it was.
    """

    lock_payload = _load_restart_dispatch_lock()
    if not isinstance(lock_payload, dict):
        return {"attempted": 0, "recovered": 0, "failed": 0, "operations": []}
    operation_id = str(lock_payload.get("operation_id") or "").strip()
    lock_status = str(lock_payload.get("status") or "").strip().lower()
    if (
        not operation_id
        or lock_status != "verification_required"
        or (expected_operation_id is not None and operation_id != expected_operation_id)
    ):
        return {"attempted": 0, "recovered": 0, "failed": 0, "operations": []}

    try:
        recovery = await _recover_managed_restart_pre_dispatch(operation_id)
    except Exception as exc:
        logger.warning(
            "Managed restart pre-dispatch settlement skipped operation=%s error_type=%s error=%s",
            operation_id,
            type(exc).__name__,
            exc,
        )
        return {
            "attempted": 1,
            "recovered": 0,
            "failed": 1,
            "operations": [
                {
                    "operation_id": operation_id,
                    "outcome": "proof_rejected",
                    "error_type": type(exc).__name__,
                    "error": str(exc) or type(exc).__name__,
                }
            ],
        }

    logger.warning(
        "Managed restart pre-dispatch abort settled operation=%s lock_released=%s lock_absent=%s",
        operation_id,
        bool(recovery.get("lock_released")),
        bool(recovery.get("lock_absent")),
    )
    return {
        "attempted": 1,
        "recovered": 1,
        "failed": 0,
        "operations": [
            {
                "operation_id": operation_id,
                "outcome": "pre_dispatch_abort_settled",
                "lock_released": bool(recovery.get("lock_released")),
                "lock_absent": bool(recovery.get("lock_absent")),
                "idempotent_replay": bool(recovery.get("idempotent_replay")),
            }
        ],
    }


def _schedule_process_exit(delay_ms: int) -> None:
    def _exit_later() -> None:
        time.sleep(max(0.1, delay_ms / 1000))
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except OSError as signal_exc:
            logger.warning(
                "Graceful restart signal failed; forcing process exit: %s",
                type(signal_exc).__name__,
            )

        # Fallback fail-safe: if graceful shutdown signal does not terminate in time.
        time.sleep(1.5)
        os._exit(0)

    thread = threading.Thread(target=_exit_later, daemon=True, name="admin-process-restart")
    thread.start()


def _resolve_restart_healthcheck_url(raw_url: Any) -> str:
    value = str(raw_url or "").strip()
    if value:
        return value

    host = str(os.getenv("HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = str(os.getenv("PORT") or "17801").strip() or "17801"
    return f"http://{host}:{port}{HEALTH_PATH}"


async def _wait_for_process_restart_health(
    *,
    healthcheck_url: str,
    timeout_seconds: int,
    interval_seconds: float,
) -> dict[str, Any]:
    import httpx

    deadline = time.perf_counter() + max(1, int(timeout_seconds))
    poll_interval = max(0.2, float(interval_seconds))
    attempts = 0
    last_error: str | None = None

    timeout = httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        while True:
            attempts += 1
            try:
                response = await client.get(healthcheck_url)
                status_code = int(response.status_code)
                content_type = str(response.headers.get("content-type") or "")
                payload: dict[str, Any] | None = None

                if "application/json" in content_type.lower():
                    try:
                        parsed = response.json()
                        if isinstance(parsed, dict):
                            payload = parsed
                    except Exception:
                        payload = None

                if 200 <= status_code < 300:
                    health_status = str((payload or {}).get("status") or "").strip().lower()
                    if health_status in {"", "healthy", "degraded"}:
                        return {
                            "ok": True,
                            "attempts": attempts,
                            "status_code": status_code,
                            "health_status": health_status or None,
                            "url": healthcheck_url,
                        }
                    last_error = f"unexpected_health_status:{health_status}"
                else:
                    last_error = f"http_{status_code}"
            except Exception as exc:
                last_error = str(exc) or exc.__class__.__name__

            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            await asyncio.sleep(min(poll_interval, max(0.05, remaining)))

    return {
        "ok": False,
        "attempts": attempts,
        "url": healthcheck_url,
        "error": last_error or "healthcheck_timeout",
    }




class _ManagedRestartOpsIntegrationError(RuntimeError):
    def __init__(self, code: str, detail: dict[str, Any] | None = None):
        self.code = str(code)
        self.detail = dict(detail or {})
        super().__init__(self.code)


async def _invoke_managed_restart_capability(callable_obj: Any, **kwargs: Any) -> Any:
    if not callable(callable_obj):
        raise _ManagedRestartOpsIntegrationError("managed_restart_capability_missing")
    signature = inspect.signature(callable_obj)
    accepts_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    compatible = kwargs if accepts_kwargs else {
        key: value for key, value in kwargs.items() if key in signature.parameters
    }
    result = callable_obj(**compatible)
    return await result if inspect.isawaitable(result) else result


def _managed_restart_capability(owner: Any, *names: str) -> Any:
    for name in names:
        candidate = getattr(owner, name, None)
        if callable(candidate):
            return candidate
    return None


def _managed_restart_snapshot(value: Any) -> Any:
    return getattr(value, "operation", value)


def _managed_restart_replay_observed(value: Any) -> bool:
    """Project replay only from an explicit authoritative result field."""

    for candidate in (value, getattr(value, "operation", None)):
        if candidate is None:
            continue
        if isinstance(candidate, dict):
            if candidate.get("idempotency_replayed") is True or candidate.get("replayed") is True:
                return True
            continue
        if getattr(candidate, "idempotency_replayed", None) is True:
            return True
        if getattr(candidate, "replayed", None) is True:
            return True
    return False


def _managed_restart_error_detail(exc: BaseException) -> dict[str, Any]:
    detail = getattr(exc, "detail", None)
    projected = dict(detail) if isinstance(detail, dict) else {}
    projected["code"] = str(getattr(exc, "code", None) or exc.__class__.__name__)
    return prune_null_values(projected)


_MANAGED_RESTART_SUPERVISOR_OUTCOME_SCHEMA = "kait.managed_restart.supervisor_outcome.v2"
_MANAGED_RESTART_SUPERVISOR_REQUEST_SCHEMA = "kait.managed_restart.supervisor_request.v2"
_MANAGED_RESTART_SUPERVISOR_REJECTION_REASON = "exact_process_ownership_unproven"
_MANAGED_RESTART_SUPERVISOR_OUTCOMES = {
    "accepted",
    "definitive_pre_acceptance_rejection",
    "acceptance_unknown",
}


def _managed_restart_supervisor_outcome_path(operation_id: str) -> Path:
    outcome_dir = _repo_root() / ".kait-runtime" / "admin-restart" / "outcomes"
    outcome_dir.mkdir(parents=True, exist_ok=True)
    return outcome_dir / f"{operation_id}.{uuid4()}.json"


def _managed_restart_exact_positive_pid(value: Any) -> int | None:
    if type(value) is not int:
        return None
    return value if 0 < value <= 2_147_483_647 else None


def _managed_restart_timestamp_is_parseable(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def _read_managed_restart_supervisor_outcome(
    path: Path,
    *,
    expected_operation_id: str,
) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_supervisor_outcome_unreadable",
            {"exception_type": exc.__class__.__name__},
        ) from exc
    if not isinstance(payload, dict):
        raise _ManagedRestartOpsIntegrationError("managed_restart_supervisor_outcome_invalid")
    classification = str(payload.get("classification") or "")
    if (
        payload.get("schema_version") != _MANAGED_RESTART_SUPERVISOR_OUTCOME_SCHEMA
        or classification not in _MANAGED_RESTART_SUPERVISOR_OUTCOMES
        or str(payload.get("operation_id") or "") != expected_operation_id
    ):
        raise _ManagedRestartOpsIntegrationError("managed_restart_supervisor_outcome_identity_mismatch")
    claim_id = str(payload.get("supervisor_claim_id") or "")
    if claim_id:
        try:
            if UUID(claim_id).int == 0:
                raise ValueError("empty UUID")
        except (TypeError, ValueError, AttributeError) as exc:
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_supervisor_outcome_claim_invalid"
            ) from exc
    evidence = payload.get("evidence")
    if not isinstance(evidence, dict):
        raise _ManagedRestartOpsIntegrationError("managed_restart_supervisor_outcome_evidence_invalid")
    if classification == "acceptance_unknown":
        return payload

    raw_request = evidence.get("raw_request")
    raw_identity = raw_request.get("identity") if isinstance(raw_request, dict) else None
    if (
        not isinstance(raw_request, dict)
        or raw_request.get("schema_version") != _MANAGED_RESTART_SUPERVISOR_REQUEST_SCHEMA
        or not isinstance(raw_identity, dict)
    ):
        raise _ManagedRestartOpsIntegrationError("managed_restart_supervisor_raw_request_invalid")

    raw_operation_id = str(raw_identity.get("operation_id") or "")
    raw_claim_id = str(raw_request.get("supervisor_claim_id") or "")
    raw_status = str(raw_request.get("status") or "")
    raw_supervisor_pid = _managed_restart_exact_positive_pid(
        raw_request.get("supervisor_pid")
    )
    supervisor_pid = _managed_restart_exact_positive_pid(evidence.get("supervisor_pid"))
    request_summary_matches_raw = (
        str(evidence.get("request_operation_id") or "") == raw_operation_id
        and str(evidence.get("request_supervisor_claim_id") or "") == raw_claim_id
        and str(evidence.get("request_status") or "") == raw_status
        and supervisor_pid == raw_supervisor_pid
    )

    if classification == "accepted":
        acceptance = evidence.get("acceptance")
        raw_acceptance = raw_request.get("supervisor_acceptance")
        raw_accepted_at = str(raw_request.get("supervisor_accepted_at") or "")
        if (
            not claim_id
            or raw_operation_id != expected_operation_id
            or raw_claim_id != claim_id
            or raw_supervisor_pid is None
            or raw_status
            not in {"dispatched", "waiting_for_requester_exit", "launching", "completed"}
            or not _managed_restart_timestamp_is_parseable(raw_accepted_at)
            or not isinstance(raw_acceptance, dict)
            or str(raw_acceptance.get("operation_id") or "") != expected_operation_id
            or str(raw_acceptance.get("supervisor_claim_id") or "") != claim_id
            or _managed_restart_exact_positive_pid(raw_acceptance.get("supervisor_pid"))
            != raw_supervisor_pid
            or raw_acceptance.get("owner_verified") is not True
            or raw_acceptance.get("child_authored") is not True
            or not request_summary_matches_raw
            or evidence.get("child_authored") is not raw_acceptance.get("child_authored")
            or evidence.get("owner_verified") is not raw_acceptance.get("owner_verified")
            or str(evidence.get("supervisor_accepted_at") or "") != raw_accepted_at
            or not isinstance(acceptance, dict)
            or str(acceptance.get("operation_id") or "")
            != str(raw_acceptance.get("operation_id") or "")
            or str(acceptance.get("supervisor_claim_id") or "")
            != str(raw_acceptance.get("supervisor_claim_id") or "")
            or _managed_restart_exact_positive_pid(acceptance.get("supervisor_pid"))
            != raw_supervisor_pid
            or acceptance.get("owner_verified") is not raw_acceptance.get("owner_verified")
            or acceptance.get("child_authored") is not raw_acceptance.get("child_authored")
        ):
            raise _ManagedRestartOpsIntegrationError("managed_restart_supervisor_acceptance_unproven")
    elif classification == "definitive_pre_acceptance_rejection":
        rejection = evidence.get("rejection")
        raw_rejection = raw_request.get("supervisor_rejection")
        raw_reason = (
            str(raw_rejection.get("reason") or "")
            if isinstance(raw_rejection, dict)
            else ""
        )
        if (
            not claim_id
            or raw_operation_id != expected_operation_id
            or raw_claim_id != claim_id
            or raw_supervisor_pid is None
            or raw_status != "dispatch_failed"
            or not isinstance(raw_rejection, dict)
            or str(raw_rejection.get("operation_id") or "") != expected_operation_id
            or str(raw_rejection.get("supervisor_claim_id") or "") != claim_id
            or _managed_restart_exact_positive_pid(raw_rejection.get("supervisor_pid"))
            != raw_supervisor_pid
            or raw_rejection.get("child_authored") is not True
            or raw_rejection.get("pre_acceptance") is not True
            or raw_reason != _MANAGED_RESTART_SUPERVISOR_REJECTION_REASON
            or not request_summary_matches_raw
            or evidence.get("child_authored") is not raw_rejection.get("child_authored")
            or evidence.get("pre_acceptance") is not raw_rejection.get("pre_acceptance")
            or str(evidence.get("reason") or "") != raw_reason
            or not isinstance(rejection, dict)
            or str(rejection.get("operation_id") or "")
            != str(raw_rejection.get("operation_id") or "")
            or str(rejection.get("supervisor_claim_id") or "")
            != str(raw_rejection.get("supervisor_claim_id") or "")
            or _managed_restart_exact_positive_pid(rejection.get("supervisor_pid"))
            != raw_supervisor_pid
            or rejection.get("child_authored") is not raw_rejection.get("child_authored")
            or rejection.get("pre_acceptance") is not raw_rejection.get("pre_acceptance")
            or str(rejection.get("reason") or "") != raw_reason
        ):
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_supervisor_pre_acceptance_rejection_unproven"
            )
    return payload


def _project_managed_restart_operation(operation: Any) -> dict[str, Any]:
    fields = (
        "operation_id",
        "request_id",
        "idempotency_key",
        "request_fingerprint",
        "admission_generation",
        "status",
        "active_slot",
        "caller_execution_id",
        "manifest_payload",
        "manifest_digest",
        "request_digest",
        "dispatch_id",
        "dispatch_binding",
        "dispatch_binding_digest",
        "status_detail",
        "successor_evidence",
        "successor_evidence_digest",
        "completed_at",
        "created_at",
        "updated_at",
    )
    projected: dict[str, Any] = {}
    for field in fields:
        value = operation.get(field) if isinstance(operation, dict) else getattr(operation, field, None)
        if value is None:
            continue
        if isinstance(value, (UUID, datetime)):
            projected[field] = str(value)
        else:
            projected[field] = value
    projected.pop("restart_dispatch_lock_token", None)
    return prune_null_values(projected)


async def _coordinate_managed_restart_pre_dispatch(
    *,
    request_id: UUID,
    idempotency_key: str,
    request_payload: dict[str, Any],
    caller_execution_id: UUID,
) -> tuple[Any, Any, Any]:
    """Narrow integration seam: the coordinator creates/replays the DB fence first."""

    from kait_os_main.services.execution.managed_restart_coordinator import (
        ManagedRestartCoordinator,
        coordinate_managed_restart_pre_dispatch,
    )
    from kait_os_main.services.execution.managed_restart_operation_service import (
        ManagedRestartOperationService,
    )

    operation_service = ManagedRestartOperationService()
    coordinator = ManagedRestartCoordinator(operation_service=operation_service)
    result = await coordinate_managed_restart_pre_dispatch(
        coordinator=coordinator,
        request_id=request_id,
        idempotency_key=idempotency_key,
        request_payload=request_payload,
        caller_execution_id=caller_execution_id,
    )
    return result, operation_service, coordinator


async def _wait_for_managed_restart_precommit_verified(
    *,
    coordinator: Any,
    operation_service: Any,
    operation: Any,
    timeout_seconds: float,
) -> Any:
    """Invoke the concurrently landing exact ACK/checkpoint/capsule/census owner."""

    candidates = (
        "verify_precommit",
        "wait_for_precommit_verified",
        "await_precommit_verified",
        "verify_precommit_and_advance",
        "advance_to_precommit_verified",
        "complete_precommit_from_exact_evidence",
    )
    capability = _managed_restart_capability(coordinator, *candidates)
    if capability is None:
        capability = _managed_restart_capability(operation_service, *candidates)
    if capability is None:
        try:
            from kait_os_main.services.execution import managed_restart_coordinator as module
        except Exception:
            module = None
        capability = _managed_restart_capability(module, *candidates) if module is not None else None
    if capability is None:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_precommit_capability_missing",
            {"operation_id": str(getattr(operation, "operation_id", "") or "")},
        )
    operation_id = str(getattr(operation, "operation_id", "") or "")
    timeout = max(0.1, float(timeout_seconds))
    deadline = asyncio.get_running_loop().time() + timeout
    last_error: BaseException | None = None
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            detail = {"operation_id": operation_id}
            if last_error is not None:
                detail["last_observation"] = _managed_restart_error_detail(last_error)
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_precommit_timeout",
                detail,
            ) from last_error
        try:
            result = await asyncio.wait_for(
                _invoke_managed_restart_capability(
                    capability,
                    operation_id=getattr(operation, "operation_id", None),
                    admission_generation=getattr(operation, "admission_generation", None),
                    request_fingerprint=getattr(operation, "request_fingerprint", None),
                    timeout_seconds=remaining,
                    operation_service=operation_service,
                ),
                timeout=remaining,
            )
            snapshot = _managed_restart_snapshot(result)
            if str(getattr(snapshot, "operation_id", "") or "") != operation_id:
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_precommit_operation_mismatch"
                )
            if str(getattr(snapshot, "status", "") or "").strip().lower() == "precommit_verified":
                return snapshot
            last_error = _ManagedRestartOpsIntegrationError(
                "managed_restart_precommit_unverified",
                {
                    "operation_id": operation_id,
                    "observed_status": str(getattr(snapshot, "status", "") or ""),
                },
            )
        except TimeoutError as exc:
            last_error = exc
        except _ManagedRestartOpsIntegrationError as exc:
            if exc.code == "managed_restart_precommit_operation_mismatch":
                raise
            last_error = exc
        except Exception as exc:
            last_error = exc
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            continue
        await asyncio.sleep(min(0.1, remaining))


async def _transition_managed_restart_operation(
    operation_service: Any,
    operation: Any,
    *,
    target_status: str,
    status_detail: dict[str, Any] | None = None,
    **fields: Any,
) -> Any:
    transition = _managed_restart_capability(operation_service, "transition")
    if transition is None:
        raise _ManagedRestartOpsIntegrationError("managed_restart_transition_capability_missing")
    result = await _invoke_managed_restart_capability(
        transition,
        operation_id=getattr(operation, "operation_id", None),
        admission_generation=getattr(operation, "admission_generation", None),
        request_fingerprint=getattr(operation, "request_fingerprint", None),
        expected_status=str(getattr(operation, "status", "") or ""),
        target_status=target_status,
        status_detail=status_detail,
        **fields,
    )
    return _managed_restart_snapshot(result)


async def _mark_managed_restart_verification_required(
    operation_service: Any,
    operation: Any,
    *,
    reason: str,
    detail: dict[str, Any] | None = None,
) -> Any:
    if str(getattr(operation, "status", "") or "") == "verification_required":
        return operation
    return await _transition_managed_restart_operation(
        operation_service,
        operation,
        target_status="verification_required",
        status_detail={"reason": reason, **dict(detail or {})},
    )


def _load_managed_restart_predecessor_authority() -> dict[str, Any]:
    from kait_os_main.services.runtime.predecessor_launch_contract import (
        load_predecessor_launch_contract_from_environment,
    )

    try:
        contract = load_predecessor_launch_contract_from_environment()
    except Exception as exc:
        raise _ManagedRestartOpsIntegrationError(
            str(getattr(exc, "code", None) or "predecessor_launch_contract_invalid"),
            dict(getattr(exc, "detail", None) or {}),
        ) from exc

    return contract


def _build_managed_restart_v2_requirements(
    predecessor_authority: dict[str, Any] | None = None,
) -> dict[str, Any]:
    authority = predecessor_authority or _load_managed_restart_predecessor_authority()
    topology = authority["topology"]
    return {
        "launch_profile": topology["launch_profile"],
        "graph_worker": dict(topology["graph_worker"]),
        "memory_worker": dict(topology["memory_worker"]),
        "required_components": list(topology["required_components"]),
    }


async def _preflight_managed_restart_v2_schema_handoff(
    predecessor_authority: dict[str, Any] | None = None,
) -> dict[str, str]:
    authority = predecessor_authority or _load_managed_restart_predecessor_authority()
    from kait_os_main.db_models.database import engine
    from kait_os_main.services.runtime.predecessor_launch_contract import (
        PredecessorLaunchContractError,
        prove_managed_restart_schema_handoff,
        resolve_single_alembic_head_revision,
    )
    from kait_os_main.startup.db_bootstrap import _read_current_alembic_versions

    source_head = resolve_single_alembic_head_revision()
    try:
        database_revisions = await _read_current_alembic_versions(engine)
        return prove_managed_restart_schema_handoff(
            predecessor_revision=authority["expected_schema_revision"],
            database_revisions=database_revisions,
            source_head=source_head,
        )
    except PredecessorLaunchContractError as exc:
        raise _ManagedRestartOpsIntegrationError(exc.code, exc.detail) from exc
    except Exception as exc:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_schema_handoff_database_evidence_unavailable",
            {"exception_type": type(exc).__name__},
        ) from exc


async def _build_managed_restart_v2_dispatch_binding(
    *,
    operation: Any,
    predecessor_authority: dict[str, Any],
    schema_handoff: dict[str, str],
) -> tuple[UUID, dict[str, Any], str]:
    from kait_os_main.services.execution.managed_restart_operation_service import (
        build_managed_restart_dispatch_binding,
        canonical_dispatch_binding_digest,
    )
    requirements = _build_managed_restart_v2_requirements(predecessor_authority)
    dispatch_id = uuid4()
    predecessor = UUID(predecessor_authority["launcher_generation"])
    successor = uuid4()
    launcher_run_id = str(uuid4())
    challenge = hashlib.sha256(os.urandom(32)).hexdigest()
    expected_schema_revision = str(schema_handoff["successor_revision"])
    binding = await _invoke_managed_restart_capability(
        build_managed_restart_dispatch_binding,
        operation=operation,
        dispatch_id=dispatch_id,
        challenge=challenge,
        predecessor_process_generation=predecessor,
        predecessor_launcher_cohort_generation=predecessor,
        successor_process_generation=successor,
        successor_launcher_cohort_generation=successor,
        expected_schema_revision=expected_schema_revision,
        launcher_run_id=launcher_run_id,
        launch_profile=requirements["launch_profile"],
        graph_worker_count=requirements["graph_worker"]["count"],
        graph_worker_max_jobs=requirements["graph_worker"]["max_jobs"],
        memory_worker_count=requirements["memory_worker"]["count"],
        memory_worker_max_jobs=requirements["memory_worker"]["max_jobs"],
        required_components=requirements["required_components"],
    )
    if not isinstance(binding, dict) or int(binding.get("schema_version", 0) or 0) != 2:
        raise _ManagedRestartOpsIntegrationError("managed_restart_dispatch_binding_v2_required")
    return dispatch_id, binding, canonical_dispatch_binding_digest(binding)


def _managed_restart_v2_supervisor_env(
    *,
    base_env: dict[str, str],
    operation: Any,
    binding: dict[str, Any],
    binding_digest: str,
    lock_token: str,
    outcome_path: Path,
) -> dict[str, str]:
    topology = binding.get("topology") or binding.get("launch_requirements")
    predecessor = binding.get("predecessor_launcher_cohort_generation") or binding.get(
        "predecessor_process_generation"
    )
    successor = binding.get("successor_launcher_cohort_generation") or binding.get(
        "successor_process_generation"
    )
    required = {
        "KAIT_ADMIN_RESTART_OPERATION_ID": str(getattr(operation, "operation_id", "") or ""),
        "KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN": str(lock_token),

        "KAIT_ADMIN_RESTART_REQUESTER_PID": str(os.getpid()),
        "KAIT_ADMIN_RESTART_OUTCOME_PATH": str(outcome_path),
        "KAIT_MANAGED_RESTART_OPERATION_ID": str(getattr(operation, "operation_id", "") or ""),
        "KAIT_MANAGED_RESTART_ADMISSION_GENERATION": str(
            getattr(operation, "admission_generation", "") or ""
        ),
        "KAIT_MANAGED_RESTART_DISPATCH_ID": str(binding.get("dispatch_id") or ""),
        "KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST": str(binding_digest),
        "KAIT_MANAGED_RESTART_CHALLENGE": str(binding.get("challenge") or ""),
        "KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION": str(predecessor or ""),
        "KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION": str(successor or ""),
        "KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST": str(binding.get("requirement_digest") or ""),
        "KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION": str(
            binding.get("expected_schema_revision") or ""
        ),
        "KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID": str(binding.get("launcher_run_id") or ""),
        "KAIT_MANAGED_RESTART_TOPOLOGY_JSON": json.dumps(
            topology, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ),
    }
    if any(not value for value in required.values()):
        raise _ManagedRestartOpsIntegrationError("managed_restart_dispatch_environment_incomplete")
    env = dict(base_env)
    for key in tuple(env):
        if key.startswith("KAIT_MANAGED_RESTART_") or key.startswith(
            "KAIT_ADMIN_RESTART_"
        ):
            env.pop(key, None)
    env.update(required)
    return env


async def _load_managed_restart_operation(operation_id: str) -> tuple[Any, Any]:
    from kait_os_main.services.execution.managed_restart_operation_service import (
        ManagedRestartOperationService,
    )

    service = ManagedRestartOperationService()
    getter = _managed_restart_capability(service, "get_operation", "load_operation")
    if getter is None:
        raise _ManagedRestartOpsIntegrationError("managed_restart_status_capability_missing")
    operation = _managed_restart_snapshot(
        await _invoke_managed_restart_capability(getter, operation_id=operation_id)
    )
    return operation, service


def _build_managed_restart_recovery_coordinator(operation_service: Any) -> Any:
    from kait_os_main.services.execution.managed_restart_coordinator import (
        ManagedRestartCoordinator,
    )

    return ManagedRestartCoordinator(operation_service=operation_service)


async def _recover_managed_restart_pre_dispatch(operation_id: str) -> dict[str, Any]:
    """Recover one exact never-dispatched operation and its diagnostic lock."""

    normalized_operation_id = str(operation_id or "").strip()
    try:
        UUID(normalized_operation_id)
    except Exception as exc:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_operation_identity_invalid"
        ) from exc

    operation, operation_service = await _load_managed_restart_operation(
        normalized_operation_id
    )
    if str(getattr(operation, "operation_id", "") or "") != normalized_operation_id:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_operation_identity_mismatch"
        )

    lock_path = _restart_dispatch_lock_path()
    lock_payload = _load_restart_dispatch_lock()
    lock_present = lock_path.exists()
    operation_status = str(getattr(operation, "status", "") or "").strip().lower()
    status_detail = getattr(operation, "status_detail", None)
    stored_proof = (
        status_detail.get("proof")
        if isinstance(status_detail, dict)
        and status_detail.get("reason") == "managed_restart_pre_dispatch_abort_proven"
        else None
    )
    launch_abort_proven = (
        operation_status == "failed"
        and getattr(operation, "active_slot", None) is None
        and isinstance(status_detail, dict)
        and status_detail.get("reason")
        == "managed_restart_awaiting_successor_launch_abort_proven"
    )
    if launch_abort_proven:
        # This operation already reached its terminal state through the runtime's own
        # proof-constrained launch-abort path, which independently requires zero durable
        # successor-component evidence. Only its diagnostic dispatch lock survives, and
        # that lock never ages out, so leaving it here fences every new execution
        # admission forever. Releasing it is the whole remaining obligation; the token
        # identity check below is what keeps this from clearing someone else's lock.
        launch_lock_token = ""
        if lock_present:
            if not isinstance(lock_payload, dict):
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_recovery_lock_corrupt",
                    {"operation_id": normalized_operation_id},
                )
            launch_lock_token = str(lock_payload.get("token") or "").strip()
            if (
                str(lock_payload.get("operation_id") or "").strip()
                != normalized_operation_id
                or not launch_lock_token
            ):
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_recovery_lock_identity_mismatch",
                    {"operation_id": normalized_operation_id},
                )
            _release_restart_dispatch_lock(expected_token=launch_lock_token)
            if lock_path.exists():
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_recovery_lock_release_failed",
                    {
                        "operation_id": normalized_operation_id,
                        "db_terminalized": True,
                    },
                )
        return {
            "operation": operation,
            "proof": dict(status_detail.get("proof") or {}),
            "idempotent_replay": True,
            "lock_released": bool(lock_present),
            "lock_absent": not lock_path.exists(),
        }

    if operation_status == "failed" and isinstance(stored_proof, dict):
        proof = dict(stored_proof)
        idempotent_replay = True
    elif operation_status == "verification_required":
        proof = None
        idempotent_replay = False
    else:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_status_rejected",
            {
                "operation_id": normalized_operation_id,
                "status": operation_status or None,
            },
        )

    if lock_present:
        if not isinstance(lock_payload, dict):
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_recovery_lock_corrupt",
                {"operation_id": normalized_operation_id},
            )
        lock_operation_id = str(lock_payload.get("operation_id") or "").strip()
        lock_token = str(lock_payload.get("token") or "").strip()
        lock_status = str(lock_payload.get("status") or "").strip().lower()
        if (
            lock_operation_id != normalized_operation_id
            or not lock_token
            or lock_status != "verification_required"
        ):
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_recovery_lock_identity_mismatch",
                {
                    "operation_id": normalized_operation_id,
                    "lock_operation_id": lock_operation_id or None,
                    "lock_status": lock_status or None,
                },
            )
    elif not idempotent_replay:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_lock_missing",
            {"operation_id": normalized_operation_id},
        )
    else:
        lock_token = ""

    settled_by_precommit_timeout_abort = False
    failed = None
    if proof is None:
        coordinator = _build_managed_restart_recovery_coordinator(operation_service)
        proof_builder = _managed_restart_capability(
            coordinator, "prove_pre_dispatch_abort"
        )
        if proof_builder is None:
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_recovery_proof_capability_missing"
            )
        try:
            proof = await _invoke_managed_restart_capability(
                proof_builder,
                operation_id=getattr(operation, "operation_id", None),
            )
        except Exception as exc:
            if (
                str(getattr(exc, "code", "") or "")
                != "managed_restart_pre_dispatch_abort_blocker_unverified"
            ):
                raise
            # A precommit timeout parks the operation in verification_required while
            # every manifest member may already have committed its ACK, so the
            # ACK-absent blocker proof can never hold. Settle only that exact
            # combination from durable rows: no dispatch binding, no successor
            # component evidence, every member request+ACK present and terminal.
            timeout_abort = _managed_restart_capability(
                operation_service, "abort_verification_required_precommit_timeout"
            )
            if timeout_abort is None:
                raise
            failed = _managed_restart_snapshot(
                await _invoke_managed_restart_capability(
                    timeout_abort,
                    operation_id=getattr(operation, "operation_id", None),
                    admission_generation=getattr(operation, "admission_generation", None),
                    request_fingerprint=getattr(operation, "request_fingerprint", None),
                )
            )
            failed_detail = getattr(failed, "status_detail", None)
            proof = (
                dict(failed_detail.get("proof") or {})
                if isinstance(failed_detail, dict)
                else None
            )
            settled_by_precommit_timeout_abort = True
        if not isinstance(proof, dict):
            try:
                proof = dict(proof)
            except Exception as exc:
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_recovery_proof_invalid"
                ) from exc

    if not settled_by_precommit_timeout_abort:
        abort = _managed_restart_capability(
            operation_service, "abort_verification_required_pre_dispatch"
        )
        if abort is None:
            raise _ManagedRestartOpsIntegrationError(
                "managed_restart_recovery_abort_capability_missing"
            )
        failed = _managed_restart_snapshot(
            await _invoke_managed_restart_capability(
                abort,
                operation_id=getattr(operation, "operation_id", None),
                admission_generation=getattr(operation, "admission_generation", None),
                request_fingerprint=getattr(operation, "request_fingerprint", None),
                proof=proof,
            )
        )
    getter = _managed_restart_capability(
        operation_service, "get_operation", "load_operation"
    )
    if getter is None:
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_status_capability_missing"
        )
    fresh = _managed_restart_snapshot(
        await _invoke_managed_restart_capability(
            getter,
            operation_id=getattr(operation, "operation_id", None),
        )
    )
    fresh_detail = getattr(fresh, "status_detail", None)
    if (
        str(getattr(failed, "operation_id", "") or "") != normalized_operation_id
        or str(getattr(fresh, "operation_id", "") or "") != normalized_operation_id
        or str(getattr(fresh, "status", "") or "").strip().lower() != "failed"
        or getattr(fresh, "active_slot", None) is not None
        or not isinstance(fresh_detail, dict)
        or fresh_detail.get("reason") != "managed_restart_pre_dispatch_abort_proven"
        or fresh_detail.get("proof") != proof
    ):
        raise _ManagedRestartOpsIntegrationError(
            "managed_restart_recovery_terminal_verification_failed",
            {"operation_id": normalized_operation_id},
        )

    lock_released = False
    if lock_present:
        lock_released = _release_restart_dispatch_lock(expected_token=lock_token)
        if not lock_released:
            remaining = _load_restart_dispatch_lock()
            if not lock_path.exists():
                lock_released = True
            else:
                raise _ManagedRestartOpsIntegrationError(
                    "managed_restart_recovery_lock_release_failed",
                    {
                        "operation_id": normalized_operation_id,
                        "db_terminalized": True,
                        "lock_identity_unchanged": bool(
                            isinstance(remaining, dict)
                            and str(remaining.get("operation_id") or "")
                            == normalized_operation_id
                            and str(remaining.get("token") or "") == lock_token
                        ),
                    },
                )

    return {
        "operation": fresh,
        "proof": proof,
        "idempotent_replay": idempotent_replay,
        "lock_released": lock_released,
        "lock_absent": not lock_path.exists(),
    }


def _managed_restart_component_completion_recoverable(operation: Any) -> bool:
    status = str(getattr(operation, "status", "") or "")
    if status == "awaiting_successor":
        return True
    if status != "verification_required":
        return False
    detail = getattr(operation, "status_detail", None)
    return bool(
        isinstance(detail, dict)
        and detail.get("reason")
        == "managed_restart_post_launcher_completion_unverified"
        and detail.get("launcher_invoked") is True
    )


async def _complete_managed_restart_from_successor_components(
    operation_service: Any, operation: Any
) -> Any:
    capability = _managed_restart_capability(
        operation_service, "complete_from_successor_components"
    )
    if capability is None:
        raise _ManagedRestartOpsIntegrationError("managed_restart_completion_capability_missing")
    result = await _invoke_managed_restart_capability(
        capability,
        operation_id=getattr(operation, "operation_id", None),
        admission_generation=getattr(operation, "admission_generation", None),
        request_fingerprint=getattr(operation, "request_fingerprint", None),
    )
    return _managed_restart_snapshot(result)


def _invoke_managed_restart_supervisor_command(
    *,
    command: str,
    cwd: str,
    env: dict[str, str],
    timeout_seconds: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    """Invoke the trusted supervisor command without owning its acceptance semantics."""

    return subprocess.run(
        command,
        cwd=cwd,
        shell=True,  # nosec B602 - trusted supervisor command only
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )


def _build_delegated_runtime_action_envelope(
    *,
    action: str,
    runtime_result: Any,
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    result_payload = runtime_result if isinstance(runtime_result, dict) else {}
    success = bool(result_payload.get("success"))
    delegated_warnings = _delegated_admin_warnings(runtime_result)
    if not success:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=str(result_payload.get("error_code") or ADMIN_RUNTIME_FAILED),
            error_message=str(result_payload.get("error_message") or f"{action} failed"),
            data=_delegated_admin_data(action, runtime_result),
            warnings=delegated_warnings,
        )
    return _build_envelope(
        started_at=started_at,
        success=True,
        trace_id=trace_id,
        data=_delegated_admin_data(action, runtime_result),
        warnings=delegated_warnings,
    )


async def _admin_runtime_refresh_action(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    runtime_result = await restart_backend_runtime_refresh(
        {"sync_context_filters": bool(params.get("sync_context_filters", True)),
         "dry_run": coerce_bool_value(params.get("dry_run"), default=False)},
        context,
    )
    return _build_delegated_runtime_action_envelope(
        action="runtime_refresh",
        runtime_result=runtime_result,
        started_at=started_at,
        trace_id=trace_id,
    )


async def _admin_emergency_stop_all_action(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    emergency_confirm = str(params.get("confirm") or "").strip().upper()
    emergency_reason = str(params.get("reason") or "").strip()
    emergency_scopes = (
        coerce_bool_value(params.get("pause_messenger_ingress"), default=True),
        coerce_bool_value(params.get("cancel_active_executions"), default=True),
        coerce_bool_value(params.get("cancel_inprocess_tasks"), default=True),
    )
    if emergency_confirm != "EMERGENCY_STOP_ALL":
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=ADMIN_VALIDATION_FAILED,
                error_message="emergency_stop_all requires confirm='EMERGENCY_STOP_ALL'",
                data={"action": "emergency_stop_all"},
            )
        )
    if not emergency_reason:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=ADMIN_VALIDATION_FAILED,
                error_message="emergency_stop_all requires a non-empty reason",
                data={"action": "emergency_stop_all"},
            )
        )
    if not any(emergency_scopes):
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=ADMIN_VALIDATION_FAILED,
                error_message="emergency_stop_all requires at least one enabled stop scope",
                data={"action": "emergency_stop_all"},
            )
        )
    runtime_result = await emergency_stop_all_runtime(params=params, context=context)
    return _build_delegated_runtime_action_envelope(
        action="emergency_stop_all",
        runtime_result=runtime_result,
        started_at=started_at,
        trace_id=trace_id,
    )


async def _admin_resume_messenger_ingress_action(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    runtime_result = await resume_messenger_ingress_runtime(params=params, context=context)
    return _build_delegated_runtime_action_envelope(
        action="resume_messenger_ingress",
        runtime_result=runtime_result,
        started_at=started_at,
        trace_id=trace_id,
    )


async def _observe_restart_caller_resume(operation_service: Any, operation: Any) -> dict[str, Any]:
    """Diagnostic read failure must not turn component completion into caller success."""
    reader = getattr(operation_service, "get_caller_resume_status", None)
    if not callable(reader):
        return {"status": "unavailable", "reason": "caller_resume_reader_unavailable"}
    try:
        return await reader(operation=operation)
    except Exception:
        return {"status": "unavailable", "reason": "caller_resume_read_failed"}


async def _admin_restart_status_action(
    *,
    params: dict[str, Any],
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    operation_id = str(params.get("operation_id") or "").strip()
    if not operation_id:
        from kait_os_main.services.execution.managed_restart_operation_service import (
            ManagedRestartOperationService,
        )

        data: dict[str, Any] = {
            "action": "restart_status",
            "source": "managed_restart_operations",
            "status_scope": "active_operation",
        }
        try:
            operation_service = ManagedRestartOperationService()
            operation = await operation_service.get_active_operation()
        except Exception as exc:
            return _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_db_status_unavailable",
                error_message="managed restart DB status is unavailable",
                data={**data, "detail": _managed_restart_error_detail(exc)},
            )
        data["active_operation_present"] = operation is not None
        if operation is not None:
            data["operation"] = _project_managed_restart_operation(operation)
            data["caller_resume"] = await _observe_restart_caller_resume(operation_service, operation)
        return _build_envelope(
            started_at=started_at, success=True, trace_id=trace_id, data=data,
        )

    compatibility_operation = _get_restart_operation(operation_id)
    try:
        operation, operation_service = await _load_managed_restart_operation(operation_id)
        completion_error: dict[str, Any] | None = None
        if _managed_restart_component_completion_recoverable(operation):
            try:
                operation = await _complete_managed_restart_from_successor_components(
                    operation_service, operation
                )
            except Exception as exc:
                completion_error = _managed_restart_error_detail(exc)
                try:
                    operation, _ = await _load_managed_restart_operation(operation_id)
                except Exception as reload_exc:
                    completion_error["reload_error"] = _managed_restart_error_detail(
                        reload_exc
                    )
        caller_resume = await _observe_restart_caller_resume(operation_service, operation)
        projected_operation = _project_managed_restart_operation(operation)
        return _build_envelope(
            started_at=started_at,
            success=True,
            trace_id=trace_id,
            data={
                "action": "restart_status",
                "summary": (
                    f"Runtime restart: {projected_operation.get('status', 'unknown')}; "
                    f"caller recovery: {caller_resume.get('status', 'unavailable')}. "
                    "Component readiness does not prove task completion."
                ),
                "operation": projected_operation,
                "caller_resume": caller_resume,
                "completion_observation": completion_error,
                "compatibility_filesystem_operation": (
                    _project_restart_operation(compatibility_operation)
                    if compatibility_operation is not None
                    else None
                ),
            },
        )
    except Exception as exc:
        if compatibility_operation is not None:
            return _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_db_status_unavailable",
                error_message="managed restart DB status is unavailable",
                data={
                    "action": "restart_status",
                    "operation_id": operation_id,
                    "compatibility_filesystem_operation": _project_restart_operation(
                        compatibility_operation
                    ),
                    "detail": _managed_restart_error_detail(exc),
                },
            )
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=str(getattr(exc, "code", None) or ADMIN_VALIDATION_FAILED),
            error_message=f"restart operation not found or unverified: {operation_id}",
            data={
                "action": "restart_status",
                "operation_id": operation_id,
                "detail": _managed_restart_error_detail(exc),
            },
        )


async def _admin_resume_interrupted_execution_action(
    *,
    params: dict[str, Any],
    started_at: float,
    trace_id: str | None,
) -> dict[str, Any]:
    """Resume one named interrupted execution on an explicit Owner request.

    The automatic restart scan is deliberately stricter than the claim gate: it
    also demands durable evidence beyond the stored cut. A refusal that restart
    recovery wrote itself can never produce that evidence, because its own
    decision is the last journal row, so such a session stays stranded even
    after the barrier that refused it is fixed.

    This is the only path that reaches those rows, and it cannot run by scan:
    the caller must name the exact execution and pass confirm='RESUME'. Nothing
    here widens automatic admission, so no dead session is revived on its own.
    """

    execution_id_text = str(params.get("execution_id") or "").strip()
    if not execution_id_text:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message="resume_interrupted_execution requires execution_id",
            data={"action": "resume_interrupted_execution"},
        )
    try:
        execution_id = UUID(execution_id_text)
    except (TypeError, ValueError):
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message="execution_id must be a UUID",
            data={"action": "resume_interrupted_execution"},
        )

    confirm = str(params.get("confirm") or "").strip().upper()
    if confirm != "RESUME":
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message="resume_interrupted_execution requires confirm='RESUME'",
            data={"action": "resume_interrupted_execution"},
        )

    dry_run = coerce_bool_value(params.get("dry_run"), default=True)

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.services.execution import execution_recovery as _execution_recovery
    from kait_os_main.services.execution.startup_recovery import (
        RESTART_HOLD_RECHECK_SOURCE_KIND,
        STARTUP_RECOVERY_ERROR_CODE,
        recover_startup_execution,
    )

    now_ts = _now_utc()
    try:
        async with AsyncSessionLocal() as db:
            eligibility = (
                await _execution_recovery.describe_exact_restart_resume_eligibility(
                    db,
                    execution_id=execution_id,
                    recovery_error_code=STARTUP_RECOVERY_ERROR_CODE,
                    eligible_before=now_ts,
                )
            )
    except Exception as exc:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="execution resume eligibility could not be read",
            data={
                "action": "resume_interrupted_execution",
                "execution_id": str(execution_id),
                "detail": _sanitize_exception_text(str(exc) or exc.__class__.__name__)[0],
            },
        )

    base_data: dict[str, Any] = {
        "action": "resume_interrupted_execution",
        "execution_id": str(execution_id),
        "dry_run": bool(dry_run),
        "eligibility": eligibility,
    }
    if not eligibility.get("claimable"):
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code="execution_resume_not_eligible",
            error_message=(
                "this execution cannot be claimed for resume: "
                + ", ".join(eligibility.get("blockers") or ["unknown"])
            ),
            data=base_data,
        )

    if dry_run:
        return _build_envelope(
            started_at=started_at,
            success=True,
            trace_id=trace_id,
            data={
                **base_data,
                "resumed": False,
                "summary": (
                    "Execution is claimable for an explicit resume; no effects "
                    "were applied because dry_run defaults to true."
                ),
            },
        )

    try:
        report = await recover_startup_execution(
            actor_component="admin_resume_interrupted_execution",
            source_execution_id=execution_id,
            source_kind=RESTART_HOLD_RECHECK_SOURCE_KIND,
            now=now_ts,
        )
    except Exception as exc:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="explicit execution resume failed",
            data={
                **base_data,
                "resumed": False,
                "detail": _sanitize_exception_text(str(exc) or exc.__class__.__name__)[0],
            },
        )

    claimed = bool(report.get("claimed_count"))
    continuation_id = None
    for candidate in report.get("continuation_execution_ids") or []:
        continuation_id = str(candidate)
        break
    return _build_envelope(
        started_at=started_at,
        success=claimed and not report.get("errors"),
        trace_id=trace_id,
        error_code=None if claimed else "execution_resume_not_claimed",
        error_message=None if claimed else "the claim was refused inside the transaction",
        data={
            **base_data,
            "resumed": claimed,
            "continuation_execution_id": continuation_id,
            "report": report,
            "summary": (
                "Explicit resume claimed the execution"
                + (f"; continuation {continuation_id}" if continuation_id else "")
                + ". A claim is not task completion."
            ),
        },
    )


async def _managed_restart_impact_summary(
    caller_execution_id: str | None,
) -> dict[str, Any]:
    """Read-only pre-check of the active executions a restart would interrupt.

    The summary is a report, never an approval: a failed read degrades to
    ``unavailable`` so the restart pre-check still returns its own plan.
    """
    try:
        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.services.execution.restart_impact_summary import (
            RESTART_IMPACT_SUMMARY_SCHEMA_VERSION,
            summarize_restart_impact,
        )

        async with AsyncSessionLocal() as db:
            return await summarize_restart_impact(
                db,
                caller_execution_id=caller_execution_id,
            )
    except Exception as exc:  # noqa: BLE001 - unknown is the honest report
        return {
            "schema_version": 1,
            "status": "unavailable",
            "observed_at": _now_utc().isoformat(),
            "detail": _sanitize_exception_text(str(exc) or exc.__class__.__name__)[0],
            "note": "Active executions could not be read; the restart plan is unaffected.",
        }


async def _admin_runtime_control(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    started_at = time.perf_counter()
    trace_id = extract_trace_id(params, context)

    is_admin, admin_error_code, admin_error = await _is_admin_context(context)
    if not is_admin:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=admin_error_code or ADMIN_PERMISSION_DENIED,
            error_message=admin_error or "admin permission required",
            data={"action": "runtime_control"},
        )

    action = str(params.get("action") or "").strip().lower()
    allowed_actions = [
        "runtime_refresh",
        "process_restart",
        "restart_status",
        "emergency_stop_all",
        "resume_messenger_ingress",
        "resume_interrupted_execution",
    ]
    if action not in set(allowed_actions):
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message=(
                "action must be one of "
                "runtime_refresh|process_restart|restart_status|emergency_stop_all|"
                "resume_messenger_ingress|resume_interrupted_execution"
            ),
            data={
                "action": "runtime_control",
                "allowed_actions": allowed_actions,
            },
        )

    if action == "runtime_refresh":
        return await _admin_runtime_refresh_action(
            params=params,
            context=context,
            started_at=started_at,
            trace_id=trace_id,
        )

    if action == "emergency_stop_all":
        return await _admin_emergency_stop_all_action(
            params=params,
            context=context,
            started_at=started_at,
            trace_id=trace_id,
        )

    if action == "resume_messenger_ingress":
        return await _admin_resume_messenger_ingress_action(
            params=params,
            context=context,
            started_at=started_at,
            trace_id=trace_id,
        )

    if action == "restart_status":
        return await _admin_restart_status_action(
            params=params,
            started_at=started_at,
            trace_id=trace_id,
        )

    if action == "resume_interrupted_execution":
        return await _admin_resume_interrupted_execution_action(
            params=params,
            started_at=started_at,
            trace_id=trace_id,
        )

    confirm = str(params.get("confirm") or "").strip().upper()
    if confirm != "RESTART":
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message="process_restart requires confirm='RESTART'",
            data={"action": "process_restart"},
        )

    recovery_operation_id = str(params.get("operation_id") or "").strip()
    if recovery_operation_id:
        if coerce_bool_value(params.get("dry_run"), default=True):
            return _public_error(
                _build_envelope(
                    started_at=started_at,
                    success=False,
                    trace_id=trace_id,
                    error_code=ADMIN_VALIDATION_FAILED,
                    error_message=(
                        "process_restart operation recovery requires dry_run=false"
                    ),
                    data={
                        "action": "process_restart",
                        "operation_id": recovery_operation_id,
                        "recovery_only": True,
                    },
                )
            )
        try:
            recovery = await _recover_managed_restart_pre_dispatch(
                recovery_operation_id
            )
        except Exception as exc:
            return _public_error(
                _build_envelope(
                    started_at=started_at,
                    success=False,
                    trace_id=trace_id,
                    error_code=str(
                        getattr(exc, "code", None)
                        or "managed_restart_recovery_failed"
                    ),
                    error_message=(
                        "managed restart pre-dispatch recovery could not be proven"
                    ),
                    data={
                        "action": "process_restart",
                        "operation_id": recovery_operation_id,
                        "recovery_only": True,
                        "restart_dispatched": False,
                        "detail": _managed_restart_error_detail(exc),
                    },
                )
            )
        return _build_envelope(
            started_at=started_at,
            success=True,
            trace_id=trace_id,
            data={
                "action": "process_restart",
                "operation_id": recovery_operation_id,
                "recovery_only": True,
                "restart_dispatched": False,
                "operation": _project_managed_restart_operation(
                    recovery["operation"]
                ),
                "idempotent_replay": recovery["idempotent_replay"],
                "diagnostic_lock_released": recovery["lock_released"],
                "diagnostic_lock_absent": recovery["lock_absent"],
            },
        )

    restart_command_spec = _resolve_process_restart_command_spec()
    restart_command = str(restart_command_spec.get("restart_command") or "").strip()
    if not bool(restart_command_spec.get("available")) or not restart_command:
        reason = str(restart_command_spec.get("reason") or "").strip()
        if not reason:
            reason = (
                "KAIT_ADMIN_PROCESS_RESTART_COMMAND is not configured. "
                "Set restart command before using process_restart."
            )
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_RESTART_NOT_CONFIGURED,
            error_message=reason,
            data={
                "action": "process_restart",
                "restart_command_source": restart_command_spec.get("source"),
                "profile": restart_command_spec.get("profile"),
                **runtime_process_identity(),
                "required_owner": "backend_or_configured_supervisor",
                "requires_owner_action": True,
                "restart_plan": {
                    "executed": False,
                    "owner": "existing_launcher",
                    "targets": ["backend", "graph_workers", "memory_workers"],
                    "steps": [
                        "KAIT Launcher의 서버 카드에서 '정상 중지…'를 선택하고 backend/worker 중지 완료를 기다리세요.",
                        "같은 서버 카드의 '서버 실행'으로 기존 설정을 유지해 backend와 설정된 worker들을 시작하세요.",
                        "준비 완료 후 Studio를 새로고침하고 변경한 catalog/도구를 다시 검증하세요.",
                    ],
                    "alternative": "An already configured supervisor restart command takes precedence. Do not add a supervisor or kill/restart processes from this worker.",
                },
            },
        )

    dry_run = coerce_bool_value(params.get("dry_run"), default=True)
    terminate_current = coerce_bool_value(params.get("terminate_current"), default=False)
    exit_delay_ms = _coerce_int(params.get("exit_delay_ms"), default=1200, minimum=200, maximum=10000)
    wait_for_ready = coerce_bool_value(params.get("wait_for_ready"), default=True)
    completion_mode = str(params.get("completion_mode") or "inline").strip().lower()
    valid_completion_modes = {"inline", "deferred_after_restart"}
    if completion_mode not in valid_completion_modes:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message="completion_mode must be one of inline|deferred_after_restart",
            data={"action": "process_restart"},
        )

    if completion_mode == "deferred_after_restart":
        terminate_current = True
        wait_for_ready = False

    healthcheck_timeout_seconds = _coerce_int(
        params.get("healthcheck_timeout_seconds"),
        default=90,
        minimum=5,
        maximum=600,
    )
    healthcheck_interval_seconds = _coerce_float(
        params.get("healthcheck_interval_seconds"),
        default=1.0,
        minimum=0.2,
        maximum=10.0,
    )
    healthcheck_url = _resolve_restart_healthcheck_url(params.get("healthcheck_url"))
    requires_terminate_current = bool(restart_command_spec.get("requires_terminate_current"))
    auto_profile_handoff_applied = False

    if requires_terminate_current and not terminate_current:
        terminate_current = True
        wait_for_ready = False
        completion_mode = "deferred_after_restart"
        auto_profile_handoff_applied = True

    if terminate_current and wait_for_ready:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_VALIDATION_FAILED,
            error_message=(
                "process_restart with terminate_current=true cannot wait for ready in the same call; "
                "set wait_for_ready=false or terminate_current=false"
            ),
            data={"action": "process_restart"},
        )

    expected_restart_handoff = None
    if terminate_current or completion_mode == "deferred_after_restart":
        expected_restart_handoff = build_restart_handoff_payload(context)

    public_restart_command = _redact_restart_command(restart_command)
    restart_command_digest = _restart_command_digest(restart_command)

    if dry_run:
        raw_caller_id = _normalize_optional_text(
            get_event_trace_context().get("execution_id")
            or (context or {}).get("execution_id")
        )
        restart_impact = await _managed_restart_impact_summary(raw_caller_id)
        return _build_envelope(
            started_at=started_at,
            success=True,
            trace_id=trace_id,
            data={
                "action": "process_restart",
                "dry_run": True,
                "restart_command": public_restart_command,
                "restart_command_digest": restart_command_digest,
                "restart_command_source": restart_command_spec.get("source"),
                "profile": restart_command_spec.get("profile"),
                "requires_terminate_current": requires_terminate_current,
                "auto_profile_handoff_applied": auto_profile_handoff_applied,
                "completion_mode": completion_mode,
                "terminate_current": terminate_current,
                "exit_delay_ms": exit_delay_ms,
                "wait_for_ready": wait_for_ready,
                "healthcheck_url": healthcheck_url,
                "healthcheck_timeout_seconds": healthcheck_timeout_seconds,
                "healthcheck_interval_seconds": healthcheck_interval_seconds,
                "restart_handoff_expected": bool(expected_restart_handoff),
                "restart_impact": restart_impact,
            },
        )

    idempotency_key = _normalize_idempotency_key(params.get("idempotency_key"))
    if len(idempotency_key) < 8:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=ADMIN_VALIDATION_FAILED,
                error_message="real process_restart requires idempotency_key with at least 8 characters",
                data={"action": "process_restart"},
            )
        )

    if str(restart_command_spec.get("source") or "") != _SUPERVISOR_RESTART_COMMAND_SOURCE:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_v2_supervisor_required",
                error_message=(
                    "production managed restart requires the trusted supervisor_deferred command; "
                    "v1/auto/non-supervisor dispatch is disabled"
                ),
                data={
                    "action": "process_restart",
                    "restart_command_source": restart_command_spec.get("source"),
                    "profile": restart_command_spec.get("profile"),
                },
            )
        )

    if not coerce_bool_value(os.getenv("KAIT_ADMIN_ALLOW_PROCESS_EXIT"), default=False):
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=ADMIN_VALIDATION_FAILED,
                error_message=(
                    "managed process_restart requires KAIT_ADMIN_ALLOW_PROCESS_EXIT=true "
                    "for supervisor handoff"
                ),
                data={"action": "process_restart"},
            )
        )

    event_trace_context = get_event_trace_context()
    raw_caller_execution_id = _normalize_optional_text(
        event_trace_context.get("execution_id") or (context or {}).get("execution_id")
    )
    try:
        caller_execution_id = UUID(str(raw_caller_execution_id))
    except Exception:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_caller_execution_identity_required",
                error_message="managed restart requires the exact trusted caller execution UUID",
                data={"action": "process_restart"},
            )
        )
    raw_request_id = _normalize_optional_text(
        (context or {}).get("request_id") or params.get("request_id")
    )
    try:
        request_id = UUID(str(raw_request_id)) if raw_request_id else uuid4()
    except Exception:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_request_identity_invalid",
                error_message="managed restart request_id must be a UUID",
                data={"action": "process_restart"},
            )
        )

    try:
        predecessor_authority = _load_managed_restart_predecessor_authority()
        launch_requirements = _build_managed_restart_v2_requirements(
            predecessor_authority
        )
        schema_handoff = await _preflight_managed_restart_v2_schema_handoff(
            predecessor_authority
        )
    except Exception as exc:
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=str(
                    getattr(exc, "code", None) or "managed_restart_topology_invalid"
                ),
                error_message="managed restart v2 topology or schema handoff is invalid",
                data={"action": "process_restart", "detail": _managed_restart_error_detail(exc)},
            )
        )

    request_payload = {
        "schema_version": 2,
        "action": "process_restart",
        "caller_execution_id": str(caller_execution_id),
        "restart_command_digest": restart_command_digest,
        "restart_command_source": _SUPERVISOR_RESTART_COMMAND_SOURCE,
        "completion_mode": "deferred_after_restart",
        "terminate_current": True,
        "launch_requirements": launch_requirements,
    }

    lock_acquired, lock_result = _acquire_restart_dispatch_lock(
        context={
            "profile": restart_command_spec.get("profile"),
            "source": restart_command_spec.get("source"),
        }
    )
    if not lock_acquired:
        return _build_envelope(
            started_at=started_at,
            success=False,
            trace_id=trace_id,
            error_code=ADMIN_RUNTIME_FAILED,
            error_message="process restart is already in progress; wait and retry",
            data={
                "action": "process_restart",
                "lock": {
                    key: value
                    for key, value in dict(lock_result.get("lock") or {}).items()
                    if key != "token"
                },
            },
        )
    lock_token = str(dict(lock_result.get("lock") or {}).get("token") or "")

    operation_service = None
    coordinator = None
    operation = None
    try:
        coordinated, operation_service, coordinator = await _coordinate_managed_restart_pre_dispatch(
            request_id=request_id,
            idempotency_key=idempotency_key,
            request_payload=request_payload,
            caller_execution_id=caller_execution_id,
        )
        operation = _managed_restart_snapshot(coordinated)
    except Exception as exc:
        _release_restart_dispatch_lock(expected_token=lock_token)
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=str(getattr(exc, "code", None) or "managed_restart_coordination_failed"),
                error_message="managed restart coordinator could not establish the DB pre-dispatch fence",
                data={"action": "process_restart", "detail": _managed_restart_error_detail(exc)},
            )
        )

    operation_id = str(getattr(operation, "operation_id", "") or "")
    request_fingerprint = str(getattr(operation, "request_fingerprint", "") or "")
    coordinated_status = str(getattr(operation, "status", "") or "").strip().lower()
    authoritative_replay = _managed_restart_replay_observed(coordinated)
    if authoritative_replay and coordinated_status in {
        "requesting",
        "awaiting_acks",
        "precommit_verified",
    }:
        _update_restart_dispatch_lock(
            token=lock_token,
            patch={"operation_id": operation_id, "status": coordinated_status},
        )
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_verification_required",
                error_message=(
                    "managed restart replay is durably pre-dispatch and cannot be "
                    "reissued without explicit recovery"
                ),
                data={
                    "action": "process_restart",
                    "dry_run": False,
                    "operation_id": operation_id,
                    "idempotent_replay": True,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": False,
                },
            )
        )
    if coordinated_status in {
        "dispatching",
        "dispatched",
        "awaiting_successor",
        "completed",
        "verification_required",
        "failed",
    }:
        if coordinated_status == "dispatching":
            try:
                operation = await _mark_managed_restart_verification_required(
                    operation_service,
                    operation,
                    reason="managed_restart_dispatch_acceptance_unknown",
                    detail={"observed_status": "dispatching"},
                )
            except Exception as transition_exc:
                logger.warning(
                    "Failed to persist managed restart verification-required state: %s",
                    type(transition_exc).__name__,
                )
            _update_restart_dispatch_lock(
                token=lock_token,
                patch={"operation_id": operation_id, "status": "verification_required"},
            )
            return _public_error(
                _build_envelope(
                    started_at=started_at,
                    success=False,
                    trace_id=trace_id,
                    error_code="managed_restart_verification_required",
                    error_message=(
                        "managed restart is durably dispatching but supervisor acceptance "
                        "is not proven; verification is required"
                    ),
                    data={
                        "action": "process_restart",
                        "dry_run": False,
                        "operation_id": operation_id,
                        "idempotent_replay": authoritative_replay,
                        "operation": _project_managed_restart_operation(operation),
                        "restart_dispatched": False,
                    },
                )
            )

        if coordinated_status == "verification_required":
            _update_restart_dispatch_lock(
                token=lock_token,
                patch={"operation_id": operation_id, "status": "verification_required"},
            )
            return _public_error(
                _build_envelope(
                    started_at=started_at,
                    success=False,
                    trace_id=trace_id,
                    error_code="managed_restart_verification_required",
                    error_message="the managed restart operation requires verification",
                    data={
                        "action": "process_restart",
                        "dry_run": False,
                        "operation_id": operation_id,
                        "idempotent_replay": authoritative_replay,
                        "operation": _project_managed_restart_operation(operation),
                        "restart_dispatched": False,
                    },
                )
            )

        _release_restart_dispatch_lock(expected_token=lock_token)
        if coordinated_status == "failed":
            return _public_error(
                _build_envelope(
                    started_at=started_at,
                    success=False,
                    trace_id=trace_id,
                    error_code=ADMIN_RUNTIME_FAILED,
                    error_message="the managed restart operation has definitively failed",
                    data={
                        "action": "process_restart",
                        "dry_run": False,
                        "operation_id": operation_id,
                        "idempotent_replay": authoritative_replay,
                        "operation": _project_managed_restart_operation(operation),
                        "restart_dispatched": False,
                    },
                )
            )

        return _build_envelope(
            started_at=started_at,
            success=True,
            trace_id=trace_id,
            data={
                "action": "process_restart",
                "dry_run": False,
                "operation_id": operation_id,
                "idempotent_replay": authoritative_replay,
                "operation": _project_managed_restart_operation(operation),
                "restart_dispatched": True,
            },
        )
    if not operation_id or not request_fingerprint:
        _release_restart_dispatch_lock(expected_token=lock_token)
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_coordinator_identity_unverified",
                error_message="managed restart coordinator returned an incomplete operation identity",
                data={"action": "process_restart"},
            )
        )

    # Compatibility projection is downstream of the DB owner and reuses its ID.
    compatibility_payload = {
        "status": str(getattr(operation, "status", "") or "awaiting_acks"),
        "completion_mode": "deferred_after_restart",
        "idempotency_key": idempotency_key,
        "request_fingerprint": request_fingerprint,
        "restart_command": public_restart_command,
        "restart_command_digest": restart_command_digest,
        "restart_command_source": _SUPERVISOR_RESTART_COMMAND_SOURCE,
        "managed_restart_v2": True,
        "db_authoritative": True,
    }
    if trace_id is not None:
        compatibility_payload["trace_id"] = trace_id
    try:
        _create_restart_operation(
            payload=compatibility_payload,
            operation_id=operation_id,
        )
    except Exception as projection_exc:
        # Diagnostic projection failure cannot replace the DB operation owner.
        logger.warning(
            "Managed restart filesystem diagnostic projection failed: %s",
            type(projection_exc).__name__,
        )
    _update_restart_dispatch_lock(
        token=lock_token,
        patch={"operation_id": operation_id, "status": "awaiting_acks"},
    )

    precommit_timeout_seconds = _coerce_float(
        params.get("precommit_timeout_seconds"), default=30.0, minimum=0.1, maximum=300.0
    )
    try:
        operation = await _wait_for_managed_restart_precommit_verified(
            coordinator=coordinator,
            operation_service=operation_service,
            operation=operation,
            timeout_seconds=precommit_timeout_seconds,
        )
    except Exception as exc:
        try:
            operation = await _mark_managed_restart_verification_required(
                operation_service,
                operation,
                reason=str(getattr(exc, "code", None) or "managed_restart_precommit_unverified"),
                detail=_managed_restart_error_detail(exc),
            )
        except Exception as transition_exc:
            logger.warning(
                "Failed to persist managed restart precommit uncertainty: %s",
                type(transition_exc).__name__,
            )
        _update_restart_dispatch_lock(
            token=lock_token,
            patch={"operation_id": operation_id, "status": "verification_required"},
        )
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_verification_required",
                error_message="managed restart precommit evidence is incomplete or unknown",
                data={
                    "action": "process_restart",
                    "operation_id": operation_id,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": False,
                    "detail": _managed_restart_error_detail(exc),
                },
            )
        )

    try:
        dispatch_id, dispatch_binding, dispatch_binding_digest = (
            await _build_managed_restart_v2_dispatch_binding(
                operation=operation,
                predecessor_authority=predecessor_authority,
                schema_handoff=schema_handoff,
            )
        )
        operation = await _transition_managed_restart_operation(
            operation_service,
            operation,
            target_status="dispatching",
            status_detail={"phase": "dispatching", "schema_version": 2},
            dispatch_id=dispatch_id,
            dispatch_binding=dispatch_binding,
            dispatch_binding_digest=dispatch_binding_digest,
        )
        supervisor_outcome_path = _managed_restart_supervisor_outcome_path(operation_id)
        supervisor_env = _managed_restart_v2_supervisor_env(
            base_env=os.environ.copy(),
            operation=operation,
            binding=dispatch_binding,
            binding_digest=dispatch_binding_digest,
            lock_token=lock_token,
            outcome_path=supervisor_outcome_path,
        )
    except Exception as exc:
        try:
            operation = await _mark_managed_restart_verification_required(
                operation_service,
                operation,
                reason="managed_restart_dispatch_binding_unverified",
                detail=_managed_restart_error_detail(exc),
            )
        except Exception as transition_exc:
            logger.warning(
                "Failed to persist managed restart dispatch-binding uncertainty: %s",
                type(transition_exc).__name__,
            )
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_verification_required",
                error_message="managed restart v2 dispatch binding could not be proven",
                data={
                    "action": "process_restart",
                    "operation_id": operation_id,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": False,
                },
            )
        )

    # Re-check the interrupted-turn census at the last read before dispatch:
    # the dry-run summary is a plan, and what the restart actually cuts is what
    # is active at this instant.
    restart_impact = await _managed_restart_impact_summary(str(caller_execution_id))

    completed = None
    dispatch_exception: BaseException | None = None
    try:
        completed = _invoke_managed_restart_supervisor_command(
            command=str(restart_command_spec.get("command") or ""),
            cwd=str(restart_command_spec.get("cwd") or _repo_root()),
            env=supervisor_env,
            timeout_seconds=15.0,
        )
    except Exception as exc:
        dispatch_exception = exc

    try:
        supervisor_outcome = _read_managed_restart_supervisor_outcome(
            supervisor_outcome_path,
            expected_operation_id=operation_id,
        )
    except Exception as exc:
        supervisor_outcome = {
            "classification": "acceptance_unknown",
            "evidence": {
                "outcome_error": _managed_restart_error_detail(exc),
                "dispatch_exception_type": (
                    dispatch_exception.__class__.__name__ if dispatch_exception else None
                ),
                "exit_code": int(completed.returncode) if completed is not None else None,
            },
        }
    finally:
        try:
            supervisor_outcome_path.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            logger.warning(
                "Failed to remove managed restart supervisor outcome %s: %s",
                supervisor_outcome_path,
                type(cleanup_exc).__name__,
            )
            evidence = supervisor_outcome.get("evidence")
            if not isinstance(evidence, dict):
                evidence = {}
            supervisor_outcome["evidence"] = {
                **evidence,
                "outcome_cleanup_error": {"exception_type": type(cleanup_exc).__name__},
            }

    outcome_classification = str(supervisor_outcome.get("classification") or "")
    outcome_evidence = supervisor_outcome.get("evidence")
    outcome_detail = (
        {key: value for key, value in outcome_evidence.items() if key != "raw_request"}
        if isinstance(outcome_evidence, dict)
        else {}
    )
    outcome_detail["supervisor_outcome"] = outcome_classification

    if outcome_classification == "acceptance_unknown":
        try:
            operation = await _mark_managed_restart_verification_required(
                operation_service,
                operation,
                reason="managed_restart_dispatch_acceptance_unknown",
                detail=prune_null_values(outcome_detail),
            )
        except Exception as transition_exc:
            logger.warning(
                "Failed to persist managed restart acceptance uncertainty: %s",
                type(transition_exc).__name__,
            )
        _update_restart_dispatch_lock(
            token=lock_token,
            patch={"operation_id": operation_id, "status": "verification_required"},
        )
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_verification_required",
                error_message="supervisor dispatch acceptance is unknown; verification is required",
                data={
                    "action": "process_restart",
                    "operation_id": operation_id,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": False,
                },
            )
        )

    if outcome_classification == "definitive_pre_acceptance_rejection":
        child_rejection_reason = outcome_detail.pop("reason", None)
        if completed is not None:
            outcome_detail.setdefault("exit_code", int(completed.returncode))
        definitive_detail = {
            **outcome_detail,
            "reason": "supervisor_rejected_before_acceptance",
            "rejection_reason": child_rejection_reason,
            "supervisor_outcome": outcome_classification,
            "supervisor_claim_id": supervisor_outcome.get("supervisor_claim_id"),
        }
        try:
            operation = await _transition_managed_restart_operation(
                operation_service,
                operation,
                target_status="failed",
                status_detail=prune_null_values(definitive_detail),
            )
        except Exception as exc:
            try:
                operation = await _mark_managed_restart_verification_required(
                    operation_service,
                    operation,
                    reason="managed_restart_definitive_failure_transition_unavailable",
                    detail=_managed_restart_error_detail(exc),
                )
            except Exception as transition_exc:
                logger.warning(
                    "Failed to persist managed restart definitive-failure uncertainty: %s",
                    type(transition_exc).__name__,
                )
        if str(getattr(operation, "status", "") or "") == "failed":
            _release_restart_dispatch_lock(expected_token=lock_token)
        definitive_failure_recorded = str(getattr(operation, "status", "") or "") == "failed"
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code=(
                    ADMIN_RUNTIME_FAILED
                    if definitive_failure_recorded
                    else "managed_restart_verification_required"
                ),
                error_message=(
                    "supervisor definitively rejected the managed restart dispatch"
                    if definitive_failure_recorded
                    else "supervisor rejection was exact but durable failure transition is unavailable; verification is required"
                ),
                data={
                    "action": "process_restart",
                    "operation_id": operation_id,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": False,
                },
            )
        )

    try:
        operation = await _transition_managed_restart_operation(
            operation_service,
            operation,
            target_status="dispatched",
            status_detail={"phase": "dispatched", "schema_version": 2},
        )
        operation = await _transition_managed_restart_operation(
            operation_service,
            operation,
            target_status="awaiting_successor",
            status_detail={"phase": "awaiting_successor", "schema_version": 2},
        )
    except Exception as exc:
        try:
            operation = await _mark_managed_restart_verification_required(
                operation_service,
                operation,
                reason="managed_restart_post_dispatch_transition_unverified",
                detail=_managed_restart_error_detail(exc),
            )
        except Exception as transition_exc:
            logger.warning(
                "Failed to persist managed restart post-dispatch uncertainty: %s",
                type(transition_exc).__name__,
            )
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=trace_id,
                error_code="managed_restart_verification_required",
                error_message="supervisor accepted dispatch but durable lifecycle advancement is unverified",
                data={
                    "action": "process_restart",
                    "operation_id": operation_id,
                    "operation": _project_managed_restart_operation(operation),
                    "restart_dispatched": True,
                },
            )
        )

    _update_restart_dispatch_lock(
        token=lock_token,
        patch={"operation_id": operation_id, "status": "awaiting_successor"},
    )
    _update_restart_operation(
        operation_id,
        {"status": "awaiting_successor", "db_authoritative": True},
    )
    _schedule_process_exit(exit_delay_ms)
    return _build_envelope(
        started_at=started_at,
        success=True,
        trace_id=trace_id,
        data={
            "action": "process_restart",
            "dry_run": False,
            "restart_dispatched": True,
            "operation_id": operation_id,
            "operation": _project_managed_restart_operation(operation),
            "operation_status": str(getattr(operation, "status", "") or ""),
            "restart_completed": False,
            "completion_mode": "deferred_after_restart",
            "terminate_current": True,
            "exit_delay_ms": exit_delay_ms,
            "restart_command": public_restart_command,
            "restart_command_digest": restart_command_digest,
            "restart_command_source": _SUPERVISOR_RESTART_COMMAND_SOURCE,
            "wait_for_ready": False,
            "post_restart_check_action": "restart_status",
            "restart_impact": restart_impact,
        },
    )


_ADMIN_ACTION_DISPATCH: dict[str, Any] = {
    "backend_logs": admin_backend_logs,
    "runtime_refresh": _admin_runtime_control,
    "process_restart": _admin_runtime_control,
    "restart_status": _admin_runtime_control,
    "emergency_stop_all": _admin_runtime_control,
    "resume_messenger_ingress": _admin_runtime_control,
    "resume_interrupted_execution": _admin_runtime_control,
}


async def admin(
    params: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Canonical ADMIN runtime lifecycle control surface."""

    normalized = dict(params or {})
    action = str(normalized.get("action") or "").strip().lower().replace("-", "_")
    normalized["action"] = action

    for envelope_name in ("runtime", "logs"):
        envelope = normalized.pop(envelope_name, None)
        if isinstance(envelope, dict):
            for key, value in envelope.items():
                normalized.setdefault(str(key), value)

    handler = _ADMIN_ACTION_DISPATCH.get(action)
    if handler is None:
        started_at = time.perf_counter()
        return _public_error(
            _build_envelope(
                started_at=started_at,
                success=False,
                trace_id=extract_trace_id(normalized, context),
                error_code=ADMIN_VALIDATION_FAILED,
                error_message="action must be one of " + "|".join(_ADMIN_ACTION_DISPATCH),
                data={
                    "action": action or None,
                    "allowed_actions": list(_ADMIN_ACTION_DISPATCH),
                },
            ),
            preserve_legacy_fields=False,
        )

    delegated_params = dict(normalized)
    if action == "backend_logs":
        delegated_params.pop("action", None)
    result = await handler(delegated_params, context)
    if not isinstance(result, dict):
        return result
    return _public_error(result, preserve_legacy_fields=False)


__all__ = ["admin"]
