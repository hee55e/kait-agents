"""MCP connector management mixins."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlparse, urlunparse

from kait_os_main.core.mcp import enforce_mcp_stdio_admission, normalize_mcp_server_config
from kait_os_main.core.mcp.remote_http import admit_remote_mcp_url
from kait_os_main.services.connector_auth_runtime import normalize_connector_auth_mode
from kait_os_main.utils.json_utils import clone_json_value

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class MCPConnectorManagementMixin:
    async def create_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        display_name: str,
        description: str | None = None,
        icon_url: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """사용자 정의 MCP 커넥터 생성."""
        from kait_os_main.crud.user import crud_user_tools
        from kait_os_main.schemas.user_tools import UserToolUpdate
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        from ...registry import connector_registry
        connector_id = connector_registry.generate_connector_id(display_name)
        server_config = self._build_server_config(kwargs)
        if server_config.get("transport") != "stdio":
            await admit_remote_mcp_url(server_config["url"])
        runtime_server_config = clone_json_value(server_config)
        await self._apply_auth_to_server_config(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            display_name=display_name,
            kwargs=kwargs,
            server_config=server_config,
            runtime_server_config=runtime_server_config,
        )
        manager = get_user_mcp_manager()
        discovered_tools = await self._discover_tools_for_connector(
            manager=manager,
            user_id=user_id,
            connector_id=connector_id,
            server_config=runtime_server_config,
            db=db,
        )

        connector_config = {
            "display_name": display_name,
            "description": description,
            "connector_type": "mcp",
            "auth_type": kwargs.get("auth_type", "none"),
        }

        created_tools, updated_tools = await self._upsert_custom_connector_tools(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=server_config,
            discovered_tools=discovered_tools,
            crud_user_tools=crud_user_tools,
            user_tool_update_cls=UserToolUpdate,
            display_name=display_name,
            description=description,
            icon_url=icon_url,
            mcp_server_url=kwargs.get("mcp_server_url"),
        )
        connector_record = await self._persist_user_defined_connector_record(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            display_name=display_name,
            description=description,
            icon_url=icon_url,
            auth_type=kwargs.get("auth_type", "none"),
            server_config=server_config,
        )

        return {
            "connector_id": connector_id,
            "definition_id": connector_id,
            "connector_instance_id": str(connector_record.connector_instance_id),
            "display_name": display_name,
            "tool_count": len(created_tools) + len(updated_tools),
            "created_tools": created_tools,
            "updated_tools": updated_tools,
        }

    def _build_server_config(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        transport = kwargs.get("transport", "sse")
        if transport == "stdio":
            return self._build_stdio_server_config(kwargs)
        return self._build_remote_server_config(kwargs, transport)

    @staticmethod
    def _build_stdio_server_config(kwargs: dict[str, Any]) -> dict[str, Any]:
        command = kwargs.get("command")
        if not command:
            raise ValueError("command is required for stdio transport")

        server_config = normalize_mcp_server_config(
            {
            "transport": "stdio",
            "command": command,
            "args": kwargs.get("args") or [],
            "env": kwargs.get("env") or {},
            }
        )
        enforce_mcp_stdio_admission()
        return server_config

    @staticmethod
    def _build_remote_server_config(kwargs: dict[str, Any], transport: str) -> dict[str, Any]:
        mcp_server_url = kwargs.get("mcp_server_url")
        if not mcp_server_url:
            raise ValueError("mcp_server_url is required for sse/http transport")

        parsed_url = urlparse(mcp_server_url)
        existing_params = parse_qs(parsed_url.query)
        clean_url = urlunparse(
            (parsed_url.scheme, parsed_url.netloc, parsed_url.path, parsed_url.params, "", parsed_url.fragment)
        )

        is_smithery_pattern = "api_key" in existing_params and "profile" in existing_params
        transport_type = transport if transport in ("sse", "http") else ("sse" if is_smithery_pattern else "http")

        server_config: dict[str, Any] = {"transport": transport_type, "url": clean_url}

        query_params: dict[str, Any] = {}
        if existing_params:
            query_params.update({key: values[0] if len(values) == 1 else values for key, values in existing_params.items()})

        explicit_query_params = kwargs.get("query_params")
        if isinstance(explicit_query_params, dict):
            query_params.update(explicit_query_params)

        if query_params:
            server_config["query_params"] = query_params

        explicit_headers = kwargs.get("headers")
        if isinstance(explicit_headers, dict) and explicit_headers:
            server_config["headers"] = clone_json_value(explicit_headers)

        return normalize_mcp_server_config(server_config)

    async def _apply_auth_to_server_config(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        display_name: str,
        kwargs: dict[str, Any],
        server_config: dict[str, Any],
        runtime_server_config: dict[str, Any],
    ) -> None:
        from ...registry import connector_registry

        auth_type = kwargs.get("auth_type", "none")
        if auth_type == "none":
            return

        if auth_type == "bearer":
            auth_token = kwargs.get("auth_token")
            if not auth_token:
                raise ValueError("auth_token is required for bearer authentication")

            await connector_registry.persist_token(
                db,
                user_id,
                connector_id,
                display_name=display_name,
                access_token=auth_token,
                config_updates={"auth_type": "bearer"},
                commit=False,
            )
            token_env = connector_registry._default_runtime_token_env_key(connector_id)
            if not token_env:
                raise ValueError("Could not derive a runtime token key for the connector")
            persisted_headers = clone_json_value(server_config.get("headers") or {})
            runtime_headers = clone_json_value(runtime_server_config.get("headers") or {})
            persisted_headers["Authorization"] = f"Bearer ${{{token_env}}}"
            runtime_headers["Authorization"] = f"Bearer {auth_token}"
            server_config["headers"] = persisted_headers
            runtime_server_config["headers"] = runtime_headers
            return

        raise ValueError(f"Unsupported auth_type: {auth_type}")

    async def _persist_user_defined_connector_record(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        display_name: str,
        description: str | None,
        icon_url: str | None,
        auth_type: str,
        server_config: dict[str, Any],
    ) -> Any:
        from kait_os_main.crud.user import crud_user_connector

        normalized_server_config = normalize_mcp_server_config(server_config)
        record_config = {
            "auth_type": auth_type,
            "server_config": clone_json_value(normalized_server_config),
        }

        existing = await crud_user_connector.get_connector(db, user_id, connector_id)
        if existing:
            connector = await crud_user_connector.update_connector(
                db,
                user_id,
                connector_id,
                status="connected",
                status_message=None,
                config=record_config,
                display_name=display_name,
                description=description,
                icon_url=icon_url,
            )
            return connector

        return await crud_user_connector.create_connector(
            db,
            user_id,
            connector_id,
            connector_type="mcp",
            display_name=display_name,
            description=description,
            icon_url=icon_url,
            config=record_config,
        )

    async def _discover_tools_for_connector(
        self,
        *,
        manager: Any,
        user_id: UUID,
        connector_id: str,
        server_config: dict[str, Any],
        db: AsyncSession,
    ) -> list[dict[str, Any]]:
        try:
            discovered_tools = await manager.discover_tools(
                user_id=str(user_id),
                server_name=connector_id,
                server_config=server_config,
                db=db,
            )
        except Exception as exc:
            logger.error("Failed to discover tools for '%s': %s", connector_id, exc, exc_info=True)
            raise

        if not discovered_tools:
            raise ValueError("No tools were discovered from the provided MCP server")
        return discovered_tools

    async def _upsert_custom_connector_tools(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        connector_config: dict[str, Any],
        server_config: dict[str, Any],
        discovered_tools: list[dict[str, Any]],
        crud_user_tools: Any,
        user_tool_update_cls: Any,
        display_name: str,
        description: str | None,
        icon_url: str | None,
        mcp_server_url: str | None,
    ) -> tuple[list[str], list[str]]:
        created_tools: list[str] = []
        updated_tools: list[str] = []

        for tool_info in discovered_tools:
            status, tool_name = await self._upsert_custom_connector_tool(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                connector_config=connector_config,
                server_config=server_config,
                tool_info=tool_info,
                crud_user_tools=crud_user_tools,
                user_tool_update_cls=user_tool_update_cls,
                display_name=display_name,
                description=description,
                icon_url=icon_url,
                mcp_server_url=mcp_server_url,
            )
            if status == "created":
                created_tools.append(tool_name)
            elif status == "updated":
                updated_tools.append(tool_name)

        return created_tools, updated_tools

    async def _upsert_custom_connector_tool(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        connector_config: dict[str, Any],
        server_config: dict[str, Any],
        tool_info: dict[str, Any],
        crud_user_tools: Any,
        user_tool_update_cls: Any,
        display_name: str,
        description: str | None,
        icon_url: str | None,
        mcp_server_url: str | None,
    ) -> tuple[str, str]:
        tool_payload = await self._build_user_tool_payload(
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=server_config,
            tool_info=tool_info,
        )
        if not tool_payload:
            return "skipped", ""

        metadata = tool_payload.definition.setdefault("metadata", {})
        metadata.update(
            {
                "custom_connector": True,
                "connector_display_name": display_name,
                "connector_description": description,
                "connector_icon_url": icon_url,
                "mcp_server_url": mcp_server_url,
                "auth_type": connector_config.get("auth_type", "none"),
                "auth_mode": normalize_connector_auth_mode(connector_config.get("auth_type"), "mcp"),
            }
        )
        normalized_server_config = normalize_mcp_server_config(server_config)

        existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_payload.name)
        if not existing:
            await crud_user_tools.create_user_tool(db, user_id, tool_payload)
            return "created", tool_payload.name

        existing_def = cast(dict[str, Any], clone_json_value(existing.definition or {}))
        provider = existing_def.setdefault("tool_provider", {})
        config_dict = provider.setdefault("config", {})
        mcp_servers = config_dict.setdefault("mcpServers", {})
        mcp_servers[connector_id] = clone_json_value(normalized_server_config)
        config_dict["tool_name"] = tool_info.get("name")
        config_dict["target_tool_name"] = tool_info.get("name")

        existing_metadata = existing_def.setdefault("metadata", {})
        existing_metadata["connector_id"] = connector_id
        existing_metadata["original_tool_name"] = tool_info.get("name")
        existing_metadata.pop("server_config", None)
        existing_metadata.update(metadata)

        await crud_user_tools.update_user_tool(
            db,
            user_id,
            existing.tool_id,
            user_tool_update_cls(definition=existing_def),
        )
        return "updated", tool_payload.name

    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        from ...registry import connector_registry

        is_connected = await connector_registry.is_connected(db, user_id, connector_id)
        detail = connector_registry._serialize_connector(
            connector_id,
            config,
            is_connected=is_connected,
            is_ready=connector_registry._is_connector_ready(config, connector_id),
        )
        detail["metadata"] = {
            "authorization_url": config.get("authorization_url"),
            "token_url": config.get("token_url"),
            "scopes": config.get("scopes", []),
            "connector_type": config.get("connector_type"),
        }
        from kait_os_main.services.tools.local_mcp_approval import project_local_connector
        return await project_local_connector(detail, db, user_id, connector_id)

    async def update_metadata(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        display_name: str | None = None,
        description: str | None = None,
        icon_url: str | None = None,
    ) -> dict[str, Any]:
        """사용자 정의 커넥터 메타데이터 수정."""
        from kait_os_main.crud.user import crud_user_connector, crud_user_tools
        from kait_os_main.schemas.user_tools import UserToolUpdate

        from ...registry import connector_registry

        if not connector_registry.is_user_defined(connector_id):
            raise ValueError("Only user-defined connectors can be updated")

        tools = await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True)
        connector_tools = [
            tool for tool in tools if (tool.definition or {}).get("metadata", {}).get("connector_id") == connector_id
        ]
        if not connector_tools:
            raise ValueError("Connector not found")

        updated_ids: list[str] = []
        for tool in connector_tools:
            definition = cast(dict[str, Any], clone_json_value(tool.definition or {}))
            metadata = definition.setdefault("metadata", {})
            if display_name is not None:
                metadata["connector_display_name"] = display_name
            if description is not None:
                metadata["connector_description"] = description
            if icon_url is not None:
                metadata["connector_icon_url"] = icon_url

            await crud_user_tools.update_user_tool(db, user_id, tool.tool_id, UserToolUpdate(definition=definition))
            updated_ids.append(str(tool.tool_id))

        await crud_user_connector.update_connector(
            db,
            user_id,
            connector_id,
            display_name=display_name,
            description=description,
            icon_url=icon_url,
        )

        return {"updated_tools": updated_ids}

    async def get_custom_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """사용자 정의 커넥터 정보 조회."""
        from kait_os_main.crud.user import crud_user_connector, crud_user_tools

        connector = await crud_user_connector.get_connector(db, user_id, connector_id)

        tools = await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True)
        connector_tools = [
            tool for tool in tools if (tool.definition or {}).get("metadata", {}).get("connector_id") == connector_id
        ]
        if not connector and not connector_tools:
            return None

        metadata = (connector_tools[0].definition or {}).get("metadata", {}) if connector_tools else {}
        stored_config = connector.config if connector and isinstance(connector.config, dict) else {}
        auth_type = stored_config.get("auth_type") or metadata.get("auth_type", "none")
        auth_mode = normalize_connector_auth_mode(auth_type, "mcp")
        detail = {
            "id": connector_id,
            "connector_id": connector_id,
            "definition_id": connector_id,
            "connector_instance_id": str(connector.connector_instance_id) if connector else None,
            "display_name": (connector.display_name if connector else None)
            or metadata.get("connector_display_name", connector_id),
            "description": (connector.description if connector else None) or metadata.get("connector_description"),
            "auth_type": auth_type,
            "auth_mode": auth_mode,
            "available_auth_modes": [auth_mode],
            "connector_type": metadata.get("connector_type", "mcp"),
            "scopes": metadata.get("scopes", []),
            "is_ready": connector.status == "connected" if connector else True,
            "is_connected": connector.status == "connected" if connector else True,
            "is_custom": True,
            "status": connector.status if connector else "connected",
            "status_message": connector.status_message if connector else None,
            "icon_url": (connector.icon_url if connector else None) or metadata.get("connector_icon_url"),
            "metadata": metadata,
        }
        from kait_os_main.services.tools.local_mcp_approval import project_local_connector
        return await project_local_connector(detail, db, user_id, connector_id)
