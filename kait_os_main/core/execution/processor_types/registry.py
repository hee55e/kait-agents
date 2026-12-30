# processor_types/registry.py
"""Processor Type Registry - Central registration and discovery"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.system.path_provider import get_bundle_root, get_package_root, is_packaged_runtime
from .base import ProcessorType

logger = logging.getLogger(__name__)


class ProcessorTypeNotFoundError(LookupError):
    pass


class ProcessorTypeCreationError(RuntimeError):
    pass


class ProcessorTypeRegistry(RegistryBase[ProcessorType]):
    """
    Thread-safe, manifest-driven singleton registry for processor types.

    Inherits standardized pattern from RegistryBase:
    - get_instance(): Thread-safe singleton
    - reset_instance(): Testing support
    - Manifest-based auto-discovery
    - Plugin support via add_plugin_path()
    """

    # Singleton state
    _instance: ClassVar[ProcessorTypeRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = ProcessorType
    _manifest_required_keys: ClassVar[set[str]] = {"type_name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "type_name"

    def __init__(self) -> None:
        if hasattr(self, "_plugins_bootstrapped"):
            return
        super().__init__()
        self._plugins_bootstrapped = False
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return processor type discovery paths, supporting frozen environments."""
        if is_packaged_runtime():
             # Manifests are in kait_os_main/core/execution/processor_types
             return [get_bundle_root() / "kait_os_main" / "core" / "execution" / "processor_types"]

        return [Path(__file__).parent]

    def _initialize(self) -> None:
        """Initialize registry and load configured plugin paths once."""
        super()._initialize()
        with self._registry_lock:
            if self._plugins_bootstrapped:
                return
            self._plugins_bootstrapped = True
            registry_empty = not bool(self._registry)

        if registry_empty:
            logger.warning("[ProcessorTypeRegistry] No manifests found in core paths")

        self._load_plugins_from_config()

    def _load_plugins_from_config(self) -> None:
        """Load plugins from configured directories."""
        try:
            from kait_os_main.core.config import config

            project_root = get_package_root()

            for plugin_dir_name in config.PROCESSOR_PLUGIN_DIRS:
                plugin_path = Path(project_root) / plugin_dir_name
                
                # Use RegistryBase's plugin system
                self.add_plugin_path(plugin_path, discover=True)

        except ImportError:
            logger.warning("[ProcessorTypeRegistry] Config not available, skipping plugin loading")

    def create(self, type_name: str) -> ProcessorType:
        """Create a fresh request-scoped ProcessorType instance."""
        with self._registry_lock:
            type_class = self._registry.get(type_name)
            manifest = self._manifests.get(type_name, {})

        if type_class is None:
            raise ProcessorTypeNotFoundError(type_name)

        try:
            return self._create_instance(type_class, manifest)
        except Exception as exc:
            logger.error("[ProcessorTypeRegistry] Failed to create '%s': %s", type_name, exc)
            raise ProcessorTypeCreationError(
                f"Failed to create registered processor type '{type_name}'"
            ) from exc
