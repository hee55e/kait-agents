"""Realtime direct provider helpers."""

from __future__ import annotations

from ..base import BaseRealtimeProvider
from ..registry import get_realtime_provider_registry


def get_realtime_provider(name: str, **kwargs) -> BaseRealtimeProvider:
    """Create a realtime provider instance by name."""

    return get_realtime_provider_registry().create_provider(name, **kwargs)


def list_realtime_providers() -> list[str]:
    """List available realtime provider names."""

    return get_realtime_provider_registry().list_types()


__all__ = ["get_realtime_provider", "list_realtime_providers"]
