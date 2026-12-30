"""
Native Connector Handler

Native 커넥터는 내부 기능(파일시스템/터미널 정책 등)을
커넥터 UI에서 일관되게 노출하기 위한 최소 핸들러입니다.
"""

from __future__ import annotations

from typing import Any
import json
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from .base import ConnectorHandler
from .public_metadata import project_public_connector_metadata
from kait_os_main.services.system import app_paths
from kait_os_main.tools.utcp_locator import resolve_utcp_category_dir

logger = logging.getLogger(__name__)


class NativeConnectorHandler(ConnectorHandler):
    """Native 커넥터 핸들러 (도구 등록/해제 없음)."""

    @property
    def connector_type(self) -> str:
        return "native"

    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> None:
        # Native 커넥터는 도구 등록이 필요 없음
        return None

    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        metadata = config.get("metadata", {}) or {}
        categories = metadata.get("utcp_categories") or []
        tools = metadata.get("utcp_tools") or []

        if isinstance(categories, str):
            categories = [categories]
        if isinstance(tools, str):
            tools = [tools]

        result: list[dict[str, Any]] = []
        seen: set[str] = set()

        for category in categories:
            result.extend(
                self._load_utcp_category_tools(
                    category,
                    seen,
                    connector_id=connector_id,
                    config=config,
                )
            )

        for tool_name in tools:
            manual = self._find_utcp_manual_by_name(tool_name)
            if not manual:
                logger.warning("Native connector tool not found: %s", tool_name)
                continue
            name = manual.get("name")
            if not name or name in seen or self._is_connector_hidden_manual(manual):
                continue
            seen.add(name)
            result.append(
                self._manual_to_tool_summary(
                    manual,
                    connector_id=connector_id,
                    config=config,
                )
            )

        return result

    async def register_single_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        raise ValueError("Native connector does not support tool registration")

    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        raise ValueError("Native connector does not support tool removal")

    async def create_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        display_name: str,
        description: str | None = None,
        icon_url: str | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        raise ValueError("Native connector cannot be created by users")

    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "id": connector_id,
            "display_name": config.get("display_name", connector_id.replace("_", " ").title()),
            "description": config.get("description"),
            "connector_type": config.get("connector_type", "native"),
            "auth_type": config.get("auth_type", "none"),
            "token_env": config.get("token_env"),
            "scopes": config.get("scopes", []),
            "is_ready": True,
            "is_connected": True,
            "is_custom": False,
            "icon_url": config.get("icon_url"),
            # Same public projection as the connector list (adds policy_config
            # for native connectors that publish their runtime policy spec).
            "metadata": project_public_connector_metadata(config, connector_id=connector_id),
        }

    def _load_utcp_category_tools(
        self,
        category: str,
        seen: set[str],
        *,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        if not category:
            return tools

        base = resolve_utcp_category_dir(
            category,
            categories_root=app_paths.get_package_root() / "utcp" / "categories",
        )
        if base is None:
            logger.warning("UTCP category directory not found: %s", category)
            return tools

        for path in self._iter_utcp_manual_paths(base):
            manual = self._load_json(path)
            if not manual:
                continue
            name = manual.get("name")
            if not name or name in seen or self._is_connector_hidden_manual(manual):
                continue
            seen.add(name)
            tools.append(
                self._manual_to_tool_summary(
                    manual,
                    connector_id=connector_id,
                    config=config,
                )
            )

        return tools

    def _find_utcp_manual_by_name(self, tool_name: str) -> dict[str, Any] | None:
        if not tool_name:
            return None
        base = app_paths.get_package_root() / "utcp" / "categories"
        if not base.exists():
            return None

        for category_dir in sorted(p for p in base.iterdir() if p.is_dir()):
            for path in self._iter_utcp_manual_paths(category_dir):
                manual = self._load_json(path)
                if not manual:
                    continue
                if manual.get("name") == tool_name:
                    return manual
        return None

    @staticmethod
    def _iter_utcp_manual_paths(base: Path) -> list[Path]:
        return sorted(path for path in base.rglob("*.json") if path.name != "category.json")

    @staticmethod
    def _is_connector_hidden_manual(manual: dict[str, Any]) -> bool:
        metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        return bool(metadata.get("hidden_from_connector"))

    def _load_json(self, path: Path) -> dict[str, Any] | None:
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception as exc:
            logger.warning("Failed to load UTCP manual: %s (%s)", path, exc)
        return None

    def _manual_to_tool_summary(
        self,
        manual: dict[str, Any],
        *,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        config_dict = config if isinstance(config, dict) else {}
        metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
        normalized_metadata = dict(metadata)
        normalized_metadata.setdefault("connector_id", connector_id)
        normalized_metadata.setdefault("connector_type", config_dict.get("connector_type") or self.connector_type)
        if config_dict.get("display_name"):
            normalized_metadata.setdefault("connector_display_name", config_dict.get("display_name"))

        return {
            "name": manual.get("name"),
            "description": manual.get("description"),
            "inputSchema": manual.get("inputs"),
            "registered": True,
            "source": "utcp",
            "connector_id": normalized_metadata.get("connector_id"),
            "connector_type": normalized_metadata.get("connector_type"),
            "connector_display_name": normalized_metadata.get("connector_display_name"),
        }
