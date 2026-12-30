"""Internal parts package for registry_base facade."""

from .core import (
    PathResolver,
    attach_manifest_metadata,
    ensure_kait_os_main_on_path,
    filter_constructor_kwargs,
    infer_plugin_root,
    resolve_module_path,
    resolve_plugin_module_path,
    validate_class,
    validate_manifest_contract,
)
from .flows import (
    discover_from_manifests,
    discover_from_path,
    register_from_manifest,
    resolve_module_path_for_manifest,
)
from .runtime import (
    add_plugin_path,
    describe_all,
    discover_plugins,
    get_type,
    refresh_registry,
    register_type,
    reload_type,
    remove_plugin_path,
    unregister_type,
)

__all__ = [
    "add_plugin_path",
    "PathResolver",
    "attach_manifest_metadata",
    "describe_all",
    "discover_from_manifests",
    "discover_from_path",
    "discover_plugins",
    "ensure_kait_os_main_on_path",
    "filter_constructor_kwargs",
    "get_type",
    "infer_plugin_root",
    "refresh_registry",
    "register_from_manifest",
    "register_type",
    "reload_type",
    "remove_plugin_path",
    "resolve_module_path",
    "resolve_module_path_for_manifest",
    "resolve_plugin_module_path",
    "unregister_type",
    "validate_class",
    "validate_manifest_contract",
]
