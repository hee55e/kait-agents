"""
Connector Handlers Package

커넥터 타입별 핸들러와 중앙 레지스트리를 제공합니다.

사용법:
    from kait_os_main.services.connector_handlers import connector_registry

    # manifest 조회
    config = connector_registry.get_config("google_drive")

    # 핸들러 호출
    handler = connector_registry.get_handler("google_drive")
    tools = await handler.discover_tools(db, user_id, connector_id, config)

    # 토큰 관리
    await connector_registry.persist_token(db, user_id, connector_id, ...)
"""

from .base import ConnectorHandler
from .handler_registry import ConnectorHandlerRegistry
from .registry import ConnectorRegistry, connector_registry

__all__ = [
    "connector_registry",
    "ConnectorRegistry",
    "ConnectorHandler",
    "ConnectorHandlerRegistry",
]
