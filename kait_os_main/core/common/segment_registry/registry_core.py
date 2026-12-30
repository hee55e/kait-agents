from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

logger = logging.getLogger(__name__)

TYPES_DIR = Path(__file__).parent / "types"
STYLES_DIR = Path(__file__).parent / "styles"


class SegmentRegistryCore(RegistryBase[dict[str, Any]]):
    """Strict loading/discovery behavior for canonical segment type manifests."""

    _base_class: ClassVar[type] = object
    _manifest_required_keys: ClassVar[set[str]] = {"type_name"}
    _manifest_glob_pattern: ClassVar[str] = "*.json"
    _type_name_key: ClassVar[str] = "type_name"

    _types: dict[str, dict[str, Any]]
    _styles: dict[str, dict[str, Any]]
    _loaded_plugin_paths: set[Path]

    def __init__(self) -> None:
        if hasattr(self, "_styles"):
            return
        super().__init__()
        # Reuse RegistryBase storage for type definitions.
        self._types = self._registry
        self._styles = {}
        self._loaded_plugin_paths = set()

    def _get_alias_count(self) -> int:
        return 0

    def _register_type_aliases(self, type_def: dict[str, Any], type_name: str) -> None:
        _ = (type_def, type_name)

    def _get_discovery_paths(self) -> list[Path]:
        return [TYPES_DIR]

    def _create_instance(self, cls: Any, manifest: dict[str, Any]) -> Any:
        # Type registry stores JSON payload itself as value.
        return cls

    def _initialize(self) -> None:
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return
            self._discover_from_manifests()
            self._load_styles()
            self._initialized = True

            logger.info(
                "[SegmentRegistry] Initialized with %d segment types, %d aliases, %d styles",
                len(self._types),
                self._get_alias_count(),
                len(self._styles),
            )

    def _discover_from_manifests(self) -> None:
        """
        Override RegistryBase discovery.

        SegmentRegistry stores JSON type definitions directly as registry values,
        so canonical strict loading uses the dedicated JSON loaders instead of
        Python-class manifest discovery.
        """
        self._load_types()

    def _ensure_loaded(self) -> None:
        if not self._initialized:
            self._initialize()
        if self._plugin_paths:
            self.discover_plugins()

    def _load_types(self) -> None:
        self._load_types_from_dir(TYPES_DIR, is_plugin=False, source_root=None)
        logger.info(
            "[SegmentRegistry] Loaded %d segment types, %d aliases",
            len(self._types),
            self._get_alias_count(),
        )

    def _load_styles(self) -> None:
        self._load_styles_from_dir(STYLES_DIR, is_plugin=False, source_root=None)
        logger.info("[SegmentRegistry] Loaded %d style schemas", len(self._styles))

    def _register_type_data(
        self,
        type_def: dict[str, Any],
        manifest_path: Path,
        *,
        is_plugin: bool,
        source_root: Path | None,
    ) -> bool:
        type_name = type_def.get("type_name")
        if not type_name:
            logger.warning("[SegmentRegistry] Missing type_name in %s", manifest_path)
            return False

        with self._registry_lock:
            if type_name in self._types:
                if type_def.get("override") or type_def.get("allow_override"):
                    logger.info("[SegmentRegistry] Overriding type: %s from %s", type_name, manifest_path)
                else:
                    logger.warning("[SegmentRegistry] Duplicate type '%s' skipped: %s", type_name, manifest_path)
                    return False

            if is_plugin:
                type_def = {
                    **type_def,
                    "_is_plugin": True,
                    "_source_path": str(source_root) if source_root else None,
                    "_manifest_path": str(manifest_path),
                }

            # Use RegistryBase.register to ensure _manifests is populated.
            self.register(type_name, type_def, manifest=type_def)
            self._register_type_aliases(type_def, type_name)
        return True

    def _load_types_from_dir(
        self,
        types_dir: Path,
        *,
        is_plugin: bool,
        source_root: Path | None,
    ) -> int:
        if not types_dir.exists():
            if not is_plugin:
                logger.warning("[SegmentRegistry] Types directory not found: %s", types_dir)
            return 0

        loaded = 0
        for json_file in types_dir.glob("*.json"):
            if json_file.name.startswith("_"):
                continue
            try:
                with open(json_file, encoding="utf-8") as f:
                    type_def = json.load(f)
                if self._register_type_data(
                    type_def,
                    json_file,
                    is_plugin=is_plugin,
                    source_root=source_root,
                ):
                    loaded += 1
                logger.debug("[SegmentRegistry] Loaded type: %s", type_def.get("type_name"))
            except json.JSONDecodeError as e:
                logger.error("[SegmentRegistry] Invalid JSON in %s: %s", json_file, e)
            except Exception as e:
                logger.error("[SegmentRegistry] Failed to load %s: %s", json_file, e)

        return loaded

    def _load_styles_from_dir(
        self,
        styles_dir: Path,
        *,
        is_plugin: bool,
        source_root: Path | None,
    ) -> int:
        if not styles_dir.exists():
            if not is_plugin:
                logger.debug("[SegmentRegistry] Styles directory not found: %s", styles_dir)
            return 0

        loaded = 0
        for json_file in styles_dir.glob("*.json"):
            if json_file.name.startswith("_"):
                continue

            try:
                with open(json_file, encoding="utf-8") as f:
                    style_def = json.load(f)

                type_name = style_def.get("type")
                if not type_name:
                    logger.warning("[SegmentRegistry] Missing type in style %s", json_file)
                    continue

                if type_name in self._styles:
                    if style_def.get("override") or style_def.get("allow_override"):
                        logger.info("[SegmentRegistry] Overriding style schema: %s from %s", type_name, json_file)
                    else:
                        logger.warning("[SegmentRegistry] Duplicate style '%s' skipped: %s", type_name, json_file)
                        continue

                if is_plugin:
                    style_def = {
                        **style_def,
                        "_is_plugin": True,
                        "_source_path": str(source_root) if source_root else None,
                        "_manifest_path": str(json_file),
                    }

                self._styles[type_name] = style_def
                loaded += 1
                logger.debug("[SegmentRegistry] Loaded style schema: %s", type_name)
            except json.JSONDecodeError as e:
                logger.error("[SegmentRegistry] Invalid JSON in %s: %s", json_file, e)
            except Exception as e:
                logger.error("[SegmentRegistry] Failed to load %s: %s", json_file, e)

        return loaded

    def _load_plugins_from_path(self, plugin_path: Path) -> int:
        plugin_path = plugin_path.expanduser().resolve()
        if not plugin_path.exists():
            return 0

        if plugin_path in self._loaded_plugin_paths:
            return 0

        types_dir = plugin_path / "segments" / "types"
        styles_dir = plugin_path / "segments" / "styles"
        loaded_types = self._load_types_from_dir(types_dir, is_plugin=True, source_root=plugin_path)
        loaded_styles = self._load_styles_from_dir(styles_dir, is_plugin=True, source_root=plugin_path)
        self._loaded_plugin_paths.add(plugin_path)
        return loaded_types + loaded_styles

    def _discover_from_path(self, path: Path) -> None:
        path = path.expanduser().resolve()
        if not path.exists():
            return
        self._current_discovery_is_plugin = True
        self._current_plugin_root = path
        try:
            self._load_plugins_from_path(path)
        finally:
            self._current_discovery_is_plugin = False
            self._current_plugin_root = None

    def _resolve_alias(self, type_name: str) -> str:
        return type_name

    def canonicalize_type_name(self, type_name: str | None) -> str:
        if type_name is None:
            return ""
        normalized = str(type_name).strip().lower()
        if not normalized:
            return ""
        self._ensure_loaded()
        return self._resolve_alias(normalized)

    # =========================================================================
    # Public API
    # =========================================================================

    def get_type(self, type_name: str) -> dict[str, Any] | None:
        canonical = self.canonicalize_type_name(type_name)
        return self._types.get(canonical)

    def has_type(self, type_name: str) -> bool:
        canonical = self.canonicalize_type_name(type_name)
        return canonical in self._types

    def list_types(self) -> list[str]:
        self._ensure_loaded()
        return list(self._types.keys())

    def list_types_with_metadata(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        result: list[dict[str, Any]] = []
        for type_name, type_def in self._types.items():
            result.append(
                {
                    "type_name": type_name,
                    "display_name": type_def.get("display_name"),
                    "description": type_def.get("description"),
                    "is_plugin": type_def.get("_is_plugin", False),
                    "source_path": type_def.get("_source_path"),
                    "manifest_path": type_def.get("_manifest_path"),
                }
            )
        return result

    def get_all_types(self) -> dict[str, dict[str, Any]]:
        self._ensure_loaded()
        return self._types.copy()

    # =========================================================================
    # Plugin Extension API
    # =========================================================================

    def add_plugin_path(self, path: Path, *, discover: bool = True) -> bool:
        added = super().add_plugin_path(path, discover=False)
        if not added:
            return False
        if discover:
            self._load_plugins_from_path(Path(path))
        return True

    def discover_plugins(self) -> int:
        type_before = len(self._types)
        style_before = len(self._styles)
        for plugin_path in self._plugin_paths:
            self._load_plugins_from_path(Path(plugin_path))
        loaded_types = len(self._types) - type_before
        loaded_styles = len(self._styles) - style_before
        return max(0, loaded_types) + max(0, loaded_styles)

    def list_plugin_paths(self) -> list[Path]:
        return super().list_plugin_paths()
