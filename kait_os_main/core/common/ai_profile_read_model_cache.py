"""AI profile/org-chart read-model cache.

This module owns the expensive per-user AIInstance list read model used by
AiProfileFilter org-chart rendering.

Boundaries:
- ``ai_instances`` remains the storage authority.
- This cache stores only prompt/read-model snapshots, never mutable ORM rows.
- AIInstance create/update/delete paths must queue invalidation after successful
  commit. Rollback must keep the previous cache entry valid.
- Cross-process invalidation is not claimed here; each runtime process owns its
  local read-model cache and also has a bounded TTL safety window.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from kait_os_main.utils.text_coercion import coerce_optional_text

logger = logging.getLogger(__name__)

_DEFAULT_TTL_SECONDS = float(os.getenv("AI_PROFILE_READ_MODEL_CACHE_TTL_SECONDS", "300"))
_MAX_CACHE_ENTRIES = int(os.getenv("AI_PROFILE_READ_MODEL_CACHE_MAX_ENTRIES", "2048"))


@dataclass(slots=True)
class _AIProfileCacheEntry:
    profiles: list[dict[str, Any]]
    created_at: float
    last_accessed_at: float
    version: int


_cache: dict[str, _AIProfileCacheEntry] = {}
_user_versions: dict[str, int] = {}
_global_version = 0
_locks: dict[str, asyncio.Lock] = {}
_cache_guard = asyncio.Lock()


def _normalize_user_id(user_id: Any) -> str | None:
    if user_id is None:
        return None
    value = str(user_id).strip()
    return value or None


def _normalize_ai_instance_id(ai_instance_id: Any) -> str | None:
    if ai_instance_id is None:
        return None
    value = str(ai_instance_id).strip()
    return value or None


def _now() -> float:
    return time.monotonic()


def _ttl_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("AI_PROFILE_READ_MODEL_CACHE_TTL_SECONDS", str(_DEFAULT_TTL_SECONDS))))
    except (TypeError, ValueError):
        return _DEFAULT_TTL_SECONDS


def _is_expired(entry: _AIProfileCacheEntry, *, now: float) -> bool:
    ttl = _ttl_seconds()
    if ttl <= 0:
        return True
    return now - entry.created_at > ttl


def _copy_profiles(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        return deepcopy(profiles)
    except Exception:
        copied: list[dict[str, Any]] = []
        for profile in profiles:
            if isinstance(profile, dict):
                copied.append(dict(profile))
        return copied


def _normalize_tags(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    normalized: list[str] = []
    for raw in value:
        text = str(raw).strip()
        if text:
            normalized.append(text)
    return normalized


def _snapshot_ai_instance(ai_instance: Any) -> dict[str, Any]:
    """Serialize an AIInstance ORM/object into a detached read-model snapshot."""
    snapshot: dict[str, Any] = {}

    ai_instance_id = _normalize_ai_instance_id(getattr(ai_instance, "ai_instance_id", None))
    user_id = _normalize_user_id(getattr(ai_instance, "user_id", None))
    name = coerce_optional_text(getattr(ai_instance, "name", None)) or "Unnamed AI"

    if ai_instance_id:
        snapshot["ai_instance_id"] = ai_instance_id
        # AiProfileFilter's org-member path historically uses instance_id.
        snapshot["instance_id"] = ai_instance_id
    if user_id:
        snapshot["user_id"] = user_id
    snapshot["name"] = name

    description = coerce_optional_text(getattr(ai_instance, "description", None))
    if description:
        snapshot["description"] = description

    purpose = coerce_optional_text(getattr(ai_instance, "purpose", None))
    if purpose:
        snapshot["purpose"] = purpose

    category = coerce_optional_text(getattr(ai_instance, "category", None))
    if category:
        snapshot["category"] = category

    tags = _normalize_tags(getattr(ai_instance, "tags", None))
    if tags:
        snapshot["tags"] = tags

    profile_image_url = coerce_optional_text(getattr(ai_instance, "profile_image_url", None))
    if profile_image_url:
        snapshot["profile_image_url"] = profile_image_url

    updated_at = getattr(ai_instance, "updated_at", None)
    if updated_at is not None:
        snapshot["updated_at"] = str(updated_at)

    return snapshot


def invalidate_ai_profile_read_model_cache(user_id: Any | None = None) -> None:
    """Invalidate cached AI profile/org-chart read models.

    The function is synchronous so SQLAlchemy after_commit hooks can call it
    without awaiting. Local commit invalidation is exact for this process; TTL is
    the safety valve for processes that did not observe the write transaction.
    """
    global _global_version

    normalized = _normalize_user_id(user_id)
    if normalized is None:
        _cache.clear()
        _global_version += 1
        logger.info(
            "[AIProfileReadModelCache] Invalidated all AI profile read-model entries: global_version=%s",
            _global_version,
        )
        return

    _cache.pop(normalized, None)
    _user_versions[normalized] = _user_versions.get(normalized, 0) + 1
    logger.info(
        "[AIProfileReadModelCache] Invalidated AI profile read model: user_id=%s version=%s",
        normalized,
        get_ai_profile_read_model_cache_version(normalized),
    )


def get_ai_profile_read_model_cache_version(user_id: Any | None = None) -> int:
    """Return the local read-model invalidation version for a user.

    Context filter cache keys use this as a cheap invalidation token. It changes
    only after committed AI profile create/update/delete events observed in this
    process; the cache TTL remains the cross-process safety valve.
    """
    normalized = _normalize_user_id(user_id)
    if normalized is None:
        return int(_global_version)
    return int(_global_version + _user_versions.get(normalized, 0))


def get_ai_profile_read_model_cache_stats() -> dict[str, Any]:
    return {
        "entries": len(_cache),
        "users": sorted(_cache.keys()),
        "versions": dict(_user_versions),
        "global_version": _global_version,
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

    expired = [key for key, entry in _cache.items() if _is_expired(entry, now=now)]
    for key in expired:
        _cache.pop(key, None)

    overflow = len(_cache) - _MAX_CACHE_ENTRIES
    if overflow <= 0:
        return

    for key, _entry in sorted(_cache.items(), key=lambda item: item[1].last_accessed_at)[:overflow]:
        _cache.pop(key, None)


def _version_or_local(user_id: Any, version: int | None = None) -> int:
    if version is not None:
        return int(version)
    return get_ai_profile_read_model_cache_version(user_id)


async def get_ai_profile_db_revision(db: Any, user_id: Any) -> int | None:
    """Return a DB-authoritative profile content revision for a user's AI profile graph.

    This is content-based rather than process-local. Any runtime process that can
    read the committed DB state computes the same revision before ContextBuilder
    filter cache-key creation, so stale in-memory caches cannot hide committed
    profile changes.
    """
    cache_key = _normalize_user_id(user_id)
    if not cache_key or db is None or not hasattr(db, "execute"):
        return None

    try:
        from sqlalchemy import select

        from kait_os_main.db_models.cognitive_architecture import AIInstance
        from kait_os_main.utils.json_utils import safe_json_dumps

        result = await db.execute(
            select(
                AIInstance.ai_instance_id,
                AIInstance.name,
                AIInstance.description,
                AIInstance.purpose,
                AIInstance.category,
                AIInstance.tags,
                AIInstance.profile_image_url,
            )
            .where(AIInstance.user_id == cache_key)
            .order_by(AIInstance.ai_instance_id)
        )
        rows = []
        for row in result.all():
            mapping = getattr(row, "_mapping", None)
            if mapping is not None:
                values = dict(mapping)
            elif isinstance(row, dict):
                values = dict(row)
            else:
                values = {
                    "ai_instance_id": getattr(row, "ai_instance_id", None),
                    "name": getattr(row, "name", None),
                    "description": getattr(row, "description", None),
                    "purpose": getattr(row, "purpose", None),
                    "category": getattr(row, "category", None),
                    "tags": getattr(row, "tags", None),
                    "profile_image_url": getattr(row, "profile_image_url", None),
                }
            rows.append(
                {
                    "ai_instance_id": str(values.get("ai_instance_id") or ""),
                    "name": values.get("name") or "",
                    "description": values.get("description"),
                    "purpose": values.get("purpose"),
                    "category": values.get("category") or "_uncategorized",
                    "tags": [str(tag) for tag in (values.get("tags") or [])],
                    "profile_image_url": values.get("profile_image_url"),
                }
            )
        payload = safe_json_dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return int(sha256(payload.encode("utf-8")).hexdigest()[:16], 16)
    except Exception as exc:
        logger.warning("[AIProfileReadModelCache] Failed to compute DB profile revision: %s", exc)
        return None


async def get_user_ai_profile_snapshots(db: Any, user_id: Any, *, version: int | None = None) -> list[dict[str, Any]]:
    """Return per-user AI profile snapshots through the local read-model cache."""
    cache_key = _normalize_user_id(user_id)
    if not cache_key:
        return []

    now = _now()
    cache_version = _version_or_local(cache_key, version)
    entry = _cache.get(cache_key)
    if entry is not None and entry.version == cache_version and not _is_expired(entry, now=now):
        entry.last_accessed_at = now
        logger.debug(
            "[AIProfileReadModelCache] hit user_id=%s entries=%s version=%s",
            cache_key,
            len(entry.profiles),
            cache_version,
        )
        return _copy_profiles(entry.profiles)

    lock = await _get_user_lock(cache_key)
    async with lock:
        now = _now()
        cache_version = _version_or_local(cache_key, version)
        entry = _cache.get(cache_key)
        if entry is not None and entry.version == cache_version and not _is_expired(entry, now=now):
            entry.last_accessed_at = now
            logger.debug(
                "[AIProfileReadModelCache] hit-after-lock user_id=%s entries=%s version=%s",
                cache_key,
                len(entry.profiles),
                cache_version,
            )
            return _copy_profiles(entry.profiles)

        from kait_os_main.crud.ai import crud_cognitive_architecture

        ai_instances = await crud_cognitive_architecture.list_ai_instances(db, user_id)
        profiles = [_snapshot_ai_instance(ai_instance) for ai_instance in (ai_instances or [])]
        _cache[cache_key] = _AIProfileCacheEntry(
            profiles=_copy_profiles(profiles),
            created_at=now,
            last_accessed_at=now,
            version=cache_version,
        )
        _prune_if_needed(now)
        logger.info(
            "[AIProfileReadModelCache] miss user_id=%s loaded_entries=%s version=%s",
            cache_key,
            len(profiles),
            cache_version,
        )
        return _copy_profiles(profiles)


async def get_ai_profile_snapshot_for_user(
    db: Any,
    *,
    user_id: Any,
    ai_instance_id: Any,
    version: int | None = None,
) -> dict[str, Any] | None:
    """Return one AI profile snapshot from the per-user read-model cache."""
    target_id = _normalize_ai_instance_id(ai_instance_id)
    if not target_id:
        return None

    profiles = await get_user_ai_profile_snapshots(db, user_id, version=version)
    for profile in profiles:
        profile_id = _normalize_ai_instance_id(profile.get("ai_instance_id") or profile.get("instance_id"))
        if profile_id == target_id:
            return dict(profile)
    return None
