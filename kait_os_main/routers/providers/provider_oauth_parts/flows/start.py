"""OAuth flow handlers for start/callback and last-error endpoints."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from kait_os_main.schemas.user import User
from kait_os_main.services.oauth.flows.openai_codex_device import (
    is_codex_device_protocol,
    start_codex_device_authorization,
)
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from kait_os_main.utils.logger import fingerprint_secret, summarize_oauth_error_payload, summarize_url_for_log
from sqlalchemy.ext.asyncio import AsyncSession

from ..contracts.models import OAuthStartRequest, OAuthStartResponse
from ..core import state as oauth_state
from ..core.callback import _ensure_local_callback_server, _get_callback_html
from ..core.exchange import _exchange_authorization_code, _resolve_client_credentials
from ..core.helpers import (
    _generate_pkce_pair,
    _generate_profile_id,
    _record_oauth_error,
    _resolve_redirect_uri,
    _sanitize_profile_id,
)

logger = logging.getLogger(__name__)


async def _resolve_start_profile_id(
    *,
    payload: OAuthStartRequest | None,
    db: AsyncSession,
    user: User,
    provider: str,
    auth_mode: str,
) -> str:
    """Resolve the token profile slot for connect/add/reauth without UI-specific ID generation."""
    requested_profile_id = _sanitize_profile_id(payload.profile_id) if payload else None
    if payload and payload.profile_id and not requested_profile_id:
        requested_profile_id = _generate_profile_id()
    if requested_profile_id:
        return requested_profile_id

    intent = payload.intent if payload else None
    if intent == "reauth":
        raise HTTPException(status_code=400, detail="OAuth re-authentication requires profile_id")
    if intent == "add":
        existing_profiles = await ProviderOAuthService.list_profiles_async(
            db,
            user.user_id,
            provider,
            auth_mode=auth_mode,
        )
        if not existing_profiles:
            return "default"
        existing_ids = {
            _sanitize_profile_id(str(profile.get("id") or ""))
            for profile in existing_profiles
            if isinstance(profile, dict)
        }
        for _ in range(16):
            candidate = _generate_profile_id()
            if candidate not in existing_ids:
                return candidate
        raise HTTPException(status_code=503, detail="Unable to allocate a unique OAuth profile_id")

    # Legacy/profile-less connect callers retain the original default slot.
    return "default"


async def start_provider_oauth_logic(
    provider: str,
    request: Request,
    payload: OAuthStartRequest | None,
    db: AsyncSession,
    user: User,
) -> OAuthStartResponse:
    requested_auth_mode = payload.auth_mode if payload else None
    auth_mode = ProviderOAuthService.resolve_oauth_auth_mode(provider, requested_auth_mode)
    config = ProviderOAuthService.get_oauth_config(provider, auth_mode=auth_mode)
    if not config:
        raise HTTPException(status_code=404, detail=f"Provider '{provider}' does not support OAuth")

    try:
        oauth_state.set_oauth_loop(asyncio.get_running_loop())
    except RuntimeError:
        if oauth_state._oauth_loop is None:
            oauth_state.set_oauth_loop(None)

    flow = str(config.get("flow") or "authorization_code").lower()
    state = secrets.token_urlsafe(16)

    client_id, client_secret = await _resolve_client_credentials(db, user.user_id, config)
    if not client_id and flow in {"authorization_code", "device_code"}:
        raise HTTPException(status_code=400, detail="OAuth client_id not configured")

    code_verifier = None
    code_challenge = None
    if config.get("pkce"):
        code_verifier, code_challenge = _generate_pkce_pair()

    response_profile_id = await _resolve_start_profile_id(
        payload=payload,
        db=db,
        user=user,
        provider=provider,
        auth_mode=auth_mode,
    )

    if flow == "authorization_code":
        return await _start_authorization_code_oauth(
            provider=provider,
            request=request,
            db=db,
            user=user,
            config=config,
            auth_mode=auth_mode,
            state=state,
            client_id=client_id,
            client_secret=client_secret,
            code_verifier=code_verifier,
            code_challenge=code_challenge,
            response_profile_id=response_profile_id,
        )

    if flow != "device_code":
        raise HTTPException(status_code=400, detail=f"Unsupported OAuth flow: {flow}")

    return await _start_device_code_oauth(
        provider=provider,
        config=config,
        auth_mode=auth_mode,
        state=state,
        client_id=client_id,
        client_secret=client_secret,
        code_verifier=code_verifier,
        code_challenge=code_challenge,
        response_profile_id=response_profile_id,
        user_id=str(user.user_id),
    )


async def _start_authorization_code_oauth(
    *,
    provider: str,
    request: Request,
    db: AsyncSession,
    user: User,
    config: dict[str, Any],
    auth_mode: str | None,
    state: str,
    client_id: str | None,
    client_secret: str | None,
    code_verifier: str | None,
    code_challenge: str | None,
    response_profile_id: str,
) -> OAuthStartResponse:
    auth_url = config.get("auth_url")
    token_url = config.get("token_url")
    if not auth_url or not token_url:
        raise HTTPException(status_code=400, detail="OAuth auth_url/token_url not configured")

    redirect_uri = await _resolve_redirect_uri(
        db=db,
        user_id=user.user_id,
        config=config,
        default_callback_uri=str(request.url_for("provider_oauth_callback")),
    )
    _ensure_local_callback_server(redirect_uri)

    scopes = config.get("scopes") or []
    scope_value = scopes if isinstance(scopes, str) else " ".join(scopes)

    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scope_value,
        "state": state,
    }
    nonce = secrets.token_urlsafe(16) if config.get("include_nonce") else None
    if nonce:
        params["nonce"] = nonce
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    params.update(config.get("auth_params", {}) or {})

    authorization_url = f"{auth_url}?{urlencode(params)}"
    logger.info(
        "[OAuth] Start %s authorization endpoint=%s",
        provider,
        summarize_url_for_log(auth_url),
    )

    async with oauth_state._state_lock:
        oauth_state._oauth_states[state] = {
            "provider": provider,
            "user_id": str(user.user_id),
            "flow": "authorization_code",
            "state": state,
            "token_url": token_url,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": code_verifier,
            "code_challenge": code_challenge,
            "nonce": nonce,
            "config": config,
            "profile_id": response_profile_id,
            "auth_mode": auth_mode,
        }

    return OAuthStartResponse(
        provider=provider,
        flow="authorization_code",
        authorization_url=authorization_url,
        state=state,
        profile_id=response_profile_id,
    )


async def _start_device_code_oauth(
    *,
    provider: str,
    config: dict[str, Any],
    auth_mode: str | None,
    state: str,
    client_id: str | None,
    client_secret: str | None,
    code_verifier: str | None,
    code_challenge: str | None,
    response_profile_id: str,
    user_id: str,
) -> OAuthStartResponse:
    device_code_url = config.get("device_code_url")
    token_url = config.get("token_url")
    if not device_code_url or not token_url:
        raise HTTPException(status_code=400, detail="OAuth device_code_url/token_url not configured")

    scopes = config.get("scopes") or []


    if is_codex_device_protocol(config):
        # Codex device auth is a public-client protocol with a fixed registered
        # client and redirect URI. Do not let legacy UserEnv client credentials
        # from the localhost authorization-code flow alter this exchange.
        device_client_id = str(config.get("client_id") or client_id or "").strip()
        redirect_uri = str(config.get("redirect_uri") or "").strip()
        if not device_client_id:
            raise HTTPException(status_code=400, detail="Codex device OAuth client_id not configured")
        if not redirect_uri:
            raise HTTPException(status_code=400, detail="Codex device OAuth redirect_uri not configured")
        try:
            authorization = await start_codex_device_authorization(
                config=config,
                client_id=device_client_id,
                code_challenge=None,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Device code request failed: {exc}")

        now_ms = int(time.time() * 1000)
        expires_at = ProviderOAuthService._normalize_expires_at(
            now_ms=now_ms,
            expires_in=authorization.expires_in,
            expires_at=None,
            config=config,
        )
        async with oauth_state._state_lock:
            oauth_state._oauth_states[state] = {
                "provider": provider,
                "user_id": user_id,
                "flow": "device_code",
                "token_url": token_url,
                "redirect_uri": redirect_uri,
                "client_id": device_client_id,
                "client_secret": None,
                "code_verifier": None,
                "code_challenge": None,
                "device_auth_id": authorization.device_auth_id,
                "user_code": authorization.user_code,
                "expires_at": expires_at,
                "poll_interval": authorization.interval or 5,
                "next_poll_at": 0,
                "config": config,
                "profile_id": response_profile_id,
                "auth_mode": auth_mode,
            }

        return OAuthStartResponse(
            provider=provider,
            flow="device_code",
            verification_uri=authorization.verification_uri,
            verification_uri_complete=authorization.verification_uri_complete,
            user_code=authorization.user_code,
            interval=authorization.interval,
            expires_at=expires_at,
            state=state,
            profile_id=response_profile_id,
        )
    scope_value = scopes if isinstance(scopes, str) else " ".join(scopes)

    device_payload: dict[str, Any] = {"client_id": client_id}
    if scope_value:
        device_payload["scope"] = scope_value
    if code_challenge:
        device_payload["code_challenge"] = code_challenge
        device_payload["code_challenge_method"] = "S256"

    device_payload.update(config.get("device_code_params", {}) or {})
    if config.get("device_code_state_param"):
        device_payload[config["device_code_state_param"]] = state

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                device_code_url,
                data=device_payload,
                headers={"Accept": "application/json"},
                timeout=15,
            )
            resp.raise_for_status()
            device_data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Device code request failed: {exc}")

    fields = config.get("device_code_fields", {}) if isinstance(config.get("device_code_fields"), dict) else {}
    device_code = device_data.get(fields.get("device_code", "device_code"))
    user_code = device_data.get(fields.get("user_code", "user_code"))
    verification_uri = device_data.get(fields.get("verification_uri", "verification_uri"))
    verification_uri_complete = device_data.get(fields.get("verification_uri_complete", "verification_uri_complete"))
    expires_in_raw = device_data.get(fields.get("expires_in", "expires_in"))
    expires_at_raw = device_data.get(fields.get("expires_at"))
    interval_raw = device_data.get(fields.get("interval", "interval"))

    now_ms = int(time.time() * 1000)
    expires_at = ProviderOAuthService._normalize_expires_at(
        now_ms=now_ms,
        expires_in=expires_in_raw,
        expires_at=expires_at_raw,
        config=config,
    )
    interval = ProviderOAuthService._parse_int(interval_raw)

    if not user_code or not verification_uri:
        raise HTTPException(status_code=400, detail="Device code response incomplete")

    async with oauth_state._state_lock:
        oauth_state._oauth_states[state] = {
            "provider": provider,
            "user_id": user_id,
            "flow": "device_code",
            "token_url": token_url,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": code_verifier,
            "device_code": device_code,
            "user_code": user_code,
            "expires_at": expires_at,
            "config": config,
            "profile_id": response_profile_id,
            "auth_mode": auth_mode,
        }

    return OAuthStartResponse(
        provider=provider,
        flow="device_code",
        verification_uri=verification_uri,
        verification_uri_complete=verification_uri_complete,
        user_code=user_code,
        interval=interval,
        expires_at=expires_at,
        state=state,
        profile_id=response_profile_id,
    )


async def provider_oauth_callback_logic(request: Request, db: AsyncSession):
    code = request.query_params.get("code")
    state = request.query_params.get("state")

    error = request.query_params.get("error")
    error_description = request.query_params.get("error_description")
    error_code = request.query_params.get("error_code") or request.query_params.get("error_code_description")
    error_uri = request.query_params.get("error_uri")

    if not code or not state:
        message = _build_oauth_error_message(error, error_description, error_code, error_uri)
        if message:
            error_summary = summarize_oauth_error_payload(
                {"error": error, "error_description": error_description, "error_code": error_code},
                default_error="oauth_callback_failed",
            )
            logger.warning(
                "[OAuth] Callback error without code/state: %s",
                error_summary,
            )
        return _get_callback_html("unknown", status="error", message=message)

    async with oauth_state._state_lock:
        payload = oauth_state._oauth_states.pop(state, None)

    if not payload:
        error_summary = summarize_oauth_error_payload(
            {"error": error, "error_description": error_description, "error_code": error_code},
            default_error="invalid_oauth_state",
        )
        logger.warning(
            "[OAuth] Callback invalid state. state_id=%s error=%s",
            fingerprint_secret(state, namespace="oauth_state_token"),
            error_summary,
        )
        return _get_callback_html(
            "unknown",
            status="error",
            message=_build_oauth_error_message(error, error_description, error_code, error_uri),
        )

    provider = payload["provider"]
    if error:
        await _record_oauth_error(
            user_id=str(payload.get("user_id")),
            provider=str(provider),
            stage="callback",
            message=error,
            detail={
                "description": error_description,
                "code": error_code,
                "uri": error_uri,
            },
        )
        error_summary = summarize_oauth_error_payload(
            {"error": error, "error_description": error_description, "error_code": error_code},
            default_error="oauth_callback_failed",
        )
        logger.warning(
            "[OAuth] Callback error. provider=%s state_id=%s error=%s",
            provider,
            fingerprint_secret(state, namespace="oauth_state_token"),
            error_summary,
        )
        return _get_callback_html(
            provider,
            status="error",
            message=_build_oauth_error_message(error, error_description, error_code, error_uri),
        )

    success = await _exchange_authorization_code(provider=provider, payload=payload, code=code, db=db)
    return _get_callback_html(provider, status="success" if success else "error")


async def provider_oauth_last_error_logic(provider: str, user: User) -> dict[str, Any]:
    async with oauth_state._oauth_last_errors_lock:
        error = oauth_state._oauth_last_errors.get((str(user.user_id), provider))
    return {"provider": provider, "error": error}


def _build_oauth_error_message(
    error: str | None,
    error_description: str | None,
    error_code: str | None,
    error_uri: str | None,
) -> str | None:
    message_parts: list[str] = []
    if error:
        message_parts.append(f"error={error}")
    if error_description:
        message_parts.append(f"description={error_description}")
    if error_code:
        message_parts.append(f"code={error_code}")
    if error_uri:
        message_parts.append(f"uri={error_uri}")
    return " / ".join(message_parts) if message_parts else None


__all__ = [
    "start_provider_oauth_logic",
    "provider_oauth_callback_logic",
    "provider_oauth_last_error_logic",
]
