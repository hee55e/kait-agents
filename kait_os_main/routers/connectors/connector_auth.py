"""Connector OAuth2 authentication endpoints."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import socket
import threading
from contextlib import asynccontextmanager
from collections.abc import Awaitable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, TypeVar
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import AnyHttpUrl, BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.crud.user import crud_user_connector
from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.connectors import (
    OAuthAttemptCancelRequest,
    OAuthAttemptCancelResponse,
    OAuthStartResponse,
)
from kait_os_main.schemas.user import User
from kait_os_main.services.connector_auth_runtime import (
    AUTH_MODE_OAUTH2,
    connector_supports_auth_mode,
    get_connector_auth_modes,
    get_connector_oauth_refresh_policy,
    get_connector_oauth_token_policy,
    normalize_oauth_scopes,
    resolve_oauth_refresh_token,
)
from kait_os_main.services.connector_handlers import connector_registry
from kait_os_main.services.connector_handlers.base import NoConnectorToolsDiscoveredError
from kait_os_main.services.system import app_paths
from kait_os_main.services.system.authn import get_current_user
from kait_os_main.utils.logger import (
    fingerprint_secret,
    redact_sensitive_text,
    summarize_oauth_error_payload,
    summarize_oauth_error_response,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connectors/auth")

# routers/connectors/ → kait_os_main/ (3단계 상위)
_MANIFEST_PATH = app_paths.get_package_root() / "connectors" / "manifest.json"

# In-memory state store; replace with persistent storage for production deployments.
_oauth_states: dict[str, dict[str, Any]] = {}
_state_lock = asyncio.Lock()
_oauth_connector_locks: dict[tuple[str, str], asyncio.Lock] = {}
_oauth_connector_generations: dict[tuple[str, str], int] = {}
_oauth_terminal_attempts: dict[str, dict[str, str]] = {}
_oauth_inflight_attempts: dict[str, dict[str, Any]] = {}
_OAUTH_TERMINAL_ATTEMPT_LIMIT = 512


_POST_COMMIT_PROJECTION_TIMEOUT_SECONDS = 2.0
_T = TypeVar("_T")


async def _await_post_commit_projection(awaitable: Awaitable[_T]) -> _T:
    """Bound best-effort work so committed OAuth/tool state can return promptly."""
    return await asyncio.wait_for(awaitable, timeout=_POST_COMMIT_PROJECTION_TIMEOUT_SECONDS)


def _oauth_connector_key(user_id: UUID | str, connector_id: str) -> tuple[str, str]:
    return str(user_id), connector_id


def _get_oauth_connector_lock(user_id: UUID | str, connector_id: str) -> asyncio.Lock:
    key = _oauth_connector_key(user_id, connector_id)
    lock = _oauth_connector_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _oauth_connector_locks[key] = lock
    return lock


@asynccontextmanager
async def connector_oauth_disconnect_barrier(user_id: UUID | str, connector_id: str):
    """Serialize explicit disconnect against OAuth finalization and invalidate older attempts on commit."""
    key = _oauth_connector_key(user_id, connector_id)
    lock = _get_oauth_connector_lock(user_id, connector_id)
    async with lock:
        yield
        _oauth_connector_generations[key] = _oauth_connector_generations.get(key, 0) + 1
        async with _state_lock:
            stale_states = [
                state
                for state, payload in _oauth_states.items()
                if payload.get("user_id") == key[0] and payload.get("connector_id") == connector_id
            ]
            for state in stale_states:
                stale_payload = _oauth_states.pop(state, None)
                if stale_payload:
                    _remember_oauth_terminal_attempt_locked(
                        state,
                        stale_payload,
                        status="superseded",
                    )


async def _oauth_attempt_is_current(state_payload: dict[str, Any]) -> bool:
    key = _oauth_connector_key(state_payload["user_id"], state_payload["connector_id"])
    return int(state_payload.get("oauth_generation") or -1) == _oauth_connector_generations.get(key, 0)



async def _consume_oauth_state(
    state: str | None,
    *,
    connector_id: str | None = None,
) -> dict[str, Any] | None:
    """Atomically consume one OAuth attempt, optionally enforcing its connector owner."""
    if not state:
        return None
    async with _state_lock:
        state_payload = _oauth_states.get(state)
        if not state_payload:
            return None
        if connector_id is not None and state_payload.get("connector_id") != connector_id:
            return None
        return _oauth_states.pop(state, None)



async def _acquire_oauth_attempt_handle(
    state: str | None,
    *,
    connector_id: str | None = None,
) -> tuple[
    tuple[UUID, str] | None,
    dict[str, str] | None,
    asyncio.Future[dict[str, str]] | None,
]:
    """Atomically retain exact-attempt ownership and completion before connector-lock wait."""
    if not state:
        return None, None, None

    async with _state_lock:
        state_payload = _oauth_states.get(state)
        if state_payload:
            state_connector_id = str(state_payload.get("connector_id") or "")
            if not state_connector_id or (
                connector_id is not None and state_connector_id != connector_id
            ):
                return None, None, None
            try:
                owner = UUID(str(state_payload["user_id"])), state_connector_id
            except (KeyError, TypeError, ValueError):
                return None, None, None

            attempt = _oauth_inflight_attempts.get(state)
            receipt = attempt.get("receipt") if attempt else None
            completion = attempt.get("completion") if attempt else None
            if not isinstance(receipt, dict) or not isinstance(completion, asyncio.Future):
                receipt = {
                    "user_id": str(state_payload.get("user_id") or ""),
                    "connector_id": state_connector_id,
                    "status": "pending",
                }
                completion = asyncio.get_running_loop().create_future()
                _oauth_inflight_attempts[state] = {
                    "receipt": receipt,
                    "completion": completion,
                }
            return owner, dict(receipt), completion

        attempt = _oauth_inflight_attempts.get(state)
        receipt = attempt.get("receipt") if attempt else None
        completion = attempt.get("completion") if attempt else None
        if isinstance(receipt, dict) and isinstance(completion, asyncio.Future):
            receipt_connector_id = str(receipt.get("connector_id") or "")
            if connector_id is None or receipt_connector_id == connector_id:
                return None, dict(receipt), completion

        receipt = _oauth_terminal_attempts.get(state)
        if isinstance(receipt, dict):
            receipt_connector_id = str(receipt.get("connector_id") or "")
            if connector_id is None or receipt_connector_id == connector_id:
                return None, dict(receipt), None
        return None, None, None


def _remember_oauth_terminal_attempt_locked(
    state: str,
    state_payload: dict[str, Any],
    *,
    status: str,
) -> dict[str, str]:
    """Replace secret state and resolve any retained exact-attempt completion handle."""
    attempt = _oauth_inflight_attempts.pop(state, None)
    retained_receipt = attempt.get("receipt") if attempt else None
    completion = attempt.get("completion") if attempt else None
    receipt = retained_receipt if isinstance(retained_receipt, dict) else {
        "user_id": str(state_payload.get("user_id") or ""),
        "connector_id": str(state_payload.get("connector_id") or ""),
        "status": status,
    }
    receipt["user_id"] = str(state_payload.get("user_id") or receipt.get("user_id") or "")
    receipt["connector_id"] = str(
        state_payload.get("connector_id") or receipt.get("connector_id") or ""
    )
    receipt["status"] = status
    _oauth_terminal_attempts[state] = receipt
    while len(_oauth_terminal_attempts) > _OAUTH_TERMINAL_ATTEMPT_LIMIT:
        oldest_state = next(iter(_oauth_terminal_attempts))
        _oauth_terminal_attempts.pop(oldest_state, None)
    if isinstance(completion, asyncio.Future) and not completion.done():
        completion.set_result(dict(receipt))
    return receipt


async def _get_oauth_terminal_attempt(state: str | None) -> dict[str, str] | None:
    if not state:
        return None
    async with _state_lock:
        receipt = _oauth_terminal_attempts.get(state)
        return dict(receipt) if receipt else None


async def _set_oauth_terminal_attempt_status(state: str | None, status: str) -> None:
    if not state:
        return
    async with _state_lock:
        attempt = _oauth_inflight_attempts.get(state)
        receipt = attempt.get("receipt") if attempt else _oauth_terminal_attempts.get(state)
        if isinstance(receipt, dict):
            receipt["status"] = status


def _oauth_terminal_error(receipt: dict[str, str] | None) -> str | None:
    status = str((receipt or {}).get("status") or "")
    if status == "cancelled":
        return "oauth_attempt_cancelled"
    if status == "superseded":
        return "oauth_attempt_superseded"
    if status:
        return "oauth_attempt_consumed"
    return None


@asynccontextmanager
async def _admit_oauth_callback_attempt(
    state: str | None,
    *,
    connector_id: str | None = None,
):
    """Hold the connector barrier from callback admission through token persistence."""
    owner, receipt, completion = await _acquire_oauth_attempt_handle(
        state,
        connector_id=connector_id,
    )
    if owner is None:
        if completion is not None:
            receipt = await asyncio.shield(completion)
        yield None, receipt
        return

    user_id, state_connector_id = owner
    oauth_lock = _get_oauth_connector_lock(user_id, state_connector_id)
    async with oauth_lock:
        state_payload = await _consume_oauth_state(state, connector_id=state_connector_id)
        if state_payload is None:
            if completion is not None:
                receipt = await asyncio.shield(completion)
            else:
                receipt = await _get_oauth_terminal_attempt(state)
            yield None, receipt
            return
        if not await _oauth_attempt_is_current(state_payload):
            async with _state_lock:
                terminal = _remember_oauth_terminal_attempt_locked(
                    str(state),
                    state_payload,
                    status="superseded",
                )
            yield None, terminal
            return
        state_key = str(state)
        async with _state_lock:
            attempt = _oauth_inflight_attempts.get(state_key)
            retained = attempt.get("receipt") if attempt else None
            if isinstance(retained, dict):
                retained["status"] = "callback_admitted"
                terminal = dict(retained)
            else:
                terminal = {
                    "user_id": str(state_payload.get("user_id") or ""),
                    "connector_id": str(state_payload.get("connector_id") or ""),
                    "status": "callback_admitted",
                }
        try:
            yield state_payload, terminal
        except asyncio.CancelledError:
            await _set_oauth_terminal_attempt_status(state_key, "callback_aborted")
            raise
        except BaseException:
            await _set_oauth_terminal_attempt_status(state_key, "callback_failed")
            raise
        finally:
            async with _state_lock:
                attempt = _oauth_inflight_attempts.get(state_key)
                completed = attempt.get("receipt") if attempt else None
                if not isinstance(completed, dict):
                    completed = {
                        "user_id": str(state_payload.get("user_id") or ""),
                        "connector_id": str(state_payload.get("connector_id") or ""),
                        "status": "callback_failed",
                    }
                completed_status = str(completed.get("status") or "")
                if completed_status in {"pending", "callback_admitted", ""}:
                    completed_status = "callback_failed"
                terminal = _remember_oauth_terminal_attempt_locked(
                    state_key,
                    completed,
                    status=completed_status,
                )


async def _emit_connector_sync_event(
    *,
    user_id: str,
    connector_id: str,
    action: str,
    data: dict[str, Any] | None = None,
) -> None:
    channel = get_global_channel()
    if not channel:
        return

    try:
        emitter = StateEmitter(user_id=user_id, global_channel=channel)
        await emitter.emit_connector_event(
            action=action,
            connector_id=connector_id,
            data=data,
        )
    except Exception as exc:
        logger.debug(
            "[ConnectorAuthRouter] failed to emit connector sync event (error_type=%s)",
            type(exc).__name__,
        )


class DynamicAuthRequest(BaseModel):
    display_name: str
    mcp_server_url: AnyHttpUrl
    description: str | None = None


class DynamicAuthResponse(BaseModel):
    authorization_url: str
    state: str


class DynamicCallbackRequest(BaseModel):
    code: str
    state: str


def _load_manifest() -> dict[str, Any]:
    if not _MANIFEST_PATH.exists():
        logger.error("Connector manifest not found at %s", _MANIFEST_PATH)
        raise HTTPException(status_code=500, detail="Connector manifest not found")

    try:
        with _MANIFEST_PATH.open("r", encoding="utf-8") as manifest_file:
            return json.load(manifest_file)
    except json.JSONDecodeError as exc:
        logger.error("Connector manifest is invalid JSON: %s", exc)
        raise HTTPException(status_code=500, detail="Connector manifest is invalid")


def _get_connector_config(connector_id: str) -> dict[str, Any]:
    manifest = _load_manifest()
    connector_config = manifest.get(connector_id)
    if not connector_config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' is not defined")
    return connector_config


def _get_connector_auth_modes(connector_config: dict[str, Any]) -> list[str]:
    """Compatibility wrapper over the auth capability SSOT."""
    return get_connector_auth_modes(connector_config)


def _connector_supports_auth_mode(connector_config: dict[str, Any], mode: str) -> bool:
    """Compatibility wrapper over the auth capability SSOT."""
    return connector_supports_auth_mode(connector_config, mode)


def _build_redirect_url(
    connector_id: str,
    status: str = "success",
    frontend_base: str | None = None,
) -> str:
    base = frontend_base or os.getenv("FRONTEND_BASE_URL", "http://localhost:3000")
    return f"{base.rstrip('/')}/settings/connectors?status={status}&connector={connector_id}"


def _resolve_public_backend_base_url(request: Request) -> str:
    """
    Resolve externally reachable backend base URL for OAuth callbacks.

    Priority:
    1) KAIT_BASE_URL env (explicit public URL)
    2) X-Forwarded-* headers (reverse proxy deployments)
    3) request.base_url (local/default)
    """
    explicit_base = (os.getenv("KAIT_BASE_URL") or "").strip()
    if explicit_base:
        return explicit_base.rstrip("/")

    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if forwarded_host:
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip() or request.url.scheme
        forwarded_port = (request.headers.get("x-forwarded-port") or "").split(",")[0].strip()

        host_with_port = forwarded_host
        if forwarded_port and ":" not in forwarded_host:
            if not ((forwarded_proto == "http" and forwarded_port == "80") or (forwarded_proto == "https" and forwarded_port == "443")):
                host_with_port = f"{forwarded_host}:{forwarded_port}"
        return f"{forwarded_proto}://{host_with_port}".rstrip("/")

    # Local OAuth providers (e.g., Slack) often whitelist localhost but not 127.0.0.1.
    # Canonicalize loopback host to localhost when inferred from request.base_url.
    fallback_base = str(request.base_url).rstrip("/")
    try:
        parsed = urlsplit(fallback_base)
        if parsed.hostname in {"127.0.0.1", "::1"}:
            netloc = "localhost"
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            return urlunsplit((parsed.scheme, netloc, parsed.path, "", "")).rstrip("/")
    except Exception:
        pass

    return fallback_base


def _generate_pkce_pair() -> dict[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(40)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return {"verifier": verifier, "challenge": challenge}


def _extract_oauth_error(request: Request) -> tuple[str | None, str | None]:
    """요청 파라미터에서 OAuth 에러 정보를 추출."""
    error = request.query_params.get("error")
    error_description = request.query_params.get("error_description")
    return error, error_description


def _extract_token_error(exc: Exception) -> str:
    """Extract a useful token-exchange error without serializing its response body."""
    if isinstance(exc, httpx.HTTPStatusError):
        return summarize_oauth_error_response(exc.response, default_error="token_exchange_failed")

    return redact_sensitive_text(str(exc))


def _resolve_nested_value(payload: dict[str, Any], path: str) -> Any:
    current: Any = payload
    for segment in [part.strip() for part in str(path or "").split(".") if part.strip()]:
        if not isinstance(current, dict):
            return None
        current = current.get(segment)
    return current


def _extract_runtime_env_overrides(connector_config: dict[str, Any], token_data: dict[str, Any]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    mappings = connector_config.get("runtime_env_mappings")
    if not isinstance(mappings, list):
        return overrides

    for entry in mappings:
        if not isinstance(entry, dict):
            continue
        env_key = str(entry.get("env") or "").strip()
        value_path = str(entry.get("path") or "").strip()
        if not env_key or not value_path:
            continue
        if env_key in overrides:
            continue

        value = _resolve_nested_value(token_data, value_path)
        if value is None and "." not in value_path and isinstance(token_data, dict):
            value = token_data.get(value_path)

        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                overrides[env_key] = normalized

    return overrides


def _build_token_exchange_request_kwargs(
    *,
    state_payload: dict[str, Any],
    code: str,
    redirect_uri: str | None = None,
) -> dict[str, Any]:
    token_payload: dict[str, Any] = {
        "grant_type": "authorization_code",
        "code": code,
    }
    use_redirect_uri = not bool(state_payload.get("omit_redirect_uri"))
    resolved_redirect_uri = redirect_uri if redirect_uri is not None else state_payload.get("redirect_uri")
    if use_redirect_uri and resolved_redirect_uri:
        token_payload["redirect_uri"] = resolved_redirect_uri

    use_pkce = bool(state_payload.get("use_pkce"))
    if use_pkce:
        token_payload["code_verifier"] = state_payload.get("code_verifier")

    oauth_resource = state_payload.get("oauth_resource")
    if isinstance(oauth_resource, str) and oauth_resource.strip():
        token_payload["resource"] = oauth_resource.strip()

    auth_method = str(state_payload.get("token_request_auth_method") or "client_secret_post").strip().lower()
    body_format = str(state_payload.get("token_request_body_format") or "form").strip().lower()

    client_id = state_payload.get("client_id")
    client_secret = state_payload.get("client_secret")

    headers: dict[str, str] = {"Accept": "application/json"}
    if auth_method == "basic":
        basic_raw = f"{client_id or ''}:{client_secret or ''}"
        basic_encoded = base64.b64encode(basic_raw.encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {basic_encoded}"
    elif auth_method in {"none", "public", "pkce"}:
        if client_id:
            token_payload["client_id"] = client_id
    elif auth_method == "conditional_client_secret_post":
        if client_id:
            token_payload["client_id"] = client_id
        if client_secret:
            token_payload["client_secret"] = client_secret
    else:
        token_payload["client_id"] = client_id
        token_payload["client_secret"] = client_secret

    request_kwargs: dict[str, Any] = {"headers": headers}
    if body_format == "json":
        headers["Content-Type"] = "application/json"
        request_kwargs["json"] = token_payload
    else:
        request_kwargs["data"] = token_payload

    return request_kwargs


def _render_oauth_post_exchange_value(
    value: Any,
    *,
    state_payload: dict[str, Any],
    token_data: dict[str, Any],
) -> Any:
    if not isinstance(value, str):
        return value

    exact_values = {
        "${client_id}": state_payload.get("client_id"),
        "${client_secret}": state_payload.get("client_secret"),
        "${token.access_token}": token_data.get("access_token"),
        "${token.refresh_token}": token_data.get("refresh_token"),
    }
    if value in exact_values:
        resolved = exact_values[value]
        if resolved is None or (isinstance(resolved, str) and not resolved.strip()):
            raise ValueError("OAuth post-token exchange is missing a required server-owned value")
        return resolved
    return value


async def _perform_oauth_post_token_exchange(
    *,
    connector_config: dict[str, Any],
    state_payload: dict[str, Any],
    token_data: dict[str, Any],
) -> dict[str, Any]:
    exchange_config = connector_config.get("oauth_post_token_exchange")
    if not isinstance(exchange_config, dict) or not bool(exchange_config.get("enabled")):
        return token_data

    endpoint = _require_https_oauth_endpoint(
        exchange_config.get("endpoint"),
        field="oauth_post_token_exchange.endpoint",
    )
    method = str(exchange_config.get("method") or "POST").strip().upper()
    if method not in {"GET", "POST"}:
        raise ValueError("OAuth post-token exchange supports only GET or POST")

    request_encoding = str(exchange_config.get("request_encoding") or "form").strip().lower()
    if request_encoding not in {"query", "form", "json"}:
        raise ValueError("OAuth post-token exchange request_encoding must be query, form, or json")

    raw_params = exchange_config.get("params")
    if not isinstance(raw_params, dict) or not raw_params:
        raise ValueError("OAuth post-token exchange requires a non-empty params object")
    request_params = {
        str(key): _render_oauth_post_exchange_value(
            value,
            state_payload=state_payload,
            token_data=token_data,
        )
        for key, value in raw_params.items()
        if isinstance(key, str) and key.strip()
    }
    if not request_params:
        raise ValueError("OAuth post-token exchange did not produce request parameters")

    headers = {"Accept": "application/json"}
    request_kwargs: dict[str, Any] = {"headers": headers}
    if request_encoding == "query":
        request_kwargs["params"] = request_params
    elif request_encoding == "json":
        headers["Content-Type"] = "application/json"
        request_kwargs["json"] = request_params
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        request_kwargs["data"] = request_params

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.request(method=method, url=endpoint, **request_kwargs)
            response.raise_for_status()
            exchange_data = response.json()
    except httpx.HTTPStatusError as exc:
        error_summary = summarize_oauth_error_response(
            exc.response,
            default_error="post_token_exchange_failed",
        )
        raise RuntimeError(f"OAuth post-token exchange failed: {error_summary}") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError("OAuth post-token exchange request failed") from exc

    if not isinstance(exchange_data, dict):
        raise ValueError("OAuth post-token exchange returned an invalid response")
    exchanged_access_token = exchange_data.get("access_token")
    if not isinstance(exchanged_access_token, str) or not exchanged_access_token.strip():
        raise ValueError("OAuth post-token exchange response did not include access_token")

    merged_token_data = dict(token_data)
    merged_token_data.update(exchange_data)
    return merged_token_data


def _get_oauth_complete_response(
    connector_id: str,
    status: str = "success",
    *,
    data: dict[str, Any] | None = None,
) -> HTMLResponse:
    """
    OAuth 완료 후 부모 창에 postMessage로 결과를 전달하고 팝업을 닫는 HTML 반환
    """
    status_class = "success" if status == "success" else "error"
    status_message = "✓ 연결 완료" if status == "success" else "✕ 연결 실패"
    payload = {
        "type": "oauth_callback",
        "status": status,
        "connector": connector_id,
    }
    if isinstance(data, dict):
        payload.update(data)
    payload_json = json.dumps(payload, ensure_ascii=False)

    html_template = """
<!DOCTYPE html>
<html>
<head>
    <title>OAuth 완료</title>
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            display: flex;
            justify-content: center;
            align-items: center;
            height: 100vh;
            margin: 0;
            background: #1a1a2e;
            color: #eee;
        }
        .container {
            text-align: center;
            padding: 2rem;
        }
        .status {
            font-size: 1.5rem;
            margin-bottom: 1rem;
        }
        .success { color: #4ade80; }
        .error { color: #f87171; }
        .message {
            color: #888;
            font-size: 0.9rem;
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="status __STATUS_CLASS__">
            __STATUS_MESSAGE__
        </div>
        <div class="message">이 창은 자동으로 닫힙니다...</div>
    </div>
    <script>
        const payload = __PAYLOAD_JSON__;
        // 부모 창에 결과 전달
        if (window.opener) {
            window.opener.postMessage(payload, '*');
        }
        // 브라우저 환경에 따라 postMessage가 막히는 경우 fallback
        try {
            window.localStorage.setItem('kait_connector_oauth_callback', JSON.stringify(payload));
            window.localStorage.removeItem('kait_connector_oauth_callback');
        } catch (error) {
            console.warn('failed to write oauth callback fallback');
        }
        // 1초 후 창 닫기
        setTimeout(function() {
            window.close();
        }, 1000);
    </script>
</body>
</html>
"""
    html_content = (
        html_template.replace("__STATUS_CLASS__", status_class)
        .replace("__STATUS_MESSAGE__", status_message)
        .replace("__PAYLOAD_JSON__", payload_json)
    )
    return HTMLResponse(content=html_content)


@router.post("/dynamic-callback")
async def dynamic_connector_auth_callback_post(
    payload: DynamicCallbackRequest,
    db: AsyncSession = Depends(get_db),
):
    code = payload.code
    state = payload.state

    async with _state_lock:
        state_payload = _oauth_states.pop(state, None)

    if not state_payload:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")

    user_id = UUID(state_payload["user_id"])
    token_endpoint = state_payload["token_endpoint"]
    client_id = state_payload["client_id"]
    client_secret = state_payload["client_secret"]
    code_verifier = state_payload["code_verifier"]
    redirect_uri = state_payload["redirect_uri"]

    token_payload = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
        "code_verifier": code_verifier,
    }

    async with httpx.AsyncClient() as client:
        try:
            token_resp = await client.post(token_endpoint, data=token_payload, headers={"Accept": "application/json"})
            token_resp.raise_for_status()
            token_data = token_resp.json()
        except httpx.HTTPStatusError as exc:
            error_summary = _extract_token_error(exc)
            logger.error("Token exchange failed: %s", error_summary)
            raise HTTPException(status_code=400, detail=f"Token exchange failed: {error_summary}") from exc

    access_token = token_data.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Access token not found in response from server.")

    try:
        # MCP 핸들러 사용
        handler = connector_registry.get_handler_by_type("mcp")
        if not handler:
            raise HTTPException(status_code=500, detail="MCP handler not available")

        result = await handler.create_connector(
            db=db,
            user_id=user_id,
            display_name=state_payload["display_name"],
            description=state_payload["description"],
            mcp_server_url=state_payload["mcp_server_url"],
            auth_type="bearer",
            auth_token=access_token,
        )

        await db.commit()
        connector_registry.increment_epoch()
        return result
    except Exception as exc:
        await db.rollback()
        logger.error(f"Failed to create connector after token exchange: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create connector after authentication.")


@router.get("/callback", name="dynamic_connector_auth_callback_get")
async def dynamic_connector_auth_callback_get_view(request: Request):
    # This is just a placeholder for the frontend to hit.
    # The actual logic is handled by the frontend which will then call the POST endpoint.
    return {"message": "Please wait, processing authentication..."}


# --- Static Connector Endpoints (for manifest.json) ---


async def _resolve_oauth_client_credentials(
    db: AsyncSession,
    user_id: UUID,
    connector_config: dict[str, Any],
) -> tuple[str | None, str | None]:
    """
    OAuth 클라이언트 자격 증명 조회 (SSOT 우선순위):
    user secret/env -> system env -> None
    """
    client_id_env = connector_config.get("client_id_env")
    client_secret_env = connector_config.get("client_secret_env")

    client_id = (
        await env_resolver.get(
            key=client_id_env,
            user_id=user_id,
            db=db,
        )
        if client_id_env
        else None
    )
    client_secret = (
        await env_resolver.get(
            key=client_secret_env,
            user_id=user_id,
            db=db,
        )
        if client_secret_env
        else None
    )

    return (
        str(client_id) if client_id is not None else None,
        str(client_secret) if client_secret is not None else None,
    )


async def _resolve_connector_redirect_uri(
    *,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    connector_config: dict[str, Any],
) -> str | None:
    """
    Resolve explicit OAuth redirect URI for connector if provided.

    Priority:
    1) redirect_uri_env from connector config (user/system env)
    2) <CONNECTOR_ID>_OAUTH_REDIRECT_URI (user/system env fallback)
    3) redirect_uri static value in connector config
    """
    redirect_env_key = connector_config.get("redirect_uri_env")
    env_candidates = []
    if isinstance(redirect_env_key, str) and redirect_env_key.strip():
        env_candidates.append(redirect_env_key.strip())
    env_candidates.append(f"{connector_id.upper()}_OAUTH_REDIRECT_URI")

    for env_key in env_candidates:
        try:
            value = await env_resolver.get(key=env_key, user_id=user_id, db=db)
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()

    manifest_redirect_uri = connector_config.get("redirect_uri")
    if isinstance(manifest_redirect_uri, str) and manifest_redirect_uri.strip():
        return manifest_redirect_uri.strip()

    return None


def _require_https_oauth_endpoint(value: Any, *, field: str) -> str:
    normalized = str(value or "").strip()
    parsed = urlsplit(normalized)
    if parsed.scheme != "https" or not parsed.hostname:
        raise HTTPException(
            status_code=500,
            detail={
                "error": "invalid_oauth_endpoint",
                "message": f"OAuth {field} must be an absolute HTTPS URL.",
                "field": field,
            },
        )
    return normalized


def _get_dynamic_client_registration_config(connector_config: dict[str, Any]) -> dict[str, Any] | None:
    dcr = connector_config.get("dynamic_client_registration")
    if not isinstance(dcr, dict) or not bool(dcr.get("enabled")):
        return None
    return dcr


async def _resolve_dynamic_oauth_client(
    *,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    connector_config: dict[str, Any],
    redirect_uri: str,
    scopes: list[Any],
) -> tuple[str, dict[str, str]]:
    dcr = _get_dynamic_client_registration_config(connector_config)
    if dcr is None:
        raise RuntimeError("Dynamic client registration is not enabled")

    issuer = _require_https_oauth_endpoint(connector_config.get("oauth_issuer"), field="issuer")
    registration_endpoint = _require_https_oauth_endpoint(
        dcr.get("registration_endpoint"),
        field="registration_endpoint",
    )
    token_endpoint_auth_method = str(dcr.get("token_endpoint_auth_method") or "none").strip().lower()
    if token_endpoint_auth_method != "none":
        raise HTTPException(
            status_code=500,
            detail={
                "error": "unsupported_dynamic_client_auth_method",
                "message": "KAIT dynamic OAuth registration currently supports public clients only.",
                "connector_id": connector_id,
            },
        )

    existing = await crud_user_connector.get_connector(db, user_id, connector_id)
    existing_config = existing.config if existing and isinstance(existing.config, dict) else {}
    stored_client_id = str(existing_config.get("oauth_client_id") or "").strip()
    if (
        stored_client_id
        and str(existing_config.get("oauth_issuer") or "").strip() == issuer
        and str(existing_config.get("oauth_redirect_uri") or "").strip() == redirect_uri
        and str(existing_config.get("oauth_registration_endpoint") or "").strip() == registration_endpoint
    ):
        return stored_client_id, {
            "oauth_client_id": stored_client_id,
            "oauth_issuer": issuer,
            "oauth_registration_endpoint": registration_endpoint,
            "oauth_redirect_uri": redirect_uri,
            "oauth_registered_at": str(existing_config.get("oauth_registered_at") or "").strip()
            or datetime.now(UTC).isoformat(),
        }

    registration_payload: dict[str, Any] = {
        "client_name": str(
            dcr.get("client_name")
            or f"KAIT {connector_config.get('display_name') or connector_id} Connector"
        ).strip(),
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    normalized_scopes = [str(scope).strip() for scope in scopes if str(scope).strip()]
    if normalized_scopes:
        registration_payload["scope"] = " ".join(normalized_scopes)

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.post(
                registration_endpoint,
                json=registration_payload,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            registration_data = response.json()
    except httpx.HTTPError as exc:
        logger.error(
            "OAuth dynamic client registration failed: connector=%s error=%s",
            connector_id,
            _extract_token_error(exc),
        )
        raise HTTPException(
            status_code=502,
            detail={
                "error": "dynamic_client_registration_failed",
                "message": "OAuth public client registration failed.",
                "connector_id": connector_id,
            },
        ) from exc

    if not isinstance(registration_data, dict):
        raise HTTPException(status_code=502, detail="OAuth registration returned an invalid response")
    client_id = str(registration_data.get("client_id") or "").strip()
    if not client_id:
        raise HTTPException(status_code=502, detail="OAuth registration response did not include client_id")
    returned_auth_method = str(registration_data.get("token_endpoint_auth_method") or "none").strip().lower()
    if returned_auth_method != "none":
        raise HTTPException(status_code=502, detail="OAuth registration did not return a public client")
    if registration_data.get("client_secret"):
        logger.warning(
            "OAuth DCR returned an unexpected client secret for public connector '%s'; ignoring it",
            connector_id,
        )

    registered_at = datetime.now(UTC).isoformat()
    return client_id, {
        "oauth_client_id": client_id,
        "oauth_issuer": issuer,
        "oauth_registration_endpoint": registration_endpoint,
        "oauth_redirect_uri": redirect_uri,
        "oauth_registered_at": registered_at,
    }


async def _attempt_post_oauth_tool_registration(
    *,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    connector_config: dict[str, Any],
) -> dict[str, Any] | None:
    if not bool(connector_config.get("post_oauth_tool_registration")):
        return None
    if str(connector_config.get("connector_type") or "").strip().lower() != "mcp":
        return None

    config_before_registration = None
    connector_before_registration = await crud_user_connector.get_connector(db, user_id, connector_id)
    if connector_before_registration and isinstance(connector_before_registration.config, dict):
        config_before_registration = dict(connector_before_registration.config)

    handler = connector_registry.get_handler(connector_id)
    if not handler or not hasattr(handler, "register_tools"):
        return {
            "attempted": True,
            "status": "error",
            "error_code": "tool_registration_failed",
            "error": "Tool synchronization failed.",
        }

    try:
        await _await_post_commit_projection(
            handler.register_tools(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                config=connector_config,
            )
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        # MCP discovery may mark the connector as errored. OAuth token ownership is
        # already committed, so restore the valid connection while leaving tool
        # mutations rolled back for an explicit retry from connector details.
        try:
            connector = await crud_user_connector.get_connector(db, user_id, connector_id)
            if connector:
                connector.status = "connected"
                connector.status_message = None
                if config_before_registration is not None:
                    connector.config = config_before_registration
                await db.commit()
        except Exception as restore_exc:
            await db.rollback()
            logger.warning(
                "Failed to restore connected state after post-OAuth tool sync failure: connector=%s error_type=%s",
                connector_id,
                type(restore_exc).__name__,
            )
        logger.warning(
            "Post-OAuth MCP tool registration failed without invalidating token: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )
        if isinstance(exc, NoConnectorToolsDiscoveredError):
            return {
                "attempted": True,
                "status": "error",
                "error_code": "no_tools_discovered",
                "error": "No tools were found. Check the tool list in connector details.",
            }
        return {
            "attempted": True,
            "status": "error",
            "error_code": "tool_registration_failed",
            "error": "Tool synchronization failed.",
        }


    # Registration is already committed. Realtime publication is a best-effort
    # projection hint and must not redefine or roll back the committed outcome.
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(user_id),
                connector_id=connector_id,
                action="updated",
                data={"source": "post_oauth_tool_registration"},
            )
        )
    except Exception as exc:
        logger.warning(
            "Post-OAuth MCP tools committed but connector refresh event failed: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )
    return {"attempted": True, "status": "registered"}


async def _resolve_oauth_scope_snapshot(
    *,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    state_payload: dict[str, Any],
    connector_config: dict[str, Any],
    token_data: dict[str, Any],
) -> dict[str, Any] | None:
    """Resolve and validate a non-secret requested/granted OAuth scope snapshot."""
    requested = normalize_oauth_scopes(state_payload.get("requested_scopes"))
    required = normalize_oauth_scopes(connector_config.get("required_granted_scopes"))
    token_response_has_scope = "scope" in token_data

    if not requested and not required and not token_response_has_scope:
        return None

    existing_granted: tuple[str, ...] = ()
    if not token_response_has_scope:
        existing = await crud_user_connector.get_connector(db, user_id, connector_id)
        existing_config = existing.config if existing and isinstance(existing.config, dict) else {}
        existing_snapshot = existing_config.get("oauth_scopes")
        if isinstance(existing_snapshot, dict):
            existing_granted = normalize_oauth_scopes(existing_snapshot.get("granted"))

    if token_response_has_scope:
        granted = normalize_oauth_scopes(token_data.get("scope"))
        source = "token_response"
    elif existing_granted:
        granted = existing_granted
        source = "preserved"
    else:
        granted = requested
        source = "requested_inferred"

    if required:
        missing = sorted(set(required) - set(granted))
        if missing:
            raise ValueError(
                "OAuth token grant is missing required connector scopes: " + ", ".join(missing)
            )

    return {
        "requested": list(requested),
        "granted": list(granted),
        "source": source,
        "verified_at": datetime.now(UTC).isoformat(),
    }


async def _finalize_oauth_connector(
    *,
    db: AsyncSession,
    user_id: UUID,
    connector_id: str,
    state_payload: dict[str, Any],
    connector_config: dict[str, Any],
    token_data: dict[str, Any],
    source: str,
) -> dict[str, Any] | None:
    token_data = await _perform_oauth_post_token_exchange(
        connector_config=connector_config,
        state_payload=state_payload,
        token_data=token_data,
    )
    access_token = token_data.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise ValueError("OAuth token response did not include access_token")

    refresh_policy_config = connector_config
    has_explicit_auth_contract = any(
        key in connector_config
        for key in ("auth_capability", "auth", "auth_type", "auth_modes")
    )
    if not has_explicit_auth_contract:
        # Compatibility for legacy/minimal callers: this function is entered only
        # after an OAuth2 code exchange, but explicit manifest auth contracts must
        # still fail closed when they do not declare the selected mode.
        refresh_policy_config = {
            **connector_config,
            "auth_type": AUTH_MODE_OAUTH2,
            "auth_modes": [AUTH_MODE_OAUTH2],
        }
    refresh_policy = get_connector_oauth_refresh_policy(
        refresh_policy_config,
        mode=AUTH_MODE_OAUTH2,
    )
    returned_refresh_token = token_data.get("refresh_token")
    existing_refresh_token = None
    if has_explicit_auth_contract and refresh_policy in {"preserve_if_omitted", "replace_if_present"} and not (
        isinstance(returned_refresh_token, str) and returned_refresh_token.strip()
    ):
        existing_refresh_token = await connector_registry.get_decrypted_refresh_token(
            db,
            user_id,
            connector_id,
        )
    resolved_refresh_token = resolve_oauth_refresh_token(
        policy=refresh_policy,
        existing_refresh_token=existing_refresh_token,
        returned_refresh_token=returned_refresh_token,
    )

    # Validate scopes only after the response token pair satisfies the shared
    # access-token and refresh-lifecycle sequence, and before any persistence.
    scope_snapshot = await _resolve_oauth_scope_snapshot(
        db=db,
        user_id=user_id,
        connector_id=connector_id,
        state_payload=state_payload,
        connector_config=connector_config,
        token_data=token_data,
    )

    config_updates: dict[str, Any] = {
        "auth_type": "oauth2",
        "selected_auth_mode": "oauth2",
    }

    if scope_snapshot is not None:
        config_updates["oauth_scopes"] = scope_snapshot
    dcr_metadata = state_payload.get("dynamic_client_metadata")
    if isinstance(dcr_metadata, dict):
        config_updates.update(
            {
                key: value
                for key, value in dcr_metadata.items()
                if key
                in {
                    "oauth_client_id",
                    "oauth_issuer",
                    "oauth_registration_endpoint",
                    "oauth_redirect_uri",
                    "oauth_registered_at",
                }
                and isinstance(value, str)
                and value.strip()
            }
        )

    runtime_env_overrides = _extract_runtime_env_overrides(connector_config, token_data)
    await connector_registry.persist_token(
        db,
        user_id,
        connector_id,
        display_name=state_payload.get("display_name", connector_id),
        access_token=access_token,
        refresh_token=resolved_refresh_token,
        expires_in=token_data.get("expires_in"),
        runtime_env_overrides=runtime_env_overrides,
        config_updates=config_updates,
    )
    try:
        await _await_post_commit_projection(
            _emit_connector_sync_event(
                user_id=str(user_id),
                connector_id=connector_id,
                action="connected",
                data={"source": source},
            )
        )
    except Exception as exc:
        logger.warning(
            "OAuth token committed but connector refresh event failed: connector=%s error_type=%s",
            connector_id,
            type(exc).__name__,
        )
    return await _attempt_post_oauth_tool_registration(
        db=db,
        user_id=user_id,
        connector_id=connector_id,
        connector_config=connector_config,
    )


def _oauth_callback_allows_redirect_uri_variants(state_payload: dict[str, Any]) -> bool:
    return bool(state_payload.get("allow_redirect_uri_variants", True))


class _OneShotLoopbackHTTPServer(HTTPServer):
    """Loopback-only HTTP server that cannot share a live port on Windows."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        exclusive_addr_use = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if os.name == "nt" and exclusive_addr_use is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive_addr_use, 1)
        super().server_bind()


def _start_ephemeral_auth_server(target_url_base: str, *, port: int) -> int:
    """Synchronously bind a one-shot OAuth loopback listener and return its actual port."""

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if "?" in self.path:
                query = self.path.split("?", 1)[1]
                target = f"{target_url_base}?{query}"
            else:
                target = target_url_base

            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Connection", "close")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format_string: str, *args: Any) -> None:
            del format_string, args

    # HTTPServer binds and starts listening in its constructor. Do this on the
    # request thread so an occupied/invalid port fails before an auth URL is
    # returned to the caller.
    server = _OneShotLoopbackHTTPServer(("localhost", port), RedirectHandler)
    bound_port = int(server.server_address[1])

    def run_server() -> None:
        try:
            server.handle_request()
        except Exception:
            logger.exception("OAuth loopback listener failed while serving port %s", bound_port)
        finally:
            server.server_close()

    thread = threading.Thread(
        target=run_server,
        name=f"oauth-loopback-{bound_port}",
        daemon=True,
    )
    try:
        thread.start()
    except RuntimeError:
        server.server_close()
        raise

    return bound_port

@router.post("/{connector_id}/start", response_model=OAuthStartResponse, name="connector_auth_start")
@router.get("/{connector_id}/start", response_model=OAuthStartResponse, include_in_schema=False)
async def start_connector_oauth(
    connector_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OAuthStartResponse:
    connector_config = _get_connector_config(connector_id)

    if not _connector_supports_auth_mode(connector_config, "oauth2"):
        raise HTTPException(status_code=400, detail="Connector does not support OAuth2")

    client_id, client_secret = await _resolve_oauth_client_credentials(
        db=db,
        user_id=current_user.user_id,
        connector_config=connector_config,
    )

    handler = connector_registry.get_handler(connector_id)
    auth_policy: dict[str, Any] = {}
    if handler and hasattr(handler, "get_auth_policy"):
        auth_policy = handler.get_auth_policy() or {}
        if client_id is None:
            client_id = auth_policy.get("client_id", client_id)
        if client_secret is None:
            client_secret = auth_policy.get("client_secret", client_secret)
    elif handler and hasattr(handler, "get_client_credentials"):
        creds = handler.get_client_credentials()
        if creds:
            client_id = creds.get("client_id", client_id)
            client_secret = creds.get("client_secret", client_secret)

    base_url = _resolve_public_backend_base_url(request)
    explicit_redirect_uri = await _resolve_connector_redirect_uri(
        db=db,
        user_id=current_user.user_id,
        connector_id=connector_id,
        connector_config=connector_config,
    )

    require_explicit_redirect_uri = bool(
        auth_policy.get(
            "require_explicit_redirect_uri",
            connector_config.get("require_explicit_redirect_uri", False),
        )
    )
    if require_explicit_redirect_uri and not explicit_redirect_uri:
        raise HTTPException(
            status_code=428,
            detail={
                "error": "redirect_uri_not_configured",
                "message": f"{connector_config.get('display_name', connector_id)} OAuth redirect URI is not configured for this user.",
                "connector_id": connector_id,
                "redirect_uri_env": connector_config.get("redirect_uri_env"),
                "metadata": connector_config.get("metadata") if isinstance(connector_config.get("metadata"), dict) else {},
                "hint": "Set provider redirect URL, then save the same value to redirect_uri_env.",
            },
        )

    redirect_strategy = auth_policy.get("redirect_strategy") or connector_config.get("redirect_strategy")
    configured_loopback_port = auth_policy.get("loopback_port")
    if configured_loopback_port is None:
        configured_loopback_port = connector_config.get("loopback_port")
    if configured_loopback_port is None:
        configured_loopback_port = 51121
    omit_redirect_uri = bool(auth_policy.get("omit_redirect_uri") or connector_config.get("omit_redirect_uri"))
    force_include_redirect_uri = bool(
        auth_policy.get(
            "force_include_redirect_uri",
            connector_config.get("force_include_redirect_uri", False),
        )
    )
    if force_include_redirect_uri:
        omit_redirect_uri = False

    if explicit_redirect_uri:
        redirect_uri = explicit_redirect_uri
        omit_redirect_uri = False
    elif redirect_strategy == "loopback":
        if isinstance(configured_loopback_port, bool):
            requested_loopback_port = -1
        else:
            try:
                requested_loopback_port = int(configured_loopback_port)
            except (TypeError, ValueError):
                requested_loopback_port = -1
        if not 0 <= requested_loopback_port <= 65535:
            raise HTTPException(
                status_code=500,
                detail={
                    "error": "oauth_loopback_port_invalid",
                    "message": "OAuth loopback_port must be an integer between 0 and 65535.",
                    "connector_id": connector_id,
                    "loopback_port": configured_loopback_port,
                },
            )

        try:
            bound_loopback_port = _start_ephemeral_auth_server(
                f"{base_url}/api/v1/connectors/auth/universal-callback",
                port=requested_loopback_port,
            )
        except OSError as exc:
            logger.warning(
                "OAuth loopback listener bind failed: connector=%s port=%s error=%s",
                connector_id,
                requested_loopback_port,
                exc,
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "oauth_loopback_listener_unavailable",
                    "message": "OAuth loopback callback listener could not be started.",
                    "connector_id": connector_id,
                    "loopback_port": requested_loopback_port,
                },
            ) from exc
        redirect_uri = f"http://localhost:{bound_loopback_port}/callback"
    elif redirect_strategy == "oob":
        redirect_uri = "urn:ietf:wg:oauth:2.0:oob"
    else:
        redirect_uri = f"{base_url}/api/v1/connectors/auth/universal-callback"

    authorization_endpoint = _require_https_oauth_endpoint(
        connector_config.get("authorization_url"),
        field="authorization_url",
    )
    token_endpoint = _require_https_oauth_endpoint(connector_config.get("token_url"), field="token_url")
    oauth_resource = connector_config.get("oauth_resource")
    if oauth_resource:
        oauth_resource = _require_https_oauth_endpoint(oauth_resource, field="resource")

    raw_scopes = auth_policy.get("scopes") or connector_config.get("scopes", [])
    if isinstance(raw_scopes, str):
        scopes = [raw_scopes.strip()] if raw_scopes.strip() else []
    elif isinstance(raw_scopes, (list, tuple)):
        scopes = [str(scope).strip() for scope in raw_scopes if str(scope).strip()]
    else:
        scopes = []
    requested_scopes = list(normalize_oauth_scopes(raw_scopes))

    dynamic_client_metadata: dict[str, str] | None = None
    if client_id is None and _get_dynamic_client_registration_config(connector_config) is not None:
        if omit_redirect_uri or not redirect_uri:
            raise HTTPException(
                status_code=500,
                detail="Dynamic OAuth client registration requires an exact redirect URI",
            )
        client_id, dynamic_client_metadata = await _resolve_dynamic_oauth_client(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            connector_config=connector_config,
            redirect_uri=redirect_uri,
            scopes=scopes,
        )
        client_secret = None

    oauth_token_policy = get_connector_oauth_token_policy(
        connector_config,
        mode=AUTH_MODE_OAUTH2,
    )
    token_request_auth_method = oauth_token_policy.callback.client_auth_method
    requires_client_secret = token_request_auth_method in {"client_secret_post", "basic"}
    if client_id is None or (requires_client_secret and client_secret is None):
        required_fields = ["client_id"]
        if requires_client_secret:
            required_fields.append("client_secret")
        raise HTTPException(
            status_code=428,
            detail={
                "error": "credentials_not_configured",
                "message": "OAuth 클라이언트 자격 증명이 설정되지 않았습니다.",
                "required_fields": required_fields,
                "connector_id": connector_id,
                "connector_name": connector_config.get("display_name", connector_id),
                "client_id_env": connector_config.get("client_id_env"),
                "client_secret_env": connector_config.get("client_secret_env"),
                "redirect_uri_env": connector_config.get("redirect_uri_env"),
                "metadata": connector_config.get("metadata") if isinstance(connector_config.get("metadata"), dict) else {},
            },
        )

    pkce = _generate_pkce_pair()
    state = secrets.token_urlsafe(32)
    params: dict[str, Any] = {
        "response_type": "code",
        "client_id": client_id,
        "state": state,
    }
    if not omit_redirect_uri and redirect_uri:
        params["redirect_uri"] = redirect_uri

    use_pkce = oauth_token_policy.callback.use_pkce
    if "use_pkce" in auth_policy:
        use_pkce = bool(auth_policy.get("use_pkce"))
    if redirect_strategy == "loopback":
        use_pkce = True
    if use_pkce:
        params.update(
            {
                "code_challenge": pkce["challenge"],
                "code_challenge_method": "S256",
            }
        )

    if scopes:
        params["scope"] = " ".join(str(scope).strip() for scope in scopes if str(scope).strip())
    user_scopes = auth_policy.get("user_scopes") or connector_config.get("user_scopes", [])
    if user_scopes:
        params["user_scope"] = ",".join(str(scope).strip() for scope in user_scopes if str(scope).strip())
    if oauth_resource:
        params["resource"] = oauth_resource

    params.update(auth_policy.get("extra_params") or {})
    params.update(connector_config.get("extra_params") or {})

    authorization_url = f"{authorization_endpoint}?{urlencode(params, doseq=True)}"
    logger.info(
        "OAuth start prepared: connector=%s base_url=%s redirect_uri=%s omit_redirect_uri=%s auth_url_host=%s dcr=%s",
        connector_id,
        base_url,
        redirect_uri,
        omit_redirect_uri,
        authorization_endpoint,
        dynamic_client_metadata is not None,
    )

    oauth_lock = _get_oauth_connector_lock(current_user.user_id, connector_id)
    async with oauth_lock:
        oauth_key = _oauth_connector_key(current_user.user_id, connector_id)
        oauth_generation = _oauth_connector_generations.get(oauth_key, 0) + 1
        _oauth_connector_generations[oauth_key] = oauth_generation
        async with _state_lock:
            stale_states = [
                stale_state
                for stale_state, payload in _oauth_states.items()
                if payload.get("user_id") == oauth_key[0] and payload.get("connector_id") == connector_id
            ]
            for stale_state in stale_states:
                stale_payload = _oauth_states.pop(stale_state, None)
                if stale_payload:
                    _remember_oauth_terminal_attempt_locked(
                        stale_state,
                        stale_payload,
                        status="superseded",
                    )
            _oauth_states[state] = {
                "user_id": str(current_user.user_id),
                "connector_id": connector_id,
                "token_endpoint": token_endpoint,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": pkce["verifier"],
                "use_pkce": use_pkce,
                "token_request_auth_method": token_request_auth_method,
                "token_request_body_format": oauth_token_policy.callback.request_encoding,
                "redirect_uri": redirect_uri,
                "omit_redirect_uri": omit_redirect_uri,
                "oauth_resource": oauth_resource,
                "dynamic_client_metadata": dynamic_client_metadata,
                "allow_redirect_uri_variants": not bool(dynamic_client_metadata)
                and not force_include_redirect_uri,
                "display_name": connector_config.get("display_name", connector_id),
                "description": connector_config.get("description"),
                "connector_type": connector_config.get("connector_type"),
                "oauth_generation": oauth_generation,

                "requested_scopes": requested_scopes,
            }

    return OAuthStartResponse(authorization_url=authorization_url, state=state, oauth_attempt_id=state)


@router.post(
    "/{connector_id}/attempt/cancel",
    response_model=OAuthAttemptCancelResponse,
    name="connector_auth_attempt_cancel",
)
async def cancel_connector_oauth_attempt(
    connector_id: str,
    payload: OAuthAttemptCancelRequest,
    current_user: User = Depends(get_current_user),
) -> OAuthAttemptCancelResponse:
    state = payload.oauth_attempt_id.strip()
    owner, terminal, completion = await _acquire_oauth_attempt_handle(
        state,
        connector_id=connector_id,
    )
    if terminal and (
        terminal.get("user_id") != str(current_user.user_id)
        or terminal.get("connector_id") != connector_id
    ):
        owner = None
        terminal = None
        completion = None
    if owner is None:
        if terminal and completion is not None:
            terminal = await asyncio.shield(completion)
        return OAuthAttemptCancelResponse(
            connector_id=connector_id,
            oauth_attempt_id=state,
            cancelled=bool(terminal and terminal.get("status") == "cancelled"),
            terminal_status=terminal.get("status") if terminal else None,
        )

    owner_user_id, owner_connector_id = owner
    if owner_user_id != current_user.user_id or owner_connector_id != connector_id:
        return OAuthAttemptCancelResponse(
            connector_id=connector_id,
            oauth_attempt_id=state,
            cancelled=False,
            terminal_status=None,
        )

    oauth_lock = _get_oauth_connector_lock(owner_user_id, owner_connector_id)
    async with oauth_lock:
        state_payload = await _consume_oauth_state(state, connector_id=connector_id)
        if state_payload is None:
            if completion is not None:
                terminal = await asyncio.shield(completion)
            else:
                terminal = await _get_oauth_terminal_attempt(state)
            return OAuthAttemptCancelResponse(
                connector_id=connector_id,
                oauth_attempt_id=state,
                cancelled=bool(terminal and terminal.get("status") == "cancelled"),
                terminal_status=terminal.get("status") if terminal else None,
            )
        async with _state_lock:
            terminal = _remember_oauth_terminal_attempt_locked(
                state,
                state_payload,
                status="cancelled",
            )

    return OAuthAttemptCancelResponse(
        connector_id=connector_id,
        oauth_attempt_id=state,
        cancelled=True,
        terminal_status=terminal["status"],
    )


@router.get("/{connector_id}/callback", name="connector_auth_callback")
async def complete_connector_oauth(
    request: Request,
    connector_id: str,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    # Standard callback handler (kept for compatibility)
    oauth_error, oauth_error_description = _extract_oauth_error(request)
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    if oauth_error or not code or not state:
        error_summary = summarize_oauth_error_payload(
            {"error": oauth_error, "error_description": oauth_error_description},
            default_error="oauth_callback_failed",
        )
        if oauth_error:
            logger.warning(
                "OAuth callback error for connector=%s state_id=%s error=%s",
                connector_id,
                fingerprint_secret(state, namespace="oauth_state_token"),
                error_summary,
            )
        async with _admit_oauth_callback_attempt(state, connector_id=connector_id) as (state_payload, terminal):
            if state_payload is not None:
                await _set_oauth_terminal_attempt_status(state, "callback_error")
        callback_data: dict[str, Any] = {"oauth_attempt_id": state} if state else {}
        terminal_error = _oauth_terminal_error(terminal) if state_payload is None else None
        if terminal_error:
            callback_data["error"] = terminal_error
        return _get_oauth_complete_response(connector_id, "error", data=callback_data or None)

    async with _admit_oauth_callback_attempt(state, connector_id=connector_id) as (state_payload, terminal):
        if not state_payload:
            callback_data = {"oauth_attempt_id": state}
            terminal_error = _oauth_terminal_error(terminal)
            if terminal_error:
                callback_data["error"] = terminal_error
            return _get_oauth_complete_response(connector_id, "error", data=callback_data)

        try:
            async with httpx.AsyncClient() as client:
                request_kwargs = _build_token_exchange_request_kwargs(state_payload=state_payload, code=code)
                token_resp = await client.post(
                    state_payload["token_endpoint"],
                    **request_kwargs,
                )
                token_resp.raise_for_status()
                token_data = token_resp.json()
        except httpx.HTTPError as exc:
            await _set_oauth_terminal_attempt_status(state, "token_exchange_failed")
            logger.error("OAuth token exchange failed: %s", _extract_token_error(exc))
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )

        if not token_data.get("access_token"):
            await _set_oauth_terminal_attempt_status(state, "token_response_invalid")
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )

        user_id = UUID(state_payload["user_id"])
        try:
            callback_connector_config = _get_connector_config(connector_id)
            tool_registration = await _finalize_oauth_connector(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                state_payload=state_payload,
                connector_config=callback_connector_config,
                token_data=token_data,
                source="connector_oauth_callback",
            )
        except Exception as exc:
            await db.rollback()
            await _set_oauth_terminal_attempt_status(state, "finalization_failed")
            logger.error(
                "Failed to finalize OAuth connector %s (error_type=%s)",
                connector_id,
                type(exc).__name__,
            )
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )
        await _set_oauth_terminal_attempt_status(state, "completed")

    callback_data = {"oauth_attempt_id": state}
    if tool_registration:
        callback_data["tool_registration"] = tool_registration
    return _get_oauth_complete_response(connector_id, "success", data=callback_data)


@router.get("/universal-callback", name="connector_universal_auth_callback")
async def universal_connector_oauth_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    """범용 OAuth 콜백 핸들러."""
    oauth_error, oauth_error_description = _extract_oauth_error(request)
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    if oauth_error or not code or not state:
        error_summary = summarize_oauth_error_payload(
            {"error": oauth_error, "error_description": oauth_error_description},
            default_error="oauth_callback_failed",
        )
        async with _admit_oauth_callback_attempt(state) as (state_payload, terminal):
            callback_connector_id = str(
                (state_payload or terminal or {}).get("connector_id") or "unknown"
            )
            if state_payload is not None:
                await _set_oauth_terminal_attempt_status(state, "callback_error")
        if oauth_error:
            logger.warning(
                "Universal OAuth callback error: connector=%s state_id=%s error=%s",
                callback_connector_id,
                fingerprint_secret(state, namespace="oauth_state_token"),
                error_summary,
            )
        callback_data: dict[str, Any] = {"oauth_attempt_id": state} if state else {}
        terminal_error = _oauth_terminal_error(terminal) if state_payload is None else None
        if terminal_error:
            callback_data["error"] = terminal_error
        return _get_oauth_complete_response(
            callback_connector_id,
            "error",
            data=callback_data or None,
        )

    async with _admit_oauth_callback_attempt(state) as (state_payload, terminal):
        connector_id = str((state_payload or terminal or {}).get("connector_id") or "unknown")
        if not state_payload:
            callback_data = {"oauth_attempt_id": state}
            terminal_error = _oauth_terminal_error(terminal)
            if terminal_error:
                callback_data["error"] = terminal_error
            return _get_oauth_complete_response(connector_id, "error", data=callback_data)

        async def _try_token_exchange(redirect_uri: str | None = None):
            request_kwargs = _build_token_exchange_request_kwargs(
                state_payload=state_payload,
                code=code,
                redirect_uri=redirect_uri,
            )
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    state_payload["token_endpoint"],
                    **request_kwargs,
                )
                if resp.status_code >= 400:
                    logger.error(
                        "Token exchange failed: %s",
                        summarize_oauth_error_response(resp, default_error="token_exchange_failed"),
                    )
                resp.raise_for_status()
                return resp.json()

        token_data = None
        last_error = None
        try:
            token_data = await _try_token_exchange(state_payload.get("redirect_uri"))
        except httpx.HTTPError as exc:
            last_error = exc
            logger.warning(
                "Initial token exchange failed: %s. Retrying with URI variants...",
                _extract_token_error(exc),
            )
            if state_payload.get("omit_redirect_uri") or not _oauth_callback_allows_redirect_uri_variants(state_payload):
                await _set_oauth_terminal_attempt_status(state, "token_exchange_failed")
                logger.error(
                    "Token exchange failed without redirect URI fallback for connector=%s: %s",
                    connector_id,
                    _extract_token_error(exc),
                )
                return _get_oauth_complete_response(
                    connector_id,
                    "error",
                    data={"oauth_attempt_id": state},
                )

            original_uri = str(state_payload.get("redirect_uri") or "")
            base_variants = [original_uri]
            if "localhost" in original_uri:
                base_variants.append(original_uri.replace("localhost", "127.0.0.1"))
            elif "127.0.0.1" in original_uri:
                base_variants.append(original_uri.replace("127.0.0.1", "localhost"))

            variants: list[str] = []
            for uri in base_variants:
                variants.append(uri.rstrip("/") if uri.endswith("/") else uri + "/")
                variants.append(uri)
            unique_variants = sorted(set(variants) - {original_uri})
            for uri in unique_variants:
                try:
                    logger.info("Retrying token exchange with redirect_uri: %s", uri)
                    token_data = await _try_token_exchange(uri)
                    logger.info("Token exchange successful with variant URI")
                    break
                except httpx.HTTPError:
                    continue

        if not token_data:
            await _set_oauth_terminal_attempt_status(state, "token_exchange_failed")
            logger.error(
                "All token exchange attempts failed. Last error: %s",
                _extract_token_error(last_error) if last_error else "None",
            )
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )

        if not token_data.get("access_token"):
            await _set_oauth_terminal_attempt_status(state, "token_response_invalid")
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )

        user_id = UUID(state_payload["user_id"])
        try:
            callback_connector_config = _get_connector_config(connector_id)
            tool_registration = await _finalize_oauth_connector(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                state_payload=state_payload,
                connector_config=callback_connector_config,
                token_data=token_data,
                source="connector_universal_oauth_callback",
            )
        except Exception as exc:
            await db.rollback()
            await _set_oauth_terminal_attempt_status(state, "finalization_failed")
            logger.error(
                "Failed to finalize OAuth connector %s (error_type=%s)",
                connector_id,
                type(exc).__name__,
            )
            return _get_oauth_complete_response(
                connector_id,
                "error",
                data={"oauth_attempt_id": state},
            )
        await _set_oauth_terminal_attempt_status(state, "completed")

    callback_data = {"oauth_attempt_id": state}
    if tool_registration:
        callback_data["tool_registration"] = tool_registration
    return _get_oauth_complete_response(connector_id, "success", data=callback_data)
