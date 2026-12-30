"""Pairing trusts: the KAIT side of "approve once, reconnect automatically".

A trust is created when the owner approves a pairing in their browser (``hub.py``). It binds one
KAIT account (``user_id``) and one KAIT installation (``install_id``) to one extension id in one
browser profile, and holds the 32-byte key K both sides derived during pairing
(``connector_crypto.derive_trust_key``). The extension keeps its copy as a non-extractable
WebCrypto key; KAIT keeps it encrypted at rest (``services/browser/connector_trust.py``, table
``browser_connector_trusts``). K never crosses the wire.

Status:
* ``pending``  - pairing in progress, key confirmation not verified yet; never authenticates.
* ``active``   - usable: the hub authenticates the extension with it and offers sessions.
* ``revoked``  - a tombstone. Revocation takes effect the moment the status is written (the hub
  offers nothing for it). The key is kept only so the hub can deliver an authenticated
  ``revoke`` the next time that browser connects; once delivered, the row is deleted. Tombstones
  older than :data:`TOMBSTONE_RETENTION` are purged without delivery.

This module is storage-agnostic: :class:`TrustStore` is the interface the hub uses,
:class:`InMemoryTrustStore` backs tests and the disposable-profile live proofs.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

TRUST_STATUS_PENDING = "pending"
TRUST_STATUS_ACTIVE = "active"
TRUST_STATUS_REVOKED = "revoked"
TRUST_STATUSES = frozenset({TRUST_STATUS_PENDING, TRUST_STATUS_ACTIVE, TRUST_STATUS_REVOKED})

REVOKED_BY_STUDIO = "studio"
REVOKED_BY_BROWSER = "browser"
REVOKED_BY_SYSTEM = "system"
REVOKED_BY_VALUES = frozenset({REVOKED_BY_STUDIO, REVOKED_BY_BROWSER, REVOKED_BY_SYSTEM})

TOMBSTONE_RETENTION = timedelta(days=90)


def utc_now() -> datetime:
    return datetime.now(UTC)


class TrustStoreUnavailableError(RuntimeError):
    """The trust store cannot be read or written (missing table, database error)."""


@dataclass(frozen=True, slots=True)
class TrustRecord:
    trust_id: str
    user_id: str
    install_id: str
    extension_id: str
    browser_family: str
    profile_directory: str | None
    status: str
    key: bytes = field(repr=False)
    created_at: datetime
    key_created_at: datetime
    activated_at: datetime | None = None
    last_auth_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_by: str | None = None
    revoke_delivered_at: datetime | None = None
    extension_version: str = ""
    browser_product: str = ""
    #: Which KAIT account paired, masked for the extension popup ("ks***"); never an address.
    account_hint: str = ""
    #: When the owner last made this browser the default one (Studio [기본으로]); None = never.
    #: With several paired browsers the most recent choice wins, then the most recent pairing.
    preferred_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.status not in TRUST_STATUSES:
            raise ValueError(f"unknown trust status: {self.status!r}")
        if len(self.key) != 32:
            raise ValueError("a trust key is 32 bytes")

    @property
    def active(self) -> bool:
        return self.status == TRUST_STATUS_ACTIVE

    @property
    def revoked(self) -> bool:
        return self.status == TRUST_STATUS_REVOKED


class TrustStore(Protocol):
    """What the hub needs from trust storage. Every method raises
    :class:`TrustStoreUnavailableError` when storage cannot be used."""

    async def add_pending(self, record: TrustRecord) -> None: ...

    async def activate(self, trust_id: str, *, at: datetime) -> TrustRecord | None: ...

    async def get(self, trust_id: str) -> TrustRecord | None: ...

    async def list_for_install(self, install_id: str) -> list[TrustRecord]: ...

    async def record_auth(
        self, trust_id: str, *, at: datetime, extension_version: str, browser_product: str
    ) -> None: ...

    async def mark_revoked(self, trust_id: str, *, by: str, at: datetime) -> TrustRecord | None: ...

    async def mark_preferred(self, trust_id: str, *, at: datetime) -> TrustRecord | None:
        """Record the owner's default browser choice on an active trust; None when there is none."""
        ...

    async def delete(self, trust_id: str) -> bool: ...

    async def purge_tombstones(self, *, before: datetime) -> int: ...


class InMemoryTrustStore:
    """Process-memory trust store (tests, live proofs with a disposable browser profile)."""

    def __init__(self, records: Iterable[TrustRecord] = ()) -> None:
        self._records: dict[str, TrustRecord] = {record.trust_id: record for record in records}
        self._lock = asyncio.Lock()

    def snapshot(self) -> list[TrustRecord]:
        return list(self._records.values())

    async def add_pending(self, record: TrustRecord) -> None:
        async with self._lock:
            if record.trust_id in self._records:
                raise ValueError("trust id already exists")
            self._records[record.trust_id] = record

    async def activate(self, trust_id: str, *, at: datetime) -> TrustRecord | None:
        async with self._lock:
            record = self._records.get(trust_id)
            if record is None or record.status != TRUST_STATUS_PENDING:
                return None
            updated = dataclasses.replace(record, status=TRUST_STATUS_ACTIVE, activated_at=at, last_auth_at=at)
            self._records[trust_id] = updated
            return updated

    async def get(self, trust_id: str) -> TrustRecord | None:
        return self._records.get(trust_id)

    async def list_for_install(self, install_id: str) -> list[TrustRecord]:
        return [record for record in self._records.values() if record.install_id == install_id]

    async def record_auth(
        self, trust_id: str, *, at: datetime, extension_version: str, browser_product: str
    ) -> None:
        async with self._lock:
            record = self._records.get(trust_id)
            if record is not None:
                self._records[trust_id] = dataclasses.replace(
                    record,
                    last_auth_at=at,
                    extension_version=extension_version[:64],
                    browser_product=browser_product[:128],
                )

    async def mark_revoked(self, trust_id: str, *, by: str, at: datetime) -> TrustRecord | None:
        if by not in REVOKED_BY_VALUES:
            raise ValueError(f"unknown revoker: {by!r}")
        async with self._lock:
            record = self._records.get(trust_id)
            if record is None:
                return None
            if record.revoked:
                return record
            updated = dataclasses.replace(record, status=TRUST_STATUS_REVOKED, revoked_at=at, revoked_by=by)
            self._records[trust_id] = updated
            return updated

    async def mark_preferred(self, trust_id: str, *, at: datetime) -> TrustRecord | None:
        async with self._lock:
            record = self._records.get(trust_id)
            if record is None or not record.active:
                return None
            updated = dataclasses.replace(record, preferred_at=at)
            self._records[trust_id] = updated
            return updated

    async def delete(self, trust_id: str) -> bool:
        async with self._lock:
            return self._records.pop(trust_id, None) is not None

    async def purge_tombstones(self, *, before: datetime) -> int:
        async with self._lock:
            stale = [
                trust_id
                for trust_id, record in self._records.items()
                if record.revoked and record.revoked_at is not None and record.revoked_at < before
            ]
            for trust_id in stale:
                del self._records[trust_id]
            return len(stale)


__all__ = [
    "REVOKED_BY_BROWSER",
    "REVOKED_BY_STUDIO",
    "REVOKED_BY_SYSTEM",
    "REVOKED_BY_VALUES",
    "TOMBSTONE_RETENTION",
    "TRUST_STATUSES",
    "TRUST_STATUS_ACTIVE",
    "TRUST_STATUS_PENDING",
    "TRUST_STATUS_REVOKED",
    "InMemoryTrustStore",
    "TrustRecord",
    "TrustStore",
    "TrustStoreUnavailableError",
    "utc_now",
]
