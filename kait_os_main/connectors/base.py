"""
Connector Base Definitions

커넥터 메타데이터 및 타입 계약을 정의합니다.
레지스트리는 단일화하고, 분류는 metadata로 일관되게 표현합니다.
"""

from __future__ import annotations

NATIVE_CONNECTOR_TYPE = "native"

METADATA_KEY_UI_GROUP = "ui_group"
METADATA_KEY_SETTINGS_PANEL = "settings_panel"
METADATA_KEY_SETTINGS_SCHEMA = "settings_schema"
METADATA_KEY_UTCP_CATEGORIES = "utcp_categories"
METADATA_KEY_UTCP_TOOLS = "utcp_tools"
METADATA_KEY_CAPABILITY_SURFACE = "capability_surface"

UI_GROUP_NATIVE = "native"

NATIVE_SETTINGS_PANELS = {
    "admin",
    "ai_manager",
    "ai_network",
    "browser",
    "commons",
    "filesystem",
    "generate",
    "messenger",
    "realtime",
    "terminal",
    "tool_manager",
    "world",
}

# Messenger 플랫폼 타입
MESSENGER_PLATFORMS = {"telegram", "slack", "discord", "kakao_channel", "custom"}


def is_native_connector(connector_type: str | None) -> bool:
    return connector_type == NATIVE_CONNECTOR_TYPE


def is_messenger_connector(connector_id: str | None) -> bool:
    return connector_id == "native-messenger"
