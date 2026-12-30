"""
Connector Registry - 커넥터 중앙 관리

Facade 역할:
- mixin 조립 및 싱글톤 초기화
- 전역 epoch 관리
- 외부 진입점(`connector_registry`) 유지
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.services.system import app_paths

from .registry_mixins import (
    ConnectorConnectionMixin,
    ConnectorHandlerMixin,
    ConnectorManifestMixin,
    ConnectorTokenMixin,
    ConnectorUtilityMixin,
)

logger = logging.getLogger(__name__)


class ConnectorRegistry(
    ConnectorConnectionMixin,
    ConnectorTokenMixin,
    ConnectorUtilityMixin,
    ConnectorHandlerMixin,
    ConnectorManifestMixin,
    RegistryBase[dict[str, Any]],
):
    """커넥터 중앙 레지스트리 facade."""

    _instance: ClassVar[ConnectorRegistry | None] = None
    _base_class: ClassVar[type] = object
    _manifest_required_keys: ClassVar[set[str]] = set()
    _manifest_glob_pattern: ClassVar[str] = "*.json"
    _type_name_key: ClassVar[str] = "connector_id"
    _registry_epoch: ClassVar[int] = 0

    def __init__(self, manifest_path: Path | None = None) -> None:
        if hasattr(self, "_handlers"):
            return
        super().__init__()
        self._manifest_path = manifest_path or (app_paths.get_package_root() / "connectors" / "manifest.json")
        self._manifest_lock = threading.RLock()
        self._connector_sources: dict[str, Path] = {}
        self._handlers: dict[str, Any] = {}
        self._handlers_lock = threading.RLock()
        self._handler_registry = None
        self._complete_init()

        logger.info("ConnectorRegistry initialized (manifest: %s)", self._manifest_path)

    @classmethod
    def increment_epoch(cls) -> int:
        """커넥터 상태 변경 시 에포크를 증가시켜 캐시 무효화를 알림"""
        cls._registry_epoch += 1
        return cls._registry_epoch

    @classmethod
    def get_epoch(cls) -> int:
        """현재 에포크 반환"""
        return cls._registry_epoch


connector_registry = ConnectorRegistry.get_instance()
