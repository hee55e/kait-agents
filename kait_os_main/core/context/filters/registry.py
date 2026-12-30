"""
FilterRegistry - Unified registry for context filters.

RegistryBase 상속으로 표준화된 manifest 기반 필터 발견 및 플러그인 지원.
기존 ContextBuilder의 필터 발견 로직을 대체합니다.

Usage:
    registry = FilterRegistry.get_instance()
    filter_class = registry.get("corpus")
    all_filters = registry.list_types()
"""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

logger = logging.getLogger(__name__)


class FilterRegistry(RegistryBase[type]):
    """
    Thread-safe, manifest-driven registry for context filters.

    Inherits standardized pattern from RegistryBase:
    - get_instance(): Thread-safe singleton
    - reset_instance(): Testing support
    - add_plugin_path(): Plugin extensibility
    - Manifest-based auto-discovery

    Note: Filters don't have a common base class (deprecated design).
    Each filter is a class with an `apply()` method.
    """

    # Singleton state
    _instance: ClassVar[FilterRegistry | None] = None

    # Configuration - no base class check (filters are ad-hoc)
    _base_class: ClassVar[type] = object
    _manifest_required_keys: ClassVar[set[str]] = {"filter_type", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"

    # Custom key for filter type
    _type_name_key: ClassVar[str] = "filter_type"

    def __init__(self) -> None:
        # Prevent re-initialization on subsequent singleton access
        if hasattr(self, "_output_type_map"):
            return
        super().__init__()
        # output_type -> list of filter_types mapping
        self._output_type_map: dict[str, list[str]] = {}
        # Complete initialization (must be last)
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return filter discovery paths."""
        return [Path(__file__).parent]

    def _reset_state_for_refresh(self) -> None:
        super()._reset_state_for_refresh()
        self._output_type_map.clear()

    def _register_from_manifest(self, manifest_path: Path) -> None:
        """Override for filter-specific manifest loading."""
        # Discovery/reload owns failure recording. Never turn rejection into a
        # normal return: callers would publish it as a successful activation.
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))

        filter_type = manifest_data.get("filter_type")
        entry_point = manifest_data.get("entry_point")
        class_name = manifest_data.get("class_name")
        output_type = manifest_data.get("output_type", "other")

        if not filter_type or not entry_point or not class_name:
            raise ValueError(
                f"Invalid filter manifest at {manifest_path}: missing filter_type, entry_point, or class_name"
            )

        # Load the filter class
        module_dir = manifest_path.parent

        if getattr(self, "_current_discovery_is_plugin", False):
            module_name = self._resolve_plugin_module_path(manifest_path, entry_point)
        else:
            filters_root = Path(__file__).parent
            relative_path = module_dir.relative_to(filters_root)
            module_parts = (
                ["kait_os_main", "core", "context", "filters"] + list(relative_path.parts) + [Path(entry_point).stem]
            )
            module_name = ".".join(module_parts)

        def validate_candidate(module):
            candidate = getattr(module, class_name, None)
            if not isinstance(candidate, type):
                raise TypeError(f"Filter class '{class_name}' not found in '{module_name}'")
            check = getattr(candidate, "validate_runtime_dependencies", None)
            if check is None:
                return
            if not callable(check) or inspect.iscoroutinefunction(check):
                raise TypeError("validate_runtime_dependencies must be a synchronous class/static method")
            result = check()
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError("validate_runtime_dependencies must not return an awaitable")
            if result is not None:
                raise TypeError("validate_runtime_dependencies must return None or raise")

        existing_class = self.get_class(filter_type)
        fresh_load = bool(getattr(self, "_current_discovery_is_plugin", False)) or existing_class is not None
        module = self._import_registry_module(
            module_name, fresh=fresh_load, validate_module=validate_candidate,
        )
        filter_class = getattr(module, class_name)

        # Register using parent's register method (output_type index is handled in register())
        manifest_with_path = self._attach_manifest_metadata(manifest_data, manifest_path)
        # 프론트/API에서 경로 파싱 없이 base/custom 구분 가능하도록 표준 메타데이터를 부여
        manifest_with_path.setdefault("filter_variant", self._infer_filter_variant(manifest_path))
        self.register(filter_type, filter_class, manifest=manifest_with_path)

        logger.debug("[FilterRegistry] Loaded filter: %s (%s) -> %s", filter_type, class_name, output_type)

    @staticmethod
    def _infer_filter_variant(manifest_path: Path) -> str:
        """
        Infer filter variant from manifest path structure.
        - .../base/...   -> base
        - .../custom/... -> custom
        - .../sandbox/... -> sandbox
        """
        normalized_parts = [part.lower() for part in manifest_path.parts]
        if "sandbox" in normalized_parts:
            return "sandbox"
        if "custom" in normalized_parts:
            return "custom"
        if "base" in normalized_parts:
            return "base"
        return "unknown"

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Override: Store class, not instance. Instances are created per-request."""
        return cls

    def register(
        self,
        name: str,
        type_class: type,
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        """Register filter class and index by output_type."""
        super().register(name, type_class, manifest=manifest, override=override)

        output_type = "other"
        if manifest:
            output_type = manifest.get("output_type", "other")

        with self._registry_lock:
            self._output_type_map.setdefault(output_type, [])
            if name not in self._output_type_map[output_type]:
                self._output_type_map[output_type].append(name)

    def get(self, filter_type: str, *, create_instance: bool = True) -> type | None:
        """Get filter class by type."""
        with self._registry_lock:
            return self._registry.get(filter_type)

    # -------------------------------------------------------------------------
    # Filter-specific API
    # -------------------------------------------------------------------------
    def get_by_output_type(self, output_type: str) -> list[str]:
        """Get all filter types that produce a specific output_type."""
        with self._registry_lock:
            return list(self._output_type_map.get(output_type, []))

    def get_all_output_types(self) -> list[str]:
        """Get all registered output types."""
        with self._registry_lock:
            return list(self._output_type_map.keys())

    def get_filter_manifest(self, filter_type: str) -> dict[str, Any] | None:
        """Get filter manifest by type."""
        return self.get_manifest(filter_type)

    def list_filters_grouped(self) -> dict[str, list[dict[str, Any]]]:
        """List all filters grouped by output_type."""
        result: dict[str, list[dict[str, Any]]] = {}
        with self._registry_lock:
            for output_type, filter_types in self._output_type_map.items():
                result[output_type] = []
                for ft in filter_types:
                    manifest = self._manifests.get(ft, {})
                    result[output_type].append(
                        {
                            "filter_type": ft,
                            "name": manifest.get("name", ft),
                            "description": manifest.get("description", ""),
                            "manifest": manifest,
                        }
                    )
        return result


# -------------------------------------------------------------------------
# Backward-compatible module-level accessor
# -------------------------------------------------------------------------
def get_filter_registry() -> FilterRegistry:
    """Get the singleton FilterRegistry instance."""
    return FilterRegistry.get_instance()
