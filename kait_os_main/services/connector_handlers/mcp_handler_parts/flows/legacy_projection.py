"""Fail-closed adoption of manifest-declared legacy MCP projections."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from kait_os_main.core.mcp import normalize_mcp_server_config
from kait_os_main.services.connector_handlers.tool_reconcile import get_connector_provenance

from .tool_sync import build_registered_tool_update

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class MCPLegacyProjectionMixin:
    @staticmethod
    def _declared_legacy_projection_migration(
        *,
        connector_id: str,
        connector_config: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Parse the opt-in exact legacy projection fingerprint declared by a manifest."""
        metadata = connector_config.get("metadata")
        if not isinstance(metadata, Mapping):
            return None
        raw_contract = metadata.get("legacy_projection_migration")
        if raw_contract is None:
            return None
        if not isinstance(raw_contract, Mapping):
            raise ValueError("MCP legacy projection migration contract must be an object")
        if raw_contract.get("contract_version") != 1:
            raise ValueError("Unsupported MCP legacy projection migration contract version")

        expected_tool_count = raw_contract.get("expected_tool_count")
        if (
            isinstance(expected_tool_count, bool)
            or not isinstance(expected_tool_count, int)
            or expected_tool_count <= 0
        ):
            raise ValueError("MCP legacy projection migration expected_tool_count must be a positive integer")

        source = raw_contract.get("source")
        provider_type = raw_contract.get("provider_type")
        server_name = raw_contract.get("server_name")
        if not all(isinstance(value, str) and value.strip() for value in (source, provider_type, server_name)):
            raise ValueError("MCP legacy projection migration source/provider_type/server_name must be non-empty")
        if server_name != connector_id:
            raise ValueError("MCP legacy projection migration server_name must equal connector_id")

        raw_stdio_server = raw_contract.get("stdio_server")
        if not isinstance(raw_stdio_server, Mapping):
            raise ValueError("MCP legacy projection migration stdio_server must be an object")
        if raw_stdio_server.get("transport") != "stdio":
            raise ValueError("MCP legacy projection migration supports only an exact stdio fingerprint")
        command = raw_stdio_server.get("command")
        args = raw_stdio_server.get("args")
        env_placeholders = raw_stdio_server.get("env_placeholders")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("MCP legacy projection migration stdio command must be non-empty")
        if not isinstance(args, list) or any(not isinstance(item, str) or not item for item in args):
            raise ValueError("MCP legacy projection migration stdio args must be a string list")
        if (
            not isinstance(env_placeholders, list)
            or not env_placeholders
            or any(not isinstance(item, str) or not item for item in env_placeholders)
            or len(set(env_placeholders)) != len(env_placeholders)
        ):
            raise ValueError("MCP legacy projection migration env_placeholders must be a unique string list")

        expected_server_config = normalize_mcp_server_config(
            {
                "transport": "stdio",
                "command": command,
                "args": args,
                "env": {key: f"${{{key}}}" for key in env_placeholders},
            }
        )
        return {
            "expected_tool_count": expected_tool_count,
            "source": source,
            "provider_type": provider_type,
            "server_name": server_name,
            "server_config": expected_server_config,
        }

    @staticmethod
    def _validate_legacy_projection_cohort(
        *,
        connector_id: str,
        migration_contract: dict[str, Any],
        existing_tools: list[Any],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Validate the whole legacy cohort before authorizing any adoption mutation."""
        expected_count = migration_contract["expected_tool_count"]
        if len(existing_tools) != expected_count:
            raise ValueError(
                f"Legacy MCP projection migration rejected for connector '{connector_id}': "
                f"expected {expected_count} tools, found {len(existing_tools)}"
            )

        from ...registry import connector_registry

        tools_by_name: dict[str, Any] = {}
        original_name_by_tool_name: dict[str, str] = {}
        seen_original_names: set[str] = set()
        violations: list[str] = []
        for tool in existing_tools:
            tool_name = getattr(tool, "name", None)
            definition = getattr(tool, "definition", None)
            if not isinstance(tool_name, str) or not tool_name or not isinstance(definition, Mapping):
                violations.append(f"{tool_name!r}:invalid_tool_shape")
                continue

            metadata = definition.get("metadata")
            provider = definition.get("tool_provider")
            provider_config = provider.get("config") if isinstance(provider, Mapping) else None
            mcp_servers = provider_config.get("mcpServers") if isinstance(provider_config, Mapping) else None
            target_tool_name = provider_config.get("target_tool_name") if isinstance(provider_config, Mapping) else None
            original_tool_name = metadata.get("original_tool_name") if isinstance(metadata, Mapping) else None

            reasons: list[str] = []
            if tool_name in tools_by_name:
                reasons.append("duplicate_tool_name")
            if not isinstance(metadata, Mapping):
                reasons.append("metadata_missing")
            else:
                if "connector_provenance" in metadata or get_connector_provenance(dict(definition)) is not None:
                    reasons.append("provenance_present")
                if metadata.get("connector_id") != connector_id:
                    reasons.append("connector_id_mismatch")
                if metadata.get("source") != migration_contract["source"]:
                    reasons.append("source_mismatch")
                if metadata.get("auto_generated") is not True:
                    reasons.append("auto_generated_mismatch")
            if not isinstance(original_tool_name, str) or not original_tool_name:
                reasons.append("original_tool_name_missing")
            elif original_tool_name in seen_original_names:
                reasons.append("duplicate_original_tool_name")

            if not isinstance(provider, Mapping) or provider.get("provider_type") != migration_contract["provider_type"]:
                reasons.append("provider_type_mismatch")
            if not isinstance(mcp_servers, Mapping) or set(mcp_servers) != {migration_contract["server_name"]}:
                reasons.append("mcp_server_set_mismatch")
            else:
                raw_server_config = mcp_servers.get(migration_contract["server_name"])
                try:
                    normalized_server_config = normalize_mcp_server_config(
                        raw_server_config if isinstance(raw_server_config, Mapping) else None
                    )
                except ValueError:
                    normalized_server_config = {}
                if normalized_server_config != migration_contract["server_config"]:
                    reasons.append("stdio_server_fingerprint_mismatch")

            if isinstance(original_tool_name, str) and original_tool_name:
                if target_tool_name != original_tool_name:
                    reasons.append("target_original_name_mismatch")
                expected_generated_name = (
                    f"{connector_id.replace('-', '_')}_{connector_registry.sanitize_tool_name(original_tool_name)}".lower()
                )
                if tool_name != expected_generated_name or definition.get("name") != tool_name:
                    reasons.append("generated_name_mismatch")

            if reasons:
                violations.append(f"{tool_name}:{','.join(reasons)}")
                continue
            tools_by_name[tool_name] = tool
            original_name_by_tool_name[tool_name] = original_tool_name
            seen_original_names.add(original_tool_name)

        if violations or len(tools_by_name) != expected_count:
            raise ValueError(
                f"Legacy MCP projection migration rejected for connector '{connector_id}': "
                f"cohort fingerprint mismatch ({'; '.join(violations)})"
            )
        return tools_by_name, original_name_by_tool_name

    async def _reconcile_declared_legacy_projection(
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
    ) -> bool:
        """Atomically adopt only a manifest-declared exact legacy cohort."""
        migration_contract = self._declared_legacy_projection_migration(
            connector_id=connector_id,
            connector_config=connector_config,
        )
        if migration_contract is None:
            return False

        existing_tools = await crud_user_tools.get_user_tools(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            is_active=None,
        )
        if not existing_tools:
            return False

        provenance_presence = [
            get_connector_provenance(
                tool.definition if isinstance(getattr(tool, "definition", None), dict) else {}
            )
            is not None
            for tool in existing_tools
        ]
        if all(provenance_presence):
            return False
        if any(provenance_presence):
            raise ValueError(
                f"Legacy MCP projection migration rejected for connector '{connector_id}': mixed provenance cohort"
            )

        legacy_by_name, legacy_original_by_name = self._validate_legacy_projection_cohort(
            connector_id=connector_id,
            migration_contract=migration_contract,
            existing_tools=existing_tools,
        )
        normalized_server_config, desired_entries, desired_names = await self._prepare_legacy_projection_entries(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            connector_config=connector_config,
            server_config=server_config,
            discovered_tools=discovered_tools,
            existing_tools=existing_tools,
            legacy_by_name=legacy_by_name,
            legacy_original_by_name=legacy_original_by_name,
            crud_user_tools=crud_user_tools,
        )
        await self._apply_legacy_projection_entries(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            normalized_server_config=normalized_server_config,
            desired_entries=desired_entries,
            desired_names=desired_names,
            legacy_by_name=legacy_by_name,
            crud_user_tools=crud_user_tools,
            user_tool_update_cls=user_tool_update_cls,
        )
        return True

    async def _prepare_legacy_projection_entries(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        connector_config: dict[str, Any],
        server_config: dict[str, Any],
        discovered_tools: list[dict[str, Any]],
        existing_tools: list[Any],
        legacy_by_name: dict[str, Any],
        legacy_original_by_name: dict[str, str],
        crud_user_tools: Any,
    ) -> tuple[dict[str, Any], list[tuple[dict[str, Any], Any]], set[str]]:
        normalized_server_config = normalize_mcp_server_config(server_config)
        desired_entries: list[tuple[dict[str, Any], Any]] = []
        desired_names: set[str] = set()
        desired_original_names: set[str] = set()
        legacy_tool_ids = {str(tool.tool_id) for tool in existing_tools}
        for tool_info in discovered_tools:
            tool_payload = await self._build_user_tool_payload(
                connector_id=connector_id,
                connector_config=connector_config,
                server_config=normalized_server_config,
                tool_info=tool_info,
            )
            if not tool_payload:
                raise ValueError(
                    f"Legacy MCP projection migration rejected for connector '{connector_id}': invalid discovered tool"
                )
            original_name = tool_info.get("name")
            if not isinstance(original_name, str) or not original_name:
                raise ValueError(
                    f"Legacy MCP projection migration rejected for connector '{connector_id}': unnamed discovered tool"
                )
            if tool_payload.name in desired_names or original_name in desired_original_names:
                raise ValueError(
                    f"Legacy MCP projection migration rejected for connector '{connector_id}': duplicate discovered tool"
                )

            retained = legacy_by_name.get(tool_payload.name)
            if retained is not None and legacy_original_by_name[tool_payload.name] != original_name:
                raise ValueError(
                    f"Legacy MCP projection migration rejected for connector '{connector_id}': canonical name collision"
                )
            collision = await crud_user_tools.get_user_tool_by_name(db, user_id, tool_payload.name)
            if collision is not None and str(collision.tool_id) not in legacy_tool_ids:
                raise ValueError(
                    f"Legacy MCP projection migration rejected for connector '{connector_id}': "
                    f"tool name '{tool_payload.name}' is owned outside the legacy cohort"
                )

            desired_entries.append((tool_info, tool_payload))
            desired_names.add(tool_payload.name)
            desired_original_names.add(original_name)
        return normalized_server_config, desired_entries, desired_names

    async def _apply_legacy_projection_entries(
        self,
        *,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        normalized_server_config: dict[str, Any],
        desired_entries: list[tuple[dict[str, Any], Any]],
        desired_names: set[str],
        legacy_by_name: dict[str, Any],
        crud_user_tools: Any,
        user_tool_update_cls: Any,
    ) -> None:
        updated_count = 0
        created_count = 0
        for tool_info, tool_payload in desired_entries:
            existing = legacy_by_name.get(tool_payload.name)
            if existing is None:
                await crud_user_tools.create_user_tool(db, user_id, tool_payload)
                created_count += 1
                continue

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
            if not needs_update:
                raise RuntimeError(
                    f"Legacy MCP projection migration for connector '{connector_id}' produced no adoption update"
                )
            updated = await crud_user_tools.update_user_tool(
                db,
                user_id,
                existing.tool_id,
                user_tool_update_cls(
                    definition=existing_def,
                    description=desired_description,
                    output_type=desired_output_type,
                ),
            )
            if updated is None:
                raise RuntimeError(
                    f"Legacy MCP projection migration lost retained tool '{tool_payload.name}' before update"
                )
            updated_count += 1

        stale_tools = [tool for name, tool in legacy_by_name.items() if name not in desired_names]
        for stale_tool in stale_tools:
            if not await crud_user_tools.delete_user_tool(db, user_id, stale_tool.tool_id):
                raise RuntimeError(
                    f"Legacy MCP projection migration lost stale tool '{stale_tool.name}' before removal"
                )

        logger.info(
            "Migrated exact legacy MCP projection connector_id=%s updated=%s created=%s removed=%s",
            connector_id,
            updated_count,
            created_count,
            len(stale_tools),
        )
