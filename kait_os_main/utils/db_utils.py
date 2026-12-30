"""
Database utilities for consistent session management.

Provides context managers and decorators for safe database operations
with automatic transaction handling and rollback on errors.
"""

import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from functools import wraps
from typing import Any, TypeVar

from sqlalchemy.exc import IllegalStateChangeError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import AsyncSessionLocal

logger = logging.getLogger(__name__)

T = TypeVar("T")


@asynccontextmanager
async def get_db_session():
    """
    Context manager for database sessions with automatic cleanup.

    Usage:
        async with get_db_session() as db:
            # Your database operations
            result = await crud.get_something(db, id)

    Automatically handles:
    - Session creation and cleanup
    - Rollback on exceptions
    - Proper session closure
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def transactional_session(db: AsyncSession | None = None):
    """
    Context manager for transactional operations.

    If a session is provided, uses it without committing.
    If no session is provided, creates a new one with auto-commit.

    Args:
        db: Optional existing database session

    Usage:
        # With existing session (no auto-commit)
        async with transactional_session(db) as session:
            await crud.create_item(session, data)

        # Without existing session (auto-commit)
        async with transactional_session() as session:
            await crud.create_item(session, data)
    """
    if db is not None:
        # Use existing session, don't commit
        yield db
    else:
        # Create new session with auto-commit
        async with get_db_session() as session:
            yield session


def with_db_session(func: Callable) -> Callable:
    """
    Decorator that provides a database session to a function.

    Usage:
        @with_db_session
        async def my_function(db: AsyncSession, param1, param2):
            result = await crud.get_something(db, param1)
            return result

        # Call without providing db
        result = await my_function(param1='value1', param2='value2')
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Check if 'db' is already in kwargs
        if "db" in kwargs and kwargs["db"] is not None:
            # Use existing session
            return await func(*args, **kwargs)
        else:
            # Create new session
            async with get_db_session() as db:
                kwargs["db"] = db
                return await func(*args, **kwargs)

    return wrapper


def with_transaction(func: Callable) -> Callable:
    """
    Decorator that wraps a function in a database transaction.

    Automatically commits on success and rolls back on failure.

    Usage:
        @with_transaction
        async def create_with_related(db: AsyncSession, data):
            parent = await crud.create_parent(db, data.parent)
            child = await crud.create_child(db, data.child, parent.id)
            return parent, child
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        # Extract db session from args or kwargs
        db = None
        for arg in args:
            if isinstance(arg, AsyncSession):
                db = arg
                break
        if db is None:
            db = kwargs.get("db")

        if db is None:
            # No session provided, create new one with transaction
            async with get_db_session() as session:
                kwargs["db"] = session
                return await func(*args, **kwargs)
        else:
            # Session provided, use savepoint for nested transaction
            async with db.begin_nested():
                try:
                    result = await func(*args, **kwargs)
                    return result
                except Exception:
                    # Savepoint will be rolled back automatically
                    raise

    return wrapper


async def bulk_insert(db: AsyncSession, model_class: Any, data_list: list, batch_size: int = 100) -> int:
    """
    Efficiently insert multiple records in batches.

    Args:
        db: Database session
        model_class: SQLAlchemy model class
        data_list: List of dictionaries with data to insert
        batch_size: Number of records to insert per batch

    Returns:
        Number of records inserted

    Usage:
        records = [
            {"name": "Item1", "value": 10},
            {"name": "Item2", "value": 20},
        ]
        count = await bulk_insert(db, MyModel, records)
    """
    total_inserted = 0

    try:
        for i in range(0, len(data_list), batch_size):
            batch = data_list[i : i + batch_size]
            instances = [model_class(**data) for data in batch]
            db.add_all(instances)
            await db.flush()
            total_inserted += len(instances)

        await db.commit()
        logger.info(f"Bulk inserted {total_inserted} records")
        return total_inserted

    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Bulk insert failed: {e}")
        raise


async def safe_commit(db: AsyncSession) -> bool:
    """
    Safely commit a transaction with error handling.

    Args:
        db: Database session

    Returns:
        True if commit succeeded, False otherwise

    Usage:
        if await safe_commit(db):
            logger.info("Changes saved")
        else:
            logger.error("Failed to save changes")
    """
    try:
        await db.commit()
        return True
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Commit failed: {e}")
        return False


async def refresh_instance(db: AsyncSession, instance: Any) -> Any:
    """
    Safely refresh a database instance.

    Args:
        db: Database session
        instance: SQLAlchemy model instance

    Returns:
        Refreshed instance or None if refresh failed
    """
    try:
        await db.refresh(instance)
        return instance
    except SQLAlchemyError as e:
        logger.error(f"Failed to refresh instance: {e}")
        return None


class DatabaseTransaction:
    """
    Context manager class for complex transaction management.

    Supports nested transactions with savepoints.

    Usage:
        async with DatabaseTransaction() as tx:
            await crud.create_item(tx.session, data1)

            # Nested transaction with savepoint
            async with tx.savepoint():
                await crud.create_item(tx.session, data2)
                # This can be rolled back independently
    """

    def __init__(self, session: AsyncSession | None = None):
        self._external_session = session
        self._session = None
        self._transaction = None

    @property
    def session(self) -> AsyncSession:
        """Get the current session."""
        return self._session or self._external_session

    async def __aenter__(self):
        if self._external_session:
            self._session = self._external_session
        else:
            # Create session properly as async context manager
            self._session = AsyncSessionLocal()
            await self._session.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if not self._external_session and self._session:
            try:
                if exc_type:
                    await self._session.rollback()
                else:
                    await self._session.commit()
            finally:
                try:
                    await self._session.__aexit__(None, None, None)
                except IllegalStateChangeError as exc:
                    logger.warning("[DatabaseTransaction] Close failed: %s", exc)
                    with suppress(Exception):
                        await self._session.invalidate()
                    with suppress(Exception):
                        await self._session.close()

    @asynccontextmanager
    async def savepoint(self):
        """Create a savepoint for nested transaction."""
        async with self.session.begin_nested():
            yield self.session
