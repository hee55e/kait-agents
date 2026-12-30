# 파일명: services/system/authn/runtime/api_key.py
"""
API 키 인증 서비스

OpenAI API 호환 엔드포인트를 위한 Bearer 토큰 인증
"""

import logging

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.auth import crud_api_keys
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User

logger = logging.getLogger(__name__)

# HTTPBearer 스킴 정의
security_bearer = HTTPBearer(scheme_name="API Key", description="API Key in format: kait_dev_xxx or kait_live_xxx")


def _safe_api_key_kind(raw_key: str) -> str:
    """Return non-secret key metadata suitable for authentication logs."""
    if raw_key.startswith("kait_dev_"):
        return "development"
    if raw_key.startswith("kait_live_"):
        return "live"
    return "unknown"


def _log_api_key_rejection(*, reason: str, raw_key: str) -> None:
    # Never pass the credential itself to logging. Even a key prefix is usable
    # secret material and may be retained by structured handlers via record.args.
    logger.warning(
        "API key authentication rejected: reason=%s key_kind=%s",
        reason,
        _safe_api_key_kind(raw_key),
    )


async def verify_api_key_auth(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer), db: AsyncSession = Depends(get_db)
) -> User:
    """
    API 키를 검증하고 현재 사용자를 반환합니다.

    OpenAI API 호환 엔드포인트에서 사용하는 인증 방식입니다.

    요청 형식:
        Authorization: Bearer kait_dev_xxxxxxxxxxxxx
        Authorization: Bearer kait_live_xxxxxxxxxxxxx

    Args:
        credentials: FastAPI가 자동으로 추출한 Bearer 토큰
        db: 데이터베이스 세션

    Returns:
        User: 인증된 사용자 객체

    Raises:
        HTTPException 401: 키가 유효하지 않거나 비활성화된 경우
    """
    raw_key = credentials.credentials

    # 1. 키 형식 검증
    if not raw_key.startswith(("kait_dev_", "kait_live_")):
        _log_api_key_rejection(reason="invalid_format", raw_key=raw_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error": {
                    "message": "Invalid API key format. Expected: kait_dev_xxx or kait_live_xxx",
                    "type": "invalid_request_error",
                    "code": "invalid_api_key",
                }
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 2. API 키 검증 및 사용자 조회
    user = await crud_api_keys.verify_api_key(db, raw_key)

    if not user:
        _log_api_key_rejection(reason="verification_failed", raw_key=raw_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error": {
                    "message": "Invalid API key provided.",
                    "type": "invalid_request_error",
                    "code": "invalid_api_key",
                }
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 3. 사용자 활성화 상태 확인
    if not user.is_active:
        logger.warning(f"Inactive user attempted API access: {user.email}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": {
                    "message": "Your account has been deactivated.",
                    "type": "invalid_request_error",
                    "code": "account_deactivated",
                }
            },
        )

    # Persist usage stats (last_used_at / usage_count)
    try:
        await db.commit()
    except Exception:
        logger.warning("Failed to persist API key usage stats", exc_info=True)

    logger.debug(f"API key authentication successful: user={user.email}")
    return user


async def verify_api_key_auth_short(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
) -> User:
    """
    스트리밍 응답에서 DB 세션을 장시간 점유하지 않도록
    로컬 세션을 짧게 열고 즉시 닫는 버전.
    """
    raw_key = credentials.credentials

    # 1. 키 형식 검증
    if not raw_key.startswith(("kait_dev_", "kait_live_")):
        _log_api_key_rejection(reason="invalid_format", raw_key=raw_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error": {
                    "message": "Invalid API key format. Expected: kait_dev_xxx or kait_live_xxx",
                    "type": "invalid_request_error",
                    "code": "invalid_api_key",
                }
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 2. API 키 검증 및 사용자 조회 (short session)
    from kait_os_main.db_models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        user = await crud_api_keys.verify_api_key(db, raw_key)

        if not user:
            _log_api_key_rejection(reason="verification_failed", raw_key=raw_key)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "error": {
                        "message": "Invalid API key provided.",
                        "type": "invalid_request_error",
                        "code": "invalid_api_key",
                    }
                },
                headers={"WWW-Authenticate": "Bearer"},
            )

        # 3. 사용자 활성화 상태 확인
        if not user.is_active:
            logger.warning(f"Inactive user attempted API access: {user.email}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": {
                        "message": "Your account has been deactivated.",
                        "type": "invalid_request_error",
                        "code": "account_deactivated",
                    }
                },
            )

        # Persist usage stats (last_used_at / usage_count)
        try:
            await db.commit()
        except Exception:
            logger.warning("Failed to persist API key usage stats", exc_info=True)

        logger.debug(f"API key authentication successful: user={user.email}")
        return user
