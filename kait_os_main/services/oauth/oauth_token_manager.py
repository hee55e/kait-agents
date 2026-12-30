"""
범용 OAuth Token Manager
모든 OAuth2 커넥터(GitHub, Google, Slack 등)의 토큰 자동 갱신 통합 관리

설계 원칙:
1. Provider-agnostic: 커넥터별 개별 코드 불필요
2. Manifest-driven: connectors/manifest.json에서 갱신 설정 로드
3. Auto-detection: 401/403 감지 시 자동 갱신
4. Alias support: 환경변수 이름 fallback (GITHUB_TOKEN → GITHUB_ACCESS_TOKEN)
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.user import crud_user_connector
from kait_os_main.services.connector_auth_runtime import (
    build_oauth_refresh_token_request_kwargs,
    get_connector_oauth_token_policy,
    resolve_oauth_refresh_token,
)
from kait_os_main.services.connector_handlers import connector_registry
from kait_os_main.services.system import app_paths
from kait_os_main.services.system.user_env_service import UserEnvService
from kait_os_main.utils.logger import summarize_oauth_error_payload, summarize_oauth_error_response

logger = logging.getLogger(__name__)


class OAuthProviderConfig:
    """
    OAuth Provider 설정 (Connector Manifest 기반)

    Manifest 구조:
    {
      "token_refresh_config": {
        "enabled": true,
        "refresh_endpoint": "https://...",
        "method": "POST",
        "grant_type": "refresh_token",
        "token_field_names": {
          "access_token": "GITHUB_ACCESS_TOKEN",
          "refresh_token": "GITHUB_REFRESH_TOKEN"
        },
        "env_aliases": {
          "GITHUB_TOKEN": "GITHUB_ACCESS_TOKEN"
        },
        "auto_refresh_on_401": true,
        "buffer_seconds": 300
      }
    }
    """

    def __init__(self, provider_name: str, manifest_data: dict[str, Any]):
        self.provider_name = provider_name
        self.manifest = manifest_data

        # Refresh Config 추출
        refresh_config = manifest_data.get("token_refresh_config", {})

        self.enabled = refresh_config.get("enabled", False)
        self.refresh_endpoint = refresh_config.get("refresh_endpoint") or manifest_data.get("token_url")
        self.method = refresh_config.get("method", "POST")
        self.grant_type = refresh_config.get("grant_type", "refresh_token")
        self.oauth_token_policy = get_connector_oauth_token_policy(manifest_data)
        self.client_auth_method = self.oauth_token_policy.refresh.client_auth_method
        self.request_encoding = self.oauth_token_policy.refresh.request_encoding
        # Compatibility attribute; canonical runtime meaning is request_encoding.
        self.body_format = self.request_encoding
        self.refresh_token_policy = self.oauth_token_policy.refresh.refresh_token_policy
        self.token_source = str(refresh_config.get("token_source") or "refresh_token").strip().lower()
        self.token_param = str(refresh_config.get("token_param") or self.token_source).strip()
        self.include_client_id = self.oauth_token_policy.refresh.include_client_id
        self.resource = refresh_config.get("resource") or manifest_data.get("oauth_resource")

        # 토큰 필드 이름 매핑
        token_fields = refresh_config.get("token_field_names", {})
        self.access_token_env = token_fields.get("access_token", f"{provider_name.upper()}_ACCESS_TOKEN")
        self.refresh_token_env = token_fields.get("refresh_token", f"{provider_name.upper()}_REFRESH_TOKEN")
        self.expires_in_env = token_fields.get("expires_in", f"{provider_name.upper()}_TOKEN_EXPIRES_IN")
        self.expires_at_env = token_fields.get("expires_at", f"{provider_name.upper()}_TOKEN_EXPIRES_AT")

        # 환경변수 Alias (레거시 호환)
        self.env_aliases = refresh_config.get("env_aliases", {})

        # Client ID/Secret
        self.client_id_env = manifest_data.get("client_id_env", f"{provider_name.upper()}_CLIENT_ID")
        self.client_secret_env = manifest_data.get("client_secret_env", f"{provider_name.upper()}_CLIENT_SECRET")

        # 자동 갱신 설정
        self.auto_refresh_on_401 = refresh_config.get("auto_refresh_on_401", True)
        self.buffer_seconds = refresh_config.get("buffer_seconds", 300)  # 5분 버퍼

    def get_env_key_with_alias(self, primary_key: str) -> list[str]:
        """
        환경변수 키 + Alias 목록 반환 (fallback 순서)

        Example:
            primary_key = "GITHUB_ACCESS_TOKEN"
            aliases = {"GITHUB_TOKEN": "GITHUB_ACCESS_TOKEN"}
            → ["GITHUB_ACCESS_TOKEN", "GITHUB_TOKEN"]
        """
        keys = [primary_key]

        # Alias에서 primary_key를 가리키는 모든 키 찾기
        for alias, target in self.env_aliases.items():
            if target == primary_key and alias not in keys:
                keys.append(alias)

        return keys


class OAuthTokenManager:
    """
    범용 OAuth Token Manager

    기능:
    1. 토큰 만료 감지
    2. 자동 갱신 (Refresh Token 사용)
    3. UserExecutorConfig 자동 업데이트
    4. 환경변수 Alias 지원
    """

    def __init__(self):
        self._provider_configs: dict[str, OAuthProviderConfig] = {}
        self._load_provider_configs()

    def _load_provider_configs(self):
        """
        connectors/manifest.json에서 Provider 설정 로드
        """

        # Loading is fail-closed and all-or-nothing, including explicit reloads.
        self._provider_configs = {}
        try:
            manifest_path = app_paths.get_package_root() / "connectors" / "manifest.json"

            if not manifest_path.exists():
                logger.warning(f"Connector manifest not found: {manifest_path}")
                return

            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)

            # Validate the complete OAuth provider set before publishing any entry.
            # A malformed provider must not leave earlier manifest entries registered.
            staged_provider_configs: dict[str, OAuthProviderConfig] = {}
            disabled_provider_names: list[str] = []
            for provider_name, provider_data in manifest.items():
                if provider_data.get("auth_type") in {"oauth2", "oauth2_device"}:
                    config = OAuthProviderConfig(provider_name, provider_data)
                    if config.enabled:
                        staged_provider_configs[provider_name] = config
                    else:
                        disabled_provider_names.append(provider_name)

            self._provider_configs = staged_provider_configs
            for provider_name in staged_provider_configs:
                logger.info(f"✅ OAuth Provider registered: {provider_name} (auto-refresh enabled)")
            for provider_name in disabled_provider_names:
                logger.debug(f"⚠️ OAuth Provider {provider_name} loaded but auto-refresh disabled")

        except Exception as e:
            logger.error(f"Failed to load provider configs: {e}", exc_info=True)

    def get_provider_config(self, provider_name: str) -> OAuthProviderConfig | None:
        """Provider 설정 가져오기"""
        return self._provider_configs.get(provider_name.lower())

    async def get_token_with_fallback(
        self, db: AsyncSession, user_id: UUID, provider_config: OAuthProviderConfig, token_type: str = "access_token"
    ) -> str | None:
        """
        환경변수 + Alias fallback으로 토큰 조회

        Args:
            token_type: "access_token" 또는 "refresh_token"

        Returns:
            토큰 값 또는 None
        """
        if token_type == "access_token":
            primary_key = provider_config.access_token_env
        elif token_type == "refresh_token":
            primary_key = provider_config.refresh_token_env
        else:
            raise ValueError(f"Invalid token_type: {token_type}")

        # Alias 포함 모든 키 시도
        keys_to_try = provider_config.get_env_key_with_alias(primary_key)

        for key in keys_to_try:
            value = await UserEnvService.get_env(db, user_id, key)
            if value:
                if key != primary_key:
                    logger.info(f"🔄 Using alias '{key}' for '{primary_key}' (user {user_id})")
                return value

        return None

    async def refresh_token(
        self, db: AsyncSession, user_id: UUID, provider_name: str, *, force: bool = False
    ) -> tuple[bool, str | None]:
        """
        OAuth 토큰 자동 갱신

        Args:
            db: DB 세션
            user_id: 사용자 ID
            provider_name: Provider 이름 ("github", "google" 등)
            force: True면 무조건 갱신

        Returns:
            (성공 여부, 에러 메시지)
        """
        try:
            # 1. Provider Config 조회
            config = self.get_provider_config(provider_name)

            if not config:
                return False, f"Provider '{provider_name}' not found or auto-refresh disabled"

            if not config.enabled:
                return False, f"Token refresh disabled for provider '{provider_name}'"

            if config.refresh_token_policy == "rotating_must_replace":
                success = await connector_registry.refresh_rotating_token(db, user_id, provider_name)
                return success, None if success else "Rotating refresh blocked; re-authentication may be required"

            # 2. Canonical connector state first; env projection is fallback only.
            connector = await crud_user_connector.get_connector(db, user_id, provider_name)
            connector_config = connector.config if connector and isinstance(connector.config, dict) else {}
            client_id = str(connector_config.get("oauth_client_id") or "").strip() or None
            if not client_id:
                client_id = await UserEnvService.get_env(db, user_id, config.client_id_env)
            client_secret = await UserEnvService.get_env(db, user_id, config.client_secret_env)

            source_token = None
            existing_refresh_token = None
            if connector and connector.encrypted_credentials:
                try:
                    canonical_credentials = json.loads(connector.encrypted_credentials)
                    if isinstance(canonical_credentials, dict):
                        from kait_os_main.services.connector_handlers.registry_mixins.tokens import get_token_encryption

                        encryption = get_token_encryption()
                        encrypted_source = canonical_credentials.get(config.token_source)
                        if encrypted_source:
                            source_token = encryption.decrypt(encrypted_source)
                        encrypted_refresh = canonical_credentials.get("refresh_token")
                        if encrypted_refresh:
                            existing_refresh_token = encryption.decrypt(encrypted_refresh)
                except Exception as exc:
                    logger.error("Canonical refresh source could not be read for %s: %s", provider_name, exc)
                    return False, f"Stored refresh source for {provider_name} is invalid"
            if not source_token:
                source_token = await self.get_token_with_fallback(db, user_id, config, config.token_source)

            if not source_token:
                logger.warning("No %s for %s (user %s). Re-authentication required.", config.token_source, provider_name, user_id)
                return False, f"{config.token_source} not found for {provider_name}. Please re-authenticate via OAuth."

            # 3. Token Refresh API 호출
            logger.info(f"🔄 Refreshing {provider_name} token for user {user_id}")

            resource = connector_config.get("oauth_resource") or config.resource
            request_kwargs = build_oauth_refresh_token_request_kwargs(
                source_token=source_token,
                client_id=client_id,
                client_secret=client_secret,
                client_auth_method=config.client_auth_method,
                request_encoding=config.request_encoding,
                include_client_id=config.include_client_id,
                token_param=config.token_param,
                grant_type=config.grant_type,
                resource=resource if isinstance(resource, str) else None,
            )

            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.request(
                    method=config.method,
                    url=config.refresh_endpoint,
                    **request_kwargs,
                )

                response.raise_for_status()
                token_data = response.json()

            # 4. 응답 검증
            if "error" in token_data:
                error_msg = summarize_oauth_error_payload(
                    token_data,
                    status_code=response.status_code,
                    default_error="token_refresh_failed",
                )
                logger.error("❌ %s token refresh failed: %s", provider_name, error_msg)
                return False, f"{provider_name} API error: {error_msg}"

            new_access_token = token_data.get("access_token")
            expires_in = token_data.get("expires_in")

            if not isinstance(new_access_token, str) or not new_access_token.strip():
                error_msg = summarize_oauth_error_payload(
                    token_data,
                    status_code=response.status_code,
                    default_error="missing_access_token",
                )
                logger.error("❌ Invalid %s token response: %s", provider_name, error_msg)
                return False, f"Invalid response from {provider_name}"

            resolved_refresh_token = resolve_oauth_refresh_token(
                policy=config.refresh_token_policy,
                existing_refresh_token=existing_refresh_token,
                returned_refresh_token=token_data.get("refresh_token"),
            )

            # 5. Update canonical connector state and runtime projection together.
            await connector_registry.persist_token(
                db,
                user_id,
                provider_name,
                display_name=(connector.display_name if connector else config.provider_name.title()),
                access_token=new_access_token,
                refresh_token=resolved_refresh_token,
                expires_in=expires_in,
            )

            if expires_in:
                expires_at = datetime.utcnow() + timedelta(seconds=int(expires_in))
                logger.info(
                    f"✅ {provider_name} token refreshed for user {user_id}. Expires at {expires_at.isoformat()}"
                )
            else:
                logger.info(f"✅ {provider_name} token refreshed for user {user_id}")

            return True, None

        except httpx.HTTPStatusError as e:
            error_msg = summarize_oauth_error_response(e.response, default_error="token_refresh_failed")
            logger.error("❌ %s token refresh HTTP error: %s", provider_name, error_msg)
            return False, error_msg

        except Exception as e:
            logger.error(f"❌ {provider_name} token refresh failed for user {user_id}: {e}", exc_info=True)
            return False, str(e)

    async def is_token_expired(self, db: AsyncSession, user_id: UUID, provider_name: str) -> bool:
        """
        토큰 만료 여부 확인 (buffer 포함)

        Returns:
            True if expired or unknown
        """
        try:
            config = self.get_provider_config(provider_name)
            if not config:
                return True

            expires_at_str = await UserEnvService.get_env(db, user_id, config.expires_at_env)

            if not expires_at_str:
                # 만료 시각 정보 없음 → 보수적으로 만료된 것으로 간주
                logger.debug(f"No expiration info for {provider_name} (user {user_id}). Assuming expired.")
                return True

            expires_at = datetime.fromisoformat(expires_at_str)
            now = datetime.utcnow()
            buffer = timedelta(seconds=config.buffer_seconds)

            is_expired = now >= (expires_at - buffer)

            if is_expired:
                logger.info(f"⏰ {provider_name} token for user {user_id} is expired or near expiration")

            return is_expired

        except Exception as e:
            logger.error(f"Error checking {provider_name} token expiration for user {user_id}: {e}")
            return True

    async def auto_refresh_if_needed(
        self, db: AsyncSession, user_id: UUID, provider_name: str
    ) -> tuple[bool, str | None]:
        """
        토큰 만료 확인 후 필요 시 자동 갱신

        Returns:
            (갱신 성공 또는 불필요, 에러 메시지)
        """
        # 만료 확인
        if not await self.is_token_expired(db, user_id, provider_name):
            logger.debug(f"{provider_name} token for user {user_id} is still valid")
            return True, None

        # 만료됨 → 자동 갱신
        logger.info(f"{provider_name} token for user {user_id} is expired. Auto-refreshing...")
        return await self.refresh_token(db, user_id, provider_name)


# 싱글톤 인스턴스
_oauth_token_manager = OAuthTokenManager()


def get_oauth_token_manager() -> OAuthTokenManager:
    """OAuthTokenManager 싱글톤 가져오기"""
    return _oauth_token_manager
