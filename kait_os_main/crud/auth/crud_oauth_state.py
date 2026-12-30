# 파일명: crud/auth/crud_oauth_state.py
"""OAuth state 저장/소비 CRUD."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.auth_oauth_state import AuthOAuthState


async def create_oauth_state(
    db: AsyncSession,
    *,
    state_token: str,
    provider: str,
    intent: str,
    redirect_uri: str,
    expires_at: datetime,
    user_id: UUID | None = None,
    code_verifier: str | None = None,
    nonce: str | None = None,
    state_metadata: dict | None = None,
) -> AuthOAuthState:
    """새 OAuth state 저장."""
    oauth_state = AuthOAuthState(
        state_token=state_token,
        provider=provider,
        intent=intent,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
        nonce=nonce,
        user_id=user_id,
        state_metadata=state_metadata or {},
        expires_at=expires_at,
    )
    db.add(oauth_state)
    await db.flush()
    await db.refresh(oauth_state)
    return oauth_state


async def get_oauth_state_by_token(
    db: AsyncSession,
    *,
    state_token: str,
) -> AuthOAuthState | None:
    """state token으로 OAuth state 조회."""
    stmt = select(AuthOAuthState).where(AuthOAuthState.state_token == state_token)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def mark_oauth_state_consumed(
    db: AsyncSession,
    *,
    oauth_state: AuthOAuthState,
    consumed_at: datetime,
) -> AuthOAuthState:
    """OAuth state를 소비 상태로 업데이트."""
    oauth_state.consumed_at = consumed_at
    await db.flush()
    await db.refresh(oauth_state)
    return oauth_state

