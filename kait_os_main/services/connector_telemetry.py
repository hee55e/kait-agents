"""Connector health/error taxonomy and secret-safe telemetry helpers.

This module owns vocabulary and redaction only. Export/storage remains with the
application logging/metrics layer, avoiding a second telemetry pipeline.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Mapping


class ConnectorErrorCategory(StrEnum):
    CONFIG_ERROR = "config_error"
    AUTH_REQUIRED = "auth_required"
    AUTH_EXPIRED = "auth_expired"
    PERMISSION_DENIED = "permission_denied"
    RATE_LIMITED = "rate_limited"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    TEMPLATE_ERROR = "template_error"
    TRANSPORT_ERROR = "transport_error"
    TOOL_SCHEMA_DRIFT = "tool_schema_drift"
    INTERNAL_ERROR = "internal_error"


class ProviderHealthStatus(StrEnum):
    NOT_CHECKED = "not_checked"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"
    ERROR = "error"


_SENSITIVE_KEY_PARTS = (
    "authorization",
    "access_token",
    "refresh_token",
    "api_key",
    "secret",
    "password",
    "credential",
    "cookie",
)


def redact_connector_telemetry(value: Any) -> Any:
    """Recursively redact secret-bearing fields before logging or metrics tags."""
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key).strip().lower()
            if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS):
                redacted[str(key)] = "***REDACTED***"
            else:
                redacted[str(key)] = redact_connector_telemetry(item)
        return redacted
    if isinstance(value, list):
        return [redact_connector_telemetry(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_connector_telemetry(item) for item in value)
    return value


def build_provider_health(
    *,
    status: ProviderHealthStatus | str = ProviderHealthStatus.NOT_CHECKED,
    checked_at: str | None = None,
    latency_ms: int | None = None,
    provider_status_code: int | None = None,
    error_category: ConnectorErrorCategory | str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Build a stable provider-health projection without performing network I/O."""
    payload: dict[str, Any] = {
        "status": str(status),
        "checked_at": checked_at,
        "latency_ms": latency_ms,
        "provider_status_code": provider_status_code,
        "error_category": str(error_category) if error_category is not None else None,
        "message": message,
    }
    return redact_connector_telemetry(payload)


def build_connector_telemetry_event(
    *,
    connector_id: str,
    operation: str,
    connector_type: str | None = None,
    connector_instance_id: str | None = None,
    auth_mode: str | None = None,
    tool_name: str | None = None,
    latency_ms: int | None = None,
    retry_count: int = 0,
    provider_status_code: int | None = None,
    error_category: ConnectorErrorCategory | str | None = None,
    correlation_id: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "connector_id": connector_id,
        "connector_instance_id": connector_instance_id,
        "connector_type": connector_type,
        "operation": operation,
        "auth_mode": auth_mode,
        "tool_name": tool_name,
        "latency_ms": latency_ms,
        "retry_count": max(int(retry_count), 0),
        "provider_status_code": provider_status_code,
        "error_category": str(error_category) if error_category is not None else None,
        "correlation_id": correlation_id,
    }
    if extra:
        payload["extra"] = dict(extra)
    return redact_connector_telemetry(payload)
