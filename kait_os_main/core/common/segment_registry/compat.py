from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def resolve_plugin_segment_layout(plugin_path: Path) -> tuple[Path, Path]:
    """Resolve current and deprecated plugin segment layout roots."""
    types_dir = plugin_path / "segments" / "types"
    styles_dir = plugin_path / "segments" / "styles"
    if not types_dir.exists() and (plugin_path / "types").exists():
        return plugin_path / "types", plugin_path / "styles"
    return types_dir, styles_dir


class SegmentRegistryCompatMixin:
    """Compatibility shim for segment aliases and deprecated plugin layout support."""

    _aliases: dict[str, str]

    def _init_segment_registry_compat(self) -> None:
        self._aliases = {}

    def _get_alias_count(self) -> int:
        return len(self._aliases)

    def _register_type_aliases(self, type_def: dict[str, Any], type_name: str) -> None:
        for alias in type_def.get("aliases", []):
            alias_name = str(alias).strip().lower()
            if not alias_name:
                continue
            if alias_name in self._aliases and self._aliases[alias_name] != type_name:
                logger.warning(
                    "[SegmentRegistry] Alias '%s' already mapped to %s (skipped)",
                    alias_name,
                    self._aliases[alias_name],
                )
                continue
            self._aliases[alias_name] = type_name

    def _resolve_alias(self, type_name: str) -> str:
        return self._aliases.get(type_name, type_name)

    def _load_plugins_from_path(self, plugin_path: Path) -> int:
        plugin_path = plugin_path.expanduser().resolve()
        if not plugin_path.exists():
            return 0

        if plugin_path in self._loaded_plugin_paths:
            return 0

        types_dir, styles_dir = resolve_plugin_segment_layout(plugin_path)
        loaded_types = self._load_types_from_dir(types_dir, is_plugin=True, source_root=plugin_path)
        loaded_styles = self._load_styles_from_dir(styles_dir, is_plugin=True, source_root=plugin_path)
        self._loaded_plugin_paths.add(plugin_path)
        return loaded_types + loaded_styles
