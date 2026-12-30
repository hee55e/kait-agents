"""Fixed live runtime capabilities for overflow and hybrid recovery.

Assembly may capture its narrow source. Recovery code receives only five ports;
there is no processor getter, dispatch table, policy callback or DB auto-commit.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.orchestration.dependencies import OrchestrationUnitOfWorkPort
from kait_os_main.core.execution.processor_types.llm.budget import TokenBudgetManager

DbPolicy = Literal["processor_required_open", "hybrid_callable_open"]


@dataclass(frozen=True)
class DbPhaseLease:
    db_session: AsyncSession | None
    owned: bool


class ReadIdentity(Protocol):
    def __call__(self, session_id_str: str | None, /) -> tuple[UUID | None, UUID | None]: ...


class OpenDbPhase(Protocol):
    def __call__(self, purpose: str, *, policy: DbPolicy) -> AbstractAsyncContextManager[DbPhaseLease]: ...


class Rollback(Protocol):
    def __call__(self, *, context: str, error: Exception | None = None) -> Awaitable[None]: ...


class RuntimeSource(Protocol):
    db: AsyncSession | None
    unit_of_work: OrchestrationUnitOfWorkPort | None
    session_id: object
    ai_instance_id: object
    _token_budget_manager: TokenBudgetManager

    def _rollback_failed_transaction(self, *, context: str, error: Exception | None = None) -> Awaitable[None]: ...


@dataclass(frozen=True)
class OverflowRuntime:
    read_identity: ReadIdentity
    open_db_phase: OpenDbPhase
    read_uow: Callable[[], OrchestrationUnitOfWorkPort | None]
    read_budget_manager: Callable[[], TokenBudgetManager]
    rollback: Rollback


def bind_runtime(source: RuntimeSource) -> OverflowRuntime:
    """Bind without reading mutable runtime attributes; each port reads at use."""
    def read_identity(session_id_str: str | None, /) -> tuple[UUID | None, UUID | None]:
        session_uuid = coerce_uuid(session_id_str)
        if session_uuid is None:
            session_uuid = coerce_uuid(getattr(source, "session_id", None))
        ai_uuid = coerce_uuid(getattr(source, "ai_instance_id", None))
        return session_uuid, ai_uuid

    @asynccontextmanager
    async def open_db_phase(purpose: str, *, policy: DbPolicy):
        db = getattr(source, "db", None)
        if db is not None:
            yield DbPhaseLease(db, False)
            return
        unit_of_work = getattr(source, "unit_of_work", None)
        if policy == "hybrid_callable_open":
            open_phase = getattr(unit_of_work, "open", None)
            if not callable(open_phase):
                yield DbPhaseLease(None, False)
                return
        elif policy == "processor_required_open":
            if unit_of_work is None:
                yield DbPhaseLease(None, False)
                return
            open_phase = unit_of_work.open
        else:
            raise ValueError(f"Unsupported overflow DB policy: {policy}")
        async with open_phase(purpose) as phase_db:
            yield DbPhaseLease(phase_db, True)

    return OverflowRuntime(
        read_identity=read_identity,
        open_db_phase=open_db_phase,
        read_uow=lambda: getattr(source, "unit_of_work", None),
        read_budget_manager=lambda: source._token_budget_manager,
        rollback=lambda *, context, error=None: source._rollback_failed_transaction(context=context, error=error),
    )
