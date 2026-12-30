"""
Embedding Provider Registry - RegistryBase 기반 표준 레지스트리.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from .base import BaseEmbeddingProvider

logger = logging.getLogger(__name__)


class EmbeddingProviderRegistry(RegistryBase[type[BaseEmbeddingProvider]]):
    """
    Registry for Embedding Providers.

    Manifest 기반 자동 발견을 통해 provider 클래스를 등록/관리한다.
    """

    _instance: ClassVar[EmbeddingProviderRegistry | None] = None

    _base_class: ClassVar[type] = BaseEmbeddingProvider
    _manifest_required_keys: ClassVar[set[str]] = {"provider", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "provider"

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "providers"]

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Return class, not instance."""
        return cls

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def get_provider_class(self, name: str) -> type[BaseEmbeddingProvider] | None:
        return self.get(name, create_instance=True)

    def create_provider(self, name: str, config: dict[str, Any] | None = None) -> BaseEmbeddingProvider:
        cls = self.get_provider_class(name)
        if not cls:
            available = ", ".join(self.list_types())
            raise ValueError(f"Unknown embedding provider: {name}. Available: {available}")
        return cls(config or {})


def get_embedding_provider_registry() -> EmbeddingProviderRegistry:
    return EmbeddingProviderRegistry.get_instance()
