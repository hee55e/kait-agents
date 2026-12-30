"""Helpers for probing and isolating AsyncSession state without extra shared-session leakage."""

from __future__ import annotations

from contextlib import asynccontextmanager, suppress
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


_INVALID_TRANSACTION_ERROR_MARKERS = (
    "can't reconnect until invalid transaction is rolled back",
    "pending rollback",
    "invalid transaction",
)


def looks_like_invalid_transaction_error(error: BaseException | str) -> bool:
    """Return True for SQLAlchemy rollback-required transaction failures.

    This is a string-shape fallback for places that must recover after a lower
    layer swallowed the original SQLAlchemy exception type.
    """
    text = str(error).lower()
    return any(marker in text for marker in _INVALID_TRANSACTION_ERROR_MARKERS)


@asynccontextmanager
async def open_isolated_db_session(session: Any):
    """
    Yield a short-lived child AsyncSession bound to the same engine/connection source.

    Context filters are read-only boundaries. They must not share transaction/session
    state, because one failed read can force rollback and poison unrelated filters or
    later request work. When the input is not an AsyncSession, fall back to the input
    object unchanged so lightweight tests/non-SQL callers keep working.
    """
    if not isinstance(session, AsyncSession):
        yield session
        return

    bind = getattr(session, "bind", None)
    if bind is None:
        yield session
        return

    session_factory = async_sessionmaker(bind=bind, class_=type(session), expire_on_commit=False)
    child_session = session_factory()
    try:
        yield child_session
    except Exception:
        with suppress(Exception):
            await child_session.rollback()
        with suppress(Exception):
            await child_session.invalidate()
        raise
    finally:
        with suppress(Exception):
            await child_session.close()


async def release_read_phase(session: Any) -> bool:
    """End a read-only transaction so its pooled connection returns before external I/O.

    SSOT §2.8/§6: provider/network/queue waits must run with zero active checkout.
    Callers reopen a later bounded phase for the reads that must follow the wait.
    Non-SQL test doubles and sessions without an active transaction are untouched.
    """
    if session is None:
        return False

    in_transaction = getattr(session, "in_transaction", None)
    rollback = getattr(session, "rollback", None)
    if not callable(in_transaction) or not callable(rollback):
        return False

    try:
        if not in_transaction():
            return False
    except Exception:
        return False

    await rollback()
    return True


def is_db_session_usable(session: Any) -> bool:
    """
    Return False when a session is already in a rollback-required state.

    The check stays probe-only: it must not execute SQL or mutate session state.
    Unknown/sentinel objects are treated as usable so tests and non-SQL callers
    can still pass lightweight placeholders through the same code paths.
    """
    if session is None:
        return False

    try:
        if getattr(session, "is_active", True) is False:
            return False
    except Exception:
        return False

    try:
        sync_session = getattr(session, "sync_session", None)
        if sync_session is not None and getattr(sync_session, "is_active", True) is False:
            return False
    except Exception:
        return False

    try:
        get_transaction = getattr(session, "get_transaction", None)
        if callable(get_transaction):
            transaction = get_transaction()
            if transaction is not None and getattr(transaction, "is_active", True) is False:
                return False
    except Exception:
        return False

    return True
