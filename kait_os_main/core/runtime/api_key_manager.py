"""
API Key Manager
API 키 관리 유틸리티

3-Tier Fallback:
1. Explicit API Key (직접 전달)
2. User Environment Variables (사용자별 전역)
3. System Environment Variables (서버 전역)
"""

import logging
import os
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.utils.logger import fingerprint_secret

logger = logging.getLogger(__name__)

# ============================================================================
# Sync Engine Singleton (User Env API Key 조회용)
# 매 호출마다 engine 생성 방지
# ============================================================================
_sync_engine = None
_sync_engine_lock = None


@dataclass(frozen=True, slots=True)
class ResolvedProviderCredential:
    """Resolved provider credential plus endpoint affinity metadata."""

    value: str | None
    env_key: str | None = None
    base_url: str | None = None
    source: str = "none"


class APIKeyManager:
    """
    API 키 관리자 (User Env 통합)

    3-tier fallback으로 API 키 조회:
    1. 직접 전달된 api_key (최우선)
    2. User Environment Variables (사용자별)
    3. System Environment Variables (서버 전역, 폴백)
    """

    # ✅ 2025-01-25: 하드코딩 제거 및 Convention over Configuration 도입
    # 규칙을 따르지 않는 특수 케이스만 관리 (예: vertex -> GOOGLE_APPLICATION_CREDENTIALS)
    # 나머지는 모두 {PROVIDER}_API_KEY 형태로 자동 추론
    SPECIAL_CASE_ENV_VARS = {
        "vertex": "GOOGLE_APPLICATION_CREDENTIALS",
        "vertexai": "GOOGLE_APPLICATION_CREDENTIALS",
        "kimi": "MOONSHOT_API_KEY",
        "moonshot": "MOONSHOT_API_KEY",
    }

    # Base URL 매핑 (표준적인 서비스만 남김)
    BASE_URL_MAP = {
        "deepseek": "https://api.deepseek.com",
        "xai": "https://api.x.ai/v1",
    }

    @classmethod
    def _runtime_env_var_name(cls, env_key: str | None) -> str | None:
        """Apply request-scoped Generate/env aliasing to an env-key lookup.

        The alias map is key-to-key only. Secret values remain in UserEnv/system env;
        this helper only changes which key the existing API-key owner reads.
        """
        normalized = str(env_key or "").strip()
        if not normalized:
            return None
        try:
            from kait_os_main.core.runtime.env_alias_context import resolve_env_key_alias

            resolved, alias_applied = resolve_env_key_alias(normalized)
            if alias_applied:
                logger.debug("[APIKeyManager] Applying runtime env alias: %s -> %s", normalized, resolved)
            return resolved or normalized
        except Exception as exc:
            logger.debug("[APIKeyManager] Runtime env alias resolution skipped for %s: %s", normalized, exc)
            return normalized

    @classmethod
    def _get_prefetched_api_key(
        cls,
        provider: str,
        env_key: str | None,
    ) -> tuple[str | None, str | None]:
        """Resolve a provider key from the request-scoped UserEnv snapshot."""

        provider_lower = str(provider or "").strip().lower()
        candidate_keys = [env_key]
        if provider_lower == "google":
            candidate_keys.append("GEMINI_API_KEY")
        elif provider_lower == "gemini":
            candidate_keys.append("GOOGLE_API_KEY")
        elif provider_lower in {"kimi", "moonshot"}:
            candidate_keys.append("KIMI_API_KEY")

        try:
            from kait_os_main.core.runtime.env_alias_context import get_prefetched_user_env_value

            for candidate in candidate_keys:
                if not candidate:
                    continue
                value = get_prefetched_user_env_value(candidate)
                if value:
                    return value, cls._runtime_env_var_name(candidate)
        except Exception as exc:
            logger.debug("Prefetched User Env API-key lookup skipped for %s: %s", provider, exc)
        return None, None

    @staticmethod
    def _prefetched_user_env_loaded() -> bool:
        try:
            from kait_os_main.core.runtime.env_alias_context import is_prefetched_user_env_loaded

            return is_prefetched_user_env_loaded()
        except Exception:
            return False

    @classmethod
    async def get_api_key(
        cls, provider: str, *, api_key: str | None = None, user_id: UUID | None = None, db: AsyncSession | None = None
    ) -> str | None:
        """
        API 키 가져오기 (3-tier fallback)

        우선순위:
        1. 직접 전달된 api_key (최우선)
        2. User Environment Variables (사용자별) ← NEW!
        3. System Environment Variables (서버 전역, 폴백)

        Args:
            provider: "google", "openai", "anthropic" 등
            api_key: 직접 전달된 키 (선택)
            user_id: 사용자 ID (선택, User Env 조회용)
            db: DB 세션 (선택, User Env 조회용)

        Returns:
            API 키 또는 None

        Example:
            >>> # LLM Processor에서 호출
            >>> api_key = await APIKeyManager.get_api_key(
            ...     provider="google",
            ...     api_key=config.get("api_key"),  # Node에 직접 입력된 키
            ...     user_id=context.user_id,        # User Env 조회
            ...     db=context.db
            ... )
        """
        # 1. Explicit (최우선)
        if api_key:
            logger.debug(f"✅ Using explicit API key for {provider}")
            return api_key

        provider_lower = str(provider or "").strip().lower()

        # 2. Request-scoped prefetched User Environment (DB-less boundary)
        env_key = cls._runtime_env_var_name(cls.resolve_env_var_name(provider_lower))
        cached_key, cached_env_key = cls._get_prefetched_api_key(provider_lower, env_key)
        if cached_key:
            logger.debug("Using prefetched User Env '%s' for %s", cached_env_key, provider)
            return cached_key

        # 3. User Environment Variables (사용자별)
        if user_id and db and not cls._prefetched_user_env_loaded():
            try:
                # UserEnvService 동적 임포트 (순환 임포트 방지)
                from kait_os_main.core.runtime.service_ports import get_user_env_service

                env_service = get_user_env_service()
                if env_key:
                    user_key = await env_service.get_env(db=db, user_id=user_id, key=env_key)

                    if user_key:
                        logger.info(f"✅ Using User Env '{env_key}' for {provider} (user: {str(user_id)[:8]}...)")
                        return user_key

            except Exception as e:
                logger.warning(f"Failed to get User Env API key for {provider}: {e}")

        # 3. System Environment Variables (폴백)
        env_var = cls._runtime_env_var_name(cls.resolve_env_var_name(provider_lower))
        if env_var:
            key = os.getenv(env_var)
            if key:
                logger.debug(f"Using system env '{env_var}' for {provider}")
                return key

        # 4. 대체 환경변수 시도 (예: GOOGLE_API_KEY vs GEMINI_API_KEY)
        if provider_lower == "google":
            key = os.getenv("GEMINI_API_KEY")
            if key:
                logger.debug("API key for Google loaded from GEMINI_API_KEY")
                return key
        elif provider_lower == "gemini":
            key = os.getenv("GOOGLE_API_KEY")
            if key:
                logger.debug("API key for Gemini loaded from GOOGLE_API_KEY")
                return key

        elif provider_lower in {"kimi", "moonshot"}:
            key = os.getenv("KIMI_API_KEY")
            if key:
                logger.debug("API key for Moonshot loaded from KIMI_API_KEY")
                return key

        logger.warning(f"No API key found for {provider}")
        return None

    @classmethod
    def resolve_env_var_name(cls, provider: str, api_key_env: str | None = None, model_name: str | None = None) -> str:
        """
        Provider에 대한 환경변수 이름 결정 (동적 해결)
        """
        if api_key_env:
            return api_key_env

        provider_lower = provider.lower()

        # 1. 특수 케이스 확인 (provider 이름 기준)
        if provider_lower in cls.SPECIAL_CASE_ENV_VARS:
            return cls.SPECIAL_CASE_ENV_VARS[provider_lower]

        # 2. 기본 컨벤션 (Convention over Configuration)
        return f"{provider_lower.upper()}_API_KEY"

    @classmethod
    def get_credential_sync(
        cls,
        provider: str,
        api_key: str | None = None,
        user_id: str | UUID | None = None,
        api_key_env: str | None = None,
        model_name: str | None = None,
    ) -> ResolvedProviderCredential:
        """Resolve a credential together with its selected env key and endpoint affinity."""
        provider_lower = str(provider or "").strip().lower()
        env_var_name = cls._runtime_env_var_name(
            cls.resolve_env_var_name(provider_lower, api_key_env, model_name)
        )

        if api_key:
            return ResolvedProviderCredential(
                value=api_key, env_key=env_var_name, source="explicit"
            )

        cached_value, cached_env_key = cls._get_prefetched_api_key(provider_lower, env_var_name)
        if cached_value:
            return ResolvedProviderCredential(
                value=cached_value,
                env_key=cached_env_key or env_var_name,
                source="prefetched_user_env",
            )

        if user_id and env_var_name and not cls._prefetched_user_env_loaded():
            user_value, metadata_base_url = cls._get_user_env_credential_sync(
                user_id, provider_lower, env_var_name
            )
            if user_value:
                logger.debug(
                    "Using User Env credential for %s (env: %s, endpoint_affinity: %s)",
                    provider,
                    env_var_name,
                    bool(metadata_base_url),
                )
                return ResolvedProviderCredential(
                    value=user_value,
                    env_key=env_var_name,
                    base_url=metadata_base_url,
                    source="user_env",
                )

        value = cls.get_api_key_sync(
            provider=provider,
            api_key=None,
            user_id=None,
            api_key_env=api_key_env,
            model_name=model_name,
        )
        if value:
            selected_env_key = env_var_name
            if provider_lower == "google" and os.getenv("GEMINI_API_KEY") == value:
                selected_env_key = "GEMINI_API_KEY"
            elif provider_lower == "gemini" and os.getenv("GOOGLE_API_KEY") == value:
                selected_env_key = "GOOGLE_API_KEY"
            elif provider_lower in {"kimi", "moonshot"} and os.getenv("KIMI_API_KEY") == value:
                selected_env_key = "KIMI_API_KEY"
            return ResolvedProviderCredential(
                value=value,
                env_key=selected_env_key,
                source=f"system_env:{selected_env_key}" if selected_env_key else "system_env",
            )

        return ResolvedProviderCredential(value=None, env_key=env_var_name)

    @classmethod
    def get_api_key_sync(
        cls,
        provider: str,
        api_key: str | None = None,
        user_id: str | UUID | None = None,
        api_key_env: str | None = None,
        model_name: str | None = None,
    ) -> str | None:
        """
        API 키 가져오기 (동기 버전, User Env 지원)
        """
        # 1. 직접 전달된 키
        if api_key:
            return api_key

        provider_lower = str(provider or "").strip().lower()

        # ✅ 환경변수 이름 동적 결정 (모델명 기반 추론 포함)
        env_var_name = cls._runtime_env_var_name(cls.resolve_env_var_name(provider_lower, api_key_env, model_name))

        cached_key, _cached_env_key = cls._get_prefetched_api_key(provider_lower, env_var_name)
        if cached_key:
            return cached_key

        # 2. User Environment Variables (사용자별)
        if user_id and not cls._prefetched_user_env_loaded():
            user_key = cls._get_user_env_api_key_sync(user_id, provider_lower, env_var_name)
            if user_key:
                logger.debug(f"✅ Using User Env key for {provider} (env: {env_var_name})")
                return user_key

        # 3. System Environment Variables (폴백)
        key = os.getenv(env_var_name)
        if key:
            logger.debug(f"Using system env '{env_var_name}' for {provider}")
            return key

        # 4. (Optional) Legacy fallback for Google/Gemini cross-compatibility
        if provider_lower == "google" and not key:
            return os.getenv("GEMINI_API_KEY")
        if provider_lower == "gemini" and not key:
            return os.getenv("GOOGLE_API_KEY")

        if provider_lower in {"kimi", "moonshot"} and not key:
            return os.getenv("KIMI_API_KEY")

        return None

    @classmethod
    def _get_sync_engine(cls):
        """Sync Engine 싱글톤 획득 (thread-safe, lazy init)"""
        global _sync_engine, _sync_engine_lock

        # Initialize lock if needed (runtime safety)
        if _sync_engine_lock is None:
            import threading
            _sync_engine_lock = threading.Lock()

        if _sync_engine is None:
            with _sync_engine_lock:
                if _sync_engine is None:
                    from sqlalchemy import create_engine
                    from sqlalchemy.pool import NullPool

                    from kait_os_main.core.config import config

                    db_url = config.get_database_url(async_mode=False)

                    if (db_url or "").strip().lower().startswith("sqlite"):
                        _sync_engine = create_engine(
                            db_url,
                            poolclass=NullPool,
                            connect_args={"check_same_thread": False},
                        )
                    else:
                        _sync_engine = create_engine(
                            db_url,
                            pool_pre_ping=True,
                            pool_size=2,
                            max_overflow=3,
                        )
                    logger.debug("[APIKeyManager] Sync engine initialized")
        return _sync_engine

    @classmethod
    def _get_user_env_api_key_sync(
        cls, user_id: str | UUID, provider: str, api_key_env: str | None = None
    ) -> str | None:
        """User Environment API Key 조회 (Sync)"""
        try:
            from sqlalchemy import select
            from sqlalchemy.orm import Session

            from kait_os_main.core.security.encryption import SecretEncryption
            from kait_os_main.db_models.user_executor_config import UserExecutorConfig

            engine = cls._get_sync_engine()

            # 환경변수 키 결정 (이미 resolve_env_var_name으로 결정해서 넘기는게 좋지만 인터페이스 유지)
            if api_key_env:
                env_key = cls._runtime_env_var_name(api_key_env)
            else:
                env_key = cls._runtime_env_var_name(cls.resolve_env_var_name(provider, None))

            if not env_key:
                return None

            # UUID 변환
            if isinstance(user_id, str):
                try:
                    user_uuid = UUID(user_id)
                except ValueError:
                    user_uuid = user_id # might fail query if not uuid
            else:
                user_uuid = user_id

            with Session(engine) as session:
                stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
                config = session.execute(stmt).scalar_one_or_none()

                if not config:
                    return None

                # 1. Encrypted Secrets
                if config.encrypted_secrets:
                    try:
                        secrets = SecretEncryption.decrypt_secrets(str(user_uuid), config.encrypted_secrets)
                        if env_key in secrets:
                            return secrets[env_key]
                    except Exception as e:
                        logger.warning(f"Failed to decrypt User Env secrets: {e}")

                # 2. Plain Env Variables
                if config.env_variables and env_key in config.env_variables:
                    return config.env_variables[env_key]

            return None
        except Exception as e:
            logger.warning(f"Failed to load User Env for {provider}: {e}")
            return None

    @classmethod
    def _get_user_env_credential_sync(
        cls, user_id: str | UUID, provider: str, api_key_env: str
    ) -> tuple[str | None, str | None]:
        """Load a user-env credential and its optional Base URL in one snapshot."""
        try:
            from sqlalchemy import select
            from sqlalchemy.orm import Session

            from kait_os_main.core.security.encryption import SecretEncryption
            from kait_os_main.db_models.user_executor_config import UserExecutorConfig

            if isinstance(user_id, str):
                try:
                    user_uuid = UUID(user_id)
                except ValueError:
                    return None, None
            else:
                user_uuid = user_id

            env_key = cls._runtime_env_var_name(api_key_env)
            if not env_key:
                return None, None

            with Session(cls._get_sync_engine()) as session:
                stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
                config = session.execute(stmt).scalar_one_or_none()
                if not config:
                    return None, None

                value = None
                encrypted_values = getattr(config, "encrypted_secrets", None)
                if encrypted_values:
                    try:
                        values = SecretEncryption.decrypt_secrets(str(user_uuid), encrypted_values)
                        value = values.get(env_key)
                    except Exception as exc:
                        logger.warning("Failed to decrypt User Env values: %s", exc)

                if value is None:
                    env_variables = config.env_variables or {}
                    value = env_variables.get(env_key)

                metadata = config.env_metadata or {}
                entry = metadata.get(env_key) if isinstance(metadata, dict) else None
                metadata_base_url = None
                if isinstance(entry, dict):
                    raw_base_url = entry.get("base_url")
                    if isinstance(raw_base_url, str) and raw_base_url.strip():
                        metadata_base_url = raw_base_url.strip().rstrip("/")

                return value, metadata_base_url
        except Exception as exc:
            logger.warning("Failed to load User Env credential for %s: %s", provider, exc)
            return None, None

    @classmethod
    def get_base_url(
        cls,
        provider: str,
        base_url: str | None = None,
        model_name: str | None = None,
        *,
        return_source: bool = False,
    ) -> str | tuple[str | None, str]:
        """Base URL 가져오기.

        Args:
            provider: provider id
            base_url: explicit config value
            model_name: reserved for future use
            return_source: True이면 (url, source) 튜플 반환
        """
        _ = model_name
        resolved_url: str | None = None
        source = "none"

        # 1. 직접 전달된 URL
        if base_url:
            resolved_url = base_url
            source = "config"
            return (resolved_url, source) if return_source else resolved_url

        # 2. 환경변수에서 가져오기
        env_var = f"{provider.upper()}_BASE_URL"
        url = os.getenv(env_var)
        if url:
            logger.debug(f"Base URL for {provider} loaded from {env_var}")
            resolved_url = url
            source = f"env:{env_var}"
            return (resolved_url, source) if return_source else resolved_url

        # 3. 기본 매핑에서 가져오기
        if provider in cls.BASE_URL_MAP:
            resolved_url = cls.BASE_URL_MAP[provider]
            source = "base_url_map"
            return (resolved_url, source) if return_source else resolved_url

        return (resolved_url, source) if return_source else resolved_url

    @classmethod
    def validate_api_key(cls, provider: str, api_key: str) -> bool:
        """API 키 유효성 검증 (형식만)"""
        if not api_key:
            return False

        # 기본 검증
        if len(api_key) < 10:
            return False

        # 제공자별 형식 검증
        if provider == "openai":
            return api_key.startswith("sk-")
        elif provider == "anthropic":
            return api_key.startswith("sk-ant-")
        elif provider in ["google", "gemini"]:
            return len(api_key) == 39  # Google API 키는 보통 39자

        # 기타 제공자는 기본 통과
        return True

    @classmethod
    def mask_api_key(cls, api_key: str) -> str:
        """Return a non-plaintext API-key identity for operational logs."""
        if not api_key:
            return "None"
        return fingerprint_secret(api_key, namespace="provider_api_key")

    @classmethod
    def setup_environment(cls, provider: str, config: dict[str, Any]) -> dict[str, Any]:
        """환경 설정"""
        result = {}

        # API 키 설정
        api_key = cls.get_api_key_sync(
            provider,
            api_key=config.get("api_key"),
            api_key_env=config.get("api_key_env"),
            model_name=config.get("model_name") or config.get("model"),
        )
        if api_key:
            result["api_key"] = api_key
            logger.info("%s API key configured: key_id=%s", provider, cls.mask_api_key(api_key))
        else:
            logger.warning(f"No API key configured for {provider}")

        # Base URL 설정
        base_url = cls.get_base_url(provider, config.get("base_url"))
        if base_url:
            result["base_url"] = base_url
            logger.info(f"{provider} base URL: {base_url}")

        return result
