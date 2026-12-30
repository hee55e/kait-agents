import copy
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kait_os_main.core.common.env_flags import env_float
from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.system import path_provider as app_paths

try:  # Unix/POSIX
    import fcntl  # type: ignore
except Exception:  # pragma: no cover - platform specific
    fcntl = None  # type: ignore

try:  # Windows
    import msvcrt  # type: ignore
except Exception:  # pragma: no cover - platform specific
    msvcrt = None  # type: ignore

_PERSISTENCE_RELATIVE_PATH = Path("viewport") / "app_registry.json"
_LOCK_SUFFIX = ".lock"
_LOCK_TIMEOUT_SECONDS_ENV = "KAIT_VIEWPORT_REGISTRY_LOCK_TIMEOUT_SECONDS"
_LOCK_POLL_INTERVAL_SECONDS_ENV = "KAIT_VIEWPORT_REGISTRY_LOCK_POLL_INTERVAL_SECONDS"


_LOCK_TIMEOUT_SECONDS = env_float(_LOCK_TIMEOUT_SECONDS_ENV, 1.0, minimum=0.05)
_LOCK_POLL_INTERVAL_SECONDS = env_float(_LOCK_POLL_INTERVAL_SECONDS_ENV, 0.01, minimum=0.001)

logger = logging.getLogger(__name__)

VALID_ARTIFACT_TYPES = {"html", "react", "svg", "mermaid", "code"}


class ViewportRegistryLockError(RuntimeError):
    """Raised when write lock acquisition fails within timeout."""

    def __init__(self, message: str, *, retry_after_ms: int) -> None:
        super().__init__(message)
        self.retry_after_ms = int(retry_after_ms)


class ViewportAppRegistry(RegistryBase[dict]):
    """
    Viewport App Artifact & Version Registry.
    Keeps account-owned generated apps and their version history in durable storage.
    """

    _base_class = dict

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def __init__(self):
        # RegistryBase.get_instance() calls cls() repeatedly.
        # Guard against resetting in-memory state on each accessor call.
        if hasattr(self, "_artifact_registry"):
            return
        super().__init__()
        self._artifact_registry: dict[str, dict[str, dict[str, Any]]] = {}
        self._version_history: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._persistence_lock = threading.RLock()
        self._persistence_path = self._resolve_persistence_path()
        self._lock_path = self._resolve_lock_path()
        self._last_loaded_marker: tuple[int, int] | None = None
        self._recover_legacy_default_store()
        self._load_from_disk(force=True)
        self._complete_init()

    def _resolve_persistence_path(self) -> Path:
        root = app_paths.get_user_storage_root()
        target = (root / _PERSISTENCE_RELATIVE_PATH).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def _recover_legacy_default_store(self) -> None:
        """Copy the former source-run store on first use of the new default root.

        Never merge stores, reinterpret namespaces, or search arbitrary working
        directories. Explicit roots and existing destinations remain authoritative.
        Keep the source intact, including all version snapshots.
        """
        if self._persistence_path.exists() or app_paths.is_packaged_runtime():
            return
        if os.getenv("KAIT_USER_STORAGE_PATH") or os.getenv("KAIT_DATA_DIR"):
            return
        default_path = (app_paths.get_app_data_root() / "storage" / _PERSISTENCE_RELATIVE_PATH).resolve()
        if self._persistence_path != default_path:
            return
        legacy_path = (app_paths.get_package_root().parent / "storage" / _PERSISTENCE_RELATIVE_PATH).resolve()
        if legacy_path == self._persistence_path or not legacy_path.is_file():
            return
        with self._acquire_write_lock():
            # A different process may have initialized the destination while we waited.
            if self._persistence_path.exists():
                return
            encoded = legacy_path.read_bytes()
            payload = json.loads(encoded)
            if not isinstance(payload, dict) or any(
                not isinstance(payload.get(key), dict) for key in ("artifact_registry", "version_history")
            ):
                raise ValueError(f"Invalid legacy viewport app registry: {legacy_path}")
            tmp_path = self._persistence_path.with_suffix(f".json.tmp.{os.getpid()}")
            try:
                tmp_path.write_bytes(encoded)
                tmp_path.replace(self._persistence_path)
            finally:
                tmp_path.unlink(missing_ok=True)
            logger.info("Recovered viewport app registry from %s to %s", legacy_path, self._persistence_path)

    def _resolve_lock_path(self) -> Path:
        return self._persistence_path.with_suffix(f"{self._persistence_path.suffix}{_LOCK_SUFFIX}")

    def _read_marker(self) -> tuple[int, int] | None:
        if not self._persistence_path.exists():
            return None
        stat = self._persistence_path.stat()
        return (int(stat.st_mtime_ns), int(stat.st_size))

    def _load_from_disk(self, *, force: bool = False) -> None:
        with self._persistence_lock:
            marker = self._read_marker()
            if marker is None:
                self._last_loaded_marker = None
                return
            if not force and marker == self._last_loaded_marker:
                return
            try:
                payload = json.loads(self._persistence_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Viewport app registry load failed (%s): %s", self._persistence_path, exc)
                return

            artifact_registry = payload.get("artifact_registry")
            version_history = payload.get("version_history")
            if isinstance(artifact_registry, dict):
                self._artifact_registry = artifact_registry
            if isinstance(version_history, dict):
                self._version_history = self._normalize_version_history(version_history)
            self._last_loaded_marker = self._read_marker()

    def _save_to_disk(self) -> None:
        with self._persistence_lock:
            payload = {
                "artifact_registry": self._artifact_registry,
                "version_history": self._version_history,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            encoded = json.dumps(payload, ensure_ascii=False)
            tmp_path = self._persistence_path.with_suffix(f"{self._persistence_path.suffix}.tmp.{os.getpid()}")
            tmp_path.write_text(encoded, encoding="utf-8")
            tmp_path.replace(self._persistence_path)
            self._last_loaded_marker = self._read_marker()

    def _normalize_version_history(self, version_history: dict[str, Any]) -> dict[str, dict[str, list[dict[str, Any]]]]:
        normalized: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for namespace, artifact_map in version_history.items():
            if not isinstance(artifact_map, dict):
                continue
            normalized_artifacts: dict[str, list[dict[str, Any]]] = {}
            for identifier, snapshots in artifact_map.items():
                if not isinstance(snapshots, list):
                    continue
                normalized_snapshots: list[dict[str, Any]] = []
                for snapshot in snapshots:
                    if not isinstance(snapshot, dict):
                        continue
                    snapshot_copy = dict(snapshot)
                    if "_persisted_at" not in snapshot_copy and "_saved_at" in snapshot_copy:
                        snapshot_copy["_persisted_at"] = snapshot_copy.pop("_saved_at")
                    normalized_snapshots.append(snapshot_copy)
                normalized_artifacts[str(identifier)] = normalized_snapshots
            normalized[str(namespace)] = normalized_artifacts
        return normalized

    def _try_lock_handle(self, handle: Any) -> bool:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False

        if msvcrt is not None:  # pragma: no cover - windows runtime only
            try:
                handle.seek(0)
                handle.write("0")
                handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False

        # Fallback for unsupported platforms: process-local serialization only.
        return True

    def _unlock_handle(self, handle: Any) -> None:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return
        if msvcrt is not None:  # pragma: no cover - windows runtime only
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    @contextmanager
    def _acquire_write_lock(self):
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        retry_after_ms = int(_LOCK_POLL_INTERVAL_SECONDS * 1000)
        wait_started_at = time.monotonic()
        deadline = wait_started_at + _LOCK_TIMEOUT_SECONDS
        handle = self._lock_path.open("a+", encoding="utf-8")
        locked = False
        try:
            while time.monotonic() < deadline:
                if self._try_lock_handle(handle):
                    locked = True
                    break
                time.sleep(_LOCK_POLL_INTERVAL_SECONDS)
            if not locked:
                waited_ms = int((time.monotonic() - wait_started_at) * 1000)
                logger.warning(
                    "[ViewportRegistry] write lock not acquired after %dms (timeout=%.3fs) on %s; "
                    "another writer is holding it. Tune via %s if this is frequent.",
                    waited_ms,
                    _LOCK_TIMEOUT_SECONDS,
                    self._lock_path,
                    _LOCK_TIMEOUT_SECONDS_ENV,
                )
                raise ViewportRegistryLockError(
                    "viewport registry is locked by another writer",
                    retry_after_ms=retry_after_ms,
                )
            yield
        finally:
            if locked:
                self._unlock_handle(handle)
            handle.close()

    def _mutate_persisted_state(self, mutator: Any) -> Any:
        with self._persistence_lock:
            with self._acquire_write_lock():
                self._load_from_disk(force=True)
                result = mutator(self._artifact_registry, self._version_history)
                self._save_to_disk()
                return result


def _get_registry() -> ViewportAppRegistry:
    return ViewportAppRegistry.get_instance()


def _sync_registry_for_read() -> ViewportAppRegistry:
    reg = _get_registry()
    reg._load_from_disk()
    return reg


def _normalize_identifier(identifier: str) -> str:
    """Normalize identifier to kebab-case."""
    normalized = re.sub(r"[\s_]+", "-", identifier.lower())
    normalized = re.sub(r"[^a-z0-9-]", "", normalized)
    normalized = re.sub(r"-+", "-", normalized)
    return normalized.strip("-") or "artifact"


def _register_artifact(session_id: str, identifier: str, data: dict[str, Any]) -> dict[str, Any]:
    """Register or update an artifact in the registry, preserving version history."""
    reg = _get_registry()

    def _mutator(
        artifact_registry: dict[str, dict[str, dict[str, Any]]],
        version_history: dict[str, dict[str, list[dict[str, Any]]]],
    ) -> dict[str, Any]:
        if session_id not in artifact_registry:
            artifact_registry[session_id] = {}
        if session_id not in version_history:
            version_history[session_id] = {}
        if identifier not in version_history[session_id]:
            version_history[session_id][identifier] = []

        now_iso = datetime.now(UTC).isoformat()
        current = artifact_registry[session_id].get(identifier)
        normalized = copy.deepcopy(data)

        if isinstance(current, dict):
            normalized["created_at"] = current.get("created_at") or normalized.get("created_at") or now_iso
            normalized["version"] = int(current.get("version", 0)) + 1
        else:
            normalized["created_at"] = normalized.get("created_at") or now_iso
            normalized["version"] = 1
        normalized["updated_at"] = now_iso

        version_snapshot = copy.deepcopy(normalized)
        version_snapshot["_persisted_at"] = now_iso
        version_history[session_id][identifier].append(version_snapshot)

        artifact_registry[session_id][identifier] = normalized
        return copy.deepcopy(normalized)

    return reg._mutate_persisted_state(_mutator)


def _get_artifact(session_id: str, identifier: str) -> dict[str, Any] | None:
    """Get current (latest) artifact by identifier."""
    reg = _sync_registry_for_read()
    return reg._artifact_registry.get(session_id, {}).get(identifier)


def _get_artifact_version(session_id: str, identifier: str, version: int) -> dict[str, Any] | None:
    """Get a specific version of an artifact."""
    reg = _sync_registry_for_read()
    history = reg._version_history.get(session_id, {}).get(identifier, [])
    if 1 <= version <= len(history):
        return history[version - 1]
    return None


def _get_version_count(session_id: str, identifier: str) -> int:
    """Get total number of versions for an artifact."""
    reg = _sync_registry_for_read()
    return len(reg._version_history.get(session_id, {}).get(identifier, []))


def _list_versions(session_id: str, identifier: str) -> list[dict[str, Any]]:
    """List all versions of an artifact with summary info."""
    reg = _sync_registry_for_read()
    history = reg._version_history.get(session_id, {}).get(identifier, [])
    summaries = []
    for i, snapshot in enumerate(history, 1):
        summaries.append(
            {
                "version": i,
                "persisted_at": snapshot.get("_persisted_at", snapshot.get("created_at")),
                "title": snapshot.get("title", "Untitled"),
                "is_current": i == len(history),
            }
        )
    return summaries


def _list_artifacts_internal(session_id: str) -> list[dict[str, Any]]:
    """List all artifacts in a session with version info."""
    reg = _sync_registry_for_read()
    artifacts = reg._artifact_registry.get(session_id, {})
    result = []
    for identifier, data in artifacts.items():
        artifact_info = data.copy()
        artifact_info["total_versions"] = len(reg._version_history.get(session_id, {}).get(identifier, []))
        result.append(artifact_info)
    return result


def _get_session_artifacts(session_id: str) -> dict[str, dict[str, Any]]:
    """Get raw artifact map for a session."""
    reg = _sync_registry_for_read()
    return reg._artifact_registry.get(session_id, {})


def _find_artifact_by_viewport_id(session_id: str, viewport_id: str) -> tuple[str, dict[str, Any]] | None:
    """Find artifact by viewport_id within a session."""
    reg = _sync_registry_for_read()
    artifacts = reg._artifact_registry.get(session_id, {})
    for identifier, data in artifacts.items():
        if data.get("viewport_id") == viewport_id:
            return identifier, data
    return None


def _merge_artifact_namespaces(target_namespace: str, source_namespaces: list[str]) -> dict[str, int]:
    """Move verified legacy namespaces into one durable account namespace.

    Conflicting app identifiers are never overwritten or version-merged. They
    remain in the legacy namespace for explicit recovery while non-conflicting
    apps move atomically into the account namespace.
    """
    normalized_sources = [
        str(namespace).strip()
        for namespace in dict.fromkeys(source_namespaces)
        if str(namespace).strip() and str(namespace).strip() != target_namespace
    ]
    if not normalized_sources:
        return {"migrated_apps": 0, "removed_namespaces": 0, "conflicts": 0}

    current = _sync_registry_for_read()
    active_sources = [
        namespace
        for namespace in normalized_sources
        if current._artifact_registry.get(namespace) or current._version_history.get(namespace)
    ]
    if not active_sources:
        return {"migrated_apps": 0, "removed_namespaces": 0, "conflicts": 0}

    reg = _get_registry()

    def _mutator(
        artifact_registry: dict[str, dict[str, dict[str, Any]]],
        version_history: dict[str, dict[str, list[dict[str, Any]]]],
    ) -> dict[str, int]:
        target_apps = artifact_registry.setdefault(target_namespace, {})
        target_history = version_history.setdefault(target_namespace, {})
        migrated_apps = 0
        removed_namespaces = 0
        conflicts = 0

        for source_namespace in active_sources:
            source_apps = artifact_registry.get(source_namespace, {})
            source_history = version_history.get(source_namespace, {})
            if not source_apps and not source_history:
                continue

            for identifier, source_data in list(source_apps.items()):
                if identifier in target_apps:
                    conflicts += 1
                    continue

                target_apps[identifier] = copy.deepcopy(source_data)
                target_history[identifier] = copy.deepcopy(source_history.get(identifier, []))
                source_apps.pop(identifier, None)
                source_history.pop(identifier, None)
                migrated_apps += 1

            if not source_apps and not source_history:
                artifact_registry.pop(source_namespace, None)
                version_history.pop(source_namespace, None)
                removed_namespaces += 1

        return {
            "migrated_apps": migrated_apps,
            "removed_namespaces": removed_namespaces,
            "conflicts": conflicts,
        }

    return reg._mutate_persisted_state(_mutator)


def _delete_artifact_internal(session_id: str, identifier: str) -> bool:
    """Delete an artifact and its complete version history from the registry."""
    reg = _get_registry()
    deleted = {"done": False}

    def _mutator(
        artifact_registry: dict[str, dict[str, dict[str, Any]]],
        version_history: dict[str, dict[str, list[dict[str, Any]]]],
    ) -> None:
        if session_id in artifact_registry and identifier in artifact_registry[session_id]:
            del artifact_registry[session_id][identifier]
            deleted["done"] = True
        if session_id in version_history and identifier in version_history[session_id]:
            del version_history[session_id][identifier]

    reg._mutate_persisted_state(_mutator)
    return bool(deleted["done"])


def _clear_persistent_registry_state_for_tests() -> None:
    reg = _get_registry()
    with reg._persistence_lock:
        reg._artifact_registry = {}
        reg._version_history = {}
        reg._last_loaded_marker = None
        if reg._persistence_path.exists():
            reg._persistence_path.unlink()
        if reg._lock_path.exists():
            reg._lock_path.unlink()
