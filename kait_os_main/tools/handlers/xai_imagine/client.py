"""HTTP client helpers for xAI Imagine media execution."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from .auth import XAIResolvedCredentials
from .payloads import IMAGE_EDITS_PATH, IMAGE_GENERATIONS_PATH, VIDEO_GENERATIONS_PATH


class XAIProviderHTTPError(Exception):
    def __init__(self, status_code: int, payload: Any, *, endpoint: str) -> None:
        super().__init__(f"xAI Imagine HTTP {status_code} at {endpoint}")
        self.status_code = status_code
        self.payload = payload
        self.endpoint = endpoint


class XAIVideoOperationError(Exception):
    def __init__(self, payload: Any, *, request_id: str, attempts: int) -> None:
        super().__init__("xAI Imagine video operation failed")
        self.payload = payload
        self.request_id = request_id
        self.attempts = attempts


class XAIVideoTimeoutError(Exception):
    def __init__(self, *, request_id: str, max_wait_seconds: int, last_payload: Any) -> None:
        super().__init__(f"xAI Imagine video request {request_id} did not complete within {max_wait_seconds}s")
        self.request_id = request_id
        self.max_wait_seconds = max_wait_seconds
        self.last_payload = last_payload


def json_headers(credentials: XAIResolvedCredentials) -> dict[str, str]:
    return {
        "Authorization": credentials.authorization_header,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def endpoint_url(credentials: XAIResolvedCredentials, path: str) -> str:
    return f"{credentials.base_url.rstrip('/')}{path}"


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
) -> tuple[httpx.Response, Any]:
    response = await client.request(method, url, headers=headers, json=json_body)
    try:
        payload = response.json()
    except Exception:
        payload = {"text": getattr(response, "text", "")[:1000]}
    return response, payload


def ensure_success(response: httpx.Response, payload: Any, *, endpoint: str) -> dict[str, Any]:
    status_code = int(getattr(response, "status_code", 200) or 200)
    if status_code >= 400:
        raise XAIProviderHTTPError(status_code, payload, endpoint=endpoint)
    if isinstance(payload, dict) and payload.get("error"):
        raise XAIProviderHTTPError(status_code, payload, endpoint=endpoint)
    return payload if isinstance(payload, dict) else {"result": payload}


async def post_image_generation(
    credentials: XAIResolvedCredentials,
    payload: dict[str, Any],
    *,
    timeout_seconds: float,
) -> dict[str, Any]:
    url = endpoint_url(credentials, IMAGE_GENERATIONS_PATH)
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response, response_payload = await request_json(
            client,
            "POST",
            url,
            headers=json_headers(credentials),
            json_body=payload,
        )
    return ensure_success(response, response_payload, endpoint=IMAGE_GENERATIONS_PATH)


async def post_image_edit(
    credentials: XAIResolvedCredentials,
    payload: dict[str, Any],
    *,
    timeout_seconds: float,
) -> dict[str, Any]:
    url = endpoint_url(credentials, IMAGE_EDITS_PATH)
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        response, response_payload = await request_json(
            client,
            "POST",
            url,
            headers=json_headers(credentials),
            json_body=payload,
        )
    return ensure_success(response, response_payload, endpoint=IMAGE_EDITS_PATH)


async def start_video_generation(
    client: httpx.AsyncClient,
    credentials: XAIResolvedCredentials,
    payload: dict[str, Any],
) -> dict[str, Any]:
    response, response_payload = await request_json(
        client,
        "POST",
        endpoint_url(credentials, VIDEO_GENERATIONS_PATH),
        headers=json_headers(credentials),
        json_body=payload,
    )
    return ensure_success(response, response_payload, endpoint=VIDEO_GENERATIONS_PATH)


def extract_request_id(payload: dict[str, Any]) -> str | None:
    for key in ("request_id", "id", "operation_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    request = payload.get("request")
    if isinstance(request, dict):
        value = request.get("id") or request.get("request_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def extract_video_url(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    video = payload.get("video")
    if isinstance(video, dict):
        for key in ("url", "video_url", "uri"):
            value = video.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for key in ("video_url", "url"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = payload.get("data")
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            return extract_video_url(first)
    return None


async def poll_video_generation(
    client: httpx.AsyncClient,
    credentials: XAIResolvedCredentials,
    *,
    request_id: str,
    poll_interval_seconds: int,
    max_wait_seconds: int,
) -> dict[str, Any]:
    deadline = time.monotonic() + max_wait_seconds
    attempts = 0
    last_payload: Any = None
    poll_url = endpoint_url(credentials, f"/videos/{request_id}")
    while time.monotonic() < deadline:
        attempts += 1
        response, payload = await request_json(
            client,
            "GET",
            poll_url,
            headers=json_headers(credentials),
        )
        if int(getattr(response, "status_code", 200) or 200) >= 400:
            raise XAIProviderHTTPError(int(getattr(response, "status_code", 500) or 500), payload, endpoint="/videos/{request_id}")
        last_payload = payload
        status = str(payload.get("status") or "").strip().lower() if isinstance(payload, dict) else ""
        if status == "done" or extract_video_url(payload):
            if isinstance(payload, dict):
                payload["_poll_attempts"] = attempts
            return payload if isinstance(payload, dict) else {"result": payload, "_poll_attempts": attempts}
        if status in {"failed", "expired", "cancelled", "canceled"}:
            raise XAIVideoOperationError(payload, request_id=request_id, attempts=attempts)
        await asyncio.sleep(poll_interval_seconds)
    raise XAIVideoTimeoutError(request_id=request_id, max_wait_seconds=max_wait_seconds, last_payload=last_payload)


async def generate_video(
    credentials: XAIResolvedCredentials,
    payload: dict[str, Any],
    *,
    timeout_seconds: float,
    wait_for_completion: bool,
    poll_interval_seconds: int,
    max_wait_seconds: int,
) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
        start_payload = await start_video_generation(client, credentials, payload)
        request_id = extract_request_id(start_payload)
        if not request_id:
            raise XAIProviderHTTPError(502, start_payload, endpoint=VIDEO_GENERATIONS_PATH)
        if not wait_for_completion:
            return start_payload, None, request_id
        completed_payload = await poll_video_generation(
            client,
            credentials,
            request_id=request_id,
            poll_interval_seconds=poll_interval_seconds,
            max_wait_seconds=max_wait_seconds,
        )
        return start_payload, completed_payload, request_id


__all__ = [
    "XAIProviderHTTPError",
    "XAIVideoOperationError",
    "XAIVideoTimeoutError",
    "endpoint_url",
    "extract_request_id",
    "extract_video_url",
    "generate_video",
    "json_headers",
    "post_image_edit",
    "post_image_generation",
]
