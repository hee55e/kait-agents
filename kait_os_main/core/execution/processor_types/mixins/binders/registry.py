"""
Binder Registry (manifest-driven).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional

from kait_os_main.core.common.registry_base import RegistryBase

from .base import BaseBinder

logger = logging.getLogger(__name__)


class BinderRegistry(RegistryBase[type[BaseBinder]]):
    """
    Manifest-driven Binder registry.

    - Uses RegistryBase for discovery and plugin extensibility.
    - Preserves deprecated classmethod API for compatibility.
    """

    _instance: ClassVar[BinderRegistry | None] = None

    _base_class: ClassVar[type] = BaseBinder
    _manifest_required_keys: ClassVar[set[str]] = {"name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"
    _type_name_key: ClassVar[str] = "name"

    def __init__(self) -> None:
        if hasattr(self, "_registered_instances"):
            return
        super().__init__()
        self._registered_instances: set[str] = set()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent]

    def _create_instance(self, cls: type[BaseBinder], manifest: dict[str, Any]) -> BaseBinder:
        return cls()

    # ------------------------------------------------------------------
    # Legacy-compatible classmethod API
    # ------------------------------------------------------------------
    @classmethod
    def initialize(cls) -> None:
        """Ensure registry is initialized (manifest discovery)."""
        cls.get_instance()

    @classmethod
    def register(
        cls,
        name_or_binder: str | BaseBinder,
        type_class: type[BaseBinder] | None = None,
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        """
        Unified registration for both deprecated (instance-based) and modern (class-based) styles.
        This fixes the 'unexpected keyword argument manifest' error during auto-discovery.
        """
        instance = cls.get_instance()

        if isinstance(name_or_binder, BaseBinder):
            # --- LEGACY API: BinderRegistry.register(binder_instance) ---
            binder = name_or_binder
            name = binder.name
            target_class = binder.__class__
            target_manifest = manifest or getattr(target_class, "_manifest", None)

            # Call base registration logic directly on the instance
            RegistryBase.register(
                instance, name, target_class, manifest=target_manifest, override=override
            )

            with instance._registry_lock:
                instance._instances[name] = binder
                instance._registered_instances.add(name)
            logger.info("[BinderRegistry] Registered binder (deprecated): %s", name)
        else:
            # --- MODERN API: Used by RegistryBase._register_from_manifest ---
            # register(name, type_class, manifest=...)
            RegistryBase.register(
                instance, name_or_binder, type_class, manifest=manifest, override=override
            )
            logger.debug("[BinderRegistry] Registered binder (modern): %s", name_or_binder)

    @classmethod
    def get_all(cls) -> List[BaseBinder]:
        """Return all binder instances."""
        instance = cls.get_instance()
        binders: list[BaseBinder] = []
        for name in instance.list_types():
            binder = instance.get(name)
            if binder:
                binders.append(binder)
        return binders

    @classmethod
    async def get_tool_definition(cls, tool_name: str, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Check if any binder can generate a tool with this name given the context.
        Used for execution lookup.
        """
        for binder in cls.get_all():
            tools = await binder.get_tools(context)
            for tool in tools:
                if tool.get("name") == tool_name:
                    return tool
        return None

    # ------------------------------------------------------------------
    # Plugin Extension API (pass-through to RegistryBase)
    # ------------------------------------------------------------------
    @classmethod
    def add_plugin_path(cls, path: Path, *, discover: bool = True) -> bool:
        instance = cls.get_instance()
        return instance.add_plugin_path(path, discover=discover)

    @classmethod
    def discover_plugins(cls) -> int:
        instance = cls.get_instance()
        return instance.discover_plugins()
