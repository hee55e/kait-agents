"""The hub's ledger of live data-plane sessions, keyed by trust - not by control connection.

A session outlives the control connection that offered it. The relay was unlocked with a token
derived from that connection; after that the data plane stands on its own, and the extension keeps
the session running when its control connection drops (the hub's idle close 4408, a newer
connection 4409, a frame error) and it reconnects. KAIT must still find every such session to end
it when the runtime is switched off, when the trust is revoked, when KAIT ends it or shuts down, to
count it against the per-trust cap and to show it in the owner's views. So sessions live here, per
trust, and whichever control connection of that trust is live now carries ``session_end``.

The ledger also counts the owner's interruptions per trust (``TrustInterruptions``): every Stop
from the browser and every revocation, from either side. An offer the browser accepts is entered
only if no interruption happened while it was being set up - a Stop pressed while the KAIT window
was being created, even one followed by "Allow again", or a revocation, even one whose store write
a concurrent read did not see yet. Entering a session never awaits after that check, so an
interruption handled later finds the session here and ends it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from .relay import RelayHandle


@dataclass(slots=True)
class OfferedSession:
    """A data-plane session the browser accepted."""

    session_key: str
    trust_id: str
    user_id: str
    handle: RelayHandle
    ended: bool = False
    watch_task: asyncio.Task[None] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class TrustInterruptions:
    """How many times the owner stopped KAIT in the browser, and revocations begun, for one trust."""

    stops: int = 0
    revocations: int = 0


class SessionLedger:
    """Live sessions by trust id, then session key; the owner's interruptions by trust id."""

    def __init__(self) -> None:
        self._by_trust: dict[str, dict[str, OfferedSession]] = {}
        self._interruptions: dict[str, TrustInterruptions] = {}
        self._revoking: dict[str, int] = {}

    def add(self, session: OfferedSession) -> None:
        self._by_trust.setdefault(session.trust_id, {})[session.session_key] = session

    def discard(self, session: OfferedSession) -> None:
        sessions = self._by_trust.get(session.trust_id)
        if sessions is None or sessions.get(session.session_key) is not session:
            return
        del sessions[session.session_key]
        if not sessions:
            del self._by_trust[session.trust_id]

    def get(self, trust_id: str, session_key: str) -> OfferedSession | None:
        return self._by_trust.get(trust_id, {}).get(session_key)

    def find(self, session_key: str) -> OfferedSession | None:
        for sessions in self._by_trust.values():
            session = sessions.get(session_key)
            if session is not None:
                return session
        return None

    def of_trust(self, trust_id: str) -> list[OfferedSession]:
        return list(self._by_trust.get(trust_id, {}).values())

    def of_user(self, user_id: str) -> list[OfferedSession]:
        return [session for session in self.all() if session.user_id == user_id]

    def count(self, trust_id: str) -> int:
        return len(self._by_trust.get(trust_id, {}))

    def user_ids(self) -> set[str]:
        return {session.user_id for session in self.all()}

    def all(self) -> list[OfferedSession]:
        return [session for sessions in self._by_trust.values() for session in sessions.values()]

    def clear(self) -> None:
        self._by_trust.clear()

    # ------------------------------------------------------------- interruptions
    def interruptions(self, trust_id: str) -> TrustInterruptions:
        return self._interruptions.get(trust_id, TrustInterruptions())

    def note_stop(self, trust_id: str) -> None:
        """The owner pressed Stop (or Cancel on the debugging bar) in the browser."""
        marks = self.interruptions(trust_id)
        self._interruptions[trust_id] = TrustInterruptions(marks.stops + 1, marks.revocations)

    def begin_revocation(self, trust_id: str) -> None:
        """A revocation of this trust starts (Studio or browser); always paired with ``end_revocation``."""
        marks = self.interruptions(trust_id)
        self._interruptions[trust_id] = TrustInterruptions(marks.stops, marks.revocations + 1)
        self._revoking[trust_id] = self._revoking.get(trust_id, 0) + 1

    def end_revocation(self, trust_id: str) -> None:
        remaining = self._revoking.get(trust_id, 0) - 1
        if remaining > 0:
            self._revoking[trust_id] = remaining
        else:
            self._revoking.pop(trust_id, None)

    def revoking(self, trust_id: str) -> bool:
        """A revocation is in progress (its store write may not be visible to a concurrent read yet)."""
        return trust_id in self._revoking


__all__ = ["OfferedSession", "SessionLedger", "TrustInterruptions"]
