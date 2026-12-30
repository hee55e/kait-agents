"""Runtime plugin filesystem watch service."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .runtime_refresh import (
    refresh_runtime_hot_assets_for_changes,
    resolve_runtime_hot_reload_watch_roots,
)

if TYPE_CHECKING:
    from watchdog.events import FileSystemEvent
    from watchdog.observers import Observer


class _PluginWatchEventHandler:
    """Watchdog event adapter with minimal filtering."""

    _SUPPORTED_EVENT_TYPES = {"created", "modified", "deleted", "moved"}

    def __init__(self, on_change, logger: logging.Logger, *, is_actionable=None):
        self._on_change = on_change
        self._logger = logger
        self._is_actionable = is_actionable

    def on_any_event(self, event: "FileSystemEvent") -> None:
        event_type = getattr(event, "event_type", "")
        if event_type not in self._SUPPORTED_EVENT_TYPES:
            return

        src = getattr(event, "src_path", "")
        dest = getattr(event, "dest_path", "")
        changed_path = dest or src
        if not changed_path:
            return

        path_obj = Path(changed_path)
        name = path_obj.name.lower()
        suffix = path_obj.suffix.lower()
        if name not in {"manifest.json", "kait.plugin.json"} and suffix not in {".py", ".json"}:
            return
        if self._is_actionable is not None and not self._is_actionable(path_obj):
            return

        self._logger.debug("[PluginWatch] change detected: type=%s path=%s", event_type, changed_path)
        self._on_change(event_type, changed_path)


class PluginRuntimeWatchService:
    """Watch runtime plugin roots and trigger hot refresh."""

    def __init__(
        self,
        *,
        app,
        logger: logging.Logger,
        debounce_seconds: float = 0.8,
    ) -> None:
        self._app = app
        self._logger = logger
        self._debounce_seconds = max(float(debounce_seconds), 0.1)
        self._observer: "Observer | None" = None
        self._watch_roots: list[Path] = []
        self._runtime_plugin_roots: list[Path] = []
        self._handler_roots: list[Path] = []
        self._filter_roots: list[Path] = []
        self._utcp_roots: list[Path] = []
        self._connector_roots: list[Path] = []
        self._direct_roots: list[Path] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._refresh_lock = asyncio.Lock()
        self._state_lock = threading.Lock()
        self._event_counter = 0
        self._pending_event_count = 0
        self._suppressed_noop_event_count = 0
        self._refresh_pending = False
        self._changed_paths: set[str] = set()
        self._path_signatures: dict[str, tuple[int, str]] = {}

    @property
    def watch_roots(self) -> list[Path]:
        return list(self._watch_roots)

    @staticmethod
    def _is_under(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    def _is_actionable_watch_path(self, changed_path: Path) -> bool:
        """Reject watched files that no runtime refresh path can consume.

        Connector Python modules are process-reload assets, not connector-catalog
        hot-reload assets.  The connector hot-reload path only consumes leaf
        ``manifest.json`` files.  The compiled root manifest and generated catalog
        snapshot are outputs of that refresh, so accepting them here schedules a
        redundant second refresh for work performed by the watcher itself.
        """

        path = changed_path.expanduser().absolute()
        connector_roots = [root.expanduser().absolute() for root in self._connector_roots]
        matched_connector_roots = [root for root in connector_roots if self._is_under(path, root)]
        if not matched_connector_roots:
            return True

        # Preserve another registry owner's reload contract if roots overlap.
        other_roots = [
            *self._runtime_plugin_roots,
            *self._handler_roots,
            *self._filter_roots,
            *self._utcp_roots,
            *self._direct_roots,
        ]
        if any(self._is_under(path, root.expanduser().absolute()) for root in other_roots):
            return True

        if path.name.lower() != "manifest.json":
            return False

        # Leaf manifests are the connector authoring SSOT.  connectors/manifest.json
        # is a generated runtime artifact and is already reloaded in the same pass.
        return all(path.parent != root for root in matched_connector_roots)

    @staticmethod
    def _path_signature(path: Path) -> tuple[int, str]:
        """Return a content signature; missing files use a stable tombstone."""

        try:
            payload = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return (-1, "missing")
        except OSError as exc:
            # Unknown read failures must stay actionable instead of being mistaken for no-op.
            return (-2, f"unreadable:{type(exc).__name__}:{exc}")
        return (len(payload), hashlib.sha256(payload).hexdigest())

    @staticmethod
    def _signature_candidate(path: Path) -> bool:
        name = path.name.lower()
        suffix = path.suffix.lower()
        return name in {"manifest.json", "kait.plugin.json"} or suffix in {".py", ".json"}

    def _initialize_path_signatures(self, watch_roots: list[Path]) -> None:
        signatures: dict[str, tuple[int, str]] = {}
        for root in watch_roots:
            try:
                for candidate in root.rglob("*"):
                    try:
                        if not candidate.is_file() or not self._signature_candidate(candidate):
                            continue
                        if not self._is_actionable_watch_path(candidate):
                            continue
                        normalized = str(candidate.expanduser().absolute())
                        signatures[normalized] = self._path_signature(candidate)
                    except OSError:
                        continue
            except OSError as exc:
                self._logger.debug("[PluginWatch] failed to scan watch root %s: %s", root, exc)
                continue
        with self._state_lock:
            self._path_signatures = signatures
        self._logger.debug("[PluginWatch] Baseline signatures initialized: files=%d", len(signatures))

    def _admit_semantic_change(self, changed_path: str) -> tuple[bool, str, tuple[int, str]]:
        path = Path(changed_path).expanduser().absolute()
        normalized = str(path)
        current_signature = self._path_signature(path)
        with self._state_lock:
            previous_signature = self._path_signatures.get(normalized)
            signatures_are_stable = (
                previous_signature is not None
                and previous_signature[0] != -2
                and current_signature[0] != -2
            )
            if signatures_are_stable and previous_signature == current_signature:
                self._suppressed_noop_event_count += 1
                return False, normalized, current_signature
            self._path_signatures[normalized] = current_signature
        return True, normalized, current_signature

    def start(self) -> list[Path]:
        """Start watchdog observer. Returns active watch roots."""
        if self._observer is not None:
            return self.watch_roots

        watch_roots_info = resolve_runtime_hot_reload_watch_roots(log=self._logger)
        runtime_plugin_roots = list(watch_roots_info.runtime_plugin_roots)
        handler_roots = list(watch_roots_info.handler_roots)
        filter_roots = list(watch_roots_info.filter_roots)
        utcp_roots = list(watch_roots_info.utcp_roots)
        connector_roots = list(watch_roots_info.connector_roots)
        direct_roots = list(watch_roots_info.direct_roots)

        watch_roots: list[Path] = []

        # Classification roots and watched roots must stay aligned.
        # Runtime plugin roots are writable-by-design and should be materialized at startup.
        for root in runtime_plugin_roots:
            try:
                root.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                self._logger.debug("[PluginWatch] failed to ensure watch root %s: %s", root, exc)
            if root.exists() and root.is_dir():
                watch_roots.append(root)

        # Non-plugin roots participate in hot-reload classification but are watched only when they already exist.
        readonly_roots = [root for root in watch_roots_info.all_roots if root not in runtime_plugin_roots]
        for root in readonly_roots:
            if root.exists() and root.is_dir():
                watch_roots.append(root)

        deduped_roots: list[Path] = []
        seen: set[Path] = set()
        for root in watch_roots:
            resolved = root.resolve()
            if resolved in seen:
                continue
            # A recursive parent watch already observes this subtree. Registry
            # classification still retains every owner root, but watchdog should
            # not emit duplicate callbacks for overlapping schedules.
            if any(self._is_under(resolved, parent) for parent in deduped_roots):
                continue
            seen.add(resolved)
            deduped_roots.append(resolved)
        watch_roots = deduped_roots

        if not watch_roots:
            self._logger.info("[PluginWatch] No existing runtime roots to watch.")
            self._watch_roots = []
            self._runtime_plugin_roots = []
            self._handler_roots = []
            self._filter_roots = []
            self._utcp_roots = []
            self._connector_roots = []
            self._direct_roots = []
            return []

        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except Exception as exc:
            self._logger.warning("[PluginWatch] watchdog unavailable, hot reload disabled: %s", exc)
            self._watch_roots = []
            self._direct_roots = []
            return []

        self._loop = asyncio.get_running_loop()

        # Publish classification roots before the observer thread starts so an
        # immediate filesystem event cannot slip through the connector filter.
        self._runtime_plugin_roots = runtime_plugin_roots
        self._handler_roots = handler_roots
        self._filter_roots = filter_roots
        self._utcp_roots = utcp_roots
        self._connector_roots = connector_roots
        self._direct_roots = direct_roots

        observer = Observer()
        adapter = _PluginWatchEventHandler(
            self._request_refresh,
            self._logger,
            is_actionable=self._is_actionable_watch_path,
        )

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, event):  # pragma: no cover - delegated runtime callback
                adapter.on_any_event(event)

        handler = _Handler()
        for root in watch_roots:
            observer.schedule(handler, str(root), recursive=True)

        # Establish the semantic baseline before callbacks can arrive. This turns
        # metadata-only/synthetic watchdog notifications into cheap no-ops.
        self._initialize_path_signatures(watch_roots)

        observer.start()
        self._observer = observer
        self._watch_roots = watch_roots
        self._logger.info(
            "[PluginWatch] Watching %d roots (plugin=%d, handler=%d, filter=%d, utcp=%d, connector=%d, direct=%d): %s",
            len(watch_roots),
            len(runtime_plugin_roots),
            len(handler_roots),
            len(filter_roots),
            len(utcp_roots),
            len(connector_roots),
            len(direct_roots),
            ", ".join(str(root) for root in watch_roots),
        )
        return self.watch_roots

    async def stop(self) -> None:
        """Stop watchdog observer."""
        observer = self._observer
        self._observer = None
        self._watch_roots = []
        self._runtime_plugin_roots = []
        self._handler_roots = []
        self._filter_roots = []
        self._utcp_roots = []
        self._connector_roots = []
        self._direct_roots = []
        with self._state_lock:
            self._path_signatures.clear()
            self._changed_paths.clear()
            self._pending_event_count = 0
            self._suppressed_noop_event_count = 0
            self._refresh_pending = False
        if observer is None:
            return

        def _stop_and_join():
            observer.stop()
            observer.join(timeout=2.0)

        await asyncio.to_thread(_stop_and_join)
        self._logger.info("[PluginWatch] Stopped.")

    def _schedule_debounced_refresh(self, *, reason: str) -> bool:
        loop = self._loop
        if loop is None or not loop.is_running():
            return False
        try:
            asyncio.run_coroutine_threadsafe(self._debounced_refresh(reason=reason), loop)
            return True
        except RuntimeError as exc:
            # Loop is closing/closed during shutdown or external reloader restart.
            self._logger.debug("[PluginWatch] refresh request dropped: %s", exc)
            return False

    def _request_refresh(self, event_type: str, changed_path: str) -> bool:
        loop = self._loop
        if loop is None or not loop.is_running():
            return False

        admitted, normalized_path, _signature = self._admit_semantic_change(changed_path)
        if not admitted:
            self._logger.debug(
                "[PluginWatch] semantic no-op suppressed: type=%s path=%s",
                event_type,
                normalized_path,
            )
            return False

        should_schedule = False
        with self._state_lock:
            self._event_counter += 1
            self._pending_event_count += 1
            self._changed_paths.add(normalized_path)
            if not self._refresh_pending:
                self._refresh_pending = True
                should_schedule = True

        if not should_schedule:
            return True

        reason = f"{event_type}:{normalized_path}"
        if not self._schedule_debounced_refresh(reason=reason):
            with self._state_lock:
                self._refresh_pending = False
        return True

    async def _debounced_refresh(self, *, reason: str) -> None:
        changed_paths: set[str] = set()
        batch_event_count = 0
        suppressed_noop_count = 0
        batch_claimed = False
        try:
            while True:
                with self._state_lock:
                    baseline_seen = self._event_counter

                await asyncio.sleep(self._debounce_seconds)
                with self._state_lock:
                    current_seen = self._event_counter

                if current_seen == baseline_seen:
                    break

            with self._state_lock:
                changed_paths = set(self._changed_paths)
                batch_event_count = self._pending_event_count
                suppressed_noop_count = self._suppressed_noop_event_count
                self._changed_paths.difference_update(changed_paths)
                self._pending_event_count = 0
                self._suppressed_noop_event_count = 0
                batch_claimed = True

            async with self._refresh_lock:
                hot_reload_result = await refresh_runtime_hot_assets_for_changes(
                    app=self._app,
                    changed_paths=changed_paths,
                    sync_context_filters=True,
                    log=self._logger,
                )
                diagnostics = getattr(hot_reload_result, "diagnostics", {}) or {}
                duration_ms = float((diagnostics.get("durations_ms") or {}).get("total", 0.0) or 0.0)
                deferred_directs = sum(
                    len(items)
                    for items in (diagnostics.get("direct_deferred_categories") or {}).values()
                )
                self._logger.info(
                    "[PluginWatch] Auto refresh complete "
                    "(reason=%s, events=%d, paths=%d, noops=%d, plugin=%s/%d, "
                    "handlers=%d, filters=%d, directs=%d, direct_deferred=%d, "
                    "utcp=%s, errors=%d, duration_ms=%.1f, changed_paths=%s)",
                    reason,
                    batch_event_count,
                    len(changed_paths),
                    suppressed_noop_count,
                    "on" if hot_reload_result.plugin_refreshed else "off",
                    hot_reload_result.plugin_discovered,
                    len(hot_reload_result.handler_reloaded_types),
                    len(hot_reload_result.filter_reloaded_types),
                    sum(len(items) for items in hot_reload_result.direct_reloaded_types.values()),
                    deferred_directs,
                    hot_reload_result.utcp_reload_mode,
                    len(hot_reload_result.errors),
                    duration_ms,
                    sorted(changed_paths),
                )
        except Exception as exc:
            if batch_claimed:
                with self._state_lock:
                    self._changed_paths.update(changed_paths)
                    self._pending_event_count += batch_event_count
                    self._suppressed_noop_event_count += suppressed_noop_count
            self._logger.error("[PluginWatch] Auto refresh failed: %s", exc, exc_info=True)
        finally:
            retry_reason: str | None = None
            with self._state_lock:
                self._refresh_pending = False
                if self._changed_paths:
                    self._refresh_pending = True
                    retry_reason = f"pending:{reason}"
            if retry_reason and not self._schedule_debounced_refresh(reason=retry_reason):
                with self._state_lock:
                    self._refresh_pending = False


__all__ = ["PluginRuntimeWatchService"]
