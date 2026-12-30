from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any


class SQLAlchemyOrchestrationUnitOfWork:
    """Open one bounded SQLAlchemy session for a single orchestration DB phase."""

    def __init__(self, session_factory: Any | None = None) -> None:
        self._session_factory = session_factory

    def _resolve_session_factory(self) -> Any:
        if self._session_factory is not None:
            return self._session_factory

        from kait_os_main.db_models.database import AsyncSessionLocal

        return AsyncSessionLocal

    @asynccontextmanager
    async def open(self, purpose: str) -> AsyncIterator[Any]:
        session_factory = self._resolve_session_factory()
        async with session_factory(purpose=purpose) as db:
            try:
                yield db
            except BaseException:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    await rollback()
                raise
