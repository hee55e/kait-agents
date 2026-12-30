from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from kait_os_main.core.common.payload_sanitizer import redact_sensitive_payload
from kait_os_main.utils.logger import redact_sensitive_text

CONNECTOR_ID = "gmail"
TOKEN_ENV = "GMAIL_ACCESS_TOKEN"
DEFAULT_BASE_URL = "https://gmail.googleapis.com/gmail/v1"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 256 * 1024
MAX_RETRY_AFTER_SECONDS = 60.0
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_AMBIGUOUS_MUTATION_STATUS_CODES = {500, 502, 503, 504}


@dataclass(slots=True)
class GmailAPIError(RuntimeError):
    message: str
    status_code: int = 502
    provider_code: str = "GMAIL_PROVIDER_ERROR"
    detail: Any = None
    retryable: bool = False
    retry_after_seconds: float | None = None
    outcome_unknown: bool = False

    def __str__(self) -> str:
        return _safe_provider_text(self.message, max_chars=1000)

    def public_detail(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "provider": CONNECTOR_ID,
            "provider_code": _safe_provider_text(self.provider_code, max_chars=120),
            "retryable": self.retryable,
            "outcome_unknown": self.outcome_unknown,
        }
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        if self.detail not in (None, "", {}, []):
            payload["provider_detail"] = _bounded_json_value(self.detail)
        return payload


def _context_value(context: dict[str, Any] | None, *keys: str) -> Any:
    if isinstance(context, dict):
        for key in keys:
            value = context.get(key)
            if value not in (None, ""):
                return value
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        ambient = get_tool_execution_context()
    except Exception:
        ambient = None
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


async def resolve_access_token(context: dict[str, Any] | None) -> str | None:
    """Resolve Gmail access only through the canonical user connector owner."""
    db = _context_value(context, "db")
    user_id = _coerce_user_uuid(_context_value(context, "user", "user_id", "owner_user_id"))
    if db is None or user_id is None:
        return None

    try:
        from kait_os_main.services.connector_handlers import connector_registry

        token = await connector_registry.get_runtime_access_token(
            db=db,
            user_id=user_id,
            connector_id=CONNECTOR_ID,
            requested_env_key=TOKEN_ENV,
        )
    except Exception as exc:
        raise GmailAPIError(
            message=f"Gmail connector token lookup failed: {type(exc).__name__}",
            status_code=503,
            provider_code="TOKEN_LOOKUP_FAILED",
        ) from None

    if token in (None, ""):
        return None
    normalized = str(token).strip()
    return normalized or None


def quote_path_segment(value: Any, *, field: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        raise ValueError(f"{field} is required")
    if len(candidate) > 1024 or candidate in {".", ".."}:
        raise ValueError(f"{field} is not a safe provider identifier")
    if any(ord(character) < 32 or ord(character) == 127 for character in candidate):
        raise ValueError(f"{field} contains control characters")
    return quote(candidate, safe="")


def _retry_after_seconds(headers: Any) -> float | None:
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
            from datetime import UTC, datetime

            target = parsedate_to_datetime(str(raw))
            if target.tzinfo is None:
                target = target.replace(tzinfo=UTC)
            seconds = (target - datetime.now(UTC)).total_seconds()
        except Exception:
            return None
    return max(0.0, min(float(seconds), MAX_RETRY_AFTER_SECONDS))


def _safe_provider_text(value: Any, *, max_chars: int) -> str:
    return redact_sensitive_text(str(value or "").strip())[:max_chars]


def _bounded_json_value(value: Any, *, max_chars: int = 4000) -> Any:
    sanitized = redact_sensitive_payload(value)

    def _bound(item: Any) -> Any:
        if isinstance(item, dict):
            result: dict[str, Any] = {}
            for key, nested in list(item.items())[:30]:
                result[str(key)[:100]] = _bound(nested)
            return result
        if isinstance(item, list):
            return [_bound(nested) for nested in item[:30]]
        if isinstance(item, tuple):
            return [_bound(nested) for nested in item[:30]]
        if isinstance(item, str):
            return item[:max_chars]
        if isinstance(item, (int, float, bool)) or item is None:
            return item
        return str(type(item).__name__)

    return _bound(sanitized)


def _response_outcome_unknown(
    status_code: int,
    *,
    mutation_outcome_unknown: bool,
) -> bool:
    return bool(
        mutation_outcome_unknown
        and (status_code < 400 or status_code in _AMBIGUOUS_MUTATION_STATUS_CODES)
    )


def _declared_content_length(response: httpx.Response) -> int | None:
    raw = response.headers.get("Content-Length")
    if raw in (None, ""):
        return None
    try:
        parsed = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


async def _close_response_best_effort(response: httpx.Response) -> None:
    """Release a response without replacing the already-determined semantic outcome."""
    try:
        await response.aclose()
    except Exception:
        return


def _response_too_large_error(
    response: httpx.Response,
    *,
    limit: int,
    declared_content_length: int | None,
    mutation_outcome_unknown: bool,
) -> GmailAPIError:
    detail: dict[str, Any] = {
        "response_status": int(response.status_code or 0),
        "limit_bytes": limit,
    }
    if declared_content_length is not None:
        detail["declared_content_length"] = declared_content_length
    return GmailAPIError(
        message="Gmail API response exceeded the KAIT response-size limit",
        status_code=502,
        provider_code="RESPONSE_TOO_LARGE",
        detail=detail,
        outcome_unknown=_response_outcome_unknown(
            int(response.status_code or 0),
            mutation_outcome_unknown=mutation_outcome_unknown,
        ),
    )


async def _read_response_content(
    response: httpx.Response,
    *,
    mutation_outcome_unknown: bool,
) -> bytes:
    limit = MAX_ERROR_BODY_BYTES if response.status_code >= 400 else MAX_RESPONSE_BYTES
    declared_content_length = _declared_content_length(response)
    if declared_content_length is not None and declared_content_length > limit:
        await _close_response_best_effort(response)
        raise _response_too_large_error(
            response,
            limit=limit,
            declared_content_length=declared_content_length,
            mutation_outcome_unknown=mutation_outcome_unknown,
        )

    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            if not chunk:
                continue
            total += len(chunk)
            if total > limit:
                await _close_response_best_effort(response)
                raise _response_too_large_error(
                    response,
                    limit=limit,
                    declared_content_length=declared_content_length,
                    mutation_outcome_unknown=mutation_outcome_unknown,
                )
            chunks.append(chunk)
    except GmailAPIError:
        raise
    except Exception as exc:
        await _close_response_best_effort(response)
        outcome_unknown = _response_outcome_unknown(
            int(response.status_code or 0),
            mutation_outcome_unknown=mutation_outcome_unknown,
        )
        raise GmailAPIError(
            message=f"Gmail API response stream failed: {type(exc).__name__}",
            status_code=502,
            provider_code="RESPONSE_READ_ERROR",
            detail={"response_status": int(response.status_code or 0)},
            retryable=False,
            outcome_unknown=outcome_unknown,
        ) from None
    return b"".join(chunks)


def _decode_response(response: httpx.Response, content: bytes) -> Any:
    if response.status_code == 204 or not content:
        return None
    try:
        return json.loads(content)
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        encoding = response.encoding or "utf-8"
        text = content.decode(encoding, errors="replace")[:4000]
        return {"message": text} if text else None


def _provider_error(
    response: httpx.Response,
    payload: Any,
    *,
    mutation_outcome_unknown: bool = False,
) -> GmailAPIError:
    status_code = int(response.status_code or 502)
    provider_code = "HTTP_STATUS_ERROR"
    message = f"Gmail API request failed with HTTP {status_code}"
    detail: Any = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            raw_code = error.get("status") or error.get("code")
            raw_message = error.get("message")
            if raw_code not in (None, ""):
                provider_code = _safe_provider_text(raw_code, max_chars=120)
            if isinstance(raw_message, str) and raw_message.strip():
                message = _safe_provider_text(raw_message, max_chars=1000)
            detail = _bounded_json_value(
                {
                    key: error.get(key)
                    for key in ("code", "status", "message", "errors", "details")
                    if key in error
                }
            )
        else:
            raw_message = payload.get("message")
            if isinstance(raw_message, str) and raw_message.strip():
                message = _safe_provider_text(raw_message, max_chars=1000)
            detail = _bounded_json_value(payload)
    retry_after = _retry_after_seconds(response.headers)
    outcome_unknown = bool(
        mutation_outcome_unknown and status_code in _AMBIGUOUS_MUTATION_STATUS_CODES
    )
    return GmailAPIError(
        message=message,
        status_code=status_code,
        provider_code=provider_code,
        detail=detail,
        retryable=status_code in _RETRYABLE_STATUS_CODES and not outcome_unknown,
        retry_after_seconds=retry_after,
        outcome_unknown=outcome_unknown,
    )


class GmailAPIClient:
    def __init__(
        self,
        *,
        access_token: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        normalized_base = str(base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if normalized_base != DEFAULT_BASE_URL:
            raise ValueError("Gmail API base_url override is not allowed")
        token = str(access_token or "").strip()
        if not token:
            raise GmailAPIError(
                message=f"{TOKEN_ENV} is not configured for Gmail",
                status_code=401,
                provider_code="MISSING_ACCESS_TOKEN",
            )
        self.access_token = token
        self.base_url = normalized_base
        self.timeout_seconds = max(1.0, min(float(timeout_seconds), 120.0))
        self.transport = transport

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_payload: dict[str, Any] | None = None,
        retry_safe: bool = False,
        max_attempts: int = 1,
        mutation_outcome_unknown: bool = False,
    ) -> Any:
        method_name = str(method or "GET").upper()
        attempts = (
            max(1, min(int(max_attempts), 4))
            if retry_safe and not mutation_outcome_unknown
            else 1
        )
        url = f"{self.base_url}/{str(path or '').lstrip('/')}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.access_token}",
        }

        last_transport_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout_seconds),
                    transport=self.transport,
                ) as client:
                    async with client.stream(
                        method=method_name,
                        url=url,
                        headers=headers,
                        params=params,
                        json=json_payload,
                    ) as response:
                        content = await _read_response_content(
                            response,
                            mutation_outcome_unknown=mutation_outcome_unknown,
                        )
                        payload = _decode_response(response, content)
            except httpx.RequestError as exc:
                last_transport_error = exc
                if retry_safe and attempt < attempts:
                    await asyncio.sleep(min(0.25 * attempt, 1.0))
                    continue
                raise GmailAPIError(
                    message=f"Gmail API transport failed: {type(exc).__name__}",
                    status_code=502,
                    provider_code="TRANSPORT_ERROR",
                    retryable=retry_safe and not mutation_outcome_unknown,
                    outcome_unknown=mutation_outcome_unknown,
                ) from None

            if response.status_code < 400:
                return payload
            error = _provider_error(
                response,
                payload,
                mutation_outcome_unknown=mutation_outcome_unknown,
            )
            if not (retry_safe and error.retryable and attempt < attempts):
                raise error
            delay = error.retry_after_seconds if error.retry_after_seconds is not None else min(0.5 * attempt, 2.0)
            await asyncio.sleep(delay)

        raise GmailAPIError(
            message=f"Gmail API transport failed: {type(last_transport_error).__name__ if last_transport_error else 'unknown'}",
            status_code=502,
            provider_code="TRANSPORT_ERROR",
            retryable=retry_safe and not mutation_outcome_unknown,
            outcome_unknown=mutation_outcome_unknown,
        )


__all__ = [
    "CONNECTOR_ID",
    "DEFAULT_BASE_URL",
    "GmailAPIClient",
    "GmailAPIError",
    "TOKEN_ENV",
    "quote_path_segment",
    "resolve_access_token",
]
