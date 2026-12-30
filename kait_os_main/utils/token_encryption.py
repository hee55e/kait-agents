"""
OAuth Token Encryption Utility
"""

import logging
import os

from cryptography.fernet import Fernet

from kait_os_main.core.system.path_provider import is_packaged_runtime

logger = logging.getLogger(__name__)


class TokenEncryption:
    """OAuth 토큰 암호화/복호화 관리"""

    def __init__(self):
        """암호화 키 초기화"""
        # 환경변수에서 키 로드, 없으면 생성
        key_str = os.getenv("TOKEN_ENCRYPTION_KEY")

        if not key_str:
            # Prefer reusing the master key in client-local deployments (both are Fernet keys).
            master_key = os.getenv("KAIT_MASTER_KEY")
            if master_key:
                try:
                    self._cipher = Fernet(master_key.encode())
                    os.environ.setdefault("TOKEN_ENCRYPTION_KEY", master_key)
                    return
                except (ValueError, TypeError):
                    # 잘못된 키 형식 - 새 키 생성으로 fallback
                    pass

            # Packaged client: persist a stable key so connector tokens survive restarts.
            if is_packaged_runtime():
                try:
                    from kait_os_main.services.system.app_paths import get_app_data_root

                    key_file = get_app_data_root() / "token.key"
                    key_file.parent.mkdir(parents=True, exist_ok=True)

                    if key_file.exists():
                        key_str = key_file.read_text(encoding="utf-8").strip()
                    else:
                        key_str = Fernet.generate_key().decode("ascii")
                        key_file.write_text(key_str, encoding="utf-8")

                    if key_str:
                        os.environ["TOKEN_ENCRYPTION_KEY"] = key_str
                        self._cipher = Fernet(key_str.encode())
                        return
                except Exception as e:
                    logger.warning(f"Failed to persist TOKEN_ENCRYPTION_KEY in packaged runtime: {e}")

            # Development environment fallback: process-only key (tokens won't survive restarts).
            logger.warning(
                "TOKEN_ENCRYPTION_KEY not found in environment. "
                "Generating temporary key (process-only). DO NOT use in production!"
            )
            self._cipher = Fernet(Fernet.generate_key())
            return

        try:
            # Production / configured: environment key
            self._cipher = Fernet(key_str.encode())
        except Exception as e:
            logger.error(f"Invalid TOKEN_ENCRYPTION_KEY format: {e}")
            raise ValueError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key")

    def encrypt(self, plaintext: str) -> str:
        """
        토큰 암호화

        Args:
            plaintext: 평문 토큰

        Returns:
            암호화된 토큰 (base64 문자열)
        """
        if not plaintext:
            return ""

        try:
            encrypted_bytes = self._cipher.encrypt(plaintext.encode())
            return encrypted_bytes.decode()
        except Exception as e:
            logger.error(f"Token encryption failed: {e}")
            raise

    def decrypt(self, encrypted: str) -> str:
        """
        토큰 복호화

        Args:
            encrypted: 암호화된 토큰

        Returns:
            평문 토큰
        """
        if not encrypted:
            return ""

        try:
            decrypted_bytes = self._cipher.decrypt(encrypted.encode())
            return decrypted_bytes.decode()
        except Exception as e:
            logger.error(f"Token decryption failed: {e}")
            raise

    @staticmethod
    def generate_key() -> str:
        """
        새 암호화 키 생성 (초기 설정용)

        Returns:
            base64 인코딩된 Fernet 키
        """
        return Fernet.generate_key().decode()

    def encrypt_dict(self, data: dict) -> str:
        """
        딕셔너리 암호화

        Args:
            data: 평문 딕셔너리

        Returns:
            암호화된 문자열
        """
        import json
        if not data:
            return ""
        return self.encrypt(json.dumps(data))

    def decrypt_dict(self, encrypted: str, *, strict: bool = False) -> dict:
        """
        딕셔너리 복호화

        Args:
            encrypted: 암호화된 문자열

        Returns:
            복호화된 딕셔너리
        """
        import json
        if not encrypted:
            return {}
        try:
            decrypted = self.decrypt(encrypted)
            return json.loads(decrypted)
        except Exception as e:
            logger.error(f"Dictionary decryption failed: {e}")
            if strict:
                raise
            return {}


# 싱글톤 인스턴스
_token_encryption: TokenEncryption | None = None


def get_token_encryption() -> TokenEncryption:
    """TokenEncryption 싱글톤 인스턴스 반환"""
    global _token_encryption

    if _token_encryption is None:
        _token_encryption = TokenEncryption()

    return _token_encryption
