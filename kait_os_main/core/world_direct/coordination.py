"""Host-local World read admission and session receipts shared by graph workers.

The deployment uses multiple processes on one host. Atomic SQLite transactions
coordinate them without a new service or a persistent database migration.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import time
from typing import TypeVar
from uuid import uuid4
import zlib

T = TypeVar("T")
_CLAIM_SECONDS = 900
_SLOT_SECONDS = 205  # 180s upstream + transport grace + bounded capture fetch
_CACHE_SECONDS = 86400
_CACHE_ENTRIES = 256


class CoordinationError(RuntimeError):
    pass


class ReadCoordinator:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._initialized = False

    def _transaction(self, operation: Callable[[sqlite3.Connection, float], T]) -> T:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2, isolation_level=None)) as c:
            if not self._initialized:
                c.execute("CREATE TABLE IF NOT EXISTS starts (id TEXT PRIMARY KEY, started REAL, active_until REAL, anonymous INTEGER)")
                c.execute("CREATE TABLE IF NOT EXISTS reads (id TEXT PRIMARY KEY, owner TEXT, expires REAL, touched REAL, payload BLOB)")
                self._initialized = True
            c.execute("BEGIN IMMEDIATE")
            try:
                result = operation(c, time())
                c.execute("COMMIT")
                return result
            except BaseException:
                c.execute("ROLLBACK")
                raise

    async def _call(self, operation: Callable[[sqlite3.Connection, float], T]) -> T:
        try:
            return await asyncio.to_thread(self._transaction, operation)
        except (sqlite3.Error, OSError) as exc:
            raise CoordinationError("World read coordination is unavailable.") from exc

    @staticmethod
    def key(stage: str, scope: tuple[str, str], url: str) -> str:
        return sha256(json.dumps((stage, *scope, url), ensure_ascii=True).encode()).hexdigest()

    async def claim_read(self, key: str, owner: str) -> tuple[str, dict | None]:
        def claim(c, now):
            c.execute("DELETE FROM reads WHERE expires <= ?", (now,))
            row = c.execute("SELECT owner, payload FROM reads WHERE id = ?", (key,)).fetchone()
            if row is None:
                c.execute("INSERT INTO reads VALUES (?, ?, ?, ?, NULL)", (key, owner, now + _CLAIM_SECONDS, now))
                return "claimed", None
            if row[1] is None:
                return ("claimed" if row[0] == owner else "waiting"), None
            c.execute("UPDATE reads SET touched = ? WHERE id = ?", (now, key))
            return "cached", row[1]

        status, payload = await self._call(claim)
        if payload is not None:
            try:
                return status, json.loads(zlib.decompress(payload))
            except (ValueError, zlib.error) as exc:
                raise CoordinationError("World read cache is unavailable.") from exc
        return status, None

    async def finish_read(self, key: str, owner: str, receipt: dict) -> None:
        encoded = zlib.compress(json.dumps(receipt, ensure_ascii=False).encode())

        def finish(c, now):
            updated = c.execute("UPDATE reads SET payload = ?, touched = ?, expires = ? WHERE id = ? AND owner = ?",
                                (encoded, now, now + _CACHE_SECONDS, key, owner)).rowcount
            if not updated:
                raise CoordinationError("World read coordination lease expired.")
            c.execute("DELETE FROM reads WHERE id IN (SELECT id FROM reads WHERE payload IS NOT NULL ORDER BY touched DESC LIMIT -1 OFFSET ?)",
                      (_CACHE_ENTRIES,))

        await self._call(finish)

    async def abandon_read(self, key: str, owner: str) -> None:
        await self._call(lambda c, _: c.execute("DELETE FROM reads WHERE id = ? AND owner = ? AND payload IS NULL", (key, owner)))

    async def acquire(self, *, anonymous: bool) -> str:
        token = uuid4().hex

        def admit(c, now):
            c.execute("DELETE FROM starts WHERE active_until <= ? AND (anonymous = 0 OR started <= ?)", (now, now - 60))
            active = c.execute("SELECT COUNT(*) FROM starts WHERE active_until > ?", (now,)).fetchone()[0]
            if active >= 3:
                return 0.15
            if anonymous:
                count, oldest = c.execute("SELECT COUNT(*), MIN(started) FROM starts WHERE anonymous = 1 AND started > ?", (now - 60,)).fetchone()
                if count >= 20:
                    return max(0.05, oldest + 60 - now)
            c.execute("INSERT INTO starts VALUES (?, ?, ?, ?)", (token, now, now + _SLOT_SECONDS, int(anonymous)))
            return None

        while True:
            wait = await self._call(admit)
            if wait is None:
                return token
            await asyncio.sleep(wait)

    async def release(self, token: str) -> None:
        await self._call(lambda c, now: c.execute("UPDATE starts SET active_until = ? WHERE id = ?", (now, token)))
