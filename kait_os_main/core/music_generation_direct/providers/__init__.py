"""Realtime music generation provider implementations."""

from __future__ import annotations

from ..base import BaseMusicGenerationProvider
from ..registry import get_music_generation_provider_registry


def get_music_generation_provider(name: str, **kwargs) -> BaseMusicGenerationProvider:
    """Create a music generation provider instance by name."""

    return get_music_generation_provider_registry().create_provider(name, **kwargs)


def list_music_generation_providers() -> list[str]:
    """List available music generation providers."""

    return get_music_generation_provider_registry().list_types()


__all__ = ["get_music_generation_provider", "list_music_generation_providers"]
