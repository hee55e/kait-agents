"""Runtime plugin refresh helpers."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled
from kait_os_main.core.common.registry_base import RegistryPathReloadResult
from kait_os_main.core.plugins.runtime_loader import (
    RuntimePluginReport,
    _resolve_direct_registry,
    _resolve_embedding_provider_registry,
    _resolve_image_editing_registry,
    _resolve_llm_provider_registry,
    _resolve_music_generation_provider_registry,
    _resolve_ocr_provider_registry,
    _resolve_rag_provider_registry,
    _resolve_realtime_provider_registry,
    _resolve_stt_provider_registry,
    _resolve_tts_provider_registry,
    get_runtime_plugin_search_roots,
    load_runtime_plugins,
)
from kait_os_main.core.runtime.service_ports import get_connector_registry
from kait_os_main.core.system.path_provider import get_package_root

logger = logging.getLogger(__name__)


DIRECT_RUNTIME_REGISTRY_RESOLVERS: tuple[tuple[str, Callable[[], Any]], ...] = (
    ("direct", _resolve_direct_registry),
    ("llm", _resolve_llm_provider_registry),
    ("embedding", _resolve_embedding_provider_registry),
    ("rag", _resolve_rag_provider_registry),
    ("stt", _resolve_stt_provider_registry),
    ("tts", _resolve_tts_provider_registry),
    ("ocr", _resolve_ocr_provider_registry),
    ("image_editing", _resolve_image_editing_registry),
    ("realtime", _resolve_realtime_provider_registry),
    ("music_generation", _resolve_music_generation_provider_registry),
)


@dataclass(slots=True)
class RuntimePluginRefreshResult:
    """Result payload for runtime plugin refresh operations."""

    discovered: int
    synced_filters: int
    seeded_filters: int
    report: RuntimePluginReport


@dataclass(slots=True, frozen=True)
class RuntimeHotReloadWatchRoots:
    """Hot-reload root contract shared by path classification and filesystem watching."""

    runtime_plugin_roots: tuple[Path, ...]
    handler_roots: tuple[Path, ...]
    filter_roots: tuple[Path, ...]
    utcp_roots: tuple[Path, ...]
    connector_roots: tuple[Path, ...] = ()
    direct_roots: tuple[Path, ...] = ()

    @property
    def all_roots(self) -> tuple[Path, ...]:
        merged = list(self.runtime_plugin_roots)
        merged.extend(self.handler_roots)
        merged.extend(self.filter_roots)
        merged.extend(self.utcp_roots)
        merged.extend(self.connector_roots)
        merged.extend(self.direct_roots)
        return tuple(_dedupe_paths(merged))


@dataclass(slots=True, frozen=True)
class RuntimeChangedPathGroups:
    """Grouped changed paths by subsystem."""

    plugin_paths: tuple[Path, ...]
    handler_paths: tuple[Path, ...]
    filter_paths: tuple[Path, ...]
    utcp_paths: tuple[Path, ...]
    connector_paths: tuple[Path, ...] = ()
    direct_paths: tuple[Path, ...] = ()

    @property
    def all_paths(self) -> tuple[Path, ...]:
        merged = list(self.plugin_paths)
        merged.extend(self.handler_paths)
        merged.extend(self.filter_paths)
        merged.extend(self.utcp_paths)
        merged.extend(self.connector_paths)
        merged.extend(self.direct_paths)
        return tuple(_dedupe_paths(merged))


@dataclass(slots=True)
class HandlerHotReloadResult:
    reloaded_types: list[str] = field(default_factory=list)
    unregistered_types: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FilterHotReloadResult:
    reloaded_types: list[str] = field(default_factory=list)
    unregistered_types: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class UTCPHotReloadResult:
    mode: str = "none"  # none | incremental | full
    reloaded_tools: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DirectHotReloadResult:
    reloaded_types_by_category: dict[str, list[str]] = field(default_factory=dict)
    unregistered_types_by_category: dict[str, list[str]] = field(default_factory=dict)
    deferred_categories: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ConnectorHotReloadResult:
    mode: str = "none"  # none | reload
    summary: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RuntimeHotReloadResult:
    """Aggregated hot-reload outcome for one debounced change batch."""

    changed_paths: list[str] = field(default_factory=list)
    plugin_refreshed: bool = False
    plugin_discovered: int = 0
    handler_reloaded_types: list[str] = field(default_factory=list)
    handler_unregistered_types: list[str] = field(default_factory=list)
    filter_reloaded_types: list[str] = field(default_factory=list)
    filter_unregistered_types: list[str] = field(default_factory=list)
    direct_reloaded_types: dict[str, list[str]] = field(default_factory=dict)
    direct_unregistered_types: dict[str, list[str]] = field(default_factory=dict)
    utcp_reload_mode: str = "none"
    utcp_reloaded_tools: list[str] = field(default_factory=list)
    utcp_summary: dict[str, Any] = field(default_factory=dict)
    connector_reload_mode: str = "none"
    connector_summary: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    reload_started_at: str | None = None
    reload_completed_at: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


def _normalize_path(path: str | Path) -> Path:
    candidate = path if isinstance(path, Path) else Path(str(path))
    candidate = candidate.expanduser()
    try:
        return candidate.resolve()
    except Exception:
        return candidate.absolute()


def _dedupe_paths(paths: Iterable[Path]) -> list[Path]:
    result: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        normalized = _normalize_path(path)
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_under_any(path: Path, roots: Sequence[Path]) -> bool:
    return any(_is_under(path, root) for root in roots)


_HANDLER_REGISTRY_MODULE = "kait_os_main.tools.handlers.registry"
_HANDLER_REGISTRY_CLASS = "HandlerRegistry"
_FILTER_REGISTRY_MODULE = "kait_os_main.core.context.filters.registry"
_FILTER_REGISTRY_CLASS = "FilterRegistry"
_DIRECT_RUNTIME_STATIC_ROOTS: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("direct", ("core", "directs", "providers"), "kait_os_main.core.directs.registry", "DirectRegistry"),
    (
        "llm",
        ("core", "llm_direct", "providers"),
        "kait_os_main.core.llm_direct.providers.registry",
        "ProviderRegistry",
    ),
    (
        "embedding",
        ("core", "embedding_direct", "providers"),
        "kait_os_main.core.embedding_direct.registry",
        "EmbeddingProviderRegistry",
    ),
    (
        "rag",
        ("core", "rag_direct", "providers"),
        "kait_os_main.core.rag_direct.registry",
        "RAGProviderRegistry",
    ),
    (
        "stt",
        ("core", "stt_direct", "providers"),
        "kait_os_main.core.stt_direct.registry",
        "STTProviderRegistry",
    ),
    (
        "tts",
        ("core", "tts_direct", "providers"),
        "kait_os_main.core.tts_direct.registry",
        "TTSProviderRegistry",
    ),
    (
        "ocr",
        ("core", "ocr_direct", "providers"),
        "kait_os_main.core.ocr_direct.registry",
        "OCRProviderRegistry",
    ),
    (
        "image_editing",
        ("core", "image_editing_direct", "providers"),
        "kait_os_main.core.image_editing_direct.factory",
        "ProviderRegistry",
    ),
    (
        "realtime",
        ("core", "realtime_direct", "providers"),
        "kait_os_main.core.realtime_direct.registry",
        "RealtimeProviderRegistry",
    ),
    (
        "music_generation",
        ("core", "music_generation_direct", "providers"),
        "kait_os_main.core.music_generation_direct.registry",
        "MusicGenerationProviderRegistry",
    ),
)


_DIRECT_RUNTIME_REGISTRY_METADATA: dict[str, tuple[str, str]] = {
    category: (module_name, class_name)
    for category, _core_parts, module_name, class_name in _DIRECT_RUNTIME_STATIC_ROOTS
}


def _resolve_existing_registry_instance(
    *,
    module_name: str,
    class_name: str,
) -> tuple[Any | None, str]:
    """Return an already-loaded registry without triggering discovery."""

    module = sys.modules.get(module_name)
    if module is None:
        return None, "module_not_loaded"

    registry_class = getattr(module, class_name, None)
    if registry_class is None:
        return None, "registry_class_missing"

    instance = getattr(registry_class, "_instance", None)
    if instance is None:
        return None, "instance_not_initialized"
    if bool(getattr(instance, "_initializing", False)) or not bool(getattr(instance, "_initialized", False)):
        return None, "initialization_in_progress"
    return instance, "ready"


def _resolve_configured_paths(raw_value: str | None) -> list[Path]:
    if not raw_value:
        return []

    package_root = get_package_root()
    resolved_paths: list[Path] = []
    for raw_path in str(raw_value).split(","):
        raw_path = raw_path.strip()
        if not raw_path:
            continue
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = package_root / candidate
        resolved_paths.append(candidate)
    return _dedupe_paths(resolved_paths)


def _resolve_existing_registry_plugin_paths(
    *,
    module_name: str,
    class_name: str,
    log: logging.Logger,
) -> list[Path]:
    """
    Read plugin paths from an already-loaded registry instance without instantiating it.

    Hot-reload watch root resolution must stay cheap. Creating handler/provider registries
    here eagerly imports the full runtime surface and can add a large resident-memory spike
    before the watch service has even started.
    """

    module = sys.modules.get(module_name)
    if module is None:
        return []

    registry_class = getattr(module, class_name, None)
    if registry_class is None:
        return []

    instance = getattr(registry_class, "_instance", None)
    if instance is None:
        return []

    plugin_getter = getattr(instance, "list_plugin_paths", None)
    if not callable(plugin_getter):
        return []

    try:
        return _dedupe_paths(plugin_getter())
    except Exception as exc:
        log.debug(
            "[Plugins] Failed to read existing registry plugin paths (%s.%s): %s",
            module_name,
            class_name,
            exc,
        )
        return []


def _load_handler_watch_roots(*, log: logging.Logger) -> list[Path]:
    try:
        core_roots = [get_package_root() / "tools" / "handlers"]
        plugin_roots = _resolve_existing_registry_plugin_paths(
            module_name=_HANDLER_REGISTRY_MODULE,
            class_name=_HANDLER_REGISTRY_CLASS,
            log=log,
        )
        return _dedupe_paths([*core_roots, *plugin_roots])
    except Exception as exc:
        log.debug("[Plugins] Failed to resolve handler watch roots: %s", exc)
        return []


def _load_filter_watch_roots(*, log: logging.Logger) -> list[Path]:
    try:
        core_roots = [get_package_root() / "core" / "context" / "filters"]
        configured_roots = _resolve_configured_paths(
            os.getenv("CUSTOM_FILTERS_PATHS", "custom_components/filters")
        )
        plugin_roots = _resolve_existing_registry_plugin_paths(
            module_name=_FILTER_REGISTRY_MODULE,
            class_name=_FILTER_REGISTRY_CLASS,
            log=log,
        )
        return _dedupe_paths([*core_roots, *configured_roots, *plugin_roots])
    except Exception as exc:
        log.debug("[Plugins] Failed to resolve filter watch roots: %s", exc)
        return []


def _load_connector_watch_roots(*, log: logging.Logger) -> list[Path]:
    try:
        return _dedupe_paths([get_package_root() / "connectors"])
    except Exception as exc:
        log.debug("[Plugins] Failed to resolve connector watch roots: %s", exc)
        return []


def _load_direct_watch_roots(*, log: logging.Logger) -> dict[str, tuple[Path, ...]]:
    result: dict[str, tuple[Path, ...]] = {}

    for category, core_parts, module_name, class_name in _DIRECT_RUNTIME_STATIC_ROOTS:
        roots = [
            get_package_root().joinpath(*core_parts),
            *_resolve_existing_registry_plugin_paths(
                module_name=module_name,
                class_name=class_name,
                log=log,
            ),
        ]
        deduped_roots = _dedupe_paths(roots)
        if deduped_roots:
            result[category] = tuple(deduped_roots)

    return result


def resolve_runtime_hot_reload_watch_roots(*, log: logging.Logger | None = None) -> RuntimeHotReloadWatchRoots:
    """Resolve the shared hot-reload root contract for plugins, registries, connectors, directs, and UTCP."""

    target_logger = log or logger
    runtime_plugin_roots = _dedupe_paths(get_runtime_plugin_search_roots())
    handler_roots = _load_handler_watch_roots(log=target_logger)
    filter_roots = _load_filter_watch_roots(log=target_logger)
    utcp_roots = _dedupe_paths([get_package_root() / "utcp"])
    connector_roots = _load_connector_watch_roots(log=target_logger)
    direct_root_map = _load_direct_watch_roots(log=target_logger)
    direct_roots = _dedupe_paths(
        root for roots in direct_root_map.values() for root in roots
    )
    return RuntimeHotReloadWatchRoots(
        runtime_plugin_roots=tuple(runtime_plugin_roots),
        handler_roots=tuple(handler_roots),
        filter_roots=tuple(filter_roots),
        utcp_roots=tuple(utcp_roots),
        connector_roots=tuple(connector_roots),
        direct_roots=tuple(direct_roots),
    )


def classify_runtime_changed_paths(
    changed_paths: Iterable[str | Path],
    *,
    watch_roots: RuntimeHotReloadWatchRoots,
) -> RuntimeChangedPathGroups:
    """Classify changed paths using the shared hot-reload root contract."""

    normalized_paths = _dedupe_paths(_normalize_path(path) for path in changed_paths)

    plugin_paths: list[Path] = []
    handler_paths: list[Path] = []
    filter_paths: list[Path] = []
    utcp_paths: list[Path] = []
    connector_paths: list[Path] = []
    direct_paths: list[Path] = []

    for path in normalized_paths:
        if _is_under_any(path, watch_roots.runtime_plugin_roots):
            plugin_paths.append(path)
        if _is_under_any(path, watch_roots.handler_roots):
            handler_paths.append(path)
        if _is_under_any(path, watch_roots.filter_roots):
            filter_paths.append(path)
        if _is_under_any(path, watch_roots.utcp_roots):
            utcp_paths.append(path)
        if _is_under_any(path, watch_roots.connector_roots):
            connector_paths.append(path)
        if _is_under_any(path, watch_roots.direct_roots):
            direct_paths.append(path)

    return RuntimeChangedPathGroups(
        plugin_paths=tuple(_dedupe_paths(plugin_paths)),
        handler_paths=tuple(_dedupe_paths(handler_paths)),
        filter_paths=tuple(_dedupe_paths(filter_paths)),
        utcp_paths=tuple(_dedupe_paths(utcp_paths)),
        connector_paths=tuple(_dedupe_paths(connector_paths)),
        direct_paths=tuple(_dedupe_paths(direct_paths)),
    )


def _apply_registry_hot_reload(
    changed_paths: Sequence[Path],
    *,
    registry_getter,
    unavailable_error_prefix: str,
    log: logging.Logger | None = None,
) -> RegistryPathReloadResult:
    if not changed_paths:
        return RegistryPathReloadResult(reloaded_types=(), unregistered_types=(), errors=())

    try:
        registry = registry_getter()
    except Exception as exc:
        return RegistryPathReloadResult(
            reloaded_types=(),
            unregistered_types=(),
            errors=(f"{unavailable_error_prefix}:{exc}",),
        )

    try:
        return registry.reload_changed_paths(list(changed_paths))
    except Exception as exc:
        target_logger = log or logger
        target_logger.warning("[Plugins] Registry hot reload failed (%s): %s", unavailable_error_prefix, exc)
        return RegistryPathReloadResult(
            reloaded_types=(),
            unregistered_types=(),
            errors=(f"reload_exception:{unavailable_error_prefix}:{exc}",),
        )


def _reload_handlers_for_paths(
    changed_paths: Sequence[Path],
    *,
    log: logging.Logger | None = None,
) -> HandlerHotReloadResult:
    result = HandlerHotReloadResult()
    target_logger = log or logger

    if changed_paths:
        try:
            from kait_os_main.tools.handlers.native.native_handler import NativeToolsHandler

            NativeToolsHandler.clear_stable_dynamic_module_cache()
        except Exception as exc:
            target_logger.debug("[Plugins] Failed to clear native dynamic handler cache: %s", exc)

    def _get_handler_registry():
        from kait_os_main.tools.handlers.registry import get_handler_registry

        return get_handler_registry()

    delta = _apply_registry_hot_reload(
        changed_paths,
        registry_getter=_get_handler_registry,
        unavailable_error_prefix="handler_registry_unavailable",
        log=target_logger,
    )
    result.reloaded_types = list(delta.reloaded_types)
    result.unregistered_types = list(delta.unregistered_types)
    result.errors = list(delta.errors)
    return result


def _reload_filters_for_paths(
    changed_paths: Sequence[Path],
    *,
    log: logging.Logger | None = None,
) -> FilterHotReloadResult:
    result = FilterHotReloadResult()

    def _get_filter_registry():
        from kait_os_main.core.context.filters.registry import get_filter_registry

        return get_filter_registry()

    delta = _apply_registry_hot_reload(
        changed_paths,
        registry_getter=_get_filter_registry,
        unavailable_error_prefix="filter_registry_unavailable",
        log=log,
    )
    result.reloaded_types = list(delta.reloaded_types)
    result.unregistered_types = list(delta.unregistered_types)
    result.errors = list(delta.errors)
    return result


def _reload_direct_registries_for_paths(
    changed_paths: Sequence[Path],
    *,
    log: logging.Logger | None = None,
) -> DirectHotReloadResult:
    result = DirectHotReloadResult()
    if not changed_paths:
        return result

    target_logger = log or logger
    root_map = _load_direct_watch_roots(log=target_logger)

    for category, roots in root_map.items():
        category_paths = [path for path in changed_paths if _is_under_any(path, roots)]
        if not category_paths:
            continue

        registry_metadata = _DIRECT_RUNTIME_REGISTRY_METADATA.get(category)
        if registry_metadata is None:
            continue
        module_name, class_name = registry_metadata
        registry, registry_state = _resolve_existing_registry_instance(
            module_name=module_name,
            class_name=class_name,
        )
        if registry is None:
            result.deferred_categories[category] = [str(path) for path in category_paths]
            target_logger.debug(
                "[Plugins] Direct registry hot reload deferred: category=%s state=%s paths=%s",
                category,
                registry_state,
                [str(path) for path in category_paths],
            )
            continue

        try:
            delta = registry.reload_changed_paths(list(category_paths))
        except Exception as exc:
            target_logger.warning("[Plugins] Direct registry hot reload failed (%s): %s", category, exc)
            result.errors.append(f"reload_exception:{category}:{exc}")
            continue
        if delta.reloaded_types:
            result.reloaded_types_by_category[category] = list(delta.reloaded_types)
        if delta.unregistered_types:
            result.unregistered_types_by_category[category] = list(delta.unregistered_types)
        if delta.errors:
            result.errors.extend(delta.errors)

    return result


def _extract_utcp_tool_name(manifest_path: Path) -> str | None:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    name = payload.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if manifest_path.suffix.lower() == ".json":
        return manifest_path.stem
    return None


def _complete_utcp_full_reload(
    *,
    result: UTCPHotReloadResult,
    lazy_registry,
    load_utcp_manuals_from_disk,
) -> UTCPHotReloadResult:
    result.mode = "full"
    if is_lazy_loading_enabled():
        result.summary = lazy_registry.reload_all()
        return result

    load_utcp_manuals_from_disk()
    result.summary = {"mode": "eager"}
    return result


def _reload_utcp_tools_for_paths(
    changed_paths: Sequence[Path],
    *,
    log: logging.Logger | None = None,
) -> UTCPHotReloadResult:
    target_logger = log or logger
    result = UTCPHotReloadResult()

    json_paths = [
        path
        for path in changed_paths
        if path.suffix.lower() == ".json" and path.name.lower() not in {"category.json", "_metadata.json"}
    ]

    if not changed_paths:
        return result

    try:
        from kait_os_main.tools.tool_registry import lazy_registry, load_utcp_manuals_from_disk
    except Exception as exc:
        target_logger.warning("[Plugins] UTCP hot reload failed before handling paths: %s", exc)
        result.errors.append(str(exc))
        return result

    if not json_paths:
        return _complete_utcp_full_reload(
            result=result,
            lazy_registry=lazy_registry,
            load_utcp_manuals_from_disk=load_utcp_manuals_from_disk,
        )

    try:
        if not is_lazy_loading_enabled():
            return _complete_utcp_full_reload(
                result=result,
                lazy_registry=lazy_registry,
                load_utcp_manuals_from_disk=load_utcp_manuals_from_disk,
            )

        full_reload_needed = len(json_paths) != len(changed_paths)

        for tool_path in json_paths:
            if not tool_path.exists():
                full_reload_needed = True
                continue

            tool_name = _extract_utcp_tool_name(tool_path)
            if not tool_name:
                full_reload_needed = True
                continue

            resolved_tool_name = tool_name
            try:
                resolver = getattr(lazy_registry, "resolve_tool_name")
            except AttributeError:
                resolver = None

            if callable(resolver):
                resolved_tool_name = resolver(tool_name)
            elif tool_name not in lazy_registry.metadata_registry:
                resolved_tool_name = None

            if not resolved_tool_name:
                full_reload_needed = True
                continue

            if lazy_registry.reload_tool(resolved_tool_name):
                result.reloaded_tools.append(resolved_tool_name)
            else:
                full_reload_needed = True

        if full_reload_needed:
            return _complete_utcp_full_reload(
                result=result,
                lazy_registry=lazy_registry,
                load_utcp_manuals_from_disk=load_utcp_manuals_from_disk,
            )

        if result.reloaded_tools:
            result.mode = "incremental"
            result.reloaded_tools = sorted(set(result.reloaded_tools))
        return result
    except Exception as exc:
        target_logger.warning("[Plugins] UTCP hot reload failed: %s", exc)
        result.errors.append(str(exc))
        return result


def _reload_connectors_for_paths(
    changed_paths: Sequence[Path],
    *,
    log: logging.Logger | None = None,
) -> ConnectorHotReloadResult:
    result = ConnectorHotReloadResult()
    if not changed_paths:
        return result

    target_logger = log or logger
    connector_root = _normalize_path(get_package_root() / "connectors")
    compiled_manifest_path = connector_root / "manifest.json"
    manifest_paths = [path for path in changed_paths if path.name.lower() == "manifest.json"]
    if not manifest_paths:
        return result

    needs_compile = any(_normalize_path(path) != compiled_manifest_path for path in manifest_paths)

    try:
        if needs_compile:
            from kait_os_main.connectors.compile_manifest import write_manifest

            write_manifest(compiled_manifest_path)

        connector_registry = get_connector_registry()
        previous_count = len(connector_registry.list_connector_ids())
        connector_registry.reload_manifest()
        current_count = len(connector_registry.list_connector_ids())
        epoch = int(connector_registry.increment_epoch())

        result.mode = "reload"
        result.summary = {
            "compiled": needs_compile,
            "previous_count": previous_count,
            "current_count": current_count,
            "epoch": epoch,
        }
        return result
    except Exception as exc:
        target_logger.warning("[Plugins] Connector hot reload failed: %s", exc)
        result.errors.append(str(exc))
        return result


async def sync_context_filters_for_app(app: Any, *, log: logging.Logger | None = None) -> tuple[int, int]:
    """
    Rebuild ContextBuilder filter snapshot and seed DB defaults.

    Snapshot-isolation invariant:
    - Never mutate the live ContextBuilder instance in-place during hot reload.
    - Build/initialize a fresh instance and swap references atomically after success.
      In-flight requests keep using the previous builder safely.

    Returns:
        (synced_filters, seeded_filters)
    """
    if app is None:
        return 0, 0

    from kait_os_main.core.context.provider import (
        get_context_builder_instance,
        set_context_builder_instance,
    )
    from kait_os_main.core.context.builder import ContextBuilder
    from kait_os_main.core.runtime.service_ports import ensure_system_context_filters
    from kait_os_main.db_models.database import AsyncSessionLocal

    target_logger = log or logger
    app_state = getattr(app, "state", None)
    previous_builder = getattr(app_state, "context_builder", None) if app_state is not None else None
    if previous_builder is None:
        previous_builder = get_context_builder_instance()

    next_builder = ContextBuilder()

    async with AsyncSessionLocal() as db:
        await next_builder.initialize(db)
        seed_result = await ensure_system_context_filters(
            db,
            available_filters=next_builder.available_filters,
        )

    # Atomic reference swap after successful bootstrap.
    if app_state is not None:
        setattr(app_state, "context_builder", next_builder)
    set_context_builder_instance(next_builder)

    synced_filters = len(getattr(next_builder, "available_filters", {}) or {})
    seeded_filters = int(seed_result.get("created", 0))
    target_logger.info(
        "[Plugins] Context filter sync complete: synced=%d seeded=%d (builder_swapped=%s)",
        synced_filters,
        seeded_filters,
        previous_builder is not next_builder,
    )
    return synced_filters, seeded_filters


async def refresh_runtime_plugins_for_app(
    *,
    app: Any,
    roots: Iterable[str] | None = None,
    discovered_roots: Iterable[str | Path] | None = None,
    changed_paths: Iterable[str | Path] | None = None,
    sync_context_filters: bool = True,
    log: logging.Logger | None = None,
) -> RuntimePluginRefreshResult:
    """
    Refresh plugins from runtime roots and synchronize optional subsystems.
    """
    target_logger = log or logger
    resolved_roots = get_runtime_plugin_search_roots(roots)
    report = load_runtime_plugins(
        roots=resolved_roots,
        discovered_roots=discovered_roots,
        changed_paths=changed_paths,
    )

    if app is not None:
        app_state = getattr(app, "state", None)
        if app_state is not None:
            setattr(app_state, "runtime_plugin_report", report.to_dict())

    # Keep direct_* UTCP manuals synchronized with DirectRegistry changes.
    try:
        from kait_os_main.tools.tool_registry import load_direct_tools_into_registry

        refreshed = load_direct_tools_into_registry()
        if refreshed > 0:
            target_logger.info("[Plugins] Refreshed direct tool manuals: %d", refreshed)
    except Exception as exc:
        target_logger.debug("[Plugins] Failed to refresh direct tool manuals: %s", exc)

    synced_filters = 0
    seeded_filters = 0
    if sync_context_filters and report.status == "passed":
        synced_filters, seeded_filters = await sync_context_filters_for_app(app, log=target_logger)
    elif sync_context_filters:
        target_logger.warning("[Plugins] Context builder retained: plugin activation rejected")

    return RuntimePluginRefreshResult(
        discovered=report.loaded_plugin_count,
        synced_filters=synced_filters,
        seeded_filters=seeded_filters,
        report=report,
    )


async def refresh_runtime_hot_assets_for_changes(
    *,
    app: Any,
    changed_paths: Iterable[str | Path],
    sync_context_filters: bool = True,
    log: logging.Logger | None = None,
) -> RuntimeHotReloadResult:
    """
    Apply runtime hot reload for a debounced file-change batch.

    Rules:
    - Plugin-root changes: refresh runtime plugins (registry injection + context sync).
    - Core handler/filter/direct changes: RegistryBase path-level reload/unregister.
    - Connector manifest changes: rebuild/reload connector catalog.
    - UTCP JSON changes: incremental reload if possible, otherwise full reload.
    - Path classification and filesystem watching share the same root contract from
      ``resolve_runtime_hot_reload_watch_roots``.
    """

    target_logger = log or logger
    total_started = time.perf_counter()
    input_paths = _dedupe_paths(_normalize_path(path) for path in changed_paths)
    watch_roots = resolve_runtime_hot_reload_watch_roots(log=target_logger)
    grouped = classify_runtime_changed_paths(input_paths, watch_roots=watch_roots)
    classified_path_set = set(grouped.all_paths)
    unclassified_paths = [path for path in input_paths if path not in classified_path_set]
    result = RuntimeHotReloadResult(
        changed_paths=[str(path) for path in grouped.all_paths],
        reload_started_at=_utc_now_iso(),
        diagnostics={
            "input_path_count": len(input_paths),
            "classified_path_count": len(classified_path_set),
            "unclassified_paths": [str(path) for path in unclassified_paths],
            "durations_ms": {},
            "watch_roots": {
                "runtime_plugin_roots": [str(path) for path in watch_roots.runtime_plugin_roots],
                "handler_roots": [str(path) for path in watch_roots.handler_roots],
                "filter_roots": [str(path) for path in watch_roots.filter_roots],
                "utcp_roots": [str(path) for path in watch_roots.utcp_roots],
                "connector_roots": [str(path) for path in watch_roots.connector_roots],
                "direct_roots": [str(path) for path in watch_roots.direct_roots],
            },
            "classified_paths": {
                "plugin_paths": [str(path) for path in grouped.plugin_paths],
                "handler_paths": [str(path) for path in grouped.handler_paths],
                "filter_paths": [str(path) for path in grouped.filter_paths],
                "utcp_paths": [str(path) for path in grouped.utcp_paths],
                "connector_paths": [str(path) for path in grouped.connector_paths],
                "direct_paths": [str(path) for path in grouped.direct_paths],
            },
        },
    )

    plugin_activation_failed = False

    if grouped.plugin_paths:
        plugin_started = time.perf_counter()
        plugin_result = await refresh_runtime_plugins_for_app(
            app=app,
            changed_paths=grouped.plugin_paths,
            # Publish one builder only after both plugin and core-filter admission.
            sync_context_filters=False,
            log=target_logger,
        )
        result.plugin_refreshed = True
        result.plugin_discovered = plugin_result.discovered
        plugin_activation_failed = plugin_result.report.status != "passed"
        if plugin_activation_failed:
            result.errors.append(
                f"plugin_activation_rejected:{plugin_result.report.status}:"
                f"errors={plugin_result.report.error_count}"
            )
        result.diagnostics["durations_ms"]["plugin_refresh"] = round(
            (time.perf_counter() - plugin_started) * 1000.0,
            3,
        )

    # Plugin root refresh already covers handler plugins. Keep targeted reload for core handler roots only.
    core_handler_paths = [
        path for path in grouped.handler_paths if not _is_under_any(path, watch_roots.runtime_plugin_roots)
    ]
    handler_started = time.perf_counter()
    handler_result = await asyncio.to_thread(_reload_handlers_for_paths, core_handler_paths, log=target_logger)
    result.diagnostics["durations_ms"]["handler_registry"] = round(
        (time.perf_counter() - handler_started) * 1000.0,
        3,
    )
    if handler_result.reloaded_types:
        result.handler_reloaded_types = handler_result.reloaded_types
    if handler_result.unregistered_types:
        result.handler_unregistered_types = handler_result.unregistered_types
    if handler_result.errors:
        result.errors.extend(handler_result.errors)

    # Plugin root refresh already covers filter plugins. Keep targeted reload for core filter roots only.
    core_filter_paths = [
        path for path in grouped.filter_paths if not _is_under_any(path, watch_roots.runtime_plugin_roots)
    ]
    filter_started = time.perf_counter()
    filter_result = await asyncio.to_thread(_reload_filters_for_paths, core_filter_paths, log=target_logger)
    result.diagnostics["durations_ms"]["filter_registry"] = round(
        (time.perf_counter() - filter_started) * 1000.0,
        3,
    )
    if filter_result.reloaded_types:
        result.filter_reloaded_types = filter_result.reloaded_types
    if filter_result.unregistered_types:
        result.filter_unregistered_types = filter_result.unregistered_types
    if filter_result.errors:
        result.errors.extend(filter_result.errors)

    if (core_filter_paths or grouped.plugin_paths) and app is not None and sync_context_filters:
        if filter_result.errors or plugin_activation_failed:
            result.diagnostics["context_builder_publication"] = "retained_after_activation_rejection"
            target_logger.warning("[Plugins] Context builder retained: filter/plugin activation rejected")
        else:
            await sync_context_filters_for_app(app, log=target_logger)
            result.diagnostics["context_builder_publication"] = "replaced"
    core_direct_paths = [
        path for path in grouped.direct_paths if not _is_under_any(path, watch_roots.runtime_plugin_roots)
    ]
    direct_started = time.perf_counter()
    direct_result = await asyncio.to_thread(
        _reload_direct_registries_for_paths,
        core_direct_paths,
        log=target_logger,
    )
    result.diagnostics["durations_ms"]["direct_registry"] = round(
        (time.perf_counter() - direct_started) * 1000.0,
        3,
    )
    if direct_result.reloaded_types_by_category:
        result.direct_reloaded_types = direct_result.reloaded_types_by_category
    if direct_result.unregistered_types_by_category:
        result.direct_unregistered_types = direct_result.unregistered_types_by_category
    if direct_result.errors:
        result.errors.extend(direct_result.errors)
    if direct_result.deferred_categories:
        result.diagnostics["direct_deferred_categories"] = dict(direct_result.deferred_categories)

    connector_started = time.perf_counter()
    connector_result = await asyncio.to_thread(
        _reload_connectors_for_paths,
        list(grouped.connector_paths),
        log=target_logger,
    )
    result.diagnostics["durations_ms"]["connector_registry"] = round(
        (time.perf_counter() - connector_started) * 1000.0,
        3,
    )
    result.connector_reload_mode = connector_result.mode
    if connector_result.summary:
        result.connector_summary = connector_result.summary
    if connector_result.errors:
        result.errors.extend(connector_result.errors)

    utcp_started = time.perf_counter()
    utcp_result = await asyncio.to_thread(
        _reload_utcp_tools_for_paths,
        list(grouped.utcp_paths),
        log=target_logger,
    )
    result.diagnostics["durations_ms"]["utcp_registry"] = round(
        (time.perf_counter() - utcp_started) * 1000.0,
        3,
    )
    result.utcp_reload_mode = utcp_result.mode
    if utcp_result.reloaded_tools:
        result.utcp_reloaded_tools = utcp_result.reloaded_tools
    if utcp_result.summary:
        result.utcp_summary = utcp_result.summary
    if utcp_result.errors:
        result.errors.extend(utcp_result.errors)

    result.reload_completed_at = _utc_now_iso()
    result.diagnostics["durations_ms"]["total"] = round(
        (time.perf_counter() - total_started) * 1000.0,
        3,
    )
    result.diagnostics["summary"] = {
        "plugin_refreshed": result.plugin_refreshed,
        "plugin_discovered": result.plugin_discovered,
        "handler_reloaded_count": len(result.handler_reloaded_types),
        "filter_reloaded_count": len(result.filter_reloaded_types),
        "direct_reloaded_count": sum(len(items) for items in result.direct_reloaded_types.values()),
        "direct_deferred_count": sum(
            len(items)
            for items in (result.diagnostics.get("direct_deferred_categories") or {}).values()
        ),
        "connector_reload_mode": result.connector_reload_mode,
        "utcp_reload_mode": result.utcp_reload_mode,
        "utcp_reloaded_count": len(result.utcp_reloaded_tools),
        "error_count": len(result.errors),
    }

    return result


__all__ = [
    "RuntimeChangedPathGroups",
    "RuntimeHotReloadResult",
    "RuntimeHotReloadWatchRoots",
    "RuntimePluginRefreshResult",
    "classify_runtime_changed_paths",
    "refresh_runtime_plugins_for_app",
    "refresh_runtime_hot_assets_for_changes",
    "resolve_runtime_hot_reload_watch_roots",
    "sync_context_filters_for_app",
]
