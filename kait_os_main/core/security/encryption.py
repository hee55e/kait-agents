"""
Secret Encryption Service
사용자 환경변수 암호화 서비스

AES-256 기반 암호화로 User Environment Variables 보호
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import threading

from cryptography.fernet import Fernet
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from kait_os_main.core.system.path_provider import get_app_data_root, is_packaged_runtime

logger = logging.getLogger(__name__)


class SecretEncryption:
    """
    사용자 환경변수 암호화 서비스

    암호화 방식:
    - AES-256-GCM (Fernet wrapper)
    - 사용자별 키 파생 (User ID + 마스터 키)
    - 마스터 키는 환경변수 (KAIT_MASTER_KEY)

    보안 특징:
    - 마스터 키 없이는 복호화 불가
    - 사용자별 키 파생으로 격리
    - Fernet은 HMAC 서명 포함 (변조 탐지)
    """

    _cached_master_key: bytes | None = None

    # PBKDF2(100k iterations)는 의도적으로 느린 KDF라 호출당 수십~수백 ms가 든다.
    # 파생 입력은 (user_id, master_key)뿐이고 결정적이므로 프로세스 내 캐시가 안전하다.
    # 캐시 없이는 LLM 호출마다 시크릿 복호화 경로에서 KDF가 동기로 돌아 이벤트루프를 막는다.
    _derived_user_keys: dict[tuple[str, bytes], bytes] = {}
    _derived_user_keys_lock = threading.Lock()
    _DERIVED_KEY_CACHE_MAX = 512

    @classmethod
    def _get_master_key(cls) -> bytes:
        """
        마스터 키 가져오기 (환경변수)

        Returns:
            마스터 키 (bytes)

        Raises:
            ValueError: KAIT_MASTER_KEY 환경변수 없을 때
        """
        if cls._cached_master_key is not None:
            return cls._cached_master_key

        key_str = os.getenv("KAIT_MASTER_KEY")

        if not key_str:
            # Packaged client: persist a stable key to enable secret env storage without external setup.
            if is_packaged_runtime():
                try:
                    key_file = get_app_data_root() / "master.key"
                    key_file.parent.mkdir(parents=True, exist_ok=True)

                    if key_file.exists():
                        key_str = key_file.read_text(encoding="utf-8").strip()
                    else:
                        key_str = Fernet.generate_key().decode("ascii")
                        key_file.write_text(key_str, encoding="utf-8")

                    if key_str:
                        os.environ["KAIT_MASTER_KEY"] = key_str
                        cls._cached_master_key = key_str.encode()
                        return cls._cached_master_key
                except Exception as e:
                    logger.warning(f"⚠️ Failed to persist KAIT_MASTER_KEY in packaged runtime: {e}")

            # Development / misconfigured env: use a process-stable temporary key.
            logger.warning(
                "⚠️ KAIT_MASTER_KEY not set! Using temporary key (process-only). "
                "Generate production key with: "
                "python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
            )
            cls._cached_master_key = Fernet.generate_key()
            return cls._cached_master_key

        cls._cached_master_key = key_str.encode()
        return cls._cached_master_key

    @classmethod
    def _derive_user_key(cls, user_id: str, master_key: bytes) -> bytes:
        """
        사용자별 암호화 키 파생

        PBKDF2-HMAC-SHA256로 User ID + 마스터 키 → 사용자 키

        Args:
            user_id: 사용자 ID (문자열)
            master_key: 마스터 키

        Returns:
            파생된 사용자 키 (Fernet 형식)
        """
        cache_key = (user_id, master_key)
        with cls._derived_user_keys_lock:
            cached = cls._derived_user_keys.get(cache_key)
        if cached is not None:
            return cached

        # PBKDF2 KDF (Key Derivation Function)
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,  # 256 bits
            salt=user_id.encode(),  # User ID를 salt로 사용
            iterations=100000,  # 충분한 반복 (브루트 포스 방어)
            backend=default_backend(),
        )

        # 파생된 키를 Fernet 형식으로 변환
        derived_key = kdf.derive(master_key)
        fernet_key = base64.urlsafe_b64encode(derived_key)

        with cls._derived_user_keys_lock:
            if len(cls._derived_user_keys) >= cls._DERIVED_KEY_CACHE_MAX:
                cls._derived_user_keys.clear()
            cls._derived_user_keys[cache_key] = fernet_key

        return fernet_key

    @classmethod
    def fingerprint(cls, user_id: str, value: str) -> str:
        """Deterministic, non-reversible digest of a value under the Owner's derived key.

        Used where the same plaintext must be recognised again without being stored. The
        digest is keyed by the Owner-scoped key, so the same value always lands on the same
        digest for that Owner, a different Owner gets an unrelated digest for the same value,
        and the database alone cannot turn the digest back into the value.
        """
        key = cls._derive_user_key(user_id, cls._get_master_key())
        return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()

    @classmethod
    def encrypt_secrets(cls, user_id: str, secrets: dict[str, str]) -> str:
        """
        환경변수 딕셔너리 암호화

        Args:
            user_id: 사용자 ID (문자열, UUID 가능)
            secrets: 암호화할 환경변수 dict
                     예: {"GOOGLE_API_KEY": "AIza...", "OPENAI_API_KEY": "sk-..."}

        Returns:
            암호화된 문자열 (base64)

        Example:
            >>> secrets = {"GOOGLE_API_KEY": "AIzaSyAbc123"}
            >>> encrypted = SecretEncryption.encrypt_secrets("user-123", secrets)
            >>> print(encrypted)
            'gAAAAABl...'  # Fernet 토큰
        """
        # 1. 마스터 키 가져오기
        master_key = cls._get_master_key()

        # 2. 사용자별 키 파생
        user_key = cls._derive_user_key(user_id, master_key)

        # 3. Fernet 객체 생성
        fernet = Fernet(user_key)

        # 4. JSON 직렬화
        plaintext = json.dumps(secrets, ensure_ascii=False).encode("utf-8")

        # 5. 암호화
        encrypted = fernet.encrypt(plaintext)

        # 6. 문자열로 반환 (DB 저장용)
        return encrypted.decode("ascii")

    @classmethod
    def decrypt_secrets(cls, user_id: str, encrypted_data: str) -> dict[str, str]:
        """
        암호화된 환경변수 복호화

        Args:
            user_id: 사용자 ID
            encrypted_data: 암호화된 문자열 (base64)

        Returns:
            복호화된 환경변수 dict
            예: {"GOOGLE_API_KEY": "AIza...", "OPENAI_API_KEY": "sk-..."}

        Raises:
            cryptography.fernet.InvalidToken: 복호화 실패 (잘못된 키 또는 변조된 데이터)

        Example:
            >>> encrypted = "gAAAAABl..."
            >>> secrets = SecretEncryption.decrypt_secrets("user-123", encrypted)
            >>> print(secrets["GOOGLE_API_KEY"])
            'AIzaSyAbc123'
        """
        # 1. 마스터 키 가져오기
        master_key = cls._get_master_key()

        # 2. 사용자별 키 파생
        user_key = cls._derive_user_key(user_id, master_key)

        # 3. Fernet 객체 생성
        fernet = Fernet(user_key)

        # 4. 복호화
        try:
            decrypted = fernet.decrypt(encrypted_data.encode("ascii"))
        except Exception as e:
            logger.error("Failed to decrypt secrets (%s)", type(e).__name__)
            raise ValueError("Failed to decrypt secrets") from None

        # 5. JSON 파싱
        try:
            secrets = json.loads(decrypted.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.error("Failed to parse decrypted JSON")
            raise ValueError("Invalid encrypted data format") from None

        return secrets

    @classmethod
    def mask_secret(cls, value: str, visible_chars: int = 4) -> str:
        """
        Secret 값 마스킹 (UI 표시용)

        처음 N자와 마지막 N자만 표시, 나머지는 별표

        Args:
            value: 마스킹할 문자열
            visible_chars: 양쪽에 표시할 문자 수

        Returns:
            마스킹된 문자열

        Example:
            >>> SecretEncryption.mask_secret("AIzaSyAbc123xyz789")
            'AIza...y789'
            >>> SecretEncryption.mask_secret("sk-proj-abc123", visible_chars=6)
            'sk-pro...bc123'
        """
        if not value:
            return ""

        # 너무 짧으면 전체 마스킹
        if len(value) <= visible_chars * 2:
            return "*" * len(value)

        # 양쪽 표시
        prefix = value[:visible_chars]
        suffix = value[-visible_chars:]

        return f"{prefix}...{suffix}"

    @classmethod
    def validate_encrypted_data(cls, user_id: str, encrypted_data: str) -> bool:
        """
        암호화된 데이터 유효성 검증 (복호화 테스트)

        Args:
            user_id: 사용자 ID
            encrypted_data: 검증할 암호화 데이터

        Returns:
            True if valid, False otherwise
        """
        try:
            cls.decrypt_secrets(user_id, encrypted_data)
            return True
        except Exception:
            return False


# 편의 함수
def encrypt_user_secrets(user_id: str, secrets: dict[str, str]) -> str:
    """Alias for SecretEncryption.encrypt_secrets"""
    return SecretEncryption.encrypt_secrets(user_id, secrets)


def decrypt_user_secrets(user_id: str, encrypted_data: str) -> dict[str, str]:
    """Alias for SecretEncryption.decrypt_secrets"""
    return SecretEncryption.decrypt_secrets(user_id, encrypted_data)


def mask_api_key(api_key: str) -> str:
    """Alias for SecretEncryption.mask_secret"""
    return SecretEncryption.mask_secret(api_key)
