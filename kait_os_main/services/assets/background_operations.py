from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, Literal


DEFAULT_ASSETS_BACKGROUND_TERMINAL_TTL_SECONDS = 15 * 60.0
DEFAULT_ASSETS_BACKGROUND_CONSUMED_TTL_SECONDS = 60.0
DEFAULT_ASSETS_BACKGROUND_MAX_ENTRIES = 32

_TERMINAL_STATUSES = frozenset({"completed", "failed"})



def _normalize_scope_value(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


@dataclass(frozen=True, slots=True)
class AssetsBackgroundOperationScope:
    """Exact authority scope for process-local Assets recovery detail."""

    user_id: str | None
    session_id: str | None
    ai_instance_id: str | None

    @classmethod
    def build(
        cls,
        *,
        user_id: Any = None,
        session_id: Any = None,
        ai_instance_id: Any = None,
    ) -> "AssetsBackgroundOperationScope":
        return cls(
            user_id=_normalize_scope_value(user_id),
            session_id=_normalize_scope_value(session_id),
            ai_instance_id=_normalize_scope_value(ai_instance_id),
        )


@dataclass(frozen=True, slots=True)
class AssetsBackgroundOperationLookup:
    operation: dict[str, Any] | None
    reason: Literal["found", "not_found", "scope_mismatch"]


class AssetsBackgroundOperationCapacityError(RuntimeError):
    """Raised when all bounded registry slots are occupied by running work."""


class AssetsBackgroundOperationRegistry:
    """Shared process-local owner for assets background operation recovery detail.

    Assets native handlers may be fresh-imported between calls. Keeping operation
    state under ``services.assets`` preserves one process owner across those handler
    reloads. The execution-event journal remains the durable compact terminal owner;
    this registry retains manual recovery detail for a bounded TTL.
    """

    def __init__(
        self,
        *,
        terminal_ttl_seconds: float = DEFAULT_ASSETS_BACKGROUND_TERMINAL_TTL_SECONDS,
        consumed_ttl_seconds: float = DEFAULT_ASSETS_BACKGROUND_CONSUMED_TTL_SECONDS,
        max_entries: int = DEFAULT_ASSETS_BACKGROUND_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if terminal_ttl_seconds <= 0:
            raise ValueError("terminal_ttl_seconds must be positive")
        if consumed_ttl_seconds <= 0:
            raise ValueError("consumed_ttl_seconds must be positive")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._terminal_ttl_seconds = float(terminal_ttl_seconds)
        self._consumed_ttl_seconds = float(consumed_ttl_seconds)
        self._max_entries = int(max_entries)
        self._clock = clock
        self._entries: dict[str, dict[str, Any]] = {}
        self._lock = RLock()

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def __len__(self) -> int:
        with self._lock:
            self._prune_locked(self._clock())
            return len(self._entries)

    @staticmethod
    def _public_operation(entry: Mapping[str, Any]) -> dict[str, Any]:
        return {str(key): value for key, value in entry.items() if not str(key).startswith("_")}

    @staticmethod
    def _is_terminal(entry: Mapping[str, Any]) -> bool:
        return str(entry.get("status") or "").strip().lower() in _TERMINAL_STATUSES

    def _terminal_expired(self, entry: Mapping[str, Any], now: float) -> bool:
        if not self._is_terminal(entry):
            return False
        consumed_at = entry.get("_consumed_monotonic")
        if isinstance(consumed_at, (int, float)):
            return now - float(consumed_at) >= self._consumed_ttl_seconds
        completed_at = entry.get("_completed_monotonic")
        if not isinstance(completed_at, (int, float)):
            return False
        return now - float(completed_at) >= self._terminal_ttl_seconds

    def _prune_locked(self, now: float) -> None:
        expired = [
            operation_id
            for operation_id, entry in self._entries.items()
            if self._terminal_expired(entry, now)
        ]
        for operation_id in expired:
            self._entries.pop(operation_id, None)

    def _evict_oldest_terminal_locked(self) -> bool:
        terminal_entries = [
            (operation_id, entry)
            for operation_id, entry in self._entries.items()
            if self._is_terminal(entry)
        ]
        if not terminal_entries:
            return False
        operation_id, _entry = min(
            terminal_entries,
            key=lambda item: float(
                item[1].get("_consumed_monotonic")
                or item[1].get("_completed_monotonic")
                or item[1].get("_created_monotonic")
                or 0.0
            ),
        )
        self._entries.pop(operation_id, None)
        return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __setitem__(self, operation_id: str, operation: Mapping[str, Any]) -> None:
        entry = dict(operation)
        entry.setdefault("operation_id", str(operation_id))
        self.register(entry)

    def register(
        self,
        operation: Mapping[str, Any],
        *,
        scope: AssetsBackgroundOperationScope | None = None,
    ) -> dict[str, Any]:
        operation_id = str(operation.get("operation_id") or "").strip()
        if not operation_id:
            raise ValueError("operation_id is required")
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            while len(self._entries) >= self._max_entries and self._evict_oldest_terminal_locked():
                pass
            if len(self._entries) >= self._max_entries:
                raise AssetsBackgroundOperationCapacityError(
                    f"Assets background operation capacity reached ({self._max_entries} running operations)"
                )
            entry = dict(operation)
            entry["_created_monotonic"] = now

            entry["_scope"] = scope or AssetsBackgroundOperationScope.build()
            self._entries[operation_id] = entry
            return self._public_operation(entry)

    def lookup(
        self,
        operation_id: Any,
        *,
        scope: AssetsBackgroundOperationScope | None = None,
    ) -> AssetsBackgroundOperationLookup | dict[str, Any] | None:
        normalized_id = str(operation_id or "").strip()
        with self._lock:
            self._prune_locked(self._clock())
            entry = self._entries.get(normalized_id)
            if scope is None:
                return self._public_operation(entry) if entry is not None else None
            if entry is None:
                return AssetsBackgroundOperationLookup(operation=None, reason="not_found")
            if entry.get("_scope") != scope:
                return AssetsBackgroundOperationLookup(operation=None, reason="scope_mismatch")
            return AssetsBackgroundOperationLookup(operation=self._public_operation(entry), reason="found")

    def mark_terminal(
        self,
        operation_id: Any,
        *,
        status: str,
        result: Mapping[str, Any],
        completed_at: float,
    ) -> dict[str, Any]:
        normalized_id = str(operation_id or "").strip()
        with self._lock:
            entry = self._entries.get(normalized_id)
            if entry is None:
                raise LookupError(f"Assets background operation not found: {normalized_id}")
            entry.update(
                {
                    "status": str(status),
                    "result": dict(result),
                    "completed_at": float(completed_at),
                    "_completed_monotonic": self._clock(),
                }
            )
            return self._public_operation(entry)

    def consume_terminal(
        self,
        operation_id: Any,
        *,
        scope: AssetsBackgroundOperationScope | None = None,
    ) -> bool:
        normalized_id = str(operation_id or "").strip()
        requested_scope = scope or AssetsBackgroundOperationScope.build()
        with self._lock:
            self._prune_locked(self._clock())
            entry = self._entries.get(normalized_id)
            if entry is None or entry.get("_scope") != requested_scope or not self._is_terminal(entry):
                return False
            entry.setdefault("_consumed_monotonic", self._clock())
            return True


_ASSETS_BACKGROUND_OPERATION_REGISTRY = AssetsBackgroundOperationRegistry()


def get_assets_background_operation_registry() -> AssetsBackgroundOperationRegistry:
    return _ASSETS_BACKGROUND_OPERATION_REGISTRY


__all__ = [

    "AssetsBackgroundOperationLookup",
    "AssetsBackgroundOperationScope",
    "AssetsBackgroundOperationCapacityError",
    "AssetsBackgroundOperationRegistry",
    "DEFAULT_ASSETS_BACKGROUND_CONSUMED_TTL_SECONDS",
    "DEFAULT_ASSETS_BACKGROUND_MAX_ENTRIES",
    "DEFAULT_ASSETS_BACKGROUND_TERMINAL_TTL_SECONDS",
    "get_assets_background_operation_registry",
]
