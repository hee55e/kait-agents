"""
User Environment Service
사용자 환경변수 관리 서비스

사용자별 전역 환경변수 (API 키, 설정 값 등) 조회/저장
"""

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.security.encryption import SecretEncryption
from kait_os_main.crud.user import crud_user_executor_config
from kait_os_main.utils.db_session_state import is_db_session_usable

logger = logging.getLogger(__name__)


class UserEnvService:
    """
    사용자 환경변수 서비스

    기능:
    - 사용자별 환경변수 조회 (암호화된 secrets + 일반 env)
    - 3-tier fallback: User Env → System Env → None
    - Secret 여부 자동 판단
    """

    # Secret 키 패턴 (휴리스틱)
    SECRET_PATTERNS = ["API_KEY", "SECRET", "PASSWORD", "TOKEN", "CREDENTIALS", "PRIVATE_KEY", "AUTH"]

    @classmethod
    async def get_env(cls, db: AsyncSession, user_id: UUID, key: str, default: str | None = None) -> str | None:
        """
        사용자 환경변수 조회

        우선순위:
        1. User Environment (encrypted_secrets)
        2. User Environment (env_variables)
        3. default 값

        Args:
            db: DB 세션
            user_id: 사용자 ID
            key: 환경변수 키 (예: "GOOGLE_API_KEY")
            default: 기본값

        Returns:
            환경변수 값 또는 default

        Example:
            >>> api_key = await UserEnvService.get_env(db, user_id, "GOOGLE_API_KEY")
            >>> print(api_key)
            'AIzaSyAbc123...'
        """
        if not is_db_session_usable(db):
            logger.warning("Skipping user env '%s' lookup for user %s: DB session is in invalid state", key, user_id)
            return default

        try:
            # UserExecutorConfig 조회
            config = await crud_user_executor_config.get_user_config(db, user_id)

            if not config:
                logger.debug(f"No config found for user {user_id}, using default")
                return default

            # 1. encrypted_secrets에서 조회 (Secret 우선)
            if config.encrypted_secrets:
                try:
                    secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)

                    if key in secrets:
                        logger.debug(f"✅ Found '{key}' in encrypted_secrets for user {user_id}")
                        return secrets[key]
                except Exception as e:
                    logger.error(f"Failed to decrypt secrets for user {user_id}: {e}")

            # 2. env_variables에서 조회 (일반 환경변수)
            env_vars = config.env_variables or {}
            if key in env_vars:
                logger.debug(f"✅ Found '{key}' in env_variables for user {user_id}")
                return env_vars[key]

            # 3. 없으면 default
            logger.debug(f"'{key}' not found for user {user_id}, using default")
            return default

        except Exception as e:
            logger.error(f"Error getting user env '{key}' for user {user_id}: {e}")
            return default

    @staticmethod
    async def get_encrypted_env(db: AsyncSession, user_id: UUID, key: str) -> str | None:
        """An exact encrypted lookup. No public, client, alias or system fallback."""
        if not user_id or not key or not is_db_session_usable(db):
            return None
        try:
            ciphertext = await crud_user_executor_config.get_user_encrypted_secrets(db, user_id)
            if not ciphertext:
                return None
            values = SecretEncryption.decrypt_secrets(str(user_id), ciphertext)
            value = values.get(key) if isinstance(values, dict) else None
            return value if isinstance(value, str) and value.strip() else None
        except Exception as exc:
            logger.warning("Encrypted user environment lookup failed (%s)", type(exc).__name__)
            return None

    @classmethod
    async def get_env_values(
        cls,
        db: AsyncSession,
        user_id: UUID,
        keys: list[str] | tuple[str, ...] | set[str],
        defaults: dict[str, str | None] | None = None,
        *,
        strict: bool = False,
    ) -> dict[str, str | None]:
        """Fetch multiple user environment values with one user-config lookup.

        This preserves the same precedence as ``get_env`` for each key:
        encrypted_secrets > env_variables > provided default.
        """
        defaults = defaults or {}
        ordered_keys: list[str] = []
        seen: set[str] = set()
        for key in keys or []:
            normalized_key = str(key or "").strip()
            if not normalized_key or normalized_key in seen:
                continue
            seen.add(normalized_key)
            ordered_keys.append(normalized_key)

        if not ordered_keys:
            return {}

        result: dict[str, str | None] = {
            key: defaults[key]
            for key in ordered_keys
            if key in defaults
        }

        if not is_db_session_usable(db):
            if strict:
                raise RuntimeError("user environment DB session is unusable")
            logger.warning("Skipping multi user env lookup for user %s: DB session is in invalid state", user_id)
            return result

        try:
            config = await crud_user_executor_config.get_user_config(db, user_id)
            if not config:
                logger.debug("No config found for user %s, using defaults", user_id)
                return result

            secrets: dict[str, Any] = {}
            if config.encrypted_secrets:
                try:
                    secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
                except Exception as e:
                    if strict:
                        raise
                    logger.error(f"Failed to decrypt secrets for user {user_id}: {e}")

            if strict and (not isinstance(secrets, dict) or config.env_variables is not None and not isinstance(config.env_variables, dict)):
                raise ValueError("user environment payload is invalid")
            env_vars = config.env_variables or {}
            for key in ordered_keys:
                if key in secrets:
                    logger.debug(f"✅ Found '{key}' in encrypted_secrets for user {user_id}")
                    result[key] = secrets[key]
                    continue
                if key in env_vars:
                    logger.debug(f"✅ Found '{key}' in env_variables for user {user_id}")
                    result[key] = env_vars[key]

            return result

        except Exception as e:
            if strict:
                raise
            logger.error(f"Error getting user env values for user {user_id}: {e}")
            return result

    @classmethod
    def _normalize_base_url(cls, base_url: str | None) -> str | None:
        if base_url is None:
            return None
        value = str(base_url or "").strip().rstrip("/")
        if not value:
            return None
        if not value.startswith(("https://", "http://")):
            raise ValueError("base_url must start with http:// or https://")
        return value

    @classmethod
    async def get_env_base_url(
        cls,
        db: AsyncSession,
        user_id: UUID,
        key: str,
        default: str | None = None,
    ) -> str | None:
        """Return optional Base URL metadata associated with a user environment variable."""
        if not is_db_session_usable(db):
            logger.warning("Skipping user env base_url '%s' lookup for user %s: DB session is in invalid state", key, user_id)
            return default
        try:
            config = await crud_user_executor_config.get_user_config(db, user_id)
            if not config:
                return default
            metadata = config.env_metadata or {}
            entry = metadata.get(key) if isinstance(metadata, dict) else None
            if isinstance(entry, dict):
                base_url = entry.get("base_url")
                if isinstance(base_url, str) and base_url.strip():
                    return base_url.strip().rstrip("/")
            return default
        except Exception as e:
            logger.error(f"Error getting user env base_url '{key}' for user {user_id}: {e}")
            return default

    @classmethod
    async def set_env_base_url(
        cls,
        db: AsyncSession,
        user_id: UUID,
        key: str,
        base_url: str | None,
    ) -> bool:
        """Update only optional Base URL metadata for an existing environment variable."""
        try:
            normalized_base_url = cls._normalize_base_url(base_url)
            config = await crud_user_executor_config.get_user_config_for_update(db, user_id)
            if not config:
                return False

            secrets: dict[str, Any] = {}
            if config.encrypted_secrets:
                try:
                    secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
                except Exception as e:
                    logger.warning(f"Failed to decrypt existing secrets while updating base_url: {e}")
            env_vars = config.env_variables or {}
            if key not in secrets and key not in env_vars:
                return False

            metadata = config.env_metadata or {}
            now_iso = datetime.now(UTC).isoformat()
            existing_metadata = metadata.get(key, {}) if isinstance(metadata.get(key, {}), dict) else {}
            next_entry = {
                **existing_metadata,
                "updated_at": now_iso,
            }
            if normalized_base_url:
                next_entry["base_url"] = normalized_base_url
            else:
                next_entry.pop("base_url", None)
            config.env_metadata = {**metadata, key: next_entry}

            await db.commit()
            await db.refresh(config)
            cls._invalidate_request_user_env_cache(user_id)
            return True
        except Exception as e:
            logger.error(f"Failed to set env base_url '{key}' for user {user_id}: {e}")
            await db.rollback()
            return False

    @staticmethod
    def _invalidate_request_user_env_cache(user_id: UUID) -> None:
        """Invalidate the current request's UserEnv projection after a durable mutation."""
        try:
            from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

            context = get_tool_execution_context() or {}
            context_user_id = context.get("user_id")
            if context_user_id in (None, ""):
                context_user = context.get("user")
                context_user_id = getattr(context_user, "user_id", None) if context_user is not None else None
            if context_user_id not in (None, "") and str(context_user_id) != str(user_id):
                return
            update_tool_execution_context(
                {
                    "_user_env_cache": {},
                    "_user_env_cache_loaded": False,
                }
            )
        except Exception as error:
            logger.debug("Failed to invalidate request UserEnv cache for user %s: %s", user_id, error)

    @classmethod
    async def set_env(
        cls,
        db: AsyncSession,
        user_id: UUID,
        key: str,
        value: str,
        *,
        is_secret: bool | None = None,
        category: str = "custom",
        label: str | None = None,
        base_url: str | None = None,
    ) -> bool:
        """
        사용자 환경변수 설정

        Args:
            db: DB 세션
            user_id: 사용자 ID
            key: 환경변수 키
            value: 환경변수 값
            is_secret: Secret 여부 (None이면 자동 판단)
            category: 카테고리 ("llm_providers", "tools", "custom")
            label: UI 표시용 라벨
            base_url: 이 환경변수/credential에 연결할 선택적 API Base URL

        Returns:
            성공 여부

        Example:
            >>> await UserEnvService.set_env(
            ...     db, user_id,
            ...     "GOOGLE_API_KEY", "AIza...",
            ...     is_secret=True,
            ...     category="llm_providers"
            ... )
        """
        try:
            normalized_base_url = cls._normalize_base_url(base_url)

            # encrypted_secrets and env_metadata are whole-row blobs. Refresh
            # under the lock even if this session already loaded the ORM row.
            config = await crud_user_executor_config.get_user_config_for_update(db, user_id)
            if config is None:
                await crud_user_executor_config.get_or_create_user_config(db, user_id)
                config = await crud_user_executor_config.get_user_config_for_update(db, user_id)
                if config is None:
                    raise RuntimeError("Unable to lock user environment")

            # is_secret 자동 판단
            if is_secret is None:
                is_secret = cls._is_secret_key(key)

            # Secret이면 encrypted_secrets에 저장
            if is_secret:
                # 기존 secrets 복호화
                secrets = {}
                if config.encrypted_secrets:
                    # A failed read is not an empty store. Abort the entire update
                    # instead of replacing unrelated credentials with a one-key map.
                    secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)

                # 업데이트
                secrets[key] = value

                # 재암호화
                config.encrypted_secrets = SecretEncryption.encrypt_secrets(str(user_id), secrets)

                # 동일 키가 public env에도 남아있으면 제거 (중복 방지)
                env_vars = config.env_variables or {}
                if key in env_vars:
                    config.env_variables = {k: v for k, v in env_vars.items() if k != key}

                logger.info(f"✅ Set secret env '{key}' for user {user_id}")

            # 일반 환경변수
            else:
                # IMPORTANT: JSONB 필드는 새 dict를 할당해야 SQLAlchemy가 변경 감지
                env_vars = config.env_variables or {}
                new_env_vars = {**env_vars, key: value}
                config.env_variables = new_env_vars

                # 동일 키가 encrypted_secrets에도 남아있으면 제거 (중복 방지)
                if config.encrypted_secrets:
                    try:
                        secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
                        if key in secrets:
                            del secrets[key]
                            config.encrypted_secrets = (
                                SecretEncryption.encrypt_secrets(str(user_id), secrets) if secrets else None
                            )
                    except Exception as e:
                        logger.warning(f"Failed to clean duplicate secret '{key}' for user {user_id}: {e}")

                logger.info(f"✅ Set public env '{key}' for user {user_id}")

            # Metadata 업데이트
            # IMPORTANT: JSONB 필드는 새 dict를 할당해야 SQLAlchemy가 변경 감지
            metadata = config.env_metadata or {}
            now_iso = datetime.now(UTC).isoformat()
            existing_metadata_raw = metadata.get(key, {})
            existing_metadata = existing_metadata_raw if isinstance(existing_metadata_raw, dict) else {}
            existing_base_url = existing_metadata.get("base_url")
            base_url_metadata = (
                {"base_url": normalized_base_url}
                if normalized_base_url
                else ({"base_url": existing_base_url} if existing_base_url else {})
            )
            new_metadata = {
                **metadata,
                key: {
                    "category": category,
                    "label": label or existing_metadata.get("label") or key.replace("_", " ").title(),
                    "masked": is_secret,
                    "created_at": existing_metadata.get("created_at", now_iso),
                    "updated_at": now_iso,
                    **base_url_metadata,
                },
            }
            config.env_metadata = new_metadata

            # Nothing reads this row after commit. A failed post-commit refresh
            # must not turn a durable save into an invitation to submit again.
            await db.commit()
            cls._invalidate_request_user_env_cache(user_id)

        except Exception as e:
            # DB/driver exceptions may include parameter values.
            logger.error("Failed to set env '%s' for user %s (%s)", key, user_id, type(e).__name__)
            await db.rollback()
            return False

        await cls._end_sessions_hidden_by_saved_config(user_id, key, value)
        return True

    @staticmethod
    async def _end_sessions_hidden_by_saved_config(user_id: UUID, key: str, value: str) -> None:
        """A saved config that hides a session-owning tool ends the user's sessions.

        Hidden, the tool cannot receive a stop from the model (Computer Use:
        ``enabled=false`` or every configurable action ``deny``), so its live
        sessions end now instead of waiting for idle end. Never fails the save.
        """
        try:
            from kait_os_main.services.system.config_provider import (
                native_connector_config_hides_session_tool,
            )

            if native_connector_config_hides_session_tool(key, value) != "native-computer-use":
                return
            from kait_os_main.services.runtime.computer_use_owner_runtime import (
                end_computer_use_sessions_for_hidden_connector,
            )

            await end_computer_use_sessions_for_hidden_connector(user_id=str(user_id))
        except Exception:
            logger.warning(
                "Ending Computer Use sessions after a hiding '%s' save failed for user %s",
                key,
                user_id,
                exc_info=True,
            )

    @classmethod
    async def delete_env(
        cls,
        db: AsyncSession,
        user_id: UUID,
        key: str,
        *,
        commit: bool = True,
        raise_on_error: bool = False,
    ) -> bool:
        """Delete one user env key.

        ``commit=False`` lets a higher-level lifecycle operation batch several
        credential and reference mutations into one transaction. Cache invalidation
        then belongs to that caller after its final commit.
        """
        try:
            config = await crud_user_executor_config.get_user_config_for_update(db, user_id)
            if not config:
                return False

            found = False
            if config.encrypted_secrets:
                secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
                if key in secrets:
                    del secrets[key]
                    found = True
                    config.encrypted_secrets = (
                        SecretEncryption.encrypt_secrets(str(user_id), secrets)
                        if secrets
                        else None
                    )

            env_vars = config.env_variables or {}
            if key in env_vars:
                config.env_variables = {k: v for k, v in env_vars.items() if k != key}
                found = True

            metadata = config.env_metadata or {}
            if key in metadata:
                config.env_metadata = {k: v for k, v in metadata.items() if k != key}

            if not found:
                return False

            if commit:
                await db.commit()
                cls._invalidate_request_user_env_cache(user_id)
                logger.info("✅ Deleted env '%s' for user %s", key, user_id)
            else:
                await db.flush()
                # The caller's later commit decides; its lifecycle owns the rest.
                return True

        except Exception as e:
            logger.error("Failed to delete env '%s' for user %s: %s", key, user_id, e)
            if commit:
                await db.rollback()
            if raise_on_error:
                raise
            return False

        # What applies after the deletion is the process configuration (or the
        # typed defaults). If that hides a session-owning tool, its sessions end
        # now, exactly as after a save that hides it.
        await cls._end_sessions_hidden_by_saved_config(user_id, key, os.getenv(key) or "")
        return True

    @classmethod
    async def list_env(cls, db: AsyncSession, user_id: UUID, include_secrets: bool = False) -> dict[str, Any]:
        """
        사용자 환경변수 목록 조회

        Args:
            db: DB 세션
            user_id: 사용자 ID
            include_secrets: Secret 값 포함 여부 (False면 마스킹)

        Returns:
            {
                "variables": [
                    {"key": "GOOGLE_API_KEY", "value": "AIza..." or "AIza...xyz",
                     "is_secret": True, "category": "llm_providers"},
                    ...
                ],
                "categories": {"llm_providers": 2, "tools": 1}
            }
        """
        try:
            config = await crud_user_executor_config.get_user_config(db, user_id)
        except Exception as e:
            logger.error(f"Error listing user env for user {user_id}: {e}")
            return {"variables": [], "categories": {}}

        if not config:
            return {"variables": [], "categories": {}}

        variables = []
        categories = {}
        seen_keys: set[str] = set()

        # Metadata
        metadata = config.env_metadata or {}

        # encrypted_secrets
        if config.encrypted_secrets:
            try:
                secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)

                for key, value in secrets.items():
                    if key.startswith("__KAIT_OAUTH_RUNTIME__:"):
                        continue
                    # Legacy JSON values still need the same string/masking contract.
                    display_value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    meta = metadata.get(key, {})
                    category = meta.get("category", "custom")

                    variables.append(
                        {
                            "key": key,
                            "value": display_value if include_secrets else SecretEncryption.mask_secret(display_value),
                            "is_secret": True,
                            "category": category,
                            "label": meta.get("label"),
                            "created_at": meta.get("created_at"),
                            "updated_at": meta.get("updated_at"),
                            "base_url": meta.get("base_url"),
                        }
                    )
                    seen_keys.add(key)

                    categories[category] = categories.get(category, 0) + 1

            except Exception as e:
                logger.error(f"Failed to decrypt secrets for user {user_id}: {e}")

        # env_variables
        env_vars = config.env_variables or {}
        for key, value in env_vars.items():
            # ProviderOAuthService stores durable quarantine state alongside env values.
            # It is internal account metadata, not an editable environment variable.
            if key.startswith("__KAIT_OAUTH_RUNTIME__:"):
                continue
            # encrypted_secrets 우선 정책: 중복 키는 public 쪽 항목을 숨김
            if key in seen_keys:
                logger.debug(f"Duplicate env key skipped (public shadowed by secret): {key}")
                continue

            meta = metadata.get(key, {})
            category = meta.get("category", "custom")

            variables.append(
                {
                    "key": key,
                    "value": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
                    "is_secret": False,
                    "category": category,
                    "label": meta.get("label"),
                    "created_at": meta.get("created_at"),
                    "updated_at": meta.get("updated_at"),
                    "base_url": meta.get("base_url"),
                }
            )

            categories[category] = categories.get(category, 0) + 1

        return {"variables": variables, "categories": categories}

    @classmethod
    def _is_secret_key(cls, key: str) -> bool:
        """
        환경변수 키가 secret인지 자동 판단

        휴리스틱: API_KEY, SECRET, PASSWORD 등 포함

        Args:
            key: 환경변수 키

        Returns:
            True if secret
        """
        key_upper = key.upper()
        return any(pattern in key_upper for pattern in cls.SECRET_PATTERNS)


# 전역 인스턴스 (싱글톤 패턴)
_user_env_service = UserEnvService()


def get_user_env_service() -> UserEnvService:
    """UserEnvService 싱글톤 가져오기"""
    return _user_env_service
