"""Registry for realtime music generation providers."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.aliased_provider_registry import AliasedProviderRegistry

from .base import BaseMusicGenerationProvider


class MusicGenerationProviderRegistry(AliasedProviderRegistry[BaseMusicGenerationProvider]):
    """Registry for music generation providers discovered from manifests."""

    _instance: ClassVar[MusicGenerationProviderRegistry | None] = None
    _base_class: ClassVar[type] = BaseMusicGenerationProvider
    _provider_label: ClassVar[str] = "music_generation"
    _default_alias_map: ClassVar[dict[str, str]] = {
        "google": "gemini",
    }

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "providers"]

    def create_provider(self, name: str, **kwargs) -> BaseMusicGenerationProvider:
        return self.create_provider_instance(name, **kwargs)


def get_music_generation_provider_registry() -> MusicGenerationProviderRegistry:
    return MusicGenerationProviderRegistry.get_instance()
