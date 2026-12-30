from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kait_os_main.services.connector_handlers.base import ConnectorHandler

logger = logging.getLogger(__name__)


class ConnectorHandlerMixin:
    """Connector handler routing responsibilities."""

    def _get_handler_registry(self):
        if self._handler_registry is not None:
            return self._handler_registry
        try:
            from kait_os_main.services.connector_handlers.handler_registry import (
                ConnectorHandlerRegistry,
            )

            self._handler_registry = ConnectorHandlerRegistry.get_instance()
            return self._handler_registry
        except Exception as exc:
            logger.warning("ConnectorHandlerRegistry not available: %s", exc)
            self._handler_registry = None
            return None

    def register_handler(self, handler: ConnectorHandler) -> None:
        """핸들러 등록"""
        with self._handlers_lock:
            connector_type = handler.connector_type
            if connector_type in self._handlers:
                logger.warning("Overriding handler for type: %s", connector_type)
            self._handlers[connector_type] = handler
            logger.info("Registered handler: %s -> %s", connector_type, handler.__class__.__name__)

        registry = self._get_handler_registry()
        if registry:
            try:
                registry.register(
                    connector_type,
                    handler.__class__,
                    manifest=getattr(handler.__class__, "_manifest", None),
                    override=True,
                )
            except Exception as exc:
                logger.debug("Failed to sync handler registry for %s: %s", connector_type, exc)

    def _get_handler_instance(self, connector_type: str) -> ConnectorHandler | None:
        with self._handlers_lock:
            if connector_type in self._handlers:
                return self._handlers[connector_type]

        registry = self._get_handler_registry()
        if not registry:
            return None

        handler_cls = registry.get(connector_type)
        if not handler_cls:
            return None

        try:
            instance = handler_cls()
        except Exception as exc:
            logger.error("Failed to instantiate handler '%s': %s", connector_type, exc)
            return None

        with self._handlers_lock:
            self._handlers[connector_type] = instance
        return instance

    def get_handler(self, connector_id: str) -> ConnectorHandler | None:
        """connector_id에 맞는 핸들러 반환"""
        if self.is_user_defined(connector_id):
            connector_type = "mcp"
        else:
            config = self.get_config_safe(connector_id)
            if not config:
                return None
            connector_type = config.get("connector_type", "mcp")

        return self._get_handler_instance(connector_type)

    def get_handler_by_type(self, connector_type: str) -> ConnectorHandler | None:
        """connector_type으로 핸들러 반환"""
        return self._get_handler_instance(connector_type)

    def list_supported_types(self) -> list[str]:
        """지원되는 모든 connector_type"""
        registry = self._get_handler_registry()
        if registry:
            return registry.list_types()
        with self._handlers_lock:
            return list(self._handlers.keys())
