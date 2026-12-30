"""Browser control subscription lifecycle tracker.

Single responsibility: own the *session-level* "an AI is controlling this
browser as a tool" subscription lifecycle and announce its transitions
(``open`` / ``closed``) as :class:`BrowserControlSubscriptionUpdate` events.

Why this exists (and why it is separate from the per-action presence projector):
per-action ``BrowserControlPresenceUpdate`` events flip controlling->released on
*every* action, so a surface that keys off them flickers between actions. The
subscription is the stable envelope around a control burst — it opens on the
first AI control action and closes when the AI goes idle past the lease TTL, is
taken over, or the session ends. It is backend-authoritative: consumers render
it verbatim and never infer the lifecycle from timers or heuristics.

Design:
- ``_SubscriptionCore`` is a pure, clock-injected state machine returning the
  events to emit (paired with their routing identity). It is fully unit-testable
  without asyncio or sleeps.
- ``BrowserControlSubscriptionTracker`` is a thin async driver that pushes those
  events through the viewport session stream and keeps a *single* re-armed timer
  aimed at the earliest idle deadline, so idle-close fires in real time without
  per-session tasks or a polling loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from kait_os_main.contracts.browser import BrowserControlSubscriptionUpdate
from kait_os_main.contracts.browser.occupancy import DEFAULT_BROWSER_SESSION_LEASE_TTL_SECONDS

logger = logging.getLogger(__name__)


def resolve_browser_control_lease_ttl_seconds() -> int:
    """Lease/idle TTL for a control subscription (SSOT: same env + contract default the occupancy lease uses)."""
    raw = os.environ.get("KAIT_BROWSER_SESSION_LEASE_TTL_SECONDS")
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_BROWSER_SESSION_LEASE_TTL_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_BROWSER_SESSION_LEASE_TTL_SECONDS
    return max(1, value)


@dataclass(frozen=True, slots=True, kw_only=True)
class BrowserControlSubscriptionIdentity:
    """Everything needed to (a) build the event and (b) route it to the session stream."""

    # Push routing (runtime session scope)
    session_id: str
    owner_profile_id: str
    user_id: str | None = None
    bound_ai_id: str | None = None
    # Event identity
    browser_session_id: str
    viewport_id: str
    operator_ai_id: str
    operator_label: str | None = None
    surface_session_id: str | None = None
    semantic_owner_id: str | None = None
    authority_owner_kind: str | None = None
    lease_id: str | None = None


@dataclass(frozen=True, slots=True)
class _SubscriptionEmit:
    """An event to push, paired with the routing identity it belongs to."""

    event: dict[str, object]
    identity: BrowserControlSubscriptionIdentity


@dataclass(slots=True)
class _SubscriptionEntry:
    identity: BrowserControlSubscriptionIdentity
    expires_at: datetime


class _SubscriptionCore:
    """Pure subscription state machine. No IO, no asyncio — returns events to emit."""

    def __init__(self, *, ttl_seconds: int) -> None:
        self._ttl_seconds = max(1, int(ttl_seconds))
        self._entries: dict[str, _SubscriptionEntry] = {}
        self._sequence: dict[str, int] = {}

    def _next_sequence(self, session_id: str) -> int:
        nxt = self._sequence.get(session_id, 0) + 1
        self._sequence[session_id] = nxt
        return nxt

    def _emit(
        self,
        identity: BrowserControlSubscriptionIdentity,
        *,
        state: str,
        expires_at: datetime | None,
        reason: str | None,
    ) -> _SubscriptionEmit:
        event = BrowserControlSubscriptionUpdate(
            event_id="",
            browser_session_id=identity.browser_session_id,
            viewport_id=identity.viewport_id,
            owner_profile_id=identity.owner_profile_id,
            sequence=self._next_sequence(identity.session_id),
            operator_kind="ai",
            operator_ai_id=identity.operator_ai_id,
            operator_label=identity.operator_label,
            surface_session_id=identity.surface_session_id,
            semantic_owner_id=identity.semantic_owner_id,
            authority_owner_kind=identity.authority_owner_kind,
            bound_ai_id=identity.bound_ai_id,
            lease_id=identity.lease_id,
            state=state,  # type: ignore[arg-type]
            expires_at=expires_at.isoformat() if expires_at is not None else None,
            reason=reason,
        ).to_dict()
        return _SubscriptionEmit(event=event, identity=identity)

    def note_activity(self, identity: BrowserControlSubscriptionIdentity, *, now: datetime) -> list[_SubscriptionEmit]:
        """Record an AI control action. Opens the subscription if new, renews the deadline if the
        same operator continues, or closes+reopens if a different operator takes the session over."""
        expires_at = now + timedelta(seconds=self._ttl_seconds)
        existing = self._entries.get(identity.session_id)
        if existing is not None and existing.identity.operator_ai_id != identity.operator_ai_id:
            # Takeover by a different operator: close the prior subscription, open the new one.
            del self._entries[identity.session_id]
            close = self._emit(existing.identity, state="closed", expires_at=None, reason="takeover")
            self._entries[identity.session_id] = _SubscriptionEntry(identity=identity, expires_at=expires_at)
            open_event = self._emit(identity, state="open", expires_at=expires_at, reason=None)
            return [close, open_event]
        if existing is None:
            self._entries[identity.session_id] = _SubscriptionEntry(identity=identity, expires_at=expires_at)
            return [self._emit(identity, state="open", expires_at=expires_at, reason=None)]
        # Renew: refresh identity (lease may sharpen) + deadline, no re-emit.
        existing.identity = replace(identity, session_id=identity.session_id)
        existing.expires_at = expires_at
        return []

    def sweep(self, *, now: datetime) -> list[_SubscriptionEmit]:
        """Close any subscription whose idle deadline has passed."""
        emits: list[_SubscriptionEmit] = []
        for session_id in list(self._entries.keys()):
            entry = self._entries[session_id]
            if now < entry.expires_at:
                continue
            del self._entries[session_id]
            emits.append(self._emit(entry.identity, state="closed", expires_at=None, reason="idle_expiry"))
        return emits

    def release(self, session_id: str, *, reason: str) -> list[_SubscriptionEmit]:
        """Explicitly close a subscription (session ended / taken over / released)."""
        entry = self._entries.pop(session_id, None)
        if entry is None:
            return []
        return [self._emit(entry.identity, state="closed", expires_at=None, reason=reason)]

    def next_deadline(self) -> datetime | None:
        if not self._entries:
            return None
        return min(entry.expires_at for entry in self._entries.values())

    def is_open(self, session_id: str) -> bool:
        return session_id in self._entries


PushEvents = Callable[..., Awaitable[object]]


class BrowserControlSubscriptionTracker:
    """Async driver around :class:`_SubscriptionCore` — pushes events + owns one re-armed idle timer."""

    def __init__(
        self,
        *,
        push_events: PushEvents,
        ttl_seconds: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._core = _SubscriptionCore(
            ttl_seconds=ttl_seconds if ttl_seconds is not None else resolve_browser_control_lease_ttl_seconds()
        )
        self._push_events = push_events
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = asyncio.Lock()
        self._timer: asyncio.Task[None] | None = None

    async def note_activity(self, identity: BrowserControlSubscriptionIdentity) -> None:
        async with self._lock:
            emits = self._core.note_activity(identity, now=self._clock())
            await self._flush(emits)
            self._rearm_timer()

    async def note_released(self, session_id: str, *, reason: str) -> None:
        async with self._lock:
            emits = self._core.release(session_id, reason=reason)
            await self._flush(emits)
            self._rearm_timer()

    async def sweep_now(self) -> None:
        async with self._lock:
            emits = self._core.sweep(now=self._clock())
            await self._flush(emits)
            self._rearm_timer()

    async def _flush(self, emits: list[_SubscriptionEmit]) -> None:
        for emit in emits:
            identity = emit.identity
            try:
                await self._push_events(
                    session_id=identity.session_id,
                    events=[emit.event],
                    user_id=identity.user_id,
                    owner_profile_id=identity.owner_profile_id,
                    bound_ai_id=identity.bound_ai_id,
                )
            except Exception as exc:  # pragma: no cover - defensive, never break the caller
                logger.debug("[BrowserControlSubscription] Failed to push subscription event: %s", exc)

    def _rearm_timer(self) -> None:
        if self._timer is not None and not self._timer.done():
            self._timer.cancel()
        self._timer = None
        deadline = self._core.next_deadline()
        if deadline is None:
            return
        delay = max(0.0, (deadline - self._clock()).total_seconds())
        try:
            self._timer = asyncio.get_running_loop().create_task(self._expire_after(delay))
        except RuntimeError:
            # No running loop (sync/test context) — the next note re-arms, and callers may drive
            # sweep_now() directly.
            self._timer = None

    async def _expire_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:  # pragma: no cover - normal on re-arm
            return
        await self.sweep_now()

    async def shutdown(self) -> None:
        async with self._lock:
            if self._timer is not None and not self._timer.done():
                self._timer.cancel()
            self._timer = None
