# 파일명: tools/user_tool_registry.py
"""
사용자 도구 레지스트리 (요청 스코프 단일 책임).

설계 원칙:
- 시스템 도구 메타데이터는 lazy registry를 SSOT로 사용
- 사용자/커스텀 도구는 요청마다 병합
- 사용자별 장수 캐시(TTL/GC/락) 제거로 상태 복잡도 축소
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.tools.tool_aliases import build_request_scoped_custom_tool_names

logger = logging.getLogger(__name__)


@dataclass
class UserToolMetadata:
    """사용자별 도구 메타데이터."""

    name: str
    description: str
    inputs: dict[str, Any] | None = None
    category: str | None = None
    source: str = "system"  # system, user, custom
    is_active: bool = True
    priority: int = 0

@dataclass
class UserToolRegistry:
    """요청 단위 사용자 도구 집합."""

    user_id: str
    session_id: str | None = None
    tools: dict[str, UserToolMetadata] = field(default_factory=dict)
    loaded_implementations: dict[str, dict[str, Any]] = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)

    def add_tool(self, metadata: UserToolMetadata) -> None:
        self.tools[metadata.name] = metadata

    def get_tool(self, name: str) -> UserToolMetadata | None:
        return self.tools.get(name)

    def has_tool(self, name: str) -> bool:
        return name in self.tools

    def list_tools(self, category: str | None = None) -> list[UserToolMetadata]:
        if category:
            return [t for t in self.tools.values() if t.category == category]
        return list(self.tools.values())

    def get_active_tools(self) -> list[UserToolMetadata]:
        return [t for t in self.tools.values() if t.is_active]

    def load_implementation(self, name: str, implementation: dict[str, Any]) -> None:
        self.loaded_implementations[name] = implementation

    def get_implementation(self, name: str) -> dict[str, Any] | None:
        return self.loaded_implementations.get(name)

    def get_stats(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "session_id": self.session_id,
            "total_tools": len(self.tools),
            "active_tools": len([t for t in self.tools.values() if t.is_active]),
            "loaded_implementations": len(self.loaded_implementations),
            "categories": len(set(t.category for t in self.tools.values() if t.category)),
            "age_seconds": time.monotonic() - self.created_at,
        }


class UserToolRegistryManager(RegistryBase[UserToolRegistry]):
    """요청 스코프 레지스트리 빌더."""

    _base_class = UserToolRegistry

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def __init__(
        self,
        max_registries: int = 0,
        registry_ttl_seconds: int = 0,
        preload_system_tools: bool = False,
    ):
        super().__init__()
        _ = max_registries, registry_ttl_seconds
        self._system_tools_metadata: dict[str, UserToolMetadata] = {}
        self._stats = {"registries_created": 0, "registries_reused": 0, "registries_cleaned": 0}

        if preload_system_tools:
            self._load_system_tools_metadata()

        logger.info("[UserToolRegistryManager] Initialized (request-scoped mode)")
        self._complete_init()

    def _load_system_tools_metadata(self) -> None:
        """시스템 도구 메타데이터를 lazy registry SSOT에서 동기화."""
        try:
            from kait_os_main.tools.lazy_tool_registry import lazy_registry

            if not lazy_registry.metadata_registry:
                lazy_registry.load_metadata_from_disk()

            self._system_tools_metadata.clear()
            for metadata in lazy_registry.metadata_registry.values():
                category = str(metadata.category or "").strip() or "_uncategorized"
                if category.startswith("custom"):
                    continue

                self._system_tools_metadata[metadata.name] = UserToolMetadata(
                    name=metadata.name,
                    description=metadata.description or "",
                    inputs=metadata.inputs,
                    category=category,
                    source="system",
                )

            logger.info("[UserToolRegistryManager] Loaded %d system tool metadata", len(self._system_tools_metadata))
        except Exception as e:
            logger.error("Failed to load system tools metadata: %s", e)

    async def get_registry(self, user_id: str, session_id: str | None = None) -> UserToolRegistry:
        """요청 전용 레지스트리를 생성하고 시스템 메타데이터를 주입."""
        if not self._system_tools_metadata:
            self._load_system_tools_metadata()

        registry = UserToolRegistry(user_id=user_id, session_id=session_id)
        for tool_meta in self._system_tools_metadata.values():
            registry.add_tool(tool_meta)

        self._stats["registries_created"] += 1
        return registry

    async def load_user_tools(self, registry: UserToolRegistry, db, user_id: str) -> int:
        """DB 사용자 도구를 요청 레지스트리에 병합."""
        try:
            from kait_os_main.crud.user import get_active_user_tools_as_utcp

            user_tools = await get_active_user_tools_as_utcp(db, user_id)
            loaded_count = 0
            for tool_name, tool_data in user_tools.items():
                metadata = UserToolMetadata(
                    name=tool_name,
                    description=tool_data.get("description", ""),
                    inputs=tool_data.get("inputs") or tool_data.get("parameters"),
                    category=tool_data.get("category", "user"),
                    source="user",
                    priority=10,
                )
                registry.add_tool(metadata)
                loaded_count += 1

            logger.info("[UserToolRegistryManager] Loaded %d user tools", loaded_count)
            return loaded_count
        except Exception as e:
            logger.error("Failed to load user tools: %s", e)
            return 0

    async def load_custom_tools(self, registry: UserToolRegistry, custom_tools: list[dict[str, Any]]) -> int:
        """요청 커스텀 도구를 canonical 이름으로 병합."""
        if not custom_tools:
            return 0

        loaded_count = 0
        for tool_data in custom_tools:
            name = str(tool_data.get("name") or "").strip()
            if not name:
                continue

            metadata_kwargs = {
                "description": tool_data.get("description", ""),
                "inputs": tool_data.get("inputs") or tool_data.get("parameters"),
                "category": "custom",
                "source": "custom",
                "priority": 20,
            }

            for alias_name in build_request_scoped_custom_tool_names(name):
                registry.add_tool(UserToolMetadata(name=alias_name, **metadata_kwargs))

            loaded_count += 1

        logger.info("[UserToolRegistryManager] Loaded %d custom tools", loaded_count)
        return loaded_count

    async def close_registry(self, user_id: str, session_id: str | None = None) -> None:
        """요청 스코프 모드에서는 장수 캐시를 유지하지 않으므로 no-op."""
        _ = user_id, session_id

    def get_stats(self) -> dict[str, Any]:
        return {
            **self._stats,
            "active_registries": 0,
            "system_tools": len(self._system_tools_metadata),
            "registry_keys": [],
        }



def get_user_tool_registry_manager() -> UserToolRegistryManager:
    """사용자 도구 레지스트리 매니저 반환."""
    manager = UserToolRegistryManager.get_instance()
    if not manager._system_tools_metadata:
        manager._load_system_tools_metadata()
    return manager


async def create_request_scoped_registry(
    user_id: str,
    session_id: str | None = None,
    db=None,
    custom_tools: list[dict[str, Any]] | None = None,
) -> UserToolRegistry:
    """요청 스코프 레지스트리 생성 헬퍼."""
    manager = get_user_tool_registry_manager()
    registry = await manager.get_registry(user_id, session_id)

    if db and user_id:
        await manager.load_user_tools(registry, db, user_id)

    if custom_tools:
        await manager.load_custom_tools(registry, custom_tools)

    return registry
