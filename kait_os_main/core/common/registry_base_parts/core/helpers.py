from __future__ import annotations

import inspect
import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def filter_constructor_kwargs(cls_type: type, **kwargs) -> dict[str, Any]:
    """Filter kwargs to match class constructor signature."""
    try:
        sig = inspect.signature(cls_type.__init__)
        params = sig.parameters
        if any(param.kind == param.VAR_KEYWORD for param in params.values()):
            return kwargs
        return {key: value for key, value in kwargs.items() if key in params and key != "self"}
    except (ValueError, TypeError):
        return kwargs


def resolve_module_path(manifest_path: Path, entry_point: str) -> str:
    """Resolve python module path for core modules."""
    module_dir = manifest_path.parent
    entry_file = Path(entry_point)
    if entry_file.suffix == "":
        entry_file = entry_file.with_suffix(".py")

    parts = list(module_dir.parts)
    try:
        kait_os_main_idx = parts.index("kait_os_main")
        relative_parts = parts[kait_os_main_idx:]
        module_parts = relative_parts + [entry_file.stem]
        return ".".join(module_parts)
    except ValueError:
        return f"{module_dir.name}.{entry_file.stem}"


def resolve_plugin_module_path(
    manifest_path: Path,
    entry_point: str,
    plugin_sys_paths: set[str],
) -> str:
    """Resolve python module path for plugin modules."""
    module_dir = manifest_path.parent.resolve()
    entry_file = Path(entry_point)
    if entry_file.suffix == "":
        entry_file = entry_file.with_suffix(".py")

    plugin_paths = sorted(
        (Path(path_str) for path_str in plugin_sys_paths),
        key=lambda path: len(path.parts),
        reverse=True,
    )

    for plugin_path in plugin_paths:
        try:
            relative_path = module_dir.relative_to(plugin_path)
            module_parts = list(relative_path.parts) + [entry_file.stem]
            return ".".join(module_parts)
        except ValueError:
            continue

    return f"{module_dir.name}.{entry_file.stem}"


def attach_manifest_metadata(
    *,
    manifest_data: dict[str, Any],
    manifest_path: Path,
    is_plugin: bool,
    plugin_root: Path | None,
) -> dict[str, Any]:
    """Attach shared metadata fields to manifest payload."""
    try:
        stat_result = manifest_path.stat()
        manifest_mtime_ns = int(stat_result.st_mtime_ns)
    except OSError:
        manifest_mtime_ns = None

    payload = {
        **manifest_data,
        "_manifest_path": str(manifest_path),
        "_manifest_mtime_ns": manifest_mtime_ns,
    }
    if is_plugin:
        payload["_is_plugin"] = True
        if plugin_root is not None:
            payload["_source_path"] = str(plugin_root)
    return payload


def validate_class(type_class: type, base_class: type | None) -> bool:
    """Validate class inheritance against registry base class."""
    if not base_class:
        return True
    return issubclass(type_class, base_class)


def validate_manifest_contract(
    *,
    manifest_data: dict[str, Any],
    manifest_path: Path,
    manifest_required_keys: set[str],
    type_name_key: str,
    class_name_key: str,
    entry_point_key: str,
) -> None:
    """Validate baseline manifest contract for safe deterministic loading."""
    missing = manifest_required_keys - manifest_data.keys()
    if missing:
        raise ValueError(f"Manifest missing required keys {missing} at {manifest_path}")

    for key in {type_name_key, class_name_key} & set(manifest_data.keys()):
        value = manifest_data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Manifest key '{key}' must be a non-empty string at {manifest_path}")

    if entry_point_key not in manifest_data:
        return

    entry_value = manifest_data.get(entry_point_key)
    if not isinstance(entry_value, str) or not entry_value.strip():
        raise ValueError(f"Manifest key '{entry_point_key}' must be a non-empty string at {manifest_path}")

    entry_path = Path(entry_value)
    if entry_path.is_absolute():
        raise ValueError(f"Manifest entry_point must be relative (got absolute path) at {manifest_path}")
    if ".." in entry_path.parts:
        raise ValueError(f"Manifest entry_point cannot contain '..' at {manifest_path}")


def ensure_kait_os_main_on_path(registry_name: str) -> None:
    """
    Ensure project root is present in sys.path so `import kait_os_main.*` always works.

    Notes:
    - Python import path must include the parent directory of `kait_os_main` package.
    - This helper is used by plugin discovery paths where current working directory may vary.
    """
    current_file = Path(__file__).resolve()
    kait_os_main_dir = next((parent for parent in current_file.parents if parent.name == "kait_os_main"), None)
    if kait_os_main_dir is None or not kait_os_main_dir.exists():
        return

    project_root = kait_os_main_dir.parent
    project_root_str = str(project_root)
    if project_root_str in sys.path:
        return

    sys.path.insert(0, project_root_str)
    logger.debug("[%s] Added project root to sys.path: %s", registry_name, project_root_str)


def infer_plugin_root(manifest_path: Path, plugin_sys_paths: set[str]) -> Path | None:
    """Infer plugin root path from manifest path and known plugin sys paths."""
    resolved_manifest = manifest_path.resolve()
    for plugin_path_str in plugin_sys_paths:
        plugin_path = Path(plugin_path_str)
        try:
            resolved_manifest.relative_to(plugin_path)
            return plugin_path
        except ValueError:
            continue
    return None
