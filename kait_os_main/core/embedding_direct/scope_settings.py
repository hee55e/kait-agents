"""Resolution of per-RAG-scope settings against the global default.

``db_models.rag_scope_setting`` stores what the Owner decided; this module
answers the question the rest of the code actually asks: *for this scope, what
is in effect right now?*

Three properties matter and are the reason this is a separate module rather than
a helper inside each scope:

**Absence means inherit.** A missing row, or a ``NULL`` column, falls through to
the process-wide default. An empty table therefore reproduces the previous
behaviour exactly — no collection name changes, no vector is orphaned. That is a
compatibility requirement: the live corpus collection ``kait_corpus_431bd6ce`` is
derived from the global identity.

**``NULL`` is not ``False``.** "Nobody decided" and "the Owner switched it off"
are different statements. Collapsing them would make an unset scope look
deliberately disabled, and would also make it impossible to tell a fresh install
from a disabled one.

**Reads are synchronous and never touch the database.** The switches are called
on hot paths (every turn save, every repo build), so resolution reads a
process-local cache. When the cache has no entry — first call, expired TTL, or no
database at all — resolution falls back to the global default, which is exactly
the pre-existing behaviour. A missing cache is a cold start, never an error.

The cache is refreshed on startup and invalidated on write; the TTL exists so a
row changed by another process (worker, second backend) is picked up without a
restart.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

#: How long a cached row is trusted before a background refresh is attempted.
CACHE_TTL_SECONDS = 60.0

#: Scope names, matching ``RagScopeRuntime.scope``.
SCOPES: tuple[str, ...] = ("corpus", "session", "repo")

#: The single global partition. Corpus uses it; it is also every scope's fallback.
PROCESS_SCOPE_KEY = "process"


def ai_scope_key(ai_instance_id: UUID | str | None) -> str | None:
    """Scope key for the ``ai`` axis, or ``None`` when the id is missing.

    Returning ``None`` rather than a placeholder is deliberate: a placeholder
    would create a row nobody can address, and callers must fall back to the
    global default instead.
    """
    if not ai_instance_id:
        return None
    return f"ai:{ai_instance_id}"


def user_scope_key(user_id: UUID | str | None) -> str | None:
    """Scope key for the ``user`` axis, or ``None`` when the id is missing."""
    if not user_id:
        return None
    return f"user:{user_id}"


@dataclass(frozen=True)
class ScopeSettings:
    """One stored row, as stored. ``None`` fields mean "inherit"."""

    scope: str
    scope_key: str
    write_enabled: bool | None = None
    search_enabled: bool | None = None
    embedding_provider: str | None = None
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    settings: dict[str, Any] = field(default_factory=dict)

    def has_identity_override(self) -> bool:
        return bool(self.embedding_provider or self.embedding_model or self.embedding_dimension)


_lock = threading.RLock()
_cache: dict[tuple[str, str], tuple[float, ScopeSettings]] = {}


def _now() -> float:
    return time.monotonic()


def clear_cache() -> None:
    """Drop every cached row. Used by writes and by tests."""
    with _lock:
        _cache.clear()


def invalidate(scope: str | None = None, scope_key: str | None = None) -> None:
    """Drop one cached row, or every row for ``scope``, or everything."""
    with _lock:
        if scope is None:
            _cache.clear()
            return
        if scope_key is None:
            for key in [k for k in _cache if k[0] == scope]:
                _cache.pop(key, None)
            return
        _cache.pop((scope, scope_key), None)


def put(settings: ScopeSettings) -> None:
    """Cache one row without a database round-trip (write path)."""
    with _lock:
        _cache[(settings.scope, settings.scope_key)] = (_now(), settings)


def get(scope: str, scope_key: str) -> ScopeSettings | None:
    """Cached row for ``(scope, scope_key)``, or ``None`` when unknown.

    ``None`` is the normal cold-start answer and means "inherit the global
    default", not "failed".
    """
    with _lock:
        entry = _cache.get((scope, scope_key))
        if entry is None:
            return None
        stored_at, settings = entry
        if _now() - stored_at > CACHE_TTL_SECONDS:
            # Expired: stop trusting it, but do not raise. The caller falls back
            # to the global default until a refresh repopulates the cache.
            _cache.pop((scope, scope_key), None)
            return None
        return settings


def is_stale() -> bool:
    """Whether any cached row is older than the TTL (a refresh is worthwhile)."""
    with _lock:
        if not _cache:
            return True
        now = _now()
        return any(now - stored_at > CACHE_TTL_SECONDS for stored_at, _ in _cache.values())


def _row_to_settings(row: Any) -> ScopeSettings:
    raw_settings = getattr(row, "settings", None)
    return ScopeSettings(
        scope=str(getattr(row, "scope", "") or ""),
        scope_key=str(getattr(row, "scope_key", "") or ""),
        write_enabled=getattr(row, "write_enabled", None),
        search_enabled=getattr(row, "search_enabled", None),
        embedding_provider=getattr(row, "embedding_provider", None),
        embedding_model=getattr(row, "embedding_model", None),
        embedding_dimension=getattr(row, "embedding_dimension", None),
        settings=dict(raw_settings) if isinstance(raw_settings, dict) else {},
    )


async def refresh_from_db(*, owner_user_id: UUID | str | None = None) -> int:
    """Reload cached rows from the database. Returns how many were cached.

    Failures are logged and swallowed: a settings cache that cannot be refreshed
    must degrade to the global default, never break turn saving or a repo build.
    """
    try:
        from sqlalchemy import select

        from kait_os_main.db_models.database import AsyncSessionLocal
        from kait_os_main.db_models.rag_scope_setting import RagScopeSetting

        async with AsyncSessionLocal() as session:
            statement = select(RagScopeSetting)
            if owner_user_id:
                statement = statement.where(RagScopeSetting.owner_user_id == owner_user_id)
            rows = (await session.execute(statement)).scalars().all()
    except Exception as exc:  # noqa: BLE001 - cache refresh must not break callers
        logger.warning("[RagScopeSettings] refresh skipped: %s", exc)
        return 0

    now = _now()
    with _lock:
        _cache.clear()
        for row in rows:
            settings = _row_to_settings(row)
            if settings.scope and settings.scope_key:
                _cache[(settings.scope, settings.scope_key)] = (now, settings)
    return len(rows)


def effective_write_enabled(
    *, scope: str, scope_key: str | None, global_default: bool
) -> bool:
    """Whether ``scope`` writes vectors, honouring an explicit override.

    ``scope_key=None`` (no partition id available) resolves the global row, then
    the process default — never a guessed partition.
    """
    row = get(scope, scope_key) if scope_key else get(scope, PROCESS_SCOPE_KEY)
    if row is not None and row.write_enabled is not None:
        return bool(row.write_enabled)
    if scope_key:
        global_row = get(scope, PROCESS_SCOPE_KEY)
        if global_row is not None and global_row.write_enabled is not None:
            return bool(global_row.write_enabled)
    return bool(global_default)


def effective_search_enabled(
    *, scope: str, scope_key: str | None, global_default: bool
) -> bool:
    """Whether ``scope`` reads vectors, honouring an explicit override."""
    row = get(scope, scope_key) if scope_key else get(scope, PROCESS_SCOPE_KEY)
    if row is not None and row.search_enabled is not None:
        return bool(row.search_enabled)
    if scope_key:
        global_row = get(scope, PROCESS_SCOPE_KEY)
        if global_row is not None and global_row.search_enabled is not None:
            return bool(global_row.search_enabled)
    return bool(global_default)


def identity_override(scope: str, scope_key: str | None) -> ScopeSettings | None:
    """The stored identity override for a scope, or ``None`` to inherit.

    A partition row wins over the global row, so an AI instance can pin its own
    model without changing the corpus. Only a row that actually carries an
    identity field counts: a row that merely switches the scope off must not
    change which collection the scope addresses.
    """
    candidates = []
    if scope_key:
        candidates.append(get(scope, scope_key))
    candidates.append(get(scope, PROCESS_SCOPE_KEY))
    for row in candidates:
        if row is not None and row.has_identity_override():
            return row
    return None
