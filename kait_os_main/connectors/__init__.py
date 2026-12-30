"""
Connectors package.

레지스트리 단일화 포인트와 공통 계약을 제공합니다.
"""

from typing import Any

from .base import (
    METADATA_KEY_SETTINGS_PANEL,
    METADATA_KEY_SETTINGS_SCHEMA,
    METADATA_KEY_UI_GROUP,
    METADATA_KEY_UTCP_CATEGORIES,
    METADATA_KEY_UTCP_TOOLS,
    NATIVE_CONNECTOR_TYPE,
    NATIVE_SETTINGS_PANELS,
    UI_GROUP_NATIVE,
    is_native_connector,
)


def __getattr__(name: str) -> Any:
    """Lazily expose registry compatibility symbols without package import cycles."""
    if name in {"ConnectorRegistry", "connector_registry"}:
        from .registry import ConnectorRegistry, connector_registry

        return ConnectorRegistry if name == "ConnectorRegistry" else connector_registry
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "METADATA_KEY_SETTINGS_PANEL",
    "METADATA_KEY_SETTINGS_SCHEMA",
    "METADATA_KEY_UI_GROUP",
    "METADATA_KEY_UTCP_CATEGORIES",
    "METADATA_KEY_UTCP_TOOLS",
    "NATIVE_CONNECTOR_TYPE",
    "NATIVE_SETTINGS_PANELS",
    "UI_GROUP_NATIVE",
    "is_native_connector",
    "ConnectorRegistry",
    "connector_registry",
]
