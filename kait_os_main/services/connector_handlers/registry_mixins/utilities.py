from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.crud.user import crud_user_executor_config
from kait_os_main.services.connector_auth_runtime import (
    build_connector_readiness,
    connector_availability_is_ready,
    get_connector_auth_capability,
    get_connector_availability,
    normalize_connector_status,
)
from kait_os_main.services.connector_telemetry import build_provider_health
from kait_os_main.services.connector_handlers.public_metadata import project_public_connector_metadata

logger = logging.getLogger(__name__)


class ConnectorUtilityMixin:
    """ConnectorRegistry 공통 유틸리티 책임."""

    async def resolve_value(
        self,
        value: Any,
        *,
        user_id: UUID,
        db: AsyncSession,
        resolve_secrets: bool,
        allow_missing: bool = False,
    ) -> Any:
        """${VAR} 형식 환경변수 해석"""
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("${") and stripped.endswith("}"):
                env_key = stripped[2:-1]
                if not resolve_secrets:
                    return value

                resolved = await env_resolver.get(key=env_key, user_id=user_id, db=db)
                if resolved is None:
                    if allow_missing:
                        return None
                    raise ValueError(f"Environment variable '{env_key}' is not configured")
                return resolved
        return value

    def generate_connector_id(self, display_name: str) -> str:
        """사용자 정의 커넥터 ID 생성"""
        import re
        from uuid import uuid4

        base = re.sub(r"[^a-zA-Z0-9]+", "-", display_name.strip().lower())
        if not base:
            base = "connector"
        base = base.strip("-")[:40] or "connector"
        unique_suffix = uuid4().hex[:8]
        return f"user-mcp-{base}-{unique_suffix}"

    def sanitize_tool_name(self, name: str) -> str:
        """도구명 정규화"""
        import re

        cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", name)
        cleaned = re.sub(r"_+", "_", cleaned).strip("_")
        if not cleaned:
            cleaned = "tool"
        if not cleaned[0].isalpha():
            cleaned = f"tool_{cleaned}"
        return cleaned.lower()

    async def _get_oauth_token_map_deprecated(
        self,
        db: AsyncSession,
        user_id: UUID,
    ) -> dict[str, Any]:
        """구식: 사용자의 OAuth 토큰 맵 조회 (JSONB)"""
        config = await crud_user_executor_config.get_user_config(db, user_id)
        if not config or not config.custom_settings:
            return {}
        return config.custom_settings.get("oauth_tokens", {}) or {}

    async def _get_user_credentials(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        connector_config: dict[str, Any],
    ) -> dict[str, str] | None:
        """
        사용자별 OAuth 클라이언트 자격 증명 조회

        저장 위치: UserExecutorConfig.encrypted_secrets
        키 네이밍: manifest의 client_id_env, client_secret_env 값을 그대로 사용
        """
        from kait_os_main.core.security.encryption import SecretEncryption

        config = await crud_user_executor_config.get_user_config(db, user_id)
        if not config or not config.encrypted_secrets:
            return None

        client_id_env = connector_config.get("client_id_env")
        client_secret_env = connector_config.get("client_secret_env")
        if not client_id_env or not client_secret_env:
            return None

        try:
            secrets = SecretEncryption.decrypt_secrets(str(user_id), config.encrypted_secrets)
            client_id = secrets.get(client_id_env)
            client_secret = secrets.get(client_secret_env)

            if not client_id or not client_secret:
                return None

            return {
                "client_id": client_id,
                "client_secret": client_secret,
            }
        except Exception as exc:
            logger.warning("Failed to get user credentials for connector '%s': %s", connector_id, exc)
            return None

    def _build_definition_readiness(
        self,
        config: dict[str, Any],
        connector_id: str | None = None,
    ) -> dict[str, Any]:
        """Build definition-level readiness without claiming auth/provider health."""
        connector_type = str(config.get("connector_type") or "mcp").strip().lower()
        configuration_ready = True
        next_actions: list[str] = []
        warnings: list[str] = []

        availability = get_connector_availability(config)
        if not connector_availability_is_ready(config):
            configuration_ready = False
            next_actions.append("Complete the connector definition before enabling it")
            if availability.reason:
                warnings.append(availability.reason)
            note = config.get("_note")
            if isinstance(note, str) and note.strip() and note.strip() not in warnings:
                warnings.append(note.strip())

        if connector_type == "rest" and connector_id:
            handler = self.get_handler_by_type("rest")
            template_ready = bool(handler and handler._load_template(connector_id) is not None)
            configuration_ready = configuration_ready and template_ready
            if not template_ready:
                next_actions.append("Add and validate the REST template")

        auth_mode = get_connector_auth_capability(config, connector_type=connector_type).primary_mode
        metadata = config.get("metadata") or {}
        external_session = metadata.get("credential_kind") == "external_cli_session"
        credentialless = auth_mode == "none" and not external_session
        if external_session:
            next_actions.append("Verify sign-in in the provider CLI/browser; KAIT does not manage this session")

        return build_connector_readiness(
            catalog_valid=True,
            configuration_ready=configuration_ready,
            auth_ready=True if credentialless else None,
            runtime_ready=True if connector_type == "native" else None,
            tools_ready=True if connector_type == "native" else None,
            provider_ready=None,
            next_actions=next_actions,
            warnings=warnings,
        ).to_dict()

    def _is_connector_ready(self, config: dict[str, Any], connector_id: str | None = None) -> bool:
        """Compatibility projection of definition-level readiness."""
        return bool(self._build_definition_readiness(config, connector_id).get("ready"))

    def _serialize_connector(
        self,
        connector_id: str,
        config: dict[str, Any],
        *,
        is_connected: bool = False,
        is_ready: bool = True,
        status: str | None = None,
        status_message: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """커넥터 출력 포맷"""
        connector_type = config.get("connector_type")
        auth_capability = get_connector_auth_capability(config, connector_type=connector_type)
        auth_mode = auth_capability.primary_mode
        available_auth_modes = list(auth_capability.supported_modes)
        definition_readiness = self._build_definition_readiness(config, connector_id)
        is_ready = bool(is_ready and definition_readiness.get("ready"))

        if connector_type == "native":
            is_connected = True
            is_ready = True
            status = status or "connected"
        elif (
            auth_mode == "none" and is_ready
            and (config.get("metadata") or {}).get("credential_kind") != "external_cli_session"
        ):
            # Credentialless manifest connectors need no per-user auth row. Treat
            # a valid definition as immediately available so Studio opens the
            # generic discovery/registration surface instead of an OAuth flow.
            is_connected = True
            status = status or "connected"

        from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
        local_stdio = connector_type == "mcp" and (config.get("mcp_server_config") or {}).get("transport") == "stdio"
        local_approval_required = local_stdio and get_active_capability_profile().name == "server"
        if local_approval_required:
            # Catalog validity is not evidence of Owner consent or a live probe.
            is_ready = False
            is_connected = False
            status = "pending"
            definition_readiness = dict(definition_readiness, ready=False, stage="configuration")

        normalized_status = normalize_connector_status(
            status,
            is_connected=is_connected,
            is_ready=is_ready,
            auth_mode=auth_mode,
        )

        if local_approval_required:
            normalized_status = "pending"  # consent pending is not malformed configuration

        result = {
            "id": connector_id,
            "definition_id": connector_id,
            "schema_version": config.get("schema_version"),
            "display_name": config.get("display_name", connector_id.replace("_", " ").title()),
            "description": config.get("description"),
            "auth_type": config.get("auth_type"),
            "auth_mode": auth_mode,
            "auth_capability": auth_capability.to_dict(),

            "availability": get_connector_availability(config).to_dict(),
            "available_auth_modes": available_auth_modes,
            "token_env": config.get("token_env"),
            "dynamic_client_registration": (
                {"enabled": True}
                if isinstance(config.get("dynamic_client_registration"), dict)
                and bool(config.get("dynamic_client_registration", {}).get("enabled"))
                else None
            ),
            "connector_type": connector_type,
            "scopes": config.get("scopes", []),
            "is_connected": is_connected,
            "is_ready": is_ready,
            "is_custom": False,
            "status": normalized_status,
            "status_message": status_message,
            "icon_url": config.get("icon_url"),
            "metadata": project_public_connector_metadata(config, connector_id=connector_id),
            "readiness": definition_readiness,
            "provider_health": build_provider_health(),
            "local_execution": {"transport": "stdio", "approval_required": local_approval_required} if local_stdio else None,
        }

        if connector_id == "unreal_engine":
            # Definition/auth validity never proves editor availability. This is
            # a non-network projection: do not probe or read tools here.
            result["is_ready"] = False
            result["readiness"] = {
                **definition_readiness, "ready": False, "stage": "configuration",
                "warnings": ["Official UE 5.8 editor and installation-owned listener approval have not been verified by this catalog projection."],
                "next_actions": ["Install official UE 5.8.4, enable ModelContextProtocol and selected toolsets, start a trusted loopback /mcp listener on a non-conflicting port, obtain installation approval, then explicitly discover tools."],
            }
            result["local_execution"] = {"transport": "http", "approval_required": True}

        if expires_at:
            result["expires_at"] = expires_at

        return result
