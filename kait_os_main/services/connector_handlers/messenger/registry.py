from __future__ import annotations

from pathlib import Path

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.services.connector_handlers.messenger.adapters.base import BaseMessengerAdapter
from kait_os_main.services.system import app_paths


class MessengerAdapterRegistry(RegistryBase[BaseMessengerAdapter]):
    """
    Registry for Messenger Adapters.

    Manages platform adapters for the Messenger Connector.
    Supports standard registry pattern for future extensibility.
    """

    _base_class = BaseMessengerAdapter

    def _get_discovery_paths(self) -> list[Path]:
        """
        Return discovery paths for manifest-based adapters.
        Currently not used as we bundle core adapters, but prepared for plugins.
        """
        return [app_paths.get_package_root() / "services" / "connector_handlers" / "messenger" / "adapters"]

    def register_default_adapters(self):
        """Register built-in adapters."""
        # Import here to avoid circular dependencies
        from .adapters.custom import CustomAdapter
        from .adapters.discord import DiscordAdapter
        from .adapters.kakao_channel import KakaoChannelAdapter
        from .adapters.slack import SlackAdapter
        from .adapters.telegram import TelegramAdapter

        defaults = {
            "telegram": TelegramAdapter,
            "slack": SlackAdapter,
            "discord": DiscordAdapter,
            "kakao_channel": KakaoChannelAdapter,
            "custom": CustomAdapter,
        }
        for platform, adapter_class in defaults.items():
            if not self.can_handle(platform):
                self.register(platform, adapter_class)

    def get_adapter(self, platform: str) -> BaseMessengerAdapter:
        """Get or create an adapter instance for the platform"""
        adapter = self.get(platform)
        if not adapter:
            raise ValueError(f"Unsupported messenger platform: {platform}")
        return adapter


# Singleton accessor
def get_adapter_registry() -> MessengerAdapterRegistry:
    registry = MessengerAdapterRegistry.get_instance()
    # Fill any missing built-in adapter without overwriting live/plugin overrides.
    registry.register_default_adapters()
    return registry
