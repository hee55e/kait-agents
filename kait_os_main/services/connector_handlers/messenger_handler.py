"""
Messenger Connector Handler (Facade)

퍼블릭 계약(`MessengerConnectorHandler`)은 유지하고,
내부 구현은 messenger_handler_parts로 분리한다.
"""

from __future__ import annotations

import asyncio

from kait_os_main.core.common.enums import SegmentType, SSEEventType
from kait_os_main.utils.token_encryption import get_token_encryption

from .base import ConnectorHandler
from .messenger_handler_parts import (
    MessengerAdapterMixin,
    MessengerChannelCleanupError,
    MessengerChannelMixin,
    MessengerChannelRuntimeMixin,
    MessengerConnectorContractMixin,
    MessengerDedupeMixin,
    MessengerInboundMixin,
    MessengerMessageActionMixin,
    MessengerOutboundMixin,
    MessengerPublicActionMixin,
    MessengerPublicActionReceiptMixin,
    MessengerPublicActionStateMixin,
    MessengerStreamingMixin,
)

__all__ = ["MessengerChannelCleanupError", "MessengerConnectorHandler", "get_messenger_handler"]


class MessengerConnectorHandler(
    MessengerInboundMixin,
    MessengerMessageActionMixin,
    MessengerPublicActionMixin,
    MessengerPublicActionReceiptMixin,
    MessengerPublicActionStateMixin,
    MessengerChannelMixin,
    MessengerChannelRuntimeMixin,
    MessengerStreamingMixin,
    MessengerDedupeMixin,
    MessengerOutboundMixin,
    MessengerConnectorContractMixin,
    MessengerAdapterMixin,
    ConnectorHandler,
):
    """메신저 커넥터 퍼블릭 facade."""

    CONNECTOR_ID_PREFIX = "messenger-channel"
    _GENERATED_ASSET_URL_HINTS = (
        "/api/v1/image-search/assets/",
        "/api/v1/video-search/assets/",
    )
    _RECENT_DEDUPE_KEYS_LIMIT = 200
    _FORCE_FLUSH_EVENT_TYPES = {
        SSEEventType.TOOL_CALL.value,
        SSEEventType.TOOL_CALL_START.value,
        SSEEventType.TOOL_CALL_PARTIAL.value,
        SSEEventType.TOOL_RESULT.value,
        SegmentType.TOOL_OUTPUT.value,
        SSEEventType.NATIVE_TOOL_CALL.value,
        SSEEventType.NATIVE_TOOL_RESULT.value,
        SegmentType.API_RESPONSE.value,
        SegmentType.SCRIPT_RESULT.value,
        SegmentType.HITL_INPUT.value,
        SSEEventType.ERROR.value,
    }

    def __init__(self) -> None:
        self._encryption = get_token_encryption()
        self._inflight_dedupe_keys: set[str] = set()
        self._inflight_dedupe_lock = asyncio.Lock()

    @property
    def connector_type(self) -> str:
        return "native"  # native 커넥터로 분류


_messenger_handler: MessengerConnectorHandler | None = None


def get_messenger_handler() -> MessengerConnectorHandler:
    """Messenger Handler 싱글톤 반환."""
    global _messenger_handler
    if _messenger_handler is None:
        _messenger_handler = MessengerConnectorHandler()
    return _messenger_handler
