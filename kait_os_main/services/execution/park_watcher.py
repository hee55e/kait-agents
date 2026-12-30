"""Server-side park watcher: the reason a park can wake up on its own.

A park whose resumer is a person has **no evidence producer at all**. Nothing in
the system observes that the owner finally moved, so the wait would sit there
until something else noticed -- which is exactly the zombie the park core exists
to prevent. This module is that missing observer.

It is deliberately thin. It does not decide whether a park is legitimate, whether
the journal cut is exact, or whether the wait was already consumed: the park
spine (:mod:`kait_os_main.services.execution.park_evidence`) already owns every
one of those judgments, and it re-validates them on each settlement attempt. The
watcher's only job is to turn an external observation into one of two verdicts
and hand it to that spine. When the spine refuses -- because the park was already
settled, stopped, or replaced -- the watcher logs it and moves on. Restating those
checks here would create a second, weaker copy that could drift.

Two responsibilities, both bounded by the deadline:

* **condition met** -- the watched state changed, so report ``condition_met``.
* **deadline passed** -- report ``timed_out``. This is a legitimate outcome, not
  a failure: the successor resumes and decides what to do next.

Abuse control is logging plus the deadline, by owner decision. There is no
approval gate and no surface restriction: autonomy is the point, so every park
that is admitted is watched, and every observation and settlement is logged.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kait_os_main.core.execution.park_wait import (
    PARK_VERDICT_CONDITION_MET,
    PARK_VERDICT_TIMED_OUT,
    PARK_WATCHER_PRODUCER,
    ParkVerificationRequired,
    ParkWait,
    ParkWatchContext,
    get_park_kind,
    get_watch_source,
    registered_park_kinds,
)

# Re-exported for callers that already import the observation contract from this
# module. The implementation moved to its own watch source, but the name a
# caller uses to describe *an observation* did not change.
from kait_os_main.db_models.execution_event_journal import ExecutionEventJournal
from kait_os_main.db_models.execution_state import ExecutionState
from kait_os_main.services.execution.restart_recovery_classification import (
    ExecutionRecoveryDisposition,
)

# One pass never examines more than this many parks. The watcher must stay a
# background citizen: a large backlog is worked down over several passes rather
# than in one long hold on the database.
PARK_WATCH_SCAN_LIMIT = 50
PARK_WATCH_HTTP_TIMEOUT_SECONDS = 5.0
# The loop wakes at least this often so a 1s watch is honoured, but a pass is
# cheap when nothing is due.
PARK_WATCH_TICK_SECONDS = 1.0
PARK_WATCH_MAX_TICK_SECONDS = 60.0

_MISSING = object()


async def _default_fetch_json(url: str) -> object:
    import httpx

    async with httpx.AsyncClient(timeout=PARK_WATCH_HTTP_TIMEOUT_SECONDS) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


@dataclass
class _WatchState:
    """Per-wait scheduling memory. Losing it only means one early re-poll."""

    next_due: float = 0.0
    # The last observation detail reported for this wait. Polling is silent by
    # default, so this is what makes a failing fetch visible without writing one
    # log line per tick for the whole deadline.
    last_detail: str = ""


@dataclass
class ParkWatcher:
    """Bounded background observer for every admitted park.

    ``fetch_json`` and ``settle`` are injectable so the loop can be exercised
    without a network or a real database.
    """

    logger: Any
    session_factory: Callable[..., Any] | None = None
    fetch_json: Callable[[str], Awaitable[object]] = _default_fetch_json
    # A saved-login observation, for watch sources that read a browser rather
    # than a URL. Injected for the same reason as ``fetch_json``: the watcher
    # must not import the browser services, and a test must be able to
    # substitute it. ``None`` means "this process cannot observe a browser",
    # which a browser-shaped source reports honestly instead of guessing.
    observe_login: Callable[..., Awaitable[object]] | None = None
    settle: Callable[..., Awaitable[UUID]] | None = None
    scan_limit: int = PARK_WATCH_SCAN_LIMIT
    _due: dict[str, _WatchState] = field(default_factory=dict)

    async def _resolve_session_factory(self):
        if self.session_factory is not None:
            return self.session_factory
        from kait_os_main.db_models.database import AsyncSessionLocal

        return AsyncSessionLocal

    async def _resolve_settle(self):
        if self.settle is not None:
            return self.settle
        from kait_os_main.services.execution.park_evidence import commit_park_evidence

        return commit_park_evidence

    async def _parked_sources(self) -> list[tuple[UUID, UUID, UUID, str]]:
        """Parked executions and their scope, newest first.

        Only the scope is read here; every legitimacy judgment is left to the
        spine at settlement time.
        """
        session_factory = await self._resolve_session_factory()
        async with session_factory() as db:
            rows = (
                await db.execute(
                    select(
                        ExecutionState.execution_id,
                        ExecutionState.user_id,
                        ExecutionState.session_id,
                        ExecutionState.ai_instance_id,
                    )
                    .where(
                        ExecutionState.status == "interrupted",
                        ExecutionState.recovery_disposition
                        == ExecutionRecoveryDisposition.RECURSION_HITL_PARKED,
                    )
                    .order_by(ExecutionState.updated_at.desc())
                    .limit(self.scan_limit)
                )
            ).all()
        return [
            (row[0], row[1], row[2], str(row[3] or ""))
            for row in rows
            if row[1] is not None and row[2] is not None
        ]

    async def _latest_wait_row(self, execution_id: UUID, wait_event: str):
        session_factory = await self._resolve_session_factory()
        async with session_factory() as db:
            return await db.scalar(
                select(ExecutionEventJournal)
                .where(
                    ExecutionEventJournal.execution_id == execution_id,
                    ExecutionEventJournal.event_type == wait_event,
                )
                .order_by(ExecutionEventJournal.seq.desc())
                .limit(1)
            )

    async def _restore_wait(self, execution_id: UUID, wait_row) -> ParkWait | None:
        """Rebuild the admitted wait from its own journal payload.

        Every refusal here is logged. Returning ``None`` silently made a watched
        park look like a park with nothing to watch: ``_consider`` skipped it
        before any fetch, so the park could never wake and nothing said why. A
        payload that does not round-trip is a real defect, not a quiet race.
        """
        data = (wait_row.payload or {}).get("data") if isinstance(wait_row.payload, dict) else None
        if not isinstance(data, Mapping):
            self.logger.info(
                "park_watch_skip execution_id=%s reason=%s",
                execution_id,
                "wait payload is not a mapping",
            )
            return None
        kind_name = data.get("kind")
        try:
            kind = get_park_kind(kind_name)
        except ParkVerificationRequired as exc:
            self.logger.info(
                "park_watch_skip execution_id=%s kind=%s reason=%s",
                execution_id,
                kind_name,
                exc,
            )
            return None
        try:
            return kind.wait_from_binding(data, source_execution_id=execution_id)
        except ParkVerificationRequired as exc:
            # Loud on purpose: this is the failure that left every watched park
            # unable to wake while the watcher reported nothing at all.
            self.logger.error(
                "park_watch_unrestorable execution_id=%s kind=%s reason=%s",
                execution_id,
                kind_name,
                exc,
            )
            return None

    async def watch_once(self, *, now: float | None = None) -> int:
        """One bounded pass. Returns how many parks were settled."""
        now = time.monotonic() if now is None else now
        settle = await self._resolve_settle()
        settled = 0
        sources = await self._parked_sources()
        # Scheduling state is keyed by wait_id, so the live set must be too.
        # Pruning against execution_id silently dropped every entry each pass,
        # which made the configured interval unobservable.
        live_waits: set[str] = set()
        for execution_id, user_id, session_id, _ai in sources:
            try:
                settled += await self._consider(
                    execution_id=execution_id,
                    owner_user_id=user_id,
                    session_id=session_id,
                    now=now,
                    settle=settle,
                    live_waits=live_waits,
                )
            except ParkVerificationRequired as exc:
                # The spine refused: already settled, stopped, or replaced. That
                # is a normal race with the owner or another producer, not a fault.
                self.logger.info(
                    "park_watch_skip execution_id=%s reason=%s", execution_id, exc
                )
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.error(
                    "park_watch_failed execution_id=%s type=%s",
                    execution_id,
                    type(exc).__name__,
                )
        # Forget scheduling state for waits that are no longer parked.
        for key in list(self._due):
            if key not in live_waits:
                self._due.pop(key, None)
        return settled

    async def _consider(
        self,
        *,
        execution_id: UUID,
        owner_user_id: UUID,
        session_id: UUID,
        now: float,
        settle,
        live_waits: set[str],
    ) -> int:
        kind_names = registered_park_kinds()
        for kind_name in kind_names:
            kind = get_park_kind(kind_name)
            wait_row = await self._latest_wait_row(execution_id, kind.vocabulary.wait_event)
            if wait_row is None:
                continue
            wait = await self._restore_wait(execution_id, wait_row)
            if wait is None:
                continue
            if not wait.allows_producer(PARK_WATCHER_PRODUCER):
                continue
            key = str(wait.wait_id)
            live_waits.add(key)
            state = self._due.setdefault(key, _WatchState())
            if state.next_due > now:
                continue
            interval = (
                wait.watch.interval_seconds
                if wait.watch is not None
                else PARK_WATCH_TICK_SECONDS
            )
            state.next_due = now + interval

            verdict, evidence = await self._decide(wait)
            if verdict is None:
                # Report only when the observation changes: an unreachable watch
                # used to poll silently until the deadline, so nobody could tell
                # a condition that had not moved yet from one that was never
                # observable at all.
                detail = str(evidence.get("detail"))
                if detail != state.last_detail:
                    state.last_detail = detail
                    self.logger.info(
                        "park_watch_observing execution_id=%s wait_id=%s detail=%s",
                        execution_id,
                        wait.wait_id,
                        detail,
                    )
                continue
            self.logger.info(
                "park_watch_settle execution_id=%s wait_id=%s kind=%s verdict=%s producer=%s detail=%s",
                execution_id,
                wait.wait_id,
                wait.kind,
                verdict,
                PARK_WATCHER_PRODUCER,
                evidence.get("detail"),
            )
            await settle(
                wait,
                verdict=verdict,
                producer=PARK_WATCHER_PRODUCER,
                turn_id=wait_row.turn_id,
                owner_user_id=owner_user_id,
                session_id=session_id,
                evidence=evidence,
            )
            return 1
        return 0

    async def _decide(self, wait: ParkWait) -> tuple[str | None, dict]:
        """The verdict this observation supports, or ``None`` to keep waiting.

        The condition is checked before the deadline so a change that happened
        just before expiry is reported as what it was, not as a timeout.

        Which source observes the condition is the registry's answer, not this
        method's: the watcher used to hard-code one HTTP fetch, so a condition
        that was not an http_json URL could not be watched at all even though the
        park spine already admitted it.
        """
        detail = "no_condition"
        if wait.watch is not None:
            try:
                source = get_watch_source(wait.watch.kind)
                observation = await source.observe(wait.watch, self._watch_context(wait))
            except Exception as exc:
                # An unreachable condition is not evidence of anything, so it must
                # not settle the park -- but it must not swallow the deadline
                # either. Returning here would leave the park waiting forever on
                # a watch that can never succeed, which is the zombie this whole
                # design exists to prevent.
                detail = f"fetch_failed:{type(exc).__name__}"
            else:
                if observation.met:
                    return PARK_VERDICT_CONDITION_MET, {"detail": observation.detail}
                detail = observation.detail
        if wait.deadline_at is not None and datetime.now(UTC) >= wait.deadline_at:
            return PARK_VERDICT_TIMED_OUT, {"detail": f"deadline_passed:{detail}"}
        return None, {"detail": detail}

    def _watch_context(self, wait: ParkWait) -> ParkWatchContext:
        """The capabilities a source may use for this wait.

        Injected rather than imported so the park core never depends on an HTTP
        client or on the browser services, and so a test can substitute either.
        """
        return ParkWatchContext(
            fetch_json=self.fetch_json,
            observe_login=self.observe_login,
            subject=dict(wait.subject),
        )

    async def run(self, *, tick_seconds: float = PARK_WATCH_TICK_SECONDS) -> None:
        """Forever loop, one bounded pass per tick."""
        tick = max(min(tick_seconds, PARK_WATCH_MAX_TICK_SECONDS), 0.1)
        while True:
            await asyncio.sleep(tick)
            try:
                await self.watch_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.error("park_watch_pass_failed type=%s", type(exc).__name__)
