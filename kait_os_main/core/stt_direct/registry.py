"""
STT Provider Registry - RegistryBase based singleton registry for STT providers.

Standardizes STT provider discovery and registration, replacing hardcoded dicts.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.aliased_provider_registry import AliasedProviderRegistry
from .base import BaseSTTProvider

logger = logging.getLogger(__name__)


class STTProviderRegistry(AliasedProviderRegistry[BaseSTTProvider]):
    """
    Registry for STT Providers.
    
    Supports:
    - Manifest-based auto-discovery ("*/manifest.json")
    - Built-in provider registration (Legacy compatibility)
    - Alias mapping
    """

    # Singleton state
    _instance: ClassVar[STTProviderRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseSTTProvider
    _provider_label: ClassVar[str] = "STT"
    _default_alias_map: ClassVar[dict[str, str]] = {
        "openai": "generic",
        "groq": "generic",
    }

    def _get_discovery_paths(self) -> list[Path]:
        """Return provider discovery paths."""
        return [Path(__file__).parent / "providers"]

    def create_provider(self, name: str, **kwargs) -> BaseSTTProvider:
        """Create a new provider instance."""
        return self.create_provider_instance(name, **kwargs)
