"""Messenger smart credential helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.services.system.user_env_service import UserEnvService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerChannelSmartCredentialMixin:
    def _normalize_credential_mode(self, raw_value: Any) -> str:
        value = str(raw_value or "").strip().lower()
        if value in {self._CREDENTIAL_MODE_MANUAL, self._CREDENTIAL_MODE_SMART}:
            return value
        return self._CREDENTIAL_MODE_MANUAL

    async def _load_smart_credential_overrides(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        platform: str,
    ) -> dict[str, str]:
        overrides: dict[str, str] = {}
        for field_def in self._get_platform_auth_fields(platform):
            field_name = str(field_def.get("key") or "").strip()
            if not field_name or field_name in {"credential_mode", "connection_mode"}:
                continue
            env_candidates = self._normalize_env_candidates(field_def.get("env_candidates"))
            if not env_candidates:
                continue
            resolved = await self._resolve_first_available_user_env(
                db=db,
                user_id=user_id,
                env_candidates=env_candidates,
            )
            if resolved:
                overrides[field_name] = resolved
        return overrides

    @staticmethod
    async def _resolve_first_available_user_env(
        *,
        db: AsyncSession,
        user_id: UUID,
        env_candidates: tuple[str, ...],
    ) -> str | None:
        for env_key in env_candidates:
            if not isinstance(env_key, str) or not env_key.strip():
                continue
            value = await UserEnvService.get_env(db=db, user_id=user_id, key=env_key.strip())
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _collect_missing_smart_required_fields(
        self,
        *,
        platform: str,
        connection_mode: str,
        credentials: dict[str, str],
    ) -> list[str]:
        missing: list[str] = []
        for field_def in self._get_platform_auth_fields(platform):
            field_key = str(field_def.get("key") or "").strip()
            if not field_key or field_key in {"credential_mode", "connection_mode"}:
                continue
            if not self._is_field_required_for_connection_mode(field_def=field_def, connection_mode=connection_mode):
                continue
            value = credentials.get(field_key)
            if isinstance(value, str) and value.strip():
                continue
            missing.append(field_key)
        return missing

    def _collect_missing_required_fields(
        self,
        *,
        platform: str,
        connection_mode: str,
        credentials: dict[str, str],
    ) -> list[str]:
        missing: list[str] = []
        for field_def in self._get_platform_auth_fields(platform):
            field_key = str(field_def.get("key") or "").strip()
            if not field_key or field_key in {"credential_mode", "connection_mode"}:
                continue
            if not self._is_field_required_for_connection_mode(
                field_def=field_def,
                connection_mode=connection_mode,
            ):
                continue
            value = credentials.get(field_key)
            if isinstance(value, str) and value.strip():
                continue
            missing.append(field_key)
        return missing

    def _format_smart_missing_field_label(self, *, platform: str, field: str) -> str:
        env_candidates = self._get_env_candidates_for_auth_field(platform=platform, field=field)
        if not env_candidates:
            return field
        return f"{field} ({' | '.join(env_candidates)})"

    def _get_platform_auth_fields(self, platform: str) -> list[dict[str, Any]]:
        from kait_os_main.services.connector_handlers import connector_registry

        config = connector_registry.get_config_safe(self._MESSENGER_CONNECTOR_ID)
        if not isinstance(config, dict):
            return []
        supported_platforms = config.get("supported_platforms")
        if not isinstance(supported_platforms, list):
            return []
        for platform_def in supported_platforms:
            if not isinstance(platform_def, dict):
                continue
            platform_id = str(platform_def.get("id") or "").strip().lower()
            if platform_id != platform:
                continue
            auth_fields = platform_def.get("auth_fields")
            if isinstance(auth_fields, list):
                return [field for field in auth_fields if isinstance(field, dict)]
            return []
        return []

    @staticmethod
    def _normalize_env_candidates(raw_value: Any) -> tuple[str, ...]:
        if not isinstance(raw_value, (list, tuple)):
            return ()
        normalized: list[str] = []
        for candidate in raw_value:
            if not isinstance(candidate, str):
                continue
            stripped = candidate.strip()
            if stripped:
                normalized.append(stripped)
        return tuple(normalized)

    @staticmethod
    def _normalize_connection_mode_requirements(raw_value: Any) -> tuple[str, ...]:
        if isinstance(raw_value, str):
            normalized = raw_value.strip().lower()
            return (normalized,) if normalized else ()
        if not isinstance(raw_value, (list, tuple)):
            return ()
        normalized_modes: list[str] = []
        for mode in raw_value:
            if not isinstance(mode, str):
                continue
            normalized = mode.strip().lower()
            if normalized:
                normalized_modes.append(normalized)
        return tuple(normalized_modes)

    def _is_field_required_for_connection_mode(
        self,
        *,
        field_def: dict[str, Any],
        connection_mode: str,
    ) -> bool:
        mode_requirements = self._normalize_connection_mode_requirements(
            field_def.get("required_in_connection_modes")
        )
        if mode_requirements:
            return "*" in mode_requirements or connection_mode in mode_requirements
        return bool(field_def.get("required", False))

    def _get_env_candidates_for_auth_field(self, *, platform: str, field: str) -> tuple[str, ...]:
        for field_def in self._get_platform_auth_fields(platform):
            field_key = str(field_def.get("key") or "").strip()
            if field_key != field:
                continue
            return self._normalize_env_candidates(field_def.get("env_candidates"))
        return ()
