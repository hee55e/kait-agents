"""OAuth token exchange and provider-specific post exchange logic."""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from uuid import UUID

import httpx
from kait_os_main.core.common.google_code_assist import (
    build_gemini_cli_headers,
    get_default_tier,
    is_vpc_sc_affected,
    poll_operation,
)
from kait_os_main.services.oauth.provider_oauth_service import OAuthTokenResult, ProviderOAuthService
from kait_os_main.utils.logger import summarize_oauth_error_response
from sqlalchemy.ext.asyncio import AsyncSession

from .helpers import _record_oauth_error, _resolve_user_or_system_env_value
from .state import (
    _ANTIGRAVITY_API_CLIENT,
    _ANTIGRAVITY_API_USER_AGENT,
    _ANTIGRAVITY_CLIENT_METADATA,
    _ANTIGRAVITY_DEFAULT_PROJECT_ID,
    _GEMINI_CODE_ASSIST_ENDPOINT,
    _GEMINI_TIER_FREE,
    _GEMINI_TIER_LEGACY,
    _GEMINI_TIER_STANDARD,
)

logger = logging.getLogger(__name__)
async def _discover_gemini_project_id(access_token: str) -> str:
    env_project = os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT_ID")
    headers = build_gemini_cli_headers(access_token, model="unknown")

    load_body: dict[str, Any] = {
        "cloudaicompanionProject": env_project,
        "metadata": {
            "ideType": "IDE_UNSPECIFIED",
            "platform": "PLATFORM_UNSPECIFIED",
            "pluginType": "GEMINI",
            "duetProject": env_project,
        },
    }

    data: dict[str, Any] = {}
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{_GEMINI_CODE_ASSIST_ENDPOINT}/v1internal:loadCodeAssist",
            headers=headers,
            json=load_body,
            timeout=30,
        )
        if not response.is_success:
            try:
                error_payload = response.json()
            except Exception:
                error_payload = None
            if is_vpc_sc_affected(error_payload):
                data = {"currentTier": {"id": _GEMINI_TIER_STANDARD}}
            else:
                raise RuntimeError(f"loadCodeAssist failed: {response.status_code} {response.reason_phrase}")
        else:
            data = response.json()

    if isinstance(data.get("currentTier"), dict):
        project = data.get("cloudaicompanionProject")
        if isinstance(project, str) and project:
            return project
        if isinstance(project, dict) and project.get("id"):
            return str(project["id"])
        if env_project:
            return env_project
        raise RuntimeError("This account requires GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID to be set.")

    tier = get_default_tier(data.get("allowedTiers"), legacy_tier_id=_GEMINI_TIER_LEGACY)
    tier_id = tier.get("id") or _GEMINI_TIER_FREE
    if tier_id != _GEMINI_TIER_FREE and not env_project:
        raise RuntimeError("This account requires GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID to be set.")

    onboard_body: dict[str, Any] = {
        "tierId": tier_id,
        "metadata": {
            "ideType": "IDE_UNSPECIFIED",
            "platform": "PLATFORM_UNSPECIFIED",
            "pluginType": "GEMINI",
        },
    }
    if tier_id != _GEMINI_TIER_FREE and env_project:
        onboard_body["cloudaicompanionProject"] = env_project
        onboard_body["metadata"]["duetProject"] = env_project

    async with httpx.AsyncClient() as client:
        onboard_response = await client.post(
            f"{_GEMINI_CODE_ASSIST_ENDPOINT}/v1internal:onboardUser",
            headers=headers,
            json=onboard_body,
            timeout=30,
        )
        if not onboard_response.is_success:
            raise RuntimeError(f"onboardUser failed: {onboard_response.status_code} {onboard_response.reason_phrase}")
        lro = onboard_response.json()

    if not lro.get("done") and lro.get("name"):
        lro = await poll_operation(lro["name"], headers, endpoint=_GEMINI_CODE_ASSIST_ENDPOINT)

    project = lro.get("response", {}).get("cloudaicompanionProject", {})
    project_id = project.get("id") if isinstance(project, dict) else None
    if project_id:
        return str(project_id)
    if env_project:
        return env_project

    raise RuntimeError(
        "Could not discover or provision a Google Cloud project. Set GOOGLE_CLOUD_PROJECT or GOOGLE_CLOUD_PROJECT_ID."
    )


async def _discover_antigravity_project_id(access_token: str) -> str:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": _ANTIGRAVITY_API_USER_AGENT,
        "X-Goog-Api-Client": _ANTIGRAVITY_API_CLIENT,
        "Client-Metadata": _ANTIGRAVITY_CLIENT_METADATA,
    }
    load_body = {
        "metadata": {
            "ideType": "IDE_UNSPECIFIED",
            "platform": "PLATFORM_UNSPECIFIED",
            "pluginType": "GEMINI",
        }
    }

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                f"{_GEMINI_CODE_ASSIST_ENDPOINT}/v1internal:loadCodeAssist",
                headers=headers,
                json=load_body,
                timeout=30,
            )
        except Exception as exc:
            logger.warning(
                "[OAuth] Antigravity project discovery request failed. fallback=%s err=%s",
                _ANTIGRAVITY_DEFAULT_PROJECT_ID,
                exc,
            )
            return _ANTIGRAVITY_DEFAULT_PROJECT_ID

        if not response.is_success:
            logger.warning(
                "[OAuth] Antigravity project discovery failed (%s %s). fallback=%s",
                response.status_code,
                response.reason_phrase,
                _ANTIGRAVITY_DEFAULT_PROJECT_ID,
            )
            return _ANTIGRAVITY_DEFAULT_PROJECT_ID

        data = response.json()

    project = data.get("cloudaicompanionProject")
    if isinstance(project, str) and project:
        return project
    if isinstance(project, dict) and project.get("id"):
        return str(project["id"])

    logger.warning(
        "[OAuth] Antigravity project ID missing in response. fallback=%s",
        _ANTIGRAVITY_DEFAULT_PROJECT_ID,
    )
    return _ANTIGRAVITY_DEFAULT_PROJECT_ID


async def _apply_post_exchange(
    provider: str,
    token: OAuthTokenResult,
    config: dict[str, Any],
) -> OAuthTokenResult:
    post_exchange = config.get("post_exchange") or {}
    post_type = post_exchange.get("type")

    if post_type == "google_gemini_cli":
        project_id = await _discover_gemini_project_id(token.access_token)
        return OAuthTokenResult(
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=token.expires_at,
            token_type=token.token_type,
            scope=token.scope,
            base_url=token.base_url,
            resource_url=token.resource_url,
            project_id=project_id,
        )

    if post_type == "google_antigravity":
        project_id = await _discover_antigravity_project_id(token.access_token)
        return OAuthTokenResult(
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=token.expires_at,
            token_type=token.token_type,
            scope=token.scope,
            base_url=token.base_url,
            resource_url=token.resource_url,
            project_id=project_id,
        )

    if post_type != "github_copilot":
        return token

    exchange_url = post_exchange.get("token_url") or "https://api.github.com/copilot_internal/v2/token"
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                exchange_url,
                headers={"Accept": "application/json", "Authorization": f"Bearer {token.access_token}"},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.error("Copilot token exchange failed: error_type=%s", type(exc).__name__)
        return token

    copilot_token = data.get("token")
    expires_at_raw = data.get("expires_at")
    if not copilot_token:
        return token

    now_ms = int(time.time() * 1000)
    expires_at = ProviderOAuthService._normalize_expires_at(
        now_ms=now_ms,
        expires_in=None,
        expires_at=expires_at_raw,
        config={"expires_in_is_absolute": True},
    )

    base_url = ProviderOAuthService._derive_copilot_base_url(copilot_token) or post_exchange.get(
        "default_base_url", "https://api.individual.githubcopilot.com"
    )

    return OAuthTokenResult(
        access_token=copilot_token,
        refresh_token=token.access_token,
        expires_at=expires_at,
        base_url=base_url,
    )


async def _exchange_authorization_code(
    *,
    provider: str,
    payload: dict[str, Any],
    code: str,
    db: AsyncSession,
) -> bool:
    config = payload.get("config") or {}
    token_url = payload.get("token_url")
    redirect_uri = payload.get("redirect_uri")
    client_id = payload.get("client_id")
    client_secret = payload.get("client_secret")
    code_verifier = payload.get("code_verifier")
    code_challenge = payload.get("code_challenge")

    if not token_url:
        return False

    token_payload: dict[str, Any] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
    }
    if client_secret:
        token_payload["client_secret"] = client_secret
    if code_verifier:
        token_payload["code_verifier"] = code_verifier
    if config.get("include_code_challenge_in_token_request") and code_challenge:
        token_payload["code_challenge"] = code_challenge
        token_payload["code_challenge_method"] = str(config.get("code_challenge_method") or "S256")
    if config.get("include_state_in_token_request") and payload.get("state"):
        token_payload["state"] = payload["state"]
    token_payload.update(config.get("token_params", {}) or {})

    try:
        request_kwargs = ProviderOAuthService.build_token_request_kwargs(
            token_payload,
            encoding=config.get("token_request_encoding"),
        )
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                token_url,
                timeout=15,
                **request_kwargs,
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        error_summary = summarize_oauth_error_response(exc.response, default_error="token_exchange_failed")
        await _record_oauth_error(
            user_id=str(payload.get("user_id")),
            provider=str(provider),
            stage="token_exchange",
            message=f"status_{exc.response.status_code}",
            detail={"error_summary": error_summary},
        )
        logger.error(
            "OAuth token exchange failed for %s: %s",
            provider,
            error_summary,
        )
        return False
    except Exception as exc:
        await _record_oauth_error(
            user_id=str(payload.get("user_id")),
            provider=str(provider),
            stage="token_exchange",
            message=f"error_type_{type(exc).__name__}",
        )
        logger.error("OAuth token exchange failed for %s: error_type=%s", provider, type(exc).__name__)
        return False

    token = ProviderOAuthService._parse_token_response(data, config)
    try:
        token = await _apply_post_exchange(provider, token, config)
    except Exception as exc:
        logger.error("OAuth post-exchange failed for %s: error_type=%s", provider, type(exc).__name__)
        return False
    if not token.access_token:
        return False

    user_id = UUID(payload["user_id"])
    profile_id = payload.get("profile_id")
    await ProviderOAuthService.store_tokens_async(
        db,
        user_id,
        provider,
        token,
        profile_id=profile_id,
        auth_mode=payload.get("auth_mode"),
    )
    return True


async def _resolve_client_credentials(
    db: AsyncSession,
    user_id: UUID,
    config: dict[str, Any],
) -> tuple[str | None, str | None]:
    manifest_client_id = config.get("client_id")
    manifest_client_secret = config.get("client_secret")

    client_id = await _resolve_user_or_system_env_value(db, user_id, config.get("client_id_env"))
    client_secret = await _resolve_user_or_system_env_value(db, user_id, config.get("client_secret_env"))

    client_id_source = config.get("client_id_source") or config.get("client_credentials_source")
    client_secret_source = config.get("client_secret_source") or config.get("client_credentials_source")
    if (not client_id or not client_secret) and (
        client_id_source == "gemini_cli" or client_secret_source == "gemini_cli"
    ):
        extracted = ProviderOAuthService._extract_gemini_cli_credentials()
        if extracted:
            if not client_id:
                client_id = extracted[0]
            if not client_secret:
                client_secret = extracted[1]

    if not client_id:
        client_id = manifest_client_id
    if not client_secret:
        client_secret = manifest_client_secret

    return client_id, client_secret


__all__ = [
    "_exchange_authorization_code",
    "_resolve_client_credentials",
]
