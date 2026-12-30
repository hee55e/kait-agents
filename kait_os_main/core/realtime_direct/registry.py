"""Registry for realtime direct providers."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.aliased_provider_registry import AliasedProviderRegistry

from .base import BaseRealtimeProvider


class RealtimeProviderRegistry(AliasedProviderRegistry[BaseRealtimeProvider]):
    """Registry for realtime providers discovered from manifests."""

    _instance: ClassVar[RealtimeProviderRegistry | None] = None
    _base_class: ClassVar[type] = BaseRealtimeProvider
    _provider_label: ClassVar[str] = "realtime"
    _default_alias_map: ClassVar[dict[str, str]] = {
        "test": "mock",
    }

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "providers"]

    def create_provider(self, name: str, **kwargs) -> BaseRealtimeProvider:
        return self.create_provider_instance(name, **kwargs)


def get_realtime_provider_registry() -> RealtimeProviderRegistry:
    return RealtimeProviderRegistry.get_instance()
