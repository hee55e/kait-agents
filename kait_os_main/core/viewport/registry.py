"""
ViewportSlotRegistry - RegistryBase 상속으로 표준화된 슬롯 레지스트리

Pattern Unification: RegistryBase[T] 상속으로 다른 KAIT 레지스트리와 일관성 확보
- get_instance(): 표준 싱글톤 접근자
- reset_instance(): 테스트 지원
- manifest 기반 자동 발견
"""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from typing import ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

from .base import BaseViewportSession

logger = logging.getLogger(__name__)


class ViewportSlotRegistry(RegistryBase[BaseViewportSession]):
    """
    manifest.json 기반 슬롯 자동 발견 및 등록 - RegistryBase 상속.

    싱글톤 패턴 + 스레드 안전.

    Usage:
        registry = ViewportSlotRegistry.get_instance()
        manifest = registry.get_manifest("browser")
        session_class = registry.get_session_class("browser")
    """

    # Singleton state (override for proper typing)
    _instance: ClassVar[ViewportSlotRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseViewportSession
    _manifest_required_keys: ClassVar[set[str]] = {"slot_type"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"

    # Custom: type_name key is "slot_type" in this registry
    _type_name_key: ClassVar[str] = "slot_type"
    _entry_point_key: ClassVar[str] = "entry_point"
    _class_name_key: ClassVar[str] = "class_name"

    def __init__(self) -> None:
        super().__init__()
        # Complete initialization (must be last)
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return viewport slot discovery paths."""
        return [Path(__file__).parent / "slots"]

    # -------------------------------------------------------------------------
    # Override RegistryBase for viewport-specific module loading
    # -------------------------------------------------------------------------
    def _register_from_manifest(self, manifest_path: Path) -> None:
        """Override for viewport-specific manifest loading."""
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))

        slot_type = manifest_data.get("slot_type")
        if not slot_type:
            raise ValueError(f"Missing 'slot_type' in {manifest_path}")

        # Skip if already registered
        if slot_type in self._registry:
            logger.warning(f"[ViewportSlotRegistry] Slot type '{slot_type}' already registered, skipping")
            return

        # Dynamic class loading
        entry_point = manifest_data.get("entry_point", "session.py")
        class_name = manifest_data.get("class_name")

        if class_name:
            module_path = manifest_path.parent / entry_point
            is_plugin = getattr(self, "_current_discovery_is_plugin", False)
            # Native built-ins are importable without a source .py payload.
            # Keep external plugin discovery bound to its on-disk entry point.
            if not is_plugin or module_path.exists():
                if is_plugin:
                    import importlib

                    module_name = self._resolve_plugin_module_path(manifest_path, entry_point)
                    module = importlib.import_module(module_name)
                    slot_class = getattr(module, class_name, None)
                    if slot_class is None:
                        raise AttributeError(f"Class '{class_name}' not found in '{module_name}'")
                else:
                    slot_class = self._load_class(module_path, class_name)
                manifest_with_path = self._attach_manifest_metadata(manifest_data, manifest_path)
                self.register(slot_type, slot_class, manifest=manifest_with_path)
            else:
                logger.warning(f"[ViewportSlotRegistry] Entry point not found: {module_path}")
                # Still register manifest without class
                self._manifests[slot_type] = self._attach_manifest_metadata(manifest_data, manifest_path)
        else:
            # Manifest-only registration (no class)
            self._manifests[slot_type] = self._attach_manifest_metadata(manifest_data, manifest_path)

    def _load_class(self, module_path: Path, class_name: str) -> type[BaseViewportSession]:
        """
        Load class from Python module using standard import mechanism.

        This uses importlib.import_module instead of spec_from_file_location
        to properly support relative imports in the loaded module.
        """
        # Convert file path to module path
        # e.g., /path/to/kait_os_main/core/viewport/slots/browser/session.py
        #    -> kait_os_main.core.viewport.slots.browser.session

        parts = module_path.parts

        # Try to find 'kait_os_main' first (preferred)
        try:
            kait_idx = parts.index("kait_os_main")
            # Include 'kait_os_main' in the module path
            module_parts = list(parts[kait_idx:])
            module_parts[-1] = module_parts[-1].replace(".py", "")
            module_name = ".".join(module_parts)
        except ValueError:
            # Fallback: try to find 'core' (deprecated or testing environment)
            try:
                core_idx = parts.index("core")
                module_parts = list(parts[core_idx:])
                module_parts[-1] = module_parts[-1].replace(".py", "")
                module_name = ".".join(module_parts)
            except ValueError:
                raise ImportError(f"Cannot determine module path for {module_path}")

        try:
            module = importlib.import_module(module_name)
        except ImportError as e:
            raise ImportError(f"Cannot import module '{module_name}' from {module_path}: {e}")

        cls = getattr(module, class_name, None)
        if cls is None:
            raise AttributeError(f"Class '{class_name}' not found in {module_path}")

        if not issubclass(cls, BaseViewportSession):
            raise TypeError(f"Class '{class_name}' must inherit from BaseViewportSession")

        return cls

    @classmethod
    def reset(cls) -> None:
        """Backward-compatible alias for reset_instance()."""
        cls.reset_instance()

    # -------------------------------------------------------------------------
    # Viewport-specific API (uses RegistryBase internals)
    # -------------------------------------------------------------------------
    def get_slot_manifest(self, slot_type: str) -> dict | None:
        """슬롯 manifest 조회 (별칭)"""
        return self.get_manifest(slot_type)

    def get_session_class(self, slot_type: str) -> type[BaseViewportSession] | None:
        """세션 클래스 조회"""
        # Ensure registry is initialized
        self._initialize()
        return self.get_class(slot_type)

    def get_available_slot_types(self) -> list[str]:
        """사용 가능한 슬롯 타입 목록 (별칭)"""
        return self.get_slot_types()

    def list_available_slots(self) -> list[dict]:
        """
        프론트엔드에 전달할 슬롯 목록.

        Returns:
            list: [{"type": "browser", "title": "Browser", "icon": "Globe", ...}, ...]
        """
        result = []
        with self._registry_lock:
            manifests_snapshot = dict(self._manifests)

        for slot_type, manifest in manifests_snapshot.items():
            capabilities = manifest.get("capabilities", {})
            result.append(
                {
                    "type": slot_type,
                    "title": manifest.get("title", slot_type.capitalize()),
                    "icon": manifest.get("icon", "Box"),
                    "description": manifest.get("description", ""),
                    "singleton": capabilities.get("singleton", False),
                    "closable": capabilities.get("closable", True),
                    "ai_controllable": capabilities.get("ai_controllable", True),
                    "requires_backend": capabilities.get("requires_backend", True),
                }
            )
        return result

    def get_slot_types(self) -> list[str]:
        """등록된 슬롯 타입 목록"""
        return self.list_types()

    def is_singleton(self, slot_type: str) -> bool:
        """싱글톤 여부 확인"""
        manifest = self.get_manifest(slot_type) or {}
        return manifest.get("capabilities", {}).get("singleton", False)

    def get_tools(self, slot_type: str) -> list[str]:
        """슬롯에 연결된 UTCP 도구 목록"""
        manifest = self.get_manifest(slot_type) or {}
        return manifest.get("tools", [])
