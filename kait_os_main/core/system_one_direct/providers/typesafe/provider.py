"""Fixed-origin single-shot TypeSafe HTTP adapter; no chat/LLM fallback.

Uses the existing Direct pattern of httpx clients, scoped to a request so failure
and cancellation close sockets. No SDK, retries, redirects or configurable origin.
"""
from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import ValidationError

from ...contracts import SystemOneRequest, validate_response
from ...errors import SystemOneError

ENDPOINT = "https://api.typesafe.ai/v1/systemone"
_TIMEOUT = httpx.Timeout(60.0, connect=10.0, pool=10.0)
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # allocation guard, not a provider token limit


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Nonfinite JSON number")


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                return None
            seconds = (parsed - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return min(3600.0, max(0.0, seconds)) if math.isfinite(seconds) else None


def _status_error(response: httpx.Response) -> None:
    status = response.status_code
    if status == 200:
        return
    code, message, retryable = {
        401: ("authentication_failed", "TypeSafe authentication failed; reconnect the TypeSafe connector with a valid TYPESAFE_API_KEY.", False),
        403: ("permission_denied", "TypeSafe denied access; check the connector account's API permissions.", False),
        422: ("invalid_request", "TypeSafe rejected the request; check state, questions, rubric and model against its API contract.", False),
        429: ("rate_limited", "TypeSafe rate limit reached; retry later with exponential backoff.", True),
        529: ("overloaded", "TypeSafe is overloaded; retry later with exponential backoff.", True),
    }.get(status, ("provider_error", "TypeSafe service failed; retry later with bounded backoff.", True) if 500 <= status <= 599 else ("unexpected_status", "TypeSafe returned an unexpected HTTP status; check the provider service.", False))
    raise SystemOneError(code, message, status_code=status, retryable=retryable, retry_after_seconds=_retry_after(response.headers.get("retry-after")) if retryable else None)


class TypeSafeSystemOneProvider:
    """Transport injection is test-only; credentials never enter request config."""

    def __init__(self, *, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not isinstance(api_key, str) or not api_key.strip() or any(ord(char) < 33 or ord(char) > 126 for char in api_key.strip()):
            raise SystemOneError("credential_required", "Connect TypeSafe with a valid TYPESAFE_API_KEY before evaluating System One.")
        self._credential = api_key.strip()
        self._transport = transport

    async def evaluate(self, request: SystemOneRequest) -> dict[str, Any]:
        """Return original validated model/answers/usage JSON, not a projection."""
        if not isinstance(request, SystemOneRequest):
            raise SystemOneError("invalid_request", "System One requires a validated SystemOneRequest.")
        try:
            # Revalidate mutable nested data; snapshot before the first await.
            snapshot = SystemOneRequest.model_validate(request.to_wire())
            body = json.dumps(snapshot.to_wire(), ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValidationError, TypeError, ValueError, OverflowError, RecursionError):
            raise SystemOneError("invalid_request", "System One request must satisfy the canonical JSON contract.") from None
        try:
            async with asyncio.timeout(60.0):
                async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, trust_env=False, transport=self._transport) as client:
                    async with client.stream("POST", ENDPOINT, content=body, headers={"Authorization": f"Bearer {self._credential}", "Content-Type": "application/json", "Accept": "application/json"}) as response:
                        _status_error(response)
                        chunks = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(chunks) + len(chunk) > _MAX_RESPONSE_BYTES:
                                raise SystemOneError("response_too_large", "TypeSafe response exceeded the local allocation limit.")
                            chunks.extend(chunk)
        except (httpx.TimeoutException, TimeoutError):
            raise SystemOneError("timeout", "TypeSafe request timed out; outcome unknown. No automatic retry was made.") from None
        except httpx.HTTPError:
            raise SystemOneError("transport_error", "TypeSafe connection failed; check provider availability. No automatic retry was made.") from None
        # CancelledError propagates through both context managers.
        try:
            payload = json.loads(chunks, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise SystemOneError("invalid_response", "TypeSafe returned an invalid response; expected finite JSON.") from None
        validate_response(payload, snapshot)
        return payload
