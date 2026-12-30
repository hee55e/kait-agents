"""
Connector Handler Registry - manifest 기반 커넥터 핸들러 레지스트리.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from .base import ConnectorHandler

logger = logging.getLogger(__name__)


class ConnectorHandlerRegistry(RegistryBase[type[ConnectorHandler]]):
    """
    ConnectorHandler registry (class-based).

    manifest.json 기반으로 ConnectorHandler 클래스를 자동 발견합니다.
    type_name 키는 connector_type을 사용합니다.
    """

    _instance: ClassVar[ConnectorHandlerRegistry | None] = None

    _base_class: ClassVar[type] = ConnectorHandler
    _manifest_required_keys: ClassVar[set[str]] = {"connector_type", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"
    _type_name_key: ClassVar[str] = "connector_type"

    def __init__(self) -> None:
        if hasattr(self, "_failed_handlers"):
            return
        super().__init__()
        self._failed_handlers: dict[str, str] = {}
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        return [Path(__file__).parent / "types"]

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        return cls

    def register(
        self,
        name: str,
        type_class: type[ConnectorHandler],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        if manifest:
            setattr(type_class, "_manifest", dict(manifest))
        super().register(name, type_class, manifest=manifest, override=override)

    def get(self, name: str, *, create_instance: bool = True) -> type[ConnectorHandler] | None:
        with self._registry_lock:
            return self._registry.get(name)

    def _resolve_module_path_for_manifest(self, manifest_path: Path, entry_point: str) -> str:
        """Allow dotted module paths in entry_point."""
        if "." in entry_point and not entry_point.endswith(".py"):
            return entry_point
        return super()._resolve_module_path_for_manifest(manifest_path, entry_point)

    def create_handler(self, connector_type: str) -> ConnectorHandler | None:
        handler_cls = self.get(connector_type)
        if not handler_cls:
            return None
        return handler_cls()

    def get_metadata(self, connector_type: str) -> dict[str, Any] | None:
        return self.get_manifest(connector_type)

    @property
    def registered_connector_types(self) -> list[str]:
        return self.list_types()

