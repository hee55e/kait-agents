"""ConnectorHandler contract methods for messenger."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.connectors.base import MESSENGER_PLATFORMS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MessengerConnectorContractMixin:
    """ConnectorHandler 인터페이스 구현 책임(메신저는 도구 미제공)."""

    async def register_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> None:
        del db, user_id, connector_id, config
        return None

    async def discover_tools(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        del db, user_id, connector_id, config
        return []

    async def register_single_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        del db, user_id, connector_id, tool_name, config
        raise ValueError("Messenger connector does not provide tools")

    async def remove_tool(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        tool_name: str,
    ) -> dict[str, Any]:
        del db, user_id, connector_id, tool_name
        raise ValueError("Messenger connector does not provide tools")

    async def create_connector(
        self,
        db: AsyncSession,
        user_id: UUID,
        display_name: str,
        description: str | None = None,
        icon_url: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del db, user_id, display_name, description, icon_url, kwargs
        raise ValueError("Use create_channel() for messenger connector")

    async def get_detail(
        self,
        db: AsyncSession,
        user_id: UUID,
        connector_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        del connector_id
        channels = await self.list_channels(db, user_id)
        return {
            "id": "native-messenger",
            "display_name": "Messenger Bridge",
            "description": "외부 메신저에서 KAIT AI를 호출합니다. 주의: 메신저 브릿지 상호작용에서는 HITL 승인 요청이 자동 허용 처리됩니다.",
            "connector_type": "native",
            "auth_type": "none",
            "is_ready": True,
            "is_connected": len(channels) > 0,
            "metadata": config.get("metadata", {}),
            "channels": channels,
            "supported_platforms": list(MESSENGER_PLATFORMS),
        }
