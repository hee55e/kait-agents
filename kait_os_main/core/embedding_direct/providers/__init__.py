"""
Embedding Providers Registry (manifest-based).
"""

from typing import Any

from ..registry import get_embedding_provider_registry


def get_embedding_provider(provider_name: str, config: dict[str, Any] | None = None):
    """Get an embedding provider instance."""
    registry = get_embedding_provider_registry()
    return registry.create_provider(provider_name, config=config)


def list_embedding_providers() -> list[str]:
    """List available embedding providers."""
    return get_embedding_provider_registry().list_types()


__all__ = ["get_embedding_provider", "list_embedding_providers"]
