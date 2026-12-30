from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from copy import deepcopy
import logging
import json
import os
import re
import threading
from glob import glob
from typing import Any
from pathlib import Path

from .tool_aliases import coerce_aliases
from .tool_naming import build_custom_tool_name

from .tool_visibility import is_internal_generate_dependency_manual

# NOTE:
# - UTCP validation noise can explode when many manifests share the same schema defect.
# - Dedupe by canonical error signature (tool-name prefix removed), not by file path.
#   Example:
#     [admin] tool_provider.handler: Field required
#     [wait] tool_provider.handler: Field required
#   -> both collapse to "tool_provider.handler: Field required"
_UTCP_VALIDATION_WARNING_CACHE: set[str] = set()
_UTCP_TOOL_PREFIX_PATTERN = re.compile(r"^\[[^\]]+\]\s*")
_UTCP_GLOBAL_WARNING_CACHE_ATTR = "_kait_utcp_validation_warning_cache"
_UTCP_GLOBAL_WARNING_LOCK_ATTR = "_kait_utcp_validation_warning_lock"


ToolManual = dict[str, object]
ToolManualRegistry = dict[str, ToolManual]


class DuplicateToolNameError(ValueError):
    """Raised when two admitted sources claim one canonical tool name."""


def _admit_manual(
    manuals: ToolManualRegistry,
    file_paths: dict[str, str],
    *,
    name: str,
    manual: ToolManual,
    source_ref: str,
    file_path: str | None = None,
) -> None:
    canonical_name = str(name)
    if canonical_name in manuals:
        existing = manuals[canonical_name]
        existing_ref = file_paths.get(canonical_name)
        if not existing_ref and isinstance(existing, dict):
            existing_ref = str(existing.get("_source") or "<unknown source>")
        raise DuplicateToolNameError(
            f"Duplicate canonical tool name '{canonical_name}': {existing_ref} conflicts with {source_ref}"
        )
    manuals[canonical_name] = manual
    if file_path:
        file_paths[canonical_name] = file_path


def _get_global_utcp_validation_warning_cache() -> set[str]:
    """Cross-module/process-local dedupe cache anchored on logging module."""
    cache = getattr(logging, _UTCP_GLOBAL_WARNING_CACHE_ATTR, None)
    if not isinstance(cache, set):
        cache = set()
        setattr(logging, _UTCP_GLOBAL_WARNING_CACHE_ATTR, cache)
    return cache


def _get_global_utcp_validation_warning_lock() -> threading.Lock:
    """Cross-module lock for atomic check+insert on dedupe cache."""
    lock = getattr(logging, _UTCP_GLOBAL_WARNING_LOCK_ATTR, None)
    if lock is not None and hasattr(lock, "acquire") and hasattr(lock, "release"):
        return lock
    lock = threading.Lock()
    setattr(logging, _UTCP_GLOBAL_WARNING_LOCK_ATTR, lock)
    return lock


def _is_duplicate_utcp_validation_warning(cache_key: str) -> bool:
    lock = _get_global_utcp_validation_warning_lock()
    with lock:
        local_cache = _UTCP_VALIDATION_WARNING_CACHE
        global_cache = _get_global_utcp_validation_warning_cache()
        if cache_key in local_cache or cache_key in global_cache:
            return True
        local_cache.add(cache_key)
        global_cache.add(cache_key)
        return False


def _register_utcp_validation_warning(cache_key: str) -> bool:
    """
    Returns True when this warning should be emitted (first-seen), else False.
    """
    return not _is_duplicate_utcp_validation_warning(cache_key)


def clear_utcp_validation_warning_cache() -> None:
    """Clear process-level UTCP validation warning dedupe cache."""
    lock = _get_global_utcp_validation_warning_lock()
    with lock:
        _UTCP_VALIDATION_WARNING_CACHE.clear()
        _get_global_utcp_validation_warning_cache().clear()


def _canonicalize_utcp_validation_error(err: Any) -> str:
    """Normalize validation error for process-level dedupe."""
    text = str(err).strip()
    text = _UTCP_TOOL_PREFIX_PATTERN.sub("", text)
    return text or "<empty validation error>"


def _is_direct_tool_manual(name: str, manual: dict[str, Any] | Any) -> bool:
    if not isinstance(manual, dict):
        return False

    if manual.get("_source") == "direct":
        return True

    if manual.get("_category") == "direct":
        return True

    provider = manual.get("tool_provider")
    if isinstance(provider, dict) and provider.get("provider_type") == "direct":
        return True

    return False


def _cleanup_stale_direct_tools(registry, direct_tool_names: set[str], lazy_registry=None) -> None:
    """Remove stale direct tools from global and lazy registries."""
    lock = getattr(lazy_registry, "_lock", None)
    lock_ctx = lock if hasattr(lock, "__enter__") and hasattr(lock, "__exit__") else nullcontext()

    with lock_ctx:
        # 1) utcp_manuals cache: remove keys previously tracked as direct tools.
        stale_utcp_names = [
            name
            for name in list(getattr(registry, "utcp_manuals", {}).keys())
            if name not in direct_tool_names and _is_direct_tool_manual(name, registry.utcp_manuals[name])
        ]

        for name in stale_utcp_names:
            try:
                registry.utcp_manuals.pop(name, None)
            except Exception:
                pass

        # 2) lazy registry snapshot: remove only direct metadata rows with same scope.
        if lazy_registry is None:
            return

        metadata_registry = getattr(lazy_registry, "metadata_registry", None)
        if not isinstance(metadata_registry, dict):
            return

        stale_lazy_names = [
            name
            for name, metadata in list(metadata_registry.items())
            if name not in direct_tool_names and getattr(metadata, "category", None) == "direct"
        ]

        for name in stale_lazy_names:
            metadata_registry.pop(name, None)

            implementation_cache = getattr(lazy_registry, "implementation_cache", None)
            if isinstance(implementation_cache, dict):
                implementation_cache.pop(name, None)

            cache_mtime = getattr(lazy_registry, "_cache_mtime", None)
            if isinstance(cache_mtime, dict):
                cache_mtime.pop(name, None)

            categories = getattr(lazy_registry, "categories", None)
            if isinstance(categories, dict):
                for category in list(categories.keys()):
                    try:
                        bucket = categories.get(category)
                        if not isinstance(bucket, list):
                            continue
                        categories[category] = [item for item in bucket if item != name]
                        if not categories[category]:
                            categories.pop(category, None)
                    except Exception:
                        continue


def register_utcp_manuals(
    manuals: dict[str, dict[str, Any]],
    *,
    source: str,
    file_paths: dict[str, str] | None,
    category: str | None,
    registry,
    lazy_registry=None,
) -> int:
    """Merge external UTCP manuals into the global registry."""
    if not manuals:
        return 0

    added = 0
    for name, manual in manuals.items():
        if not manual:
            continue

        if not manual.get("name"):
            manual["name"] = name
        if source and "_source" not in manual:
            manual["_source"] = source
        if category and not manual.get("_category"):
            manual["_category"] = category
        if file_paths and name in file_paths:
            manual["_file_path"] = file_paths[name]

        registry.utcp_manuals[name] = manual
        added += 1

        if lazy_registry is not None:
            aliases = manual.get("aliases")
            if aliases is not None:
                aliases = coerce_aliases(aliases)

            manual_file_path = (file_paths or {}).get(name)
            if manual_file_path:
                lazy_registry.register_metadata(
                    name=name,
                    description=manual.get("description", ""),
                    inputs=manual.get("inputs") or manual.get("parameters"),
                    category=manual.get("_category") or manual.get("category"),
                    file_path=manual_file_path,
                    aliases=aliases,
                    internal_generate_dependency=is_internal_generate_dependency_manual(manual),
                )
            else:
                lazy_registry.register_implementation(
                    name=name,
                    manual=manual,
                    description=manual.get("description", ""),
                    inputs=manual.get("inputs") or manual.get("parameters"),
                    category=manual.get("_category") or manual.get("category"),
                    aliases=aliases,
                    internal_generate_dependency=is_internal_generate_dependency_manual(manual),
                )

    return added


def _resolve_profile_filter_hooks():
    try:
        from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
        from kait_os_main.tools.tool_policy import should_skip_loading_tool

        return get_active_capability_profile(), should_skip_loading_tool
    except ImportError:
        return None, None


def _validate_utcp_manual(data: dict[str, Any], json_file: str, logger) -> None:
    try:
        from kait_os_main.schemas.utcp_validation import validate_utcp_tool

        validation_errors = validate_utcp_tool(data)
        if validation_errors:
            for err in validation_errors:
                raw_error = str(err)
                cache_key = _canonicalize_utcp_validation_error(raw_error)
                if not _register_utcp_validation_warning(cache_key):
                    continue
                logger.warning("[UTCP Validation] %s: %s", json_file, raw_error)
    except Exception as ve:
        logger.debug("[UTCP Validation] Skipped for %s: %s", data.get("name", "unknown"), ve)


def _load_category_manuals(
    categories_dir: str,
    active_profile,
    should_skip_loading_tool,
    logger,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], list[str]]:
    manuals: dict[str, dict[str, Any]] = {}
    file_paths: dict[str, str] = {}
    categories_found: list[str] = []

    if not os.path.isdir(categories_dir):
        return manuals, file_paths, categories_found

    for category_dir in sorted(os.listdir(categories_dir)):
        if category_dir.casefold() == "test":
            continue
        category_path = os.path.join(categories_dir, category_dir)
        if not os.path.isdir(category_path):
            continue

        category_loaded = 0
        for json_file in sorted(glob(os.path.join(category_path, "**", "*.json"), recursive=True)):
            if os.path.basename(json_file) == "category.json":
                continue
            try:
                with open(json_file, encoding="utf-8") as f:
                    data = json.load(f)
                name = data.get("name")
                if not name:
                    logger.warning("UTCP manual missing name: %s", json_file)
                    continue

                logical_category = str(data.get("category") or "").strip() or category_dir
                data["_category"] = logical_category
                if active_profile and should_skip_loading_tool:
                    if should_skip_loading_tool(tool_name=name, category=logical_category, profile=active_profile):
                        continue

                _validate_utcp_manual(data, json_file, logger)
                _admit_manual(
                    manuals,
                    file_paths,
                    name=str(name),
                    manual=data,
                    source_ref=json_file,
                    file_path=json_file,
                )
                category_loaded += 1
            except DuplicateToolNameError:
                raise
            except Exception as e:
                logger.error("Failed to load UTCP manual %s: %s", json_file, e)

        if category_loaded > 0:
            categories_found.append(f"{category_dir}({category_loaded})")
            logger.info("[UTCP Registry] Loaded %s tools from category: %s", category_loaded, category_dir)

    return manuals, file_paths, categories_found


def _load_extension_manuals(
    extensions_dir: str,
    active_profile,
    should_skip_loading_tool,
    logger,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], int]:
    manuals: dict[str, dict[str, Any]] = {}
    file_paths: dict[str, str] = {}
    loaded_count = 0
    if not os.path.isdir(extensions_dir):
        return manuals, file_paths, loaded_count

    for ext_dir in sorted(os.listdir(extensions_dir)):
        ext_path = os.path.join(extensions_dir, ext_dir)
        if not os.path.isdir(ext_path):
            continue

        for json_file in sorted(glob(os.path.join(ext_path, "**", "*.json"), recursive=True)):
            try:
                with open(json_file, encoding="utf-8") as f:
                    data = json.load(f)
                name = data.get("name")
                if not name:
                    continue

                safe_name = name.replace(".", "_")
                safe_ext_dir = ext_dir.replace(".", "_")
                namespaced_name = f"ext_{safe_ext_dir}_{safe_name}"
                data["name"] = namespaced_name
                data["_extension"] = ext_dir

                if active_profile and should_skip_loading_tool:
                    if should_skip_loading_tool(tool_name=namespaced_name, category=None, profile=active_profile):
                        continue

                _admit_manual(
                    manuals,
                    file_paths,
                    name=namespaced_name,
                    manual=data,
                    source_ref=json_file,
                    file_path=json_file,
                )
                loaded_count += 1
            except DuplicateToolNameError:
                raise
            except Exception as e:
                logger.error("Failed to load extension tool %s: %s", json_file, e)

    return manuals, file_paths, loaded_count


def _load_custom_manuals(
    custom_dir: str,
    active_profile,
    should_skip_loading_tool,
    is_unsafe_provider,
    logger,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], int]:
    manuals: dict[str, dict[str, Any]] = {}
    file_paths: dict[str, str] = {}
    custom_loaded = 0
    if not os.path.isdir(custom_dir):
        return manuals, file_paths, custom_loaded

    for root, dirs, files in os.walk(custom_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        dirs[:] = sorted(dirs)
        files = sorted(files)

        for file in files:
            if not file.endswith(".json") or file == "category.json":
                continue

            json_file = os.path.join(root, file)
            try:
                with open(json_file, encoding="utf-8") as f:
                    data = json.load(f)

                original_name = data.get("name") or os.path.splitext(file)[0]
                namespaced_name, category = build_custom_tool_name(root, custom_dir, original_name)

                data["name"] = namespaced_name
                data["_source"] = "custom"
                data["_original_name"] = str(original_name)
                data["_category"] = category

                if is_unsafe_provider(data):
                    logger.warning("Skipping unsafe custom tool: %s", namespaced_name)
                    continue

                if "execution_location" not in data:
                    data["execution_location"] = "server"

                if active_profile and should_skip_loading_tool:
                    if should_skip_loading_tool(tool_name=namespaced_name, category=category, profile=active_profile):
                        continue

                _admit_manual(
                    manuals,
                    file_paths,
                    name=namespaced_name,
                    manual=data,
                    source_ref=json_file,
                    file_path=json_file,
                )
                custom_loaded += 1
            except DuplicateToolNameError:
                raise
            except json.JSONDecodeError as e:
                logger.debug("Invalid JSON in custom tool %s: %s", json_file, e)
            except Exception as e:
                logger.debug("Error loading custom tool %s: %s", json_file, e)

    return manuals, file_paths, custom_loaded


def collect_utcp_manuals(
    utcp_directory: str | os.PathLike[str],
    *,
    is_unsafe_provider: Callable[[object], bool] | None,
    logger,
    include_extensions: bool = True,
    include_direct_tools: bool = True,
):
    """Load UTCP manuals (for shared discovery path between eager and lazy registries)."""
    utcp_dir = str(utcp_directory)
    active_profile, should_skip_loading_tool = _resolve_profile_filter_hooks()

    categories_found: list[str] = []
    loaded_manuals: dict[str, dict[str, Any]] = {}
    file_paths: dict[str, str] = {}

    category_manuals, category_files, categories = _load_category_manuals(
        os.path.join(utcp_dir, "categories"),
        active_profile,
        should_skip_loading_tool,
        logger,
    )
    loaded_manuals.update(category_manuals)
    file_paths.update(category_files)
    categories_found.extend(categories)

    if include_extensions:
        extension_manuals, extension_files, extension_loaded = _load_extension_manuals(
            os.path.join(utcp_dir, "extensions"),
            active_profile,
            should_skip_loading_tool,
            logger,
        )
        for name, manual in extension_manuals.items():
            source_ref = extension_files.get(name) or f"extension:{name}"
            _admit_manual(
                loaded_manuals,
                file_paths,
                name=name,
                manual=manual,
                source_ref=source_ref,
                file_path=extension_files.get(name),
            )
        if extension_loaded:
            categories_found.append(f"extensions({extension_loaded})")

    if not is_unsafe_provider:
        # 기존 시그니처는 callback을 강제하기 때문에 방어적으로 noop를 제공한다.
        is_unsafe_provider = lambda manual: False

    custom_manuals, custom_files, custom_loaded = _load_custom_manuals(
        os.path.join(utcp_dir, "custom"),
        active_profile,
        should_skip_loading_tool,
        is_unsafe_provider,
        logger,
    )
    for name, manual in custom_manuals.items():
        source_ref = custom_files.get(name) or f"custom:{name}"
        _admit_manual(
            loaded_manuals,
            file_paths,
            name=name,
            manual=manual,
            source_ref=source_ref,
            file_path=custom_files.get(name),
        )
    if custom_loaded > 0:
        logger.info("[UTCP Registry] Loaded %s custom tools from user directory", custom_loaded)
        categories_found.append(f"custom({custom_loaded})")

    direct_loaded = 0
    if include_direct_tools:
        direct_manuals = load_direct_tool_manuals(logger)
        for name, manual in direct_manuals.items():
            _admit_manual(
                loaded_manuals,
                file_paths,
                name=name,
                manual=manual,
                source_ref=f"direct:{name}",
            )
        direct_loaded = len(direct_manuals)
        if direct_loaded > 0:
            categories_found.append(f"direct({direct_loaded})")

    loaded_count = len(loaded_manuals)
    return loaded_manuals, file_paths, categories_found, loaded_count


def _load_direct_tool_manuals(logger) -> dict[str, dict[str, Any]]:
    manual_map: dict[str, dict[str, Any]] = {}
    from kait_os_main.core.directs.registry import get_direct_registry

    direct_registry = get_direct_registry()
    for type_name in direct_registry.list_types():
        manifest = direct_registry.get_manifest(type_name)
        if not manifest:
            continue

        tool_name = f"direct_{type_name}"
        manual_map[tool_name] = {
            "name": tool_name,
            "description": manifest.get("description") or manifest.get("label") or f"Direct Provider: {type_name}",
            "tool_provider": {"provider_type": "direct", "direct_type": type_name},
            "inputs": manifest.get("inputs", manifest.get("parameters", {"type": "object", "properties": {}})),
            "_source": "direct",
            "_category": "direct",
        }

    return manual_map


def load_direct_tool_manuals(logger: logging.Logger | None = None) -> dict[str, dict[str, Any]]:
    """Load direct tool manuals from direct registry without mutating global tool registry state."""
    return _load_direct_tool_manuals(logger or logging.getLogger(__name__))


def load_direct_tools_into_registry(registry, logger, lazy_registry=None) -> int:
    """Direct Provider들을 UTCP 도구로 로드합니다."""
    try:
        manual_map = _load_direct_tool_manuals(logger)
        direct_tool_names = set(manual_map.keys())
        _cleanup_stale_direct_tools(registry, direct_tool_names, lazy_registry)

        if not manual_map:
            return 0

        if lazy_registry is not None:
            return register_utcp_manuals(
                manual_map,
                source="direct",
                file_paths=None,
                category=None,
                registry=registry,
                lazy_registry=lazy_registry,
            )

        for tool_name, manual in manual_map.items():
            manual["name"] = tool_name
            manual["_source"] = "direct"
            registry.utcp_manuals[tool_name] = manual
        return len(manual_map)
    except Exception as e:
        logger.error("Failed to load direct tools into registry: %s", e)
        return 0


def load_utcp_manuals_from_disk(
    *,
    registry,
    lazy_registry,
    is_unsafe_provider,
    logger,
    directory: str | None = None,
) -> None:
    """Load UTCP manuals from disk into registry."""
    categories_found: list[str] = []
    previous_manuals: dict[str, dict[str, Any]] = dict(registry.utcp_manuals)
    previous_lazy_state: dict[str, object] | None = None

    if lazy_registry is not None:
        previous_lazy_state = {
            "metadata_registry": dict(lazy_registry.metadata_registry),
            "implementation_cache": dict(lazy_registry.implementation_cache),
            "_cache_mtime": dict(lazy_registry._cache_mtime),
            "categories": deepcopy(lazy_registry.categories),
            "initialized": getattr(lazy_registry, "_initialized", None),
        }

    try:
        from kait_os_main.core.system.path_provider import get_package_root
        if directory is None:
            utcp_dir = get_package_root() / "utcp"
        else:
            directory_path = Path(directory)
            if directory_path.name == "utcp":
                utcp_dir = directory_path
            elif (directory_path / "utcp").is_dir():
                utcp_dir = directory_path / "utcp"
            else:
                utcp_dir = directory_path

        loaded_manuals, file_paths, categories_found, loaded_count = collect_utcp_manuals(
            utcp_dir,
            is_unsafe_provider=is_unsafe_provider,
            logger=logger,
            include_extensions=True,
            include_direct_tools=True,
        )
        registry.utcp_manuals.clear()
        use_sync = callable(getattr(lazy_registry, "sync_metadata_registry", None))
        register_lazy_metadata = not use_sync

        if not use_sync and hasattr(lazy_registry, "metadata_registry"):
            lazy_registry.metadata_registry.clear()
            lazy_registry.implementation_cache.clear()
            if hasattr(lazy_registry, "_cache_mtime"):
                lazy_registry._cache_mtime.clear()
            if hasattr(lazy_registry, "categories"):
                lazy_registry.categories.clear()

        register_utcp_manuals(
            loaded_manuals,
            source="disk",
            file_paths=file_paths,
            category=None,
            registry=registry,
            lazy_registry=lazy_registry if register_lazy_metadata else None,
        )

        if use_sync:
            lazy_registry.sync_metadata_registry(loaded_manuals)

        logger.info("[UTCP Registry] Total tools loaded: %s", loaded_count)
        if categories_found:
            logger.info("[UTCP Registry] Categories: %s", ", ".join(categories_found))
    except Exception as outer:
        registry.utcp_manuals.clear()
        registry.utcp_manuals.update(previous_manuals)

        if previous_lazy_state is not None:
            lazy_registry.metadata_registry.clear()
            lazy_registry.metadata_registry.update(deepcopy(previous_lazy_state["metadata_registry"]))
            lazy_registry.implementation_cache.clear()
            lazy_registry.implementation_cache.update(deepcopy(previous_lazy_state["implementation_cache"]))
            lazy_registry._cache_mtime.clear()
            lazy_registry._cache_mtime.update(deepcopy(previous_lazy_state["_cache_mtime"]))
            lazy_registry.categories.clear()
            lazy_registry.categories.update(deepcopy(previous_lazy_state["categories"]))
            if previous_lazy_state["initialized"] is not None:
                lazy_registry._initialized = previous_lazy_state["initialized"]

        logger.error("UTCP manual loading failed: %s", outer)
