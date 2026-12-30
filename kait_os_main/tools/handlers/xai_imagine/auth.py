"""xAI Imagine credential resolution for Generate/UTCP media handlers.

The owner contract mirrors the LLM Grok OAuth behavior: reuse an available
xAI OAuth bearer first, then fall back to the xAI API key path.  The handler
keeps this logic outside payload/client code so media execution does not grow a
second auth convention.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from kait_os_main.core.llm_direct.utils import APIKeyManager
from kait_os_main.services.oauth.provider_oauth_service import ProviderOAuthService
from kait_os_main.tools.handlers.common.handler_io import context_value

logger = logging.getLogger(__name__)

CONNECTOR_ID = "xai"
LLM_OAUTH_PROVIDER_ID = "grok"
OAUTH_AUTH_MODE = "oauth"
API_KEY_AUTH_MODE = "api_key"
TOKEN_ENV = "XAI_API_KEY"
OAUTH_ACCESS_TOKEN_ENV = "XAI_OAUTH_ACCESS_TOKEN"
DEFAULT_BASE_URL = "https://api.x.ai/v1"


@dataclass(frozen=True, slots=True)
class XAIResolvedCredentials:
    bearer_token: str
    auth_mode: str
    source: str
    base_url: str = DEFAULT_BASE_URL
    oauth_profile_id: str | None = None

    @property
    def authorization_header(self) -> str:
        return f"Bearer {self.bearer_token}"


def _extract_user_id(context: dict[str, Any] | None) -> UUID | str | None:
    raw_user = context_value(
        context,
        "user",
        "current_user",
        "user_id",
        "owner_user_id",
        "current_user_id",
    )
    if raw_user in (None, ""):
        return None
    if isinstance(raw_user, dict):
        candidate = raw_user.get("user_id") or raw_user.get("id")
    else:
        candidate = getattr(raw_user, "user_id", getattr(raw_user, "id", raw_user))
    if candidate in (None, ""):
        return None
    try:
        return UUID(str(candidate))
    except Exception:
        return str(candidate)


def _user_uuid(value: UUID | str | None) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except Exception:
        return None


def _normalize_base_url(value: Any) -> str | None:
    raw = str(value or "").strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        return raw
    return None


def _coerce_auth_mode(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized in {"oauth", "device_code"}:
        return OAUTH_AUTH_MODE
    if normalized in {"api_key", "apikey", "api-key", "key"}:
        return API_KEY_AUTH_MODE
    return normalized or None


def _oauth_profile_id(params: dict[str, Any]) -> str | None:
    value = params.get("oauth_profile_id") or params.get("oauth_profile")
    normalized = str(value or "").strip()
    return normalized or None


def _explicit_oauth_token(params: dict[str, Any]) -> str | None:
    for key in ("oauth_token", "access_token", "xai_oauth_access_token"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _explicit_api_key(params: dict[str, Any]) -> str | None:
    for key in ("api_key", "xai_api_key", "token"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _credentials_from_oauth_result(
    oauth_result: Any,
    *,
    oauth_profile_id: str | None,
    fallback_base_url: str,
) -> XAIResolvedCredentials | None:
    access_token = getattr(oauth_result, "access_token", None)
    if not isinstance(access_token, str) or not access_token.strip():
        return None
    base_url = (
        _normalize_base_url(getattr(oauth_result, "base_url", None))
        or _normalize_base_url(getattr(oauth_result, "resource_url", None))
        or fallback_base_url
    )
    return XAIResolvedCredentials(
        bearer_token=access_token.strip(),
        auth_mode=OAUTH_AUTH_MODE,
        source="provider_oauth_service:grok->xai",
        base_url=base_url,
        oauth_profile_id=oauth_profile_id,
    )


async def resolve_xai_media_credentials(
    context: dict[str, Any] | None = None,
    *,
    params: dict[str, Any] | None = None,
) -> XAIResolvedCredentials | None:
    """Resolve xAI media bearer credentials with OAuth-first precedence.

    Precedence:
    1. xAI OAuth bearer stored through the Grok LLM OAuth manifest mapping.
    2. Explicit API key in params.
    3. User/system XAI_API_KEY via APIKeyManager.

    `auth_mode=api_key` can intentionally skip OAuth lookup; otherwise OAuth is
    attempted first so Generate media tools behave like LLM Grok OAuth sessions.
    """

    normalized_params = dict(params or {})
    requested_auth_mode = _coerce_auth_mode(
        normalized_params.get("auth_mode") or normalized_params.get("auth_method")
    )
    oauth_profile_id = _oauth_profile_id(normalized_params)
    fallback_base_url = _normalize_base_url(normalized_params.get("base_url")) or DEFAULT_BASE_URL
    user_id = _extract_user_id(context)

    if requested_auth_mode != API_KEY_AUTH_MODE and user_id is not None:
        try:
            oauth_result = ProviderOAuthService.get_access_token_sync(
                LLM_OAUTH_PROVIDER_ID,
                user_id,
                profile_id=oauth_profile_id,
                auth_mode=OAUTH_AUTH_MODE,
            )
            credentials = _credentials_from_oauth_result(
                oauth_result,
                oauth_profile_id=oauth_profile_id,
                fallback_base_url=fallback_base_url,
            )
            if credentials is not None:
                return credentials
        except Exception as exc:  # pragma: no cover - defensive logging only
            logger.warning("[xAIImagine] OAuth token lookup failed: %s", exc)

    if requested_auth_mode != API_KEY_AUTH_MODE:
        explicit_oauth_token = _explicit_oauth_token(normalized_params)
        env_oauth_token = os.getenv(OAUTH_ACCESS_TOKEN_ENV)
        oauth_token = explicit_oauth_token or (
            env_oauth_token.strip() if isinstance(env_oauth_token, str) and env_oauth_token.strip() else None
        )
        if oauth_token:
            return XAIResolvedCredentials(
                bearer_token=oauth_token,
                auth_mode=OAUTH_AUTH_MODE,
                source="explicit_oauth_token" if explicit_oauth_token else f"env:{OAUTH_ACCESS_TOKEN_ENV}",
                base_url=fallback_base_url,
                oauth_profile_id=oauth_profile_id,
            )

    explicit_key = _explicit_api_key(normalized_params)
    db = context_value(context, "db")
    user_uuid = _user_uuid(user_id)
    try:
        api_key = await APIKeyManager.get_api_key(
            CONNECTOR_ID,
            api_key=explicit_key,
            user_id=user_uuid,
            db=db,
        )
    except Exception as exc:  # pragma: no cover - defensive fallback/logging
        logger.warning("[xAIImagine] API-key lookup failed: %s", exc)
        api_key = explicit_key

    if isinstance(api_key, str) and api_key.strip():
        return XAIResolvedCredentials(
            bearer_token=api_key.strip(),
            auth_mode=API_KEY_AUTH_MODE,
            source="api_key",
            base_url=fallback_base_url,
            oauth_profile_id=oauth_profile_id,
        )
    return None


__all__ = [
    "API_KEY_AUTH_MODE",
    "CONNECTOR_ID",
    "DEFAULT_BASE_URL",
    "LLM_OAUTH_PROVIDER_ID",
    "OAUTH_ACCESS_TOKEN_ENV",
    "OAUTH_AUTH_MODE",
    "TOKEN_ENV",
    "XAIResolvedCredentials",
    "resolve_xai_media_credentials",
]
