"""Shared helpers for system config providers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from ..contracts import VALID_DANGEROUS_ACTION_POLICIES


def parse_json_value(value: str) -> Any:
    """Parse JSON string value."""
    return json.loads(value)


def get_cached_user_env_value(context: dict[str, Any] | None, key: str) -> str | None:
    """
    Read request-scoped user env cache value.

    Tool runtime prefetches user env into context["_user_env_cache"] before
    parallel execution. Config providers should prefer this cache to avoid
    repeated DB calls (and AsyncSession concurrency races).
    """
    if not isinstance(context, dict):
        return None

    cache = context.get("_user_env_cache")
    if not isinstance(cache, dict):
        return None

    value = cache.get(key)
    if not isinstance(value, str):
        return None

    stripped = value.strip()
    return stripped or None


def coerce_user_identifier(value: Any) -> Any:
    """Normalize UUID-like identifiers from request context."""
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        return value

    raw = value.strip()
    if not raw:
        return None

    try:
        return UUID(raw)
    except Exception:
        return value


def normalize_paths(paths: list[Any]) -> list[str]:
    """Normalize + deduplicate filesystem paths, skipping invalid entries."""
    normalized: list[str] = []
    for entry in paths:
        if not entry or not isinstance(entry, str):
            continue
        try:
            normalized.append(str(Path(entry).expanduser().resolve()))
        except Exception:
            continue

    seen: set[str] = set()
    deduped: list[str] = []
    for entry in normalized:
        if entry in seen:
            continue
        seen.add(entry)
        deduped.append(entry)

    return deduped


def normalize_action_policies(
    raw_policies: Any,
    *,
    defaults: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Normalize action policies and merge connector defaults."""
    normalized: dict[str, str] = {}
    if isinstance(raw_policies, dict):
        for raw_key, raw_policy in raw_policies.items():
            action = str(raw_key).strip()
            if not action:
                continue
            policy = str(raw_policy).strip().lower()
            if policy not in VALID_DANGEROUS_ACTION_POLICIES:
                policy = "ask"
            normalized[action] = policy

    if defaults:
        for action, default_policy in defaults.items():
            normalized.setdefault(action, default_policy)

    return normalized
