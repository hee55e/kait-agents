from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)

_PG_LOCK_POLL_INTERVAL_SEC = 0.03
_LEASE_LOCK_TABLE_NAME = "utcp_execution_lock_leases"
_LEASE_LOCK_POLL_INTERVAL_SEC = 0.03
_LEASE_LOCK_DEFAULT_MS = 30000
_LEASE_LOCK_MIN_MS = 5000
_LEASE_HEARTBEAT_MIN_SEC = 1.0
_LEASE_HEARTBEAT_RATIO = 0.3
_DISTRIBUTED_LOCK_HOLD_WARNING_MS = int(os.getenv("KAIT_DISTRIBUTED_LOCK_HOLD_WARNING_MS", "5000") or "5000")

_LEASE_TABLE_INIT_GUARD = asyncio.Lock()
_LEASE_TABLE_READY: set[str] = set()


def _normalize_lock_key(value: Any, *, max_len: int = 512) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    sanitized = raw.replace("|", "_").replace("\n", " ").replace("\r", " ")
    if len(sanitized) > max_len:
        return sanitized[:max_len]
    return sanitized


def _hash_lock_key_to_int64(value: str) -> int:
    digest = hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


def _postgres_advisory_class_obj_keys(advisory_key: int) -> tuple[int, int]:
    """Return pg_locks classid/objid projection for a signed int64 advisory key."""
    unsigned = int(advisory_key) & ((1 << 64) - 1)
    return (unsigned >> 32) & 0xFFFFFFFF, unsigned & 0xFFFFFFFF


def _is_tool_lock_key(value: str | None) -> bool:
    normalized = str(value or "")
    if normalized.startswith("tool:") or "|scope=" in normalized:
        return True
    # acquire_distributed_lock passes _normalize_lock_key(key), which rewrites "|"
    # to "_". The production form of a tool lock key is therefore
    # "user=..._tool=..." or "user=..._scope=..."; matching only the pipe form
    # left every real tool lock outside stale-holder cleanup.
    return normalized.startswith("user=") and ("_tool=" in normalized or "_scope=" in normalized)


async def _cleanup_stale_postgres_tool_advisory_locks(
    *,
    db_session: Any,
    advisory_key: int,
    normalized_key: str,
    min_idle_ms: int,
) -> int:
    """Terminate stale idle sessions holding KAIT tool advisory locks.

    This is intentionally limited to KAIT tool locks and idle ClientRead holders.
    It does not alter active transactions or non-tool advisory locks.
    """
    if not _is_tool_lock_key(normalized_key) or min_idle_ms < 0:
        return 0
    from sqlalchemy import text

    classid, objid = _postgres_advisory_class_obj_keys(advisory_key)
    rows = (
        await db_session.execute(
            text(
                """
                SELECT a.pid
                FROM pg_locks l
                JOIN pg_stat_activity a ON a.pid = l.pid
                WHERE l.locktype = 'advisory'
                  AND l.granted IS TRUE
                  AND l.classid = :classid
                  AND l.objid = :objid
                  AND l.objsubid = 1
                  AND a.datname = current_database()
                  AND a.pid <> pg_backend_pid()
                  AND a.state = 'idle'
                  AND a.wait_event_type = 'Client'
                  AND a.wait_event = 'ClientRead'
                  AND now() - a.query_start >= make_interval(secs => (:min_idle_ms / 1000.0))
                LIMIT 8
                """
            ),
            {"classid": classid, "objid": objid, "min_idle_ms": int(min_idle_ms)},
        )
    ).mappings().all()
    terminated = 0
    for row in rows:
        pid = row.get("pid")
        if pid is None:
            continue
        result = await db_session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": int(pid)})
        if bool(result.scalar()):
            terminated += 1
    if terminated:
        commit = getattr(db_session, "commit", None)
        if callable(commit):
            await commit()
        logger.warning(
            "[DistributedLock] terminated stale idle postgres advisory tool lock holders count=%s key_hash=%s advisory_key=%s",
            terminated,
            _hash_lock_key_to_hex(normalized_key),
            advisory_key,
        )
    return terminated


def _log_distributed_lock_hold_if_slow(
    *,
    lock_backend: str,
    normalized_key: str,
    advisory_key: int | str | None,
    started_at: float,
) -> None:
    hold_ms = int((time.perf_counter() - started_at) * 1000)
    if hold_ms < _DISTRIBUTED_LOCK_HOLD_WARNING_MS:
        return
    logger.warning(
        "[DistributedLock] long hold=%sms backend=%s key_hash=%s advisory_key=%s threshold_ms=%s",
        hold_ms,
        lock_backend,
        _hash_lock_key_to_hex(normalized_key),
        advisory_key,
        _DISTRIBUTED_LOCK_HOLD_WARNING_MS,
    )


def _hash_lock_key_to_hex(value: str) -> str:
    return hashlib.blake2b(value.encode("utf-8"), digest_size=16).hexdigest()


def _build_mysql_lock_key(value: str) -> str:
    hashed = _hash_lock_key_to_hex(value)
    return f"utcp:{hashed}"[:64]


def _resolve_bind(db_session: Any = None, engine: Any = None) -> Any | None:
    if engine is not None:
        return engine
    if db_session is None:
        return None
    bind = getattr(db_session, "bind", None)
    if bind is not None:
        return bind
    try:
        return db_session.get_bind()
    except Exception:
        return None


def _resolve_db_dialect_name(*, db_session: Any = None, engine: Any = None) -> str:
    bind = _resolve_bind(db_session=db_session, engine=engine)
    if bind is None:
        return ""
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    return str(dialect_name).strip().lower()


def _resolve_async_engine(*, db_session: Any = None, engine: Any = None) -> Any | None:
    if engine is not None and hasattr(engine, "begin"):
        return engine
    bind = getattr(db_session, "bind", None)
    if bind is not None and hasattr(bind, "begin"):
        return bind
    return None


def _engine_cache_key(engine: Any) -> str:
    url = getattr(engine, "url", None)
    if url is not None:
        try:
            return str(url)
        except Exception:
            pass
    return f"engine:{id(engine)}"


def _resolve_lease_ms(timeout_ms: int | None) -> int:
    base = _LEASE_LOCK_DEFAULT_MS
    if timeout_ms is not None and timeout_ms > 0:
        base = max(base, int(timeout_ms))
    return max(base, _LEASE_LOCK_MIN_MS)


async def _ensure_lease_lock_table(*, engine: Any) -> None:
    from sqlalchemy import text

    cache_key = _engine_cache_key(engine)
    async with _LEASE_TABLE_INIT_GUARD:
        if cache_key in _LEASE_TABLE_READY:
            return

        create_sql = (
            f"CREATE TABLE IF NOT EXISTS {_LEASE_LOCK_TABLE_NAME} ("
            "lock_key VARCHAR(512) PRIMARY KEY, "
            "owner_token VARCHAR(128) NOT NULL, "
            "expires_at_ms BIGINT NOT NULL"
            ")"
        )
        async with engine.begin() as conn:
            await conn.execute(text(create_sql))

        _LEASE_TABLE_READY.add(cache_key)


async def _try_insert_lease_row(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
    expires_at_ms: int,
) -> bool:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"INSERT INTO {_LEASE_LOCK_TABLE_NAME} (lock_key, owner_token, expires_at_ms) "
                    "VALUES (:lock_key, :owner_token, :expires_at_ms)"
                ),
                {
                    "lock_key": lock_key,
                    "owner_token": owner_token,
                    "expires_at_ms": expires_at_ms,
                },
            )
        return True
    except IntegrityError:
        return False


async def _try_takeover_expired_lease_row(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
    expires_at_ms: int,
    now_ms: int,
) -> bool:
    from sqlalchemy import text

    async with engine.begin() as conn:
        result = await conn.execute(
            text(
                f"UPDATE {_LEASE_LOCK_TABLE_NAME} "
                "SET owner_token = :owner_token, expires_at_ms = :expires_at_ms "
                "WHERE lock_key = :lock_key AND expires_at_ms <= :now_ms"
            ),
            {
                "lock_key": lock_key,
                "owner_token": owner_token,
                "expires_at_ms": expires_at_ms,
                "now_ms": now_ms,
            },
        )
        return bool(getattr(result, "rowcount", 0) and int(result.rowcount) > 0)


async def _refresh_lease_row(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
    expires_at_ms: int,
) -> bool:
    from sqlalchemy import text

    async with engine.begin() as conn:
        result = await conn.execute(
            text(
                f"UPDATE {_LEASE_LOCK_TABLE_NAME} "
                "SET expires_at_ms = :expires_at_ms "
                "WHERE lock_key = :lock_key AND owner_token = :owner_token"
            ),
            {
                "lock_key": lock_key,
                "owner_token": owner_token,
                "expires_at_ms": expires_at_ms,
            },
        )
        return bool(getattr(result, "rowcount", 0) and int(result.rowcount) > 0)


async def _release_lease_row(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
) -> None:
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"DELETE FROM {_LEASE_LOCK_TABLE_NAME} "
                "WHERE lock_key = :lock_key AND owner_token = :owner_token"
            ),
            {
                "lock_key": lock_key,
                "owner_token": owner_token,
            },
        )


async def _acquire_table_lease_lock(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
    lease_ms: int,
    timeout_ms: int | None,
) -> None:
    await _ensure_lease_lock_table(engine=engine)

    deadline = None
    if timeout_ms is not None and timeout_ms > 0:
        deadline = time.monotonic() + (float(timeout_ms) / 1000.0)

    while True:
        now_ms = int(time.time() * 1000)
        expires_at_ms = now_ms + lease_ms
        inserted = await _try_insert_lease_row(
            engine=engine,
            lock_key=lock_key,
            owner_token=owner_token,
            expires_at_ms=expires_at_ms,
        )
        if inserted:
            return

        took_over = await _try_takeover_expired_lease_row(
            engine=engine,
            lock_key=lock_key,
            owner_token=owner_token,
            expires_at_ms=expires_at_ms,
            now_ms=now_ms,
        )
        if took_over:
            return

        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"Distributed lock timeout (lease table): {lock_key}")
        await asyncio.sleep(_LEASE_LOCK_POLL_INTERVAL_SEC)


async def _lease_heartbeat_loop(
    *,
    engine: Any,
    lock_key: str,
    owner_token: str,
    lease_ms: int,
    stop_event: asyncio.Event,
) -> None:
    heartbeat_interval = max(_LEASE_HEARTBEAT_MIN_SEC, (lease_ms / 1000.0) * _LEASE_HEARTBEAT_RATIO)
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=heartbeat_interval)
            break
        except asyncio.TimeoutError:
            pass

        expires_at_ms = int(time.time() * 1000) + lease_ms
        refreshed = await _refresh_lease_row(
            engine=engine,
            lock_key=lock_key,
            owner_token=owner_token,
            expires_at_ms=expires_at_ms,
        )
        if not refreshed:
            raise RuntimeError(f"Distributed lock lease lost for key: {lock_key}")


@asynccontextmanager
async def _acquire_table_based_distributed_lock(
    *,
    lock_key: str,
    engine: Any,
    timeout_ms: int | None,
) -> Any:
    if engine is None:
        raise RuntimeError("Distributed lock lease-table requires async engine bind")

    owner_token = uuid.uuid4().hex
    lease_ms = _resolve_lease_ms(timeout_ms)
    await _acquire_table_lease_lock(
        engine=engine,
        lock_key=lock_key,
        owner_token=owner_token,
        lease_ms=lease_ms,
        timeout_ms=timeout_ms,
    )

    stop_event = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        _lease_heartbeat_loop(
            engine=engine,
            lock_key=lock_key,
            owner_token=owner_token,
            lease_ms=lease_ms,
            stop_event=stop_event,
        )
    )

    try:
        yield
        if heartbeat_task.done():
            heartbeat_exc = heartbeat_task.exception()
            if heartbeat_exc is not None:
                raise heartbeat_exc
    finally:
        stop_event.set()
        if not heartbeat_task.done():
            heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        except Exception as heartbeat_error:
            logger.warning("[DistributedLock] lease heartbeat stopped with error: %s", heartbeat_error)
        try:
            await _release_lease_row(
                engine=engine,
                lock_key=lock_key,
                owner_token=owner_token,
            )
        except Exception as release_error:
            logger.warning("[DistributedLock] lease release failed: key=%s error=%s", lock_key, release_error)


async def _acquire_pg_advisory_lock(
    *,
    db_session: Any,
    advisory_key: int,
    timeout_ms: int | None,
    normalized_key: str | None = None,
) -> None:
    from sqlalchemy import text

    async def _try_lock_once() -> bool:
        result = await db_session.execute(
            text("SELECT pg_try_advisory_lock(:lock_key)"),
            {"lock_key": advisory_key},
        )
        acquired = bool(result.scalar())
        commit = getattr(db_session, "commit", None)
        if callable(commit):
            await commit()
        return acquired

    if timeout_ms and timeout_ms > 0:
        deadline = time.monotonic() + (float(timeout_ms) / 1000.0)
        while True:
            if await _try_lock_once():
                return

            now = time.monotonic()
            if now >= deadline:
                break
            await asyncio.sleep(min(_PG_LOCK_POLL_INTERVAL_SEC, max(0.0, deadline - now)))
        if normalized_key is not None and _is_tool_lock_key(normalized_key) and timeout_ms and timeout_ms > 0:
            await _cleanup_stale_postgres_tool_advisory_locks(
                db_session=db_session,
                advisory_key=advisory_key,
                normalized_key=normalized_key,
                min_idle_ms=max(int(timeout_ms), 1),
            )
            if await _try_lock_once():
                return
        raise TimeoutError(f"Distributed lock timeout (postgres advisory): {advisory_key}")
        return

    await db_session.execute(
        text("SELECT pg_advisory_lock(:lock_key)"),
        {"lock_key": advisory_key},
    )
    commit = getattr(db_session, "commit", None)
    if callable(commit):
        await commit()


async def _release_pg_advisory_lock(*, db_session: Any, advisory_key: int) -> None:
    from sqlalchemy import text

    try:
        await db_session.execute(
            text("SELECT pg_advisory_unlock(:lock_key)"),
            {"lock_key": advisory_key},
        )
        commit = getattr(db_session, "commit", None)
        if callable(commit):
            await commit()
    except Exception as exc:
        logger.warning("[DistributedLock] postgres advisory unlock failed: key=%s error=%s", advisory_key, exc)


async def _commit_if_supported(conn: Any) -> None:
    commit = getattr(conn, "commit", None)
    if callable(commit):
        await commit()


async def _cleanup_pg_advisory_connection(conn: Any) -> None:
    from sqlalchemy import text

    pending_error: BaseException | None = None
    try:
        try:
            await asyncio.shield(conn.execute(text("SELECT pg_advisory_unlock_all()")))
            await asyncio.shield(_commit_if_supported(conn))
        except BaseException as exc:
            pending_error = exc
        try:
            await asyncio.shield(conn.close())
        except BaseException as exc:
            if pending_error is None:
                pending_error = exc
            else:
                logger.warning("[DistributedLock] postgres advisory connection close failed during cleanup: %s", exc)
    finally:
        if pending_error is not None:
            raise pending_error


_ADVISORY_LOCK_ENGINE_CACHE: dict[str, Any] = {}
_ADVISORY_LOCK_ENGINE_GUARD = asyncio.Lock()


def _engine_uses_null_pool(engine: Any) -> bool:
    try:
        from sqlalchemy.pool import NullPool

        sync_engine = getattr(engine, "sync_engine", None)
        pool = getattr(sync_engine, "pool", None)
        return isinstance(pool, NullPool)
    except Exception:
        return False


async def _resolve_advisory_lock_engine(resolved_engine: Any) -> Any:
    """Return an engine whose connections are not shared with the request pool.

    A session advisory lock pins its connection for the whole lock lifetime.
    Borrowing that connection from the shared pool (``engine.connect()``) removes
    one pooled connection per held lock: measured 26 of 41 backend connections
    pinned idle by scheduler-ownership locks, leaving the pool permanently short
    and producing multi-hour ``db.pool.checkin`` tails. A NullPool engine keeps
    the same advisory-lock semantics while leaving the shared pool untouched.
    """
    if resolved_engine is None or _engine_uses_null_pool(resolved_engine):
        return resolved_engine
    url = getattr(resolved_engine, "url", None)
    if url is None:
        return resolved_engine
    try:
        # str(url) masks the password; the dedicated engine must authenticate
        # with the real credentials, so render the URL unmasked.
        connect_url = url.render_as_string(hide_password=False)
    except Exception:
        return resolved_engine
    cache_key = _hash_lock_key_to_hex(connect_url)
    cached = _ADVISORY_LOCK_ENGINE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    async with _ADVISORY_LOCK_ENGINE_GUARD:
        cached = _ADVISORY_LOCK_ENGINE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import NullPool

            lock_engine = create_async_engine(connect_url, poolclass=NullPool)
        except Exception as exc:
            logger.warning(
                "[DistributedLock] advisory lock NullPool engine unavailable; using resolved engine: %s",
                exc,
            )
            return resolved_engine
        _ADVISORY_LOCK_ENGINE_CACHE[cache_key] = lock_engine
        return lock_engine


async def _acquire_mysql_named_lock(
    *,
    db_session: Any,
    lock_key: str,
    timeout_ms: int | None,
) -> None:
    from sqlalchemy import text

    timeout_sec = 0.0
    if timeout_ms is None:
        timeout_sec = 30.0
    elif timeout_ms > 0:
        timeout_sec = min(float(timeout_ms) / 1000.0, 300.0)

    result = await db_session.execute(
        text("SELECT GET_LOCK(:lock_key, :timeout_seconds)"),
        {"lock_key": lock_key, "timeout_seconds": timeout_sec},
    )
    acquired = result.scalar()
    if acquired in {1, True}:
        return
    if acquired in {0, False}:
        raise TimeoutError(f"Distributed lock timeout (mysql named lock): {lock_key}")
    raise RuntimeError(f"Distributed lock acquisition failed (mysql named lock): {lock_key}")


async def _release_mysql_named_lock(*, db_session: Any, lock_key: str) -> None:
    from sqlalchemy import text

    try:
        await db_session.execute(
            text("SELECT RELEASE_LOCK(:lock_key)"),
            {"lock_key": lock_key},
        )
    except Exception as exc:
        logger.warning("[DistributedLock] mysql named unlock failed: key=%s error=%s", lock_key, exc)


@asynccontextmanager
async def acquire_distributed_lock(
    *,
    key: str,
    db_session: Any = None,
    engine: Any = None,
    timeout_ms: int | None = None,
) -> Any:
    normalized_key = _normalize_lock_key(key)
    if not normalized_key:
        yield
        return

    resolved_engine = _resolve_async_engine(db_session=db_session, engine=engine)
    dialect_name = _resolve_db_dialect_name(db_session=db_session, engine=engine or resolved_engine)

    if dialect_name in {"postgresql", "postgres"}:
        advisory_key = _hash_lock_key_to_int64(normalized_key)
        advisory_lock_ready = False

        if resolved_engine is not None:
            from sqlalchemy import text as _sa_text

            try:
                lock_engine = await _resolve_advisory_lock_engine(resolved_engine)
                conn = await lock_engine.connect()
                try:
                    try:
                        await asyncio.shield(conn.execute(_sa_text("SELECT pg_advisory_unlock_all()")))
                        await asyncio.shield(_commit_if_supported(conn))
                    except Exception:
                        pass

                    await _acquire_pg_advisory_lock(
                        db_session=conn,
                        advisory_key=advisory_key,
                        timeout_ms=timeout_ms,
                        normalized_key=normalized_key,
                    )
                    advisory_lock_ready = True
                    hold_started_at = time.perf_counter()
                    try:
                        yield
                    finally:
                        _log_distributed_lock_hold_if_slow(
                            lock_backend="postgres_advisory_engine",
                            normalized_key=normalized_key,
                            advisory_key=advisory_key,
                            started_at=hold_started_at,
                        )
                        try:
                            await _release_pg_advisory_lock(db_session=conn, advisory_key=advisory_key)
                        except Exception as rel_err:
                            logger.warning(
                                "[DistributedLock] advisory unlock failed, forcing unlock_all: key=%s err=%s",
                                advisory_key,
                                rel_err,
                            )
                            try:
                                await asyncio.shield(conn.execute(_sa_text("SELECT pg_advisory_unlock_all()")))
                                await asyncio.shield(_commit_if_supported(conn))
                            except Exception:
                                pass
                    return
                except Exception as pg_lock_error:
                    if advisory_lock_ready:
                        raise
                    if isinstance(pg_lock_error, TimeoutError):
                        logger.warning(
                            "[DistributedLock] postgres advisory lock timed out; refusing lease-table fallback: %s",
                            pg_lock_error,
                        )
                        raise
                    logger.warning(
                        "[DistributedLock] postgres advisory lock failed; fallback to lease-table lock: %s",
                        pg_lock_error,
                    )
                finally:
                    await _cleanup_pg_advisory_connection(conn)
            except Exception as conn_err:
                if advisory_lock_ready:
                    raise
                if isinstance(conn_err, TimeoutError):
                    raise
                logger.warning(
                    "[DistributedLock] postgres engine.connect() failed; fallback to lease-table lock: %s",
                    conn_err,
                )
        elif db_session is not None:
            try:
                await _acquire_pg_advisory_lock(
                    db_session=db_session,
                    advisory_key=advisory_key,
                    timeout_ms=timeout_ms,
                    normalized_key=normalized_key,
                )
                advisory_lock_ready = True
                hold_started_at = time.perf_counter()
                try:
                    yield
                finally:
                    _log_distributed_lock_hold_if_slow(
                        lock_backend="postgres_advisory_session",
                        normalized_key=normalized_key,
                        advisory_key=advisory_key,
                        started_at=hold_started_at,
                    )
                    await _release_pg_advisory_lock(db_session=db_session, advisory_key=advisory_key)
                return
            except Exception as pg_lock_error:
                if advisory_lock_ready:
                    raise
                if isinstance(pg_lock_error, TimeoutError):
                    logger.warning(
                        "[DistributedLock] postgres advisory lock via db_session timed out; refusing lease-table fallback: %s",
                        pg_lock_error,
                    )
                    raise
                logger.warning(
                    "[DistributedLock] postgres advisory lock via db_session failed; fallback to lease-table lock: %s",
                    pg_lock_error,
                )

        async with _acquire_table_based_distributed_lock(
            lock_key=normalized_key,
            engine=resolved_engine,
            timeout_ms=timeout_ms,
        ):
            yield
        return

    if dialect_name in {"mysql", "mariadb"}:
        lock_key = _build_mysql_lock_key(normalized_key)
        mysql_lock_ready = False

        if resolved_engine is not None:
            conn = await resolved_engine.connect()
            try:
                try:
                    await _acquire_mysql_named_lock(
                        db_session=conn,
                        lock_key=lock_key,
                        timeout_ms=timeout_ms,
                    )
                    mysql_lock_ready = True
                    try:
                        yield
                    finally:
                        await _release_mysql_named_lock(db_session=conn, lock_key=lock_key)
                    return
                except Exception as mysql_lock_error:
                    if mysql_lock_ready:
                        raise
                    logger.warning(
                        "[DistributedLock] mysql named lock failed; fallback to lease-table lock: %s",
                        mysql_lock_error,
                    )
            finally:
                await conn.close()
        elif db_session is not None:
            try:
                await _acquire_mysql_named_lock(
                    db_session=db_session,
                    lock_key=lock_key,
                    timeout_ms=timeout_ms,
                )
                mysql_lock_ready = True
                try:
                    yield
                finally:
                    await _release_mysql_named_lock(db_session=db_session, lock_key=lock_key)
                return
            except Exception as mysql_lock_error:
                if mysql_lock_ready:
                    raise
                logger.warning(
                    "[DistributedLock] mysql named lock failed; fallback to lease-table lock: %s",
                    mysql_lock_error,
                )

        async with _acquire_table_based_distributed_lock(
            lock_key=normalized_key,
            engine=resolved_engine,
            timeout_ms=timeout_ms,
        ):
            yield
        return

    async with _acquire_table_based_distributed_lock(
        lock_key=normalized_key,
        engine=resolved_engine,
        timeout_ms=timeout_ms,
    ):
        yield


__all__ = ["acquire_distributed_lock"]
