"""MCP connector config/auth mixins."""

from __future__ import annotations

import importlib
import logging
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.utils.json_utils import clone_json_value

from .interactive_auth import (
    INTERACTIVE_AUTH_OUTPUT_MAX_BYTES,
    INTERACTIVE_AUTH_TERMINATE_GRACE_SECONDS,
    INTERACTIVE_AUTH_TIMEOUT_SECONDS,
    run_interactive_auth_process,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class MCPConnectorConfigMixin:
    """환경변수/인증/서버 설정 조립 책임."""

    _INTERACTIVE_AUTH_TIMEOUT_SECONDS = INTERACTIVE_AUTH_TIMEOUT_SECONDS
    _INTERACTIVE_AUTH_TERMINATE_GRACE_SECONDS = INTERACTIVE_AUTH_TERMINATE_GRACE_SECONDS
    _INTERACTIVE_AUTH_OUTPUT_MAX_BYTES = INTERACTIVE_AUTH_OUTPUT_MAX_BYTES

    async def _prepare_runtime_connector_config(
        self,
        connector_id: str,
        connector_config: dict[str, Any],
        *,
        user_id: UUID,
        db: AsyncSession,
    ) -> dict[str, Any]:
        """기본 env 병합 + 필요 시 interactive auth를 적용한 실행용 설정 반환."""
        prepared_config = cast(dict[str, Any], clone_json_value(connector_config))
        server_config_entry = prepared_config.get("mcp_server_config") or {}
        from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
        if (get_active_capability_profile().name == 'server'
                and (server_config_entry.get('transport') == 'stdio' or server_config_entry.get('command'))):
            from ...registry import connector_registry
            from kait_os_main.services.connector_auth_runtime import get_connector_auth_capability
            capability = get_connector_auth_capability(connector_config, connector_type='mcp')
            if capability.primary_mode != 'none' and not await connector_registry.is_connected(db, user_id, connector_id):
                raise ValueError('Complete connector account authentication before local MCP discovery')

        default_env = await self._prepare_connector_env_defaults(connector_id, user_id=user_id, db=db)
        if default_env:
            server_env = server_config_entry.get("env") or {}
            server_config_entry["env"] = {**default_env, **server_env}
            prepared_config["mcp_server_config"] = server_config_entry

        interactive_auth_command = prepared_config.get("interactive_auth_command") or server_config_entry.get(
            "interactive_auth_command"
        )
        if interactive_auth_command and not self._should_skip_interactive_auth(default_env):
            ia_command = cast(dict[str, Any], clone_json_value(interactive_auth_command))
            ia_env = ia_command.get("env") or {}
            ia_command["env"] = {**default_env, **ia_env}
            await self._run_interactive_auth(ia_command, connector_id=connector_id, user_id=user_id, db=db)

        return prepared_config

    @staticmethod
    def _should_skip_interactive_auth(default_env: dict[str, str]) -> bool:
        credentials_path = default_env.get("GDRIVE_CREDENTIALS_PATH") if default_env else None
        return bool(credentials_path and Path(credentials_path).exists())

    async def _run_interactive_auth(
        self,
        command_spec: dict[str, Any],
        *,
        connector_id: str,
        user_id: UUID,
        db: AsyncSession,
    ) -> None:
        """Interactive auth 명령 실행."""
        from ...registry import connector_registry

        async def resolve_env_value(value: Any) -> Any:
            return await connector_registry.resolve_value(
                value,
                user_id=user_id,
                db=db,
                resolve_secrets=True,
                allow_missing=True,
            )

        await run_interactive_auth_process(
            command_spec,
            connector_id=connector_id,
            resolve_env_value=resolve_env_value,
        )

    async def _prepare_connector_env_defaults(
        self,
        connector_id: str,
        *,
        user_id: UUID,
        db: AsyncSession,
    ) -> dict[str, str]:
        """커넥터별 환경변수 기본값 로드."""
        try:
            module_path = f"kait_os_main.connectors.{connector_id}.env_setup"
            env_setup_module = importlib.import_module(module_path)
            if hasattr(env_setup_module, "get_env_defaults"):
                logger.debug("Using custom env setup for connector '%s'", connector_id)
                get_env_defaults_func = env_setup_module.get_env_defaults
                return await get_env_defaults_func(user_id=user_id, db=db)
        except ImportError:
            logger.debug("No custom env setup found for connector '%s'", connector_id)
        except Exception as error:
            logger.error("Error during env setup for '%s': %s", connector_id, error, exc_info=True)

        return {}

    async def _build_mcp_server_config(
        self,
        connector_id: str,
        connector_config: dict[str, Any],
        *,
        user_id: UUID,
        db: AsyncSession,
        resolve_secrets: bool,
    ) -> dict[str, Any]:
        """MCP 서버 설정 구성."""
        from ...registry import connector_registry

        template_config = cast(
            dict[str, Any],
            clone_json_value(connector_config.get("mcp_server_config") or {}),
        )
        transport = template_config.get("transport") or connector_config.get("mcp_transport") or "http"
        template_config["transport"] = transport

        server_url_template = connector_config.get("mcp_server_url")
        if server_url_template:
            server_url = await connector_registry.resolve_value(
                server_url_template,
                user_id=user_id,
                db=db,
                resolve_secrets=resolve_secrets,
            )
            template_config["url"] = server_url

        if connector_id == "unreal_engine":
            from kait_os_main.tools.handlers.mcp.unreal_engine_local import CANONICAL_CONFIG
            if template_config != CANONICAL_CONFIG:
                raise ValueError("Unreal requires canonical official catalog config; custom endpoint/credentials denied")
            # Credentialless local editor: never synthesize an unresolved
            # UNREAL_ENGINE_ACCESS_TOKEN placeholder into stored execution truth.
            return normalize_mcp_server_config(template_config)

        await self._resolve_mcp_headers(
            connector_id=connector_id,
            connector_config=connector_config,
            template_config=template_config,
            connector_registry=connector_registry,
            user_id=user_id,
            db=db,
            resolve_secrets=resolve_secrets,
        )
        if resolve_secrets:
            await self._resolve_mcp_env(
                template_config=template_config,
                connector_registry=connector_registry,
                user_id=user_id,
                db=db,
            )

        if connector_id == "aside" and template_config.get("command") == "aside":
            # Resolve the official per-user Windows installation before PATH:
            # a running KAIT process may predate the installer PATH update.
            local_app_data = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
            installed = (
                Path(local_app_data) / "Aside" / "CLI" / "current" / "aside.exe"
                if local_app_data else None
            )
            command = str(installed) if installed and installed.is_file() else shutil.which("aside")
            if not command:
                raise ValueError(
                    "Aside CLI is not installed or not available to KAIT. Install the official "
                    "Aside CLI and browser, then retry. Sign-in remains owned by Aside."
                )
            template_config["command"] = command

        normalized_config = normalize_mcp_server_config(template_config)
        if normalized_config.get("transport") != "stdio" and not normalized_config.get("url"):
            raise ValueError(f"MCP server config for '{connector_id}' is missing 'url'")
        return normalized_config

    async def _resolve_mcp_headers(
        self,
        *,
        connector_id: str,
        connector_config: dict[str, Any],
        template_config: dict[str, Any],
        connector_registry: Any,
        user_id: UUID,
        db: AsyncSession,
        resolve_secrets: bool,
    ) -> None:
        headers_config = cast(dict[str, Any], clone_json_value(connector_config.get("mcp_headers") or {}))
        if template_config.get("headers"):
            headers_config.update(template_config["headers"])

        token_env = connector_config.get("access_token_env") or f"{connector_id.upper()}_ACCESS_TOKEN"
        if resolve_secrets:
            token_header_value = await connector_registry.resolve_value(
                f"${{{token_env}}}",
                user_id=user_id,
                db=db,
                resolve_secrets=True,
                allow_missing=True,
            )
        else:
            token_header_value = f"${{{token_env}}}"

        from kait_os_main.services.connector_auth_runtime import get_connector_auth_capability

        if get_connector_auth_capability(connector_config, connector_type="mcp").primary_mode == "none":
            # Credentialless connectors must never synthesize an unresolvable
            # ACCESS_TOKEN placeholder into stored execution truth.
            token_header_value = None

        if token_header_value:
            headers_config.setdefault("Authorization", f"Bearer {token_header_value}")

        final_headers: dict[str, str] = {}
        for header_key, header_value in headers_config.items():
            resolved = await connector_registry.resolve_value(
                header_value,
                user_id=user_id,
                db=db,
                resolve_secrets=resolve_secrets,
                allow_missing=True,
            )
            if resolved:
                final_headers[header_key] = str(resolved)

        if final_headers:
            template_config["headers"] = final_headers
        elif "headers" in template_config and resolve_secrets:
            template_config.pop("headers")

    async def _resolve_mcp_env(
        self,
        *,
        template_config: dict[str, Any],
        connector_registry: Any,
        user_id: UUID,
        db: AsyncSession,
    ) -> None:
        env_config = cast(dict[str, Any], clone_json_value(template_config.get("env") or {}))
        connector_owned_env_keys = {
            str(key).strip()
            for key in template_config.get("connector_owned_env_keys") or []
            if str(key).strip()
        }
        final_env: dict[str, str] = {}
        for env_key, env_value in env_config.items():
            if env_key in connector_owned_env_keys:
                resolved_env = await connector_registry.get_runtime_env_value(
                    db=db,
                    user_id=user_id,
                    env_key=env_key,
                )
                if resolved_env is None or not str(resolved_env).strip():
                    # Preserve the placeholder so UserMCPManager fails closed
                    # instead of granting ambient process/.env authority. Empty
                    # or whitespace-only connector state is also not a credential.
                    final_env[env_key] = str(env_value)
                else:
                    final_env[env_key] = str(resolved_env)
                continue

            resolved_env = await connector_registry.resolve_value(
                env_value,
                user_id=user_id,
                db=db,
                resolve_secrets=True,
                allow_missing=True,
            )
            if resolved_env is not None:
                final_env[env_key] = str(resolved_env)

        if final_env:
            template_config["env"] = final_env
        elif "env" in template_config:
            template_config.pop("env")
