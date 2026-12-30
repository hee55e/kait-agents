"""
Provider OAuth Service
LLM Provider별 OAuth 토큰 저장/갱신/조회 통합 관리

원칙:
1) Provider manifest의 oauth_config가 단일 진실 소스
2) 토큰 저장은 UserEnvService(암호화)로 중앙 관리
3) LLMFactory는 동기 해석이 필요하므로 Sync 조회/갱신 지원
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterator
from uuid import UUID

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry
from kait_os_main.core.llm_direct.utils import APIKeyManager
from kait_os_main.core.security.encryption import SecretEncryption
from kait_os_main.crud.user import crud_user_executor_config
from kait_os_main.db_models.user_executor_config import UserExecutorConfig
from kait_os_main.schemas.provider_oauth_profile import normalize_oauth_profile_id
from kait_os_main.services.oauth.provider_oauth_profile_service import ProviderOAuthProfileService
from kait_os_main.services.oauth.runtime.manager import OAuthAccountRuntimeManager
from kait_os_main.services.system.user_env_service import UserEnvService

logger = logging.getLogger(__name__)

_GEMINI_CLI_CREDENTIALS_CACHE: tuple[str, str] | None = None
_GEMINI_CLI_SCANNED = False

_REFRESH_LOCKS: dict[str, threading.Lock] = {}
_REFRESH_LOCKS_GUARD = threading.Lock()


_OAUTH_RUNTIME_METADATA_PREFIX = "__KAIT_OAUTH_RUNTIME__"
_TERMINAL_REFRESH_ERRORS = {
    "invalid_grant",
    "invalid_token",
    "refresh_token_reused",
    "missing_refresh_token",
}
_TERMINAL_REFRESH_HTTP_STATUSES = {401, 403}


def _refresh_lock_key(user_id: UUID | str, provider: str, auth_mode: str | None, profile_id: str | None) -> str:
    return f"{user_id}:{provider}:{_normalize_auth_mode_id(auth_mode) or 'oauth'}:{_normalize_profile_id(profile_id) or 'default'}"


def _get_refresh_lock(key: str) -> threading.Lock:
    with _REFRESH_LOCKS_GUARD:
        return _REFRESH_LOCKS.setdefault(key, threading.Lock())


def _runtime_metadata_key(provider: str, auth_mode: str | None, profile_id: str | None) -> str:
    account_key = _refresh_lock_key("account", provider, auth_mode, profile_id).split(":", 1)[1]
    return f"{_OAUTH_RUNTIME_METADATA_PREFIX}:{account_key}"


def _load_secret_map_for_mutation(user_id: UUID | str, encrypted_secrets: str | None) -> dict[str, Any]:
    """Decrypt an existing secret map without treating corruption as an empty store."""
    if not encrypted_secrets:
        return {}
    try:
        secrets = SecretEncryption.decrypt_secrets(str(user_id), encrypted_secrets)
    except Exception as exc:
        logger.error("Stored provider credentials could not be decrypted (user=%s)", str(user_id)[:8])
        raise RuntimeError(
            "Stored provider credentials could not be decrypted; existing credentials were not modified"
        ) from exc
    if not isinstance(secrets, dict):
        logger.error("Stored provider credentials have an invalid payload type (user=%s)", str(user_id)[:8])
        raise RuntimeError(
            "Stored provider credentials have an invalid format; existing credentials were not modified"
        )
    return dict(secrets)


def _safe_oauth_error_code(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for field in ("error", "code", "error_code"):
        raw = payload.get(field)
        if isinstance(raw, str) and raw.strip():
            return raw.strip().lower()
    return None


def _as_env_keys(env_key_or_keys: str | list[str] | None) -> list[str]:
    if isinstance(env_key_or_keys, str):
        return [env_key_or_keys] if env_key_or_keys else []
    if isinstance(env_key_or_keys, list):
        return [key for key in env_key_or_keys if isinstance(key, str) and key]
    return []


def _find_in_path(executable: str) -> str | None:
    exts = [".cmd", ".bat", ".exe", ""] if os.name == "nt" else [""]
    path_value = os.environ.get("PATH") or ""
    for base_dir in path_value.split(os.pathsep):
        base_dir = base_dir.strip('"')
        if not base_dir:
            continue
        for ext in exts:
            candidate = os.path.join(base_dir, executable + ext)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _find_file(root: str, filename: str, depth: int) -> str | None:
    if depth <= 0:
        return None
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_file() and entry.name == filename:
                    return entry.path
                if entry.is_dir() and not entry.name.startswith("."):
                    found = _find_file(entry.path, filename, depth - 1)
                    if found:
                        return found
    except Exception:
        return None
    return None


def _extract_gemini_cli_credentials() -> tuple[str, str] | None:
    global _GEMINI_CLI_CREDENTIALS_CACHE, _GEMINI_CLI_SCANNED
    if _GEMINI_CLI_SCANNED:
        return _GEMINI_CLI_CREDENTIALS_CACHE

    _GEMINI_CLI_SCANNED = True

    gemini_path = _find_in_path("gemini")
    if not gemini_path:
        return None

    resolved_path = os.path.realpath(gemini_path)
    gemini_cli_dir = os.path.dirname(os.path.dirname(resolved_path))

    search_paths = [
        os.path.join(
            gemini_cli_dir,
            "node_modules",
            "@google",
            "gemini-cli-core",
            "dist",
            "src",
            "code_assist",
            "oauth2.js",
        ),
        os.path.join(
            gemini_cli_dir,
            "node_modules",
            "@google",
            "gemini-cli-core",
            "dist",
            "code_assist",
            "oauth2.js",
        ),
    ]

    content = None
    for candidate in search_paths:
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    content = f.read()
                break
            except Exception:
                content = None

    if content is None:
        found = _find_file(gemini_cli_dir, "oauth2.js", 10)
        if found and os.path.exists(found):
            try:
                with open(found, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                content = None

    if not content:
        return None

    id_match = re.search(r"(\d+-[a-z0-9]+\.apps\.googleusercontent\.com)", content)
    secret_match = re.search(r"(GOCSPX-[A-Za-z0-9_-]+)", content)
    if id_match and secret_match:
        _GEMINI_CLI_CREDENTIALS_CACHE = (id_match.group(1), secret_match.group(1))
        return _GEMINI_CLI_CREDENTIALS_CACHE
    return None


def _normalize_provider_prefix(provider: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", provider).strip("_")
    return cleaned.upper() if cleaned else "PROVIDER"


def _normalize_profile_id(profile_id: str | None) -> str | None:
    if not profile_id or profile_id == "default":
        return None
    normalized = normalize_oauth_profile_id(profile_id)
    return None if normalized == "default" else normalized


def _profile_suffix(profile_id: str | None) -> str:
    normalized = _normalize_profile_id(profile_id)
    return f"__{normalized}" if normalized else ""


def _legacy_profile_suffix(profile_id: str | None) -> str:
    """Reproduce the pre-profile-contract suffix for compatibility reads only."""
    if not profile_id or profile_id == "default":
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(profile_id)).strip("_")
    return f"__{cleaned[:64]}" if cleaned else ""


def _normalize_auth_mode_id(auth_mode: Any) -> str | None:
    if auth_mode is None:
        return None
    normalized = str(auth_mode).strip().lower()
    return normalized or None


def _oauth_method_ids_from_manifest(manifest: dict[str, Any] | None) -> list[str]:
    auth_methods = manifest.get("auth_methods") if isinstance(manifest, dict) else None
    if not isinstance(auth_methods, list):
        return []

    result: list[str] = []
    for method in auth_methods:
        if not isinstance(method, dict):
            continue
        kind = str(method.get("kind") or "").strip().lower()
        method_id = _normalize_auth_mode_id(method.get("id"))
        if method_id and kind in {"oauth", "device_code"}:
            result.append(method_id)
    return result


def _default_oauth_auth_mode_from_manifest(manifest: dict[str, Any] | None) -> str | None:
    method_ids = _oauth_method_ids_from_manifest(manifest)
    if not method_ids:
        return None

    auth_default = _normalize_auth_mode_id(manifest.get("auth_default") if isinstance(manifest, dict) else None)
    if auth_default in method_ids:
        return auth_default
    if len(method_ids) == 1:
        return method_ids[0]
    return None


def _extract_profile_id_from_key(base_key: str, key: str) -> str | None:
    if key == base_key:
        return "default"
    prefix = f"{base_key}__"
    if key.startswith(prefix):
        suffix = key[len(prefix):]
        return suffix or None
    return None


@dataclass
class OAuthTokenResult:
    access_token: str
    refresh_token: str | None = None
    expires_at: int | None = None
    token_type: str | None = None
    scope: str | None = None
    base_url: str | None = None
    resource_url: str | None = None
    project_id: str | None = None
    account_id: str | None = None


@dataclass(frozen=True)
class OAuthRefreshFailure:
    code: str
    terminal: bool
    retryable: bool
    relogin_required: bool
    http_status: int | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class OAuthRefreshOutcome:
    kind: str
    token: OAuthTokenResult | None = None
    failure: OAuthRefreshFailure | None = None


class ProviderOAuthService:
    """Provider OAuth 토큰 관리 서비스"""

    DEFAULT_REFRESH_BUFFER_SECONDS = 300
    _GEMINI_CLI_CLIENT_SOURCE = "gemini_cli"

    @classmethod
    def _extract_gemini_cli_credentials(cls) -> tuple[str, str] | None:
        return _extract_gemini_cli_credentials()

    @classmethod
    def _get_provider_manifest(cls, provider: str) -> dict[str, Any] | None:
        registry = ProviderRegistry.get_instance()
        return registry.get_metadata(provider)

    @staticmethod
    def _materialize_oauth_config(raw_config: dict[str, Any]) -> dict[str, Any]:
        """Copy manifest OAuth config and resolve optional base-url/path endpoints."""
        materialized_config = deepcopy(raw_config)
        base_url_env = str(materialized_config.get("base_url_env") or "").strip()
        default_base_url = str(materialized_config.get("default_base_url") or "").strip()
        configured_base_url = os.getenv(base_url_env) if base_url_env else None
        base_url = str(configured_base_url or default_base_url).strip().rstrip("/")

        if not base_url:
            return materialized_config

        endpoint_overrides: dict[str, str] = {}
        for url_field, path_field in (
            ("device_code_url", "device_code_path"),
            ("token_url", "token_path"),
        ):
            endpoint_path = str(materialized_config.get(path_field) or "").strip()
            if endpoint_path:
                endpoint_overrides[url_field] = f"{base_url}/{endpoint_path.lstrip('/')}"
        return materialized_config | endpoint_overrides

    @classmethod
    def get_oauth_config(cls, provider: str, auth_mode: str | None = None) -> dict[str, Any] | None:
        manifest = cls._get_provider_manifest(provider)
        if not manifest:
            return None

        normalized_auth_mode = _normalize_auth_mode_id(auth_mode)
        raw_by_mode = manifest.get("oauth_config_by_auth_mode")
        selected_config: dict[str, Any] | None = None
        if isinstance(raw_by_mode, dict):
            if normalized_auth_mode:
                selected = raw_by_mode.get(normalized_auth_mode)
                if isinstance(selected, dict):
                    selected_config = selected

            if selected_config is None:
                fallback = manifest.get("oauth_config")
                if isinstance(fallback, dict):
                    selected_config = fallback

            if selected_config is None:
                configs = [value for value in raw_by_mode.values() if isinstance(value, dict)]
                if len(configs) == 1:
                    selected_config = configs[0]
        else:
            config = manifest.get("oauth_config")
            if isinstance(config, dict):
                selected_config = config

        if selected_config is None:
            return None
        return cls._materialize_oauth_config(selected_config)

    @classmethod
    def resolve_oauth_auth_mode(cls, provider: str, auth_mode: str | None = None) -> str | None:
        normalized_auth_mode = _normalize_auth_mode_id(auth_mode)
        if normalized_auth_mode:
            return normalized_auth_mode
        return _default_oauth_auth_mode_from_manifest(cls._get_provider_manifest(provider) or {})

    @classmethod
    def _resolve_oauth_storage_provider(cls, provider: str, auth_mode: str | None = None) -> str:
        normalized_auth_mode = _normalize_auth_mode_id(auth_mode)
        manifest = cls._get_provider_manifest(provider) or {}
        if not normalized_auth_mode:
            normalized_auth_mode = _default_oauth_auth_mode_from_manifest(manifest)

        raw_storage_map = manifest.get("oauth_storage_provider_by_auth_mode")
        if normalized_auth_mode and isinstance(raw_storage_map, dict):
            storage_provider = raw_storage_map.get(normalized_auth_mode)
            if isinstance(storage_provider, str) and storage_provider.strip():
                return storage_provider.strip()

        if normalized_auth_mode in {None, "oauth", "device_code"}:
            return provider
        return f"{provider}__{normalized_auth_mode}"

    @classmethod
    def _build_env_keys_for_storage_provider(
        cls,
        storage_provider: str,
        profile_id: str | None,
        *,
        legacy_profile_suffix: bool = False,
    ) -> dict[str, str]:
        prefix = _normalize_provider_prefix(storage_provider)
        suffix = _legacy_profile_suffix(profile_id) if legacy_profile_suffix else _profile_suffix(profile_id)
        return {
            "access_token": f"{prefix}_OAUTH_ACCESS_TOKEN{suffix}",
            "refresh_token": f"{prefix}_OAUTH_REFRESH_TOKEN{suffix}",
            "expires_at": f"{prefix}_OAUTH_EXPIRES_AT{suffix}",
            "token_type": f"{prefix}_OAUTH_TOKEN_TYPE{suffix}",
            "scope": f"{prefix}_OAUTH_SCOPE{suffix}",
            "base_url": f"{prefix}_OAUTH_BASE_URL{suffix}",
            "resource_url": f"{prefix}_OAUTH_RESOURCE_URL{suffix}",
            "account_id": f"{prefix}_OAUTH_ACCOUNT_ID{suffix}",
            "project_id": f"{prefix}_OAUTH_PROJECT_ID{suffix}",
        }

    @classmethod
    def _get_env_keys(cls, provider: str, auth_mode: str | None = None) -> dict[str, str]:
        storage_provider = cls._resolve_oauth_storage_provider(provider, auth_mode)
        return cls._build_env_keys_for_storage_provider(storage_provider, None)

    @classmethod
    def _get_env_keys_for_profile(
        cls, provider: str, profile_id: str | None, auth_mode: str | None = None
    ) -> dict[str, str]:
        storage_provider = cls._resolve_oauth_storage_provider(provider, auth_mode)
        return cls._build_env_keys_for_storage_provider(storage_provider, profile_id)

    @classmethod
    def resolve_access_token_env_keys(
        cls,
        provider: str,
        auth_mode: str | None = None,
    ) -> list[str]:
        """Public read path for canonical OAuth access-token env keys.

        Callers outside this service must not re-derive the key naming rule:
        the storage-provider mapping and profile suffixes live here, so a
        second copy would silently drift from the keys we actually write.
        """
        candidates = cls._get_env_key_candidates_for_profile(provider, None, auth_mode)
        keys: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate.get("access_token") or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            keys.append(key)
        return keys

    @classmethod
    def _get_legacy_provider_env_keys_for_profile(cls, provider: str, profile_id: str | None) -> dict[str, str]:
        return cls._build_env_keys_for_storage_provider(provider, profile_id)

    @classmethod
    def _get_env_key_candidates_for_profile(
        cls,
        provider: str,
        profile_id: str | None,
        auth_mode: str | None = None,
    ) -> list[dict[str, str]]:
        """Return canonical-write keys followed by exact historical read locations."""
        storage_provider = cls._resolve_oauth_storage_provider(provider, auth_mode)
        candidates = [
            cls._build_env_keys_for_storage_provider(storage_provider, profile_id),
            cls._build_env_keys_for_storage_provider(
                storage_provider,
                profile_id,
                legacy_profile_suffix=True,
            ),
            cls._build_env_keys_for_storage_provider(provider, profile_id),
            cls._build_env_keys_for_storage_provider(
                provider,
                profile_id,
                legacy_profile_suffix=True,
            ),
        ]
        unique_candidates: list[dict[str, str]] = []
        seen_access_keys: set[str] = set()
        for candidate in candidates:
            access_key = candidate["access_token"]
            if access_key in seen_access_keys:
                continue
            seen_access_keys.add(access_key)
            unique_candidates.append(candidate)
        return unique_candidates

    @classmethod
    def _parse_int(cls, value: Any) -> int | None:
        if value is None:
            return None
        try:
            if isinstance(value, str):
                value = value.strip()
            parsed = int(float(value))
            return parsed
        except (TypeError, ValueError):
            return None

    @classmethod
    def _normalize_expires_at(
        cls, *, now_ms: int, expires_in: Any | None, expires_at: Any | None, config: dict[str, Any]
    ) -> int | None:
        if expires_at is not None:
            parsed = cls._parse_int(expires_at)
            if parsed is None:
                return None
            # Heuristic: seconds vs ms
            if parsed < 10_000_000_000:
                parsed *= 1000
            return parsed

        if expires_in is None:
            return None

        parsed = cls._parse_int(expires_in)
        if parsed is None:
            return None

        is_absolute = bool(config.get("expires_in_is_absolute"))
        unit = str(config.get("expires_in_unit") or "seconds").lower()

        if is_absolute:
            if parsed < 10_000_000_000 and unit == "seconds":
                return parsed * 1000
            return parsed

        if unit == "ms":
            return now_ms + parsed
        return now_ms + parsed * 1000

    @classmethod
    def _extract_path_value(cls, payload: dict[str, Any], field_path: str | None) -> Any | None:
        if not isinstance(payload, dict):
            return None
        if not isinstance(field_path, str):
            return None

        normalized = field_path.strip()
        if not normalized:
            return None

        if "." not in normalized:
            return payload.get(normalized)

        current: Any = payload
        for segment in normalized.split("."):
            if not isinstance(current, dict):
                return None
            current = current.get(segment)
            if current is None:
                return None
        return current

    @classmethod
    def _extract_field(cls, payload: dict[str, Any], field: str | list[str] | None) -> Any | None:
        if not field:
            return None
        if isinstance(field, list):
            for key in field:
                value = cls._extract_path_value(payload, key)
                if value is not None:
                    return value
            return None
        return cls._extract_path_value(payload, field)

    @classmethod
    def build_token_request_kwargs(
        cls,
        payload: dict[str, Any],
        *,
        encoding: str | None = None,
    ) -> dict[str, Any]:
        normalized = str(encoding or "form").strip().lower()
        headers = {"Accept": "application/json"}

        if normalized == "json":
            headers["Content-Type"] = "application/json"
            return {"json": payload, "headers": headers}

        return {"data": payload, "headers": headers}

    @classmethod
    def _decode_jwt_payload_unverified(cls, token: Any) -> dict[str, Any]:
        if not isinstance(token, str):
            return {}

        token = token.strip()
        if not token:
            return {}

        parts = token.split(".")
        if len(parts) != 3:
            return {}

        payload_b64 = parts[1].strip()
        if not payload_b64:
            return {}

        padding = "=" * (-len(payload_b64) % 4)
        try:
            raw_payload = base64.urlsafe_b64decode((payload_b64 + padding).encode("utf-8"))
            decoded = json.loads(raw_payload.decode("utf-8"))
        except Exception:
            return {}

        return decoded if isinstance(decoded, dict) else {}

    @classmethod
    def _extract_account_id_from_id_token(cls, id_token: Any) -> str | None:
        claims = cls._decode_jwt_payload_unverified(id_token)
        if not claims:
            return None

        direct_value = cls._extract_field(claims, ["chatgpt_account_id", "account_id"])
        if isinstance(direct_value, str) and direct_value.strip():
            return direct_value.strip()

        openai_auth_claim = claims.get("https://api.openai.com/auth")
        if isinstance(openai_auth_claim, dict):
            nested_value = cls._extract_field(openai_auth_claim, ["chatgpt_account_id", "account_id"])
            if isinstance(nested_value, str) and nested_value.strip():
                return nested_value.strip()

        return None

    @classmethod
    def _parse_token_response(cls, payload: dict[str, Any], config: dict[str, Any]) -> OAuthTokenResult:
        fields = config.get("token_fields", {}) if isinstance(config.get("token_fields"), dict) else {}
        access_field = fields.get("access_token", "access_token")
        refresh_field = fields.get("refresh_token", "refresh_token")
        expires_in_field = fields.get("expires_in", "expires_in")
        expires_at_field = fields.get("expires_at")
        id_token_field = fields.get("id_token", "id_token")
        token_type_field = fields.get("token_type", "token_type")
        scope_field = fields.get("scope", "scope")
        resource_field = fields.get("resource_url") or fields.get("resource_url_field")
        base_url_field = fields.get("base_url")
        project_id_field = fields.get("project_id", "project_id")
        account_id_field = fields.get("account_id", "account_id")

        now_ms = int(time.time() * 1000)
        access_token = cls._extract_field(payload, access_field)
        refresh_token = cls._extract_field(payload, refresh_field)
        expires_in = cls._extract_field(payload, expires_in_field)
        expires_at = cls._extract_field(payload, expires_at_field)
        id_token = cls._extract_field(payload, id_token_field)
        token_type = cls._extract_field(payload, token_type_field)
        scope = cls._extract_field(payload, scope_field)
        resource_url = cls._extract_field(payload, resource_field)
        base_url = cls._extract_field(payload, base_url_field)
        project_id = cls._extract_field(payload, project_id_field)
        account_id = cls._extract_field(payload, account_id_field)
        if not account_id:
            account_id = cls._extract_account_id_from_id_token(id_token)

        normalized_expires_at = cls._normalize_expires_at(
            now_ms=now_ms,
            expires_in=expires_in,
            expires_at=expires_at,
            config=config,
        )

        return OAuthTokenResult(
            access_token=str(access_token) if access_token else "",
            refresh_token=str(refresh_token) if refresh_token else None,
            expires_at=normalized_expires_at,
            token_type=str(token_type) if token_type else None,
            scope=str(scope) if scope else None,
            base_url=str(base_url) if base_url else None,
            resource_url=str(resource_url) if resource_url else None,
            project_id=str(project_id) if project_id else None,
            account_id=str(account_id) if account_id else None,
        )

    @classmethod
    async def store_tokens_async(
        cls,
        db,
        user_id: UUID,
        provider: str,
        token: OAuthTokenResult,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> None:
        keys = cls._get_env_keys_for_profile(provider, profile_id, auth_mode)
        await UserEnvService.set_env(
            db, user_id, keys["access_token"], token.access_token, is_secret=True, category="llm_providers"
        )
        if token.refresh_token:
            await UserEnvService.set_env(
                db, user_id, keys["refresh_token"], token.refresh_token, is_secret=True, category="llm_providers"
            )
        if token.expires_at:
            await UserEnvService.set_env(
                db, user_id, keys["expires_at"], str(token.expires_at), is_secret=False, category="llm_providers"
            )
        if token.token_type:
            await UserEnvService.set_env(
                db, user_id, keys["token_type"], token.token_type, is_secret=False, category="llm_providers"
            )
        if token.scope:
            await UserEnvService.set_env(
                db, user_id, keys["scope"], token.scope, is_secret=False, category="llm_providers"
            )
        if token.base_url:
            await UserEnvService.set_env(
                db, user_id, keys["base_url"], token.base_url, is_secret=False, category="llm_providers"
            )
        if token.resource_url:
            await UserEnvService.set_env(
                db, user_id, keys["resource_url"], token.resource_url, is_secret=False, category="llm_providers"
            )
        if token.project_id:
            await UserEnvService.set_env(
                db, user_id, keys["project_id"], token.project_id, is_secret=False, category="llm_providers"
            )
        if token.account_id:
            await UserEnvService.set_env(
                db, user_id, keys["account_id"], token.account_id, is_secret=False, category="llm_providers"
            )
        await ProviderOAuthProfileService.clear_lifecycle_state(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id=profile_id,
            clear_affinity=False,
            clear_cursors=False,
        )
        await cls.clear_oauth_quarantine_async(
            db,
            user_id,
            provider,
            profile_id=profile_id,
            auth_mode=auth_mode,
        )
        await ProviderOAuthProfileService.record_connected_profile(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
            provider_account_id=token.account_id,
        )
        await db.commit()

    @classmethod
    async def list_profiles_async(
        cls, db, user_id: UUID, provider: str, auth_mode: str | None = None
    ) -> list[dict[str, Any]]:
        config = await crud_user_executor_config.get_user_config(db, user_id)
        if not config:
            return []

        secrets: dict[str, Any] = {}
        if config.encrypted_secrets:
            try:
                secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
            except Exception as e:
                logger.warning("Failed to decrypt secrets for user %s: %s", user_id, e)
                secrets = {}

        env_vars = config.env_variables or {}
        base_access_key = cls._get_env_keys(provider, auth_mode)["access_token"]

        profile_ids: set[str] = set()
        for key in secrets.keys():
            profile_id = _extract_profile_id_from_key(base_access_key, key)
            if profile_id:
                profile_ids.add(profile_id)

        if not profile_ids:
            return []

        now_ms = int(time.time() * 1000)
        profiles: list[dict[str, Any]] = []
        for profile_id in sorted(profile_ids, key=lambda pid: (pid != "default", pid)):
            keys = cls._get_env_keys_for_profile(
                provider,
                None if profile_id == "default" else profile_id,
                auth_mode,
            )
            def _get_value(key: str) -> Any | None:
                if key in env_vars:
                    return env_vars.get(key)
                return secrets.get(key)

            expires_at_raw = _get_value(keys["expires_at"])
            account_id = _get_value(keys["account_id"])
            project_id = _get_value(keys["project_id"])
            expires_at = cls._parse_int(expires_at_raw)
            expired = bool(expires_at and now_ms >= expires_at)
            runtime_state = cls._get_oauth_runtime_state_from_snapshot(
                env_vars,
                provider,
                auth_mode,
                None if profile_id == "default" else profile_id,
            )
            label = (
                account_id
                or (f"project:{project_id}" if project_id else ("default" if profile_id == "default" else f"profile:{profile_id}"))
            )

            profiles.append(
                {
                    "id": profile_id,
                    "label": label,
                    "account_id": account_id,
                    "project_id": project_id,
                    "expires_at": expires_at,
                    "expired": expired,
                    "status": runtime_state.get("status") or ("expired" if expired else "healthy"),
                    "reauth_required": runtime_state.get("reauth_required") is True,
                    "error_code": runtime_state.get("error_code"),
                }
            )

        return await ProviderOAuthProfileService.overlay_profiles(
            db,
            user_id,
            provider,
            auth_mode,
            profiles,
        )

    @classmethod
    async def get_env_async(cls, db, user_id: UUID, key: str) -> str | None:
        return await UserEnvService.get_env(db, user_id, key)

    @classmethod
    async def get_oauth_runtime_state_async(
        cls,
        db,
        user_id: UUID,
        provider: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        raw = await UserEnvService.get_env(
            db,
            user_id,
            _runtime_metadata_key(provider, auth_mode, profile_id),
        )
        return dict(raw) if isinstance(raw, dict) else {}

    # -------------------------- Sync helpers (LLMFactory) --------------------------
    @classmethod
    def _get_env_snapshot_sync(cls, user_id: UUID | str) -> dict[str, Any]:
        """Load one UserExecutorConfig snapshot for sync OAuth reads.

        This is not a cross-request cache. It only prevents repeated DB row reads
        and repeated secret decryption inside a single token lookup.
        """
        engine = APIKeyManager._get_sync_engine()
        if isinstance(user_id, str):
            try:
                user_uuid = UUID(user_id)
            except ValueError:
                user_uuid = user_id
        else:
            user_uuid = user_id

        with Session(engine) as session:
            stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
            config = session.execute(stmt).scalar_one_or_none()
            if not config:
                return {}

            values: dict[str, Any] = {}
            if config.env_variables:
                values.update(config.env_variables)

            if config.encrypted_secrets:
                try:
                    secrets = SecretEncryption.decrypt_secrets(str(user_uuid), config.encrypted_secrets)
                    if isinstance(secrets, dict):
                        # Secret values override public env values for the same key.
                        values.update(secrets)
                except Exception as e:
                    logger.warning("Failed to decrypt secrets for user %s: %s", user_uuid, e)

            return values

    @classmethod
    def ensure_durable_profiles_sync(
        cls,
        user_id: UUID | str,
        provider: str,
        *,
        auth_mode: str | None = None,
    ) -> None:
        """Backfill durable non-secret profile rows from encrypted token suffixes."""
        try:
            user_uuid = UUID(str(user_id))
        except (TypeError, ValueError):
            return
        snapshot = cls._get_env_snapshot_sync(user_uuid)
        base_access_key = cls._get_env_keys(provider, auth_mode)["access_token"]
        profile_ids = {
            profile_id
            for key in snapshot
            if (profile_id := _extract_profile_id_from_key(base_access_key, str(key)))
        }
        if not profile_ids:
            return
        profiles: list[dict[str, Any]] = []
        for profile_id in sorted(profile_ids, key=lambda value: (value != "default", value)):
            keys = cls._get_env_keys_for_profile(
                provider,
                None if profile_id == "default" else profile_id,
                auth_mode,
            )
            profiles.append(
                {
                    "id": profile_id,
                    "account_id": snapshot.get(keys["account_id"]),
                }
            )
        ProviderOAuthProfileService.sync_discovered_profiles_sync(
            APIKeyManager._get_sync_engine(),
            user_uuid,
            provider,
            auth_mode,
            profiles,
        )

    @classmethod
    def _get_env_sync(cls, user_id: UUID | str, key: str) -> str | None:
        return cls._get_env_snapshot_sync(user_id).get(key)

    @classmethod
    def _get_oauth_runtime_state_from_snapshot(
        cls,
        snapshot: dict[str, Any],
        provider: str,
        auth_mode: str | None,
        profile_id: str | None,
    ) -> dict[str, Any]:
        raw = snapshot.get(_runtime_metadata_key(provider, auth_mode, profile_id))
        return dict(raw) if isinstance(raw, dict) else {}

    @classmethod
    def get_oauth_runtime_state_sync(
        cls,
        user_id: UUID | str,
        provider: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> dict[str, Any]:
        raw = cls._get_env_sync(user_id, _runtime_metadata_key(provider, auth_mode, profile_id))
        return dict(raw) if isinstance(raw, dict) else {}

    @classmethod
    def _write_oauth_runtime_state_sync(
        cls,
        user_id: UUID | str,
        provider: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
        state: dict[str, Any] | None,
    ) -> None:
        engine = APIKeyManager._get_sync_engine()
        try:
            user_uuid: UUID | str = UUID(user_id) if isinstance(user_id, str) else user_id
        except ValueError:
            user_uuid = user_id

        with Session(engine) as session:
            stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
            config = session.execute(stmt).scalar_one_or_none()
            if not config:
                config = UserExecutorConfig(user_id=user_uuid)
                session.add(config)
            env_vars = dict(config.env_variables or {})
            key = _runtime_metadata_key(provider, auth_mode, profile_id)
            if state:
                env_vars[key] = dict(state)
            else:
                env_vars.pop(key, None)
            config.env_variables = env_vars
            if isinstance(user_uuid, UUID):
                if state and state.get("reauth_required") is True:
                    OAuthAccountRuntimeManager.project_reauth_required_sync(
                        session,
                        user_uuid,
                        provider,
                        auth_mode,
                        profile_id,
                        error_code=str(state.get("error_code") or "oauth_refresh_terminal"),
                    )
                else:
                    OAuthAccountRuntimeManager.clear_reauth_required_sync(
                        session,
                        user_uuid,
                        provider,
                        auth_mode,
                        profile_id,
                    )
            session.commit()

    @classmethod
    def _mark_reauth_required_sync(
        cls,
        user_id: UUID | str,
        provider: str,
        *,
        profile_id: str | None,
        auth_mode: str | None,
        failure: OAuthRefreshFailure,
    ) -> None:
        cls._write_oauth_runtime_state_sync(
            user_id,
            provider,
            profile_id=profile_id,
            auth_mode=auth_mode,
            state={
                "status": "reauth_required",
                "reauth_required": True,
                "error_code": failure.code,
                "http_status": failure.http_status,
                "retryable": False,
                "relogin_required": True,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )

    @classmethod
    def clear_oauth_quarantine_sync(
        cls,
        user_id: UUID | str,
        provider: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> None:
        cls._write_oauth_runtime_state_sync(
            user_id,
            provider,
            profile_id=profile_id,
            auth_mode=auth_mode,
            state=None,
        )

    @classmethod
    async def clear_oauth_quarantine_async(
        cls,
        db,
        user_id: UUID,
        provider: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> None:
        config = await crud_user_executor_config.get_or_create_user_config(db, user_id)
        env_vars = dict(config.env_variables or {})
        env_vars.pop(_runtime_metadata_key(provider, auth_mode, profile_id), None)
        config.env_variables = env_vars
        await OAuthAccountRuntimeManager.clear_reauth_required(
            db,
            user_id,
            provider,
            auth_mode,
            profile_id,
        )
        await db.commit()
        await db.refresh(config)

    @classmethod
    def classify_refresh_failure(
        cls,
        *,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
        exception: BaseException | None = None,
    ) -> OAuthRefreshFailure:
        code = _safe_oauth_error_code(payload)
        if status_code in _TERMINAL_REFRESH_HTTP_STATUSES:
            return OAuthRefreshFailure(
                code=code or f"http_{status_code}",
                terminal=True,
                retryable=False,
                relogin_required=True,
                http_status=status_code,
            )
        if code in _TERMINAL_REFRESH_ERRORS:
            return OAuthRefreshFailure(
                code=code,
                terminal=True,
                retryable=False,
                relogin_required=True,
                http_status=status_code,
            )
        retry_after_seconds = None
        if isinstance(payload, dict):
            retry_after_seconds = cls._parse_int(payload.get("retry_after") or payload.get("retry_after_seconds"))
        if status_code == 429:
            return OAuthRefreshFailure(
                code=code or "rate_limited",
                terminal=False,
                retryable=True,
                relogin_required=False,
                http_status=status_code,
                retry_after_seconds=retry_after_seconds,
            )
        return OAuthRefreshFailure(
            code=code or ("network_error" if exception is not None else f"http_{status_code or 0}"),
            terminal=False,
            retryable=True,
            relogin_required=False,
            http_status=status_code,
            retry_after_seconds=retry_after_seconds,
        )

    @classmethod
    @contextmanager
    def _distributed_refresh_lock_sync(cls, engine: Any, lock_key: str) -> Iterator[None]:
        dialect = str(getattr(getattr(engine, "dialect", None), "name", "") or "").lower()
        if dialect not in {"postgresql", "postgres", "mysql", "mariadb"}:
            yield
            return

        connection = engine.connect()
        acquired = False
        advisory_key = int.from_bytes(
            hashlib.blake2b(lock_key.encode("utf-8"), digest_size=8).digest(),
            byteorder="big",
            signed=True,
        )
        mysql_key = "oauth:" + hashlib.blake2b(
            lock_key.encode("utf-8"), digest_size=16
        ).hexdigest()
        try:
            if dialect in {"postgresql", "postgres"}:
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    acquired = bool(
                        connection.execute(
                            text("SELECT pg_try_advisory_lock(:lock_key)"),
                            {"lock_key": advisory_key},
                        ).scalar()
                    )
                    if acquired:
                        break
                    time.sleep(0.05)
            else:
                acquired = connection.execute(
                    text("SELECT GET_LOCK(:lock_key, :timeout_seconds)"),
                    {"lock_key": mysql_key[:64], "timeout_seconds": 15},
                ).scalar() in {1, True}
            if not acquired:
                raise TimeoutError("OAuth refresh distributed lock timeout after 15 seconds")
            yield
        finally:
            if acquired:
                try:
                    if dialect in {"postgresql", "postgres"}:
                        connection.execute(text("SELECT pg_advisory_unlock(:lock_key)"), {"lock_key": advisory_key})
                    else:
                        connection.execute(text("SELECT RELEASE_LOCK(:lock_key)"), {"lock_key": mysql_key[:64]})
                except Exception as exc:
                    logger.warning("[OAuth] Failed to release distributed refresh lock: %s", exc)
            connection.close()


    @classmethod
    def _set_env_sync(
        cls,
        user_id: UUID | str,
        key: str,
        value: str,
        *,
        is_secret: bool = True,
        category: str = "llm_providers",
    ) -> None:
        engine = APIKeyManager._get_sync_engine()
        if isinstance(user_id, str):
            try:
                user_uuid = UUID(user_id)
            except ValueError:
                user_uuid = user_id
        else:
            user_uuid = user_id

        with Session(engine) as session:
            stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
            config = session.execute(stmt).scalar_one_or_none()
            if not config:
                config = UserExecutorConfig(user_id=user_uuid)
                session.add(config)

            if is_secret:
                secrets = _load_secret_map_for_mutation(user_uuid, config.encrypted_secrets)
                secrets[key] = value
                config.encrypted_secrets = SecretEncryption.encrypt_secrets(str(user_uuid), secrets)
                # 동일 키가 공개 env에 있으면 제거
                env_vars = config.env_variables or {}
                if key in env_vars:
                    config.env_variables = {k: v for k, v in env_vars.items() if k != key}
            else:
                env_vars = config.env_variables or {}
                config.env_variables = {**env_vars, key: value}
                # 동일 키가 secrets에 있으면 제거
                if config.encrypted_secrets:
                    secrets = _load_secret_map_for_mutation(user_uuid, config.encrypted_secrets)
                    if key in secrets:
                        del secrets[key]
                        config.encrypted_secrets = (
                            SecretEncryption.encrypt_secrets(str(user_uuid), secrets) if secrets else None
                        )

            metadata = config.env_metadata or {}
            config.env_metadata = {
                **metadata,
                key: {
                    "category": category,
                    "label": key.replace("_", " ").title(),
                    "masked": is_secret,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
            }

            session.commit()

    @classmethod
    def resolve_client_credentials_sync(
        cls, provider: str, user_id: UUID | str, config: dict[str, Any]
    ) -> tuple[str | None, str | None]:
        manifest_client_id = config.get("client_id")
        manifest_client_secret = config.get("client_secret")
        client_id: str | None = None
        client_secret: str | None = None
        client_id_env = config.get("client_id_env")
        client_secret_env = config.get("client_secret_env")
        client_id_source = config.get("client_id_source") or config.get("client_credentials_source")
        client_secret_source = config.get("client_secret_source") or config.get("client_credentials_source")

        # 우선순위 1: user env / system env
        for key in _as_env_keys(client_id_env):
            value = cls._get_env_sync(user_id, key) or os.getenv(key)
            if value:
                client_id = value
                break
        for key in _as_env_keys(client_secret_env):
            value = cls._get_env_sync(user_id, key) or os.getenv(key)
            if value:
                client_secret = value
                break

        # 우선순위 2: Gemini CLI 설치본에서 추출
        if (not client_id or not client_secret) and (
            client_id_source == "gemini_cli" or client_secret_source == "gemini_cli"
        ):
            extracted = _extract_gemini_cli_credentials()
            if extracted:
                if not client_id:
                    client_id = extracted[0]
                if not client_secret:
                    client_secret = extracted[1]

        # 우선순위 3: manifest 정적값 (최후 폴백)
        if not client_id:
            client_id = manifest_client_id
        if not client_secret:
            client_secret = manifest_client_secret

        return client_id, client_secret

    @classmethod
    def get_access_token_sync(
        cls,
        provider: str,
        user_id: UUID | str,
        *,
        force_refresh: bool = False,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> OAuthTokenResult | None:
        config = cls.get_oauth_config(provider, auth_mode=auth_mode)
        if not config:
            return None

        key_candidates = cls._get_env_key_candidates_for_profile(provider, profile_id, auth_mode)
        keys = key_candidates[0]
        env_snapshot = cls._get_env_snapshot_sync(user_id)
        runtime_state = cls._get_oauth_runtime_state_from_snapshot(
            env_snapshot,
            provider,
            auth_mode,
            profile_id,
        )
        if runtime_state.get("reauth_required") is True:
            logger.warning(
                "[OAuth] Token lookup blocked by durable reauth marker provider=%s profile_id=%s code=%s",
                provider,
                profile_id or "default",
                runtime_state.get("error_code"),
            )
            return None
        access_token = None
        for candidate_keys in key_candidates:
            candidate_access_token = env_snapshot.get(candidate_keys["access_token"])
            if candidate_access_token:
                keys = candidate_keys
                access_token = candidate_access_token
                break

        if not access_token:
            return None

        refresh_token = env_snapshot.get(keys["refresh_token"])
        expires_at_raw = env_snapshot.get(keys["expires_at"])
        base_url = env_snapshot.get(keys["base_url"])
        resource_url = env_snapshot.get(keys["resource_url"])
        project_id = env_snapshot.get(keys["project_id"])
        account_id = env_snapshot.get(keys["account_id"])
        token_type = env_snapshot.get(keys["token_type"])
        scope = env_snapshot.get(keys["scope"])

        expires_at = cls._parse_int(expires_at_raw)
        now_ms = int(time.time() * 1000)
        buffer_seconds = int(config.get("refresh_buffer_seconds") or cls.DEFAULT_REFRESH_BUFFER_SECONDS)

        needs_refresh = False
        if expires_at and (now_ms + buffer_seconds * 1000 >= expires_at):
            needs_refresh = True

        if force_refresh:
            needs_refresh = True

        if needs_refresh and config.get("token_url"):
            if not refresh_token:
                failure = cls.classify_refresh_failure(payload={"error": "missing_refresh_token"})
                cls._mark_reauth_required_sync(
                    user_id,
                    provider,
                    profile_id=profile_id,
                    auth_mode=auth_mode,
                    failure=failure,
                )
                return None
            refreshed = cls.refresh_access_token_sync(
                provider,
                user_id,
                refresh_token,
                profile_id=profile_id,
                auth_mode=auth_mode,
                _source_access_key=keys["access_token"],
            )
            if refreshed:
                return refreshed

        return OAuthTokenResult(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            token_type=token_type,
            scope=scope,
            base_url=base_url,
            resource_url=resource_url,
            project_id=project_id,
            account_id=account_id,
        )

    @classmethod
    def get_access_token_refresh_outcome_sync(
        cls,
        provider: str,
        user_id: UUID | str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> OAuthRefreshOutcome:
        """Return a typed forced-refresh result without changing the public token API."""
        if user_id is None or not str(user_id).strip():
            return OAuthRefreshOutcome(
                kind="misconfiguration",
                failure=OAuthRefreshFailure(
                    code="oauth_user_missing",
                    terminal=False,
                    retryable=False,
                    relogin_required=False,
                ),
            )
        config = cls.get_oauth_config(provider, auth_mode=auth_mode)
        if not isinstance(config, dict) or not str(config.get("token_url") or "").strip():
            return OAuthRefreshOutcome(
                kind="misconfiguration",
                failure=OAuthRefreshFailure(
                    code="oauth_token_url_missing",
                    terminal=False,
                    retryable=False,
                    relogin_required=False,
                ),
            )

        env_snapshot = cls._get_env_snapshot_sync(user_id)
        runtime_state = cls._get_oauth_runtime_state_from_snapshot(
            env_snapshot,
            provider,
            auth_mode,
            profile_id,
        )
        if runtime_state.get("reauth_required") is True:
            return OAuthRefreshOutcome(
                kind="terminal_failure",
                failure=OAuthRefreshFailure(
                    code=str(runtime_state.get("error_code") or "oauth_refresh_terminal"),
                    terminal=True,
                    retryable=False,
                    relogin_required=True,
                    http_status=cls._parse_int(runtime_state.get("http_status")),
                ),
            )

        key_candidates = cls._get_env_key_candidates_for_profile(provider, profile_id, auth_mode)
        selected_keys = next(
            (
                keys
                for keys in key_candidates
                if env_snapshot.get(keys["access_token"])
            ),
            None,
        )
        if selected_keys is None:
            return OAuthRefreshOutcome(kind="no_token")

        refresh_token = env_snapshot.get(selected_keys["refresh_token"])
        if not refresh_token:
            failure = cls.classify_refresh_failure(payload={"error": "missing_refresh_token"})
            cls._mark_reauth_required_sync(
                user_id,
                provider,
                profile_id=profile_id,
                auth_mode=auth_mode,
                failure=failure,
            )
            return OAuthRefreshOutcome(kind="terminal_failure", failure=failure)

        post_exchange = config.get("post_exchange") or {}
        if post_exchange.get("type") != "github_copilot":
            client_id, _client_secret = cls.resolve_client_credentials_sync(
                provider,
                user_id,
                config,
            )
            if not client_id:
                return OAuthRefreshOutcome(
                    kind="misconfiguration",
                    failure=OAuthRefreshFailure(
                        code="oauth_client_id_missing",
                        terminal=False,
                        retryable=False,
                        relogin_required=False,
                    ),
                )

        token = cls.refresh_access_token_sync(
            provider,
            user_id,
            refresh_token,
            profile_id=profile_id,
            auth_mode=auth_mode,
            _source_access_key=selected_keys["access_token"],
        )
        if token is not None and token.access_token:
            return OAuthRefreshOutcome(kind="success", token=token)

        runtime_state = cls.get_oauth_runtime_state_sync(
            user_id,
            provider,
            profile_id=profile_id,
            auth_mode=auth_mode,
        )
        if runtime_state.get("reauth_required") is True:
            return OAuthRefreshOutcome(
                kind="terminal_failure",
                failure=OAuthRefreshFailure(
                    code=str(runtime_state.get("error_code") or "oauth_refresh_terminal"),
                    terminal=True,
                    retryable=False,
                    relogin_required=True,
                    http_status=cls._parse_int(runtime_state.get("http_status")),
                ),
            )
        return OAuthRefreshOutcome(
            kind="transient_failure",
            failure=OAuthRefreshFailure(
                code="oauth_refresh_transient",
                terminal=False,
                retryable=True,
                relogin_required=False,
            ),
        )

    @classmethod
    def refresh_access_token_sync(
        cls,
        provider: str,
        user_id: UUID | str,
        refresh_token: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
        _source_access_key: str | None = None,
    ) -> OAuthTokenResult | None:
        lock_key = _refresh_lock_key(user_id, provider, auth_mode, profile_id)
        lock = _get_refresh_lock(lock_key)
        with lock:
            engine = APIKeyManager._get_sync_engine()
            with cls._distributed_refresh_lock_sync(engine, f"oauth-refresh:{lock_key}"):
                return cls._refresh_access_token_locked_sync(
                    provider,
                    user_id,
                    refresh_token,
                    profile_id=profile_id,
                    auth_mode=auth_mode,
                    _source_access_key=_source_access_key,
                )

    @classmethod
    def _refresh_access_token_locked_sync(
        cls,
        provider: str,
        user_id: UUID | str,
        refresh_token: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
        _source_access_key: str | None = None,
    ) -> OAuthTokenResult | None:
        config = cls.get_oauth_config(provider, auth_mode=auth_mode)
        if not config:
            return None

        runtime_state = cls.get_oauth_runtime_state_sync(
            user_id,
            provider,
            profile_id=profile_id,
            auth_mode=auth_mode,
        )
        if runtime_state.get("reauth_required") is True:
            return None

        post_exchange = config.get("post_exchange") or {}
        if post_exchange.get("type") == "github_copilot":
            return cls._refresh_github_copilot_sync(
                provider,
                user_id,
                refresh_token,
                profile_id=profile_id,
                auth_mode=auth_mode,
            )

        token_url = config.get("token_url")
        key_candidates = cls._get_env_key_candidates_for_profile(provider, profile_id, auth_mode)
        canonical_keys = key_candidates[0]
        keys = next(
            (
                candidate_keys
                for candidate_keys in key_candidates
                if candidate_keys["access_token"] == _source_access_key
            ),
            canonical_keys,
        )
        canonical_refresh_token = cls._get_env_sync(user_id, canonical_keys["refresh_token"])
        if canonical_refresh_token:
            keys = canonical_keys
        elif _source_access_key is None:
            for candidate_keys in key_candidates:
                candidate_access_token = cls._get_env_sync(user_id, candidate_keys["access_token"])
                candidate_refresh_token = cls._get_env_sync(user_id, candidate_keys["refresh_token"])
                if candidate_access_token or candidate_refresh_token == refresh_token:
                    keys = candidate_keys
                    break

        latest_refresh_token = cls._get_env_sync(user_id, keys["refresh_token"])
        if latest_refresh_token and latest_refresh_token != refresh_token:
            # Refresh completed and rotated while this caller waited for the lock.
            return cls.get_access_token_sync(
                provider,
                user_id,
                profile_id=profile_id,
                auth_mode=auth_mode,
            )
        if not token_url:
            return None

        client_id, client_secret = cls.resolve_client_credentials_sync(provider, user_id, config)
        if not client_id:
            logger.warning("[OAuth] Missing client_id for refresh (%s)", provider)
            return None

        grant_type = config.get("refresh_grant_type") or "refresh_token"
        payload = {
            "grant_type": grant_type,
            "client_id": client_id,
            "refresh_token": refresh_token,
        }
        if client_secret:
            payload["client_secret"] = client_secret

        payload.update(config.get("refresh_params", {}) or {})

        try:
            request_kwargs = cls.build_token_request_kwargs(
                payload,
                encoding=config.get("refresh_request_encoding") or config.get("token_request_encoding"),
            )
            response = httpx.post(token_url, timeout=15, **request_kwargs)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            try:
                error_payload = exc.response.json()
            except Exception:
                error_payload = {}
            failure = cls.classify_refresh_failure(
                status_code=exc.response.status_code,
                payload=error_payload if isinstance(error_payload, dict) else None,
                exception=exc,
            )
            if failure.terminal:
                cls._mark_reauth_required_sync(
                    user_id,
                    provider,
                    profile_id=profile_id,
                    auth_mode=auth_mode,
                    failure=failure,
                )
            logger.warning(
                "[OAuth] Refresh failed provider=%s profile_id=%s code=%s terminal=%s status=%s",
                provider,
                profile_id or "default",
                failure.code,
                failure.terminal,
                failure.http_status,
            )
            return None
        except Exception as exc:
            failure = cls.classify_refresh_failure(exception=exc)
            logger.warning(
                "[OAuth] Refresh transient failure provider=%s profile_id=%s code=%s: %s",
                provider,
                profile_id or "default",
                failure.code,
                exc,
            )
            return None

        token = cls._parse_token_response(data, config)
        if not token.access_token:
            return None

        # refresh_token 누락 시 기존 refresh_token 유지
        if not token.refresh_token:
            token.refresh_token = refresh_token

        for field in ("token_type", "scope", "base_url", "resource_url", "project_id", "account_id"):
            if not getattr(token, field):
                setattr(token, field, cls._get_env_sync(user_id, keys[field]))

        cls._store_token_snapshot_sync(
            user_id,
            canonical_keys,
            token,
            quarantine_key=_runtime_metadata_key(provider, auth_mode, profile_id),
            runtime_provider=provider,
            runtime_profile_id=profile_id,
            runtime_auth_mode=auth_mode,
        )
        return token

    @classmethod
    def _store_token_snapshot_sync(
        cls,
        user_id: UUID | str,
        keys: dict[str, str],
        token: OAuthTokenResult,
        *,
        quarantine_key: str | None = None,
        runtime_provider: str | None = None,
        runtime_profile_id: str | None = None,
        runtime_auth_mode: str | None = None,
    ) -> None:
        """Persist one complete provider-token snapshot and clear quarantine atomically."""
        engine = APIKeyManager._get_sync_engine()
        try:
            user_uuid: UUID | str = UUID(user_id) if isinstance(user_id, str) else user_id
        except ValueError:
            user_uuid = user_id

        with Session(engine) as session:
            stmt = select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_uuid)
            config = session.execute(stmt).scalar_one_or_none()
            if not config:
                config = UserExecutorConfig(user_id=user_uuid)
                session.add(config)

            secrets = _load_secret_map_for_mutation(user_uuid, config.encrypted_secrets)
            env_vars = dict(config.env_variables or {})
            if quarantine_key:
                env_vars.pop(quarantine_key, None)
            metadata = dict(config.env_metadata or {})
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            values = {
                "access_token": token.access_token,
                "refresh_token": token.refresh_token,
                "expires_at": str(token.expires_at) if token.expires_at else None,
                "token_type": token.token_type,
                "scope": token.scope,
                "base_url": token.base_url,
                "resource_url": token.resource_url,
                "project_id": token.project_id,
                "account_id": token.account_id,
            }
            for field, value in values.items():
                if value is None:
                    continue
                key = keys[field]
                secrets[key] = str(value)
                env_vars.pop(key, None)
                metadata[key] = {
                    "category": "llm_providers",
                    "label": key.replace("_", " ").title(),
                    "masked": True,
                    "updated_at": now_iso,
                }

            if runtime_provider and isinstance(user_uuid, UUID):
                OAuthAccountRuntimeManager.clear_reauth_required_sync(
                    session,
                    user_uuid,
                    runtime_provider,
                    runtime_auth_mode,
                    runtime_profile_id,
                )
            config.encrypted_secrets = SecretEncryption.encrypt_secrets(str(user_uuid), secrets)
            config.env_variables = env_vars
            config.env_metadata = metadata
            session.commit()

    # -------------------------- GitHub Copilot (special case) --------------------------
    @classmethod
    def _derive_copilot_base_url(cls, token: str) -> str | None:
        match = re.search(r"(?:^|;)\\s*proxy-ep=([^;\\s]+)", token)
        proxy_ep = match.group(1).strip() if match else None
        if not proxy_ep:
            return None
        host = re.sub(r"^https?://", "", proxy_ep)
        host = re.sub(r"^proxy\\.", "api.", host, flags=re.IGNORECASE)
        if not host:
            return None
        return f"https://{host}"

    @classmethod
    def _refresh_github_copilot_sync(
        cls,
        provider: str,
        user_id: UUID | str,
        github_token: str,
        *,
        profile_id: str | None = None,
        auth_mode: str | None = None,
    ) -> OAuthTokenResult | None:
        config = cls.get_oauth_config(provider, auth_mode=auth_mode) or {}
        post_exchange = config.get("post_exchange") or {}
        exchange_url = post_exchange.get("token_url") or "https://api.github.com/copilot_internal/v2/token"

        try:
            resp = httpx.get(
                exchange_url,
                headers={"Accept": "application/json", "Authorization": f"Bearer {github_token}"},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            logger.warning("[OAuth] Copilot token exchange failed: %s", exc)
            return None

        token = data.get("token")
        expires_at_raw = data.get("expires_at")
        if not token:
            return None

        now_ms = int(time.time() * 1000)
        expires_at = cls._normalize_expires_at(
            now_ms=now_ms,
            expires_in=None,
            expires_at=expires_at_raw,
            config={"expires_in_is_absolute": True},
        )
        base_url = cls._derive_copilot_base_url(token) or post_exchange.get(
            "default_base_url", "https://api.individual.githubcopilot.com"
        )

        result = OAuthTokenResult(
            access_token=token,
            refresh_token=github_token,
            expires_at=expires_at,
            base_url=base_url,
        )

        keys = cls._get_env_keys_for_profile(provider, profile_id, auth_mode)
        cls._set_env_sync(user_id, keys["access_token"], result.access_token, is_secret=True)
        cls._set_env_sync(user_id, keys["refresh_token"], github_token, is_secret=True)
        if result.expires_at:
            cls._set_env_sync(user_id, keys["expires_at"], str(result.expires_at), is_secret=False)
        if result.base_url:
            cls._set_env_sync(user_id, keys["base_url"], result.base_url, is_secret=False)

        return result
