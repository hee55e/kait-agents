from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

try:  # orjson is a pinned dependency (requirements.txt); keep a stdlib fallback.
    import orjson as _orjson
except Exception:  # pragma: no cover - accelerator unavailable
    _orjson = None


def _loads_metadata(raw: bytes) -> Any:
    """Parse the metadata document; orjson.JSONDecodeError subclasses json's.

    orjson rejects the bare ``NaN``/``Infinity`` literals that stdlib json
    writes, so a document this store previously wrote must still parse. A
    genuine decode failure falls through to stdlib, which raises the same
    JSONDecodeError the caller already handles.
    """
    if _orjson is not None:
        try:
            return _orjson.loads(raw)
        except _orjson.JSONDecodeError:
            return json.loads(raw)
    return json.loads(raw)


def _has_non_finite_float(value: Any) -> bool:
    """Walk the document once for NaN/inf, which orjson would silently null."""
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
        elif isinstance(current, float) and not math.isfinite(current):
            return True
    return False


def _dumps_metadata(metadata: dict[str, Any]) -> bytes:
    """Serialize byte-identically to json.dumps(ensure_ascii=False, indent=2).

    orjson is ~20x faster on the multi-megabyte metadata document (75ms -> 4ms
    for 2.9MB measured). It silently writes ``null`` for NaN/inf and raises on
    non-str dict keys, where stdlib json wrote ``NaN``/``Infinity`` and coerced
    keys, so those inputs use the stdlib writer instead of changing behavior.
    """
    if _orjson is not None and not _has_non_finite_float(metadata):
        try:
            return _orjson.dumps(metadata, option=_orjson.OPT_INDENT_2)
        except TypeError:
            pass
    return json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8")


_WINDOWS_ABS_PATH_RE = re.compile(r"^[a-zA-Z]:/")
_METADATA_CACHE_TTL_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class _MetadataCacheEntry:
    expires_at_monotonic: float
    metadata: dict[str, Any]


def _normalize_storage_key_candidate(value: Any) -> str | None:
    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    # URL/file URL 등 부가 파라미터 제거
    raw = raw.split("#", 1)[0].split("?", 1)[0]
    if raw.startswith("file://"):
        raw = raw[len("file://") :]

    normalized = raw.replace("\\", "/")
    if not normalized:
        return None

    # URL/절대경로는 basename으로 정규화 (legacy metadata 호환)
    if "://" in normalized or normalized.startswith("/") or _WINDOWS_ABS_PATH_RE.match(normalized):
        basename = Path(normalized).name
        return basename or None

    return normalized


def ensure_storage_key(meta: Any) -> str | None:
    # legacy: metadata entry가 문자열 경로인 경우
    if not isinstance(meta, dict):
        return _normalize_storage_key_candidate(meta)

    key = _normalize_storage_key_candidate(meta.get("storage_key"))
    if not key:
        key = _normalize_storage_key_candidate(meta.get("local_path"))
    if key:
        meta["storage_key"] = key
    return key


def _metadata_cache_identity(storage: StorageInterface, metadata_key: str) -> str:
    storage_ref: Any = storage
    root = getattr(storage_ref, "_root", None)
    if root is None:
        wrapped_storage = getattr(storage_ref, "_storage", None)
        if wrapped_storage is not None:
            storage_ref = wrapped_storage
            root = getattr(wrapped_storage, "_root", None)

    root_str = ""
    if root is not None:
        try:
            root_str = str(Path(str(root)).expanduser().resolve())
        except Exception:
            root_str = str(root)

    if root_str:
        return f"{type(storage_ref).__module__}:{type(storage_ref).__qualname__}:{root_str}:{metadata_key}"
    return f"{type(storage_ref).__module__}:{type(storage_ref).__qualname__}:{id(storage_ref)}:{metadata_key}"


class StorageMetadataStore:
    """Storage metadata persistence with lock-based atomic updates."""

    _cache_lock = RLock()
    _cache: dict[str, _MetadataCacheEntry] = {}
    _cache_ttl_seconds = _METADATA_CACHE_TTL_SECONDS
    # The update lock must be process-wide per metadata file, not per instance.
    # Callers construct a fresh StorageService (and therefore a fresh store) for
    # every request, so an instance-level lock let two concurrent mutations each
    # read the same snapshot and write it back independently: the later write
    # silently reverted the earlier one. Concurrent deletes lost entries.
    _locks_guard = RLock()
    _locks: dict[str, asyncio.Lock] = {}

    def __init__(self, storage: StorageInterface, metadata_key: str) -> None:
        self._storage = storage
        self._metadata_key = metadata_key

    @classmethod
    def _lock_for(cls, cache_key: str) -> asyncio.Lock:
        with cls._locks_guard:
            lock = cls._locks.get(cache_key)
            if lock is None:
                lock = asyncio.Lock()
                cls._locks[cache_key] = lock
            return lock

    @property
    def _lock(self) -> asyncio.Lock:
        return self._lock_for(self._cache_key())

    def ensure_storage_key(self, meta: dict[str, Any]) -> str | None:
        return ensure_storage_key(meta)

    def _cache_key(self) -> str:
        return _metadata_cache_identity(self._storage, self._metadata_key)

    def cache_identity(self) -> str:
        return self._cache_key()

    @classmethod
    def clear_process_local_cache(cls) -> None:
        with cls._cache_lock:
            cls._cache.clear()

    @classmethod
    def _get_cached_metadata(cls, cache_key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with cls._cache_lock:
            cached = cls._cache.get(cache_key)
            if cached is None:
                return None
            if cached.expires_at_monotonic <= now:
                cls._cache.pop(cache_key, None)
                return None
            return clone_json_value(cached.metadata)

    @classmethod
    def _set_cached_metadata(cls, cache_key: str, metadata: dict[str, Any]) -> None:
        snapshot = clone_json_value(metadata)
        with cls._cache_lock:
            cls._cache[cache_key] = _MetadataCacheEntry(
                expires_at_monotonic=time.monotonic() + cls._cache_ttl_seconds,
                metadata=snapshot,
            )

    @classmethod
    def _store_cached_metadata(cls, cache_key: str, metadata: dict[str, Any]) -> None:
        """Cache a dict the caller owns and will not touch again.

        ``_load_unlocked`` returns a fresh document, so cloning it again just
        to cache it cost ~27ms on the 2.9MB metadata file for every upsert.
        Readers still receive clones from ``_get_cached_metadata``.
        """
        with cls._cache_lock:
            cls._cache[cache_key] = _MetadataCacheEntry(
                expires_at_monotonic=time.monotonic() + cls._cache_ttl_seconds,
                metadata=metadata,
            )

    @classmethod
    def _peek_cached_entry(cls, cache_key: str, entry_id: str) -> tuple[bool, Any]:
        """Return (cache_usable, entry) without cloning the whole document.

        The returned entry is a cache reference; the caller must clone it
        before handing it out.
        """
        now = time.monotonic()
        with cls._cache_lock:
            cached = cls._cache.get(cache_key)
            if cached is None:
                return False, None
            if cached.expires_at_monotonic <= now:
                cls._cache.pop(cache_key, None)
                return False, None
            return True, cached.metadata.get(entry_id)

    async def get_entry(self, entry_id: str) -> Any:
        """Read one metadata entry without cloning the whole document.

        Observation capture reads back a single ``storage_key`` right after
        registering an image; ``load()`` cloned all 2.9MB (~24ms) for that.
        """
        resolved_id = self._require_entry_id(entry_id)
        cache_key = self._cache_key()
        usable, entry = self._peek_cached_entry(cache_key, resolved_id)
        if usable:
            return clone_json_value(entry) if entry is not None else None
        async with self._lock:
            usable, entry = self._peek_cached_entry(cache_key, resolved_id)
            if usable:
                return clone_json_value(entry) if entry is not None else None
            metadata = await self._load_unlocked()
            self._store_cached_metadata(cache_key, metadata)
            entry = metadata.get(resolved_id)
            return clone_json_value(entry) if entry is not None else None

    @classmethod
    def _invalidate_cached_metadata(cls, cache_key: str) -> None:
        with cls._cache_lock:
            cls._cache.pop(cache_key, None)

    async def _load_unlocked(self) -> dict[str, Any]:
        try:
            if not await self._storage.exists(self._metadata_key):
                return {}
            raw = await self._storage.read_bytes(self._metadata_key)
            return _loads_metadata(raw) if raw else {}
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Failed to load metadata: %s", exc)
            return {}

    async def _save_unlocked(self, metadata: dict[str, Any]) -> None:
        payload = _dumps_metadata(metadata)
        await self._storage.write_bytes(self._metadata_key, payload)

    async def load(self) -> dict[str, Any]:
        cache_key = self._cache_key()
        cached = self._get_cached_metadata(cache_key)
        if cached is not None:
            return cached

        async with self._lock:
            cached = self._get_cached_metadata(cache_key)
            if cached is not None:
                return cached
            metadata = await self._load_unlocked()
            self._store_cached_metadata(cache_key, metadata)
            return clone_json_value(metadata)

    async def save(self, metadata: dict[str, Any]) -> None:
        cache_key = self._cache_key()
        async with self._lock:
            await self._save_unlocked(metadata)
            self._set_cached_metadata(cache_key, metadata)

    @staticmethod
    def _require_entry_id(entry_id: str) -> str:
        if not isinstance(entry_id, str) or not entry_id:
            raise ValueError("entry_id is required")
        return entry_id

    async def upsert_entry(
        self,
        *,
        entry: dict[str, Any],
        entry_id: str,
    ) -> None:
        resolved_id = self._require_entry_id(entry_id)
        cache_key = self._cache_key()
        async with self._lock:
            metadata = await self._load_unlocked()
            metadata[resolved_id] = clone_json_value(entry)
            await self._save_unlocked(metadata)
            self._store_cached_metadata(cache_key, metadata)

    async def delete_entry(
        self,
        *,
        entry_id: str,
    ) -> bool:
        resolved_id = self._require_entry_id(entry_id)
        cache_key = self._cache_key()
        async with self._lock:
            metadata = await self._load_unlocked()
            if resolved_id not in metadata:
                return False
            del metadata[resolved_id]
            await self._save_unlocked(metadata)
            self._store_cached_metadata(cache_key, metadata)
            return True

    async def prune_entries(
        self,
        *,
        entry_ids: set[str] | None = None,
    ) -> None:
        resolved_ids = set(entry_ids or set())
        if not resolved_ids:
            return

        cache_key = self._cache_key()
        async with self._lock:
            metadata = await self._load_unlocked()
            changed = False
            for current_id in resolved_ids:
                if current_id in metadata:
                    del metadata[current_id]
                    changed = True
            if changed:
                await self._save_unlocked(metadata)
                self._store_cached_metadata(cache_key, metadata)
