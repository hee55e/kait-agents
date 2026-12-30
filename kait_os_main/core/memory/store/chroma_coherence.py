"""Coordination for the pinned Chroma 1.5 local backend, never for ephemeral clients.

LocalExecutor backfills each collection once per System. A different process
can advance the SQLite metadata while our HNSW reader still has the old IDs.
Only read Chroma's database here; the separate empty SQLite file is a portable
reader/writer lock. Closing it releases the OS lock even on cancellation/crash.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, TypeVar

from kait_os_main.core.common.env_flags import env_float

if TYPE_CHECKING:
    from .chroma_store import ChromaStore

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

# Slow-run trace threshold (ms). Only runs at or above this emit one compact
# breakdown line, so warm ~0.5s queries do not add trace volume.
_SLOW_RUN_TRACE_MS = env_float("KAIT_CHROMA_VIEW_TRACE_SLOW_MS", 1000.0, minimum=0.0)


def _emit_view_trace(phase: str, **fields: Any) -> None:
    # Lazy import keeps this module light; observability must never raise.
    try:
        from kait_os_main.core.common.observability.execution_trace import emit_execution_trace

        emit_execution_trace(phase, **fields)
    except Exception:
        pass


class ChromaIndexUnavailableError(RuntimeError):
    """An ID lookup still failed after reloading the local index for a read."""


class PersistentView:
    """One process-local view per directory, just like Chroma's shared System."""

    def __init__(self, directory: Path):
        self._lock_file = directory / ".kait-chroma.lock"
        self._uri = (directory / "chroma.sqlite3").as_uri() + "?mode=ro"
        self._seen: dict[str, int] = {}
        self._generation = 0
        self._stopped: Any = None

    @contextmanager
    def _lease(self, exclusive: bool):
        # Never take an exclusive lock on chroma.sqlite3: the Rust client needs it.
        # A deferred BEGIN needs an actual page read to acquire a shared lock.
        with closing(sqlite3.connect(self._lock_file, timeout=30)) as lease:
            if exclusive:
                lease.execute("BEGIN EXCLUSIVE")
            else:
                lease.execute("BEGIN")
                lease.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            yield

    def _sequence(self, collection_id: str) -> int:
        # METADATA advances on upsert/delete, even when count is unchanged.
        # VECTOR trails by the HNSW sync threshold and must NOT be used here.
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            row = db.execute(
                "SELECT COALESCE(m.seq_id, 0) FROM segments s "
                "LEFT JOIN max_seq_id m ON m.segment_id=s.id "
                "WHERE s.collection=? AND s.scope='METADATA'",
                (collection_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"Chroma metadata segment missing for collection {collection_id}")
        return int(row[0])

    def token(self, collection_id: str) -> tuple[int, int]:
        return self._generation, self._seen[collection_id]

    def _start_pending(self) -> None:
        # A failed start must not leave the next request using a stopped binding.
        if self._stopped is not None:
            self._stopped.start()
            self._stopped = None

    def _refresh(self, store: ChromaStore, reason: str) -> None:
        # Chroma 1.5 RustBindingsAPI.stop/start replaces the native binding in
        # place. Existing Collection objects keep the same ServerAPI. Never call
        # reset() or clear_system_cache(): other directories must stay live.
        system = store._client._system
        system.stop()
        self._stopped = system
        self._generation += 1
        self._seen.clear()
        self._start_pending()
        logger.info("[ChromaStore] Refreshed local index: collection=%s reason=%s", store.collection_name, reason)

    def _prime(self, store: ChromaStore, key: str) -> None:
        # Chroma 1.5's first count/get/query per collection may WRITE (backfill
        # and purge), even after an upsert. Never race it with a Python SQLite
        # revision read. Unlike count(), get() releases the GIL during this
        # work; limit=0 runs the backfill without fetching any user records.
        self._seen[key] = -1
        store._collection.get(limit=0, include=[])
        self._seen[key] = self._sequence(key)

    def _timed_refresh(self, store: ChromaStore, reason: str, reasons: list[str]) -> float:
        started_at = time.perf_counter()
        self._refresh(store, reason)
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        reasons.append(reason)
        _emit_view_trace(
            "chroma_view.refresh",
            status="info",
            collection=store.collection_name,
            reason=reason,
            refresh_ms=round(elapsed_ms, 1),
            generation=self._generation,
        )
        return elapsed_ms

    def run(self, store: ChromaStore, operation: Callable[[], _T], *, write: bool) -> _T:
        # Only warm reads can overlap. Creation, first backfill, writes and
        # native restarts exclude every operation on this directory. Recheck
        # after upgrading: a peer may already have done the refresh.
        exclusive = write or store._collection is None
        retry_generation = None
        if store._collection is None:
            self._lock_file.parent.mkdir(parents=True, exist_ok=True)
        started_at = time.perf_counter()
        lease_wait_ms = 0.0
        sequence_ms = 0.0
        refresh_ms = 0.0
        prime_ms = 0.0
        operation_ms = 0.0
        refresh_reasons: list[str] = []
        primed = False
        try:
            while True:
                lease_started_at = time.perf_counter()
                with self._lease(exclusive):
                    lease_wait_ms += (time.perf_counter() - lease_started_at) * 1000.0
                    if exclusive:
                        self._start_pending()
                        store._ensure_initialized()
                    key = str(store._collection.id)
                    sequence_started_at = time.perf_counter()
                    current = self._sequence(key)
                    sequence_ms += (time.perf_counter() - sequence_started_at) * 1000.0
                    previous = self._seen.get(key)
                    if not exclusive and previous != current:
                        exclusive = True
                        continue
                    if retry_generation == self._generation:
                        refresh_ms += self._timed_refresh(store, "id_lookup_retry", refresh_reasons)
                    elif previous is not None and previous != current:
                        refresh_ms += self._timed_refresh(store, "external_write", refresh_reasons)
                    try:
                        if key not in self._seen:
                            prime_started_at = time.perf_counter()
                            self._prime(store, key)
                            prime_ms += (time.perf_counter() - prime_started_at) * 1000.0
                            primed = True
                        if not write:
                            operation_started_at = time.perf_counter()
                            result = operation()
                            operation_ms += (time.perf_counter() - operation_started_at) * 1000.0
                            return result
                        # Never replay a mutation. On partial failure force a reload
                        # next time rather than assuming the native view committed.
                        self._seen[key] = -1
                        operation_started_at = time.perf_counter()
                        result = operation()
                        operation_ms += (time.perf_counter() - operation_started_at) * 1000.0
                        sequence_started_at = time.perf_counter()
                        self._seen[key] = self._sequence(key)
                        sequence_ms += (time.perf_counter() - sequence_started_at) * 1000.0
                        return result
                    except Exception as exc:
                        if write or "error finding id" not in str(exc).lower():
                            raise
                        if retry_generation is not None:
                            raise ChromaIndexUnavailableError(
                                f"Chroma ID lookup failed after refresh: collection={store.collection_name}"
                            ) from exc
                        retry_generation = self._generation
                        exclusive = True
                        logger.warning("[ChromaStore] Retrying ID lookup once: collection=%s", store.collection_name)
        finally:
            total_ms = (time.perf_counter() - started_at) * 1000.0
            if total_ms >= _SLOW_RUN_TRACE_MS:
                _emit_view_trace(
                    "chroma_view.slow_run",
                    status="warning",
                    collection=store.collection_name,
                    write=write,
                    exclusive=exclusive,
                    total_ms=round(total_ms, 1),
                    lease_wait_ms=round(lease_wait_ms, 1),
                    sequence_ms=round(sequence_ms, 1),
                    refresh_ms=round(refresh_ms, 1),
                    refresh_reasons=refresh_reasons,
                    primed=primed,
                    prime_ms=round(prime_ms, 1),
                    operation_ms=round(operation_ms, 1),
                )


# Independent stores (including LRU evictions and session/repo wrappers) still
# reuse Chroma's native System. Its backfill history is not per Python wrapper.
_views: dict[Path, PersistentView] = {}
_views_lock = threading.Lock()


def persistent_view(directory: str) -> PersistentView:
    path = Path(directory)
    with _views_lock:
        if path not in _views:
            _views[path] = PersistentView(path)
        return _views[path]
