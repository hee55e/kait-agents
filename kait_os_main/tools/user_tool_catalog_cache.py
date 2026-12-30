"""User-tool catalog/manual read-model cache.

This module is the single owner for the expensive user-tool catalog read model.

Boundaries:
- ``user_tools`` table remains the storage authority.
- This cache owns per-user read/normalize/serialize results used by request
  preflight and binding fallback.
- Request-scoped UTCP manuals remain execution-boundary snapshots and must not be
  treated as the catalog authority.
- Tool handlers remain lazily loaded by the global/lazy tool registry.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

_DEFAULT_TTL_SECONDS = float(os.getenv("USER_TOOL_CATALOG_CACHE_TTL_SECONDS", "3600"))
_MAX_CACHE_ENTRIES = int(os.getenv("USER_TOOL_CATALOG_CACHE_MAX_ENTRIES", "2048"))


@dataclass(slots=True)
class _CatalogCacheEntry:
    manuals: dict[str, dict[str, Any]]
    created_at: float
    last_accessed_at: float
    version: int


_cache: dict[str, _CatalogCacheEntry] = {}
_user_versions: dict[str, int] = {}
_locks: dict[str, asyncio.Lock] = {}
_cache_guard = asyncio.Lock()


def _normalize_user_id(user_id: Any) -> str | None:
    if user_id is None:
        return None
    value = str(user_id).strip()
    return value or None


def _now() -> float:
    return time.monotonic()


def _ttl_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("USER_TOOL_CATALOG_CACHE_TTL_SECONDS", str(_DEFAULT_TTL_SECONDS))))
    except (TypeError, ValueError):
        return _DEFAULT_TTL_SECONDS


def _is_expired(entry: _CatalogCacheEntry, *, now: float) -> bool:
    ttl = _ttl_seconds()
    if ttl <= 0:
        return True
    return now - entry.created_at > ttl


def _copy_manuals(manuals: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    cloned = clone_json_value(manuals)
    if isinstance(cloned, dict):
        return {str(name): manual for name, manual in cloned.items() if isinstance(manual, dict)}
    return {str(name): dict(manual) for name, manual in manuals.items() if isinstance(manual, dict)}


def invalidate_user_tool_catalog_cache(user_id: Any | None = None) -> None:
    """Invalidate cached user-tool read models.

    This is intentionally synchronous so SQLAlchemy after_commit hooks can call it
    without awaiting. Cross-process invalidation is not claimed here; each runtime
    process owns its local read-model cache and invalidates on local CRUD commits.
    """
    normalized = _normalize_user_id(user_id)
    if normalized is None:
        _cache.clear()
        _user_versions.clear()
        logger.info("[UserToolCatalogCache] Invalidated all user tool catalog entries")
        return

    _cache.pop(normalized, None)
    _user_versions[normalized] = _user_versions.get(normalized, 0) + 1
    logger.info(
        "[UserToolCatalogCache] Invalidated user tool catalog: user_id=%s version=%s",
        normalized,
        _user_versions[normalized],
    )


def get_user_tool_catalog_cache_stats() -> dict[str, Any]:
    return {
        "entries": len(_cache),
        "users": sorted(_cache.keys()),
        "versions": dict(_user_versions),
        "ttl_seconds": _ttl_seconds(),
        "max_entries": _MAX_CACHE_ENTRIES,
    }


async def _get_user_lock(cache_key: str) -> asyncio.Lock:
    async with _cache_guard:
        lock = _locks.get(cache_key)
        if lock is None:
            lock = asyncio.Lock()
            _locks[cache_key] = lock
        return lock


def _prune_if_needed(now: float) -> None:
    if len(_cache) <= _MAX_CACHE_ENTRIES:
        return
    # Expired entries first, then oldest last-accessed entries.
    expired = [key for key, entry in _cache.items() if _is_expired(entry, now=now)]
    for key in expired:
        _cache.pop(key, None)
    overflow = len(_cache) - _MAX_CACHE_ENTRIES
    if overflow <= 0:
        return
    for key, _entry in sorted(_cache.items(), key=lambda item: item[1].last_accessed_at)[:overflow]:
        _cache.pop(key, None)


async def get_active_user_tool_catalog_manuals(db: Any, user_id: Any) -> dict[str, dict[str, Any]]:
    """Return active user-tool UTCP manuals through the per-user read-model cache."""
    cache_key = _normalize_user_id(user_id)
    if not db or not cache_key:
        return {}

    now = _now()
    version = _user_versions.get(cache_key, 0)
    entry = _cache.get(cache_key)
    if entry is not None and entry.version == version and not _is_expired(entry, now=now):
        entry.last_accessed_at = now
        logger.debug(
            "[UserToolCatalogCache] hit user_id=%s entries=%s version=%s",
            cache_key,
            len(entry.manuals),
            version,
        )
        return _copy_manuals(entry.manuals)

    lock = await _get_user_lock(cache_key)
    async with lock:
        now = _now()
        version = _user_versions.get(cache_key, 0)
        entry = _cache.get(cache_key)
        if entry is not None and entry.version == version and not _is_expired(entry, now=now):
            entry.last_accessed_at = now
            logger.debug(
                "[UserToolCatalogCache] hit-after-lock user_id=%s entries=%s version=%s",
                cache_key,
                len(entry.manuals),
                version,
            )
            return _copy_manuals(entry.manuals)

        from kait_os_main.crud.user import get_active_user_tools_as_utcp

        manuals = await get_active_user_tools_as_utcp(db, user_id)
        manuals = manuals if isinstance(manuals, dict) else {}
        snapshot = _copy_manuals(manuals)
        _cache[cache_key] = _CatalogCacheEntry(
            manuals=snapshot,
            created_at=now,
            last_accessed_at=now,
            version=version,
        )
        _prune_if_needed(now)
        logger.info(
            "[UserToolCatalogCache] miss user_id=%s loaded_entries=%s version=%s",
            cache_key,
            len(snapshot),
            version,
        )
        return _copy_manuals(snapshot)
