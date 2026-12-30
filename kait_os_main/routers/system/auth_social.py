"""선택형 소셜 인증 라우터."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.auth_social import (
    SocialAuthAuditResponse,
    SocialAuthAccountsResponse,
    SocialAuthLoginStartRequest,
    SocialAuthProvidersResponse,
    SocialAuthStartRequest,
    SocialAuthStartResponse,
    SocialAuthUnlinkResponse,
)
from kait_os_main.schemas.user import User
from kait_os_main.services.system.auth_social_service import (
    list_social_auth_audit_logic,
    list_social_auth_accounts_logic,
    list_social_auth_providers_logic,
    social_auth_callback_logic,
    start_social_auth_login_logic,
    start_social_auth_logic,
    unlink_social_auth_logic,
)
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


@router.get("/social/providers", response_model=SocialAuthProvidersResponse)
async def list_social_auth_providers():
    """활성화된 소셜 로그인 provider 목록 조회."""
    return list_social_auth_providers_logic()


@router.get("/social/accounts", response_model=SocialAuthAccountsResponse)
async def list_social_auth_accounts(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """현재 로그인 사용자 기준 소셜 계정 연결 상태 조회."""
    return await list_social_auth_accounts_logic(current_user=current_user, db=db)


@router.get("/social/audit", response_model=SocialAuthAuditResponse)
async def list_social_auth_audit(
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """현재 사용자 소셜 링크/언링크 감사 이력 조회."""
    return await list_social_auth_audit_logic(current_user=current_user, db=db, limit=limit)


@router.post("/social/{provider}/start", response_model=SocialAuthStartResponse)
async def start_social_auth(
    provider: str,
    request: Request,
    payload: SocialAuthStartRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    선택형 소셜 인증 시작.

    local 로그인 사용자에 대한 "계정 링크" intent만 허용한다.
    """
    response = await start_social_auth_logic(
        provider=provider,
        request=request,
        payload=payload,
        current_user=current_user,
        db=db,
    )
    await db.commit()
    return response


@router.post("/social/{provider}/start-login", response_model=SocialAuthStartResponse)
async def start_social_auth_login(
    provider: str,
    request: Request,
    payload: SocialAuthLoginStartRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    로그인 페이지용 소셜 인증 시작.

    local 계정 인증 없이 소셜 OAuth 로그인 intent를 시작한다.
    """
    response = await start_social_auth_login_logic(
        provider=provider,
        request=request,
        payload=payload,
        db=db,
    )
    await db.commit()
    return response


@router.delete("/social/{provider}", response_model=SocialAuthUnlinkResponse)
async def unlink_social_auth(
    provider: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """현재 로그인 사용자와 provider 소셜 계정 연결 해제."""
    response = await unlink_social_auth_logic(provider=provider, current_user=current_user, db=db)
    await db.commit()
    return response


@router.get("/social/{provider}/callback", response_class=HTMLResponse, name="social_auth_callback")
async def social_auth_callback(
    provider: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    OAuth 콜백 엔드포인트.

    state 검증/소비 후 토큰 교환과 계정 링크까지 완료한다.
    """
    response = await social_auth_callback_logic(provider=provider, request=request, db=db)
    await db.commit()
    return response
