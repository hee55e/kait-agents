"""Host-local durable Computer Use coordination; no external service required.

The small key/queue interface lets the existing signed owner RPC, replay guard,
stop priority and recovery protocol share one implementation with Redis. Atomic
domain operations are explicit Python transactions, never Lua interpretation.
Each operation owns its connection; disk waits run off the event loop and have
a bounded busy timeout. Unverified lifecycle obligations never expire.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable


async def owner_atomic(store: Any, operation: str, script: str, numkeys: int, *args: Any) -> Any:
    if isinstance(store, SqliteOwnerCoordination):
        return await store.atomic(operation, list(args[:numkeys]), list(args[numkeys:]))
    return await store.eval(script, numkeys, *args)


class SqliteOwnerCoordination:
    """One local filesystem database shared by every worker of this install.

    The directory inherits the application's per-user data-root access boundary.
    It must live on a local disk, never a network share or a disposable cache.
    An unreadable/corrupt/locked database raises; there is no memory fallback.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path).absolute()
        self._initialized = False

    def _run_sync(self, action: Callable[[sqlite3.Connection], Any], *, write: bool = True) -> Any:
        # Switching a fresh file to WAL can report SQLITE_BUSY immediately
        # instead of honoring busy_timeout when another worker opens it too.
        # Retry only lock contention, within the same one-second disk bound.
        until = time.monotonic() + 1.0
        while True:
            try:
                return self._transaction(action, write=write)
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                remaining = until - time.monotonic()
                if code not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or remaining <= 0:
                    raise
                time.sleep(min(0.01, remaining))

    def _transaction(self, action: Callable[[sqlite3.Connection], Any], *, write: bool = True) -> Any:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.05, isolation_level=None)) as connection:
            if not self._initialized:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS owner_values (key TEXT PRIMARY KEY, value TEXT, expires REAL)"
                )
                connection.execute("CREATE INDEX IF NOT EXISTS owner_expiry ON owner_values(expires)")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS owner_queue (key TEXT, position INTEGER, value TEXT NOT NULL, PRIMARY KEY(key, position))"
                )
                self._initialized = True
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                # TTL applies to transport only. Keep the verified tombstone too:
                # the persistent host claim still names it as cleanup evidence.
                expired = connection.execute(
                    "SELECT key FROM owner_values WHERE expires <= ? LIMIT 256", (time.time(),)
                ).fetchall() if write else ()
                for (key,) in expired:
                    self._delete(connection, key)
                result = action(connection)
                connection.execute("COMMIT")
                return result
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    async def _run(self, action: Callable[[sqlite3.Connection], Any], *, write: bool = True) -> Any:
        return await asyncio.to_thread(self._run_sync, action, write=write)

    @staticmethod
    def _read(connection: sqlite3.Connection, key: str) -> str | None:
        row = connection.execute(
            "SELECT value FROM owner_values WHERE key=? AND (expires IS NULL OR expires>?)",
            (key, time.time()),
        ).fetchone()
        return row[0] if row is not None else None

    @staticmethod
    def _queue_count(connection: sqlite3.Connection, key: str) -> int:
        return connection.execute(
            "SELECT COUNT(*) FROM owner_queue q JOIN owner_values v ON q.key=v.key "
            "WHERE q.key=? AND (v.expires IS NULL OR v.expires>?)", (key, time.time()),
        ).fetchone()[0]

    @staticmethod
    def _delete(connection: sqlite3.Connection, key: str) -> None:
        connection.execute("DELETE FROM owner_values WHERE key=?", (key,))
        connection.execute("DELETE FROM owner_queue WHERE key=?", (key,))

    @classmethod
    def _get(cls, connection: sqlite3.Connection, key: str) -> str | None:
        row = connection.execute("SELECT value, expires FROM owner_values WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        if row[1] is not None and row[1] <= time.time():
            cls._delete(connection, key)
            return None
        return row[0]

    @staticmethod
    def _put(connection: sqlite3.Connection, key: str, value: str, ex: float | None = None) -> None:
        if key.startswith("kait:computer-use:session:"):
            ex = None
        connection.execute(
            "INSERT OR REPLACE INTO owner_values(key,value,expires) VALUES(?,?,?)",
            (key, value, time.time() + float(ex) if ex is not None else None),
        )

    async def get(self, key: str) -> str | None:
        return await self._run(lambda c: self._read(c, key), write=False)

    async def set(self, key: str, value: str, *, ex: float | None = None, nx: bool = False) -> bool:
        def write(c: sqlite3.Connection) -> bool:
            if nx and self._get(c, key) is not None:
                return False
            self._put(c, key, value, ex)
            return True

        return await self._run(write)

    async def delete(self, key: str) -> None:
        await self._run(lambda c: self._delete(c, key))

    async def expire(self, key: str, seconds: float) -> None:
        if key.startswith(("kait:computer-use:session:", "kait:computer-use:host:")):
            raise ValueError("Computer Use lifecycle evidence must not expire")
        await self._run(
            lambda c: c.execute("UPDATE owner_values SET expires=? WHERE key=?", (time.time() + seconds, key)).rowcount
        )

    @classmethod
    def _push(cls, c: sqlite3.Connection, key: str, value: str, side: str) -> None:
        # Purge an expired queue before inserting into it.
        cls._get(c, key)
        aggregate = "MIN" if side == "LEFT" else "MAX"
        edge = c.execute(f"SELECT {aggregate}(position) FROM owner_queue WHERE key=?", (key,)).fetchone()[0]
        position = 0 if edge is None else edge + (-1 if side == "LEFT" else 1)
        c.execute("INSERT OR IGNORE INTO owner_values(key) VALUES(?)", (key,))
        c.execute("INSERT INTO owner_queue VALUES(?,?,?)", (key, position, value))

    @classmethod
    def _pop(cls, c: sqlite3.Connection, key: str, side: str) -> str | None:
        cls._get(c, key)
        order = "ASC" if side == "LEFT" else "DESC"
        row = c.execute(
            f"SELECT position,value FROM owner_queue WHERE key=? ORDER BY position {order} LIMIT 1", (key,)
        ).fetchone()
        if row is None:
            return None
        c.execute("DELETE FROM owner_queue WHERE key=? AND position=?", (key, row[0]))
        return row[1]

    async def lpush(self, key: str, value: str) -> None:
        await self._run(lambda c: self._push(c, key, value, "LEFT"))

    async def rpush(self, key: str, value: str) -> None:
        await self._run(lambda c: self._push(c, key, value, "RIGHT"))

    async def llen(self, key: str) -> int:
        return await self._run(lambda c: self._queue_count(c, key), write=False)

    async def lrem(self, key: str, count: int, value: str) -> None:
        if count != 1:
            raise ValueError("Computer Use removes one processing receipt at a time")
        await self._run(
            lambda c: (
                c.execute(
                    "DELETE FROM owner_queue WHERE key=? AND position=(SELECT MIN(position) FROM owner_queue WHERE key=? AND value=?)",
                    (key, key, value),
                ).rowcount
            )
        )

    async def lmove(self, source: str, destination: str, src: str, dst: str) -> str | None:
        if src not in {"LEFT", "RIGHT"} or dst not in {"LEFT", "RIGHT"}:
            raise ValueError("Invalid queue side")
        if not await self.llen(source):
            return None

        def move(c: sqlite3.Connection) -> str | None:
            value = self._pop(c, source, src)
            if value is not None:
                self._push(c, destination, value, dst)
            return value

        return await self._run(move)

    async def _wait(self, action: Callable[[], Any], timeout: float) -> Any:
        until = time.monotonic() + timeout
        while True:
            value = await action()
            if value is not None:
                return value
            remaining = until - time.monotonic()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(0.05, remaining))

    async def brpoplpush(self, source: str, destination: str, *, timeout: float) -> str | None:
        return await self._wait(lambda: self.lmove(source, destination, "RIGHT", "LEFT"), timeout)

    async def blpop(self, keys: list[str], *, timeout: float) -> tuple[str, str] | None:
        def pop(c: sqlite3.Connection) -> tuple[str, str] | None:
            for key in keys:
                value = self._pop(c, key, "LEFT")
                if value is not None:
                    return key, value
            return None

        async def poll():
            ready = await self._run(lambda c: any(self._queue_count(c, key) for key in keys), write=False)
            # The write transaction rechecks/consumes atomically. This read is
            # only an idle-poll optimization and grants no dispatch authority.
            return await self._run(pop) if ready else None

        return await self._wait(poll, timeout)

    async def scan_iter(self, *, match: str, count: int = 200):
        # A bounded snapshot; the owner-kill consumer reports a scan overrun.
        def scan(c: sqlite3.Connection) -> list[str]:
            query = "SELECT key FROM owner_values WHERE key LIKE ? AND (expires IS NULL OR expires>?)"
            if match == "kait:computer-use:session:*":
                # Verified history must not consume the emergency-stop scan
                # bound and hide a live remote owner. Corrupt rows stay visible
                # so the consumer reports them as failures.
                query += """ AND CASE WHEN json_valid(value) THEN
                    NOT (COALESCE(json_extract(value, '$.state') = 'ended', 0)
                         AND COALESCE(json_extract(value, '$.cleanup_complete') = 1, 0))
                    ELSE 1 END"""
            query += " LIMIT 1001"
            return [
                row[0] for row in c.execute(query, (match.replace("*", "%"), time.time())) if fnmatch.fnmatchcase(row[0], match)
            ]

        for key in await self._run(scan, write=False):
            yield key

    async def atomic(self, operation: str, keys: list[str], args: list[Any]) -> Any:
        def apply(c: sqlite3.Connection) -> Any:
            raw = self._get(c, keys[0])
            current = json.loads(raw) if raw else None
            if operation == "claim_host":
                host = self._get(c, keys[1])
                if (host or "") != args[3]:
                    return [3, "", ""]
                if current is not None and not self._ended(current):
                    return [0, raw, ""]
                if host and keys[2] == keys[0] and current is None:
                    return [2, "", host]
                if host and args[4] != "1":
                    holder_raw = self._get(c, keys[2])
                    # A missing obligation behind a host claim is not proof of cleanup.
                    if not holder_raw:
                        return [2, "", host]
                    if not self._ended(json.loads(holder_raw)):
                        return [2, holder_raw, host]
                self._put(c, keys[0], args[0], args[1])
                self._put(c, keys[1], args[2])
                return [1, raw or "", ""]
            if operation == "claim_session":
                if current is not None and not self._ended(current):
                    return [0, raw]
                self._put(c, keys[0], args[0], args[1])
                return [1, raw or ""]
            if operation == "update":
                proposed = json.loads(args[0])
                if current is None or any(
                    current.get(k) != proposed.get(k)
                    for k in ("owner_id", "owner_boot_id", "generation", "recovery_epoch")
                ):
                    return 0
                self._put(c, keys[0], args[0], args[4])
                return 1
            if operation in {"recover", "reconcile"}:
                if not raw or raw != args[0]:
                    return [0, raw or ""]
                now = float(args[2])
                has_recovery = current.get("recovery_epoch") is not None
                recovery_current = has_recovery and (current.get("recovery_lease_expires_at") or 0) > now
                if operation == "recover":
                    if (
                        current["state"] == "ended"
                        or recovery_current
                        or (not has_recovery and current["lease_expires_at"] > now)
                        or (
                            current.get("recovery_attempts", 0) >= int(args[3])
                            and current.get("startup_outcome") is None
                        )
                    ):
                        return [0, raw]
                    ttl = args[4]
                else:
                    resources = (
                        "process_identity",
                        "windows_job_authority",
                        "manager_generation",
                        "startup_outcome",
                        "supervisor_identity",
                    )
                    if (
                        current["state"] != "cleanup_pending"
                        or current.get("cleanup_complete") is not False
                        or current["lease_expires_at"] > now
                        or recovery_current
                        or any(current.get(k) is not None for k in resources)
                        or current["owner_id"] != args[3]
                        or current["owner_boot_id"] != args[4]
                        or current["generation"] != int(args[5])
                        or has_recovery != (args[7] == "1")
                        or (has_recovery and current["recovery_epoch"] != args[8])
                    ):
                        return [0, raw]
                    ttl = args[6]
                self._put(c, keys[0], args[1], ttl)
                return [1, args[1]]
            raise ValueError(f"Unsupported Computer Use atomic operation: {operation}")

        return await self._run(apply)

    @staticmethod
    def _ended(record: dict[str, Any]) -> bool:
        return record.get("state") == "ended" and record.get("cleanup_complete") is True
