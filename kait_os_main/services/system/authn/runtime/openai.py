"""OpenAI 호환 라우터 인증 서비스.

지원 토큰:
- 사용자 API 키: kait_dev_*, kait_live_*
- AI 전용 토큰: kait_ai_*
"""

from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.auth import crud_ai_instance_tokens, crud_api_keys, crud_user
from kait_os_main.db_models.database import AsyncSessionLocal, get_db
from ..contracts import OpenAIAuthContext

logger = logging.getLogger(__name__)

security_bearer = HTTPBearer(
    scheme_name="OpenAI Compat Auth",
    description="Bearer token: kait_dev_*, kait_live_* or kait_ai_*",
)


def _invalid_token_exception(message: str, code: str = "invalid_api_key") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": {"message": message, "type": "invalid_request_error", "code": code}},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _inactive_user_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": {
                "message": "Your account has been deactivated.",
                "type": "invalid_request_error",
                "code": "account_deactivated",
            }
        },
    )


async def _verify_user_api_key(db: AsyncSession, raw_token: str) -> OpenAIAuthContext | None:
    if not raw_token.startswith(("kait_dev_", "kait_live_")):
        return None

    user = await crud_api_keys.verify_api_key(db, raw_token)
    if not user:
        raise _invalid_token_exception("Invalid API key provided.")
    if not user.is_active:
        raise _inactive_user_exception()
    return OpenAIAuthContext(user=user, auth_type="user_api_key", bound_ai_instance_id=None)


async def _verify_ai_instance_token(db: AsyncSession, raw_token: str) -> OpenAIAuthContext | None:
    if not raw_token.startswith("kait_ai_"):
        return None

    token = await crud_ai_instance_tokens.verify_ai_instance_token(db, raw_token)
    if not token:
        raise _invalid_token_exception("Invalid AI token provided.", code="invalid_ai_token")

    user = await crud_user.get_user(db, token.user_id)
    if not user:
        raise _invalid_token_exception("AI token owner not found.", code="invalid_ai_token")
    if not user.is_active:
        raise _inactive_user_exception()

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, token.ai_instance_id)
    if not ai_instance or ai_instance.user_id != user.user_id:
        raise _invalid_token_exception("AI token is bound to an invalid AI instance.", code="invalid_ai_token")

    return OpenAIAuthContext(
        user=user,
        auth_type="ai_instance_token",
        bound_ai_instance_id=token.ai_instance_id,
    )


async def _resolve_openai_auth_context(db: AsyncSession, raw_token: str) -> OpenAIAuthContext:
    ctx = await _verify_ai_instance_token(db, raw_token)
    if ctx is not None:
        return ctx

    ctx = await _verify_user_api_key(db, raw_token)
    if ctx is not None:
        return ctx

    raise _invalid_token_exception(
        "Invalid token format. Expected: kait_dev_*, kait_live_* or kait_ai_*",
        code="invalid_api_key",
    )


async def verify_openai_auth(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
    db: AsyncSession = Depends(get_db),
) -> OpenAIAuthContext:
    """OpenAI 호환 요청 인증 (일반 DB 세션)."""
    raw_token = credentials.credentials
    context = await _resolve_openai_auth_context(db, raw_token)

    try:
        await db.commit()
    except Exception:
        logger.warning("Failed to persist auth token usage stats", exc_info=True)

    return context


async def verify_openai_auth_short(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
) -> OpenAIAuthContext:
    """OpenAI 호환 요청 인증 (short DB session)."""
    raw_token = credentials.credentials

    async with AsyncSessionLocal() as db:
        context = await _resolve_openai_auth_context(db, raw_token)
        try:
            await db.commit()
        except Exception:
            logger.warning("Failed to persist auth token usage stats", exc_info=True)
        return context
