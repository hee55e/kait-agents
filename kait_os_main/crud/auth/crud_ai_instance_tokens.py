# 파일명: crud/auth/crud_ai_instance_tokens.py
"""
AI Instance 토큰 CRUD

user_api_keys와 분리된 AI 전용 신분증 토큰 저장/검증.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.ai_instance_tokens import AIInstanceToken


def generate_ai_instance_token(prefix: str = "kait_ai") -> str:
    """AI Instance 바인딩 토큰 생성."""
    suffix = secrets.token_urlsafe(32)
    return f"{prefix}_{suffix}"


def hash_ai_instance_token(raw_token: str) -> str:
    """토큰 해시 (SHA-256)."""
    return hashlib.sha256(raw_token.encode()).hexdigest()


async def create_ai_instance_token(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    name: str,
    description: str | None = None,
) -> tuple[AIInstanceToken, str]:
    """AI Instance 전용 토큰 생성."""
    raw_token = generate_ai_instance_token()
    token_hash = hash_ai_instance_token(raw_token)

    token = AIInstanceToken(
        user_id=user_id,
        ai_instance_id=ai_instance_id,
        token_prefix="kait_ai",
        token_hash=token_hash,
        name=name,
        description=description,
    )
    db.add(token)
    await db.flush()
    await db.refresh(token)
    return token, raw_token


async def get_ai_instance_tokens(
    db: AsyncSession,
    *,
    user_id: UUID,
    ai_instance_id: UUID,
    include_inactive: bool = False,
) -> list[AIInstanceToken]:
    """특정 AI 인스턴스의 토큰 목록 조회."""
    stmt = select(AIInstanceToken).where(
        AIInstanceToken.user_id == user_id,
        AIInstanceToken.ai_instance_id == ai_instance_id,
    )
    if not include_inactive:
        stmt = stmt.where(AIInstanceToken.is_active == True)
    stmt = stmt.order_by(AIInstanceToken.created_at.desc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_ai_instance_token(
    db: AsyncSession,
    *,
    token_id: UUID,
) -> AIInstanceToken | None:
    """token_id 기반 조회."""
    result = await db.execute(select(AIInstanceToken).where(AIInstanceToken.token_id == token_id))
    return result.scalar_one_or_none()


async def revoke_ai_instance_token(
    db: AsyncSession,
    *,
    token_id: UUID,
    user_id: UUID,
    ai_instance_id: UUID | None = None,
) -> bool:
    """AI 토큰 비활성화(soft revoke)."""
    stmt = select(AIInstanceToken).where(
        AIInstanceToken.token_id == token_id,
        AIInstanceToken.user_id == user_id,
    )
    if ai_instance_id is not None:
        stmt = stmt.where(AIInstanceToken.ai_instance_id == ai_instance_id)

    result = await db.execute(stmt)
    token = result.scalar_one_or_none()
    if not token:
        return False

    token.is_active = False
    await db.flush()
    return True


async def verify_ai_instance_token(db: AsyncSession, raw_token: str) -> AIInstanceToken | None:
    """원본 토큰 검증 + 사용량 업데이트."""
    if not raw_token.startswith("kait_ai_"):
        return None

    token_hash = hash_ai_instance_token(raw_token)
    stmt = select(AIInstanceToken).where(
        AIInstanceToken.token_prefix == "kait_ai",
        AIInstanceToken.token_hash == token_hash,
        AIInstanceToken.is_active == True,
    )
    result = await db.execute(stmt)
    token = result.scalar_one_or_none()
    if not token:
        return None

    token.last_used_at = datetime.now(UTC)
    token.usage_count += 1
    await db.flush()
    return token
