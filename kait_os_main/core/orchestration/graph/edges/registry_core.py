"""Strict edge registry core."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

from .base import EdgeBase


class EdgeRegistryCore(RegistryBase[type[EdgeBase]]):
    """Strict, manifest-driven registry for canonical edge implementations."""

    _base_class: ClassVar[type] = EdgeBase
    _manifest_required_keys: ClassVar[set[str]] = {"type_name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "type_name"

    def __init__(self) -> None:
        super().__init__()
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "types"]

    def _create_instance(self, cls: type[EdgeBase], manifest: dict[str, Any]) -> type[EdgeBase]:
        """Edge registry stores classes, not instances."""
        return cls

    def get(self, edge_type: str, *, create_instance: bool = True) -> type[EdgeBase] | None:
        """Get edge class by canonical type name."""
        return super().get_class(edge_type)
