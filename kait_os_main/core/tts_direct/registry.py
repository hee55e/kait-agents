"""
TTS Provider Registry - RegistryBase based singleton registry for TTS providers.

Standardizes TTS provider discovery and registration, replacing hardcoded dicts.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.aliased_provider_registry import AliasedProviderRegistry

from .base import BaseTTSProvider
from .instrumentation import instrument_tts_provider

logger = logging.getLogger(__name__)


class TTSProviderRegistry(AliasedProviderRegistry[BaseTTSProvider]):
    """
    Registry for TTS Providers.
    
    Supports:
    - Manifest-based auto-discovery ("*/manifest.json")
    - Built-in provider registration (Legacy compatibility)
    - Alias mapping
    """

    # Singleton state
    _instance: ClassVar[TTSProviderRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseTTSProvider
    _provider_label: ClassVar[str] = "TTS"
    _default_alias_map: ClassVar[dict[str, str]] = {
        "openai": "generic",
        "groq": "generic",
    }

    def _get_discovery_paths(self) -> list[Path]:
        """Return provider discovery paths."""
        return [Path(__file__).parent / "providers"]

    def create_provider(self, name: str, **kwargs) -> BaseTTSProvider:
        """Create and instrument a provider without replacing its class identity."""
        provider = self.create_provider_instance(name, **kwargs)
        canonical_name = self._alias_map.get(str(name or "").strip().lower(), str(name or "").strip().lower())
        return instrument_tts_provider(provider, provider_name=canonical_name)
