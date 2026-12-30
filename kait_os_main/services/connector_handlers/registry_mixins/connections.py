from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.crud.user import crud_user_connector, crud_user_tools
from kait_os_main.services.connector_auth_runtime import (
    get_connector_auth_capability,
    get_connector_availability,
    normalize_connector_auth_mode,
    normalize_connector_status,
)

logger = logging.getLogger(__name__)


class ConnectorConnectionMixin:
    """활성 커넥터 집계/연결 상태 관리 책임."""

    async def list_active(
        self,
        db: AsyncSession,
        user_id: UUID,
    ) -> list[dict[str, Any]]:
        """활성화된(토큰 있는) 커넥터 목록"""
        manifest = self._load_manifest()
        active: list[dict[str, Any]] = []
        seen: set[str] = set()

        user_connectors = await crud_user_connector.get_user_connectors(db, user_id)
        for conn in user_connectors:
            connector_id = conn.connector_id
            seen.add(connector_id)
            active.append(self._serialize_active_connector(conn, connector_id, manifest))

        oauth_tokens = await self._get_oauth_token_map_deprecated(db, user_id)
        self._append_deprecated_manifest_connectors(active, seen, manifest, oauth_tokens)

        user_tools = await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True)
        active.extend(self._collect_custom_connectors_from_tools(user_tools, seen))

        self._append_implicitly_connected_manifest_connectors(active, seen, manifest)
        from kait_os_main.services.tools.local_mcp_approval import project_local_connector
        for entry in active:
            if entry.get("connector_type") == "mcp":
                await project_local_connector(entry, db, user_id, entry["id"])
        return active

    def _serialize_active_connector(
        self,
        connector,
        connector_id: str,
        manifest: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        is_connected = connector.status == "connected"
        cfg = manifest.get(connector_id)
        if cfg:
            serialized = self._serialize_connector(
                connector_id,
                cfg,
                is_connected=is_connected,
                is_ready=self._is_connector_ready(cfg, connector_id),
                status=connector.status,
                status_message=connector.status_message,
                expires_at=connector.expires_at.isoformat() if connector.expires_at else None,
            )
            serialized["connector_instance_id"] = str(connector.connector_instance_id)
            selected_auth_mode = None
            if isinstance(connector.config, dict):
                selected_auth_mode = connector.config.get("selected_auth_mode") or connector.config.get("auth_type")
            serialized["selected_auth_mode"] = normalize_connector_auth_mode(
                selected_auth_mode or serialized.get("auth_mode"),
                connector.connector_type,
            )
            return serialized

        stored_auth_type = None
        if isinstance(connector.config, dict):
            stored_auth_type = connector.config.get("auth_type")
        auth_type = stored_auth_type or "oauth2"
        fallback_definition = {
            "auth_type": auth_type,
            "connector_type": connector.connector_type,
            "is_ready": True,
        }
        auth_capability = get_connector_auth_capability(
            fallback_definition,
            connector_type=connector.connector_type,
        )
        auth_mode = auth_capability.primary_mode
        normalized_status = normalize_connector_status(
            connector.status,
            is_connected=is_connected,
            is_ready=True,
            auth_mode=auth_mode,
        )
        return {
            "id": connector_id,
            "definition_id": connector_id,
            "connector_instance_id": str(connector.connector_instance_id),
            "display_name": connector.display_name,
            "description": connector.description,
            "icon_url": connector.icon_url,
            "connector_type": connector.connector_type,
            "auth_type": auth_type,
            "auth_mode": auth_mode,
            "selected_auth_mode": auth_mode,
            "auth_capability": auth_capability.to_dict(),
            "availability": get_connector_availability(fallback_definition).to_dict(),
            "available_auth_modes": list(auth_capability.supported_modes),
            "is_connected": is_connected,
            "is_ready": True,
            "is_custom": self.is_user_defined(connector_id),
            "status": normalized_status,
            "status_message": connector.status_message,
            "expires_at": connector.expires_at.isoformat() if connector.expires_at else None,
            "readiness": {
                "ready": True,
                "stage": "ready",
                "checks": {
                    "catalog": "not_checked",
                    "configuration": "passed",
                    "auth": "passed" if is_connected else "not_checked",
                    "runtime": "not_checked",
                    "tools": "not_checked",
                    "provider": "not_checked",
                },
                "next_actions": [],
                "warnings": [],
            },
        }

    def _append_deprecated_manifest_connectors(
        self,
        active: list[dict[str, Any]],
        seen: set[str],
        manifest: dict[str, dict[str, Any]],
        oauth_tokens: dict[str, Any],
    ) -> None:
        for connector_id in oauth_tokens:
            if connector_id in seen:
                continue

            cfg = manifest.get(connector_id)
            if cfg:
                active.append(
                    self._serialize_connector(
                        connector_id,
                        cfg,
                        is_connected=True,
                        is_ready=self._is_connector_ready(cfg, connector_id),
                    )
                )
                seen.add(connector_id)

    def _collect_custom_connectors_from_tools(
        self,
        user_tools: list[Any],
        seen: set[str],
    ) -> list[dict[str, Any]]:
        custom: dict[str, dict[str, Any]] = {}

        for tool in user_tools:
            definition = tool.definition or {}
            metadata = definition.get("metadata") or {}
            connector_id = metadata.get("connector_id")

            if not connector_id or connector_id in seen or not metadata.get("custom_connector"):
                continue

            auth_type = metadata.get("auth_type", "none")
            fallback_definition = {
                "auth_type": auth_type,
                "connector_type": "mcp",
                "is_ready": True,
            }
            auth_capability = get_connector_auth_capability(fallback_definition, connector_type="mcp")
            auth_mode = auth_capability.primary_mode
            custom.setdefault(
                connector_id,
                {
                    "id": connector_id,
                    "definition_id": connector_id,
                    # Legacy tool-only reconstruction has no durable UserConnector row.
                    "connector_instance_id": None,
                    "display_name": metadata.get("connector_display_name") or connector_id.replace("-", " ").title(),
                    "description": metadata.get("connector_description"),
                    "icon_url": metadata.get("connector_icon_url"),
                    "connector_type": "mcp",
                    "auth_type": auth_type,
                    "auth_mode": auth_mode,
                    "selected_auth_mode": auth_mode,
                    "auth_capability": auth_capability.to_dict(),
                    "availability": get_connector_availability(fallback_definition).to_dict(),
                    "available_auth_modes": list(auth_capability.supported_modes),
                    "mcp_server_url": metadata.get("mcp_server_url"),
                    "is_connected": True,
                    "is_ready": True,
                    "is_custom": True,
                    "status": "connected",
                    "status_message": None,
                },
            )

        return list(custom.values())

    def _append_implicitly_connected_manifest_connectors(
        self,
        active: list[dict[str, Any]],
        seen: set[str],
        manifest: dict[str, dict[str, Any]],
    ) -> None:
        """Append definitions that require no per-user auth binding."""
        for connector_id, cfg in manifest.items():
            if connector_id in seen:
                continue

            connector_type = cfg.get("connector_type")
            auth_mode = normalize_connector_auth_mode(cfg.get("auth_type"), connector_type)
            is_implicit = connector_type == "native" or auth_mode == "none"
            if is_implicit and self._is_connector_ready(cfg, connector_id):
                active.append(
                    self._serialize_connector(
                        connector_id,
                        cfg,
                        is_connected=True,
                        is_ready=True,
                    )
                )
                seen.add(connector_id)

    async def disconnect(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any]:
        """Disconnect canonical auth state and connector-owned tools in one commit."""
        from kait_os_main.services.connector_handlers.tool_reconcile import (
            SYNC_CONFLICT,
            classify_removal_target,
        )

        removed_tools: list[str] = []
        connector_config = self.get_config_safe(connector_id) or {}
        expected_connector_type = str(connector_config.get("connector_type") or "").strip() or None
        user_tools = await crud_user_tools.get_user_tools(db, user_id=user_id, is_active=True)
        candidates = []

        logger.info(
            "disconnect: Looking for tools with connector_id='%s', found %d total tools",
            connector_id,
            len(user_tools),
        )
        for tool in user_tools:
            definition = tool.definition if isinstance(tool.definition, dict) else {}
            metadata = definition.get("metadata") if isinstance(definition, dict) else {}
            tool_connector_id = metadata.get("connector_id") if isinstance(metadata, dict) else None
            if tool_connector_id != connector_id:
                continue

            removal_status = classify_removal_target(
                existing=tool,
                connector_id=connector_id,
                connector_type=expected_connector_type,
            )
            if removal_status == SYNC_CONFLICT:
                raise ValueError(
                    f"Registered tool '{tool.name}' does not have valid connector provenance for '{connector_id}'"
                )
            candidates.append(tool)

        runtime_connector_type = expected_connector_type
        if runtime_connector_type is None and self.is_user_defined(connector_id):
            runtime_connector_type = "mcp"

        # Runtime closure precedes credential/tool mutation. A failed close must
        # retain both the tracked process handle and canonical auth state so the
        # disconnect can be retried safely instead of orphaning a live process.
        if runtime_connector_type == "mcp":
            from kait_os_main.tools.handlers.mcp.user_mcp_handler import get_user_mcp_manager

            mcp_manager = get_user_mcp_manager()
            await mcp_manager.close_server_process(str(user_id), connector_id)

        auth_removed = await self.remove_token(db, user_id, connector_id, commit=False)
        for tool in candidates:
            await crud_user_tools.delete_user_tool(db, user_id, tool.tool_id)
            removed_tools.append(str(tool.tool_id))
            logger.info("disconnect: Deleted tool '%s' (id=%s)", tool.name, tool.tool_id)

        if auth_removed or removed_tools:
            await db.commit()
            self.increment_epoch()

        return {
            "removed_tokens": [connector_id] if auth_removed else [],
            "removed_tools": removed_tools,
        }

    async def is_connected(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> bool:
        """커넥터가 현재 사용 가능한 연결 상태인지 확인."""
        if self.is_user_defined(connector_id):
            connector = await crud_user_connector.get_connector(db, user_id, connector_id)
            if connector:
                return connector.status == "connected"
            user_tools = await crud_user_tools.get_user_tools(db, user_id=user_id, connector_id=connector_id)
            return len(user_tools) > 0

        config = self.get_config_safe(connector_id)
        if config:
            connector_type = config.get("connector_type")
            auth_mode = normalize_connector_auth_mode(config.get("auth_type"), connector_type)
            if auth_mode == "none":
                return self._is_connector_ready(config, connector_id)

        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        if connector:
            return connector.status == "connected"

        token = await self._get_oauth_token_map_deprecated(db, user_id)
        return connector_id in token

    async def get_connector_status(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """커넥터 상태 조회"""
        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        if not connector:
            return None

        manifest_config = self.get_config_safe(connector_id) or {}
        selected_auth_type = None
        if isinstance(connector.config, dict):
            selected_auth_type = connector.config.get("selected_auth_mode") or connector.config.get("auth_type")
        auth_type = selected_auth_type or manifest_config.get("auth_type")
        auth_mode = normalize_connector_auth_mode(auth_type, connector.connector_type)
        normalized_status = normalize_connector_status(
            connector.status,
            is_connected=connector.status == "connected",
            is_ready=True,
            auth_mode=auth_mode,
        )

        return {
            "connector_id": connector_id,
            "auth_mode": auth_mode,
            "selected_auth_mode": auth_mode,
            "status": normalized_status,
            "status_raw": connector.status,
            "status_message": connector.status_message,
            "expires_at": connector.expires_at.isoformat() if connector.expires_at else None,
            "last_used_at": connector.last_used_at.isoformat() if connector.last_used_at else None,
            "is_expired": connector.is_token_expired(),
            "is_expiring_soon": connector.is_token_expiring_soon(),
        }

    async def get_connector_config(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
    ) -> dict[str, Any] | None:
        """
        커넥터 설정 조회

        - manifest 커넥터: manifest.json에서 조회
        - 사용자 정의 커넥터: user_connectors row를 owner로 조회
        """
        manifest_config = self.get_config_safe(connector_id)
        if manifest_config and manifest_config.get("mcp_server_config"):
            return normalize_mcp_server_config(manifest_config.get("mcp_server_config"))

        connector = await crud_user_connector.get_connector(db, user_id, connector_id)
        if connector and isinstance(connector.config, dict):
            server_config = connector.config.get("server_config")
            if isinstance(server_config, dict):
                return normalize_mcp_server_config(server_config)

        user_tools = await crud_user_tools.get_user_tools(db, user_id=user_id, connector_id=connector_id)
        if not user_tools:
            return None

        first_tool = user_tools[0]
        definition = first_tool.definition or {}
        tool_provider = definition.get("tool_provider", {})
        mcp_servers = tool_provider.get("config", {}).get("mcpServers", {})
        if mcp_servers:
            if connector_id in mcp_servers:
                return normalize_mcp_server_config(mcp_servers[connector_id])
            for _, config in mcp_servers.items():
                return normalize_mcp_server_config(config)

        return None
