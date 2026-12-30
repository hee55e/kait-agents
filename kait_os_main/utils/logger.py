# kait_os_main/utils/logger.py
import hashlib
import json
import logging
import re
import threading
from contextvars import ContextVar, Token
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID


def fingerprint_secret(value: Any, *, namespace: str = "secret", digest_chars: int = 16) -> str:
    """Return a domain-separated, non-plaintext identity for secret log correlation.

    This helper is for credentials and capability tokens. Unlike
    ``mask_identifier``, it never preserves a prefix or suffix of the input.
    """
    if value is None:
        return "-"
    text = str(value)
    if not text:
        return "-"
    normalized_namespace = str(namespace or "secret").strip() or "secret"
    if not 12 <= digest_chars <= 64:
        raise ValueError("digest_chars must be between 12 and 64")
    payload = f"kait-secret-fingerprint-v1\0{normalized_namespace}\0{text}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"sha256:{digest[:digest_chars]}"


def mask_identifier(value: Any, *, keep_start: int = 8, keep_end: int = 0) -> str:
    """Return a compact masked identifier for operational logs."""
    if value is None:
        return "-"
    text = str(value).strip()
    if not text:
        return "-"
    visible = max(0, int(keep_start)) + max(0, int(keep_end))
    if len(text) <= max(visible + 1, 8):
        return text
    if keep_end > 0:
        return f"{text[:keep_start]}…{text[-keep_end:]}"
    return f"{text[:keep_start]}…"


def summarize_tool_args(value: Any, *, key_limit: int = 8) -> str:
    """Summarize tool arguments without logging full payload contents."""
    if value is None:
        return "none"
    if isinstance(value, dict):
        keys = [str(key) for key in value.keys()]
        preview = ", ".join(keys[:key_limit])
        if len(keys) > key_limit:
            preview = f"{preview}, …" if preview else "…"
        return f"dict(keys={len(keys)}[{preview}])" if preview else "dict(keys=0)"
    if isinstance(value, list):
        return f"list(len={len(value)})"
    if isinstance(value, tuple):
        return f"tuple(len={len(value)})"
    if isinstance(value, set):
        return f"set(len={len(value)})"
    if isinstance(value, str):
        return f"str(len={len(value)})"
    return type(value).__name__


def summarize_path(value: Any, *, keep_parts: int = 2) -> str:
    """Return a compact path representation without exposing full absolute paths."""
    if value is None:
        return "-"
    text = str(value).strip()
    if not text:
        return "-"
    normalized = text.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part and part != "."]
    tail = "/".join(parts[-max(1, keep_parts) :]) if parts else normalized
    is_absolute = bool(re.match(r"^[A-Za-z]:/", normalized) or normalized.startswith("/"))
    if is_absolute:
        return f"[abs]/{tail}" if tail else "[abs]"
    return tail or normalized


def summarize_url_for_log(value: Any) -> str:
    """Return a URL endpoint identity without credentials, query, or fragment."""
    if value is None:
        return "-"
    raw_url = str(value).strip()
    if not raw_url:
        return "-"

    try:
        parsed = urlsplit(raw_url)
        hostname = parsed.hostname
        if hostname:
            rendered_host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
            try:
                port = parsed.port
            except ValueError:
                port = None
            netloc = f"{rendered_host}:{port}" if port is not None else rendered_host
            endpoint = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        else:
            endpoint = urlunsplit((parsed.scheme, "", parsed.path, "", ""))
    except Exception:
        endpoint = raw_url.split("?", 1)[0].split("#", 1)[0]

    return redact_sensitive_text(endpoint)

# --- JSON Logging ---


# Each rule carries its necessary-condition triggers: lowercase substrings that
# MUST appear (case-insensitively) in any text the pattern can match. Checking
# triggers first lets trigger-free text skip the regex passes entirely; the
# result is provably identical because a rule whose trigger is absent cannot
# match. Triggers may over-approximate (e.g. "sk-" for the case-sensitive rule)
# — a false trigger only costs a regex pass that finds nothing.
_REDACTION_RULES: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    # Telegram Bot API URLs: https://api.telegram.org/bot<token>/...
    (
        re.compile(r"(https?://api\.telegram\.org/(?:file/)?bot)([^/\s\"']+)"),
        r"\1***REDACTED***",
        ("api.telegram.org",),
    ),
    # Authorization headers in plain text logs.
    (
        re.compile(r"(?i)\b(authorization\s*[:=]\s*(?:bearer\s+)?)\S+"),
        r"\1***REDACTED***",
        ("authorization",),
    ),
    # Standalone bearer tokens that appear in provider exception messages.
    (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
        "Bearer ***REDACTED***",
        ("bearer",),
    ),
    # Common key/value secret spellings in dict repr, JSON, or header dumps.
    # Supports bare keys (`api_key=...`) and quoted JSON/Python-repr keys (`"api_key": "..."`).
    # Separator-less spellings ("apikey", "authtoken") force the short triggers.
    (
        re.compile(
            r"(?i)((?:[\"']?)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|auth[_-]?token|password|passwd|secret)(?:[\"']?)\s*[:=]\s*[\"']?)([^\"'\s,}]+)"
        ),
        r"\1***REDACTED***",
        ("key", "token", "secret", "passw"),
    ),
    # Sensitive query parameters.
    (
        re.compile(r"(?i)([?&](?:access_token|refresh_token|id_token|api_key|key|token|secret)=)([^&\s\"']+)"),
        r"\1***REDACTED***",
        ("key", "token", "secret"),
    ),
    # Common provider token formats that can appear outside key/value context.
    (
        re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{8,}\b"),
        "sk-***REDACTED***",
        ("sk-",),
    ),
    (
        re.compile(r"\bAIza[0-9A-Za-z_-]{12,}\b"),
        "AIza***REDACTED***",
        ("aiza",),
    ),
)

# Bounded memo for large texts that pass the trigger gate. Tool-result history
# is re-projected into every LLM request build, so identical large strings are
# re-scanned once per recursion round; the rules are module constants and the
# function is pure, making equal-input reuse exact. Small strings skip the
# cache: their scan is cheaper than the bookkeeping.
_REDACTION_CACHE_MIN_CHARS = 4096
_REDACTION_CACHE_BUDGET_CHARS = 8_000_000
_redaction_cache: OrderedDict[str, str] = OrderedDict()
_redaction_cache_chars = 0
_redaction_cache_lock = threading.Lock()


def _redaction_cache_clear() -> None:
    global _redaction_cache_chars
    with _redaction_cache_lock:
        _redaction_cache.clear()
        _redaction_cache_chars = 0


def redact_sensitive_text(text: str) -> str:
    """Mask sensitive credentials from log messages."""
    if 'eyJ' in text:
        from kait_os_main.core.common.secret_classifier import redact_jwts
        text = redact_jwts(text)
    lowered = text.lower()
    matched_rules = [
        (pattern, replacement)
        for pattern, replacement, triggers in _REDACTION_RULES
        if any(trigger in lowered for trigger in triggers)
    ]
    if not matched_rules:
        return text

    cacheable = _REDACTION_CACHE_MIN_CHARS <= len(text) <= _REDACTION_CACHE_BUDGET_CHARS // 2
    if cacheable:
        with _redaction_cache_lock:
            cached = _redaction_cache.get(text)
            if cached is not None:
                _redaction_cache.move_to_end(text)
                return cached

    redacted = text
    for pattern, replacement in matched_rules:
        redacted = pattern.sub(replacement, redacted)

    # Do not retain the original credential as a cache key. Only memoize
    # unchanged text which triggered a scan but contained no matching value.
    if cacheable and redacted == text:
        global _redaction_cache_chars
        entry_chars = len(text) + len(redacted)
        with _redaction_cache_lock:
            if text not in _redaction_cache:
                _redaction_cache[text] = redacted
                _redaction_cache_chars += entry_chars
                while _redaction_cache_chars > _REDACTION_CACHE_BUDGET_CHARS and _redaction_cache:
                    evicted_key, evicted_value = _redaction_cache.popitem(last=False)
                    _redaction_cache_chars -= len(evicted_key) + len(evicted_value)
    return redacted


_OAUTH_ERROR_DETAIL_LIMIT = 1024


def _safe_oauth_error_field(value: Any) -> str | None:
    """Normalize one allowlisted OAuth error field without serializing containers."""
    if value is None or isinstance(value, (Mapping, list, tuple, set)):
        return None
    normalized = redact_sensitive_text(str(value).strip())
    if not normalized:
        return None
    if len(normalized) > _OAUTH_ERROR_DETAIL_LIMIT:
        return f"{normalized[:_OAUTH_ERROR_DETAIL_LIMIT]}…"
    return normalized


def summarize_oauth_error_payload(
    payload: Any,
    *,
    status_code: Any = None,
    default_error: str | None = None,
) -> str:
    """Return an allowlist-only OAuth error summary safe for logs and API errors.

    Token endpoints may return access/refresh tokens alongside an error or place
    arbitrary credential-bearing fields in the response body. Only the standard
    error code and description fields are retained; the full payload is never
    serialized.
    """
    parts: list[str] = []
    if status_code is not None:
        parts.append(f"HTTP {status_code}")

    error_code: str | None = None
    description: str | None = None
    if isinstance(payload, Mapping):
        nested_error = payload.get("error")
        if isinstance(nested_error, Mapping):
            for key in ("code", "error_code", "type", "status"):
                error_code = _safe_oauth_error_field(nested_error.get(key))
                if error_code:
                    break
            for key in ("error_description", "description", "message", "detail"):
                description = _safe_oauth_error_field(nested_error.get(key))
                if description:
                    break
        else:
            error_code = _safe_oauth_error_field(nested_error)

        if not error_code:
            for key in ("error_code", "code", "type", "status"):
                error_code = _safe_oauth_error_field(payload.get(key))
                if error_code:
                    break
        if not description:
            for key in ("error_description", "description", "message", "detail"):
                description = _safe_oauth_error_field(payload.get(key))
                if description:
                    break

    if not error_code:
        error_code = _safe_oauth_error_field(default_error)
    if error_code:
        parts.append(f"error={error_code}")
    if description and description != error_code:
        parts.append(f"description={description}")

    return " ".join(parts) or "OAuth request failed"


def summarize_oauth_error_response(response: Any, *, default_error: str | None = None) -> str:
    """Summarize an HTTP OAuth error without exposing an unstructured body."""
    status_code = getattr(response, "status_code", None)
    try:
        payload = response.json()
    except Exception:
        payload = None
    return summarize_oauth_error_payload(
        payload,
        status_code=status_code,
        default_error=default_error,
    )


_HTTP_MEDIA_TYPE_PATTERN = re.compile(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+")
_PROVIDER_ERROR_CODE_PATTERN = re.compile(r"-?[A-Za-z0-9][A-Za-z0-9._:/-]{0,126}")


def _extract_provider_error_code(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None

    candidates: list[Any] = []
    nested_error = payload.get("error")
    if isinstance(nested_error, Mapping):
        candidates.extend(nested_error.get(key) for key in ("code", "error_code", "type", "status"))
    else:
        candidates.append(nested_error)
    candidates.extend(payload.get(key) for key in ("error_code", "code", "type", "status"))

    for candidate in candidates:
        if candidate is None or isinstance(candidate, (Mapping, list, tuple, set)):
            continue
        normalized = str(candidate).strip()
        if _PROVIDER_ERROR_CODE_PATTERN.fullmatch(normalized):
            return normalized
    return None


def summarize_provider_error_payload(payload: Any, *, default_code: str = "provider_error") -> str:
    """Return only a constrained provider/RPC error code, never its message or data."""
    provider_code = _extract_provider_error_code(payload)
    if not provider_code and isinstance(payload, Mapping):
        provider_code = _extract_provider_error_code({"error": payload})
    if not provider_code:
        provider_code = default_code
    return f"provider_code={provider_code}"


def summarize_http_error_metadata(
    *,
    status_code: Any,
    content_type: Any = None,
    content_length: Any = None,
    payload: Any = None,
) -> str:
    """Summarize HTTP failure metadata without serializing response content."""
    raw_content_type = str(content_type or "").split(";", 1)[0].strip().lower()
    content_type = raw_content_type if _HTTP_MEDIA_TYPE_PATTERN.fullmatch(raw_content_type) else "unknown"
    provider_code = _extract_provider_error_code(payload)

    parts = [
        f"status={status_code if status_code is not None else 'unknown'}",
        f"content_type={content_type}",
        f"content_length={content_length if content_length is not None else 'unknown'}",
    ]
    if provider_code:
        parts.append(f"provider_code={provider_code}")
    return " ".join(parts)


def summarize_http_error_response(response: Any) -> str:
    """Summarize an HTTP failure using metadata and a constrained provider code."""
    raw_content_type = ""
    metadata_state: str | None = None
    headers = getattr(response, "headers", None)
    header_get = getattr(headers, "get", None)
    if not callable(header_get):
        # A response-like test double or partial transport object may omit the
        # optional metadata mapping. Keep the summary usable without recursively
        # logging from this logging helper.
        metadata_state = "content_type_unavailable"
    else:
        raw_content_type = header_get("content-type") or ""
    try:
        content_length: int | None = len(response.content)
    except Exception:
        content_length = None
    normalized_type = str(raw_content_type).split(";", 1)[0].strip().lower()
    try:
        payload = response.json() if normalized_type.endswith("/json") or normalized_type.endswith("+json") else None
    except Exception:
        payload = None
    summary = summarize_http_error_metadata(
        status_code=getattr(response, "status_code", None),
        content_type=raw_content_type,
        content_length=content_length,
        payload=payload,
    )
    if metadata_state:
        summary = f"{summary} metadata_state={metadata_state}"
    return summary


LOG_CORRELATION_FIELDS = (
    "request_id",
    "response_id",
    "openai_response_id",
    "execution_id",
    "session_id",
    "ai_instance_id",
    "user_id",
    "turn_id",
    "provider",
    "model",
    "response_status",
)
_log_correlation_context: ContextVar[dict[str, str]] = ContextVar(
    "kait_log_correlation_context",
    default={},
)


def _normalize_log_correlation_value(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def get_log_correlation_context() -> dict[str, str]:
    """Return a copy of the current async-safe structured log context."""

    return dict(_log_correlation_context.get())


def bind_log_correlation_context(*, replace: bool = False, **fields: Any) -> Token:
    """Bind structured correlation fields until reset.

    Nested provider/tool scopes overlay their parent execution identity. A new
    root execution must pass ``replace=True`` so stale caller identity cannot
    leak into the new execution when one of its canonical fields is absent.
    """

    current = {} if replace else dict(_log_correlation_context.get())
    for field_name, raw_value in fields.items():
        if field_name not in LOG_CORRELATION_FIELDS:
            raise ValueError(f"Unsupported log correlation field: {field_name}")
        normalized = _normalize_log_correlation_value(raw_value)
        if normalized is not None:
            current[field_name] = normalized
    return _log_correlation_context.set(current)


def reset_log_correlation_context(token: Token) -> None:
    """Restore the exact correlation context that preceded one bind call.

    Cleanup here must never fail a turn. A bind/reset pair can span ``yield``
    points in an async generator, and the generator may be resumed — or closed —
    from a different asyncio context than the one that bound the token.
    Cancellation does exactly that: ``aclose()``/``athrow()`` are driven from the
    canceller's task, so the ``finally`` runs against a foreign context and
    ``ContextVar.reset`` raises ``ValueError``.

    That is logging-scope bookkeeping, not execution state. Letting it propagate
    converts a cancelled turn into a hard node failure whose message names a
    ContextVar token instead of the real cause, which is actively misleading.
    The foreign context is discarded with its task, so skipping the reset leaks
    no correlation fields into unrelated work.
    """

    try:
        _log_correlation_context.reset(token)
    except ValueError:
        logging.getLogger(__name__).debug(
            "[LogCorrelation] reset skipped: token was bound in a different context",
            exc_info=True,
        )


def enrich_log_record_with_correlation_context(record: logging.LogRecord) -> logging.LogRecord:
    """Fill only absent LogRecord fields, preserving explicit LoggerAdapter extras."""

    if not _normalize_log_correlation_value(getattr(record, "model", None)):
        legacy_model = _normalize_log_correlation_value(getattr(record, "model_name", None))
        if legacy_model:
            setattr(record, "model", legacy_model)

    for field_name, value in _log_correlation_context.get().items():
        existing = getattr(record, field_name, None)
        if existing is None or existing == "":
            setattr(record, field_name, value)
    return record


class JsonFormatter(logging.Formatter):
    """Custom JSON log formatter."""

    def format(self, record):
        enrich_log_record_with_correlation_context(record)
        log_record = {
            # Avoid datetime.utcfromtimestamp() (deprecated) to prevent warning recursion when captureWarnings is enabled.
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        # Add extra fields from LoggerAdapter
        if hasattr(record, "session_id"):
            log_record["session_id"] = mask_identifier(record.session_id)
        if hasattr(record, "ai_instance_id"):
            log_record["ai_instance_id"] = mask_identifier(record.ai_instance_id)
        if hasattr(record, "user_id"):
            log_record["user_id"] = mask_identifier(record.user_id)
        if hasattr(record, "execution_id"):
            log_record["execution_id"] = mask_identifier(record.execution_id)
        if hasattr(record, "turn_id"):
            log_record["turn_id"] = mask_identifier(record.turn_id)
        if hasattr(record, "provider"):
            log_record["provider"] = str(record.provider)
        if hasattr(record, "model"):
            log_record["model"] = str(record.model)

        return json.dumps(log_record, ensure_ascii=False)


def get_logger(name: str) -> logging.Logger:
    """Return a logger; handler/level management is delegated to logging_config."""
    logger = logging.getLogger(name)
    return logger


class KAITLogger(logging.Logger):
    """Placeholder for custom logger class."""

    pass


default_logger = get_logger("kait_os_main")

# --- New Context Logger Function ---


def get_context_logger(
    logger_name: str,
    session_id: str | UUID | None = None,
    ai_instance_id: str | UUID | None = None,
    user_id: str | UUID | None = None,
) -> logging.LoggerAdapter:
    """
    Returns a LoggerAdapter that includes request context (e.g., IDs).
    This ensures that all log messages automatically contain tracking information.
    """
    logger = get_logger(logger_name)  # Use the reconstructed get_logger

    extra_context = {
        "session_id": str(session_id) if session_id else None,
        "ai_instance_id": str(ai_instance_id) if ai_instance_id else None,
        "user_id": str(user_id) if user_id else None,
    }

    extra_context = {k: v for k, v in extra_context.items() if v is not None}

    return logging.LoggerAdapter(logger, extra_context)
