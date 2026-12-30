"""
SessionRegistry - 세션 타입 중앙 레지스트리

DSL-ready: Inherits from RegistryBase for standardized pattern.
세션 타입을 등록하고 인스턴스를 생성하는 중앙 관리자.
"""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.registry_base import RegistryBase

from .base.base_session import BaseSession

logger = logging.getLogger(__name__)


class SessionRegistry(RegistryBase[type[BaseSession]]):
    """
    Session Type Registry - 스레드 안전 싱글톤

    Inherits standardized pattern from RegistryBase:
    - get_instance(): Thread-safe singleton
    - reset_instance(): Testing support
    - Manifest-based auto-discovery

    Note: Sessions are instantiated with constructor args (session_id, db, owner_id)
          so this registry stores classes, not instances.
    """

    # Singleton state (override for proper typing)
    _instance: ClassVar[SessionRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseSession
    _manifest_required_keys: ClassVar[set[str]] = {"type_name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"

    def __init__(self) -> None:
        super().__init__()
        # Complete initialization (must be last)
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return session type discovery paths."""
        return [Path(__file__).parent]

    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:
        """Override: Store class, not instance. Context-dependent instantiation used."""
        return cls

    def _register_from_manifest(self, manifest_path: Path) -> None:
        """manifest.json에서 세션 타입 등록"""
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))

        required_keys = {"type_name", "entry_point", "class_name"}
        missing = required_keys - manifest_data.keys()
        if missing:
            raise ValueError(f"Manifest missing keys {missing} at {manifest_path}")

        type_name = manifest_data["type_name"]
        entry_point = manifest_data["entry_point"]
        class_name = manifest_data["class_name"]

        # 동적 import (core/plugin-aware)
        if getattr(self, "_current_discovery_is_plugin", False):
            module_path = self._resolve_plugin_module_path(manifest_path, entry_point)
        else:
            module_dir = manifest_path.parent.name  # personal, world
            module_path = f"kait_os_main.core.sessions.{module_dir}.{Path(entry_point).with_suffix('').stem}"

        module = importlib.import_module(module_path)
        session_class = getattr(module, class_name, None)

        if session_class is None:
            raise AttributeError(f"Class '{class_name}' not found in '{module_path}'")

        manifest_with_path = self._attach_manifest_metadata(manifest_data, manifest_path)
        self.register(type_name, session_class, manifest=manifest_with_path)
        logger.info(f"[SessionRegistry] Loaded '{type_name}' from manifest")

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def register(self, name: str, session_class: type, *, manifest: dict[str, Any] | None = None) -> None:
        """세션 타입 등록

        Args:
            name: 세션 타입 이름 ("personal", "world" 등)
            session_class: 세션 클래스 (BaseSession 상속)
            manifest: 메타데이터 (선택)
        """
        if not isinstance(session_class, type) or not issubclass(session_class, BaseSession):
            raise TypeError(f"Session class for '{name}' must inherit BaseSession")

        if self.get_class(name) is not None:
            logger.warning(f"[SessionRegistry] Overriding session type: '{name}'")

        super().register(name, session_class, manifest=manifest, override=True)
        logger.info(f"[SessionRegistry] Registered: '{name}' -> {session_class.__name__}")

    def create(self, session_type: str, session_id: UUID, db: AsyncSession, owner_id: UUID, **kwargs) -> BaseSession:
        """세션 인스턴스 생성

        Args:
            session_type: 세션 타입 ("personal", "world")
            session_id: 세션 ID
            db: DB 세션
            owner_id: 소유자 ID
            **kwargs: 추가 파라미터 (WorldSession의 경우 session_type 등)

        Returns:
            BaseSession 인스턴스

        Raises:
            ValueError: 알 수 없는 세션 타입
        """
        with self._registry_lock:
            session_class = self._registry.get(session_type)

        if not session_class:
            available = self.list_types()
            raise ValueError(f"Unknown session type: '{session_type}'. Available types: {available}")

        return session_class(session_id, db, owner_id, **kwargs)

    def get_class(self, session_type: str) -> type | None:
        """세션 클래스 반환 (인스턴스화 없이)"""
        with self._registry_lock:
            return self._registry.get(session_type)

    def can_handle(self, session_type: str) -> bool:
        """해당 타입 처리 가능 여부"""
        with self._registry_lock:
            return session_type in self._registry

    def list_types(self) -> list[str]:
        """등록된 모든 세션 타입"""
        with self._registry_lock:
            return list(self._registry.keys())

    def get_manifest(self, session_type: str) -> dict[str, Any] | None:
        """세션 타입의 메타데이터 반환"""
        with self._registry_lock:
            manifest = self._manifests.get(session_type)
            return dict(manifest) if manifest else None

    def describe_all(self) -> dict[str, dict[str, Any]]:
        """모든 세션 타입 설명"""
        with self._registry_lock:
            result = {}
            for name in self._registry:
                manifest = self._manifests.get(name, {})
                result[name] = {"type_name": name, "class_name": self._registry[name].__name__, **manifest}
            return result


# 전역 싱글톤 인스턴스 (backward compatibility)
# Prefer: SessionRegistry.get_instance()
session_registry = SessionRegistry.get_instance()
