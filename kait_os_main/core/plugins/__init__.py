"""KAIT plugin contract utilities."""

from .contracts import (
    EXTENSION_CONTRACTS,
    PLUGIN_MANIFEST_FILENAME,
    REGISTRY_EXTENSION_MAP,
    PluginContractIssue,
    discover_plugin_roots,
    get_plugin_schema_path,
    load_plugin_manifest,
    resolve_registry_plugin_paths,
    validate_plugin_manifest,
)
from .runtime_loader import (
    RuntimeInjection,
    RuntimePluginEntry,
    RuntimePluginReport,
    get_runtime_plugin_search_roots,
    load_runtime_plugins,
)
from .runtime_refresh import (
    RuntimeChangedPathGroups,
    RuntimeHotReloadResult,
    RuntimeHotReloadWatchRoots,
    RuntimePluginRefreshResult,
    classify_runtime_changed_paths,
    refresh_runtime_hot_assets_for_changes,
    refresh_runtime_plugins_for_app,
    resolve_runtime_hot_reload_watch_roots,
    sync_context_filters_for_app,
)
from .runtime_watch_service import PluginRuntimeWatchService

__all__ = [
    "EXTENSION_CONTRACTS",
    "PLUGIN_MANIFEST_FILENAME",
    "REGISTRY_EXTENSION_MAP",
    "PluginContractIssue",
    "discover_plugin_roots",
    "get_plugin_schema_path",
    "load_plugin_manifest",
    "resolve_registry_plugin_paths",
    "validate_plugin_manifest",
    "RuntimeInjection",
    "RuntimePluginEntry",
    "RuntimePluginReport",
    "get_runtime_plugin_search_roots",
    "load_runtime_plugins",
    "RuntimeChangedPathGroups",
    "RuntimeHotReloadResult",
    "RuntimeHotReloadWatchRoots",
    "RuntimePluginRefreshResult",
    "classify_runtime_changed_paths",
    "refresh_runtime_hot_assets_for_changes",
    "refresh_runtime_plugins_for_app",
    "resolve_runtime_hot_reload_watch_roots",
    "sync_context_filters_for_app",
    "PluginRuntimeWatchService",
]
