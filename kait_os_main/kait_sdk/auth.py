"""
KAIT SDK Authentication Manager

Handles JWT token management and authentication state.
"""

import logging
from datetime import datetime, timedelta

from kait_os_main.kait_sdk.exceptions import AuthenticationError, TokenExpiredError

logger = logging.getLogger(__name__)


class AuthManager:
    """JWT 토큰 자동 관리"""

    def __init__(self):
        self._token: str | None = None
        self._api_key: str | None = None
        self._token_expires_at: datetime | None = None

    def set_token(self, token: str):
        """
        토큰 설정

        Args:
            token: JWT access token
        """
        self._api_key = None
        self._token = token
        # JWT 디코드하여 만료 시간 추출 (선택적)
        self._token_expires_at = self._decode_expiry(token)

        if self._token_expires_at:
            logger.debug(f"Token set, expires at: {self._token_expires_at}")
        else:
            logger.debug("Token set (expiry unknown)")

    def set_api_key(self, api_key: str):
        """
        API 키 설정 (OpenAI 호환 엔드포인트용 Bearer 키)

        Args:
            api_key: KAIT API key (kait_dev_* / kait_live_*)
        """
        self._token = None
        self._token_expires_at = None
        self._api_key = api_key
        logger.debug("API key set")

    def get_token(self) -> str | None:
        """현재 Bearer credential 반환 (JWT 우선, 없으면 API 키)."""
        return self._token or self._api_key

    def get_api_key(self) -> str | None:
        """현재 API 키 반환."""
        return self._api_key

    def clear_token(self):
        """인증 정보 삭제"""
        self._token = None
        self._api_key = None
        self._token_expires_at = None
        logger.debug("Credentials cleared")

    def is_authenticated(self) -> bool:
        """인증 상태 확인"""
        return self._token is not None or self._api_key is not None

    def is_token_expired(self) -> bool:
        """토큰 만료 여부 확인"""
        if not self._token:
            # API 키 모드에서는 토큰 만료 개념을 적용하지 않음
            return False

        if not self._token_expires_at:
            # 만료 시간을 알 수 없으면 만료되지 않은 것으로 간주
            return False

        # 5분의 여유를 두고 만료 체크 (갱신 시간 확보)
        return datetime.now() > (self._token_expires_at - timedelta(minutes=5))

    async def ensure_authenticated(self):
        """
        인증 상태 확인 및 검증

        Raises:
            AuthenticationError: 토큰이 없을 때
            TokenExpiredError: 토큰이 만료되었을 때
        """
        if not self._token and not self._api_key:
            raise AuthenticationError("No token available. Please login first.")

        if self._token and self.is_token_expired():
            raise TokenExpiredError("Token expired. Please login again.")

    async def get_headers(self) -> dict:
        """
        인증 헤더 반환

        Returns:
            Authorization 헤더를 포함한 딕셔너리

        Raises:
            AuthenticationError: 인증되지 않았을 때
            TokenExpiredError: 토큰이 만료되었을 때
        """
        await self.ensure_authenticated()
        credential = self._token or self._api_key
        return {"Authorization": f"Bearer {credential}"}

    def _decode_expiry(self, token: str) -> datetime | None:
        """
        JWT에서 만료 시간 추출 (선택적 구현)

        Args:
            token: JWT token

        Returns:
            만료 시간 (datetime) 또는 None
        """
        try:
            # PyJWT가 설치되어 있으면 사용
            import jwt

            # 서명 검증 없이 디코드 (공개 키 없이도 사용 가능)
            payload = jwt.decode(token, options={"verify_signature": False})
            exp = payload.get("exp")

            if exp:
                return datetime.fromtimestamp(exp)
        except ImportError:
            # PyJWT가 없으면 만료 시간 추출 불가
            logger.debug("PyJWT not installed, cannot decode token expiry")
        except Exception as e:
            logger.debug(f"Failed to decode token expiry: {e}")

        return None
