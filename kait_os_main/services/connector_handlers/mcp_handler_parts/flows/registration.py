"""MCP connector tool registration/discovery mixins."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.services.connector_handlers.base import NoConnectorToolsDiscoveredError
from kait_os_main.services.connector_handlers.tool_reconcile import (
    SYNC_CONFLICT,
    classify_existing_tool,
    classify_removal_target,
    get_definition_hash,
)
from kait_os_main.utils.json_utils import clone_json_value

from .legacy_projection import MCPLegacyProjectionMixin
from .single_tool_reconcile import reconcile_single_existing_tool
from .tool_admission import MCPDeclaredToolAdmissionMixin
from .tool_payload import build_mcp_user_tool_payload, extract_mcp_app_metadata
from .tool_sync import build_registered_tool_update

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from kait_os_main.schemas.user_tools import UserToolCreate

logger = logging.getLogger(__name__)


class MCPConnectorToolRegistrationMixin(
    MCPDeclaredToolAdmissionMixin,
    MCPLegacyProjectionMixin,
):
    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> None:
        from kait_os_main.crud.user import crud_user_tools
        from kait_os_main.schemas.user_tools import UserToolUpdate
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        connector_config = await self._prepare_runtime_connector_config(
            connector_id,
            connector_config=cast(dict[str, Any], clone_json_value(config)),
            user_id=user_id,
            db=db,
        )
        manager = get_user_mcp_manager()

        resolved_server_config = await self._build_mcp_server_config(
            connector_id,
            connector_config,
            user_id=user_id,
            db=db,
            resolve_secrets=True,
        )
        template_server_config = await self._build_mcp_server_config(
            connector_id,
            connector_config,
            user_id=user_id,
            db=db,
            resolve_secrets=False,
        )

        discovered_tools = await manager.discover_tools(
            user_id=str(user_id),
            server_name=connector_id,
            server_config=resolved_server_config,
            db=db,
        )
        self._enforce_declared_tool_admission(
            connector_id=connector_id,
            connector_config=connector_config,
            discovered_tools=discovered_tools,
        )
        if not discovered_tools:
            if resolved_server_config.get('transport') == 'stdio':
                raise ValueError('Local MCP discovery did not return any tools; connector registration was not completed')
            raise NoConnectorToolsDiscoveredError("MCP discovery did not return any tools")

        # Unlike browsing a catalog, a successful registration promises usable names.
        # Validate the whole batch before projection can silently skip a descriptor.
        for tool in discovered_tools:
            name = tool.get("name") if isinstance(tool, dict) else None
            if not isinstance(name, str) or not name or name != name.strip():
                raise ValueError("MCP discovery returned an invalid tool name")

        if await self._reconcile_declared_legacy_projection(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=template_server_config,
            discovered_tools=discovered_tools,
            crud_user_tools=crud_user_tools,
            user_tool_update_cls=UserToolUpdate,
        ):
            return

        for tool_info in discovered_tools:
            await self._upsert_registered_tool(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                connector_config=connector_config,
                server_config=template_server_config,
                tool_info=tool_info,
                crud_user_tools=crud_user_tools,
                user_tool_update_cls=UserToolUpdate,
            )

    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """커넥터가 제공하는 도구 목록 조회."""
        from kait_os_main.crud.user import crud_user_tools
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        from ...registry import connector_registry

        if connector_registry.is_user_defined(connector_id):
            connector_config = await self._extract_user_defined_connector_config(db, user_id, connector_id)
            resolved_server_config = await self._build_mcp_server_config(
                connector_id,
                connector_config,
                user_id=user_id,
                db=db,
                resolve_secrets=True,
            )
        else:
            connector_config = await self._prepare_runtime_connector_config(
                connector_id,
                connector_config=cast(dict[str, Any], clone_json_value(config)),
                user_id=user_id,
                db=db,
            )
            resolved_server_config = await self._build_mcp_server_config(
                connector_id,
                connector_config,
                user_id=user_id,
                db=db,
                resolve_secrets=True,
            )

        manager = get_user_mcp_manager()
        tools = await manager.discover_tools(
            user_id=str(user_id),
            server_name=connector_id,
            server_config=resolved_server_config,
            db=db,
        )
        self._enforce_declared_tool_admission(
            connector_id=connector_id,
            connector_config=connector_config,
            discovered_tools=tools,
        )
        existing_tools = await crud_user_tools.get_user_tools(db=db, user_id=user_id, connector_id=connector_id)

        existing_original_map = self._build_existing_original_map(existing_tools)
        summaries: list[dict[str, Any]] = []
        for info in tools:
            original_name = info.get("name")
            existing_tool = existing_original_map.get(original_name)
            summaries.append(
                {
                    # Provider-native/display MCP name.
                    "name": original_name,
                    # Canonical UTCP/UserTool name. This is the value processor/node
                    # allowed_tools should bind when the tool is already registered.
                    "toolName": existing_tool.name if existing_tool else None,
                    "canonicalName": existing_tool.name if existing_tool else None,
                    "utcpName": existing_tool.name if existing_tool else None,
                    "description": info.get("description"),
                    "inputSchema": info.get("inputSchema"),
                    "registered": existing_tool is not None,
                    "tool_id": str(existing_tool.tool_id) if existing_tool else None,
                    "definition_hash": get_definition_hash(existing_tool.definition) if existing_tool else None,
                    "sync_status": "registered" if existing_tool else "unregistered",
                    "raw": info,
                }
            )
        return summaries

    async def register_single_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        from kait_os_main.crud.user import crud_user_tools
        from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

        from ...registry import connector_registry

        if connector_registry.is_user_defined(connector_id):
            connector_config = await self._extract_user_defined_connector_config(db, user_id, connector_id)
        else:
            connector_config = cast(dict[str, Any], clone_json_value(config))

        connector_config = await self._prepare_runtime_connector_config(
            connector_id,
            connector_config=connector_config,
            user_id=user_id,
            db=db,
        )

        resolved_server_config = await self._build_mcp_server_config(
            connector_id,
            connector_config,
            user_id=user_id,
            db=db,
            resolve_secrets=True,
        )
        template_server_config = await self._build_mcp_server_config(
            connector_id,
            connector_config,
            user_id=user_id,
            db=db,
            resolve_secrets=False,
        )

        manager = get_user_mcp_manager()
        discovered_tools = await manager.discover_tools(
            user_id=str(user_id),
            server_name=connector_id,
            server_config=resolved_server_config,
            db=db,
        )
        self._enforce_declared_tool_admission(
            connector_id=connector_id,
            connector_config=connector_config,
            discovered_tools=discovered_tools,
        )

        target_tool_info = next((item for item in discovered_tools if item.get("name") == tool_name), None)
        if not target_tool_info:
            raise ValueError(f"Tool '{tool_name}' was not found on the MCP server")

        existing_tools = await crud_user_tools.get_user_tools(db=db, user_id=user_id, connector_id=connector_id)
        existing_map = self._build_existing_original_map(existing_tools)
        existing = existing_map.get(tool_name)

        tool_payload = await self._build_user_tool_payload(
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=template_server_config,
            tool_info=target_tool_info,
        )
        if not tool_payload:
            raise RuntimeError("Failed to build tool definition")

        metadata = tool_payload.definition.setdefault("metadata", {})
        metadata.setdefault("connector_id", connector_id)
        metadata.setdefault("original_tool_name", tool_name)

        if existing:
            return await reconcile_single_existing_tool(
                owner=self,
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                existing=existing,
                tool_payload=tool_payload,
                target_tool_info=target_tool_info,
                template_server_config=template_server_config,
                crud_user_tools=crud_user_tools,
            )

        created_tool = await crud_user_tools.create_user_tool(db, user_id, tool_payload)
        return {
            "status": "registered",
            "tool_id": str(created_tool.tool_id),
            "definition_hash": get_definition_hash(tool_payload.definition),
        }

    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        from kait_os_main.crud.user import crud_user_tools

        existing_tools = await crud_user_tools.get_user_tools(db=db, user_id=user_id, connector_id=connector_id)
        existing_map = self._build_existing_original_map(existing_tools)
        target_tool = existing_map.get(tool_name)
        if not target_tool:
            raise ValueError(f"Registered tool '{tool_name}' not found")

        removal_status = classify_removal_target(
            existing=target_tool,
            connector_id=connector_id,
            connector_type="mcp",
            original_tool_name=tool_name,
        )
        if removal_status == SYNC_CONFLICT:
            raise ValueError(f"Registered tool '{tool_name}' does not belong to connector '{connector_id}'")

        await crud_user_tools.delete_user_tool(db, user_id, target_tool.tool_id)
        return {
            "status": removal_status,
            "tool_id": str(target_tool.tool_id),
            "definition_hash": get_definition_hash(target_tool.definition),
        }

    async def _extract_user_defined_connector_config(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any]:
        from kait_os_main.crud.user import crud_user_connector, crud_user_tools

        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        connector_config = connector.config if connector and isinstance(connector.config, dict) else {}
        server_config = connector_config.get("server_config")
        if isinstance(server_config, dict):
            display_name = (connector.display_name if connector else None) or connector_id
            return {
                "connector_type": "mcp",
                "display_name": display_name,
                "mcp_server_config": normalize_mcp_server_config(server_config),
            }

        existing_tools = await crud_user_tools.get_user_tools(db=db, user_id=user_id, connector_id=connector_id)
        if not existing_tools:
            raise ValueError(f"User-defined connector '{connector_id}' has no existing tools")

        first_tool = existing_tools[0]
        tool_provider = (first_tool.definition or {}).get("tool_provider", {})
        mcp_servers = tool_provider.get("config", {}).get("mcpServers", {})
        server_config = mcp_servers.get(connector_id)
        if not server_config:
            raise ValueError(f"Could not extract server_config for connector '{connector_id}'")

        display_name = (first_tool.definition or {}).get("metadata", {}).get("connector_display_name", connector_id)
        return {
            "connector_type": "mcp",
            "display_name": display_name,
            "mcp_server_config": normalize_mcp_server_config(server_config),
        }

    @staticmethod
    def _build_existing_original_map(existing_tools: list[Any]) -> dict[str, Any]:
        existing_map: dict[str, Any] = {}
        for tool in existing_tools:
            metadata = (tool.definition or {}).get("metadata", {})
            original_name = metadata.get("original_tool_name") or tool.name
            existing_map[original_name] = tool
        return existing_map

    _extract_mcp_app_metadata = staticmethod(extract_mcp_app_metadata)

    async def _upsert_registered_tool(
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
    ) -> None:
        normalized_server_config = normalize_mcp_server_config(server_config)
        tool_payload = await self._build_user_tool_payload(
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=normalized_server_config,
            tool_info=tool_info,
        )
        if not tool_payload:
            raise ValueError("MCP tool could not be projected for registration")

        existing = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_payload.name)
        if not existing:
            await crud_user_tools.create_user_tool(db, user_id, tool_payload)
            return

        classification = classify_existing_tool(
            existing=existing,
            connector_id=connector_id,
            desired_definition=tool_payload.definition,
        )
        if classification == SYNC_CONFLICT:
            raise ValueError(
                f"Tool '{tool_payload.name}' already exists and is not owned by connector '{connector_id}'"
            )

        resource_uri, visibility = self._extract_mcp_app_metadata(tool_info)
        existing_def, desired_description, desired_output_type, needs_update = build_registered_tool_update(
            existing=existing,
            connector_id=connector_id,
            normalized_server_config=normalized_server_config,
            tool_info=tool_info,
            tool_payload=tool_payload,
            resource_uri=resource_uri,
            visibility=visibility,
        )

        if needs_update:
            await crud_user_tools.update_user_tool(
                db,
                user_id,
                existing.tool_id,
                user_tool_update_cls(
                    definition=existing_def,
                    description=desired_description,
                    output_type=desired_output_type,
                ),
            )
            logger.info(
                "Updated tool '%s' connector_id=%s, target_tool_name=%s",
                tool_payload.name,
                connector_id,
                tool_info.get("name"),
            )

    async def _build_user_tool_payload(
        self,
        connector_id: str,
        connector_config: dict[str, Any],
        server_config: dict[str, Any],
        tool_info: dict[str, Any],
    ) -> UserToolCreate | None:
        return build_mcp_user_tool_payload(
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=server_config,
            tool_info=tool_info,
        )
