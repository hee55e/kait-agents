from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from uuid import UUID

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver

CONNECTOR_ID = "xbrush"
TOKEN_ENV = "XBRUSH_PUBLIC_API_KEY"
DEFAULT_BASE_URL = "https://api.xbrush.ai/v1"
MAX_RETRY_AFTER_SECONDS = 60.0


@dataclass(slots=True)
class XBrushAPIError(RuntimeError):
    message: str
    status_code: int = 502
    provider_code: str = "XBRUSH_PROVIDER_ERROR"
    detail: Any = None
    retryable: bool = False
    retry_after_seconds: float | None = None

    def __str__(self) -> str:
        return self.message

    def public_detail(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "provider": CONNECTOR_ID,
            "provider_code": self.provider_code,
            "retryable": self.retryable,
        }
        if self.detail not in (None, "", {}, []):
            payload["provider_detail"] = self.detail
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        return payload


def _context_value(context: dict[str, Any] | None, *keys: str) -> Any:
    if not isinstance(context, dict):
        return None
    for key in keys:
        value = context.get(key)
        if value not in (None, ""):
            return value
    from kait_os_main.tools.tool_context import get_tool_execution_context

    ambient = get_tool_execution_context()
    if isinstance(ambient, dict):
        for key in keys:
            value = ambient.get(key)
            if value not in (None, ""):
                return value
    return None


def _coerce_user_uuid(value: Any) -> UUID | None:
    candidate = getattr(value, "user_id", value)
    try:
        return UUID(str(candidate))
    except Exception:
        return None


def _cached_env_value(context: dict[str, Any] | None, key: str) -> str | None:
    resolved_key = key
    resolved_key = env_resolver._resolve_runtime_env_key(key)
    cache = _context_value(context, "_user_env_cache")
    if not isinstance(cache, dict):
        return None
    value = cache.get(resolved_key)
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


async def resolve_api_key(context: dict[str, Any] | None) -> str | None:

    cached_token = _cached_env_value(context, TOKEN_ENV)
    if cached_token:
        return cached_token
    db = _context_value(context, "db")
    user_id = _coerce_user_uuid(_context_value(context, "user", "user_id", "owner_user_id"))
    if db is not None and user_id is not None:
        try:
            from kait_os_main.services.connector_handlers import connector_registry

            token = await connector_registry.get_runtime_access_token(
                db=db,
                user_id=user_id,
                connector_id=CONNECTOR_ID,
                requested_env_key=TOKEN_ENV,
            )
            if token:
                return str(token).strip()
        except Exception as exc:
            raise XBrushAPIError(
                message="XBRUSH Public API connector token lookup failed",
                status_code=502,
                provider_code="CREDENTIAL_LOOKUP_FAILED",
                detail={"source": "connector_registry", "error_type": type(exc).__name__},
                retryable=True,
            ) from exc
    try:
        token = await env_resolver.get(key=TOKEN_ENV, user_id=user_id, db=db)
        if token:
            return str(token).strip()
    except Exception as exc:
        raise XBrushAPIError(
            message="XBRUSH Public API environment token lookup failed",
            status_code=502,
            provider_code="CREDENTIAL_LOOKUP_FAILED",
            detail={"source": "env_resolver", "error_type": type(exc).__name__},
            retryable=True,
        ) from exc
    # Intentionally no XBRUSH_API_KEY fallback: that key belongs to the incompatible
    # legacy api.xbrush.run MCP surface.
    token = os.environ.get(TOKEN_ENV)
    return token.strip() if token else None


def _retry_after_seconds(headers: Any) -> float | None:
    raw = None
    try:
        raw = headers.get("Retry-After")
    except Exception:
        return None
    if raw in (None, ""):
        return None
    try:
        seconds = float(str(raw).strip())
    except ValueError:
        try:
            from datetime import datetime, timezone

            target = parsedate_to_datetime(str(raw))
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            seconds = (target - datetime.now(timezone.utc)).total_seconds()
        except Exception:
            return None
    return max(0.0, min(float(seconds), MAX_RETRY_AFTER_SECONDS))


def _decode_body(response: Any) -> Any:
    if getattr(response, "status_code", 0) == 204 or not getattr(response, "content", b""):
        return None
    try:
        return response.json()
    except Exception:
        text = str(getattr(response, "text", "") or "")
        return {"message": text[:2000]} if text else None


def _provider_error(response: Any, payload: Any) -> XBrushAPIError:
    status_code = int(getattr(response, "status_code", 502) or 502)
    provider_code = "HTTP_STATUS_ERROR"
    detail: Any = None
    message = f"XBRUSH Public API request failed with HTTP {status_code}"
    if isinstance(payload, dict):
        raw_code = payload.get("error") or payload.get("code")
        if isinstance(raw_code, str) and raw_code.strip():
            provider_code = raw_code.strip()
        detail = payload.get("detail")
        raw_message = payload.get("message")
        if isinstance(raw_message, str) and raw_message.strip():
            message = raw_message.strip()
        elif provider_code:
            message = f"XBRUSH Public API error: {provider_code}"
    retry_after = _retry_after_seconds(getattr(response, "headers", {}))
    retryable = status_code in {429, 500, 502, 503, 504} and provider_code not in {
        "INVALID_API_KEY",
        "API_KEY_REVOKED",
        "IDEMPOTENCY_CONFLICT",
        "NOT_ENOUGH_POINT",
    }
    return XBrushAPIError(
        message=message,
        status_code=status_code,
        provider_code=provider_code,
        detail=detail,
        retryable=retryable,
        retry_after_seconds=retry_after,
    )


class XBrushPublicAPIClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 60.0,
    ) -> None:
        normalized_base = str(base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if normalized_base != DEFAULT_BASE_URL:
            raise ValueError("XBRUSH Public API base_url override is not allowed")
        self.api_key = str(api_key or "").strip() or None
        self.base_url = normalized_base
        self.timeout_seconds = max(1.0, min(float(timeout_seconds), 300.0))

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_payload: dict[str, Any] | None = None,
        auth_required: bool = True,
        idempotency_key: str | None = None,
        retry_safe: bool = False,
        max_attempts: int = 1,
    ) -> Any:
        if auth_required and not self.api_key:
            raise XBrushAPIError(
                message=f"{TOKEN_ENV} is not configured for XBRUSH Public API",
                status_code=401,
                provider_code="MISSING_API_KEY",
                retryable=False,
            )
        attempts = max(1, min(int(max_attempts), 4)) if retry_safe else 1
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if idempotency_key:
            key = str(idempotency_key).strip()
            if not key or len(key) > 128:
                raise XBrushAPIError(
                    message="Idempotency-Key must contain 1..128 characters",
                    status_code=400,
                    provider_code="INVALID_IDEMPOTENCY_KEY",
                )
            headers["Idempotency-Key"] = key
        url = f"{self.base_url}/{str(path or '').lstrip('/')}"

        last_transport_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                    response = await client.request(
                        method=str(method).upper(),
                        url=url,
                        headers=headers,
                        json=json_payload,
                    )
            except httpx.RequestError as exc:
                last_transport_error = exc
                if attempt >= attempts:
                    break
                await asyncio.sleep(min(0.25 * attempt, 1.0))
                continue

            payload = _decode_body(response)
            if int(response.status_code) < 400:
                return payload
            error = _provider_error(response, payload)
            if not (retry_safe and error.retryable and attempt < attempts):
                raise error
            await asyncio.sleep(error.retry_after_seconds if error.retry_after_seconds is not None else min(0.5 * attempt, 2.0))

        raise XBrushAPIError(
            message=f"XBRUSH Public API transport failed: {type(last_transport_error).__name__ if last_transport_error else 'unknown'}",
            status_code=502,
            provider_code="TRANSPORT_ERROR",
            retryable=True,
        )


__all__ = [
    "CONNECTOR_ID",
    "DEFAULT_BASE_URL",
    "TOKEN_ENV",
    "XBrushAPIError",
    "XBrushPublicAPIClient",
    "resolve_api_key",
]
