"""
Unified Registry Base - DSL-ready standardized registry pattern.

KAIT 레지스트리 공통 베이스.
- 싱글톤 수명주기
- manifest 기반 자동 발견
- plugin 경로 확장
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, ClassVar, Generic, TypeVar

from .registry_base_parts import (
    PathResolver,
    add_plugin_path as _add_plugin_path_impl,
    attach_manifest_metadata as _attach_manifest_metadata_impl,
    describe_all as _describe_all_impl,
    discover_from_manifests as _discover_from_manifests_impl,
    discover_from_path as _discover_from_path_impl,
    discover_plugins as _discover_plugins_impl,
    ensure_kait_os_main_on_path as _ensure_kait_os_main_on_path_impl,
    filter_constructor_kwargs as _filter_constructor_kwargs_impl,
    get_type as _get_type_impl,
    infer_plugin_root as _infer_plugin_root_impl,
    refresh_registry as _refresh_registry_impl,
    register_from_manifest as _register_from_manifest_impl,
    register_type as _register_type_impl,
    reload_type as _reload_type_impl,
    remove_plugin_path as _remove_plugin_path_impl,
    resolve_module_path as _resolve_module_path_impl,
    resolve_module_path_for_manifest as _resolve_module_path_for_manifest_impl,
    resolve_plugin_module_path as _resolve_plugin_module_path_impl,
    unregister_type as _unregister_type_impl,
    validate_class as _validate_class_impl,
    validate_manifest_contract as _validate_manifest_contract_impl,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class RegistrySnapshot(Generic[T]):
    """Immutable registry snapshot captured at request start."""

    registry_name: str
    version: int
    created_at: float
    classes: Mapping[str, type[T]]
    manifests: Mapping[str, Mapping[str, Any]]
    failed_manifests: Mapping[str, str]

    def get_class(self, name: str) -> type[T] | None:
        return self.classes.get(name)

    def get_manifest(self, name: str) -> dict[str, Any] | None:
        manifest = self.manifests.get(name)
        return dict(manifest) if manifest else None

    def list_types(self) -> list[str]:
        return list(self.classes.keys())


@dataclass(frozen=True, slots=True)
class RegistrySnapshotPayload(Generic[T]):
    """Version-keyed immutable snapshot payload shared across requests."""

    version: int
    classes: Mapping[str, type[T]]
    manifests: Mapping[str, Mapping[str, Any]]
    failed_manifests: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class RegistryPathReloadResult:
    """Path-driven hot-reload delta produced by RegistryBase."""

    reloaded_types: tuple[str, ...]
    unregistered_types: tuple[str, ...]
    errors: tuple[str, ...]


def ensure_kait_os_main_on_path(registry_name: str) -> None:
    """Public facade for path bootstrap helper used in registry tests."""
    _ensure_kait_os_main_on_path_impl(registry_name)


class RegistryBase(ABC, Generic[T]):
    """Thread-safe, manifest-driven singleton registry base class."""

    _instance: ClassVar[RegistryBase[T] | None] = None
    _instance_lock: ClassVar[threading.RLock] = threading.RLock()
    _module_import_lock: ClassVar[threading.RLock] = threading.RLock()

    _base_class: ClassVar[type[T]]
    _manifest_required_keys: ClassVar[set[str]] = {"type_name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "*/manifest.json"

    _type_name_key: ClassVar[str] = "type_name"
    _entry_point_key: ClassVar[str] = "entry_point"
    _class_name_key: ClassVar[str] = "class_name"

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._instance = None
        cls._instance_lock = threading.RLock()

    def __new__(cls) -> RegistryBase[T]:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    instance = super().__new__(cls)
                    instance._registry = {}
                    instance._instances = {}
                    instance._manifests = {}
                    instance._failed_manifests = {}
                    instance._plugin_paths = []
                    instance._plugin_sys_paths = set()
                    instance._registry_lock = threading.RLock()
                    instance._registry_version = 0
                    instance._hot_reload_token = 0
                    instance._snapshot_payload_version = -1
                    instance._snapshot_payload = None
                    instance._initialized = False
                    instance._initializing = False
                    instance._init_event = threading.Event()
                    instance._init_pending = True
                    cls._instance = instance
        return cls._instance

    def __init__(self) -> None:
        # 서브클래스가 속성을 채운 뒤 _complete_init()을 호출합니다.
        pass

    def _complete_init(self) -> None:
        if getattr(self, "_init_pending", False):
            self._init_pending = False
            self._initialize()

    @classmethod
    def get_instance(cls) -> RegistryBase[T]:
        return cls()

    @classmethod
    def reset_instance(cls) -> None:
        with cls._instance_lock:
            cls._instance = None

    def _initialize(self) -> None:
        if self._initialized:
            return

        should_discover = False
        init_event = self._init_event
        with self._registry_lock:
            if self._initialized:
                return
            if self._initializing:
                should_discover = False
            else:
                self._initializing = True
                self._init_event.clear()
                should_discover = True

        if should_discover:
            try:
                self._discover_from_manifests()
                with self._registry_lock:
                    self._initialized = True
            except Exception as exc:
                logger.error("[%s] Critical failure during registry discovery: %s", self.__class__.__name__, exc)
                raise
            finally:
                with self._registry_lock:
                    self._initializing = False
                    self._init_event.set()
        else:
            wait_timeout = float(getattr(self, "_init_wait_timeout", 30.0))
            if wait_timeout <= 0:
                wait_timeout = 30.0
            completed = init_event.wait(timeout=wait_timeout)
            if not completed and not self._initialized:
                raise TimeoutError(f"{self.__class__.__name__} initialization timed out after {wait_timeout:.1f}s")

        if should_discover and self._initialized:
            logger.info(
                "[%s] Initialized with %d types: %s",
                self.__class__.__name__,
                len(self._registry),
                list(self._registry.keys())[:20],
            )

    @staticmethod
    def filter_constructor_kwargs(cls_type: type, **kwargs) -> dict[str, Any]:
        return _filter_constructor_kwargs_impl(cls_type, **kwargs)

    @abstractmethod
    def _get_discovery_paths(self) -> list[Path]:
        raise NotImplementedError("Subclasses must implement _get_discovery_paths()")

    def _get_all_discovery_paths(self) -> list[Path]:
        return self._get_discovery_paths() + self._plugin_paths

    def get_discovery_roots(self, *, include_plugins: bool = True) -> list[Path]:
        core_paths = [path.expanduser().resolve() for path in self._get_discovery_paths()]
        if not include_plugins:
            return core_paths
        with self._registry_lock:
            plugin_paths = [path.expanduser().resolve() for path in self._plugin_paths]
        return core_paths + plugin_paths

    def _discover_from_manifests(self) -> None:
        _discover_from_manifests_impl(self)

    def _register_from_manifest(self, manifest_path: Path) -> None:
        _register_from_manifest_impl(self, manifest_path)

    def _resolve_module_path(self, manifest_path: Path, entry_point: str) -> str:
        return _resolve_module_path_impl(manifest_path, entry_point)

    def _resolve_module_path_for_manifest(self, manifest_path: Path, entry_point: str) -> str:
        return _resolve_module_path_for_manifest_impl(self, manifest_path, entry_point)

    def _attach_manifest_metadata(self, manifest_data: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
        return _attach_manifest_metadata_impl(
            manifest_data=manifest_data,
            manifest_path=manifest_path,
            is_plugin=bool(getattr(self, "_current_discovery_is_plugin", False)),
            plugin_root=getattr(self, "_current_plugin_root", None),
        )

    def _resolve_plugin_module_path(self, manifest_path: Path, entry_point: str) -> str:
        return _resolve_plugin_module_path_impl(manifest_path, entry_point, self._plugin_sys_paths)

    def _validate_class(self, cls: type) -> bool:
        return _validate_class_impl(cls, getattr(self, "_base_class", None))

    def _bump_registry_version(self, *, reason: str) -> int:
        with self._registry_lock:
            self._registry_version += 1
            self._invalidate_snapshot_cache_locked()
            version = int(self._registry_version)
        logger.debug("[%s] Registry version bumped to %d (%s)", self.__class__.__name__, version, reason)
        return version

    def get_version(self) -> int:
        with self._registry_lock:
            return int(self._registry_version)

    def create_snapshot(self) -> RegistrySnapshot[T]:
        with self._registry_lock:
            version = int(self._registry_version)
            payload = self._snapshot_payload
            payload_version = int(getattr(self, "_snapshot_payload_version", -1))

            if payload is None or payload_version != version:
                payload = RegistrySnapshotPayload(
                    version=version,
                    classes=MappingProxyType(dict(self._registry)),
                    manifests=MappingProxyType(
                        {name: MappingProxyType(dict(manifest)) for name, manifest in self._manifests.items()}
                    ),
                    failed_manifests=MappingProxyType(dict(self._failed_manifests)),
                )
                self._snapshot_payload = payload
                self._snapshot_payload_version = version

            return RegistrySnapshot(
                registry_name=self.__class__.__name__,
                version=version,
                created_at=time.time(),
                classes=payload.classes,
                manifests=payload.manifests,
                failed_manifests=payload.failed_manifests,
            )

    def _reset_state_for_refresh(self) -> None:
        self._registry.clear()
        self._instances.clear()
        self._manifests.clear()
        self._failed_manifests.clear()
        self._invalidate_snapshot_cache()

    def _invalidate_snapshot_cache(self) -> None:
        with self._registry_lock:
            self._invalidate_snapshot_cache_locked()

    def _invalidate_snapshot_cache_locked(self) -> None:
        self._snapshot_payload = None
        self._snapshot_payload_version = -1

    def _next_hot_reload_token(self) -> int:
        with self._registry_lock:
            self._hot_reload_token += 1
            return int(self._hot_reload_token)

    @staticmethod
    def _normalize_fs_path(path: str | Path) -> Path:
        return PathResolver.normalize_fs_path(path)

    @staticmethod
    def _is_under_path(path: Path, root: Path) -> bool:
        return PathResolver.is_under_path(path, root)

    @classmethod
    def _is_under_any_path(cls, path: Path, roots: list[Path]) -> bool:
        return PathResolver.is_under_any_path(path, roots)

    @classmethod
    def _dedupe_paths(cls, paths: list[Path]) -> list[Path]:
        return PathResolver.dedupe_paths(paths)

    def _build_manifest_index_for_hot_reload(self) -> dict[Path, list[str]]:
        manifest_index: dict[Path, list[str]] = {}
        with self._registry_lock:
            manifest_items = list(self._manifests.items())
        for type_name, manifest in manifest_items:
            manifest_path = manifest.get("_manifest_path")
            if not manifest_path:
                continue
            normalized = self._normalize_fs_path(manifest_path)
            manifest_index.setdefault(normalized, [])
            if type_name not in manifest_index[normalized]:
                manifest_index[normalized].append(type_name)
        return manifest_index

    def _collect_type_names_for_manifest(self, manifest_path: Path) -> list[str]:
        names: list[str] = []
        target = self._normalize_fs_path(manifest_path)
        with self._registry_lock:
            manifest_items = list(self._manifests.items())
        for type_name, manifest in manifest_items:
            current = manifest.get("_manifest_path")
            if not current:
                continue
            if self._normalize_fs_path(current) == target:
                names.append(type_name)
        return sorted(set(names))

    def _extract_type_name_from_manifest(self, manifest_path: Path) -> str | None:
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        value = payload.get(self._type_name_key)
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return None

    def _register_manifest_for_hot_reload(self, manifest_path: Path) -> None:
        normalized_manifest = self._normalize_fs_path(manifest_path)
        plugin_roots = self._dedupe_paths(self.list_plugin_paths())
        if self._is_under_any_path(normalized_manifest, plugin_roots):
            self._register_plugin_from_manifest(normalized_manifest)
            return
        self._register_from_manifest(normalized_manifest)

    def _resolve_manifest_candidates_for_paths(
        self,
        changed_paths: list[str | Path],
        *,
        manifest_index: dict[Path, list[str]],
    ) -> list[Path]:
        return PathResolver.resolve_manifest_candidates_for_paths(
            changed_paths,
            manifest_index=manifest_index,
        )

    def _import_registry_module(
        self,
        module_path: str,
        *,
        fresh: bool = False,
        validate_module: Callable[[ModuleType], None] | None = None,
    ):
        """Load a candidate; reject before publication and restore package bindings.

        Validation is a synchronous, import-only contract supplied by the
        registry owner. It must not execute requests, reload host dependencies,
        or perform I/O beyond imports. This is not arbitrary Python validation.
        """
        with RegistryBase._module_import_lock:
            importlib.invalidate_caches()
            if not fresh:
                module = importlib.import_module(module_path)
                if validate_module is not None:
                    validate_module(module)
                return module

            spec = importlib.util.find_spec(module_path)
            if spec is None or spec.origin is None or spec.loader is None:
                module = importlib.import_module(module_path)
                if validate_module is not None:
                    validate_module(module)
                return module

            # Reject unreadable/syntactically invalid source before touching the
            # package's existing bindings. Prepare the alias before invalidation.
            source = Path(spec.origin).read_text(encoding="utf-8")
            code = compile(source, spec.origin, "exec")
            token = self._next_hot_reload_token()
            alias = f"{module_path}__kait_hotreload_{token}"
            isolated_spec = importlib.util.spec_from_file_location(
                alias, spec.origin, submodule_search_locations=spec.submodule_search_locations,
            )
            if isolated_spec is None:
                raise ImportError(f"Cannot prepare registry candidate '{module_path}'")

            # Fresh hot-reload must also invalidate sibling helper modules imported
            # from the same manifest package directory. Otherwise entry module reload
            # can still pick stale helpers from sys.modules.
            module_root = self._normalize_fs_path(Path(spec.origin).parent)
            previous_modules: dict[str, ModuleType] = {}
            previous_bindings: list[tuple[ModuleType, str, object]] = []
            missing = object()
            try:
                purge_targets: list[str] = []
                # Registry base-class identity must remain stable while entry and
                # sibling implementation modules are refreshed. Reloading the
                # module that owns ``_base_class`` would make otherwise valid new
                # classes fail ``issubclass`` against the registry's pinned base.
                protected_module_names = {
                    str(getattr(getattr(self, "_base_class", None), "__module__", "") or "")
                }
                for loaded_name, loaded_module in list(sys.modules.items()):
                    if not loaded_name or loaded_name == __name__:
                        continue
                    if loaded_name in protected_module_names:
                        continue
                    loaded_file = getattr(loaded_module, "__file__", None)
                    if not loaded_file:
                        continue
                    try:
                        loaded_path = self._normalize_fs_path(loaded_file)
                    except Exception:
                        continue
                    # Both operands are already normalized; avoid repeating OS
                    # realpath calls for every loaded module.
                    if loaded_path.is_relative_to(module_root):
                        purge_targets.append(loaded_name)
                for loaded_name in purge_targets:
                    previous_modules[loaded_name] = sys.modules.pop(loaded_name)
                    parent_name, _, child_name = loaded_name.rpartition(".")
                    parent = sys.modules.get(parent_name) or previous_modules.get(parent_name)
                    if parent is not None:
                        previous_value = vars(parent).get(child_name, missing)
                        previous_bindings.append((parent, child_name, previous_value))
                        if previous_value is previous_modules[loaded_name]:
                            delattr(parent, child_name)

                # Windows timestamp-based pyc cache can keep stale helper bytecode
                # when edits happen within the same second. Remove local __pycache__
                # artifacts to force source recompilation for fresh imports.
                for cache_dir in module_root.rglob("__pycache__"):
                    if not cache_dir.is_dir():
                        continue
                    for pyc_path in cache_dir.glob("*.pyc"):
                        try:
                            pyc_path.unlink()
                        except Exception:
                            continue
            except OSError:
                # Filesystem cache invalidation is best-effort; isolated import remains available.
                pass

            package_name = module_path.rsplit(".", 1)[0] if "." in module_path else ""
            module = ModuleType(alias)
            module.__file__ = spec.origin
            module.__package__ = package_name
            module.__spec__ = isolated_spec
            sys.modules[alias] = module
            try:
                exec(code, module.__dict__)
                if validate_module is not None:
                    validate_module(module)
            except BaseException:
                # Restore only this manifest package, never outside host modules.
                # Retaining the old class alone is insufficient for its late imports.
                for loaded_name, loaded_module in list(sys.modules.items()):
                    if loaded_name in protected_module_names or loaded_name == __name__:
                        continue
                    loaded_file = getattr(loaded_module, "__file__", None)
                    if not loaded_file:
                        continue
                    try:
                        in_package = self._normalize_fs_path(loaded_file).is_relative_to(module_root)
                    except (OSError, TypeError, ValueError):
                        continue
                    if not in_package:
                        continue
                    sys.modules.pop(loaded_name, None)
                    parent_name, _, child_name = loaded_name.rpartition(".")
                    parent = sys.modules.get(parent_name) or previous_modules.get(parent_name)
                    if parent is not None and vars(parent).get(child_name) is loaded_module:
                        delattr(parent, child_name)
                sys.modules.update(previous_modules)
                for parent, child_name, previous_value in previous_bindings:
                    if previous_value is missing:
                        vars(parent).pop(child_name, None)
                    else:
                        setattr(parent, child_name, previous_value)
                raise
            finally:
                # Keep no hard reference in sys.modules to allow GC after live references disappear.
                sys.modules.pop(alias, None)
            return module

    def register(
        self,
        name: str,
        type_class: type[T],
        *,
        manifest: dict[str, Any] | None = None,
        override: bool = True,
    ) -> None:
        _register_type_impl(self, name, type_class, manifest=manifest, override=override)

    def get(self, name: str, *, create_instance: bool = True) -> T | None:
        return _get_type_impl(self, name, create_instance=create_instance)

    def get_class(self, name: str) -> type[T] | None:
        with self._registry_lock:
            return self._registry.get(name)

    def _create_instance(self, cls: type[T], manifest: dict[str, Any]) -> T:
        return cls()

    def get_manifest(self, name: str) -> dict[str, Any] | None:
        with self._registry_lock:
            manifest = self._manifests.get(name)
            return dict(manifest) if manifest else None

    def list_types(self) -> list[str]:
        with self._registry_lock:
            return list(self._registry.keys())

    def can_handle(self, name: str) -> bool:
        with self._registry_lock:
            return name in self._registry

    def get_failed_manifests(self) -> dict[str, str]:
        """Return manifest load failures recorded during discovery."""
        with self._registry_lock:
            return dict(self._failed_manifests)

    def get_failed_manifest_count(self) -> int:
        with self._registry_lock:
            return len(self._failed_manifests)

    def clear_manifest_failures(self) -> None:
        with self._registry_lock:
            self._failed_manifests.clear()

    def _record_manifest_failure(self, manifest_path: Path, exc: Exception) -> None:
        message = f"{type(exc).__name__}: {exc}"
        with self._registry_lock:
            self._failed_manifests[str(manifest_path)] = message

    def _clear_manifest_failure(self, manifest_path: Path) -> None:
        with self._registry_lock:
            self._failed_manifests.pop(str(manifest_path), None)

    def describe_all(self) -> dict[str, dict[str, Any]]:
        return _describe_all_impl(self)

    def list_types_with_metadata(self) -> list[dict[str, Any]]:
        return list(self.describe_all().values())

    def __iter__(self) -> Iterator[str]:
        return iter(self.list_types())

    def __len__(self) -> int:
        with self._registry_lock:
            return len(self._registry)

    def __contains__(self, name: str) -> bool:
        return self.can_handle(name)

    def add_plugin_path(self, path: Path, *, discover: bool = False) -> bool:
        return _add_plugin_path_impl(self, path, discover=discover)

    def remove_plugin_path(self, path: Path) -> bool:
        return _remove_plugin_path_impl(self, path)

    def discover_plugins(self) -> int:
        return _discover_plugins_impl(self)

    def _discover_from_path(self, path: Path) -> None:
        _discover_from_path_impl(self, path)

    def _ensure_kait_os_main_on_path(self) -> None:
        _ensure_kait_os_main_on_path_impl(self.__class__.__name__)

    def _register_plugin_from_manifest(self, manifest_path: Path) -> None:
        plugin_root = self._infer_plugin_root(manifest_path)
        self._current_discovery_is_plugin = True
        self._current_plugin_root = plugin_root
        try:
            self._register_from_manifest(manifest_path)
        finally:
            self._current_discovery_is_plugin = False
            self._current_plugin_root = None

    def _validate_manifest_contract(self, manifest_data: dict[str, Any], manifest_path: Path) -> None:
        _validate_manifest_contract_impl(
            manifest_data=manifest_data,
            manifest_path=manifest_path,
            manifest_required_keys=self._manifest_required_keys,
            type_name_key=self._type_name_key,
            class_name_key=self._class_name_key,
            entry_point_key=self._entry_point_key,
        )

    def list_plugin_paths(self) -> list[Path]:
        with self._registry_lock:
            return list(self._plugin_paths)

    def _infer_plugin_root(self, manifest_path: Path) -> Path | None:
        return _infer_plugin_root_impl(manifest_path, self._plugin_sys_paths)

    def unregister(self, name: str) -> bool:
        return _unregister_type_impl(self, name)

    def reload_type(self, name: str) -> bool:
        return _reload_type_impl(self, name)

    def refresh(self, *, include_plugins: bool = True) -> dict[str, Any]:
        return _refresh_registry_impl(self, include_plugins=include_plugins)

    def reload_changed_paths(self, changed_paths: list[str | Path]) -> RegistryPathReloadResult:
        """
        Hot-reload registry types affected by changed .py/manifest files.

        Guarantees:
        - existing in-flight references remain valid (class object replacement only)
        - stale type names are removed when manifest type_name is renamed/deleted
        """
        if not changed_paths:
            return RegistryPathReloadResult(reloaded_types=(), unregistered_types=(), errors=())

        manifest_index = self._build_manifest_index_for_hot_reload()
        manifest_candidates = self._resolve_manifest_candidates_for_paths(
            changed_paths,
            manifest_index=manifest_index,
        )

        reloaded_types: list[str] = []
        unregistered_types: list[str] = []
        errors: list[str] = []

        for manifest_path in manifest_candidates:
            normalized_manifest = self._normalize_fs_path(manifest_path)
            matched_names = manifest_index.get(normalized_manifest, [])

            if not normalized_manifest.exists():
                removal_failed = False
                for stale_name in matched_names:
                    try:
                        if self.unregister(stale_name):
                            unregistered_types.append(stale_name)
                    except Exception as exc:
                        removal_failed = True
                        self._record_manifest_failure(normalized_manifest, exc)
                        errors.append(f"unregister_failed:{stale_name}:{exc}")
                if not removal_failed:
                    # Removal is also a repair, including rejected candidates
                    # that never had a published registry name.
                    self._clear_manifest_failure(normalized_manifest)
                continue

            expected_name = self._extract_type_name_from_manifest(normalized_manifest)
            anchor_name = None
            if matched_names:
                if expected_name and expected_name in matched_names:
                    anchor_name = expected_name
                else:
                    anchor_name = matched_names[0]
            elif expected_name:
                anchor_name = expected_name

            try:
                applied = False
                if anchor_name and self.get_class(anchor_name) is not None:
                    applied = bool(self.reload_type(anchor_name))
                else:
                    self._register_manifest_for_hot_reload(normalized_manifest)
                    self._clear_manifest_failure(normalized_manifest)
                    applied = True

                if not applied:
                    failure = self.get_failed_manifests().get(str(normalized_manifest), "")
                    errors.append(f"reload_failed:{anchor_name or normalized_manifest}:{failure}")
                    continue

                current_names = self._collect_type_names_for_manifest(normalized_manifest)
                if expected_name:
                    for stale_name in current_names:
                        if stale_name == expected_name:
                            continue
                        if self.unregister(stale_name):
                            unregistered_types.append(stale_name)
                    reloaded_types.append(expected_name)
                elif anchor_name:
                    reloaded_types.append(anchor_name)
            except Exception as exc:
                self._record_manifest_failure(normalized_manifest, exc)
                errors.append(f"reload_exception:{normalized_manifest}:{exc}")

        return RegistryPathReloadResult(
            reloaded_types=tuple(sorted(set(reloaded_types))),
            unregistered_types=tuple(sorted(set(unregistered_types))),
            errors=tuple(errors),
        )
