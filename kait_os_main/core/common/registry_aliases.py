from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any

from kait_os_main.core.common.path_usage_observability import record_path_usage


def normalize_alias_name(name: object) -> str:
    """Normalize alias/canonical names to the shared registry lookup shape."""
    return str(name or "").strip().lower()


def resolve_alias_name(alias_map: Mapping[str, str], name: object) -> str:
    """Resolve a possibly-aliased name to its canonical registry key."""
    normalized = normalize_alias_name(name)
    if not normalized:
        return ""
    resolved = alias_map.get(normalized, normalized)
    if resolved != normalized:
        record_path_usage(
            "legacy_compat_mapping_usage",
            "registry_aliases.resolve_alias_name",
            detail=f"{normalized}->{resolved}",
        )
    return resolved


def register_manifest_aliases(
    alias_map: MutableMapping[str, str],
    manifest: dict[str, Any] | None,
    *,
    canonical_key: str,
) -> None:
    """
    Register aliases declared in a manifest into an alias map.

    Args:
        alias_map: Mutable alias mapping (alias -> canonical name)
        manifest: Manifest payload containing canonical key and aliases
        canonical_key: Key name that stores canonical type (e.g. "provider")
    """
    if not manifest:
        return

    canonical_name = normalize_alias_name(manifest.get(canonical_key))
    if not canonical_name:
        return

    aliases = manifest.get("aliases")
    if not isinstance(aliases, list):
        return

    for alias in aliases:
        alias_name = normalize_alias_name(alias)
        if alias_name:
            alias_map[alias_name] = canonical_name


__all__ = [
    "normalize_alias_name",
    "resolve_alias_name",
    "register_manifest_aliases",
]
