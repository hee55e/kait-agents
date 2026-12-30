# 파일명: crud/auth/crud_user_oauth_link_event.py
"""사용자 소셜 OAuth 링크 이력(감사) CRUD."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.user_oauth_link_event import UserOAuthLinkEvent


async def create_event(
    db: AsyncSession,
    *,
    user_id: UUID,
    provider: str,
    action: str,
    status: str,
    provider_subject: str | None = None,
    email: str | None = None,
    reason: str | None = None,
) -> UserOAuthLinkEvent:
    """소셜 링크 감사 이벤트를 저장한다."""
    event = UserOAuthLinkEvent(
        user_id=user_id,
        provider=provider,
        action=action,
        status=status,
        provider_subject=provider_subject,
        email=email,
        reason=reason,
    )
    db.add(event)
    await db.flush()
    await db.refresh(event)
    return event


async def list_by_user(
    db: AsyncSession,
    *,
    user_id: UUID,
    limit: int = 20,
) -> list[UserOAuthLinkEvent]:
    """사용자 감사 이벤트를 최신순으로 조회한다."""
    stmt = (
        select(UserOAuthLinkEvent)
        .where(UserOAuthLinkEvent.user_id == user_id)
        .order_by(UserOAuthLinkEvent.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())
