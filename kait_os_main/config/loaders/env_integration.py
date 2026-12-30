# 파일명: config/loaders/env_integration.py
"""
환경변수 통합 시스템
우선순위: 하드코딩 > 사용자 환경변수 > 시스템 환경변수
"""

import logging
import os
import re
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.utils.logger import mask_identifier

logger = logging.getLogger(__name__)

# UserVariable system -> UserEnvService로 대체
# 사용자 환경변수는 UserExecutorConfig를 통해 관리


class EnvIntegration:
    """
    환경변수 통합 관리자

    우선순위:
    1. 하드코딩된 값 (코드에서 직접 전달)
    2. 사용자 환경변수 (UserEnvService)
    3. 시스템 환경변수 (.env)
    """

    @staticmethod
    def _resolve_runtime_env_key(key: str) -> str:
        resolved_key = key
        try:
            from kait_os_main.core.runtime.env_alias_context import resolve_env_key_alias

            aliased_key, alias_applied = resolve_env_key_alias(key)
            if alias_applied:
                logger.debug("[EnvResolver] Applying runtime env alias: %s -> %s", key, aliased_key)
                resolved_key = aliased_key
        except Exception as exc:
            logger.debug("[EnvResolver] Runtime env alias resolution skipped for %s: %s", key, exc)
        return resolved_key

    async def get(
        self,
        key: str,
        default: Any = None,
        user_id: UUID | None = None,
        db: AsyncSession | None = None,
        hardcoded_value: Any = None,
    ) -> Any:
        """
        환경변수 가져오기 (우선순위 적용)

        Args:
            key: 변수명
            default: 기본값
            user_id: 사용자 ID
            db: 데이터베이스 세션
            hardcoded_value: 하드코딩된 값 (최우선)

        Returns:
            변수값 (우선순위에 따라)
        """
        # 1. 하드코딩된 값 (최우선)
        if hardcoded_value is not None:
            logger.debug(f"Using hardcoded value for {key}")
            return hardcoded_value

        resolved_key = self._resolve_runtime_env_key(key)

        # Detached/native handlers intentionally lose live DB capability. Their
        # request-scoped UserEnv snapshot is the portable user credential source.
        cache_loaded = False
        try:
            from kait_os_main.core.runtime.env_alias_context import (
                get_prefetched_user_env_value,
                is_prefetched_user_env_loaded,
            )

            cache_loaded = is_prefetched_user_env_loaded()
            cached_value = get_prefetched_user_env_value(resolved_key)
        except Exception as exc:
            logger.debug("[EnvResolver] Prefetched UserEnv lookup skipped for %s: %s", resolved_key, exc)
            cached_value = None
        if cached_value is not None:
            logger.debug("Using prefetched user environment variable for %s", resolved_key)
            return cached_value

        # 2. 사용자 환경변수 (user_id + db 제공 시)
        if user_id and db and not cache_loaded:
            logger.debug(
                "[EnvResolver] Attempting user env lookup: key=%s user_id=%s",
                resolved_key,
                mask_identifier(user_id),
            )
            from kait_os_main.services.system.user_env_service import UserEnvService

            user_value = await UserEnvService.get_env(db, user_id, resolved_key)
            logger.debug(
                "[EnvResolver] User env lookup result: key=%s value_present=%s",
                resolved_key,
                user_value is not None,
            )
            if user_value is not None:
                logger.debug(f"Using user environment variable for {resolved_key}")
                return user_value
        else:
            logger.debug(
                "[EnvResolver] Skipping user env lookup: key=%s user_id=%s db_present=%s prefetched=%s",
                resolved_key,
                mask_identifier(user_id),
                bool(db),
                cache_loaded,
            )

        # 3. 시스템 환경변수
        env_value = os.getenv(resolved_key)
        if env_value is not None:
            logger.debug(f"Using environment variable for {resolved_key}")
            return env_value

        # 4. 기본값
        logger.debug(f"Using default value for {key}")
        return default


    async def get_credential(
        self,
        key: str,
        default: Any = None,
        user_id: UUID | None = None,
        db: AsyncSession | None = None,
        hardcoded_value: Any = None,
    ) -> dict[str, Any]:
        """Return a backward-compatible credential envelope for a user/system env key.

        ``get()`` remains value-only. This helper exposes optional metadata such as
        per-credential ``base_url`` without changing existing call sites.
        """
        value = await self.get(
            key=key,
            default=default,
            user_id=user_id,
            db=db,
            hardcoded_value=hardcoded_value,
        )
        base_url = None
        if user_id and db:
            try:
                from kait_os_main.services.system.user_env_service import UserEnvService

                base_url = await UserEnvService.get_env_base_url(db, user_id, self._resolve_runtime_env_key(key))
            except Exception as exc:
                logger.debug("[EnvResolver] Credential metadata lookup failed for %s: %s", key, exc)
        return {"key": key, "value": value, "base_url": base_url}

    async def get_many(
        self,
        keys: list[str],
        user_id: UUID | None = None,
        db: AsyncSession | None = None,
        hardcoded_values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        여러 환경변수 한 번에 가져오기

        Args:
            keys: 변수명 리스트
            user_id: 사용자 ID
            db: 데이터베이스 세션
            hardcoded_values: 하드코딩된 값들

        Returns:
            변수명: 값 딕셔너리
        """
        result = {}
        hardcoded_values = hardcoded_values or {}

        for key in keys:
            result[key] = await self.get(key=key, user_id=user_id, db=db, hardcoded_value=hardcoded_values.get(key))

        return result

    async def get_all_for_context(self, include_system: bool = True) -> dict[str, str]:
        """
        시스템 환경변수 가져오기

        Args:
            include_system: True면 모든 환경변수, False면 빈 dict

        Returns:
            환경변수 딕셔너리
        """
        if include_system:
            return dict(os.environ)
        return {}

    @asynccontextmanager
    async def override(self, **overrides):
        """
        임시로 변수 오버라이드 (컨텍스트 매니저)

        Usage:
            async with env_integration.override(API_KEY="temp_key"):
                # 이 블록 안에서는 API_KEY가 "temp_key"로 오버라이드됨
                value = await env_integration.get("API_KEY")
        """
        old_env = {}

        try:
            # 기존 값 백업하고 오버라이드
            for key, value in overrides.items():
                old_env[key] = os.environ.get(key)
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = str(value)

            yield

        finally:
            # 원래 값으로 복원
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


# 싱글톤 인스턴스
env_integration = EnvIntegration()


# 헬퍼 함수들 (간편 사용)
async def get_env(key: str, default: Any = None, user_id: UUID | None = None, db: AsyncSession | None = None) -> Any:
    """환경변수 가져오기 (간편 함수)"""
    return await env_integration.get(key, default, user_id, db)


async def get_api_key(provider: str, user_id: UUID | None = None, db: AsyncSession | None = None) -> str | None:
    """
    특정 프로바이더의 API 키 가져오기

    Args:
        provider: 프로바이더명 (openai, anthropic, google 등)

    Returns:
        API 키 또는 None
    """
    key_names = {
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "google": "GOOGLE_API_KEY",
        "gemini": "GOOGLE_API_KEY",
    }

    key_name = key_names.get(provider.lower())
    if not key_name:
        # 커스텀 프로바이더의 경우
        key_name = f"{provider.upper()}_API_KEY"

    return await get_env(key_name, user_id=user_id, db=db)


async def get_tool_config(
    tool_name: str, user_id: UUID | None = None, db: AsyncSession | None = None
) -> dict[str, Any]:
    """
    특정 도구의 설정 가져오기

    도구별로 필요한 모든 환경변수를 가져옴
    """
    # 도구별 필요한 변수 매핑
    tool_vars = {
        "web_search": ["SEARCH_API_KEY", "SEARCH_ENGINE_ID"],
        "weather": ["WEATHER_API_KEY", "WEATHER_API_URL"],
        "image_search": ["UNSPLASH_ACCESS_KEY", "PIXABAY_API_KEY", "PEXELS_API_KEY"],
        # 커스텀 도구는 동적으로 처리
    }

    vars_needed = tool_vars.get(tool_name, [])

    # 커스텀 도구의 경우 패턴 매칭
    if not vars_needed:
        # CUSTOM_TOOL_XXX 패턴의 모든 변수 찾기
        prefix = f"CUSTOM_{tool_name.upper()}_"
        all_vars = await env_integration.get_all_for_context()
        vars_needed = [k for k in all_vars.keys() if k.startswith(prefix)]

    # 변수들 가져오기
    config = {}
    for var in vars_needed:
        value = await get_env(var, user_id=user_id, db=db)
        if value is not None:
            config[var] = value

    return config


# 호환성을 위한 별칭 (기존 코드에서 env_resolver 사용)
env_resolver = env_integration


def resolve_env_in_string(value: str) -> str:
    """
    문자열 내 ${VAR_NAME} 패턴을 환경변수로 치환합니다.

    Args:
        value: 치환할 문자열

    Returns:
        환경변수가 치환된 문자열 (없으면 원본 유지)
    """

    def replacer(match):
        var_name = match.group(1)
        return os.getenv(var_name, match.group(0))

    return re.sub(r"\$\{([A-Z_][A-Z0-9_]*)\}", replacer, value)
