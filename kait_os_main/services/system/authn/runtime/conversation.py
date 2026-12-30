"""Conversation 라우터 전용 인증 브리지.

지원 토큰:
- JWT (기존 계정 로그인 토큰)
- 사용자 API 키: kait_dev_*, kait_live_*
- AI 전용 토큰: kait_ai_*
"""

from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.auth import crud_ai_instance_tokens, crud_api_keys, crud_user
from kait_os_main.db_models.database import AsyncSessionLocal, get_db
from ..contracts import ConversationAuthContext
from ..core import extract_bearer_token
from .security import verify_token

logger = logging.getLogger(__name__)

_API_KEY_PREFIXES = ("kait_dev_", "kait_live_")
_AI_TOKEN_PREFIX = "kait_ai_"


def _credentials_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _inactive_user_exception() -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user")


async def _verify_jwt_token(db: AsyncSession, raw_token: str) -> ConversationAuthContext:
    credentials_exception = _credentials_exception()
    token_data = verify_token(raw_token, credentials_exception)
    user = await crud_user.get_user_by_email(db, email=token_data.email)
    if user is None:
        raise credentials_exception
    if not user.is_active:
        raise _inactive_user_exception()
    return ConversationAuthContext(user=user, auth_type="jwt", bound_ai_instance_id=None)


async def _verify_user_api_key(db: AsyncSession, raw_token: str) -> ConversationAuthContext | None:
    if not raw_token.startswith(_API_KEY_PREFIXES):
        return None

    user = await crud_api_keys.verify_api_key(db, raw_token)
    if not user:
        raise _credentials_exception()
    if not user.is_active:
        raise _inactive_user_exception()
    return ConversationAuthContext(user=user, auth_type="user_api_key", bound_ai_instance_id=None)


async def _verify_ai_instance_token(db: AsyncSession, raw_token: str) -> ConversationAuthContext | None:
    if not raw_token.startswith(_AI_TOKEN_PREFIX):
        return None

    token = await crud_ai_instance_tokens.verify_ai_instance_token(db, raw_token)
    if not token:
        raise _credentials_exception()

    user = await crud_user.get_user(db, token.user_id)
    if not user:
        raise _credentials_exception()
    if not user.is_active:
        raise _inactive_user_exception()

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, token.ai_instance_id)
    if not ai_instance or ai_instance.user_id != user.user_id:
        raise _credentials_exception()

    return ConversationAuthContext(
        user=user,
        auth_type="ai_instance_token",
        bound_ai_instance_id=token.ai_instance_id,
    )


async def _resolve_conversation_auth_context(db: AsyncSession, raw_token: str) -> ConversationAuthContext:
    ai_ctx = await _verify_ai_instance_token(db, raw_token)
    if ai_ctx is not None:
        return ai_ctx

    key_ctx = await _verify_user_api_key(db, raw_token)
    if key_ctx is not None:
        return key_ctx

    return await _verify_jwt_token(db, raw_token)


async def _commit_usage_if_needed(db: AsyncSession, auth_type: str) -> None:
    if auth_type not in {"ai_instance_token", "user_api_key"}:
        return
    try:
        await db.commit()
    except Exception:
        logger.warning("Failed to persist conversation auth token usage stats", exc_info=True)


async def verify_conversation_auth(
    request: Request,
    token: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
) -> ConversationAuthContext:
    """일반 HTTP 엔드포인트용 인증 브리지."""
    raw_token = extract_bearer_token(request, token)
    if not raw_token:
        raise _credentials_exception()

    context = await _resolve_conversation_auth_context(db, raw_token)
    await _commit_usage_if_needed(db, context.auth_type)
    return context


async def verify_conversation_auth_short(
    request: Request,
    token: str | None = Query(None),
) -> ConversationAuthContext:
    """스트리밍/SSE용 short-session 인증 브리지."""
    raw_token = extract_bearer_token(request, token)
    if not raw_token:
        raise _credentials_exception()

    async with AsyncSessionLocal() as db:
        context = await _resolve_conversation_auth_context(db, raw_token)
        await _commit_usage_if_needed(db, context.auth_type)
        return context


async def verify_conversation_auth_sse(
    request: Request,
    token: str | None = Query(None),
) -> ConversationAuthContext:
    """SSE/EventSource 호환 인증 브리지."""
    return await verify_conversation_auth_short(request=request, token=token)
