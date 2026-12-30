"""
OCR Provider Registry - RegistryBase based singleton registry for OCR providers.

Standardizes OCR provider discovery and registration, replacing hardcoded dicts.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.aliased_provider_registry import AliasedProviderRegistry
from .base import BaseOCRProvider

logger = logging.getLogger(__name__)


class OCRProviderRegistry(AliasedProviderRegistry[BaseOCRProvider]):
    """
    Registry for OCR Providers.
    
    Supports:
    - Manifest-based auto-discovery ("*/manifest.json")
    - Built-in provider registration (Legacy compatibility)
    - Alias mapping
    """

    # Singleton state
    _instance: ClassVar[OCRProviderRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseOCRProvider
    _provider_label: ClassVar[str] = "OCR"
    _default_alias_map: ClassVar[dict[str, str]] = {
        "gvision": "google_vision",
    }

    def _get_discovery_paths(self) -> list[Path]:
        """Return provider discovery paths."""
        return [Path(__file__).parent / "providers"]

    def create_provider(self, name: str, api_key: str | None = None, **kwargs) -> BaseOCRProvider:
        """Create a new provider instance."""
        cls = self.get_provider_class(name)
        if not cls:
            available = ", ".join(self.list_types())
            raise ValueError(f"Unknown OCR provider: {name}. Available: {available}")

        valid_kwargs = self.filter_constructor_kwargs(cls, api_key=api_key, **kwargs)
        return cls(**valid_kwargs)
