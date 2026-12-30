"""Messenger adapter lookup mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kait_os_main.services.connector_handlers.messenger.adapters.base import BaseMessengerAdapter


class MessengerAdapterMixin:
    """플랫폼별 메신저 어댑터 조회 책임."""

    def _get_adapter(self, platform: str) -> BaseMessengerAdapter:
        from ...messenger.registry import get_adapter_registry

        return get_adapter_registry().get_adapter(platform)
