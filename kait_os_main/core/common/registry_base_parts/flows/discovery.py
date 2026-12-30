from __future__ import annotations

import importlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from kait_os_main.core.system.path_provider import get_bundle_root, get_package_root, is_packaged_runtime

from ..core.helpers import (
    ensure_kait_os_main_on_path,
    resolve_module_path,
    resolve_plugin_module_path,
)

logger = logging.getLogger(__name__)


def _record_failure(registry: Any, manifest_path: Path, exc: Exception) -> None:
    recorder = getattr(registry, "_record_manifest_failure", None)
    if callable(recorder):
        recorder(manifest_path, exc)


def _clear_failure(registry: Any, manifest_path: Path) -> None:
    clearer = getattr(registry, "_clear_manifest_failure", None)
    if callable(clearer):
        clearer(manifest_path)


def discover_from_manifests(registry: Any) -> None:
    """Discover and register types from core manifest paths."""
    for base_path in registry._get_discovery_paths():
        search_path = _resolve_search_path_for_frozen(base_path)
        if not search_path.exists():
            logger.debug("[%s] Discovery path does not exist: %s", registry.__class__.__name__, search_path)
            continue

        manifest_paths = sorted(search_path.glob(registry._manifest_glob_pattern), key=lambda path: str(path))
        for manifest_path in manifest_paths:
            try:
                registry._current_discovery_is_plugin = False
                registry._current_plugin_root = None
                registry._register_from_manifest(manifest_path)
                _clear_failure(registry, manifest_path)
            except Exception as exc:
                _record_failure(registry, manifest_path, exc)
                logger.error(
                    "[%s] Failed to load manifest %s: %s",
                    registry.__class__.__name__,
                    manifest_path,
                    exc,
                    exc_info=True,
                )
            finally:
                registry._current_discovery_is_plugin = False
                registry._current_plugin_root = None


def _resolve_search_path_for_frozen(base_path: Path) -> Path:
    search_path = base_path
    if search_path.exists() or not is_packaged_runtime():
        return search_path

    try:
        pkg_root = get_package_root()
        rel_path = base_path.relative_to(pkg_root)
        return get_bundle_root() / rel_path
    except ValueError:
        return search_path


def register_from_manifest(registry: Any, manifest_path: Path) -> None:
    """Register one type from manifest file using registry contract."""
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    registry._validate_manifest_contract(manifest_data, manifest_path)

    type_name = manifest_data[registry._type_name_key]
    entry_point = manifest_data[registry._entry_point_key]
    class_name = manifest_data[registry._class_name_key]

    module_path = registry._resolve_module_path_for_manifest(manifest_path, entry_point)
    existing_class = None
    get_class = getattr(registry, "get_class", None)
    if callable(get_class):
        try:
            existing_class = get_class(type_name)
        except Exception:
            existing_class = None

    importer = getattr(registry, "_import_registry_module", None)
    fresh_load = bool(getattr(registry, "_current_discovery_is_plugin", False)) or existing_class is not None
    if callable(importer):
        module = importer(module_path, fresh=fresh_load)
    else:
        module = importlib.import_module(module_path)
    type_class = getattr(module, class_name, None)
    if type_class is None:
        raise AttributeError(f"Class '{class_name}' not found in module '{module_path}'")

    if not registry._validate_class(type_class):
        raise TypeError(f"Class '{class_name}' does not inherit from required base class")

    manifest_with_path = registry._attach_manifest_metadata(manifest_data, manifest_path)

    registry.register(type_name, type_class, manifest=manifest_with_path)
    logger.debug("[%s] Loaded '%s' from manifest: %s", registry.__class__.__name__, type_name, manifest_path)


def resolve_module_path_for_manifest(registry: Any, manifest_path: Path, entry_point: str) -> str:
    if getattr(registry, "_current_discovery_is_plugin", False):
        return resolve_plugin_module_path(
            manifest_path=manifest_path,
            entry_point=entry_point,
            plugin_sys_paths=registry._plugin_sys_paths,
        )
    return resolve_module_path(manifest_path, entry_point)


def discover_from_path(registry: Any, path: Path) -> None:
    """Discover and register manifests from one path (core or plugin)."""
    path = path.expanduser().resolve()
    if not path.exists():
        return

    core_paths = {core_path.expanduser().resolve() for core_path in registry._get_discovery_paths()}
    is_plugin_path = path not in core_paths
    plugin_root = path if is_plugin_path else None

    if is_plugin_path:
        ensure_kait_os_main_on_path(registry.__class__.__name__)
        path_str = str(path)
        if path_str not in sys.path:
            sys.path.insert(0, path_str)
            registry._plugin_sys_paths.add(path_str)
            logger.debug("[%s] Added plugin path to sys.path: %s", registry.__class__.__name__, path_str)

    manifest_paths = sorted(path.glob(registry._manifest_glob_pattern), key=lambda item: str(item))
    for manifest_path in manifest_paths:
        try:
            registry._current_discovery_is_plugin = is_plugin_path
            registry._current_plugin_root = plugin_root
            registry._register_from_manifest(manifest_path)
            _clear_failure(registry, manifest_path)
        except Exception as exc:
            _record_failure(registry, manifest_path, exc)
            logger.error(
                "[%s] Failed to load manifest %s: %s",
                registry.__class__.__name__,
                manifest_path,
                exc,
            )
        finally:
            registry._current_discovery_is_plugin = False
            registry._current_plugin_root = None
