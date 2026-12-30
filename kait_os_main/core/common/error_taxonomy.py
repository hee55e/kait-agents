"""Shared typed error taxonomy for runtime diagnostics.

This module is the narrow SSOT for classifying heterogeneous Python/runtime
errors into stable categories that can be logged, traced, and serialized without
requiring every call site to invent its own string markers.
"""

from __future__ import annotations

import asyncio
import errno
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any


class ErrorCategory(str, Enum):
    """Stable runtime error categories used by diagnostics and payloads."""

    VALIDATION = "validation"
    TYPE_CHECK = "type_check"
    TIMEOUT = "timeout"
    CANCELLATION = "cancellation"
    PERMISSION = "permission"
    RESOURCE = "resource"
    CONFIGURATION = "configuration"
    CONCURRENCY = "concurrency"
    DATABASE = "database"
    NETWORK = "network"
    PROVIDER = "provider"
    SERIALIZATION = "serialization"
    UNKNOWN = "unknown"


class ErrorSeverity(str, Enum):
    """Coarse severity for logging/projection decisions."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass(frozen=True)
class ErrorClassification:
    """Typed classification result for an arbitrary error value."""

    category: ErrorCategory
    error_type: str
    severity: ErrorSeverity = ErrorSeverity.ERROR
    recoverable: bool | None = None
    code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error_category": self.category.value,
            "error_type": self.error_type,
            "severity": self.severity.value,
        }
        if self.recoverable is not None:
            payload["recoverable"] = self.recoverable
        if self.code:
            payload["classification_code"] = self.code
        return payload


_TIMEOUT_NAMES = ("timeout", "timedout", "timeouterror")
_CANCELLATION_NAMES = ("cancelled", "canceled", "cancellation", "cancel_requested", "user_cancelled")
_CONCURRENCY_NAMES = ("deadlock", "locktimeout", "wouldblock", "concurrency", "invalidstate")
_DATABASE_NAMES = (
    "sqlalchemy",
    "asyncpg",
    "psycopg",
    "dbapi",
    "database",
    "integrityerror",
    "operationalerror",
)
_PROVIDER_NAMES = ("openai", "anthropic", "google", "gemini", "vertex", "deepseek", "grok", "kimi")
_SERIALIZATION_NAMES = ("json", "yaml", "decode", "encode", "serialization", "deserialization")
_CONFIGURATION_NAMES = ("config", "configuration", "environment", "env", "missing")
_VALIDATION_NAMES = ("validation", "schema", "invalid", "malformed")
_NETWORK_NAMES = ("connection", "network", "socket", "http", "transport", "ssl", "tls")


_EXCEPTION_ERRNO_CATEGORY: dict[int, ErrorCategory] = {
    errno.EACCES: ErrorCategory.PERMISSION,
    errno.EPERM: ErrorCategory.PERMISSION,
    errno.ENOENT: ErrorCategory.RESOURCE,
    errno.ENOTDIR: ErrorCategory.RESOURCE,
    errno.EISDIR: ErrorCategory.RESOURCE,
    errno.ETIMEDOUT: ErrorCategory.TIMEOUT,
    errno.ECONNRESET: ErrorCategory.NETWORK,
    errno.ECONNREFUSED: ErrorCategory.NETWORK,
    errno.ECONNABORTED: ErrorCategory.NETWORK,
    errno.ENETDOWN: ErrorCategory.NETWORK,
    errno.ENETUNREACH: ErrorCategory.NETWORK,
    errno.EHOSTUNREACH: ErrorCategory.NETWORK,
    errno.EPIPE: ErrorCategory.NETWORK,
}


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    queue: list[BaseException] = [exc]
    result: list[BaseException] = []
    seen: set[int] = set()
    while queue:
        current = queue.pop(0)
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        result.append(current)
        for attr_name in ("orig", "__cause__", "__context__"):
            nested = getattr(current, attr_name, None)
            if isinstance(nested, BaseException):
                queue.append(nested)
    return result


def exception_chain(exc: BaseException) -> list[BaseException]:
    """Every exception reachable through orig/__cause__/__context__, outermost first."""
    return _iter_exception_chain(exc)


def _exception_fingerprint(exc: BaseException) -> str:
    parts: list[str] = []
    for item in _iter_exception_chain(exc):
        item_type = type(item)
        parts.append(item_type.__name__)
        parts.append(item_type.__module__)
        try:
            text = str(item)
        except Exception:
            text = ""
        if text:
            parts.append(text)
        sqlstate = getattr(item, "sqlstate", None) or getattr(item, "pgcode", None)
        if sqlstate:
            parts.append(str(sqlstate))
    return " ".join(parts).lower()


def _contains_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _code_from_exception(exc: BaseException) -> str | None:
    for item in _iter_exception_chain(exc):
        code = (
            getattr(item, "code", None)
            or getattr(item, "error_code", None)
            or getattr(item, "sqlstate", None)
            or getattr(item, "pgcode", None)
        )
        if code:
            return str(code)
    return None


def classify_exception(exc: BaseException) -> ErrorClassification:
    """Classify an exception into a stable runtime taxonomy."""

    chain = _iter_exception_chain(exc)
    fingerprint = _exception_fingerprint(exc)
    error_type = type(exc).__name__
    code = _code_from_exception(exc)

    for item in chain:
        item_errno = getattr(item, "errno", None)
        if isinstance(item_errno, int) and item_errno in _EXCEPTION_ERRNO_CATEGORY:
            category = _EXCEPTION_ERRNO_CATEGORY[item_errno]
            return _classification_for(category, error_type=error_type, code=code)

    if isinstance(exc, asyncio.CancelledError) or "cancellederror" in fingerprint:
        return ErrorClassification(
            category=ErrorCategory.CANCELLATION,
            error_type=error_type,
            severity=ErrorSeverity.INFO,
            recoverable=True,
            code=code,
        )
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or _contains_any(fingerprint, _TIMEOUT_NAMES):
        return _classification_for(ErrorCategory.TIMEOUT, error_type=error_type, code=code)
    if isinstance(exc, PermissionError):
        return _classification_for(ErrorCategory.PERMISSION, error_type=error_type, code=code)
    if isinstance(exc, (FileNotFoundError, IsADirectoryError, NotADirectoryError)):
        return _classification_for(ErrorCategory.RESOURCE, error_type=error_type, code=code)
    if isinstance(exc, TypeError):
        return _classification_for(ErrorCategory.TYPE_CHECK, error_type=error_type, code=code)
    if isinstance(exc, (ValueError, KeyError, AssertionError)):
        return _classification_for(ErrorCategory.VALIDATION, error_type=error_type, code=code)
    if isinstance(exc, (ConnectionError, BrokenPipeError, EOFError)):
        return _classification_for(ErrorCategory.NETWORK, error_type=error_type, code=code)
    if isinstance(exc, (UnicodeDecodeError, UnicodeEncodeError)) or _contains_any(
        fingerprint, _SERIALIZATION_NAMES
    ):
        return _classification_for(ErrorCategory.SERIALIZATION, error_type=error_type, code=code)
    if code in {"40P01", "55P03"} or _contains_any(fingerprint, _CONCURRENCY_NAMES):
        return _classification_for(ErrorCategory.CONCURRENCY, error_type=error_type, code=code)
    if _contains_any(fingerprint, _DATABASE_NAMES) or code == "25P02":
        return _classification_for(ErrorCategory.DATABASE, error_type=error_type, code=code)
    if _contains_any(fingerprint, _NETWORK_NAMES):
        return _classification_for(ErrorCategory.NETWORK, error_type=error_type, code=code)
    if _contains_any(fingerprint, _PROVIDER_NAMES):
        return _classification_for(ErrorCategory.PROVIDER, error_type=error_type, code=code)
    if _contains_any(fingerprint, _CONFIGURATION_NAMES):
        return _classification_for(ErrorCategory.CONFIGURATION, error_type=error_type, code=code)
    if _contains_any(fingerprint, _VALIDATION_NAMES):
        return _classification_for(ErrorCategory.VALIDATION, error_type=error_type, code=code)

    return ErrorClassification(
        category=ErrorCategory.UNKNOWN,
        error_type=error_type,
        severity=ErrorSeverity.ERROR,
        recoverable=None,
        code=code,
    )


def _provider_code_from_mapping(value: Mapping[str, Any]) -> str | None:
    for key in ("provider_error_code", "classification_code"):
        candidate = value.get(key)
        if candidate not in (None, ""):
            return str(candidate)
    provider_raw_error = value.get("provider_raw_error")
    if isinstance(provider_raw_error, Mapping):
        for key in ("code", "error_code", "type"):
            candidate = provider_raw_error.get(key)
            if candidate not in (None, ""):
                return str(candidate)
    return None


def classify_error_value(value: Any) -> ErrorClassification:
    """Classify exception/dict/string error values without raising."""

    if isinstance(value, BaseException):
        return classify_exception(value)
    if isinstance(value, Mapping):
        category = _category_from_mapping(value)
        provider_code = _provider_code_from_mapping(value)
        error_type = str(
            value.get("error_type")
            or value.get("exception_type")
            or value.get("type")
            or value.get("code")
            or value.get("error_code")
            or provider_code
            or "error"
        )
        code = value.get("code") or value.get("error_code") or provider_code
        recoverable = value.get("recoverable") if isinstance(value.get("recoverable"), bool) else None
        return _classification_for(
            category,
            error_type=error_type,
            code=str(code) if code is not None else None,
            recoverable=recoverable,
        )
    text = str(value or "").lower()
    if _contains_any(text, _TIMEOUT_NAMES):
        return _classification_for(ErrorCategory.TIMEOUT, error_type="error")
    if _contains_any(text, _CANCELLATION_NAMES):
        return _classification_for(ErrorCategory.CANCELLATION, error_type="error")
    if _contains_any(text, _CONCURRENCY_NAMES):
        return _classification_for(ErrorCategory.CONCURRENCY, error_type="error")
    if _contains_any(text, _NETWORK_NAMES):
        return _classification_for(ErrorCategory.NETWORK, error_type="error")
    if _contains_any(text, _VALIDATION_NAMES):
        return _classification_for(ErrorCategory.VALIDATION, error_type="error")
    return ErrorClassification(category=ErrorCategory.UNKNOWN, error_type="error")


def _category_from_mapping(value: Mapping[str, Any]) -> ErrorCategory:
    raw_category = value.get("error_category") or value.get("category")
    if raw_category:
        try:
            return ErrorCategory(str(raw_category).strip().lower())
        except ValueError:
            pass


    if value.get("provider_error_code") not in (None, "") or isinstance(
        value.get("provider_raw_error"), Mapping
    ):
        return ErrorCategory.PROVIDER

    provider_code = _provider_code_from_mapping(value)
    joined = " ".join(
        [
            *(
                str(value.get(key) or "")
                for key in (
                    "code",
                    "error_code",
                    "provider_error_code",
                    "message",
                    "error",
                    "detail",
                    "reason",
                    "error_type",
                )
            ),
            str(provider_code or ""),
        ]
    ).lower()
    if _contains_any(joined, _TIMEOUT_NAMES):
        return ErrorCategory.TIMEOUT
    if _contains_any(joined, _CANCELLATION_NAMES):
        return ErrorCategory.CANCELLATION
    if _contains_any(joined, _CONCURRENCY_NAMES):
        return ErrorCategory.CONCURRENCY
    if _contains_any(joined, _DATABASE_NAMES):
        return ErrorCategory.DATABASE
    if _contains_any(joined, _NETWORK_NAMES):
        return ErrorCategory.NETWORK
    if _contains_any(joined, _PROVIDER_NAMES):
        return ErrorCategory.PROVIDER
    if _contains_any(joined, _CONFIGURATION_NAMES):
        return ErrorCategory.CONFIGURATION
    if _contains_any(joined, _VALIDATION_NAMES):
        return ErrorCategory.VALIDATION
    return ErrorCategory.UNKNOWN


def _classification_for(
    category: ErrorCategory,
    *,
    error_type: str,
    code: str | None = None,
    recoverable: bool | None = None,
) -> ErrorClassification:
    recoverable_by_category: dict[ErrorCategory, bool | None] = {
        ErrorCategory.VALIDATION: False,
        ErrorCategory.TYPE_CHECK: False,
        ErrorCategory.TIMEOUT: True,
        ErrorCategory.CANCELLATION: True,
        ErrorCategory.PERMISSION: False,
        ErrorCategory.RESOURCE: False,
        ErrorCategory.CONFIGURATION: False,
        ErrorCategory.CONCURRENCY: True,
        ErrorCategory.DATABASE: True,
        ErrorCategory.NETWORK: True,
        ErrorCategory.PROVIDER: True,
        ErrorCategory.SERIALIZATION: False,
        ErrorCategory.UNKNOWN: None,
    }
    severity_by_category: dict[ErrorCategory, ErrorSeverity] = {
        ErrorCategory.CANCELLATION: ErrorSeverity.INFO,
        ErrorCategory.TIMEOUT: ErrorSeverity.WARNING,
        ErrorCategory.CONCURRENCY: ErrorSeverity.WARNING,
        ErrorCategory.NETWORK: ErrorSeverity.WARNING,
        ErrorCategory.PROVIDER: ErrorSeverity.WARNING,
        ErrorCategory.UNKNOWN: ErrorSeverity.ERROR,
    }
    return ErrorClassification(
        category=category,
        error_type=str(error_type or "error"),
        severity=severity_by_category.get(category, ErrorSeverity.ERROR),
        recoverable=recoverable if recoverable is not None else recoverable_by_category.get(category),
        code=code,
    )


__all__ = [
    "ErrorCategory",
    "ErrorSeverity",
    "ErrorClassification",
    "classify_exception",
    "classify_error_value",
]
