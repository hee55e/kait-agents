"""Provider type contract helpers (single validation entrypoint)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from kait_os_main.config.tool_metadata import get_allowed_provider_types

# Internal-only provider types declared by handlers but not exposed as user tool providers.
INTERNAL_ONLY_PROVIDER_TYPES: frozenset[str] = frozenset(
    {
        "ai_profile_manager",
        "ai_instance_creator",
        "agent_creator",
        "corpus_manager",
    }
)

# Provider types that can execute local code, shell commands, or mutate host state.
UNSAFE_PROVIDER_TYPES: frozenset[str] = frozenset(
    {
        "native",
        "shell",
        "file",
        "terminal",
        "python_sandbox",
    }
)


def normalize_provider_type(provider_type: str | None) -> str:
    """Normalize provider type token to canonical lowercase string."""
    return str(provider_type or "").strip().lower()


def is_unsafe_provider(tool_data: dict[str, object] | None) -> bool:
    """Return whether a manual uses a provider type that must be treated as unsafe."""
    if not isinstance(tool_data, dict):
        return False

    tool_provider = tool_data.get("tool_provider")
    if not isinstance(tool_provider, dict):
        return False

    provider_type = tool_provider.get("provider_type")
    if isinstance(provider_type, list):
        return any(
            normalize_provider_type(item if isinstance(item, str) else None) in UNSAFE_PROVIDER_TYPES
            for item in provider_type
        )
    return normalize_provider_type(provider_type if isinstance(provider_type, str) else None) in UNSAFE_PROVIDER_TYPES


def _dedupe_provider_types(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _collect_handler_manifest_provider_types() -> list[str]:
    handlers_root = Path(__file__).resolve().parents[1] / "tools" / "handlers"
    provider_types: list[str] = []

    if not handlers_root.exists():
        return provider_types

    for manifest_path in handlers_root.rglob("manifest.json"):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue

        if not isinstance(data, dict):
            continue

        for item in data.get("provider_types", []):
            normalized = normalize_provider_type(item if isinstance(item, str) else None)
            if normalized:
                provider_types.append(normalized)

        for additional in data.get("additional_handlers", []):
            if not isinstance(additional, dict):
                continue
            for item in additional.get("provider_types", []):
                normalized = normalize_provider_type(item if isinstance(item, str) else None)
                if normalized:
                    provider_types.append(normalized)

    return provider_types


@lru_cache(maxsize=8)
def _list_allowed_provider_types_cached(
    include_dynamic: bool,
    include_internal: bool,
) -> tuple[str, ...]:
    raw_types = get_allowed_provider_types(include_dynamic=False)
    normalized = [normalize_provider_type(item) for item in raw_types]
    if include_dynamic:
        normalized.extend(_collect_handler_manifest_provider_types())
        try:
            dynamic_runtime_types = get_allowed_provider_types(include_dynamic=True)
        except Exception:
            dynamic_runtime_types = []
        normalized.extend(normalize_provider_type(item) for item in dynamic_runtime_types)
    normalized = [item for item in normalized if item]
    if not include_internal:
        normalized = [item for item in normalized if item not in INTERNAL_ONLY_PROVIDER_TYPES]
    return tuple(_dedupe_provider_types(normalized))


def list_allowed_provider_types(
    *,
    include_dynamic: bool = True,
    include_internal: bool = False,
    refresh: bool = False,
) -> list[str]:
    """Return normalized allowed provider types from SSOT metadata facade."""
    if refresh:
        _list_allowed_provider_types_cached.cache_clear()
    return list(_list_allowed_provider_types_cached(include_dynamic, include_internal))


def is_allowed_provider_type(
    provider_type: str | None,
    *,
    include_dynamic: bool = True,
    include_internal: bool = False,
) -> bool:
    normalized = normalize_provider_type(provider_type)
    if not normalized:
        return False
    return normalized in set(
        list_allowed_provider_types(include_dynamic=include_dynamic, include_internal=include_internal)
    )


def validate_provider_type(
    provider_type: str | None,
    *,
    include_dynamic: bool = True,
    include_internal: bool = False,
) -> str:
    """Validate provider type against SSOT and return normalized token."""
    normalized = normalize_provider_type(provider_type)
    if not normalized:
        raise ValueError("tool_provider.provider_type must be a non-empty string")

    allowed_types = list_allowed_provider_types(
        include_dynamic=include_dynamic,
        include_internal=include_internal,
    )
    if normalized not in set(allowed_types):
        raise ValueError(f"Invalid provider_type: {normalized}. Allowed: {', '.join(allowed_types)}")
    return normalized


def clear_provider_type_cache() -> None:
    _list_allowed_provider_types_cached.cache_clear()


__all__ = [
    "INTERNAL_ONLY_PROVIDER_TYPES",
    "UNSAFE_PROVIDER_TYPES",
    "clear_provider_type_cache",
    "is_unsafe_provider",
    "is_allowed_provider_type",
    "list_allowed_provider_types",
    "normalize_provider_type",
    "validate_provider_type",
]
