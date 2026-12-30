"""Rebuildable workspace path index for filesystem discovery consumers.

The operating-system filesystem and the active FileSystem implementation remain
the authority.  This module owns only a disposable SQLite path/metadata
read-model used to avoid repeating broad directory traversal.  Callers must
still resolve/admit the requested root through ``FileService`` and must fall
back to live traversal whenever a snapshot is missing, dirty, partial, or fails
live validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from kait_os_main.core.common.sensitive_file_source import private_recovery_path

from .file_service import FileService
from .path_normalization import is_root_like_path

try:  # Optional at import time; directory-signature validation remains available.
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer
except Exception:  # pragma: no cover - dependency/profile specific.
    FileSystemEvent = Any  # type: ignore[assignment,misc]
    FileSystemEventHandler = object  # type: ignore[assignment,misc]
    Observer = None  # type: ignore[assignment]


IndexStatus = Literal["ready", "building", "stale", "unavailable", "error"]
ExcludePredicate = Callable[[Path], bool]

_SCHEMA_VERSION = "workspace_path_index.v1"
_DEFAULT_MAX_SCOPES = 32
_DEFAULT_QUERY_BUDGET_MS = 1_500
_WATCHER_SETTLE_SECONDS = 0.05
_DEFAULT_STORAGE_DIRECTORY = Path(".kait-runtime/cache/discovery-workspace-index")


def _truthy_env(name: str, *, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() not in {"", "0", "false", "no", "off", "disabled"}


def _project_root() -> Path:
    configured = str(os.getenv("KAIT_ROOT") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[3]


def _default_db_path() -> Path:
    configured = str(os.getenv("KAIT_DISCOVERY_WORKSPACE_INDEX_PATH") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (
        _project_root()
        / _DEFAULT_STORAGE_DIRECTORY
        / f"index-{os.getpid()}.sqlite3"
    ).resolve()


def _normalize_physical_path(path: Path | str) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def _path_sort_key(path: Path | str) -> tuple[str, str]:
    normalized = str(path).replace("\\", "/")
    return normalized.casefold(), normalized


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _hash_payload(payload: object) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def build_workspace_index_policy_fingerprint(
    *,
    exclude_patterns: Iterable[object],
    root_quarantine_patterns: Iterable[object] = (),
    policy_root: Path | str | None = None,
) -> str:
    """Build a deterministic fingerprint for path-inventory semantics."""

    return _hash_payload(
        {
            "schema": _SCHEMA_VERSION,
            "exclude_patterns": sorted(
                {
                    str(item or "").replace("\\", "/").strip()
                    for item in exclude_patterns
                    if str(item or "").strip()
                }
            ),
            "root_quarantine_patterns": sorted(
                str(item or "").replace("\\", "/") for item in root_quarantine_patterns
            ),
            "policy_root": _normalize_physical_path(policy_root) if policy_root is not None else None,
            "symlink_policy": "skip_and_fallback",
            "private_recovery": 1,
        }
    )


@dataclass(frozen=True)
class WorkspaceIndexEntry:
    path: str
    physical_key: str
    relative_path: str
    parent_path: str | None
    name: str
    depth: int
    is_dir: bool
    is_file: bool
    is_hidden: bool
    size: int
    mtime_ns: int
    extension: str

    @property
    def entry_type(self) -> str:
        return "directory" if self.is_dir else "file"


@dataclass(frozen=True)
class WorkspaceIndexSnapshot:
    schema_version: str
    scope_key: str
    requested_root: str
    indexed_root: str
    policy_fingerprint: str
    generation: int
    status: IndexStatus
    complete: bool
    dirty: bool
    fresh: bool
    watcher_active: bool
    built_at_ns: int | None
    observed_at_ns: int | None
    entry_count: int
    directory_count: int
    file_count: int
    omission_reasons: tuple[str, ...] = ()
    error: str | None = None

    @property
    def absence_proven(self) -> bool:
        return bool(self.fresh and self.complete and not self.dirty)


@dataclass(frozen=True)
class WorkspaceIndexQueryResult:
    snapshot: WorkspaceIndexSnapshot
    entries: tuple[WorkspaceIndexEntry, ...] = ()
    total_matches: int = 0
    truncated: bool = False
    elapsed_ms: int = 0
    source: str = "workspace_index"
    fallback_reason: str | None = None

    @property
    def usable(self) -> bool:
        return bool(self.snapshot.fresh and self.snapshot.complete and not self.snapshot.dirty)

    @property
    def absence_proven(self) -> bool:
        return bool(self.usable and self.total_matches == 0 and not self.truncated)


@dataclass
class _ScopeRuntime:
    scope_key: str
    root: Path
    policy_fingerprint: str
    exclude_predicate: ExcludePredicate
    watcher_generation: int = 0
    watcher_active: bool = False
    cached_entries: tuple[WorkspaceIndexEntry, ...] | None = None
    cached_snapshot_generation: int = -1
    cached_watcher_generation: int = -1


@dataclass
class _RootWatcher:
    root: Path
    observer: Any
    handler: Any
    scope_keys: set[str]


class _WorkspaceIndexEventHandler(FileSystemEventHandler):
    def __init__(self, service: "WorkspaceIndexService", root_key: str) -> None:
        super().__init__()
        self._service = service
        self._root_key = root_key

    def on_any_event(self, event: FileSystemEvent) -> None:  # pragma: no cover - timing/OS specific.
        event_type = str(getattr(event, "event_type", "") or "").strip().lower()
        is_directory = bool(getattr(event, "is_directory", False))
        if event_type in {"opened", "closed", "closed_no_write", "modified"}:
            return
        # The index owns path membership, not file contents. Create/delete/move
        # events invalidate membership immediately. File and directory modified
        # notifications do not change candidate paths; returned metadata is
        # live-validated and content consumers read the filesystem directly.
        _ = is_directory
        self._service._on_filesystem_event(
            self._root_key,
            str(getattr(event, "src_path", "") or ""),
            str(getattr(event, "dest_path", "") or ""),
        )


class WorkspaceIndexService:
    """Single owner for rebuildable workspace path inventory.

    Snapshots are persisted for diagnostics and warm in-process reuse, but a
    scope from a previous process is never considered fresh until this process
    has rebuilt it and established watcher/signature continuity.
    """

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        enabled: bool | None = None,
        max_scopes: int = _DEFAULT_MAX_SCOPES,
        project_root: Path | str | None = None,
    ) -> None:
        # One configured project, never inferred from a query or allowed drive.
        self.project_root = Path(project_root or os.getenv('KAIT_DISCOVERY_PROJECT_ROOT') or Path(__file__).resolve().parents[2]).expanduser().resolve()
        self.project_storage = self.project_root / '.kait-runtime' / 'cache' / 'discovery-project-index'
        self._project_task: asyncio.Task | None = None
        self.db_path = Path(db_path or _default_db_path()).expanduser().resolve()
        # Production stays live-filesystem-first until an explicit, process-owned
        # prebuild lifecycle is installed. The former default-on singleton let
        # every backend/worker auto-build one shared SQLite file and produced
        # multi-gigabyte I/O amplification across broad roots.
        self.enabled = (
            _truthy_env(
                "KAIT_DISCOVERY_WORKSPACE_INDEX",
                default=db_path is not None,
            )
            if enabled is None
            else bool(enabled)
        )
        self.max_scopes = max(1, int(max_scopes))
        self._state_lock = threading.RLock()
        self._scope_locks: dict[str, threading.Lock] = {}
        self._scopes: dict[str, _ScopeRuntime] = {}
        self._watchers: dict[str, _RootWatcher] = {}
        self._build_threads: dict[str, threading.Thread] = {}
        self._built_scope_keys: set[str] = set()
        self._closed = False
        if self.enabled:
            self._initialize_storage()

    async def project_index(self, **kwargs: Any) -> dict[str, Any]:
        """Explicit build/refresh/status lifecycle; independent of path-index opt-in."""
        from .workspace_index_project import request_project_index
        return await request_project_index(self, **kwargs)

    async def project_relations(self, **kwargs: Any) -> dict[str, Any]:
        """Read-only bounded Python relation query; never schedules a build."""
        from .workspace_index_project import query_relations
        return await query_relations(self, **kwargs)

    @property
    def storage_root(self) -> Path:
        return self.db_path.parent

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Commit/rollback and close every short-lived SQLite connection."""
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize_storage(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS scopes (
                    scope_key TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    root_physical_key TEXT NOT NULL,
                    policy_fingerprint TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    complete INTEGER NOT NULL DEFAULT 0,
                    dirty INTEGER NOT NULL DEFAULT 1,
                    watcher_active INTEGER NOT NULL DEFAULT 0,
                    built_at_ns INTEGER,
                    observed_at_ns INTEGER,
                    entry_count INTEGER NOT NULL DEFAULT 0,
                    directory_count INTEGER NOT NULL DEFAULT 0,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    omission_reasons_json TEXT NOT NULL DEFAULT '[]',
                    last_error TEXT,
                    last_used_ns INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS ix_workspace_index_scopes_root_policy
                    ON scopes(root_physical_key, policy_fingerprint);
                CREATE INDEX IF NOT EXISTS ix_workspace_index_scopes_last_used
                    ON scopes(last_used_ns);

                CREATE TABLE IF NOT EXISTS physical_entries (
                    physical_key TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_dir INTEGER NOT NULL,
                    is_file INTEGER NOT NULL,
                    is_hidden INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    extension TEXT NOT NULL,
                    last_seen_ns INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scope_entries (
                    scope_key TEXT NOT NULL,
                    physical_key TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    parent_path TEXT,
                    depth INTEGER NOT NULL,
                    PRIMARY KEY(scope_key, physical_key),
                    FOREIGN KEY(scope_key) REFERENCES scopes(scope_key) ON DELETE CASCADE,
                    FOREIGN KEY(physical_key) REFERENCES physical_entries(physical_key) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS ix_workspace_index_scope_entries_relative
                    ON scope_entries(scope_key, relative_path);
                CREATE INDEX IF NOT EXISTS ix_workspace_index_scope_entries_parent
                    ON scope_entries(scope_key, parent_path);
                CREATE INDEX IF NOT EXISTS ix_workspace_index_scope_entries_depth
                    ON scope_entries(scope_key, depth);
                """
            )

    def _scope_key(self, root: Path, policy_fingerprint: str) -> str:
        return _hash_payload(
            {
                "schema": _SCHEMA_VERSION,
                "root": _normalize_physical_path(root),
                "policy": policy_fingerprint,
            }
        )

    def _runtime_for(
        self,
        *,
        root: Path,
        policy_fingerprint: str,
        exclude_predicate: ExcludePredicate,
    ) -> _ScopeRuntime:
        scope_key = self._scope_key(root, policy_fingerprint)
        with self._state_lock:
            runtime = self._scopes.get(scope_key)
            if runtime is None:
                runtime = _ScopeRuntime(
                    scope_key=scope_key,
                    root=root,
                    policy_fingerprint=policy_fingerprint,
                    exclude_predicate=exclude_predicate,
                )
                self._scopes[scope_key] = runtime
            else:
                runtime.exclude_predicate = exclude_predicate
            self._scope_locks.setdefault(scope_key, threading.Lock())
            self._ensure_watcher(runtime)
            return runtime

    def _ensure_watcher(self, runtime: _ScopeRuntime) -> None:
        if Observer is None or self._closed:
            runtime.watcher_active = False
            return
        root_key = _normalize_physical_path(runtime.root)
        existing = self._watchers.get(root_key)
        if existing is not None:
            existing.scope_keys.add(runtime.scope_key)
            runtime.watcher_active = True
            return
        try:
            handler = _WorkspaceIndexEventHandler(self, root_key)
            observer = Observer(timeout=0.25)
            observer.schedule(handler, str(runtime.root), recursive=True)
            observer.daemon = True
            observer.start()
            self._watchers[root_key] = _RootWatcher(
                root=runtime.root,
                observer=observer,
                handler=handler,
                scope_keys={runtime.scope_key},
            )
            runtime.watcher_active = True
        except Exception:
            runtime.watcher_active = False

    def _event_is_internal(self, *paths: str) -> bool:
        storage = self.storage_root
        for raw in paths:
            if not raw:
                continue
            try:
                if _is_relative_to(Path(raw).expanduser().resolve(), storage):
                    return True
            except Exception:
                continue
        return False

    def _on_filesystem_event(self, root_key: str, src_path: str, dest_path: str) -> None:
        if self._closed or self._event_is_internal(src_path, dest_path):
            return
        with self._state_lock:
            watcher = self._watchers.get(root_key)
            scope_keys = tuple(watcher.scope_keys) if watcher is not None else ()
            for scope_key in scope_keys:
                runtime = self._scopes.get(scope_key)
                if runtime is None:
                    continue
                affected = False
                for raw in (src_path, dest_path):
                    if not raw:
                        continue
                    candidate = Path(raw)
                    if private_recovery_path(candidate) or runtime.exclude_predicate(candidate):
                        continue
                    affected = True
                    break
                if not affected:
                    continue
                runtime.watcher_generation += 1
                runtime.cached_entries = None
                runtime.cached_snapshot_generation = -1
                runtime.cached_watcher_generation = -1
                self._mark_scope_dirty_sync(scope_key, reason="filesystem_event")

    def _mark_scope_dirty_sync(self, scope_key: str, *, reason: str) -> None:
        if not self.enabled or not self.db_path.exists():
            return
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    UPDATE scopes
                       SET dirty = 1,
                           status = 'stale',
                           complete = 0,
                           last_error = ?
                     WHERE scope_key = ?
                    """,
                    (reason, scope_key),
                )
        except Exception:
            return

    async def admit_root(self, file_service: FileService, root: Path | str) -> Path:
        resolved = await file_service.resolve_path_checked(
            str(root),
            default_to_allowed=True,
            require_exists=True,
            require_dir=True,
            operation="read",
        )
        await file_service.admit_path(str(resolved), default_to_allowed=False, operation="read")
        return resolved

    async def request_build(
        self,
        *,
        file_service: FileService,
        root: Path | str,
        policy_fingerprint: str,
        exclude_predicate: ExcludePredicate,
        wait: bool = False,
        time_budget_ms: int | None = None,
    ) -> WorkspaceIndexSnapshot:
        if not self.enabled or self._closed:
            return self._unavailable_snapshot(root, policy_fingerprint, reason="index_disabled")
        resolved = await self.admit_root(file_service, root)
        if is_root_like_path(str(resolved)):
            return self._unavailable_snapshot(resolved, policy_fingerprint, reason="broad_root_not_indexed")
        runtime = self._runtime_for(
            root=resolved,
            policy_fingerprint=policy_fingerprint,
            exclude_predicate=exclude_predicate,
        )
        current = self._load_snapshot(runtime, requested_root=resolved)
        if current.fresh:
            return current

        if wait:
            # A foreground rebuild is an explicit freshness barrier. Wait for
            # any in-flight background build, then retry boundedly when a
            # delayed watcher event races the first commit. Continuous
            # mutation remains stale and therefore falls back to live I/O.
            snapshot = current
            for attempt in range(3):
                await asyncio.to_thread(
                    self._build_scope_sync,
                    runtime,
                    time_budget_ms,
                    True,
                )
                if runtime.watcher_active:
                    await asyncio.sleep(_WATCHER_SETTLE_SECONDS)
                snapshot = self._load_snapshot(runtime, requested_root=resolved)
                if snapshot.fresh:
                    return snapshot
                if attempt < 2:
                    await asyncio.sleep(0.025)
            return snapshot
        self._start_build_thread(runtime, time_budget_ms=time_budget_ms)
        return self._load_snapshot(runtime, requested_root=resolved)

    def _start_build_thread(self, runtime: _ScopeRuntime, *, time_budget_ms: int | None) -> None:
        with self._state_lock:
            existing = self._build_threads.get(runtime.scope_key)
            if existing is not None and existing.is_alive():
                return
            thread = threading.Thread(
                target=self._background_build,
                args=(runtime, time_budget_ms),
                name=f"kait-workspace-index-{runtime.scope_key[:10]}",
                daemon=True,
            )
            self._build_threads[runtime.scope_key] = thread
            thread.start()

    def _background_build(self, runtime: _ScopeRuntime, time_budget_ms: int | None) -> None:
        try:
            self._build_scope_sync(runtime, time_budget_ms)
        finally:
            with self._state_lock:
                current = self._build_threads.get(runtime.scope_key)
                if current is threading.current_thread():
                    self._build_threads.pop(runtime.scope_key, None)

    def _build_scope_sync(
        self,
        runtime: _ScopeRuntime,
        time_budget_ms: int | None,
        wait_for_lock: bool = False,
    ) -> None:
        lock = self._scope_locks[runtime.scope_key]
        if not lock.acquire(blocking=wait_for_lock):
            return
        started_ns = time.time_ns()
        deadline = (
            time.perf_counter() + (max(1, int(time_budget_ms)) / 1000.0)
            if time_budget_ms and int(time_budget_ms) > 0
            else None
        )
        start_generation = runtime.watcher_generation
        with self._state_lock:
            runtime.cached_entries = None
            runtime.cached_snapshot_generation = -1
            runtime.cached_watcher_generation = -1
        physical_rows: list[tuple[Any, ...]] = []
        scope_rows: list[tuple[Any, ...]] = []
        omissions: set[str] = set()
        directory_count = 0
        file_count = 0
        complete = True
        error: str | None = None
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO scopes(
                        scope_key, root_path, root_physical_key, policy_fingerprint,
                        generation, status, complete, dirty, watcher_active,
                        built_at_ns, observed_at_ns, entry_count, directory_count,
                        file_count, omission_reasons_json, last_error, last_used_ns
                    ) VALUES (?, ?, ?, ?, 0, 'building', 0, 1, ?, NULL, NULL, 0, 0, 0, '[]', NULL, ?)
                    ON CONFLICT(scope_key) DO UPDATE SET
                        status='building', complete=0, dirty=1,
                        watcher_active=excluded.watcher_active,
                        last_error=NULL, last_used_ns=excluded.last_used_ns
                    """,
                    (
                        runtime.scope_key,
                        str(runtime.root),
                        _normalize_physical_path(runtime.root),
                        runtime.policy_fingerprint,
                        int(runtime.watcher_active),
                        started_ns,
                    ),
                )

            queue: deque[tuple[Path, int]] = deque([(runtime.root, 0)])
            while queue:
                if deadline is not None and time.perf_counter() >= deadline:
                    complete = False
                    omissions.add("time_budget_exceeded")
                    break
                current, depth = queue.popleft()
                try:
                    stat = current.stat(follow_symlinks=False)
                except (OSError, PermissionError) as exc:
                    complete = False
                    omissions.add("stat_error")
                    error = str(exc)
                    continue

                is_symlink = current.is_symlink()
                if is_symlink:
                    complete = False
                    omissions.add("symlink_skipped")
                    continue
                is_dir = current.is_dir()
                is_file = current.is_file()
                if not is_dir and not is_file:
                    continue

                physical_key = _normalize_physical_path(current)
                relative = "" if current == runtime.root else current.relative_to(runtime.root).as_posix()
                parent_relative = None if current == runtime.root else current.parent.relative_to(runtime.root).as_posix()
                size = 0 if is_dir else int(stat.st_size)
                mtime_ns = int(stat.st_mtime_ns)
                hidden = any(part.startswith(".") for part in current.relative_to(runtime.root).parts) if current != runtime.root else False
                now_ns = time.time_ns()
                physical_rows.append(
                    (
                        physical_key,
                        str(current),
                        current.name or str(current),
                        int(is_dir),
                        int(is_file),
                        int(hidden),
                        size,
                        mtime_ns,
                        current.suffix.lower() if is_file else "",
                        now_ns,
                    )
                )
                scope_rows.append(
                    (
                        runtime.scope_key,
                        physical_key,
                        relative,
                        parent_relative,
                        depth,
                    )
                )
                if is_dir:
                    directory_count += 1
                    try:
                        children = sorted(
                            (Path(entry.path) for entry in os.scandir(current)),
                            key=_path_sort_key,
                        )
                    except (OSError, PermissionError):
                        complete = False
                        omissions.add("directory_read_error")
                        continue
                    for child in children:
                        if private_recovery_path(child.name) or self._event_is_internal(str(child)):
                            continue
                        try:
                            if runtime.exclude_predicate(child):
                                continue
                        except Exception:
                            complete = False
                            omissions.add("exclude_policy_error")
                            continue
                        queue.append((child, depth + 1))
                else:
                    file_count += 1

            if runtime.watcher_generation != start_generation:
                complete = False
                omissions.add("changed_during_build")

            if complete and not self._validate_built_directory_rows(physical_rows):
                complete = False
                omissions.add("changed_during_build")

            finished_ns = time.time_ns()
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM scope_entries WHERE scope_key = ?", (runtime.scope_key,))
                connection.executemany(
                    """
                    INSERT INTO physical_entries(
                        physical_key, path, name, is_dir, is_file, is_hidden,
                        size, mtime_ns, extension, last_seen_ns
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(physical_key) DO UPDATE SET
                        path=excluded.path,
                        name=excluded.name,
                        is_dir=excluded.is_dir,
                        is_file=excluded.is_file,
                        is_hidden=excluded.is_hidden,
                        size=excluded.size,
                        mtime_ns=excluded.mtime_ns,
                        extension=excluded.extension,
                        last_seen_ns=excluded.last_seen_ns
                    """,
                    physical_rows,
                )
                connection.executemany(
                    """
                    INSERT INTO scope_entries(scope_key, physical_key, relative_path, parent_path, depth)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    scope_rows,
                )
                previous = connection.execute(
                    "SELECT generation FROM scopes WHERE scope_key = ?",
                    (runtime.scope_key,),
                ).fetchone()
                generation = int(previous["generation"] if previous is not None else 0) + 1
                connection.execute(
                    """
                    UPDATE scopes
                       SET generation = ?,
                           status = ?,
                           complete = ?,
                           dirty = ?,
                           watcher_active = ?,
                           built_at_ns = ?,
                           observed_at_ns = ?,
                           entry_count = ?,
                           directory_count = ?,
                           file_count = ?,
                           omission_reasons_json = ?,
                           last_error = ?,
                           last_used_ns = ?
                     WHERE scope_key = ?
                    """,
                    (
                        generation,
                        "ready" if complete else "stale",
                        int(complete),
                        0 if complete else 1,
                        int(runtime.watcher_active),
                        finished_ns,
                        finished_ns,
                        len(scope_rows),
                        directory_count,
                        file_count,
                        json.dumps(sorted(omissions)),
                        error,
                        finished_ns,
                        runtime.scope_key,
                    ),
                )
                connection.execute(
                    """
                    DELETE FROM physical_entries
                     WHERE physical_key NOT IN (SELECT DISTINCT physical_key FROM scope_entries)
                    """
                )
                connection.commit()
            if complete:
                cached_entries = tuple(self._load_entries_sync(runtime, runtime.root))
                with self._state_lock:
                    self._built_scope_keys.add(runtime.scope_key)
                    if runtime.watcher_generation == start_generation:
                        runtime.cached_entries = cached_entries
                        runtime.cached_snapshot_generation = generation
                        runtime.cached_watcher_generation = start_generation
            if runtime.watcher_generation != start_generation:
                self._mark_scope_dirty_sync(runtime.scope_key, reason="filesystem_event_during_commit")
            self._prune_scopes_sync()
        except Exception as exc:
            error = str(exc)
            try:
                with self._connection() as connection:
                    connection.execute(
                        """
                        UPDATE scopes
                           SET status='error', complete=0, dirty=1,
                               last_error=?, last_used_ns=?
                         WHERE scope_key=?
                        """,
                        (error, time.time_ns(), runtime.scope_key),
                    )
            except (sqlite3.Error, OSError):
                pass
        finally:
            lock.release()

    def _validate_built_directory_rows(self, physical_rows: list[tuple[Any, ...]]) -> bool:
        """Counterfactual coherence check when watcher delivery is delayed or unavailable."""
        for row in physical_rows:
            path = str(row[1])
            is_dir = bool(row[3])
            if not is_dir:
                continue
            try:
                stat = os.stat(path, follow_symlinks=False)
            except (OSError, PermissionError):
                return False
            if int(stat.st_mtime_ns) != int(row[7]):
                return False
        return True

    def _prune_scopes_sync(self) -> None:
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    "SELECT scope_key FROM scopes ORDER BY last_used_ns DESC"
                ).fetchall()
                stale_keys = [str(row["scope_key"]) for row in rows[self.max_scopes :]]
                if stale_keys:
                    connection.executemany("DELETE FROM scopes WHERE scope_key=?", [(key,) for key in stale_keys])
                    connection.execute(
                        "DELETE FROM physical_entries WHERE physical_key NOT IN (SELECT DISTINCT physical_key FROM scope_entries)"
                    )
        except Exception:
            return
        if not stale_keys:
            return

        watchers_to_stop: list[_RootWatcher] = []
        with self._state_lock:
            for scope_key in stale_keys:
                runtime = self._scopes.pop(scope_key, None)
                self._scope_locks.pop(scope_key, None)
                self._built_scope_keys.discard(scope_key)
                build_thread = self._build_threads.get(scope_key)
                if build_thread is not None and not build_thread.is_alive():
                    self._build_threads.pop(scope_key, None)
                if runtime is None:
                    continue
                root_key = _normalize_physical_path(runtime.root)
                watcher = self._watchers.get(root_key)
                if watcher is None:
                    continue
                watcher.scope_keys.discard(scope_key)
                if watcher.scope_keys:
                    continue
                self._watchers.pop(root_key, None)
                watchers_to_stop.append(watcher)

        for watcher in watchers_to_stop:
            try:
                watcher.observer.stop()
                watcher.observer.join(timeout=2.0)
            except (OSError, RuntimeError):
                pass

    def _unavailable_snapshot(
        self,
        root: Path | str,
        policy_fingerprint: str,
        *,
        reason: str,
    ) -> WorkspaceIndexSnapshot:
        root_text = str(root)
        return WorkspaceIndexSnapshot(
            schema_version=_SCHEMA_VERSION,
            scope_key="",
            requested_root=root_text,
            indexed_root=root_text,
            policy_fingerprint=policy_fingerprint,
            generation=0,
            status="unavailable",
            complete=False,
            dirty=True,
            fresh=False,
            watcher_active=False,
            built_at_ns=None,
            observed_at_ns=None,
            entry_count=0,
            directory_count=0,
            file_count=0,
            omission_reasons=(reason,),
            error=None,
        )

    def _find_persisted_covering_runtime(
        self,
        requested_root: Path,
        policy_fingerprint: str,
    ) -> _ScopeRuntime | None:
        requested = requested_root.resolve()
        candidates: list[_ScopeRuntime] = []
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    "SELECT scope_key, root_path FROM scopes WHERE policy_fingerprint=?",
                    (policy_fingerprint,),
                ).fetchall()
        except Exception:
            return None
        for row in rows:
            try:
                root = Path(str(row["root_path"])).expanduser().resolve()
            except Exception:
                continue
            if requested != root and not _is_relative_to(requested, root):
                continue
            candidates.append(
                _ScopeRuntime(
                    scope_key=str(row["scope_key"]),
                    root=root,
                    policy_fingerprint=policy_fingerprint,
                    exclude_predicate=lambda _path: False,
                    watcher_active=False,
                )
            )
        if not candidates:
            return None
        return max(candidates, key=lambda item: len(item.root.parts))

    def _find_covering_runtime(self, requested_root: Path, policy_fingerprint: str) -> _ScopeRuntime | None:
        requested = requested_root.resolve()
        candidates: list[_ScopeRuntime] = []
        with self._state_lock:
            for runtime in self._scopes.values():
                if runtime.policy_fingerprint != policy_fingerprint:
                    continue
                if requested == runtime.root or _is_relative_to(requested, runtime.root):
                    candidates.append(runtime)
        if not candidates:
            return None
        return max(candidates, key=lambda item: len(item.root.parts))

    def _load_snapshot(self, runtime: _ScopeRuntime, *, requested_root: Path) -> WorkspaceIndexSnapshot:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT * FROM scopes WHERE scope_key = ?",
                    (runtime.scope_key,),
                ).fetchone()
                if row is None:
                    return self._unavailable_snapshot(
                        requested_root,
                        runtime.policy_fingerprint,
                        reason="index_missing",
                    )
                connection.execute(
                    "UPDATE scopes SET last_used_ns=? WHERE scope_key=?",
                    (time.time_ns(), runtime.scope_key),
                )
        except Exception as exc:
            return WorkspaceIndexSnapshot(
                **{
                    **self._unavailable_snapshot(requested_root, runtime.policy_fingerprint, reason="index_read_error").__dict__,
                    "status": "error",
                    "error": str(exc),
                }
            )
        omissions_raw = row["omission_reasons_json"]
        try:
            omissions = tuple(str(item) for item in json.loads(omissions_raw or "[]"))
        except Exception:
            omissions = ("invalid_omission_metadata",)
        status = str(row["status"] or "unavailable")
        if status not in {"ready", "building", "stale", "unavailable", "error"}:
            status = "error"
        complete = bool(row["complete"])
        dirty = bool(row["dirty"])
        # Persistent rows from a prior process are rebuild inputs only. A fresh
        # claim requires a complete build performed by this service instance.
        process_built = runtime.scope_key in self._built_scope_keys
        fresh = bool(process_built and status == "ready" and complete and not dirty)
        return WorkspaceIndexSnapshot(
            schema_version=_SCHEMA_VERSION,
            scope_key=runtime.scope_key,
            requested_root=str(requested_root),
            indexed_root=str(runtime.root),
            policy_fingerprint=runtime.policy_fingerprint,
            generation=int(row["generation"] or 0),
            status=status,  # type: ignore[arg-type]
            complete=complete,
            dirty=dirty,
            fresh=fresh,
            watcher_active=bool(runtime.watcher_active and row["watcher_active"]),
            built_at_ns=int(row["built_at_ns"]) if row["built_at_ns"] is not None else None,
            observed_at_ns=int(row["observed_at_ns"]) if row["observed_at_ns"] is not None else None,
            entry_count=int(row["entry_count"] or 0),
            directory_count=int(row["directory_count"] or 0),
            file_count=int(row["file_count"] or 0),
            omission_reasons=omissions,
            error=str(row["last_error"]) if row["last_error"] else None,
        )

    @staticmethod
    def _project_cached_entries(
        cached_entries: tuple[WorkspaceIndexEntry, ...],
        *,
        indexed_root: Path,
        requested_root: Path,
    ) -> list[WorkspaceIndexEntry]:
        requested_relative = "" if requested_root == indexed_root else requested_root.relative_to(indexed_root).as_posix()
        if requested_root == indexed_root:
            return list(cached_entries)
        prefix = f"{requested_relative}/" if requested_relative else ""
        base_depth = len(requested_root.relative_to(indexed_root).parts) if requested_root != indexed_root else 0
        projected: list[WorkspaceIndexEntry] = []
        for entry in cached_entries:
            stored_relative = entry.relative_path
            if requested_relative:
                if stored_relative == requested_relative:
                    relative = ""
                elif stored_relative.startswith(prefix):
                    relative = stored_relative[len(prefix) :]
                else:
                    continue
            else:
                relative = stored_relative
            parent_relative = None
            if relative:
                parent_relative = Path(relative).parent.as_posix()
                if parent_relative == ".":
                    parent_relative = ""
            projected.append(
                WorkspaceIndexEntry(
                    path=entry.path,
                    physical_key=entry.physical_key,
                    relative_path=relative,
                    parent_path=parent_relative,
                    name=entry.name,
                    depth=max(0, entry.depth - base_depth),
                    is_dir=entry.is_dir,
                    is_file=entry.is_file,
                    is_hidden=entry.is_hidden,
                    size=entry.size,
                    mtime_ns=entry.mtime_ns,
                    extension=entry.extension,
                )
            )
        return projected

    def _cached_or_load_entries_sync(
        self,
        runtime: _ScopeRuntime,
        requested_root: Path,
        *,
        snapshot_generation: int,
    ) -> list[WorkspaceIndexEntry]:
        with self._state_lock:
            cached_entries = runtime.cached_entries
            cache_valid = bool(
                cached_entries is not None
                and runtime.cached_snapshot_generation == snapshot_generation
                and runtime.cached_watcher_generation == runtime.watcher_generation
            )
        if cache_valid and cached_entries is not None:
            return self._project_cached_entries(
                cached_entries,
                indexed_root=runtime.root,
                requested_root=requested_root,
            )

        watcher_generation = runtime.watcher_generation
        root_entries = tuple(self._load_entries_sync(runtime, runtime.root))
        with self._state_lock:
            if (
                runtime.scope_key in self._built_scope_keys
                and runtime.watcher_generation == watcher_generation
            ):
                runtime.cached_entries = root_entries
                runtime.cached_snapshot_generation = snapshot_generation
                runtime.cached_watcher_generation = watcher_generation
        return self._project_cached_entries(
            root_entries,
            indexed_root=runtime.root,
            requested_root=requested_root,
        )

    def _load_entries_sync(self, runtime: _ScopeRuntime, requested_root: Path) -> list[WorkspaceIndexEntry]:
        requested_relative = "" if requested_root == runtime.root else requested_root.relative_to(runtime.root).as_posix()
        prefix = f"{requested_relative}/" if requested_relative else ""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT p.*, e.relative_path, e.parent_path, e.depth
                  FROM scope_entries AS e
                  JOIN physical_entries AS p ON p.physical_key = e.physical_key
                 WHERE e.scope_key = ?
                   AND (e.relative_path = ? OR e.relative_path LIKE ?)
                 ORDER BY lower(e.relative_path), e.relative_path
                """,
                (runtime.scope_key, requested_relative, f"{prefix}%"),
            ).fetchall()
        base_depth = len(requested_root.relative_to(runtime.root).parts) if requested_root != runtime.root else 0
        entries: list[WorkspaceIndexEntry] = []
        for row in rows:
            stored_relative = str(row["relative_path"] or "")
            if requested_relative:
                if stored_relative == requested_relative:
                    relative = ""
                elif stored_relative.startswith(prefix):
                    relative = stored_relative[len(prefix) :]
                else:
                    continue
            else:
                relative = stored_relative
            parent_relative = None
            if relative:
                parent_relative = Path(relative).parent.as_posix()
                if parent_relative == ".":
                    parent_relative = ""
            entries.append(
                WorkspaceIndexEntry(
                    path=str(row["path"]),
                    physical_key=str(row["physical_key"]),
                    relative_path=relative,
                    parent_path=parent_relative,
                    name=str(row["name"]),
                    depth=max(0, int(row["depth"] or 0) - base_depth),
                    is_dir=bool(row["is_dir"]),
                    is_file=bool(row["is_file"]),
                    is_hidden=bool(row["is_hidden"]),
                    size=int(row["size"] or 0),
                    mtime_ns=int(row["mtime_ns"] or 0),
                    extension=str(row["extension"] or ""),
                )
            )
        return entries

    def _validate_entries_sync(
        self,
        runtime: _ScopeRuntime,
        entries: list[WorkspaceIndexEntry],
        *,
        validate_file_metadata: bool,
        validate_directories: bool | None = None,
    ) -> bool:
        for entry in entries:
            if entry.relative_path == "":
                should_validate = True
            elif entry.is_dir:
                # A fresh watcher observation barrier owns normal warm-query
                # membership invalidation. Event reconciliation must override
                # this and validate every indexed directory so an unindexed
                # create/rename cannot be mistaken for a clean snapshot.
                should_validate = (
                    bool(validate_directories)
                    if validate_directories is not None
                    else not runtime.watcher_active
                )
            else:
                should_validate = validate_file_metadata
            if not should_validate:
                continue
            try:
                stat = os.stat(entry.path, follow_symlinks=False)
            except (OSError, PermissionError):
                self._mark_scope_dirty_sync(runtime.scope_key, reason="live_validation_missing")
                return False
            if int(stat.st_mtime_ns) != entry.mtime_ns:
                self._mark_scope_dirty_sync(runtime.scope_key, reason="live_validation_mtime_changed")
                return False
            if validate_file_metadata and entry.is_file and int(stat.st_size) != entry.size:
                self._mark_scope_dirty_sync(runtime.scope_key, reason="live_validation_size_changed")
                return False
        return True

    def _reconcile_event_stale_sync(
        self,
        runtime: _ScopeRuntime,
        *,
        requested_root: Path,
    ) -> WorkspaceIndexSnapshot:
        snapshot = self._load_snapshot(runtime, requested_root=requested_root)
        if snapshot.fresh or not str(snapshot.error or "").startswith("filesystem_event"):
            return snapshot
        watcher_generation = runtime.watcher_generation
        entries = self._load_entries_sync(runtime, runtime.root)
        if not self._validate_entries_sync(
            runtime,
            entries,
            validate_file_metadata=True,
            validate_directories=True,
        ):
            return self._load_snapshot(runtime, requested_root=requested_root)
        if runtime.watcher_generation != watcher_generation:
            return self._load_snapshot(runtime, requested_root=requested_root)
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    UPDATE scopes
                       SET status='ready', complete=1, dirty=0,
                           last_error=NULL, observed_at_ns=?, last_used_ns=?
                     WHERE scope_key=?
                    """,
                    (time.time_ns(), time.time_ns(), runtime.scope_key),
                )
        except Exception:
            return self._load_snapshot(runtime, requested_root=requested_root)
        refreshed = self._load_snapshot(runtime, requested_root=requested_root)
        if refreshed.fresh:
            with self._state_lock:
                if runtime.watcher_generation == watcher_generation:
                    runtime.cached_entries = tuple(entries)
                    runtime.cached_snapshot_generation = refreshed.generation
                    runtime.cached_watcher_generation = watcher_generation
        return refreshed

    async def _reconcile_event_stale(
        self,
        runtime: _ScopeRuntime,
        *,
        requested_root: Path,
    ) -> WorkspaceIndexSnapshot:
        snapshot = self._load_snapshot(runtime, requested_root=requested_root)
        for attempt in range(3):
            if snapshot.fresh or not str(snapshot.error or "").startswith("filesystem_event"):
                return snapshot
            snapshot = await asyncio.to_thread(
                self._reconcile_event_stale_sync,
                runtime,
                requested_root=requested_root,
            )
            if snapshot.fresh or not str(snapshot.error or "").startswith("filesystem_event"):
                return snapshot
            if attempt < 2:
                await asyncio.sleep(0.025)
        return snapshot

    async def query(
        self,
        *,
        file_service: FileService,
        root: Path | str,
        policy_fingerprint: str,
        exclude_predicate: ExcludePredicate,
        entry_predicate: Callable[[WorkspaceIndexEntry], bool] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        include_root: bool = False,
        include_hidden: bool = True,
        include_files: bool = True,
        include_directories: bool = True,
        validate_file_metadata: bool = False,
        sort_key: Callable[[WorkspaceIndexEntry], Any] | None = None,
        reverse: bool = False,
        short_circuit_limit: bool = False,
        offset: int = 0,
        limit: int | None = None,
        query_budget_ms: int = _DEFAULT_QUERY_BUDGET_MS,
        trigger_build: bool = True,
    ) -> WorkspaceIndexQueryResult:
        started = time.perf_counter()
        if not self.enabled or self._closed:
            snapshot = self._unavailable_snapshot(root, policy_fingerprint, reason="index_disabled")
            return WorkspaceIndexQueryResult(snapshot=snapshot, fallback_reason="index_disabled")
        try:
            requested_root = await self.admit_root(file_service, root)
        except Exception as exc:
            snapshot = self._unavailable_snapshot(root, policy_fingerprint, reason="root_not_admitted")
            return WorkspaceIndexQueryResult(snapshot=snapshot, fallback_reason=str(exc))
        if is_root_like_path(str(requested_root)):
            snapshot = self._unavailable_snapshot(requested_root, policy_fingerprint, reason="broad_root_not_indexed")
            return WorkspaceIndexQueryResult(snapshot=snapshot, fallback_reason="broad_root_not_indexed")

        runtime = self._find_covering_runtime(requested_root, policy_fingerprint)
        if runtime is None and not trigger_build:
            runtime = self._find_persisted_covering_runtime(requested_root, policy_fingerprint)
        if runtime is None:
            if not trigger_build:
                snapshot = self._unavailable_snapshot(
                    requested_root,
                    policy_fingerprint,
                    reason="index_missing",
                )
                return WorkspaceIndexQueryResult(
                    snapshot=snapshot,
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    fallback_reason="index_missing",
                )
            runtime = self._runtime_for(
                root=requested_root,
                policy_fingerprint=policy_fingerprint,
                exclude_predicate=exclude_predicate,
            )
        if runtime.watcher_active:
            await asyncio.sleep(_WATCHER_SETTLE_SECONDS)
        snapshot = self._load_snapshot(runtime, requested_root=requested_root)
        if not snapshot.fresh and str(snapshot.error or "").startswith("filesystem_event"):
            snapshot = await self._reconcile_event_stale(
                runtime,
                requested_root=requested_root,
            )
        if not snapshot.fresh:
            if trigger_build:
                self._start_build_thread(runtime, time_budget_ms=None)
            return WorkspaceIndexQueryResult(
                snapshot=snapshot,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                fallback_reason=(
                    "live_validation_failed"
                    if str(snapshot.error or "").startswith("live_validation_")
                    else (
                        snapshot.error
                        or (snapshot.omission_reasons[0] if snapshot.omission_reasons else snapshot.status)
                    )
                ),
            )

        entries = await asyncio.to_thread(
            self._cached_or_load_entries_sync,
            runtime,
            requested_root,
            snapshot_generation=snapshot.generation,
        )
        if not await asyncio.to_thread(
            self._validate_entries_sync,
            runtime,
            entries,
            validate_file_metadata=False,
        ):
            if trigger_build:
                self._start_build_thread(runtime, time_budget_ms=None)
            stale = self._load_snapshot(runtime, requested_root=requested_root)
            return WorkspaceIndexQueryResult(
                snapshot=stale,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                fallback_reason="live_validation_failed",
            )

        if short_circuit_limit and sort_key is not None:
            entries.sort(key=sort_key, reverse=bool(reverse))
        short_circuit_count = None
        if short_circuit_limit and limit is not None:
            short_circuit_count = max(0, int(offset)) + max(0, int(limit)) + 1

        filtered: list[WorkspaceIndexEntry] = []
        budget_seconds = max(0.001, int(query_budget_ms) / 1000.0)
        for entry in entries:
            if time.perf_counter() - started >= budget_seconds:
                return WorkspaceIndexQueryResult(
                    snapshot=snapshot,
                    entries=tuple(filtered),
                    total_matches=len(filtered),
                    truncated=True,
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    fallback_reason="index_query_budget_exceeded",
                )
            if not include_root and entry.relative_path == "":
                continue
            if not recursive and entry.depth != 1:
                continue
            if max_depth is not None and entry.depth > max(0, int(max_depth)):
                continue
            if not include_hidden and entry.is_hidden:
                continue
            if entry.is_file and not include_files:
                continue
            if entry.is_dir and not include_directories:
                continue
            if entry_predicate is not None and not entry_predicate(entry):
                continue
            filtered.append(entry)
            if short_circuit_count is not None and len(filtered) >= short_circuit_count:
                break

        if sort_key is not None and not short_circuit_limit:
            filtered.sort(key=sort_key, reverse=bool(reverse))
        elif reverse and not (short_circuit_limit and sort_key is not None):
            filtered.reverse()
        total_matches = len(filtered)
        start_offset = max(0, int(offset))
        if limit is None:
            selected = filtered[start_offset:]
            truncated = False
        else:
            bounded_limit = max(0, int(limit))
            selected = filtered[start_offset : start_offset + bounded_limit]
            truncated = start_offset + len(selected) < total_matches

        if validate_file_metadata and not await asyncio.to_thread(
            self._validate_entries_sync,
            runtime,
            list(selected),
            validate_file_metadata=True,
        ):
            if trigger_build:
                self._start_build_thread(runtime, time_budget_ms=None)
            stale = self._load_snapshot(runtime, requested_root=requested_root)
            return WorkspaceIndexQueryResult(
                snapshot=stale,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                fallback_reason="live_validation_failed",
            )

        refreshed = self._load_snapshot(runtime, requested_root=requested_root)
        if not refreshed.fresh and str(refreshed.error or "").startswith("filesystem_event"):
            refreshed = await self._reconcile_event_stale(
                runtime,
                requested_root=requested_root,
            )
        if not refreshed.fresh:
            if trigger_build:
                self._start_build_thread(runtime, time_budget_ms=None)
            return WorkspaceIndexQueryResult(
                snapshot=refreshed,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                fallback_reason=(
                    "live_validation_failed"
                    if str(refreshed.error or "").startswith("live_validation_")
                    else (
                        refreshed.error
                        or (refreshed.omission_reasons[0] if refreshed.omission_reasons else refreshed.status)
                    )
                ),
            )
        return WorkspaceIndexQueryResult(
            snapshot=refreshed,
            entries=tuple(selected),
            total_matches=total_matches,
            truncated=truncated,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    async def wait_until_ready(
        self,
        *,
        file_service: FileService,
        root: Path | str,
        policy_fingerprint: str,
        exclude_predicate: ExcludePredicate,
        timeout_seconds: float = 30.0,
    ) -> WorkspaceIndexSnapshot:
        await self.request_build(
            file_service=file_service,
            root=root,
            policy_fingerprint=policy_fingerprint,
            exclude_predicate=exclude_predicate,
            wait=False,
        )
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while time.monotonic() < deadline:
            resolved = await self.admit_root(file_service, root)
            runtime = self._find_covering_runtime(resolved, policy_fingerprint)
            if runtime is not None:
                snapshot = self._load_snapshot(runtime, requested_root=resolved)
                if snapshot.fresh or snapshot.status == "error":
                    return snapshot
            await asyncio.sleep(0.025)
        resolved = await self.admit_root(file_service, root)
        runtime = self._find_covering_runtime(resolved, policy_fingerprint)
        if runtime is None:
            return self._unavailable_snapshot(resolved, policy_fingerprint, reason="build_timeout")
        return self._load_snapshot(runtime, requested_root=resolved)

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            watchers = list(self._watchers.values())
            build_threads = list(self._build_threads.values())
            self._watchers.clear()
            for runtime in self._scopes.values():
                runtime.cached_entries = None
                runtime.cached_snapshot_generation = -1
                runtime.cached_watcher_generation = -1
            self._built_scope_keys.clear()
        for watcher in watchers:
            try:
                watcher.observer.stop()
            except (OSError, RuntimeError):
                pass
        for watcher in watchers:
            try:
                watcher.observer.join(timeout=2.0)
            except (OSError, RuntimeError):
                pass
        current_thread = threading.current_thread()
        for thread in build_threads:
            if thread is current_thread:
                continue
            try:
                thread.join(timeout=5.0)
            except RuntimeError:
                pass
        with self._state_lock:
            self._build_threads.clear()

    def delete_storage(self) -> None:
        self.close()
        for candidate in (
            self.db_path,
            Path(f"{self.db_path}-wal"),
            Path(f"{self.db_path}-shm"),
        ):
            try:
                candidate.unlink()
            except FileNotFoundError:
                pass


_SERVICE_LOCK = threading.Lock()
_SERVICE: WorkspaceIndexService | None = None


def get_workspace_index_service() -> WorkspaceIndexService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None or _SERVICE._closed:
            _SERVICE = WorkspaceIndexService()
        return _SERVICE


def reset_workspace_index_service_for_tests(
    service: WorkspaceIndexService | None = None,
) -> WorkspaceIndexService | None:
    global _SERVICE
    with _SERVICE_LOCK:
        previous = _SERVICE
        _SERVICE = service
    if previous is not None and previous is not service:
        previous.close()
    return previous


__all__ = [
    "ExcludePredicate",
    "WorkspaceIndexEntry",
    "WorkspaceIndexQueryResult",
    "WorkspaceIndexService",
    "WorkspaceIndexSnapshot",
    "build_workspace_index_policy_fingerprint",
    "get_workspace_index_service",
    "reset_workspace_index_service_for_tests",
]
