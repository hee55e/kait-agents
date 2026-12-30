from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from threading import RLock
from typing import Any

from kait_os_main.contracts.browser import (
    BrowserSnapshotContract,
    BrowserSnapshotRef,
    BrowserSubscriptionStaleError,
    BrowserTargetIdentity,
)

_REF_LEDGER_LIMIT = 5000
_ROLE_REF_ID = re.compile(r"e(\d+)")


@dataclass(frozen=True, slots=True)
class BrowserRuntimeSnapshotCacheEntry:
    scope_key: str
    snapshot: BrowserSnapshotContract


@dataclass(slots=True)
class BrowserRuntimeRefLedger:
    """Snapshot ref ids shown in one browser session: one id names one element.

    ``role_floor``/``semantic_issued`` remember every id ever shown so a new element
    never receives an old id; the two maps are bounded and only let an element keep
    its id (and an older ref keep resolving to that exact element token).
    """

    scope_key: str
    ref_ids_by_token: OrderedDict[str, str] = field(default_factory=OrderedDict)
    hints_by_ref: OrderedDict[str, BrowserSnapshotRef] = field(default_factory=OrderedDict)
    role_floor: int = 0
    semantic_issued: set[str] = field(default_factory=set)


@dataclass(slots=True)
class BrowserRuntimeMutableStateEntry:
    scope_key: str
    tables: dict[str, Any] = field(default_factory=dict)


def build_browser_runtime_scope_key(session: Any, browser_session_id: str) -> str:
    """Build the canonical process-local browser runtime state scope key."""

    user_id = str(getattr(session, "user_id", "") or "")
    owner_profile_id = str(getattr(session, "owner_profile_id", "") or "")
    bound_ai_id = str(getattr(session, "bound_ai_id", "") or "")
    browser_workspace_id = str(getattr(session, "browser_workspace_id", "") or "")
    created_at_value = getattr(session, "created_at", "")
    created_at = (
        created_at_value.isoformat()
        if hasattr(created_at_value, "isoformat")
        else str(created_at_value or "")
    )
    return "|".join(
        (
            browser_session_id,
            f"user:{user_id}",
            f"owner:{owner_profile_id}",
            f"bound:{bound_ai_id}",
            f"workspace:{browser_workspace_id}",
            f"created:{created_at}",
        )
    )


class BrowserRuntimeMutationLaneLease:
    """One ordered mutation-lane ticket.

    The authority may return a timeout result while a cancellation-resistant
    adapter task is still finishing. ``hold_until`` keeps this ticket closed to
    following mutations until that task is terminal, without blocking the caller
    indefinitely or introducing a second adapter-side mutex.
    """

    def __init__(self, gate: asyncio.Future[None], release: Any) -> None:
        self._gate = gate
        self._release = release
        self._closed = False
        self._released = False
        self._pending: set[asyncio.Task[Any]] = set()

    def hold_until(self, task: asyncio.Task[Any]) -> None:
        if self._released or task.done():
            return
        self._pending.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._pending.discard(task)
        self._maybe_release()

    def close(self) -> None:
        self._closed = True
        self._maybe_release()

    def _maybe_release(self) -> None:
        if self._released or not self._closed or self._pending:
            return
        self._released = True
        self._release(self._gate)


def _identity_field_value(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return value


def _identity_change_reason(
    expected: BrowserTargetIdentity | None,
    current: BrowserTargetIdentity | None,
) -> str | None:
    """Return the first comparable identity disagreement.

    Missing target/url fields and epoch ``0`` are unknown rather than evidence of
    staleness. Browser-Use assigns positive session-local generations, allowing a
    close/reappearance of the same raw target id to invalidate old refs.
    """

    if expected is None or current is None:
        return None
    for field in ("target_id", "url"):
        expected_value = _identity_field_value(getattr(expected, field))
        current_value = _identity_field_value(getattr(current, field))
        if expected_value is not None and current_value is not None and expected_value != current_value:
            return "target_or_url_changed"
    expected_epoch = int(getattr(expected, "epoch", 0) or 0)
    current_epoch = int(getattr(current, "epoch", 0) or 0)
    if expected_epoch > 0 and current_epoch > 0 and expected_epoch != current_epoch:
        return "target_generation_changed"
    return None


class BrowserRuntimeStateStore:
    """Process-local browser runtime state cache.

    Snapshot refs are request/scope-sensitive. Mutable runtime control-plane
    tables (network routes, recordings) are also scope keyed so adapters do not
    lose state when a viewport session object is rehydrated between tool calls.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._snapshots: dict[str, BrowserRuntimeSnapshotCacheEntry] = {}
        self._mutable: dict[str, BrowserRuntimeMutableStateEntry] = {}
        self._mutation_lane_tails: dict[tuple[int, str, str], asyncio.Future[None]] = {}
        self._ref_ledgers: dict[str, BrowserRuntimeRefLedger] = {}
        self._ref_mint_locks: dict[tuple[int, str], asyncio.Lock] = {}

    def remember_snapshot(self, scope_key: str, snapshot: BrowserSnapshotContract) -> None:
        with self._lock:
            self._snapshots[snapshot.browser_session_id] = BrowserRuntimeSnapshotCacheEntry(
                scope_key=scope_key,
                snapshot=snapshot,
            )

    def ref_mint_lock(self, browser_session_id: str) -> asyncio.Lock:
        """Serialize read-ledger → capture → record so concurrent snapshots never mint one id twice."""
        key = (id(asyncio.get_running_loop()), browser_session_id)
        with self._lock:
            lock = self._ref_mint_locks.get(key)
            if lock is None:
                lock = self._ref_mint_locks[key] = asyncio.Lock()
            return lock

    def ref_ledger_options(self, browser_session_id: str, scope_key: str) -> tuple[tuple[tuple[str, str], ...], frozenset[str]]:
        """The (element_token, ref_id) pairs and issued ids a full snapshot must honor."""
        with self._lock:
            ledger = self._ref_ledgers.get(browser_session_id)
            if ledger is None or ledger.scope_key != scope_key:
                return (), frozenset()
            issued = set(ledger.semantic_issued)
            if ledger.role_floor:
                # Role ids are numbered; the highest one shown is all a new id must exceed.
                issued.add(f"e{ledger.role_floor}")
            return tuple(ledger.ref_ids_by_token.items()), frozenset(issued)

    def record_snapshot_refs(self, scope_key: str, snapshot: BrowserSnapshotContract) -> None:
        """Record every ref a full snapshot showed, even one whose cache adoption is deferred."""
        if snapshot.root_ref is not None:
            return
        with self._lock:
            ledger = self._ref_ledgers.get(snapshot.browser_session_id)
            if ledger is None or ledger.scope_key != scope_key:
                ledger = self._ref_ledgers[snapshot.browser_session_id] = BrowserRuntimeRefLedger(scope_key=scope_key)
            for ref_id, hint in snapshot.refs.items():
                role_id = _ROLE_REF_ID.fullmatch(ref_id)
                if role_id is not None:
                    ledger.role_floor = max(ledger.role_floor, int(role_id.group(1)))
                else:
                    ledger.semantic_issued.add(ref_id)
                ledger.hints_by_ref[ref_id] = hint
                ledger.hints_by_ref.move_to_end(ref_id)
                if hint.element_token:
                    ledger.ref_ids_by_token[hint.element_token] = ref_id
                    ledger.ref_ids_by_token.move_to_end(hint.element_token)
            for table in (ledger.hints_by_ref, ledger.ref_ids_by_token):
                while len(table) > _REF_LEDGER_LIMIT:
                    table.popitem(last=False)

    def get_ledger_ref_hint(self, browser_session_id: str, scope_key: str, ref_id: str) -> BrowserSnapshotRef | None:
        """A ref shown by an earlier snapshot of this session; only exact element tokens qualify."""
        with self._lock:
            ledger = self._ref_ledgers.get(browser_session_id)
            if ledger is None or ledger.scope_key != scope_key:
                return None
            hint = ledger.hints_by_ref.get(ref_id)
            return hint if hint is not None and hint.element_token else None

    def get_snapshot(self, browser_session_id: str, scope_key: str) -> BrowserSnapshotContract | None:
        with self._lock:
            cached = self._snapshots.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                return None
            return cached.snapshot

    def get_snapshot_or_raise(
        self,
        browser_session_id: str,
        scope_key: str,
        *,
        current_identity: BrowserTargetIdentity | None = None,
    ) -> BrowserSnapshotContract:
        with self._lock:
            cached = self._snapshots.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                raise LookupError(
                    f"No cached snapshot found for browser session '{browser_session_id}'. Run browser.snapshot first before using ref-based act."
                )
            snapshot = cached.snapshot
        expected_identity = snapshot.target_identity
        stale_reason = _identity_change_reason(expected_identity, current_identity)
        if stale_reason is not None:
            raise BrowserSubscriptionStaleError(
                browser_session_id=browser_session_id,
                expected=expected_identity,
                current=current_identity,
                reason=stale_reason,
            )
        return snapshot

    def has_table(self, browser_session_id: str, scope_key: str, table_key: str) -> bool:
        with self._lock:
            cached = self._mutable.get(browser_session_id)
            return bool(cached is not None and cached.scope_key == scope_key and table_key in cached.tables)

    def get_table(self, browser_session_id: str, scope_key: str, table_key: str, default: Any) -> Any:
        with self._lock:
            cached = self._mutable.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                return deepcopy(default)
            return deepcopy(cached.tables.get(table_key, default))

    def set_table(self, browser_session_id: str, scope_key: str, table_key: str, value: Any) -> None:
        with self._lock:
            cached = self._mutable.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                cached = BrowserRuntimeMutableStateEntry(scope_key=scope_key)
                self._mutable[browser_session_id] = cached
            cached.tables[table_key] = deepcopy(value)

    async def acquire_mutation_lane(
        self,
        browser_session_id: str,
        scope_key: str,
    ) -> BrowserRuntimeMutationLaneLease:
        """Acquire the exact runtime's FIFO mutation lane for the current loop."""

        loop = asyncio.get_running_loop()
        lane_key = (id(loop), browser_session_id, scope_key)
        gate: asyncio.Future[None] = loop.create_future()
        with self._lock:
            predecessor = self._mutation_lane_tails.get(lane_key)
            self._mutation_lane_tails[lane_key] = gate
        if predecessor is not None:
            try:
                await asyncio.shield(predecessor)
            except BaseException:
                # A canceled waiter must not release its own gate before its
                # predecessor finishes, otherwise a later ticket can bypass an
                # active mutation. Pass the baton only when the predecessor is
                # terminal; add_done_callback is race-safe for an already-done
                # future and schedules the release on the owning event loop.
                predecessor.add_done_callback(
                    lambda _completed: self._release_mutation_lane(lane_key, gate)
                )
                raise
        return BrowserRuntimeMutationLaneLease(
            gate,
            lambda completed_gate: self._release_mutation_lane(lane_key, completed_gate),
        )

    def _release_mutation_lane(
        self,
        lane_key: tuple[int, str, str],
        gate: asyncio.Future[None],
    ) -> None:
        if not gate.done():
            gate.set_result(None)
        with self._lock:
            if self._mutation_lane_tails.get(lane_key) is gate:
                self._mutation_lane_tails.pop(lane_key, None)

    @staticmethod
    def _normalize_target_ids(target_ids: Any) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_target_id in target_ids or ():
            target_id = str(raw_target_id or "").strip()
            if not target_id or target_id in seen:
                continue
            seen.add(target_id)
            normalized.append(target_id)
        return normalized

    def reconcile_target_presence(
        self,
        browser_session_id: str,
        scope_key: str,
        target_ids: Any,
        *,
        complete: bool = True,
    ) -> dict[str, int]:
        """Reconcile one successful Browser-Use target enumeration.

        Positive generations are allocated monotonically per browser-session scope.
        Only a complete enumeration retires targets that disappeared; incomplete or
        failed probes may observe present targets but cannot create false absence.
        """

        observed = self._normalize_target_ids(target_ids)
        with self._lock:
            cached = self._mutable.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                cached = BrowserRuntimeMutableStateEntry(scope_key=scope_key)
                self._mutable[browser_session_id] = cached
            lifecycle = cached.tables.get("target_lifecycle")
            if not isinstance(lifecycle, dict):
                lifecycle = {"next_generation": 1, "targets": {}}
                cached.tables["target_lifecycle"] = lifecycle
            targets = lifecycle.get("targets")
            if not isinstance(targets, dict):
                targets = {}
                lifecycle["targets"] = targets
            next_generation = max(1, int(lifecycle.get("next_generation") or 1))
            result: dict[str, int] = {}
            observed_set = set(observed)
            for target_id in observed:
                entry = targets.get(target_id)
                if not isinstance(entry, dict) or not bool(entry.get("present")):
                    entry = {"generation": next_generation, "present": True}
                    targets[target_id] = entry
                    next_generation += 1
                else:
                    entry["present"] = True
                result[target_id] = int(entry["generation"])
            if complete:
                for target_id, entry in targets.items():
                    if target_id not in observed_set and isinstance(entry, dict):
                        entry["present"] = False
            lifecycle["next_generation"] = next_generation
            return result

    def observe_target_present(
        self,
        browser_session_id: str,
        scope_key: str,
        target_id: str,
    ) -> int:
        normalized = self._normalize_target_ids((target_id,))
        if not normalized:
            raise ValueError("target_id is required")
        return self.reconcile_target_presence(
            browser_session_id,
            scope_key,
            normalized,
            complete=False,
        )[normalized[0]]

    def get_target_generation(
        self,
        browser_session_id: str,
        scope_key: str,
        target_id: str,
        *,
        include_retired: bool = False,
    ) -> int | None:
        normalized_target_id = str(target_id or "").strip()
        if not normalized_target_id:
            return None
        with self._lock:
            cached = self._mutable.get(browser_session_id)
            if cached is None or cached.scope_key != scope_key:
                return None
            lifecycle = cached.tables.get("target_lifecycle")
            targets = lifecycle.get("targets") if isinstance(lifecycle, dict) else None
            entry = targets.get(normalized_target_id) if isinstance(targets, dict) else None
            if not isinstance(entry, dict):
                return None
            if not include_retired and not bool(entry.get("present")):
                return None
            generation = int(entry.get("generation") or 0)
            return generation if generation > 0 else None

    def clear_snapshot(self, browser_session_id: str) -> None:
        with self._lock:
            self._snapshots.pop(browser_session_id, None)

    def clear_runtime_state(self, browser_session_id: str) -> None:
        with self._lock:
            self._snapshots.pop(browser_session_id, None)
            self._mutable.pop(browser_session_id, None)
            self._ref_ledgers.pop(browser_session_id, None)
            for lock_key, lock in tuple(self._ref_mint_locks.items()):
                if lock_key[1] == browser_session_id and not lock.locked():
                    self._ref_mint_locks.pop(lock_key, None)
            # Active lane gates remain until their authority lease closes (or a
            # cancellation-resistant adapter task terminates). Completed tails are
            # removed by _release_mutation_lane; no new global lock registry exists.
            for lane_key, gate in tuple(self._mutation_lane_tails.items()):
                if lane_key[1] == browser_session_id and gate.done():
                    self._mutation_lane_tails.pop(lane_key, None)


@lru_cache(maxsize=1)
def get_browser_runtime_state_store() -> BrowserRuntimeStateStore:
    return BrowserRuntimeStateStore()
