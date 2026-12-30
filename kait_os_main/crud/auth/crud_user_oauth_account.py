# 파일명: crud/auth/crud_user_oauth_account.py
"""사용자 OAuth 계정 매핑 CRUD."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.user_oauth_account import UserOAuthAccount


async def get_by_provider_subject(
    db: AsyncSession,
    *,
    provider: str,
    provider_subject: str,
) -> UserOAuthAccount | None:
    """provider + provider_subject로 매핑 조회."""
    stmt = select(UserOAuthAccount).where(
        UserOAuthAccount.provider == provider,
        UserOAuthAccount.provider_subject == provider_subject,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_by_user_and_provider(
    db: AsyncSession,
    *,
    user_id: UUID,
    provider: str,
) -> UserOAuthAccount | None:
    """사용자 + provider 매핑 조회."""
    stmt = select(UserOAuthAccount).where(
        UserOAuthAccount.user_id == user_id,
        UserOAuthAccount.provider == provider,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def list_by_user(
    db: AsyncSession,
    *,
    user_id: UUID,
) -> list[UserOAuthAccount]:
    """사용자에 연결된 OAuth 계정 목록."""
    stmt = (
        select(UserOAuthAccount)
        .where(UserOAuthAccount.user_id == user_id)
        .order_by(UserOAuthAccount.created_at.asc())
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def create_mapping(
    db: AsyncSession,
    *,
    user_id: UUID,
    provider: str,
    provider_subject: str,
    email: str | None,
    email_verified: bool,
    profile_data: dict | None = None,
) -> UserOAuthAccount:
    """OAuth 매핑 생성."""
    mapping = UserOAuthAccount(
        user_id=user_id,
        provider=provider,
        provider_subject=provider_subject,
        email=email,
        email_verified=email_verified,
        profile_data=profile_data or {},
    )
    db.add(mapping)
    await db.flush()
    await db.refresh(mapping)
    return mapping


async def update_mapping(
    db: AsyncSession,
    *,
    mapping: UserOAuthAccount,
    email: str | None,
    email_verified: bool,
    profile_data: dict | None = None,
) -> UserOAuthAccount:
    """OAuth 매핑 보조 정보 갱신."""
    mapping.email = email
    mapping.email_verified = email_verified
    mapping.profile_data = profile_data or {}
    await db.flush()
    await db.refresh(mapping)
    return mapping


async def delete_mapping(
    db: AsyncSession,
    *,
    mapping: UserOAuthAccount,
) -> None:
    """OAuth 매핑 삭제."""
    await db.delete(mapping)
    await db.flush()
