"""
Direct Provider Registry - RegistryBase 기반 표준 레지스트리

Directs는 LLM/STT/TTS/OCR 등과 별개의 "커스텀 Direct" 플러그인을 위한 레이어입니다.
manifest.json 기반 자동 발견과 add_plugin_path()를 통해 런타임 확장을 지원합니다.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

logger = logging.getLogger(__name__)


class DirectRegistry(RegistryBase[type]):
    """
    Registry for custom Direct providers.

    Inherits standardized pattern from RegistryBase:
    - get_instance(): Thread-safe singleton
    - reset_instance(): Testing support
    - Manifest-based auto-discovery
    - Plugin extensibility via add_plugin_path()

    Note: Direct providers are stored as classes (no shared base class enforced).
    """

    _instance: ClassVar[DirectRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = object
    _manifest_required_keys: ClassVar[set[str]] = {"direct_type", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "direct_type"

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return core direct discovery paths (optional)."""
        return [Path(__file__).parent / "providers"]

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Directs are class-based; return class instead of instance."""
        return cls

    def get_direct_class(self, direct_type: str) -> type | None:
        """Return direct provider class by type name."""
        return self.get_class(direct_type)


def get_direct_registry() -> DirectRegistry:
    """Get the singleton DirectRegistry instance."""
    return DirectRegistry.get_instance()
