"""Session seed lifecycle management for conversation requests.

Seed semantics:
- `session_seed` is a backend-issued UUID used before first materialized turn.
- On first valid turn, `session_seed` becomes the final `session_id` (same UUID).
- Unused seeds are auto-expired by TTL.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4

DEFAULT_SESSION_SEED_TTL_SECONDS = 300
MIN_SESSION_SEED_TTL_SECONDS = 30
MAX_SESSION_SEED_TTL_SECONDS = 3600


class SessionSeedResolutionError(Exception):
    """Raised when a session seed cannot be resolved."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class SessionSeedRecord:
    session_seed: UUID
    owner_id: UUID
    issued_at_ts: float
    expires_at_ts: float
    consumed_at_ts: float | None = None

    @property
    def issued_at(self) -> datetime:
        return datetime.fromtimestamp(self.issued_at_ts, tz=timezone.utc)

    @property
    def expires_at(self) -> datetime:
        return datetime.fromtimestamp(self.expires_at_ts, tz=timezone.utc)

    @property
    def ttl_seconds(self) -> int:
        return max(0, int(self.expires_at_ts - self.issued_at_ts))


class SessionSeedService:
    """In-memory seed registry with TTL and owner isolation."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._records: dict[UUID, SessionSeedRecord] = {}

    @staticmethod
    def _normalize_ttl(ttl_seconds: int | None) -> int:
        if ttl_seconds is None:
            return DEFAULT_SESSION_SEED_TTL_SECONDS
        return max(MIN_SESSION_SEED_TTL_SECONDS, min(MAX_SESSION_SEED_TTL_SECONDS, int(ttl_seconds)))

    def _cleanup_expired_unlocked(self, now_ts: float) -> None:
        expired = [seed for seed, rec in self._records.items() if rec.expires_at_ts <= now_ts]
        for seed in expired:
            self._records.pop(seed, None)

    async def issue_seed(self, owner_id: UUID, ttl_seconds: int | None = None) -> SessionSeedRecord:
        ttl = self._normalize_ttl(ttl_seconds)
        now_ts = time.time()
        expires_at_ts = now_ts + ttl
        record = SessionSeedRecord(
            session_seed=uuid4(),
            owner_id=owner_id,
            issued_at_ts=now_ts,
            expires_at_ts=expires_at_ts,
        )
        async with self._lock:
            self._cleanup_expired_unlocked(now_ts)
            self._records[record.session_seed] = record
        return record

    async def resolve_session_id(
        self,
        *,
        owner_id: UUID,
        session_id: UUID | None,
        session_seed: UUID | None,
    ) -> UUID:
        """
        Resolve final session id from session_id/session_seed.

        Rules:
        1) both present and mismatch => 400
        2) session_id present => use session_id
        3) session_seed present => validate owner + ttl, then use seed as final session_id
        4) neither present => issue implicit seed and use it as session_id
        """

        if session_id and session_seed and session_id != session_seed:
            raise SessionSeedResolutionError("session_id and session_seed must match when both are provided", 400)

        now_ts = time.time()
        async with self._lock:
            self._cleanup_expired_unlocked(now_ts)

            if session_id is not None:
                # If both are present and equal, mark as consumed when tracked.
                if session_seed is not None:
                    record = self._records.get(session_seed)
                    if record:
                        if record.owner_id != owner_id:
                            raise SessionSeedResolutionError("session_seed is owned by another user", 403)
                        if record.consumed_at_ts is None:
                            record.consumed_at_ts = now_ts
                return session_id

            if session_seed is not None:
                record = self._records.get(session_seed)
                if record:
                    if record.owner_id != owner_id:
                        raise SessionSeedResolutionError("session_seed is owned by another user", 403)
                    if record.consumed_at_ts is None:
                        record.consumed_at_ts = now_ts
                    return session_seed

                # Compatibility path: if seed wasn't pre-issued, accept and track it.
                # This prevents client breakage while transitioning to backend-issued seed flow.
                self._records[session_seed] = SessionSeedRecord(
                    session_seed=session_seed,
                    owner_id=owner_id,
                    issued_at_ts=now_ts,
                    expires_at_ts=now_ts + DEFAULT_SESSION_SEED_TTL_SECONDS,
                    consumed_at_ts=now_ts,
                )
                return session_seed

            implicit_seed = uuid4()
            self._records[implicit_seed] = SessionSeedRecord(
                session_seed=implicit_seed,
                owner_id=owner_id,
                issued_at_ts=now_ts,
                expires_at_ts=now_ts + DEFAULT_SESSION_SEED_TTL_SECONDS,
                consumed_at_ts=now_ts,
            )
            return implicit_seed

    async def get_seed(self, session_seed: UUID, owner_id: UUID) -> SessionSeedRecord | None:
        now_ts = time.time()
        async with self._lock:
            self._cleanup_expired_unlocked(now_ts)
            record = self._records.get(session_seed)
            if not record:
                return None
            if record.owner_id != owner_id:
                return None
            return record


_session_seed_service_singleton: SessionSeedService | None = None


def get_session_seed_service() -> SessionSeedService:
    global _session_seed_service_singleton
    if _session_seed_service_singleton is None:
        _session_seed_service_singleton = SessionSeedService()
    return _session_seed_service_singleton

