from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from jose import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.core.security.encryption import SecretEncryption
from kait_os_main.crud.user import crud_user_connector, crud_user_executor_config
from kait_os_main.services.connector_auth_runtime import (
    AUTH_MODE_AKSK_JWT,
    AUTH_MODE_COUPANG_HMAC,
    AUTH_MODE_OAUTH2,
    AUTH_MODE_STATIC_CREDENTIAL_PAIR,
    build_oauth_refresh_token_request_kwargs,
    get_connector_credential_fields,
    get_connector_oauth_token_policy,
    normalize_connector_auth_mode,
    normalize_oauth_scopes,
    resolve_oauth_refresh_token,
)
from kait_os_main.services.system.user_env_service import UserEnvService
from kait_os_main.utils.token_encryption import get_token_encryption

logger = logging.getLogger(__name__)


class ConnectorTokenMixin:
    """토큰/연결 상태 관리 책임."""

    @staticmethod
    def _default_runtime_token_env_key(connector_id: str) -> str | None:
        """Build the env-safe fallback key for custom connector token projections."""
        connector_prefix = re.sub(r"[^A-Za-z0-9_]", "_", str(connector_id or "").strip()).upper()
        connector_prefix = re.sub(r"_+", "_", connector_prefix).strip("_")
        return f"{connector_prefix}_ACCESS_TOKEN" if connector_prefix else None

    def _collect_runtime_access_token_env_keys(self, connector_id: str, connector_config: dict[str, Any]) -> set[str]:
        keys: set[str] = set()
        config = connector_config or {}

        for candidate in (config.get("token_env"), config.get("access_token_env")):
            if isinstance(candidate, str) and candidate.strip():
                keys.add(candidate.strip())

        refresh_config = config.get("token_refresh_config")
        if isinstance(refresh_config, dict):
            token_fields = refresh_config.get("token_field_names")
            if isinstance(token_fields, dict):
                candidate_access = token_fields.get("access_token")
                if isinstance(candidate_access, str) and candidate_access.strip():
                    keys.add(candidate_access.strip())

            env_aliases = refresh_config.get("env_aliases")
            if isinstance(env_aliases, dict):
                for alias, target in env_aliases.items():
                    if not isinstance(alias, str) or not alias.strip():
                        continue
                    if isinstance(target, str) and target.strip() in keys:
                        keys.add(alias.strip())

        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode in {AUTH_MODE_STATIC_CREDENTIAL_PAIR, AUTH_MODE_COUPANG_HMAC}:
            for field in get_connector_credential_fields(config):
                candidate = str(field.get("env") or "").strip()
                if candidate:
                    keys.add(candidate)

        if not keys:
            fallback_key = self._default_runtime_token_env_key(connector_id)
            if fallback_key:
                keys.add(fallback_key)

        return keys

    def find_connector_by_runtime_env_key(self, env_key: str) -> str | None:
        normalized_env_key = str(env_key or "").strip()
        if not normalized_env_key:
            return None

        manifest = self._load_manifest()
        for connector_id, config in manifest.items():
            if normalized_env_key in self._collect_runtime_access_token_env_keys(connector_id, config or {}):
                return connector_id
        return None

    async def _find_user_connector_by_runtime_env_key(
        self,
        db: AsyncSession,
        user_id: UUID,
        env_key: str,
    ) -> str | None:
        """Resolve custom connector fallback keys from the user's connector instances."""
        normalized_env_key = str(env_key or "").strip()
        if not normalized_env_key:
            return None
        connectors = await crud_user_connector.get_user_connectors(db, user_id)
        matches = [
            str(connector.connector_id)
            for connector in connectors
            if self._default_runtime_token_env_key(str(connector.connector_id)) == normalized_env_key
        ]
        return matches[0] if len(matches) == 1 else None

    async def get_runtime_env_value(
        self,
        db: AsyncSession,
        user_id: UUID,
        env_key: str,
    ) -> str | None:
        connector_id = self.find_connector_by_runtime_env_key(env_key)
        if not connector_id:
            connector_id = await self._find_user_connector_by_runtime_env_key(db, user_id, env_key)
        if not connector_id:
            return None

        return await self.get_runtime_access_token(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            requested_env_key=env_key,
        )

    async def get_runtime_access_token(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        requested_env_key: str | None = None,
    ) -> str | None:
        config = self.get_config_safe(connector_id) or {}
        connector_type = config.get("connector_type")
        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), connector_type)

        if requested_env_key:
            allowed_env_keys = self._collect_runtime_access_token_env_keys(connector_id, config)
            if requested_env_key not in allowed_env_keys:
                return None

        if auth_mode == AUTH_MODE_AKSK_JWT:
            return await self._build_aksk_jwt_access_token(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                config=config,
            )
        if auth_mode in {AUTH_MODE_STATIC_CREDENTIAL_PAIR, AUTH_MODE_COUPANG_HMAC}:
            if not requested_env_key:
                return None
            value = await env_resolver.get(key=requested_env_key, user_id=user_id, db=db)
            if value is None:
                value = os.getenv(requested_env_key)
            return str(value) if value not in (None, "") else None

        return await self.get_decrypted_token(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
        )

    async def _build_aksk_jwt_access_token(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> str | None:
        access_key_env = str(config.get("client_id_env") or config.get("access_key_env") or "").strip()
        secret_key_env = str(config.get("client_secret_env") or config.get("secret_key_env") or "").strip()
        if not access_key_env or not secret_key_env:
            logger.warning("AK/SK JWT connector '%s' is missing key env names", connector_id)
            return None

        access_key = await env_resolver.get(key=access_key_env, user_id=user_id, db=db)
        if access_key is None:
            access_key = os.getenv(access_key_env)
        secret_key = await env_resolver.get(key=secret_key_env, user_id=user_id, db=db)
        if secret_key is None:
            secret_key = os.getenv(secret_key_env)

        if not access_key or not secret_key:
            logger.debug("AK/SK JWT connector '%s' is missing runtime keys", connector_id)
            return None

        signing_config = config.get("jwt_signing_config") or {}
        algorithm = str(signing_config.get("algorithm") or "HS256").strip() or "HS256"
        ttl_seconds = int(signing_config.get("token_ttl_seconds") or 1800)
        not_before_skew = int(signing_config.get("not_before_skew_seconds") or 5)
        issuer_claim = str(signing_config.get("issuer_claim") or "iss").strip() or "iss"
        expires_claim = str(signing_config.get("expires_claim") or "exp").strip() or "exp"
        not_before_claim = str(signing_config.get("not_before_claim") or "nbf").strip() or "nbf"

        now = int(datetime.now(UTC).timestamp())
        payload = {
            issuer_claim: str(access_key),
            expires_claim: now + max(ttl_seconds, 30),
            not_before_claim: max(0, now - max(not_before_skew, 0)),
        }

        try:
            connector = await crud_user_connector.get_connector(db, user_id, connector_id)
            if connector:
                await crud_user_connector.update_last_used(db, user_id, connector_id)
        except Exception as exc:
            logger.debug("Failed to update last_used for AK/SK connector '%s': %s", connector_id, exc)

        return jwt.encode(payload, str(secret_key), algorithm=algorithm)

    async def persist_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
        access_token: str,
        refresh_token: str | None = None,
        expires_in: int | None = None,
        runtime_env_overrides: dict[str, str] | None = None,
        config_updates: dict[str, Any] | None = None,
        commit: bool = True,
        expected_credentials: str | None = None,
    ) -> None:
        """Persist canonical token state, optionally inside a caller-owned transaction."""
        encryption = get_token_encryption()

        credentials = {
            "access_token": encryption.encrypt(access_token),
        }
        if refresh_token:
            credentials["refresh_token"] = encryption.encrypt(refresh_token)
        encrypted_credentials = json.dumps(credentials)

        expires_at = None
        if expires_in:
            expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)

        config = self.get_config_safe(connector_id)
        connector_type = config.get("connector_type", "mcp") if config else "mcp"
        existing = await crud_user_connector.get_connector(db, user_id, connector_id)

        if existing:
            new_config = existing.config.copy() if existing.config else {}
            if config_updates:
                new_config.update(config_updates)

            if expected_credentials is not None:
                from sqlalchemy import update
                from kait_os_main.db_models.user_connector import UserConnector
                result = await db.execute(update(UserConnector).where(
                    UserConnector.user_id == user_id,
                    UserConnector.connector_id == connector_id,
                    UserConnector.encrypted_credentials == expected_credentials,
                ).values(
                    encrypted_credentials=encrypted_credentials,
                    expires_at=expires_at,
                    last_refreshed_at=datetime.now(UTC),
                    status="connected", status_message=None, config=new_config,
                ).execution_options(synchronize_session=False))
                if result.rowcount != 1:
                    raise RuntimeError("Canonical credentials changed during rotating refresh; replacement not persisted")
                await db.refresh(existing)
            else:
                await crud_user_connector.update_connector(
                    db,
                    user_id,
                    connector_id,
                    encrypted_credentials=encrypted_credentials,
                    expires_at=expires_at,
                    last_refreshed_at=datetime.now(UTC),
                    status="connected",
                    status_message=None,
                    config=new_config,
                )
        else:
            if expected_credentials is not None:
                raise RuntimeError("Canonical connector removed during rotating refresh")
            new_config = config_updates or {}
            await crud_user_connector.create_connector(
                db,
                user_id,
                connector_id,
                connector_type=connector_type,
                display_name=display_name,
                encrypted_credentials=encrypted_credentials,
                expires_at=expires_at,
                config=new_config,
            )

        await self._persist_runtime_env_tokens(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            runtime_env_overrides=runtime_env_overrides,
        )

        if commit:
            await db.commit()
            self.increment_epoch()
            UserEnvService._invalidate_request_user_env_cache(user_id)
        logger.info(
            "Stored OAuth token for connector '%s' (user=%s transaction=%s)",
            connector_id,
            str(user_id)[:8],
            "committed" if commit else "caller-owned",
        )

    def _resolve_direct_credential_contract(
        self,
        connector_id: str,
    ) -> tuple[dict[str, Any], str, tuple[dict[str, Any], ...], list[str], list[str]]:
        """Validate one manifest-authored typed direct-credential contract."""
        config = self.get_config_safe(connector_id) or {}
        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        expected_field_count = {
            AUTH_MODE_STATIC_CREDENTIAL_PAIR: 2,
            AUTH_MODE_COUPANG_HMAC: 3,
        }.get(auth_mode)
        if expected_field_count is None:
            raise ValueError(f"Connector '{connector_id}' does not use typed direct credentials")

        credential_fields = get_connector_credential_fields(config)
        if len(credential_fields) != expected_field_count:
            raise ValueError(
                f"Connector '{connector_id}' must declare exactly {expected_field_count} credential_fields"
            )

        expected_keys = [str(field.get("key") or "").strip() for field in credential_fields]
        env_keys = [str(field.get("env") or "").strip() for field in credential_fields]
        if (
            any(not value for value in (*expected_keys, *env_keys))
            or len(set(expected_keys)) != expected_field_count
            or len(set(env_keys)) != expected_field_count
        ):
            raise ValueError(f"Connector '{connector_id}' has invalid credential_fields")
        return config, auth_mode, credential_fields, expected_keys, env_keys

    async def persist_direct_credentials(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
        credentials: dict[str, str],
        config_updates: dict[str, Any] | None = None,
    ) -> bool:
        """Persist one typed direct-credential set and its runtime projection.

        ``UserConnector.encrypted_credentials`` is canonical. The env-shaped
        projection in ``UserExecutorConfig.encrypted_secrets`` exists only for
        provider-specific execution. Both mutations commit atomically before
        any tool registration begins.
        """
        config, auth_mode, credential_fields, expected_keys, _env_keys = self._resolve_direct_credential_contract(
            connector_id
        )
        if set(credentials) != set(expected_keys):
            raise ValueError(f"Connector '{connector_id}' requires exactly: {', '.join(expected_keys)}")

        normalized_credentials = {key: str(credentials.get(key) or "").strip() for key in expected_keys}
        missing_required = [
            str(field.get("label") or field.get("key") or "credential")
            for field in credential_fields
            if bool(field.get("required", True)) and not normalized_credentials[str(field.get("key"))]
        ]
        if missing_required:
            raise ValueError(f"Missing required credential field(s): {', '.join(missing_required)}")

        existing = await crud_user_connector.get_connector(db, user_id, connector_id)
        canonical_credentials: dict[str, Any] = {}
        if existing and existing.encrypted_credentials:
            try:
                canonical_credentials = json.loads(existing.encrypted_credentials)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "Canonical connector credentials are invalid; existing credentials were not modified"
                ) from exc
            if not isinstance(canonical_credentials, dict):
                raise RuntimeError(
                    "Canonical connector credentials have an invalid format; existing credentials were not modified"
                )

        executor_config = await crud_user_executor_config.get_or_create_user_config(db, user_id)
        runtime_secrets: dict[str, str] = {}
        if executor_config.encrypted_secrets:
            try:
                runtime_secrets = SecretEncryption.decrypt_secrets(
                    str(user_id),
                    executor_config.encrypted_secrets,
                )
            except Exception as exc:
                raise RuntimeError(
                    "Stored runtime credentials could not be decrypted; existing credentials were not modified"
                ) from exc
            if not isinstance(runtime_secrets, dict):
                raise RuntimeError(
                    "Stored runtime credentials have an invalid format; existing credentials were not modified"
                )

        is_update = existing is not None
        canonical_credentials["auth_mode"] = auth_mode
        canonical_credentials["encrypted_credentials"] = SecretEncryption.encrypt_secrets(
            str(user_id),
            normalized_credentials,
        )
        canonical_credentials["credential_keys"] = expected_keys
        canonical_credentials.pop("encrypted_pair", None)
        for key in expected_keys:
            canonical_credentials.pop(key, None)
        encrypted_credentials = json.dumps(canonical_credentials, ensure_ascii=False, separators=(",", ":"))

        for field in credential_fields:
            key = str(field["key"])
            env_key = str(field["env"])
            value = normalized_credentials.get(key)
            if value:
                runtime_secrets[env_key] = value
            else:
                runtime_secrets.pop(env_key, None)
        executor_config.encrypted_secrets = SecretEncryption.encrypt_secrets(str(user_id), runtime_secrets)

        merged_config = dict(existing.config or {}) if existing and isinstance(existing.config, dict) else {}
        merged_config.update(config_updates or {})
        merged_config.update(
            {
                "auth_type": auth_mode,
                "selected_auth_mode": auth_mode,
            }
        )
        connector_type = str(config.get("connector_type") or "rest").strip() or "rest"
        if existing:
            await crud_user_connector.update_connector(
                db,
                user_id,
                connector_id,
                encrypted_credentials=encrypted_credentials,
                status="connected",
                config=merged_config,
                display_name=display_name,
                description=config.get("description"),
                icon_url=config.get("icon_url"),
            )
            existing.status_message = None
        else:
            await crud_user_connector.create_connector(
                db,
                user_id,
                connector_id,
                connector_type=connector_type,
                display_name=display_name,
                description=config.get("description"),
                icon_url=config.get("icon_url"),
                encrypted_credentials=encrypted_credentials,
                config=merged_config,
            )

        await db.commit()
        self.increment_epoch()
        logger.info(
            "Stored typed direct credentials for connector '%s' (auth_mode=%s user=%s)",
            connector_id,
            auth_mode,
            str(user_id)[:8],
        )
        return is_update

    async def persist_static_credential_pair(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
        credentials: dict[str, str],
        config_updates: dict[str, Any] | None = None,
    ) -> bool:
        """Compatibility wrapper preserving the two-field static-pair API."""
        config = self.get_config_safe(connector_id) or {}
        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode != AUTH_MODE_STATIC_CREDENTIAL_PAIR:
            raise ValueError(f"Connector '{connector_id}' does not use static_credential_pair authentication")
        return await self.persist_direct_credentials(
            db,
            user_id,
            connector_id,
            display_name=display_name,
            credentials=credentials,
            config_updates=config_updates,
        )

    async def remove_direct_credentials(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> bool:
        """Remove typed direct credentials while preserving binding and tools.

        Canonical connector credentials and the env-shaped runtime projection are
        fully decoded and validated before either owner is mutated. Corrupt state
        therefore fails closed instead of leaving a half-deleted credential set.
        """
        _config, auth_mode, _credential_fields, expected_keys, env_keys = self._resolve_direct_credential_contract(
            connector_id
        )

        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        canonical_credentials: dict[str, Any] = {}
        canonical_pair_present = False
        if connector and connector.encrypted_credentials:
            try:
                canonical_credentials = json.loads(connector.encrypted_credentials)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "Canonical connector credentials are invalid; existing credentials were not modified"
                ) from exc
            if not isinstance(canonical_credentials, dict):
                raise RuntimeError(
                    "Canonical connector credentials have an invalid format; existing credentials were not modified"
                )

            canonical_markers_present = any(
                key in canonical_credentials for key in ("auth_mode", "encrypted_credentials", "credential_keys")
            )
            if canonical_markers_present:
                encrypted_credentials = canonical_credentials.get("encrypted_credentials")
                credential_keys = canonical_credentials.get("credential_keys")
                if canonical_credentials.get("auth_mode") != auth_mode:
                    raise RuntimeError(
                        "Canonical connector credential set has an invalid auth mode; existing credentials were not modified"
                    )
                if not isinstance(encrypted_credentials, str) or not encrypted_credentials:
                    raise RuntimeError(
                        "Canonical connector credential pair is invalid; existing credentials were not modified"
                    )
                if (
                    not isinstance(credential_keys, list)
                    or any(not isinstance(key, str) for key in credential_keys)
                    or len(credential_keys) != len(expected_keys)
                    or set(credential_keys) != set(expected_keys)
                ):
                    raise RuntimeError(
                        "Canonical connector credential keys have an invalid format; existing credentials were not modified"
                    )
                try:
                    credential_values = SecretEncryption.decrypt_secrets(str(user_id), encrypted_credentials)
                except Exception as exc:
                    raise RuntimeError(
                        "Canonical connector credential pair could not be decrypted; existing credentials were not modified"
                    ) from exc
                if (
                    not isinstance(credential_values, dict)
                    or set(credential_values) != set(expected_keys)
                    or any(not str(credential_values.get(key) or "").strip() for key in expected_keys)
                ):
                    raise RuntimeError(
                        "Canonical connector credential pair has an invalid format; existing credentials were not modified"
                    )
                canonical_pair_present = True

        executor_config = await crud_user_executor_config.get_user_config(db, user_id)
        runtime_secrets: dict[str, Any] = {}
        if executor_config and executor_config.encrypted_secrets:
            try:
                runtime_secrets = SecretEncryption.decrypt_secrets(
                    str(user_id),
                    executor_config.encrypted_secrets,
                )
            except Exception as exc:
                raise RuntimeError(
                    "Stored runtime credentials could not be decrypted; existing credentials were not modified"
                ) from exc
            if not isinstance(runtime_secrets, dict):
                raise RuntimeError(
                    "Stored runtime credentials have an invalid format; existing credentials were not modified"
                )

        env_variables = (
            executor_config.env_variables if executor_config and isinstance(executor_config.env_variables, dict) else {}
        )
        env_metadata = (
            executor_config.env_metadata if executor_config and isinstance(executor_config.env_metadata, dict) else {}
        )
        pair_env_keys = set(env_keys)
        remaining_runtime_secrets = {key: value for key, value in runtime_secrets.items() if key not in pair_env_keys}
        remaining_env_variables = {key: value for key, value in env_variables.items() if key not in pair_env_keys}
        remaining_env_metadata = {key: value for key, value in env_metadata.items() if key not in pair_env_keys}
        runtime_pair_present = (
            len(remaining_runtime_secrets) != len(runtime_secrets)
            or len(remaining_env_variables) != len(env_variables)
            or len(remaining_env_metadata) != len(env_metadata)
        )
        if not canonical_pair_present and not runtime_pair_present:
            return False

        if connector:
            if canonical_pair_present:
                canonical_credentials.pop("encrypted_credentials", None)
                canonical_credentials.pop("credential_keys", None)
                if canonical_credentials.get("auth_mode") == auth_mode:
                    canonical_credentials.pop("auth_mode", None)
                connector.encrypted_credentials = (
                    json.dumps(canonical_credentials, ensure_ascii=False, separators=(",", ":"))
                    if canonical_credentials
                    else None
                )
            connector.status = "error"
            connector.status_message = (
                "User credentials removed; reconnect with a complete user or server credential set."
            )
            merged_config = dict(connector.config) if isinstance(connector.config, dict) else {}
            merged_config.pop("credential_source", None)
            connector.config = merged_config

        if executor_config and runtime_pair_present:
            executor_config.encrypted_secrets = (
                SecretEncryption.encrypt_secrets(str(user_id), remaining_runtime_secrets)
                if remaining_runtime_secrets
                else None
            )
            executor_config.env_variables = remaining_env_variables
            executor_config.env_metadata = remaining_env_metadata
            UserEnvService._invalidate_request_user_env_cache(user_id)

        await db.commit()
        self.increment_epoch()
        return True

    async def remove_static_credential_pair(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> bool:
        """Compatibility wrapper preserving the two-field static-pair API."""
        config = self.get_config_safe(connector_id) or {}
        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode != AUTH_MODE_STATIC_CREDENTIAL_PAIR:
            raise ValueError(f"Connector '{connector_id}' does not use static_credential_pair authentication")
        return await self.remove_direct_credentials(db, user_id, connector_id)

    async def activate_direct_credentials_from_server(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
    ) -> bool:
        """Create/update a binding from a complete server-owned credential set."""
        _config, _auth_mode, credential_fields, _expected_keys, _env_keys = self._resolve_direct_credential_contract(
            connector_id
        )
        server_credentials = {
            str(field.get("key")): os.getenv(str(field.get("env") or "")) or "" for field in credential_fields
        }
        if any(not str(value).strip() for value in server_credentials.values()):
            raise ValueError("A complete server credential set is not configured")
        return await self.persist_direct_credentials(
            db,
            user_id,
            connector_id,
            display_name=display_name,
            credentials=server_credentials,
            config_updates={"credential_source": "server"},
        )

    async def activate_static_credential_pair_from_server(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
    ) -> bool:
        """Compatibility wrapper preserving the two-field server-pair API."""
        config = self.get_config_safe(connector_id) or {}
        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode != AUTH_MODE_STATIC_CREDENTIAL_PAIR:
            raise ValueError(f"Connector '{connector_id}' does not use static_credential_pair authentication")
        return await self.activate_direct_credentials_from_server(
            db,
            user_id,
            connector_id,
            display_name=display_name,
        )

    async def _persist_token_deprecated(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        display_name: str,
        access_token: str,
        refresh_token: str | None = None,
    ) -> None:
        """Legacy writer retained only for explicit migration tooling; runtime does not call it."""
        encryption = get_token_encryption()
        config = await crud_user_executor_config.get_or_create_user_config(db, user_id)
        custom_settings = config.custom_settings or {}
        oauth_tokens = custom_settings.get("oauth_tokens", {})

        token_entry = {
            "access_token": encryption.encrypt(access_token),
            "connector_name": display_name,
            "created_at": datetime.utcnow().isoformat(),
        }
        if refresh_token:
            token_entry["refresh_token"] = encryption.encrypt(refresh_token)

        oauth_tokens[connector_id] = token_entry
        custom_settings["oauth_tokens"] = oauth_tokens
        config.custom_settings = custom_settings

    async def _persist_runtime_env_tokens(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        access_token: str,
        refresh_token: str | None,
        expires_in: int | None,
        runtime_env_overrides: dict[str, str] | None = None,
    ) -> None:
        """
        OAuth 연결 시 런타임 env 키에도 토큰을 동기화한다.
        - token_env / access_token_env
        - token_refresh_config.token_field_names.*
        - token_refresh_config.env_aliases (access token 대상 alias)
        """
        config = self.get_config_safe(connector_id) or {}

        access_key = None
        refresh_key = None
        expires_key = None

        refresh_cfg = config.get("token_refresh_config")
        if isinstance(refresh_cfg, dict):
            token_field_names = refresh_cfg.get("token_field_names")
            if isinstance(token_field_names, dict):
                candidate_access = token_field_names.get("access_token")
                candidate_refresh = token_field_names.get("refresh_token")
                candidate_expires = token_field_names.get("expires_at")
                if isinstance(candidate_access, str) and candidate_access.strip():
                    access_key = candidate_access.strip()
                if isinstance(candidate_refresh, str) and candidate_refresh.strip():
                    refresh_key = candidate_refresh.strip()
                if isinstance(candidate_expires, str) and candidate_expires.strip():
                    expires_key = candidate_expires.strip()

        if not access_key:
            for candidate in (config.get("token_env"), config.get("access_token_env")):
                if isinstance(candidate, str) and candidate.strip():
                    access_key = candidate.strip()
                    break

        if not access_key:
            access_key = self._default_runtime_token_env_key(connector_id)

        aliases_to_store: list[str] = []
        if isinstance(refresh_cfg, dict):
            env_aliases = refresh_cfg.get("env_aliases")
            if isinstance(env_aliases, dict):
                for alias, target in env_aliases.items():
                    if not isinstance(alias, str) or not alias.strip():
                        continue
                    if isinstance(target, str) and access_key and target.strip() == access_key:
                        aliases_to_store.append(alias.strip())

        executor_config = await crud_user_executor_config.get_or_create_user_config(db, user_id)
        secrets: dict[str, str] = {}
        encrypted_secrets = executor_config.encrypted_secrets
        if isinstance(encrypted_secrets, str) and encrypted_secrets:
            try:
                secrets = SecretEncryption.decrypt_secrets(str(user_id), encrypted_secrets)
            except Exception as exc:
                logger.error(
                    "Stored runtime credentials could not be decrypted; connector token update aborted "
                    "(connector_id=%s user=%s)",
                    connector_id,
                    str(user_id)[:8],
                )
                raise RuntimeError(
                    "Stored runtime credentials could not be decrypted; existing credentials were not modified"
                ) from exc
            if not isinstance(secrets, dict):
                logger.error(
                    "Stored runtime credentials have an invalid payload type; connector token update aborted "
                    "(connector_id=%s user=%s)",
                    connector_id,
                    str(user_id)[:8],
                )
                raise RuntimeError(
                    "Stored runtime credentials have an invalid format; existing credentials were not modified"
                )

        if access_key:
            secrets[access_key] = access_token
        for alias in aliases_to_store:
            secrets[alias] = access_token

        if refresh_token and refresh_key:
            secrets[refresh_key] = refresh_token

        if expires_in and expires_key:
            expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
            secrets[expires_key] = expires_at.isoformat()

        if isinstance(runtime_env_overrides, dict):
            for key, value in runtime_env_overrides.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                if not isinstance(value, str):
                    continue
                normalized_key = key.strip()
                normalized_value = value.strip()
                if not normalized_value:
                    continue
                secrets[normalized_key] = normalized_value

        executor_config.encrypted_secrets = SecretEncryption.encrypt_secrets(str(user_id), secrets)

    async def get_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """저장된 토큰 조회 (암호화된 상태)"""
        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        if connector and connector.encrypted_credentials:
            try:
                credentials = json.loads(connector.encrypted_credentials)
            except json.JSONDecodeError as exc:
                logger.error("Invalid canonical credentials JSON for connector '%s'", connector_id)
                raise RuntimeError("Canonical connector credentials are invalid; legacy fallback was not used") from exc
            if not isinstance(credentials, dict):
                logger.error("Invalid canonical credentials payload type for connector '%s'", connector_id)
                raise RuntimeError("Canonical connector credentials are invalid; legacy fallback was not used")
            return {
                **credentials,
                "connector_name": connector.display_name,
                "created_at": connector.created_at.isoformat() if connector.created_at else None,
                "expires_at": connector.expires_at.isoformat() if connector.expires_at else None,
                "status": connector.status,
            }

        tokens = await self._get_oauth_token_map_deprecated(db, user_id)
        return tokens.get(connector_id)

    async def get_decrypted_refresh_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> str | None:
        """Return the canonical decrypted refresh token without legacy fallback."""
        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        encrypted_credentials = getattr(connector, "encrypted_credentials", None) if connector else None
        if not encrypted_credentials:
            return None
        try:
            credentials = json.loads(encrypted_credentials)
            if not isinstance(credentials, dict):
                raise TypeError("canonical credentials payload must be an object")
            encrypted_refresh_token = credentials.get("refresh_token")
            if not encrypted_refresh_token:
                return None
            return get_token_encryption().decrypt(encrypted_refresh_token)
        except Exception as exc:
            logger.error(
                "Failed to read canonical refresh token for connector '%s' (error_type=%s)",
                connector_id,
                type(exc).__name__,
            )
            raise RuntimeError(
                "Canonical connector refresh token could not be read; legacy fallback was not used"
            ) from exc

    async def get_decrypted_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        check_expiry: bool = True,
        auto_refresh: bool = True,
    ) -> str | None:
        """복호화된 access_token 반환"""
        connector = await crud_user_connector.get_connector(db, user_id, connector_id)

        if connector and connector.encrypted_credentials:
            if json.loads(connector.encrypted_credentials).get("refresh_in_doubt"):
                return None
            if check_expiry and connector.expires_at:
                now = datetime.now(UTC)
                config = self.get_config_safe(connector_id) or {}
                refresh_config = config.get("token_refresh_config")
                refresh_config = refresh_config if isinstance(refresh_config, dict) else {}
                try:
                    buffer_seconds = max(0, int(refresh_config.get("buffer_seconds") or 0))
                except (TypeError, ValueError):
                    buffer_seconds = 0
                refresh_due = connector.expires_at <= now + timedelta(seconds=buffer_seconds)
                expired = connector.expires_at <= now
                if refresh_due and auto_refresh and bool(refresh_config.get("enabled")):
                    logger.info(
                        "Token refresh boundary reached for connector '%s' (expired=%s buffer_seconds=%s)",
                        connector_id,
                        expired,
                        buffer_seconds,
                    )
                    refreshed = await self._try_refresh_token(db, user_id, connector_id, connector)
                    if refreshed:
                        refreshed_connector = await crud_user_connector.get_connector(db, user_id, connector_id)
                        if refreshed_connector is not None:
                            connector = refreshed_connector
                    elif expired or get_connector_oauth_token_policy(config).refresh.refresh_token_policy == "rotating_must_replace":
                        await crud_user_connector.mark_connector_expired(db, user_id, connector_id)
                        await db.commit()
                        return None
                elif expired:
                    logger.warning("Token expired for connector '%s'", connector_id)
                    await crud_user_connector.mark_connector_expired(db, user_id, connector_id)
                    await db.commit()
                    return None

            try:
                credentials = json.loads(connector.encrypted_credentials)
                if not isinstance(credentials, dict):
                    raise TypeError("canonical credentials payload must be an object")
                encrypted = credentials.get("access_token")
                if not encrypted:
                    raise ValueError("canonical credentials payload is missing access_token")
                encryption = get_token_encryption()
                token = encryption.decrypt(encrypted)
                await crud_user_connector.update_last_used(db, user_id, connector_id)
                return token
            except Exception as exc:
                logger.error("Failed to read canonical token for connector '%s'", connector_id)
                raise RuntimeError(
                    "Canonical connector credentials could not be read; legacy fallback was not used"
                ) from exc

        token_entry = await self._get_oauth_token_map_deprecated(db, user_id)
        entry = token_entry.get(connector_id)
        if not entry:
            return None

        encryption = get_token_encryption()
        encrypted = entry.get("access_token")
        if encrypted:
            return encryption.decrypt(encrypted)
        return None

    async def _try_refresh_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        connector,
    ) -> bool:
        """Refresh through the single rotating owner when tokens are single-use."""
        try:
            config = self.get_config_safe(connector_id) or {}
            if get_connector_oauth_token_policy(config).refresh.refresh_token_policy == "rotating_must_replace":
                return await self.refresh_rotating_token(db, user_id, connector_id, connector=connector)
            return await self._exchange_refresh_token(db, user_id, connector_id, connector)
        except Exception as exc:
            logger.error("Invalid refresh policy for '%s' (error_type=%s)", connector_id, type(exc).__name__)
            return False

    async def refresh_rotating_token(
        self, db: AsyncSession, user_id: UUID, connector_id: str, *, connector=None
    ) -> bool:
        """Cross-process single-use refresh with a durable pre-exchange ambiguity guard.

        The guard lives on the canonical connector, not a second credential store.
        A crash, timeout, rejected replacement or failed commit leaves it set. Only
        a successful atomic token persistence (or explicit OAuth reconnect) clears it.
        A CAS additionally fences lease loss before a provider request is sent.
        """
        from sqlalchemy import select, update
        from kait_os_main.db_models.user_connector import UserConnector
        from kait_os_main.services.runtime.distributed_lock import acquire_distributed_lock

        try:
            if connector is None:
                connector = await crud_user_connector.get_connector(db, user_id, connector_id)
            observed = connector.encrypted_credentials if connector else None
            # End the pre-lock read snapshot (notably MySQL REPEATABLE READ).
            # Never discard caller-owned mutations to acquire a refresh lease.
            if db.new or db.dirty or db.deleted:
                return False
            await db.rollback()
            async with acquire_distributed_lock(
                key=f"connector-refresh:{user_id}:{connector_id}", db_session=db, timeout_ms=45000
            ):
                # Do not reuse an ORM identity-map snapshot from before lock acquisition.
                query = select(UserConnector).where(
                    UserConnector.user_id == user_id, UserConnector.connector_id == connector_id
                ).execution_options(populate_existing=True)
                current = (await db.execute(query)).scalar_one_or_none()
                if current is None or not current.encrypted_credentials:
                    return False
                credentials = json.loads(current.encrypted_credentials)
                if not isinstance(credentials, dict) or credentials.get("refresh_in_doubt"):
                    return False
                if current.encrypted_credentials != observed:
                    return True  # A queued caller already persisted a replacement.
                original = current.encrypted_credentials
                guarded = json.dumps({**credentials, "refresh_in_doubt": True})
                result = await db.execute(update(UserConnector).where(
                    UserConnector.user_id == user_id,
                    UserConnector.connector_id == connector_id,
                    UserConnector.encrypted_credentials == original,
                ).values(encrypted_credentials=guarded).execution_options(synchronize_session=False))
                if result.rowcount != 1:
                    await db.rollback()
                    return False
                await db.commit()  # Must be durable BEFORE the single-use exchange.
                current = (await db.execute(query)).scalar_one()
                success = await self._exchange_refresh_token(db, user_id, connector_id, current)
                if not success:
                    await db.rollback()  # Never roll back the already committed guard.
                return success
        except Exception as exc:
            if callable(getattr(db, "rollback", None)):
                await db.rollback()
            logger.error("Rotating refresh blocked for '%s' (error_type=%s)", connector_id, type(exc).__name__)
            return False

    async def _exchange_refresh_token(
        self, db: AsyncSession, user_id: UUID, connector_id: str, connector
    ) -> bool:
        """Exchange and atomically persist through the registry token writer."""
        try:
            credentials = json.loads(connector.encrypted_credentials)
            if not isinstance(credentials, dict):
                return False

            config = self.get_config_safe(connector_id)
            if not config:
                return False

            refresh_config = config.get("token_refresh_config")
            if not isinstance(refresh_config, dict) or not bool(refresh_config.get("enabled")):
                logger.info("Token refresh is not enabled for connector '%s'", connector_id)
                return False
            token_url = refresh_config.get("refresh_endpoint") or config.get("token_url")
            if not token_url:
                return False

            token_source = str(refresh_config.get("token_source") or "refresh_token").strip().lower()
            if token_source not in {"refresh_token", "access_token"}:
                logger.warning("Unsupported token_source for connector '%s'", connector_id)
                return False
            encrypted_source_token = credentials.get(token_source)
            if not encrypted_source_token:
                logger.warning("No %s for connector '%s'", token_source, connector_id)
                return False
            encryption = get_token_encryption()
            source_token = encryption.decrypt(encrypted_source_token)
            existing_refresh_token = None
            encrypted_refresh = credentials.get("refresh_token")
            if encrypted_refresh:
                existing_refresh_token = encryption.decrypt(encrypted_refresh)

            connector_config = connector.config if isinstance(connector.config, dict) else {}
            client_id = str(connector_config.get("oauth_client_id") or "").strip() or None
            client_secret = None
            client_id_env = config.get("client_id_env")
            client_secret_env = config.get("client_secret_env")
            if not client_id and client_id_env:
                client_id = await env_resolver.get(key=client_id_env, user_id=user_id, db=db)
            selected_auth_mode = connector_config.get("selected_auth_mode") or AUTH_MODE_OAUTH2
            oauth_token_policy = get_connector_oauth_token_policy(
                config,
                mode=selected_auth_mode,
            )
            client_auth_method = oauth_token_policy.refresh.client_auth_method
            include_client_id = oauth_token_policy.refresh.include_client_id
            if (
                client_auth_method
                in {
                    "basic",
                    "client_secret_post",
                    "conditional_client_secret_post",
                }
                and client_secret_env
            ):
                client_secret = await env_resolver.get(
                    key=client_secret_env,
                    user_id=user_id,
                    db=db,
                )
            token_param = str(refresh_config.get("token_param") or token_source).strip()
            resource = (
                refresh_config.get("resource") or connector_config.get("oauth_resource") or config.get("oauth_resource")
            )
            request_kwargs = build_oauth_refresh_token_request_kwargs(
                source_token=source_token,
                client_id=client_id,
                client_secret=client_secret,
                client_auth_method=client_auth_method,
                request_encoding=oauth_token_policy.refresh.request_encoding,
                include_client_id=include_client_id,
                token_param=token_param,
                grant_type=str(refresh_config.get("grant_type") or "refresh_token"),
                resource=resource if isinstance(resource, str) else None,
            )
            import httpx

            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.request(
                    method=str(refresh_config.get("method") or "POST").upper(),
                    url=str(token_url),
                    **request_kwargs,
                )
                response.raise_for_status()
                token_data = response.json()

            new_access_token = token_data.get("access_token")
            if not isinstance(new_access_token, str) or not new_access_token.strip():
                return False
            new_refresh_token = resolve_oauth_refresh_token(
                policy=oauth_token_policy.refresh.refresh_token_policy,
                existing_refresh_token=existing_refresh_token,
                returned_refresh_token=token_data.get("refresh_token"),
            )
            if (oauth_token_policy.refresh.refresh_token_policy == "rotating_must_replace"
                    and new_refresh_token == existing_refresh_token):
                raise ValueError("Rotating refresh requires a different replacement token")
            expires_in = token_data.get("expires_in")

            existing_scope_snapshot = connector_config.get("oauth_scopes")
            existing_requested = ()
            existing_granted = ()
            if isinstance(existing_scope_snapshot, dict):
                existing_requested = normalize_oauth_scopes(existing_scope_snapshot.get("requested"))
                existing_granted = normalize_oauth_scopes(existing_scope_snapshot.get("granted"))

            required_scopes = normalize_oauth_scopes(config.get("required_granted_scopes"))
            if "scope" in token_data:
                granted_scopes = normalize_oauth_scopes(token_data.get("scope"))
                scope_source = "token_response"
            else:
                granted_scopes = existing_granted
                scope_source = "preserved"

            if required_scopes:
                missing_scopes = sorted(set(required_scopes) - set(granted_scopes))
                if missing_scopes:
                    logger.warning(
                        "Refreshed OAuth token grant is missing required scopes for connector '%s': %s",
                        connector_id,
                        ", ".join(missing_scopes),
                    )
                    return False

            config_updates: dict[str, Any] | None = None
            if existing_scope_snapshot or required_scopes or "scope" in token_data:
                requested_scopes = existing_requested or normalize_oauth_scopes(config.get("scopes"))
                config_updates = {
                    "oauth_scopes": {
                        "requested": list(requested_scopes),
                        "granted": list(granted_scopes),
                        "source": scope_source,
                        "verified_at": datetime.now(UTC).isoformat(),
                    }
                }

            await self.persist_token(
                db,
                user_id,
                connector_id,
                display_name=connector.display_name,
                access_token=new_access_token,
                refresh_token=new_refresh_token,
                expires_in=expires_in,
                config_updates=config_updates,
                **({"expected_credentials": connector.encrypted_credentials}
                   if credentials.get("refresh_in_doubt") else {}),
            )

            logger.info("Successfully refreshed token for connector '%s'", connector_id)
            return True
        except Exception as exc:
            logger.error(
                "Failed to refresh token for connector '%s' (error_type=%s)",
                connector_id,
                type(exc).__name__,
            )
            return False

    async def remove_token(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        *,
        commit: bool = True,
    ) -> bool:
        """Remove canonical connector auth state and its user runtime projection."""
        removed = False

        if await crud_user_connector.delete_connector(db, user_id, connector_id):
            removed = True

        config = await crud_user_executor_config.get_user_config(db, user_id)
        if config and config.custom_settings:
            oauth_tokens = config.custom_settings.get("oauth_tokens", {})
            if connector_id in oauth_tokens:
                del oauth_tokens[connector_id]
                config.custom_settings["oauth_tokens"] = oauth_tokens
                removed = True

        if await self._remove_connector_runtime_env_tokens(db=db, user_id=user_id, connector_id=connector_id):
            removed = True

        if removed and commit:
            await db.commit()
            self.increment_epoch()

        return removed

    def _collect_runtime_token_env_keys(self, connector_id: str, connector_config: dict[str, Any]) -> set[str]:
        keys: set[str] = set()
        config = connector_config or {}
        fallback_access_key = self._default_runtime_token_env_key(connector_id)
        connector_prefix = fallback_access_key.removesuffix("_ACCESS_TOKEN") if fallback_access_key else ""

        for candidate in (config.get("token_env"), config.get("access_token_env")):
            if isinstance(candidate, str) and candidate.strip():
                keys.add(candidate.strip())

        refresh_config = config.get("token_refresh_config")
        if isinstance(refresh_config, dict):
            token_fields = refresh_config.get("token_field_names")
            if isinstance(token_fields, dict):
                for value in token_fields.values():
                    if isinstance(value, str) and value.strip():
                        keys.add(value.strip())

            env_aliases = refresh_config.get("env_aliases")
            if isinstance(env_aliases, dict):
                for alias, target in env_aliases.items():
                    if isinstance(alias, str) and alias.strip():
                        keys.add(alias.strip())
                    if isinstance(target, str) and target.strip():
                        keys.add(target.strip())

        if connector_prefix:
            keys.add(f"{connector_prefix}_ACCESS_TOKEN")
            keys.add(f"{connector_prefix}_REFRESH_TOKEN")
            keys.add(f"{connector_prefix}_TOKEN_EXPIRES_AT")

        runtime_mappings = config.get("runtime_env_mappings")
        if isinstance(runtime_mappings, list):
            for entry in runtime_mappings:
                if not isinstance(entry, dict):
                    continue
                env_name = entry.get("env")
                if isinstance(env_name, str) and env_name.strip():
                    keys.add(env_name.strip())

        auth_mode = normalize_connector_auth_mode(config.get("auth_type"), config.get("connector_type"))
        if auth_mode == AUTH_MODE_AKSK_JWT:
            for candidate in (
                config.get("client_id_env"),
                config.get("client_secret_env"),
                config.get("access_key_env"),
                config.get("secret_key_env"),
            ):
                if isinstance(candidate, str) and candidate.strip():
                    keys.add(candidate.strip())

        if auth_mode in {AUTH_MODE_STATIC_CREDENTIAL_PAIR, AUTH_MODE_COUPANG_HMAC}:
            for field in get_connector_credential_fields(config):
                candidate = str(field.get("env") or "").strip()
                if candidate:
                    keys.add(candidate)

        return keys

    async def _remove_connector_runtime_env_tokens(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> bool:
        config = self.get_config_safe(connector_id) or {}
        candidate_keys = self._collect_runtime_token_env_keys(connector_id, config)
        if not candidate_keys:
            return False

        executor_config = await crud_user_executor_config.get_user_config(db, user_id)
        if not executor_config:
            return False

        secrets: dict[str, Any] = {}
        if executor_config.encrypted_secrets:
            try:
                secrets = SecretEncryption.decrypt_secrets(str(user_id), executor_config.encrypted_secrets)
            except Exception as exc:
                raise RuntimeError(
                    "Stored runtime credentials could not be decrypted; connector credentials were not removed"
                ) from exc
            if not isinstance(secrets, dict):
                raise RuntimeError(
                    "Stored runtime credentials have an invalid format; connector credentials were not removed"
                )

        env_variables = executor_config.env_variables if isinstance(executor_config.env_variables, dict) else {}
        env_metadata = executor_config.env_metadata if isinstance(executor_config.env_metadata, dict) else {}
        remaining_secrets = {key: value for key, value in secrets.items() if key not in candidate_keys}
        remaining_env_variables = {key: value for key, value in env_variables.items() if key not in candidate_keys}
        remaining_env_metadata = {key: value for key, value in env_metadata.items() if key not in candidate_keys}
        removed_any = (
            len(remaining_secrets) != len(secrets)
            or len(remaining_env_variables) != len(env_variables)
            or len(remaining_env_metadata) != len(env_metadata)
        )
        if not removed_any:
            return False

        executor_config.encrypted_secrets = (
            SecretEncryption.encrypt_secrets(str(user_id), remaining_secrets) if remaining_secrets else None
        )
        executor_config.env_variables = remaining_env_variables
        executor_config.env_metadata = remaining_env_metadata
        UserEnvService._invalidate_request_user_env_cache(user_id)
        return True
