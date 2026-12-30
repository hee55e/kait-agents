from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from kait_os_main.core.common.payload_sanitizer import redact_sensitive_payload
from kait_os_main.utils.logger import redact_sensitive_text

CONNECTOR_ID = "x"
TOKEN_ENV = "X_ACCESS_TOKEN"
DEFAULT_BASE_URL = "https://api.x.com/2"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 256 * 1024
_AMBIGUOUS_MUTATION_STATUS_CODES = {500, 502, 503, 504}


@dataclass(slots=True)
class XAPIError(RuntimeError):
    message: str
    status_code: int = 502
    provider_code: str = "X_PROVIDER_ERROR"
    detail: Any = None
    retryable: bool = False
    retry_after_seconds: float | None = None
    outcome_unknown: bool = False

    def __str__(self) -> str:
        return _safe_provider_text(self.message, max_chars=1000)

    def public_detail(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "provider": CONNECTOR_ID,
            "provider_code": _safe_provider_text(self.provider_code, max_chars=160),
            "retryable": bool(self.retryable),
            "outcome_unknown": bool(self.outcome_unknown),
        }
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        if self.detail not in (None, "", {}, []):
            payload["provider_detail"] = bounded_json_value(self.detail)
        return payload


@dataclass(slots=True)
class XAPIResponse:
    payload: Any
    rate_limit: dict[str, int]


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
    """Resolve X access only through the canonical user connector owner."""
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
        raise XAPIError(
            message=f"X connector token lookup failed: {type(exc).__name__}",
            status_code=503,
            provider_code="TOKEN_LOOKUP_FAILED",
        ) from None

    if token in (None, ""):
        return None
    normalized = str(token).strip()
    return normalized or None


def _safe_provider_text(value: Any, *, max_chars: int) -> str:
    return redact_sensitive_text(str(value or "").strip())[:max_chars]


def bounded_json_value(value: Any, *, max_chars: int = 4000) -> Any:
    sanitized = redact_sensitive_payload(value)

    def _bound(item: Any, depth: int = 0) -> Any:
        if depth > 8:
            return "[MAX_DEPTH]"
        if isinstance(item, dict):
            return {
                str(key)[:120]: _bound(nested, depth + 1)
                for key, nested in list(item.items())[:50]
            }
        if isinstance(item, (list, tuple)):
            return [_bound(nested, depth + 1) for nested in list(item)[:50]]
        if isinstance(item, str):
            return item[:max_chars]
        if isinstance(item, (int, float, bool)) or item is None:
            return item
        return str(type(item).__name__)

    return _bound(sanitized)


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
    try:
        await response.aclose()
    except Exception:
        return


def _response_outcome_unknown(status_code: int, *, mutation: bool) -> bool:
    return bool(mutation and (status_code < 400 or status_code in _AMBIGUOUS_MUTATION_STATUS_CODES))


def _response_too_large_error(
    response: httpx.Response,
    *,
    limit: int,
    declared_content_length: int | None,
    mutation: bool,
) -> XAPIError:
    detail: dict[str, Any] = {
        "response_status": int(response.status_code or 0),
        "limit_bytes": limit,
    }
    if declared_content_length is not None:
        detail["declared_content_length"] = declared_content_length
    return XAPIError(
        message="X API response exceeded the KAIT response-size limit",
        status_code=502,
        provider_code="RESPONSE_TOO_LARGE",
        detail=detail,
        outcome_unknown=_response_outcome_unknown(int(response.status_code or 0), mutation=mutation),
    )


async def _read_response_content(response: httpx.Response, *, mutation: bool) -> bytes:
    limit = MAX_ERROR_BODY_BYTES if response.status_code >= 400 else MAX_RESPONSE_BYTES
    declared = _declared_content_length(response)
    if declared is not None and declared > limit:
        await _close_response_best_effort(response)
        raise _response_too_large_error(
            response,
            limit=limit,
            declared_content_length=declared,
            mutation=mutation,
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
                    declared_content_length=declared,
                    mutation=mutation,
                )
            chunks.append(chunk)
    except XAPIError:
        raise
    except Exception as exc:
        await _close_response_best_effort(response)
        raise XAPIError(
            message=f"X API response stream failed: {type(exc).__name__}",
            status_code=502,
            provider_code="RESPONSE_READ_ERROR",
            detail={"response_status": int(response.status_code or 0)},
            outcome_unknown=_response_outcome_unknown(
                int(response.status_code or 0), mutation=mutation
            ),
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
        return {"detail": text} if text else None


def _rate_limit(headers: Any) -> dict[str, int]:
    result: dict[str, int] = {}
    for header, field in (
        ("x-rate-limit-limit", "limit"),
        ("x-rate-limit-remaining", "remaining"),
        ("x-rate-limit-reset", "reset_unix"),
    ):
        try:
            raw = headers.get(header)
        except Exception:
            raw = None
        if raw in (None, ""):
            continue
        try:
            result[field] = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
    return result


def _retry_after_seconds(headers: Any) -> float | None:
    try:
        raw = headers.get("Retry-After")
    except Exception:
        raw = None
    if raw in (None, ""):
        return None
    try:
        return max(0.0, min(float(str(raw).strip()), 3600.0))
    except (TypeError, ValueError):
        return None


def _first_problem(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        errors = payload.get("errors")
        if isinstance(errors, list):
            for item in errors:
                if isinstance(item, dict):
                    return item
        if any(key in payload for key in ("type", "title", "detail")):
            return payload
    return None


def _provider_error(response: httpx.Response, payload: Any, *, mutation: bool) -> XAPIError:
    status_code = int(response.status_code or 502)
    problem = _first_problem(payload)
    message = f"X API request failed with HTTP {status_code}"
    provider_code = "HTTP_STATUS_ERROR"
    if isinstance(problem, dict):
        problem_type = str(problem.get("type") or "").strip()
        title = str(problem.get("title") or "").strip()
        detail = str(problem.get("detail") or "").strip()
        if problem_type:
            provider_code = problem_type.rsplit("/", 1)[-1].upper().replace("-", "_")[:160]
        elif title:
            provider_code = title.upper().replace(" ", "_")[:160]
        message = detail or title or message
    if status_code == 429 and provider_code == "HTTP_STATUS_ERROR":
        provider_code = "RATE_OR_USAGE_LIMITED"
    outcome_unknown = bool(mutation and status_code in _AMBIGUOUS_MUTATION_STATUS_CODES)
    rate = _rate_limit(response.headers)
    detail_payload: dict[str, Any] = {
        "problem": bounded_json_value(problem or payload),
    }
    if rate:
        detail_payload["rate_limit"] = rate
    return XAPIError(
        message=_safe_provider_text(message, max_chars=1000),
        status_code=status_code,
        provider_code=provider_code,
        detail=detail_payload,
        retryable=(status_code in {429, 500, 502, 503, 504}) and not outcome_unknown,
        retry_after_seconds=_retry_after_seconds(response.headers),
        outcome_unknown=outcome_unknown,
    )


class XAPIClient:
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
            raise ValueError("X API base_url override is not allowed")
        token = str(access_token or "").strip()
        if not token:
            raise XAPIError(
                message=f"{TOKEN_ENV} is not configured for X",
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
        mutation: bool = False,
    ) -> XAPIResponse:
        method_name = str(method or "GET").upper()
        url = f"{self.base_url}/{str(path or '').lstrip('/')}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.access_token}",
        }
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
                    content = await _read_response_content(response, mutation=mutation)
                    payload = _decode_response(response, content)
        except XAPIError:
            raise
        except httpx.RequestError as exc:
            raise XAPIError(
                message=f"X API transport failed: {type(exc).__name__}",
                status_code=502,
                provider_code="TRANSPORT_ERROR",
                retryable=not mutation,
                outcome_unknown=mutation,
            ) from None

        if response.status_code >= 400:
            raise _provider_error(response, payload, mutation=mutation)
        return XAPIResponse(payload=payload, rate_limit=_rate_limit(response.headers))


__all__ = [
    "CONNECTOR_ID",
    "DEFAULT_BASE_URL",
    "TOKEN_ENV",
    "XAPIClient",
    "XAPIError",
    "XAPIResponse",
    "bounded_json_value",
    "resolve_access_token",
]
