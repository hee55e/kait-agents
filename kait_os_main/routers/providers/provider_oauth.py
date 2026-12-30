"""Provider OAuth endpoints (LLM providers)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.user import User
from kait_os_main.services.system.authn import get_current_user
from sqlalchemy.ext.asyncio import AsyncSession

from .provider_oauth_parts import (
    DevicePollRequest,
    DevicePollResponse,
    OAuthCancelRequest,
    OAuthCompleteRequest,
    OAuthProfilesResponse,
    ProviderOAuthProfileUpdate,
    OAuthStartRequest,
    OAuthStartResponse,
    OAuthStatusResponse,
    complete_provider_oauth_logic,
    cancel_provider_oauth_logic,
    poll_device_oauth_logic,
    provider_oauth_disconnect_logic,
    provider_oauth_profiles_logic,
    provider_oauth_profile_update_logic,
    provider_oauth_status_logic,
    provider_oauth_callback_logic,
    provider_oauth_last_error_logic,
    start_provider_oauth_logic,
)

router = APIRouter(prefix="/providers")


@router.post("/{provider}/oauth/start", response_model=OAuthStartResponse)
async def start_provider_oauth(
    provider: str,
    request: Request,
    payload: OAuthStartRequest | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await start_provider_oauth_logic(provider=provider, request=request, payload=payload, db=db, user=user)


@router.get("/oauth/callback", name="provider_oauth_callback")
async def provider_oauth_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    return await provider_oauth_callback_logic(request=request, db=db)


@router.get("/{provider}/oauth/last_error")
async def provider_oauth_last_error(
    provider: str,
    user: User = Depends(get_current_user),
):
    return await provider_oauth_last_error_logic(provider=provider, user=user)


@router.post("/{provider}/oauth/complete")
async def complete_provider_oauth(
    provider: str,
    payload: OAuthCompleteRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await complete_provider_oauth_logic(provider=provider, payload=payload, db=db, user=user)


@router.post("/{provider}/oauth/device/poll", response_model=DevicePollResponse)
async def poll_device_oauth(
    provider: str,
    payload: DevicePollRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await poll_device_oauth_logic(provider=provider, payload=payload, db=db, user=user)


@router.post("/{provider}/oauth/cancel")
async def cancel_provider_oauth(
    provider: str,
    payload: OAuthCancelRequest,
    user: User = Depends(get_current_user),
):
    return await cancel_provider_oauth_logic(provider=provider, payload=payload, user=user)


@router.get("/{provider}/oauth/status", response_model=OAuthStatusResponse)
async def provider_oauth_status(
    provider: str,
    auth_mode: str | None = None,
    profile_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await provider_oauth_status_logic(
        provider=provider,
        auth_mode=auth_mode,
        profile_id=profile_id,
        db=db,
        user=user,
    )


@router.get("/{provider}/oauth/profiles", response_model=OAuthProfilesResponse)
async def provider_oauth_profiles(
    provider: str,
    auth_mode: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await provider_oauth_profiles_logic(provider=provider, auth_mode=auth_mode, db=db, user=user)


@router.patch("/{provider}/oauth/profiles/{profile_id}")
async def provider_oauth_profile_update(
    provider: str,
    profile_id: str,
    payload: ProviderOAuthProfileUpdate,
    auth_mode: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await provider_oauth_profile_update_logic(
        provider=provider,
        auth_mode=auth_mode,
        profile_id=profile_id,
        payload=payload,
        db=db,
        user=user,
    )


@router.delete("/{provider}/oauth")
async def provider_oauth_disconnect(
    provider: str,
    auth_mode: str | None = None,
    profile_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await provider_oauth_disconnect_logic(
        provider=provider,
        auth_mode=auth_mode,
        profile_id=profile_id,
        db=db,
        user=user,
    )
