"""Plugin discovery orchestration for plugins router."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from .plugins_registry_access import (
    CATEGORY_REGISTRY_GETTERS,
    get_registry_by_category,
)

logger = logging.getLogger(__name__)

RegistryGetter = Callable[[], Any]


@dataclass(frozen=True)
class DiscoverySpec:
    """Category discovery configuration."""

    category: str
    relative_parts: tuple[str, ...]
    getter: RegistryGetter
    add_mode: Literal["candidate", "root"] = "candidate"
    refresh_direct_tools: bool = False


_DISCOVERY_LAYOUT: tuple[tuple[str, tuple[str, ...], Literal["candidate", "root"], bool], ...] = (
    ("handlers", ("handlers",), "candidate", False),
    ("directs", ("directs",), "candidate", True),
    ("providers", ("providers",), "candidate", False),
    ("embedding", ("embedding",), "candidate", False),
    ("rag", ("rag",), "candidate", False),
    ("stt", ("stt",), "candidate", False),
    ("tts", ("tts",), "candidate", False),
    ("realtime", ("realtime",), "candidate", False),
    ("music_generation", ("music_generation",), "candidate", False),
    ("ocr", ("ocr",), "candidate", False),
    ("image_editing", ("image_editing",), "candidate", False),
    ("storage", ("storage",), "candidate", False),
    ("parsers", ("parsers",), "candidate", False),
    ("processors", ("processors",), "candidate", False),
    ("viewports", ("viewports",), "candidate", False),
    ("nodes", ("nodes",), "candidate", False),
    ("edges", ("edges", "types"), "candidate", False),
    ("sessions", ("sessions",), "candidate", False),
    ("binders", ("binders",), "candidate", False),
    ("segments", ("segments",), "root", False),
    ("connectors", ("connectors",), "root", False),
    ("connector_handlers", ("connectors", "handlers"), "candidate", False),
    ("filters", ("filters",), "candidate", False),
)


def _build_default_discovery_specs() -> tuple[DiscoverySpec, ...]:
    specs: list[DiscoverySpec] = []
    for category, relative_parts, add_mode, refresh_direct_tools in _DISCOVERY_LAYOUT:
        getter = CATEGORY_REGISTRY_GETTERS.get(category)
        if getter is None:
            raise RuntimeError(f"missing registry getter for discovery category: {category}")
        specs.append(
            DiscoverySpec(
                category=category,
                relative_parts=relative_parts,
                getter=getter,
                add_mode=add_mode,
                refresh_direct_tools=refresh_direct_tools,
            )
        )
    return tuple(specs)


DEFAULT_DISCOVERY_SPECS: tuple[DiscoverySpec, ...] = _build_default_discovery_specs()


def discover_from_root(
    root_path: Path,
    plugin_paths: dict[str, list[str]] | None,
    *,
    record_paths: bool,
    specs: Sequence[DiscoverySpec] = DEFAULT_DISCOVERY_SPECS,
) -> int:
    """Discover plugins from all known categories under the root path."""
    discovered = 0

    for spec in specs:
        discovered += _discover_spec(spec, root_path, plugin_paths, record_paths=record_paths)

    return discovered


def _discover_spec(
    spec: DiscoverySpec,
    root_path: Path,
    plugin_paths: dict[str, list[str]] | None,
    *,
    record_paths: bool,
) -> int:
    candidate_path = root_path.joinpath(*spec.relative_parts)
    if not candidate_path.exists():
        return 0

    registry = spec.getter()
    if not registry:
        return 0

    add_path = root_path if spec.add_mode == "root" else candidate_path

    try:
        registry.add_plugin_path(add_path, discover=False)
        discovered = registry.discover_plugins()
    except Exception as exc:
        logger.error("Failed to discover %s: %s", spec.category, exc)
        return 0

    if record_paths and plugin_paths is not None:
        plugin_paths[spec.category].append(str(candidate_path))

    logger.info("Discovered %d %s from %s", discovered, spec.category, candidate_path)
    if not spec.refresh_direct_tools:
        return discovered

    return discovered + _refresh_direct_tools()


def discover_single_category_path(path: Path, plugin_paths: dict[str, list[str]] | None) -> int:
    """Try category-local discovery for direct category roots."""
    category = path.name
    registry = get_registry_by_category(category)
    if not registry:
        return 0

    discovered = 0
    try:
        registry.add_plugin_path(path, discover=False)
        discovered = registry.discover_plugins()
        if plugin_paths is not None:
            plugin_paths.setdefault(category, []).append(str(path))
        logger.info("Discovered %d %s from %s", discovered, category, path)
        if category == "directs":
            discovered += _refresh_direct_tools()
    except Exception as exc:
        logger.error("Failed to discover %s: %s", category, exc)
    return discovered


def _refresh_direct_tools() -> int:
    try:
        from kait_os_main.tools.tool_registry import load_direct_tools_into_registry

        return int(load_direct_tools_into_registry())
    except Exception as exc:
        logger.debug("Failed to refresh direct tools: %s", exc)
        return 0


__all__ = [
    "DiscoverySpec",
    "DEFAULT_DISCOVERY_SPECS",
    "discover_from_root",
    "discover_single_category_path",
]
