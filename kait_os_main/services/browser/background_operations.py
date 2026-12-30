from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, Literal


DEFAULT_BROWSER_BACKGROUND_TERMINAL_TTL_SECONDS = 15 * 60.0
DEFAULT_BROWSER_BACKGROUND_CONSUMED_TTL_SECONDS = 60.0
DEFAULT_BROWSER_BACKGROUND_MAX_ENTRIES = 32

_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled"})


def _normalize_scope_value(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


@dataclass(frozen=True, slots=True)
class BrowserBackgroundOperationScope:
    """Exact authority scope for process-local browser background detail."""

    user_id: str | None
    owner_profile_id: str | None
    bound_ai_id: str | None

    @classmethod
    def build(
        cls,
        *,
        user_id: Any = None,
        owner_profile_id: Any = None,
        bound_ai_id: Any = None,
    ) -> "BrowserBackgroundOperationScope":
        return cls(
            user_id=_normalize_scope_value(user_id),
            owner_profile_id=_normalize_scope_value(owner_profile_id),
            bound_ai_id=_normalize_scope_value(bound_ai_id),
        )


@dataclass(frozen=True, slots=True)
class BrowserBackgroundOperationLookup:
    operation: dict[str, Any] | None
    reason: Literal["found", "not_found", "scope_mismatch"]


class BrowserBackgroundOperationCapacityError(RuntimeError):
    """Raised when all bounded registry slots are occupied by running work."""


class BrowserBackgroundOperationRegistry:
    """Bounded process-local detail cache for browser background operations.

    The execution-event journal remains the durable owner of the compact terminal
    fact. This registry only keeps manual-inspection detail for a bounded period.
    Running operations are never evicted. Reading a terminal result starts a fixed
    grace window so retries remain possible without retaining large results forever.
    """

    def __init__(
        self,
        *,
        terminal_ttl_seconds: float = DEFAULT_BROWSER_BACKGROUND_TERMINAL_TTL_SECONDS,
        consumed_ttl_seconds: float = DEFAULT_BROWSER_BACKGROUND_CONSUMED_TTL_SECONDS,
        max_entries: int = DEFAULT_BROWSER_BACKGROUND_MAX_ENTRIES,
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
        public = {str(key): value for key, value in entry.items() if not str(key).startswith("_")}
        public["terminal_result_consumed"] = "_consumed_monotonic" in entry
        return public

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

    def prune(self) -> None:
        with self._lock:
            self._prune_locked(self._clock())

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def register(
        self,
        operation: Mapping[str, Any],
        *,
        scope: BrowserBackgroundOperationScope,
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
                raise BrowserBackgroundOperationCapacityError(
                    f"Browser background operation capacity reached ({self._max_entries} running operations)"
                )
            entry = dict(operation)
            entry["_scope"] = scope
            entry["_created_monotonic"] = now
            self._entries[operation_id] = entry
            return self._public_operation(entry)

    def lookup(
        self,
        operation_id: Any,
        *,
        scope: BrowserBackgroundOperationScope,
    ) -> BrowserBackgroundOperationLookup:
        normalized_id = str(operation_id or "").strip()
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            entry = self._entries.get(normalized_id)
            if entry is None:
                return BrowserBackgroundOperationLookup(operation=None, reason="not_found")
            if entry.get("_scope") != scope:
                return BrowserBackgroundOperationLookup(operation=None, reason="scope_mismatch")
            return BrowserBackgroundOperationLookup(operation=self._public_operation(entry), reason="found")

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
                raise LookupError(f"Browser background operation not found: {normalized_id}")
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
        scope: BrowserBackgroundOperationScope,
    ) -> bool:
        normalized_id = str(operation_id or "").strip()
        with self._lock:
            self._prune_locked(self._clock())
            entry = self._entries.get(normalized_id)
            if entry is None or entry.get("_scope") != scope or not self._is_terminal(entry):
                return False
            entry.setdefault("_consumed_monotonic", self._clock())
            return True

    def retention_metadata(self, operation: Mapping[str, Any] | None = None) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "detail_store": "backend_process_memory",
            "durable_terminal_owner": "execution_event_journal.result_summary",
            "restart_survives": False,
            "max_entries": self._max_entries,
            "terminal_ttl_seconds": int(self._terminal_ttl_seconds),
            "post_read_grace_seconds": int(self._consumed_ttl_seconds),
            "consume_policy": "first_terminal_get_state_starts_fixed_grace_window",
        }
        if operation is not None:
            metadata["terminal_result_consumed"] = bool(operation.get("terminal_result_consumed"))
        return metadata


__all__ = [
    "BrowserBackgroundOperationCapacityError",
    "BrowserBackgroundOperationLookup",
    "BrowserBackgroundOperationRegistry",
    "BrowserBackgroundOperationScope",
    "DEFAULT_BROWSER_BACKGROUND_CONSUMED_TTL_SECONDS",
    "DEFAULT_BROWSER_BACKGROUND_MAX_ENTRIES",
    "DEFAULT_BROWSER_BACKGROUND_TERMINAL_TTL_SECONDS",
]
