"""Allowed tools reconciliation helpers.

Processor.allowed_tools와 실제 실행 가능한 도구 집합 사이의 정합성을
한 곳에서 계산하기 위한 유틸리티 모듈.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.tools.allowed_tools import (
    is_tool_name_allowed as is_tool_name_allowed,
    normalize_allowed_tool_names,
)
from kait_os_main.tools.tool_aliases import coerce_aliases
from kait_os_main.tools.tool_registry_request import build_connector_tool_alias

logger = logging.getLogger(__name__)


def get_all_native_tool_names() -> set[str]:
    """모든 LLM provider native tool 이름 집합 반환."""
    from kait_os_main.services.system.provider_manifest_catalog import (
        list_providers_by_type,
        load_provider_manifest,
    )

    native_tool_names: set[str] = set()
    providers = list_providers_by_type("llm")
    for provider_info in providers:
        provider_name = provider_info.get("provider")
        if not provider_name:
            continue

        manifest = load_provider_manifest(provider_name, "llm")
        if not manifest:
            continue

        native_tools = manifest.get("native_tools", [])
        for tool in native_tools:
            if not isinstance(tool, dict):
                continue

            tool_type = str(tool.get("type") or "").strip()
            if tool_type:
                native_tool_names.add(tool_type)

            tool_name = str(tool.get("name") or "").strip()
            if tool_name:
                native_tool_names.add(tool_name)
    return native_tool_names


def get_all_system_utcp_tool_names() -> set[str]:
    """현재 런타임 레지스트리 기준 시스템 UTCP 도구 이름 집합 반환."""
    tool_names: set[str] = set()

    try:
        from kait_os_main.tools.tool_registry import get_all_tool_names

        tool_names.update(get_all_tool_names())
    except Exception as exc:
        logger.warning("[AllowedTools] Failed to load system UTCP tools from runtime registry: %s", exc)

    return {name for name in tool_names if isinstance(name, str) and name}


def _normalize_lookup_alias(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    alias = value.strip()
    return alias or None


def _alias_conflicts_with_system_tool(alias: str) -> bool:
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        if alias in (lazy_registry.metadata_registry or {}):
            return True
        resolved = lazy_registry.resolve_tool_name(alias)
        return bool(resolved)
    except Exception:
        return False


def _collect_user_tool_aliases(tool: Any) -> list[str]:
    canonical_name = str(getattr(tool, "name", "") or "").strip()
    definition = getattr(tool, "definition", None) if isinstance(getattr(tool, "definition", None), dict) else {}

    aliases: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        alias = _normalize_lookup_alias(value)
        if not alias or alias == canonical_name or alias in seen:
            return
        seen.add(alias)
        aliases.append(alias)

    if canonical_name.startswith("mcp_"):
        # Legacy MCP converter names used mcp_{server}_{tool}; connector-owned
        # rows now use {server}_{tool}. Keep this lookup-only alias for
        # allowed_tools reconciliation across old DB rows and new UI bindings.
        add(canonical_name.removeprefix("mcp_"))

    for alias in coerce_aliases(definition.get("aliases")) or []:
        add(alias)

    metadata = definition.get("metadata") if isinstance(definition.get("metadata"), dict) else {}
    provider = definition.get("tool_provider") if isinstance(definition.get("tool_provider"), dict) else {}
    provider_config = provider.get("config") if isinstance(provider.get("config"), dict) else {}

    connector_id = metadata.get("connector_id")
    mcp_servers = provider_config.get("mcpServers") if isinstance(provider_config.get("mcpServers"), dict) else {}
    if not connector_id and len(mcp_servers) == 1:
        connector_id = next(iter(mcp_servers.keys()))

    for raw_tool_name in (
        metadata.get("original_tool_name"),
        metadata.get("original_name"),
        provider_config.get("target_tool_name"),
        provider_config.get("tool_name"),
    ):
        add(raw_tool_name)
        add(build_connector_tool_alias(connector_id, raw_tool_name))

    return aliases


async def get_user_tool_alias_map(
    db: AsyncSession,
    user_id: UUID | str | None,
) -> dict[str, str]:
    """Return unique user-tool lookup aliases mapped to canonical UserTool.name."""
    return await get_user_tool_alias_map_from_tools(db=db, user_id=user_id)


async def get_user_tool_alias_map_from_tools(
    *,
    db: AsyncSession,
    user_id: UUID | str | None,
    user_tools: list[Any] | None = None,
) -> dict[str, str]:
    """Build the alias map from an optional already-loaded user tool collection."""
    from kait_os_main.crud.user import crud_user_tools

    parsed_user_id = coerce_uuid(user_id) or user_id
    if not parsed_user_id:
        return {}

    resolved_user_tools = user_tools
    if resolved_user_tools is None:
        resolved_user_tools = await crud_user_tools.get_user_tools(
            db=db,
            user_id=parsed_user_id,
            is_active=True,
        )

    canonical_names = {
        str(getattr(tool, "name", "") or "").strip()
        for tool in resolved_user_tools
        if getattr(tool, "name", None)
    }
    protected_lookup_names = canonical_names | get_all_native_tool_names()
    alias_owners: dict[str, set[str]] = {}
    for tool in resolved_user_tools:
        canonical_name = str(getattr(tool, "name", "") or "").strip()
        if not canonical_name:
            continue
        for alias in _collect_user_tool_aliases(tool):
            if alias in protected_lookup_names or _alias_conflicts_with_system_tool(alias):
                continue
            alias_owners.setdefault(alias, set()).add(canonical_name)

    return {alias: next(iter(owners)) for alias, owners in alias_owners.items() if len(owners) == 1}


async def get_all_available_tool_names(
    db: AsyncSession,
    user_id: UUID | str | None,
    *,
    include_native_tools: bool = True,
) -> set[str]:
    """사용자 관점에서 사용 가능한 전체 도구 집합 반환."""
    available, _alias_map = await get_available_tool_names_and_alias_map(
        db,
        user_id,
        include_native_tools=include_native_tools,
    )
    return available


async def get_available_tool_names_and_alias_map(
    db: AsyncSession,
    user_id: UUID | str | None,
    *,
    include_native_tools: bool = True,
) -> tuple[set[str], dict[str, str]]:
    """Load the available names and user alias map with one user-tool query."""
    from kait_os_main.crud.user import crud_user_tools

    available = get_all_system_utcp_tool_names()
    if include_native_tools:
        available.update(get_all_native_tool_names())

    parsed_user_id = coerce_uuid(user_id) or user_id
    if not parsed_user_id:
        return available, {}

    user_tools = list(
        await crud_user_tools.get_user_tools(
            db=db,
            user_id=parsed_user_id,
            is_active=True,
        )
    )
    available.update({str(tool.name).strip() for tool in user_tools if getattr(tool, "name", None)})
    alias_map = await get_user_tool_alias_map_from_tools(
        db=db,
        user_id=parsed_user_id,
        user_tools=user_tools,
    )
    return {name for name in available if name}, alias_map


async def split_valid_invalid_allowed_tools(
    allowed_tools: list[str] | None,
    *,
    db: AsyncSession,
    user_id: UUID | str | None,
    available_tool_names: set[str] | None = None,
    user_tool_alias_map: dict[str, str] | None = None,
    include_native_tools: bool = True,
) -> tuple[list[str], list[str]]:
    """allowed_tools를 (valid, invalid)로 분리하고 사용자 도구 alias를 canonical name으로 수렴."""
    normalized = normalize_allowed_tool_names(allowed_tools)
    if not normalized:
        return [], []

    available = available_tool_names
    if available is None:
        available = await get_all_available_tool_names(
            db,
            user_id,
            include_native_tools=include_native_tools,
        )

    alias_map = user_tool_alias_map
    if alias_map is None:
        alias_map = await get_user_tool_alias_map(db, user_id)
    canonicalized: list[str] = []
    original_by_canonical: dict[str, str] = {}
    seen: set[str] = set()
    for requested_name in normalized:
        canonical_name = alias_map.get(requested_name, requested_name)
        if canonical_name in seen:
            continue
        seen.add(canonical_name)
        canonicalized.append(canonical_name)
        original_by_canonical.setdefault(canonical_name, requested_name)

    valid_tools = [name for name in canonicalized if name in available]
    invalid_tools = [original_by_canonical.get(name, name) for name in canonicalized if name not in available]
    return valid_tools, invalid_tools


async def reconcile_processor_allowed_tools(
    *,
    db: AsyncSession,
    processor: Any,
    user_id: UUID | str | None = None,
    available_tool_names: set[str] | None = None,
    user_tool_alias_map: dict[str, str] | None = None,
    commit: bool = False,
    apply_changes: bool = True,
    include_native_tools: bool = True,
    skip_availability_scan: bool = False,
) -> dict[str, Any]:
    """
    단일 processor.allowed_tools를 정합성 기준으로 정리하고 선택적으로 영속화.

    Returns:
        {
          "valid_tools": list[str],
          "removed_tools": list[str],
          "changed": bool,
        }
    """
    raw_tools = list(getattr(processor, "allowed_tools", []) or [])
    current_tools = normalize_allowed_tool_names(raw_tools)
    if not current_tools and not raw_tools:
        return {"valid_tools": [], "removed_tools": [], "changed": False}

    resolved_user_id = user_id
    if resolved_user_id is None:
        resolved_user_id = getattr(processor, "user_id", None)

    # 사용자 스코프를 확정할 수 없는 경우에는 보수적으로 no-op 처리.
    if not resolved_user_id and not skip_availability_scan:
        return {"valid_tools": current_tools, "removed_tools": [], "changed": False}

    if skip_availability_scan:
        valid_tools = current_tools
        removed_tools: list[str] = []
    else:
        valid_tools, removed_tools = await split_valid_invalid_allowed_tools(
            current_tools,
            db=db,
            user_id=resolved_user_id,
            available_tool_names=available_tool_names,
            user_tool_alias_map=user_tool_alias_map,
            include_native_tools=include_native_tools,
        )

    changed = bool(removed_tools) or (valid_tools != raw_tools)
    if changed and apply_changes:
        setattr(processor, "allowed_tools", valid_tools)

        flush_fn = getattr(db, "flush", None)
        if callable(flush_fn):
            await flush_fn()

        if commit:
            commit_fn = getattr(db, "commit", None)
            if callable(commit_fn):
                await commit_fn()

    return {
        "valid_tools": valid_tools,
        "removed_tools": removed_tools,
        "changed": changed,
    }
