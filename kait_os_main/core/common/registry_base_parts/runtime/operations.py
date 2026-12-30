from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..flows.discovery import discover_from_path

logger = logging.getLogger(__name__)


def _effective_manifest(manifest: dict[str, Any] | None, type_class: type) -> dict[str, Any] | None:
    if manifest is not None:
        return manifest
    class_manifest = getattr(type_class, "_manifest", None)
    return class_manifest if isinstance(class_manifest, dict) else None


def _manifest_path_key(manifest: dict[str, Any] | None) -> str | None:
    if not manifest:
        return None
    value = manifest.get("_manifest_path")
    if value is None:
        return None
    return str(value)


def _manifest_class_name(manifest: dict[str, Any] | None) -> str | None:
    if not manifest:
        return None
    value = manifest.get("class_name")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _class_name(type_class: type) -> str | None:
    value = getattr(type_class, "__name__", None)
    return str(value) if value else None


def _class_qualname(type_class: type) -> tuple[str | None, str | None]:
    module_name = getattr(type_class, "__module__", None)
    qualname = getattr(type_class, "__qualname__", None)
    return (str(module_name) if module_name else None, str(qualname) if qualname else None)


def _is_semantic_reregistration(
    *,
    existing_type: type,
    incoming_type: type,
    existing_manifest: dict[str, Any] | None,
    incoming_manifest: dict[str, Any] | None,
) -> bool:
    if existing_type is incoming_type:
        return True

    existing_class_name = _manifest_class_name(existing_manifest) or _class_name(existing_type)
    incoming_class_name = _manifest_class_name(incoming_manifest) or _class_name(incoming_type)
    if existing_class_name != incoming_class_name:
        return False

    existing_manifest_path = _manifest_path_key(existing_manifest)
    incoming_manifest_path = _manifest_path_key(incoming_manifest)
    if existing_manifest_path or incoming_manifest_path:
        return existing_manifest_path == incoming_manifest_path

    return _class_qualname(existing_type) == _class_qualname(incoming_type)


def _bump_registry_version(registry: Any, reason: str) -> None:
    bump = getattr(registry, "_bump_registry_version", None)
    if callable(bump):
        bump(reason=reason)


def register_type(
    registry: Any,
    name: str,
    type_class: type,
    *,
    manifest: dict[str, Any] | None = None,
    override: bool = True,
) -> None:
    with registry._registry_lock:
        existing_type = registry._registry.get(name)
        existing_manifest = registry._manifests.get(name)
        incoming_manifest = _effective_manifest(manifest, type_class)
        if existing_type is not None:
            if not override:
                raise ValueError(f"Type '{name}' already registered")
            if _is_semantic_reregistration(
                existing_type=existing_type,
                incoming_type=type_class,
                existing_manifest=existing_manifest,
                incoming_manifest=incoming_manifest,
            ):
                logger.debug("[%s] Re-registering type '%s'", registry.__class__.__name__, name)
            else:
                logger.warning("[%s] Overriding type '%s'", registry.__class__.__name__, name)

        registry._registry[name] = type_class

        if incoming_manifest:
            registry._manifests[name] = dict(incoming_manifest)

        registry._instances.pop(name, None)
        _bump_registry_version(registry, reason=f"register:{name}")

    logger.debug("[%s] Registered: '%s'", registry.__class__.__name__, name)


def get_type(registry: Any, name: str, *, create_instance: bool = True):
    with registry._registry_lock:
        type_class = registry._registry.get(name)
    if type_class is None:
        return None

    if not create_instance:
        return type_class

    with registry._registry_lock:
        if name not in registry._instances:
            try:
                manifest = registry._manifests.get(name, {})
                registry._instances[name] = registry._create_instance(type_class, manifest)
            except Exception as exc:
                logger.error("[%s] Failed to instantiate '%s': %s", registry.__class__.__name__, name, exc)
                return None
        return registry._instances[name]


def describe_all(registry: Any) -> dict[str, dict[str, Any]]:
    with registry._registry_lock:
        result: dict[str, dict[str, Any]] = {}
        for name, type_class in registry._registry.items():
            manifest = registry._manifests.get(name, {})
            class_name = getattr(type_class, "__name__", "dict" if isinstance(type_class, dict) else str(type_class))
            module_name = getattr(type_class, "__module__", "builtins")
            result[name] = {
                "type_name": name,
                "class_name": class_name,
                "module": module_name,
                **manifest,
            }
        return result


def add_plugin_path(registry: Any, path: Path, *, discover: bool = False) -> bool:
    if not isinstance(path, Path):
        path = Path(path)
    path = path.expanduser().resolve()

    with registry._registry_lock:
        if path in registry._plugin_paths:
            logger.debug("[%s] Plugin path already registered: %s", registry.__class__.__name__, path)
            return False

        if not path.exists():
            logger.warning("[%s] Plugin path does not exist: %s", registry.__class__.__name__, path)
            return False

        registry._plugin_paths.append(path)
        logger.info("[%s] Added plugin path: %s", registry.__class__.__name__, path)
        _bump_registry_version(registry, reason=f"add_plugin_path:{path}")

    if discover:
        discover_from_path(registry, path)

    return True


def remove_plugin_path(registry: Any, path: Path) -> bool:
    if not isinstance(path, Path):
        path = Path(path)
    path = path.expanduser().resolve()

    with registry._registry_lock:
        if path in registry._plugin_paths:
            registry._plugin_paths.remove(path)
            logger.info("[%s] Removed plugin path: %s", registry.__class__.__name__, path)
            _bump_registry_version(registry, reason=f"remove_plugin_path:{path}")
            return True
        return False


def discover_plugins(registry: Any) -> int:
    count_before = len(registry._registry)

    with registry._registry_lock:
        for plugin_path in registry._plugin_paths:
            discover_from_path(registry, plugin_path)

    count_after = len(registry._registry)
    new_count = count_after - count_before
    if new_count > 0:
        logger.info(
            "[%s] Discovered %d new plugins from %d paths",
            registry.__class__.__name__,
            new_count,
            len(registry._plugin_paths),
        )

    return new_count


def unregister_type(registry: Any, name: str) -> bool:
    with registry._registry_lock:
        if name not in registry._registry:
            return False

        del registry._registry[name]
        registry._manifests.pop(name, None)
        registry._instances.pop(name, None)
        _bump_registry_version(registry, reason=f"unregister:{name}")
        logger.info("[%s] Unregistered: '%s'", registry.__class__.__name__, name)
        return True


def reload_type(registry: Any, name: str) -> bool:
    manifest = registry.get_manifest(name)
    if not manifest:
        return False

    manifest_path = manifest.get("_manifest_path")
    if not manifest_path:
        logger.warning("[%s] Cannot reload '%s': no manifest path stored", registry.__class__.__name__, name)
        return False

    try:
        path_obj = Path(manifest_path)
        if bool(manifest.get("_is_plugin")) and hasattr(registry, "_register_plugin_from_manifest"):
            registry._register_plugin_from_manifest(path_obj)
        else:
            registry._register_from_manifest(path_obj)
        registry._clear_manifest_failure(path_obj)
        logger.info("[%s] Reloaded: '%s'", registry.__class__.__name__, name)
        return True
    except Exception as exc:
        registry._record_manifest_failure(Path(manifest_path), exc)
        logger.error("[%s] Failed to reload '%s': %s", registry.__class__.__name__, name, exc)
        return False


def refresh_registry(registry: Any, *, include_plugins: bool = True) -> dict[str, Any]:
    with registry._registry_lock:
        previous_count = len(registry._registry)
        reset_state = getattr(registry, "_reset_state_for_refresh", None)
        if callable(reset_state):
            reset_state()
        else:
            registry._registry.clear()
            registry._instances.clear()
            registry._manifests.clear()
            if hasattr(registry, "_failed_manifests"):
                registry._failed_manifests.clear()

    registry._discover_from_manifests()

    discovered_plugins = 0
    if include_plugins:
        discovered_plugins = discover_plugins(registry)

    with registry._registry_lock:
        registry._initialized = True
        current_count = len(registry._registry)
        failed_manifest_count = len(getattr(registry, "_failed_manifests", {}))
        _bump_registry_version(registry, reason="refresh")
        version = int(getattr(registry, "_registry_version", 0))

    return {
        "previous_count": previous_count,
        "current_count": current_count,
        "discovered_plugins": discovered_plugins,
        "failed_manifest_count": failed_manifest_count,
        "version": version,
    }
