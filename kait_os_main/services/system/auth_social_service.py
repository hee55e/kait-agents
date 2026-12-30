# 파일명: services/system/auth_social_service.py
"""선택형 소셜 인증 서비스."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from datetime import timedelta
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.config import Config
from kait_os_main.crud.auth import crud_oauth_state, crud_user, crud_user_oauth_account, crud_user_oauth_link_event
from kait_os_main.schemas.auth_social import (
    SocialAuthAuditEvent,
    SocialAuthAuditResponse,
    SocialAuthAccountsResponse,
    SocialAuthAccountStatus,
    SocialAuthCallbackResult,
    SocialAuthCallbackWindowMessage,
    SocialAuthLoginStartRequest,
    SocialAuthProviderInfo,
    SocialAuthProviderManifest,
    SocialAuthProvidersResponse,
    SocialAuthStartRequest,
    SocialAuthStartResponse,
    SocialAuthUnlinkResponse,
)
from kait_os_main.services.system import app_paths
from kait_os_main.utils.auth import generate_pkce
from kait_os_main.utils.datetime_utils import get_utc_now

_MANIFEST_PATH: Path = app_paths.get_package_root() / "core" / "auth" / "providers" / "manifest.json"
_STATE_TTL_SECONDS = 600
_AUDIT_ACTION_LINK = "link"
_AUDIT_ACTION_UNLINK = "unlink"
_AUDIT_STATUS_SUCCESS = "success"
_AUDIT_STATUS_ERROR = "error"
_AUDIT_LIMIT_MIN = 1
_AUDIT_LIMIT_MAX = 100


class _LazyAuthnProxy:
    """authn 런타임 지연 로더.

    목적:
    - auth_social_service import 시 jose/email-validator 같은 선택 의존성을 강제하지 않는다.
    """

    def __init__(self) -> None:
        # 테스트/콜렉션 단계에서 monkeypatch가 __getattr__를 타지 않도록 기본 속성을 선할당한다.
        self.ACCESS_TOKEN_EXPIRE_MINUTES = Config.ACCESS_TOKEN_EXPIRE_MINUTES
        self.create_access_token = self._create_access_token_proxy

    def _create_access_token_proxy(self, *, data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
        from kait_os_main.services.system import authn as authn_runtime

        return authn_runtime.create_access_token(data=data, expires_delta=expires_delta)

    def __getattr__(self, name: str) -> Any:
        from kait_os_main.services.system import authn as authn_runtime

        value = getattr(authn_runtime, name)
        setattr(self, name, value)
        return value


security = _LazyAuthnProxy()


@dataclass(frozen=True)
class _SocialIdentity:
    provider_subject: str
    email: str | None
    email_verified: bool
    profile_data: dict[str, Any]


@dataclass(frozen=True)
class _SocialLoginResult:
    user: Any
    access_token: str
    token_type: str
    linked_during_login: bool


def _load_social_provider_manifest() -> dict[str, SocialAuthProviderManifest]:
    if not _MANIFEST_PATH.exists():
        raise HTTPException(status_code=500, detail=f"Social auth manifest not found: {_MANIFEST_PATH}")

    try:
        with _MANIFEST_PATH.open("r", encoding="utf-8") as file:
            raw = json.load(file)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"Social auth manifest is invalid JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise HTTPException(status_code=500, detail="Social auth manifest root must be an object")

    parsed: dict[str, SocialAuthProviderManifest] = {}
    for provider_key, provider_value in raw.items():
        if not isinstance(provider_key, str):
            raise HTTPException(status_code=500, detail="Social auth provider key must be a string")
        if not isinstance(provider_value, dict):
            raise HTTPException(status_code=500, detail=f"Provider '{provider_key}' config must be an object")

        normalized = provider_key.strip().lower()
        manifest = SocialAuthProviderManifest.model_validate(
            {
                "provider": normalized,
                **provider_value,
            }
        )
        parsed[normalized] = manifest

    return parsed


def _get_provider_config_or_404(provider: str, manifest: dict[str, SocialAuthProviderManifest]) -> SocialAuthProviderManifest:
    provider_key = provider.strip().lower()
    provider_config = manifest.get(provider_key)
    if not provider_config or not provider_config.enabled:
        raise HTTPException(status_code=404, detail=f"Social auth provider '{provider}' is not available")
    return provider_config


def _get_required_oauth_client_id(*, provider_key: str, provider_config: SocialAuthProviderManifest) -> str:
    client_id = os.getenv(provider_config.client_id_env)
    if client_id:
        return client_id
    raise HTTPException(
        status_code=428,
        detail={
            "error": "credentials_not_configured",
            "message": "Social OAuth client_id is not configured.",
            "provider": provider_key,
            "client_id_env": provider_config.client_id_env,
        },
    )


def _get_required_oauth_client_secret(*, provider_key: str, provider_config: SocialAuthProviderManifest) -> str:
    client_secret = os.getenv(provider_config.client_secret_env)
    if client_secret:
        return client_secret
    raise HTTPException(
        status_code=428,
        detail={
            "error": "credentials_not_configured",
            "message": "Social OAuth client_secret is not configured.",
            "provider": provider_key,
            "client_secret_env": provider_config.client_secret_env,
        },
    )


def _is_provider_credentials_configured(provider_config: SocialAuthProviderManifest) -> bool:
    client_id = (os.getenv(provider_config.client_id_env) or "").strip()
    client_secret = (os.getenv(provider_config.client_secret_env) or "").strip()
    return bool(client_id and client_secret)


def list_social_auth_providers_logic() -> SocialAuthProvidersResponse:
    manifest = _load_social_provider_manifest()
    providers = [
        SocialAuthProviderInfo(provider=item.provider, display_name=item.display_name)
        for item in manifest.values()
        if item.enabled and _is_provider_credentials_configured(item)
    ]
    providers.sort(key=lambda item: item.display_name.lower())
    return SocialAuthProvidersResponse(providers=providers)


async def list_social_auth_accounts_logic(*, current_user: Any, db: AsyncSession) -> SocialAuthAccountsResponse:
    manifest = _load_social_provider_manifest()
    mappings = await crud_user_oauth_account.list_by_user(db, user_id=current_user.user_id)
    mappings_by_provider = {mapping.provider: mapping for mapping in mappings}

    accounts: list[SocialAuthAccountStatus] = []
    for provider in sorted((item for item in manifest.values() if item.enabled), key=lambda item: item.display_name.lower()):
        mapping = mappings_by_provider.get(provider.provider)
        accounts.append(
            SocialAuthAccountStatus(
                provider=provider.provider,
                display_name=provider.display_name,
                linked=bool(mapping),
                email=mapping.email if mapping else None,
                email_verified=bool(mapping.email_verified) if mapping else False,
                linked_at=int(mapping.created_at.timestamp() * 1000) if mapping else None,
            )
        )

    return SocialAuthAccountsResponse(accounts=accounts)


async def list_social_auth_audit_logic(
    *,
    current_user: Any,
    db: AsyncSession,
    limit: int = 20,
) -> SocialAuthAuditResponse:
    """현재 사용자 기준 소셜 링크 감사 이벤트를 조회한다."""
    normalized_limit = max(_AUDIT_LIMIT_MIN, min(limit, _AUDIT_LIMIT_MAX))
    events = await crud_user_oauth_link_event.list_by_user(
        db,
        user_id=current_user.user_id,
        limit=normalized_limit,
    )
    return SocialAuthAuditResponse(
        events=[
            SocialAuthAuditEvent(
                event_id=event.oauth_link_event_id,
                provider=event.provider,
                action=event.action,
                status=event.status,
                email=event.email,
                reason=event.reason,
                created_at=int(event.created_at.timestamp() * 1000),
            )
            for event in events
        ]
    )


async def start_social_auth_logic(
    *,
    provider: str,
    request: Request,
    payload: SocialAuthStartRequest,
    current_user: Any,
    db: AsyncSession,
) -> SocialAuthStartResponse:
    if payload.intent != "link":
        raise HTTPException(status_code=400, detail="Social auth supports only intent='link'")
    return await _start_social_auth_intent_logic(
        provider=provider,
        request=request,
        intent="link",
        state_metadata=payload.state_metadata,
        db=db,
        user_id=current_user.user_id,
    )


async def start_social_auth_login_logic(
    *,
    provider: str,
    request: Request,
    payload: SocialAuthLoginStartRequest,
    db: AsyncSession,
) -> SocialAuthStartResponse:
    """로그인 페이지용 소셜 OAuth 시작."""
    return await _start_social_auth_intent_logic(
        provider=provider,
        request=request,
        intent="login",
        state_metadata=payload.state_metadata,
        db=db,
        user_id=None,
    )


async def _start_social_auth_intent_logic(
    *,
    provider: str,
    request: Request,
    intent: str,
    state_metadata: dict[str, str],
    db: AsyncSession,
    user_id: Any | None,
) -> SocialAuthStartResponse:
    provider_key = provider.strip().lower()
    manifest = _load_social_provider_manifest()
    provider_config = _get_provider_config_or_404(provider, manifest)
    client_id = _get_required_oauth_client_id(provider_key=provider_key, provider_config=provider_config)
    _get_required_oauth_client_secret(provider_key=provider_key, provider_config=provider_config)

    state_token = secrets.token_urlsafe(32)
    nonce = None
    code_verifier = None
    code_challenge = None
    if provider_config.pkce:
        code_verifier, code_challenge = generate_pkce()

    redirect_uri = str(request.url_for("social_auth_callback", provider=provider_key))
    now = get_utc_now()
    expires_at = now + timedelta(seconds=_STATE_TTL_SECONDS)

    await crud_oauth_state.create_oauth_state(
        db,
        state_token=state_token,
        provider=provider_key,
        intent=intent,
        redirect_uri=redirect_uri,
        expires_at=expires_at,
        user_id=user_id,
        code_verifier=code_verifier,
        nonce=nonce,
        state_metadata=state_metadata,
    )

    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state_token,
    }
    if provider_config.scopes:
        params["scope"] = " ".join(provider_config.scopes)
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    params.update(provider_config.auth_params)

    authorization_url = f"{provider_config.auth_url}?{urlencode(params)}"
    return SocialAuthStartResponse(
        provider=provider_key,
        authorization_url=authorization_url,
        state=state_token,
        expires_at=int(expires_at.timestamp() * 1000),
    )


async def unlink_social_auth_logic(
    *,
    provider: str,
    current_user: Any,
    db: AsyncSession,
) -> SocialAuthUnlinkResponse:
    """현재 사용자와 provider 소셜 계정 연결을 해제한다."""
    provider_key = provider.strip().lower()
    mapping = await crud_user_oauth_account.get_by_user_and_provider(
        db,
        user_id=current_user.user_id,
        provider=provider_key,
    )
    if not mapping:
        await _record_social_auth_audit_event(
            db=db,
            user_id=current_user.user_id,
            provider=provider_key,
            action=_AUDIT_ACTION_UNLINK,
            status=_AUDIT_STATUS_ERROR,
            reason="Social account is not linked.",
        )
        raise HTTPException(status_code=404, detail="Social account is not linked.")

    provider_subject = mapping.provider_subject
    email = mapping.email
    await crud_user_oauth_account.delete_mapping(db, mapping=mapping)
    await _record_social_auth_audit_event(
        db=db,
        user_id=current_user.user_id,
        provider=provider_key,
        action=_AUDIT_ACTION_UNLINK,
        status=_AUDIT_STATUS_SUCCESS,
        provider_subject=provider_subject,
        email=email,
        reason="Social account unlinked by user request.",
    )

    return SocialAuthUnlinkResponse(
        provider=provider_key,
        unlinked=True,
        message="Social account unlinked successfully.",
    )


async def social_auth_callback_logic(
    *,
    provider: str,
    request: Request,
    db: AsyncSession,
) -> HTMLResponse:
    provider_key = provider.strip().lower()
    manifest = _load_social_provider_manifest()
    provider_config = _get_provider_config_or_404(provider, manifest)

    state_token = request.query_params.get("state")
    code = request.query_params.get("code")
    oauth_error = request.query_params.get("error")
    oauth_error_description = request.query_params.get("error_description")

    if not state_token:
        return _build_error_callback(provider=provider_key, message="Missing OAuth state", status_code=400)

    oauth_state = await crud_oauth_state.get_oauth_state_by_token(db, state_token=state_token)
    if not oauth_state:
        return _build_error_callback(provider=provider_key, message="Invalid OAuth state", status_code=400)

    intent = str(oauth_state.intent or "").strip().lower()
    audit_user_id = oauth_state.user_id if intent == "link" else None
    audit_action = _AUDIT_ACTION_LINK if intent == "link" else None
    now = get_utc_now()
    if oauth_state.provider != provider_key:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message="Provider/state mismatch",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )
    if oauth_state.consumed_at is not None:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message="OAuth state already consumed",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )
    if oauth_state.expires_at <= now:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message="OAuth state expired",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )

    await crud_oauth_state.mark_oauth_state_consumed(db, oauth_state=oauth_state, consumed_at=now)

    if intent not in {"link", "login"}:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message="Unsupported OAuth intent",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )
    if intent == "link" and not oauth_state.user_id:
        return _build_error_callback(provider=provider_key, message="OAuth state has no user context", status_code=400)

    if oauth_error:
        detail = oauth_error_description or oauth_error
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message=f"OAuth provider returned error: {detail}",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )

    if not code:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message="Missing authorization code",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )

    try:
        access_token = await _exchange_authorization_code(
            provider_config=provider_config,
            code=code,
            redirect_uri=oauth_state.redirect_uri,
            code_verifier=oauth_state.code_verifier,
        )
    except ValueError as exc:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message=f"Token exchange failed: {exc}",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )

    try:
        identity = await _fetch_provider_identity(
            provider_key=provider_key,
            provider_config=provider_config,
            access_token=access_token,
        )
    except ValueError as exc:
        return await _build_error_callback_with_audit(
            db=db,
            provider=provider_key,
            message=f"Profile fetch failed: {exc}",
            status_code=400,
            user_id=audit_user_id,
            action=audit_action,
        )

    if intent == "link":
        try:
            await _link_or_update_social_account(
                db=db,
                user_id=oauth_state.user_id,
                provider=provider_key,
                identity=identity,
            )
        except ValueError as exc:
            return await _build_error_callback_with_audit(
                db=db,
                provider=provider_key,
                message=str(exc),
                status_code=409,
                user_id=oauth_state.user_id,
                action=_AUDIT_ACTION_LINK,
                provider_subject=identity.provider_subject,
                email=identity.email,
            )

        await _record_social_auth_audit_event(
            db=db,
            user_id=oauth_state.user_id,
            provider=provider_key,
            action=_AUDIT_ACTION_LINK,
            status=_AUDIT_STATUS_SUCCESS,
            provider_subject=identity.provider_subject,
            email=identity.email,
            reason="Social account linked successfully.",
        )

        return _build_callback_html(
            result=SocialAuthCallbackResult(
                provider=provider_key,
                status="success",
                message="Social account linked successfully.",
                linked=True,
                email=identity.email,
            ),
            status_code=200,
        )

    try:
        login_result = await _resolve_social_login_result(
            db=db,
            provider=provider_key,
            identity=identity,
        )
    except ValueError as exc:
        return _build_error_callback(provider=provider_key, message=str(exc), status_code=409)

    if login_result.linked_during_login:
        await _record_social_auth_audit_event(
            db=db,
            user_id=login_result.user.user_id,
            provider=provider_key,
            action=_AUDIT_ACTION_LINK,
            status=_AUDIT_STATUS_SUCCESS,
            provider_subject=identity.provider_subject,
            email=identity.email,
            reason="Social account linked during login flow.",
        )

    return _build_callback_html(
        result=SocialAuthCallbackResult(
            provider=provider_key,
            status="success",
            message="Social login completed successfully.",
            linked=login_result.linked_during_login,
            email=login_result.user.email,
            access_token=login_result.access_token,
            token_type=login_result.token_type,
        ),
        status_code=200,
    )


async def _exchange_authorization_code(
    *,
    provider_config: SocialAuthProviderManifest,
    code: str,
    redirect_uri: str,
    code_verifier: str | None,
) -> str:
    provider_key = provider_config.provider
    try:
        client_id = _get_required_oauth_client_id(provider_key=provider_key, provider_config=provider_config)
        client_secret = _get_required_oauth_client_secret(provider_key=provider_key, provider_config=provider_config)
    except HTTPException as exc:
        raise ValueError("OAuth client credentials are not configured") from exc

    token_payload: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if code_verifier:
        token_payload["code_verifier"] = code_verifier
    token_payload.update(provider_config.token_params)

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                provider_config.token_url,
                data=token_payload,
                headers={"Accept": "application/json"},
            )
    except Exception as exc:
        raise ValueError(f"Token endpoint request failed ({exc})") from exc

    payload = _parse_oauth_response_payload(response)
    if response.status_code >= 400:
        raise ValueError(_extract_oauth_error_message(payload) or f"HTTP {response.status_code}")

    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("Token response missing access_token")
    return access_token


def _parse_oauth_response_payload(response: httpx.Response) -> dict[str, Any]:
    content_type = (response.headers.get("content-type") or "").lower()
    text = response.text.strip()
    if not text:
        return {}

    if "application/json" in content_type:
        try:
            value = response.json()
            if isinstance(value, dict):
                return value
        except Exception:
            return {}

    if text.startswith("{"):
        try:
            value = json.loads(text)
            if isinstance(value, dict):
                return value
        except Exception:
            return {}

    parsed = dict(parse_qsl(text, keep_blank_values=True))
    return parsed if parsed else {}


def _extract_oauth_error_message(payload: dict[str, Any]) -> str | None:
    for key in ("error_description", "error", "message"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def _fetch_provider_identity(
    *,
    provider_key: str,
    provider_config: SocialAuthProviderManifest,
    access_token: str,
) -> _SocialIdentity:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }
    if provider_key == "github":
        headers["X-GitHub-Api-Version"] = "2022-11-28"

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(provider_config.user_info_url, headers=headers)
            response.raise_for_status()
            profile = response.json()
            if not isinstance(profile, dict):
                raise ValueError("Provider profile response must be an object")

            if provider_key == "google":
                return _build_google_identity(profile)
            if provider_key == "github":
                email, email_verified = await _resolve_github_email(
                    client=client,
                    provider_config=provider_config,
                    headers=headers,
                    profile=profile,
                )
                return _build_github_identity(profile=profile, email=email, email_verified=email_verified)
            if provider_key == "microsoft":
                return _build_microsoft_identity(profile)
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"HTTP {exc.response.status_code}") from exc
    except Exception as exc:
        raise ValueError(str(exc)) from exc

    raise ValueError(f"Unsupported provider '{provider_key}'")


def _build_google_identity(profile: dict[str, Any]) -> _SocialIdentity:
    provider_subject = str(profile.get("sub") or "").strip()
    if not provider_subject:
        raise ValueError("Google profile missing 'sub'")
    email = _normalize_optional_string(profile.get("email"))
    email_verified = bool(profile.get("email_verified"))
    return _SocialIdentity(
        provider_subject=provider_subject,
        email=email,
        email_verified=email_verified,
        profile_data=profile,
    )


def _build_github_identity(*, profile: dict[str, Any], email: str | None, email_verified: bool) -> _SocialIdentity:
    provider_subject = str(profile.get("id") or "").strip()
    if not provider_subject:
        raise ValueError("GitHub profile missing 'id'")
    return _SocialIdentity(
        provider_subject=provider_subject,
        email=email,
        email_verified=email_verified,
        profile_data=profile,
    )


def _build_microsoft_identity(profile: dict[str, Any]) -> _SocialIdentity:
    provider_subject = str(profile.get("id") or "").strip()
    if not provider_subject:
        raise ValueError("Microsoft profile missing 'id'")
    email = _normalize_optional_string(profile.get("mail")) or _normalize_optional_string(profile.get("userPrincipalName"))
    return _SocialIdentity(
        provider_subject=provider_subject,
        email=email,
        email_verified=bool(email),
        profile_data=profile,
    )


async def _resolve_github_email(
    *,
    client: httpx.AsyncClient,
    provider_config: SocialAuthProviderManifest,
    headers: dict[str, str],
    profile: dict[str, Any],
) -> tuple[str | None, bool]:
    direct_email = _normalize_optional_string(profile.get("email"))
    if direct_email:
        return direct_email, False
    if not provider_config.github_emails_url:
        return None, False

    response = await client.get(provider_config.github_emails_url, headers=headers)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        return None, False

    selected: dict[str, Any] | None = None
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("primary") and item.get("email"):
            selected = item
            break
    if selected is None:
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("verified") and item.get("email"):
                selected = item
                break
    if selected is None:
        for item in data:
            if isinstance(item, dict) and item.get("email"):
                selected = item
                break

    if not selected:
        return None, False
    return _normalize_optional_string(selected.get("email")), bool(selected.get("verified"))


def _normalize_optional_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


async def _link_or_update_social_account(
    *,
    db: AsyncSession,
    user_id: Any,
    provider: str,
    identity: _SocialIdentity,
) -> None:
    existing_by_subject = await crud_user_oauth_account.get_by_provider_subject(
        db,
        provider=provider,
        provider_subject=identity.provider_subject,
    )
    if existing_by_subject and existing_by_subject.user_id != user_id:
        raise ValueError("This social account is already linked to another user.")

    existing_for_user = await crud_user_oauth_account.get_by_user_and_provider(db, user_id=user_id, provider=provider)
    if existing_for_user and existing_for_user.provider_subject != identity.provider_subject:
        raise ValueError("Current user already linked a different account for this provider.")

    mapping = existing_by_subject or existing_for_user
    if mapping:
        await crud_user_oauth_account.update_mapping(
            db,
            mapping=mapping,
            email=identity.email,
            email_verified=identity.email_verified,
            profile_data=identity.profile_data,
        )
        return

    await crud_user_oauth_account.create_mapping(
        db,
        user_id=user_id,
        provider=provider,
        provider_subject=identity.provider_subject,
        email=identity.email,
        email_verified=identity.email_verified,
        profile_data=identity.profile_data,
    )


async def _resolve_social_login_result(
    *,
    db: AsyncSession,
    provider: str,
    identity: _SocialIdentity,
) -> _SocialLoginResult:
    linked_during_login = False
    mapping_by_subject = await crud_user_oauth_account.get_by_provider_subject(
        db,
        provider=provider,
        provider_subject=identity.provider_subject,
    )

    if mapping_by_subject:
        user = await crud_user.get_user(db, mapping_by_subject.user_id)
        if not user:
            raise ValueError("Linked user account not found.")
        await _link_or_update_social_account(
            db=db,
            user_id=user.user_id,
            provider=provider,
            identity=identity,
        )
    else:
        normalized_email = _normalize_social_email(identity.email)
        if not normalized_email:
            raise ValueError(
                "No linked account found and provider email is unavailable. "
                "Sign in locally first, then link this provider in account settings."
            )

        user = await crud_user.get_user_by_email(db, email=normalized_email)
        if user is None:
            user = await _create_user_from_social_identity(
                db=db,
                provider=provider,
                identity=identity,
                normalized_email=normalized_email,
            )
        await _link_or_update_social_account(
            db=db,
            user_id=user.user_id,
            provider=provider,
            identity=identity,
        )
        linked_during_login = True

    if not user.is_active:
        raise ValueError("User account is inactive.")

    access_token = _issue_login_access_token(user.email)
    return _SocialLoginResult(
        user=user,
        access_token=access_token,
        token_type="bearer",
        linked_during_login=linked_during_login,
    )


def _normalize_social_email(email: str | None) -> str | None:
    normalized = _normalize_optional_string(email)
    if not normalized:
        return None
    return normalized.lower()


async def _create_user_from_social_identity(
    *,
    db: AsyncSession,
    provider: str,
    identity: _SocialIdentity,
    normalized_email: str,
) -> Any:
    # Optional validation dependencies(email-validator)로 인해 모듈 import 단계가 깨지지 않도록 지연 임포트한다.
    from kait_os_main.schemas.user import UserCreate

    full_name = _extract_social_full_name(provider=provider, profile_data=identity.profile_data)
    user_create = UserCreate(
        email=normalized_email,
        password=_generate_social_login_password(),
        full_name=full_name,
        username=None,
        description=None,
        profile_image_url=None,
        profile_data={},
    )
    return await crud_user.create_user(db=db, user_data=user_create)


def _generate_social_login_password() -> str:
    return f"social-{secrets.token_urlsafe(48)}"


def _extract_social_full_name(*, provider: str, profile_data: dict[str, Any]) -> str | None:
    if provider == "google":
        return _normalize_optional_string(profile_data.get("name"))
    if provider == "github":
        return _normalize_optional_string(profile_data.get("name")) or _normalize_optional_string(profile_data.get("login"))
    if provider == "microsoft":
        return _normalize_optional_string(profile_data.get("displayName"))
    return _normalize_optional_string(profile_data.get("name"))


def _issue_login_access_token(user_email: str) -> str:
    access_token_expires = timedelta(minutes=security.ACCESS_TOKEN_EXPIRE_MINUTES)
    return security.create_access_token(data={"sub": user_email}, expires_delta=access_token_expires)


async def _record_social_auth_audit_event(
    *,
    db: AsyncSession,
    user_id: Any | None,
    provider: str,
    action: str | None,
    status: str,
    provider_subject: str | None = None,
    email: str | None = None,
    reason: str | None = None,
) -> None:
    if not user_id or not action:
        return
    await crud_user_oauth_link_event.create_event(
        db,
        user_id=user_id,
        provider=provider,
        action=action,
        status=status,
        provider_subject=provider_subject,
        email=email,
        reason=reason,
    )


async def _build_error_callback_with_audit(
    *,
    db: AsyncSession,
    provider: str,
    message: str,
    status_code: int,
    user_id: Any | None,
    action: str | None,
    provider_subject: str | None = None,
    email: str | None = None,
) -> HTMLResponse:
    await _record_social_auth_audit_event(
        db=db,
        user_id=user_id,
        provider=provider,
        action=action,
        status=_AUDIT_STATUS_ERROR,
        provider_subject=provider_subject,
        email=email,
        reason=message,
    )
    return _build_error_callback(provider=provider, message=message, status_code=status_code)


def _build_error_callback(*, provider: str, message: str, status_code: int) -> HTMLResponse:
    return _build_callback_html(
        result=SocialAuthCallbackResult(provider=provider, status="error", message=message),
        status_code=status_code,
    )


def _build_callback_html(*, result: SocialAuthCallbackResult, status_code: int) -> HTMLResponse:
    safe_provider = escape(result.provider)
    safe_status = escape(result.status)
    safe_message = escape(result.message)
    callback_payload = SocialAuthCallbackWindowMessage(
        provider=result.provider,
        status=result.status,
        message=result.message,
        linked=result.linked,
        email=result.email,
        access_token=result.access_token,
        token_type=result.token_type,
    ).model_dump()
    payload_json = json.dumps(callback_payload, ensure_ascii=False).replace("</", "<\\/")
    html = f"""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Social Auth Callback</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f1115;
      color: #e6edf3;
      margin: 0;
      display: flex;
      align-items: center;
      justify-content: center;
      height: 100vh;
    }}
    .box {{
      width: min(560px, 90vw);
      border: 1px solid #2b3240;
      border-radius: 12px;
      background: #161b22;
      padding: 24px;
    }}
    .status {{
      font-size: 18px;
      font-weight: 600;
      margin-bottom: 8px;
    }}
    .meta {{
      color: #9fb0c3;
      font-size: 14px;
    }}
  </style>
</head>
<body>
  <div class="box">
    <div class="status">status: {safe_status}</div>
    <div class="meta">provider: {safe_provider}</div>
    <div class="meta">{safe_message}</div>
  </div>
  <script>
    const payload = {payload_json};
    if (window.opener) {{
      window.opener.postMessage(payload, '*');
    }}
    setTimeout(() => {{
      window.close();
    }}, 120);
  </script>
</body>
</html>
"""
    return HTMLResponse(content=html, status_code=status_code)
