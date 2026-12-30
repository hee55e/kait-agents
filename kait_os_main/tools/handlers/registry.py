# kait_os_main/tools/handlers/registry.py
"""
UTCP Handler Registry - RegistryBase 상속으로 표준화된 싱글톤 레지스트리

DSL 준비: Handler별 인스턴스 생성 로직을 manifest.json으로 관리
if-else 체인 제거, 확장 가능한 아키텍처

Pattern Unification: RegistryBase[T] 상속으로 다른 KAIT 레지스트리와 일관성 확보
- get_instance(): 표준 싱글톤 접근자
- reset_instance(): 테스트 지원
- manifest 기반 자동 발견
- add_plugin_path(): 플러그인 경로 추가

Usage:

    # Get handler instance
    registry = get_handler_registry()
    handler = registry.get_handler("http", context)
    result = await handler.execute(provider, args, manual, context)

    # Plugin extension
    registry.add_plugin_path(Path("/path/to/user/handlers"), discover=True)
"""

from __future__ import annotations

import json
import logging
import time
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.system.path_provider import is_packaged_runtime

from .base import (
    BaseHandler,
    HandlerContext,
    HandlerNotFoundError,
    HandlerValidationError,
)
from kait_os_main.tools.tool_context import get_tool_execution_context

logger = logging.getLogger(__name__)


def _coerce_string_list(value: Any, *, fallback: list[str] | None = None) -> list[str]:
    if value is None:
        return list(fallback) if fallback else []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (set, frozenset, tuple)):
        return [str(item) for item in sorted(value)]
    if not isinstance(value, list):
        return [str(value)]
    return [str(item) for item in value]


def _coerce_string_set(value: Any, *, fallback: set[str] | None = None) -> set[str]:
    if value is None:
        return set(fallback) if fallback else set()
    if isinstance(value, str):
        return {value}
    if isinstance(value, (set, frozenset, tuple)):
        return {str(item) for item in value}
    if isinstance(value, list):
        return {str(item) for item in value}
    return {str(value)}


def _coerce_handler_manifest_value(
    manifest: dict[str, Any] | None,
    *,
    key: str,
    fallback: Any,
) -> Any:
    if manifest is None:
        return fallback
    value = manifest.get(key, fallback)
    if value is None:
        return fallback
    if isinstance(value, str) and not value.strip():
        return fallback
    return value


def _extract_handler_metadata(
    handler_class: type[BaseHandler],
    manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    category = str(
        _coerce_handler_manifest_value(
            manifest,
            key="category",
            fallback=getattr(handler_class, "CATEGORY", "simple"),
        )
    )
    required_extras = _coerce_string_list(
        _coerce_handler_manifest_value(
            manifest,
            key="required_extras",
            fallback=getattr(handler_class, "REQUIRED_EXTRAS", set()),
        )
    )
    provider_types = _coerce_string_list(
        _coerce_handler_manifest_value(
            manifest,
            key="provider_types",
            fallback=getattr(handler_class, "PROVIDER_TYPES", set()),
        )
    )
    return {
        "class_name": handler_class.__name__,
        "module": handler_class.__module__,
        "category": category,
        "required_extras": required_extras,
        "provider_types": provider_types,
    }


def _find_handler_name_by_class(
    handler_class_map: dict[str, type[BaseHandler]],
    handler_class: type[BaseHandler],
) -> str | None:
    for handler_name, mapped_class in handler_class_map.items():
        if mapped_class is handler_class:
            return handler_name
    return None


def _handler_manifest_path_key(manifest: dict[str, Any] | None) -> str | None:
    if not manifest:
        return None
    value = manifest.get("_manifest_path")
    if value is None:
        return None
    return str(value)


def _is_same_handler_registration(
    *,
    existing_class: type[BaseHandler],
    incoming_class: type[BaseHandler],
    existing_manifest: dict[str, Any] | None,
    incoming_manifest: dict[str, Any] | None,
) -> bool:
    if existing_class is incoming_class:
        return True

    existing_class_name = str(existing_manifest.get("class_name") if existing_manifest else "") or existing_class.__name__
    incoming_class_name = str(incoming_manifest.get("class_name") if incoming_manifest else "") or incoming_class.__name__
    if existing_class_name != incoming_class_name:
        return False

    existing_manifest_path = _handler_manifest_path_key(existing_manifest)
    incoming_manifest_path = _handler_manifest_path_key(incoming_manifest)
    if existing_manifest_path or incoming_manifest_path:
        return existing_manifest_path == incoming_manifest_path

    return (existing_class.__module__, existing_class.__qualname__) == (incoming_class.__module__, incoming_class.__qualname__)


def _validate_required_extras(
    *,
    provider_type: str,
    context: HandlerContext,
    handler: BaseHandler,
    required_extras: set[str] | list[str],
) -> None:
    error = None
    if type(handler).validate_context is not BaseHandler.validate_context:
        error = handler.validate_context(context)
    missing = []
    for key in _coerce_string_set(required_extras):
        if key == "db":
            if context.db is None:
                missing.append(key)
            continue
        if key not in context.extras or context.extras[key] is None:
            missing.append(key)

    if missing:
        error = f"Missing required extras: {', '.join(sorted(missing))}"

    if error:
        raise HandlerValidationError(
            f"Handler validation failed for '{provider_type}': {error}",
            provider_type=provider_type,
        )


def _manifest_with_metadata_fallback(
    metadata: dict[str, Any],
    manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    Keep API shape stable by overlaying normalized metadata.

    Previous behavior used raw manifest when available, while legacy callers still
    expected normalized metadata keys. This guarantees both compatibility and SSOT.
    """
    merged = dict(metadata)
    if manifest:
        merged.update(dict(manifest))
    return merged


@dataclass(frozen=True, slots=True)
class _HandlerRegistrySnapshotPayload:
    """Version-keyed immutable snapshot payload shared between snapshots."""

    version: int
    provider_type_map: Mapping[str, type[BaseHandler]]
    handler_classes: Mapping[str, type[BaseHandler]]
    manifests: Mapping[str, Mapping[str, Any]]
    class_to_handler_name: Mapping[type[BaseHandler], str]


class HandlerRegistrySnapshot:
    """Request-scoped immutable view of handler mappings."""

    def __init__(
        self,
        *,
        payload: _HandlerRegistrySnapshotPayload,
    ) -> None:
        self.version = payload.version
        self.created_at = time.time()
        self._provider_type_map = payload.provider_type_map
        self._handler_classes = payload.handler_classes
        self._manifests = payload.manifests
        self._class_to_handler_name = payload.class_to_handler_name
        self._handler_instances: dict[str, BaseHandler] = {}

    def _get_manifest_for_class(self, handler_class: type[BaseHandler]) -> dict[str, Any] | None:
        handler_name = self._class_to_handler_name.get(handler_class)
        if handler_name is None:
            return None
        manifest = self._manifests.get(handler_name)
        return dict(manifest) if manifest else None

    def _get_handler_meta(self, handler_class: type[BaseHandler]) -> dict[str, Any]:
        manifest = self._get_manifest_for_class(handler_class)
        return _extract_handler_metadata(
            handler_class=handler_class,
            manifest=manifest,
        )

    def has_handler(self, provider_type: str) -> bool:
        return provider_type in self._provider_type_map

    def list_provider_types(self) -> set[str]:
        return set(self._provider_type_map.keys())

    def list_handlers(self) -> list[str]:
        return list(self._handler_classes.keys())

    def get_handler_info(self, provider_type: str) -> dict[str, object] | None:
        """Get generation-coherent handler metadata by provider type."""
        handler_class = self._provider_type_map.get(provider_type)
        if handler_class is None:
            return None
        manifest = self._get_manifest_for_class(handler_class)
        info = self._get_handler_meta(handler_class)
        if manifest:
            info["manifest"] = manifest
        return info

    def get_required_extras(self, provider_type: str) -> set[str]:
        info = self.get_handler_info(provider_type)
        return _coerce_string_set(info.get("required_extras") if isinstance(info, dict) else None)

    def get_handler(
        self,
        provider_type: str,
        context: HandlerContext,
        validate: bool = True,
    ) -> BaseHandler:
        handler_class = self._provider_type_map.get(provider_type)
        if handler_class is None:
            available = sorted(self.list_provider_types())
            raise HandlerNotFoundError(
                f"No handler registered for provider type: '{provider_type}'. Available types: {available}",
                provider_type=provider_type,
            )

        handler_meta = self._get_handler_meta(handler_class)

        if handler_meta["category"] == "simple":
            handler = self._handler_instances.get(provider_type)
            if handler is None:
                handler = handler_class(timeout_seconds=context.timeout_seconds)
                self._handler_instances[provider_type] = handler
        else:
            handler = handler_class(timeout_seconds=context.timeout_seconds)

        if validate:
            _validate_required_extras(
                provider_type=provider_type,
                context=context,
                handler=handler,
                required_extras=handler_meta["required_extras"],
            )
        return handler


class HandlerRegistry(RegistryBase[type[BaseHandler]]):
    """
    Thread-safe singleton registry for UTCP handlers - RegistryBase 상속.

    Manifest-based auto-discovery only.

    Note: 이 레지스트리는 Handler 클래스를 저장합니다 (인스턴스가 아님).
          get_handler()로 인스턴스를 생성합니다.

    특징:
    - provider_type → handler_class 다대일 매핑 (여러 provider_type이 하나의 handler를 공유)
    - additional_handlers 지원 (하나의 manifest에서 여러 handler 정의)
    """

    # Singleton state (override for proper typing)
    _instance: ClassVar[HandlerRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseHandler
    _manifest_required_keys: ClassVar[set[str]] = {"handler_name", "provider_types", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"

    # Custom keys for this registry
    _type_name_key: ClassVar[str] = "handler_name"
    _entry_point_key: ClassVar[str] = "entry_point"
    _class_name_key: ClassVar[str] = "class_name"

    def __init__(self) -> None:
        # Prevent re-initialization on subsequent singleton access
        if hasattr(self, "_provider_type_map"):
            return
        super().__init__()
        # provider_type -> handler_class mapping (many-to-one)
        self._provider_type_map: dict[str, type[BaseHandler]] = {}
        # handler_name -> handler_class (for describe_all)
        self._handler_classes: dict[str, type[BaseHandler]] = {}
        # provider_type -> handler_instance cache (simple handlers only)
        self._handler_instances: dict[str, BaseHandler] = {}
        self._snapshot_payload: _HandlerRegistrySnapshotPayload | None = None
        self._snapshot_payload_version: int = -1
        # Complete initialization (must be last)
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return handler discovery paths, supporting frozen environments."""
        if is_packaged_runtime():
            # In PyInstaller, we must look in the extracted bundle directory (_MEIPASS)
            from kait_os_main.core.system.path_provider import get_bundle_root
            # Handlers are in kait_os_main/utcp/handlers (Wait, no it is kait_os_main/tools/handlers)
            # Review file structure: registry.py is in kait_os_main/tools/handlers
            # So looking for siblings.
            return [get_bundle_root() / "kait_os_main" / "tools" / "handlers"]
            
        return [Path(__file__).parent]

    def _initialize(self) -> None:
        """Override to register handlers."""
        if self._initialized:
            return

        with self._registry_lock:
            if self._initialized:
                return

            # Manifest-based discovery
            self._discover_from_manifests()
            self._initialized = True

            logger.info(
                "[HandlerRegistry] Initialized with %d handlers, %d provider types: %s",
                len(self._handler_classes),
                len(self._provider_type_map),
                list(self._provider_type_map.keys()),
            )

    def _reset_state_for_refresh(self) -> None:
        super()._reset_state_for_refresh()
        self._provider_type_map.clear()
        self._handler_classes.clear()
        self._handler_instances.clear()
        self._snapshot_payload = None
        self._snapshot_payload_version = -1

    def _get_handler_manifest(self, handler_name: str) -> dict[str, Any] | None:
        manifest = self._manifests.get(handler_name)
        return dict(manifest) if manifest else None

    def _get_handler_for_class(self, handler_class: type[BaseHandler]) -> str | None:
        with self._registry_lock:
            return _find_handler_name_by_class(self._handler_classes, handler_class)
        return None

    def _get_manifest_for_class(self, handler_class: type[BaseHandler]) -> dict[str, Any] | None:
        handler_name = self._get_handler_for_class(handler_class)
        if handler_name is None:
            return None
        return self._get_handler_manifest(handler_name)

    def _get_manifest_for_provider_type(self, provider_type: str) -> tuple[type[BaseHandler], dict[str, Any] | None]:
        with self._registry_lock:
            handler_class = self._provider_type_map.get(provider_type)

        if handler_class is None:
            return None, None

        return handler_class, self._get_manifest_for_class(handler_class)

    def _normalize_handler_manifest(
        self,
        manifest: dict[str, Any],
        handler_class: type[BaseHandler],
    ) -> dict[str, Any]:
        normalized = dict(manifest)
        normalized["category"] = (
            str(normalized["category"])
            if isinstance(normalized.get("category"), str) and normalized["category"]
            else str(getattr(handler_class, "CATEGORY", "simple"))
        )
        normalized["required_extras"] = _coerce_string_list(
            normalized.get("required_extras", getattr(handler_class, "REQUIRED_EXTRAS", set())),
            fallback=[],
        )
        normalized["provider_types"] = _coerce_string_list(
            normalized.get("provider_types", getattr(handler_class, "PROVIDER_TYPES", set())),
            fallback=[],
        )
        return normalized

    # -------------------------------------------------------------------------
    # Manifest Discovery (Override RegistryBase)
    # -------------------------------------------------------------------------
    def _register_from_manifest(self, manifest_path: Path) -> None:
        """Override for handler-specific manifest loading."""
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))

        # Validate required keys
        missing = self._manifest_required_keys - manifest_data.keys()
        if missing:
            raise ValueError(f"Manifest missing required keys {missing} at {manifest_path}")

        handler_name = manifest_data["handler_name"]
        entry_point = Path(manifest_data["entry_point"])
        class_name = manifest_data["class_name"]

        # Resolve entry point relative to manifest directory
        module_dir = manifest_path.parent
        module_path = module_dir / entry_point
        if module_path.suffix == "":
            module_path = module_path.with_suffix(".py")

        if not module_path.exists() and not is_packaged_runtime():
            raise FileNotFoundError(
                f"Entry point '{entry_point}' not found for handler '{handler_name}' (expected at {module_path})"
            )

        # Build module import path
        existing_class = self.get_class(handler_name)
        fresh_load = bool(getattr(self, "_current_discovery_is_plugin", False)) or existing_class is not None
        handler_class = self._load_handler_class(
            module_dir,
            entry_point,
            class_name,
            manifest_path,
            fresh=fresh_load,
        )

        # Validate inheritance
        if not issubclass(handler_class, BaseHandler):
            raise TypeError(f"Class '{class_name}' is not a BaseHandler subclass")

        manifest_with_path = self._attach_manifest_metadata(manifest_data, manifest_path)
        manifest_with_path = self._normalize_handler_manifest(manifest_with_path, handler_class)

        # Register using RegistryBase's register method (for handler_name)
        self.register(handler_name, handler_class, manifest=manifest_with_path)

        # Register for each provider_type (many-to-one mapping)
        with self._registry_lock:
            for provider_type in manifest_with_path["provider_types"]:
                if provider_type in self._provider_type_map:
                    existing = self._provider_type_map[provider_type]
                    existing_manifest = self._get_manifest_for_class(existing)
                    if not _is_same_handler_registration(
                        existing_class=existing,
                        incoming_class=handler_class,
                        existing_manifest=existing_manifest,
                        incoming_manifest=manifest_with_path,
                    ):
                        logger.warning(
                            "Overwriting handler for '%s': %s -> %s",
                            provider_type,
                            existing.__name__,
                            handler_class.__name__,
                        )
                self._provider_type_map[provider_type] = handler_class

            self._handler_classes[handler_name] = handler_class

        logger.info(
            "[HandlerRegistry] Loaded handler '%s' for provider types %s",
            handler_name,
            manifest_with_path["provider_types"],
        )

        # Handle additional_handlers (multiple classes in one folder)
        for additional in manifest_data.get("additional_handlers", []):
            self._register_additional_handler(module_dir, additional, manifest_with_path)

    def _load_handler_class(
        self,
        module_dir: Path,
        entry_point: Path,
        class_name: str,
        manifest_path: Path,
        *,
        fresh: bool = False,
    ) -> type[BaseHandler]:
        """Load handler class from module (core/plugin-aware)."""

        # Build module import path
        if getattr(self, "_current_discovery_is_plugin", False):
            module_name = self._resolve_plugin_module_path(manifest_path, entry_point)
        else:
            # Use the same base module as this registry to ensure singleton consistency
            base_module = __name__.rsplit(".", 1)[0]  # e.g., "tools.handlers" or "kait_os_main.tools.handlers"
            handlers_root = Path(__file__).parent
            relative_dir = module_dir.relative_to(handlers_root)
            module_parts = [base_module, *relative_dir.parts, *entry_point.with_suffix("").parts]
            module_name = ".".join(module_parts)

        module = self._import_registry_module(module_name, fresh=fresh)
        handler_class = getattr(module, class_name, None)

        if handler_class is None:
            raise AttributeError(f"Class '{class_name}' not found in module '{module_name}'")

        return handler_class

    def _register_additional_handler(
        self,
        module_dir: Path,
        additional: dict[str, Any],
        parent_manifest: dict[str, Any],
    ) -> None:
        """Register additional handler class from same manifest folder."""
        entry_point = Path(additional["entry_point"])
        handler_name = str(additional.get("handler_name") or additional["class_name"]).strip()
        class_name = additional["class_name"]
        provider_types = _coerce_string_list(additional["provider_types"])

        if not handler_name:
            logger.warning("Additional handler has empty handler_name, skipping (%s)", class_name)
            return

        module_path = module_dir / entry_point
        if module_path.suffix == "":
            module_path = module_path.with_suffix(".py")

        if not module_path.exists() and not is_packaged_runtime():
            logger.warning(
                "Additional handler entry point '%s' not found, skipping",
                module_path,
            )
            return

        try:
            existing_class = self.get_class(handler_name)
            fresh_load = bool(getattr(self, "_current_discovery_is_plugin", False)) or existing_class is not None
            handler_class = self._load_handler_class(
                module_dir,
                entry_point,
                class_name,
                Path(parent_manifest["_manifest_path"]),
                fresh=fresh_load,
            )

            if not issubclass(handler_class, BaseHandler):
                logger.warning("Class '%s' is not a BaseHandler subclass", class_name)
                return

            additional_manifest = dict(parent_manifest)
            additional_manifest.update(
                {
                    "handler_name": handler_name,
                    "provider_types": provider_types,
                    "entry_point": str(entry_point),
                    "class_name": class_name,
                    "_is_additional_handler": True,
                    "_parent_handler_name": parent_manifest.get("handler_name"),
                }
            )
            additional_manifest = self._normalize_handler_manifest(additional_manifest, handler_class)

            # Keep RegistryBase registry/manifests in sync with provider map.
            self.register(handler_name, handler_class, manifest=additional_manifest)

            with self._registry_lock:
                for provider_type in provider_types:
                    existing = self._provider_type_map.get(provider_type)
                    existing_manifest = self._get_manifest_for_class(existing) if existing is not None else None
                    if existing is not None and not _is_same_handler_registration(
                        existing_class=existing,
                        incoming_class=handler_class,
                        existing_manifest=existing_manifest,
                        incoming_manifest=additional_manifest,
                    ):
                        logger.warning(
                            "Overwriting handler for '%s': %s -> %s",
                            provider_type,
                            existing.__name__,
                            handler_class.__name__,
                        )
                    self._provider_type_map[provider_type] = handler_class

                self._handler_classes[handler_name] = handler_class

            logger.info(
                "[HandlerRegistry] Loaded additional handler '%s' (%s) for provider types %s",
                handler_name,
                class_name,
                provider_types,
            )

        except Exception as exc:
            logger.error("Failed to load additional handler '%s' (%s): %s", handler_name, class_name, exc)
            logger.debug(traceback.format_exc())

    # -------------------------------------------------------------------------
    # Override RegistryBase methods for class-based storage
    # -------------------------------------------------------------------------
    def _create_instance(self, cls: type, manifest: dict[str, Any]) -> type:  # noqa: ARG002
        """Override: Store class, not instance. Instances are created via get_handler()."""
        return cls  # Return class, not instance

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------
    def get_handler(
        self,
        provider_type: str,
        context: HandlerContext,
        validate: bool = True,
    ) -> BaseHandler:
        """
        Get handler instance for the specified provider_type.

        Args:
            provider_type: UTCP provider type (e.g., "http", "websocket")
            context: Execution context with db, user, etc.
            validate: Whether to validate context against handler requirements

        Returns:
            BaseHandler instance

        Raises:
            HandlerNotFoundError: No handler registered for provider_type
            HandlerValidationError: Context validation failed
        """
        handler_class, manifest = self._get_manifest_for_provider_type(provider_type)

        if handler_class is None:
            available = self.list_provider_types()
            raise HandlerNotFoundError(
                f"No handler registered for provider type: '{provider_type}'. Available types: {sorted(available)}",
                provider_type=provider_type,
            )

        handler_meta = _extract_handler_metadata(handler_class, manifest)
        category = handler_meta["category"]
        required_extras = set(handler_meta["required_extras"])

        # Simple handlers are cached as singletons
        if category == "simple":
            with self._registry_lock:
                if provider_type not in self._handler_instances:
                    self._handler_instances[provider_type] = handler_class(timeout_seconds=context.timeout_seconds)
                handler = self._handler_instances[provider_type]
        else:
            # Context/Complex handlers get new instance each time
            handler = handler_class(timeout_seconds=context.timeout_seconds)

        # Validate context if requested
        if validate:
            _validate_required_extras(
                provider_type=provider_type,
                context=context,
                handler=handler,
                required_extras=required_extras,
            )

        return handler

    def has_handler(self, provider_type: str) -> bool:
        """Check if a handler is registered for the provider_type."""
        with self._registry_lock:
            return provider_type in self._provider_type_map

    def list_provider_types(self) -> set[str]:
        """Return all registered provider types."""
        with self._registry_lock:
            return set(self._provider_type_map.keys())

    def list_handlers(self) -> list[str]:
        """Return all registered handler names."""
        with self._registry_lock:
            return list(self._handler_classes.keys())

    def get_handler_info(self, provider_type: str) -> dict[str, Any] | None:
        """Get detailed info about a handler by provider_type."""
        return self.create_snapshot().get_handler_info(provider_type)

    def describe_all(self) -> dict[str, dict[str, Any]]:
        """Get metadata for all registered handlers."""
        descriptions: dict[str, dict[str, Any]] = {}

        with self._registry_lock:
            handlers_snapshot = dict(self._provider_type_map)

        # Group by handler class to avoid duplicates
        seen_classes: set[type[BaseHandler]] = set()

        for handler_class in handlers_snapshot.values():
            if handler_class in seen_classes:
                continue
            seen_classes.add(handler_class)
            handler_name = self._get_handler_for_class(handler_class)
            manifest = self._get_handler_manifest(handler_name) if handler_name else None
            metadata = _extract_handler_metadata(handler_class, manifest)
            descriptions[handler_class.__name__] = _manifest_with_metadata_fallback(
                metadata=metadata,
                manifest=manifest,
            )

        return descriptions

    def list_handlers_with_metadata(self) -> list[dict[str, Any]]:
        """Get list of handlers with full metadata (for UI)."""
        results: list[dict[str, Any]] = []

        with self._registry_lock:
            handlers_snapshot = dict(self._provider_type_map)

        seen_classes: set[type[BaseHandler]] = set()

        for handler_class in handlers_snapshot.values():
            if handler_class in seen_classes:
                continue
            seen_classes.add(handler_class)
            handler_name = self._get_handler_for_class(handler_class)
            manifest = self._get_handler_manifest(handler_name) if handler_name else None
            metadata = _extract_handler_metadata(handler_class, manifest)

            info: dict[str, Any] = {
                "class_name": metadata["class_name"],
                "provider_types": metadata["provider_types"],
                "category": metadata["category"],
                "required_extras": metadata["required_extras"],
            }

            if manifest:
                info.update(manifest)

            results.append(info)

        return results

    def validate_against_metadata(self) -> dict[str, list[str]]:
        """
        Validate registry against config/tool_metadata.py.

        Returns:
            {
                "missing_handlers": [...],  # In metadata but no handler
                "extra_handlers": [...]     # Handler exists but not in metadata
            }
        """
        try:
            from kait_os_main.config.tool_metadata import get_allowed_provider_types

            metadata_types = set(get_allowed_provider_types(include_dynamic=False))
        except ImportError:
            logger.warning("config.tool_metadata not available for validation")
            return {"missing_handlers": [], "extra_handlers": []}

        registered_types = self.list_provider_types()

        return {
            "missing_handlers": sorted(metadata_types - registered_types),
            "extra_handlers": sorted(registered_types - metadata_types),
        }

    def clear(self) -> None:
        """Clear all registrations (for testing)."""
        with self._registry_lock:
            self._provider_type_map.clear()
            self._handler_classes.clear()
            self._handler_instances.clear()
            self._registry.clear()
            self._manifests.clear()
            self._instances.clear()
            self._failed_manifests.clear()
            self._invalidate_snapshot_payload_locked()

    def create_snapshot(self) -> HandlerRegistrySnapshot:
        with self._registry_lock:
            payload = self._build_snapshot_payload_locked()
            return HandlerRegistrySnapshot(payload=payload)

    def _build_snapshot_payload_locked(self) -> _HandlerRegistrySnapshotPayload:
        version = int(self._registry_version)
        payload = self._snapshot_payload
        if payload is not None and self._snapshot_payload_version == version:
            return payload

        class_to_handler_name: dict[type[BaseHandler], str] = {}
        for handler_name, handler_class in self._handler_classes.items():
            class_to_handler_name.setdefault(handler_class, handler_name)

        payload = _HandlerRegistrySnapshotPayload(
            version=version,
            provider_type_map=MappingProxyType(dict(self._provider_type_map)),
            handler_classes=MappingProxyType(dict(self._handler_classes)),
            manifests=MappingProxyType(
                {name: MappingProxyType(dict(manifest)) for name, manifest in self._manifests.items()}
            ),
            class_to_handler_name=MappingProxyType(class_to_handler_name),
        )
        self._snapshot_payload = payload
        self._snapshot_payload_version = version
        return payload

    def _invalidate_snapshot_payload_locked(self) -> None:
        self._snapshot_payload = None
        self._snapshot_payload_version = -1

    def get_required_extras(self, provider_type: str) -> set[str]:
        """Return current-generation requirements for a provider type."""
        return self.create_snapshot().get_required_extras(provider_type)


# -------------------------------------------------------------------------
# Module-level helpers (backward compatibility)
# -------------------------------------------------------------------------


def get_required_extras(provider_type: str) -> set[str]:
    """Get required extras for a provider_type."""
    normalized_provider_type = str(provider_type or "").strip().lower()
    try:
        registry = HandlerRegistry.get_instance()
        extras = registry.get_required_extras(normalized_provider_type)
        if registry.has_handler(normalized_provider_type) or extras:
            return extras
    except Exception:
        logger.debug("Failed to resolve required_extras for '%s' from registry", provider_type, exc_info=True)

    return set()


def resolve_handler_registry_snapshot():
    """Resolve handler registry from request context snapshot when available."""
    try:
        ctx = get_tool_execution_context() or {}
        if not isinstance(ctx, dict):
            raise TypeError("handler execution context must be a dict")

        snapshot = ctx.get("handler_registry_snapshot")
        if snapshot is not None:
            if not hasattr(snapshot, "get_handler") or not hasattr(snapshot, "has_handler"):
                raise TypeError("invalid handler snapshot type in tool context")
            return snapshot
    except Exception as exc:
        logger.debug("Failed to resolve handler snapshot from tool context: %s", exc)

    return get_handler_registry()


def get_handler_registry() -> HandlerRegistry:
    """Get the singleton HandlerRegistry instance (backward-compatible)."""
    return HandlerRegistry.get_instance()
