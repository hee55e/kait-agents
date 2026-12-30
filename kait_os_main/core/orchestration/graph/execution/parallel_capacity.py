"""Task-owned leases for global graph parallel capacity.

Context variables are copied into child tasks. A bare boolean therefore cannot
prove that the current task owns a semaphore slot. This module binds every
lease to the acquiring task and supports an explicit parent-to-children
capacity handoff while a nested parallel group runs.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import AsyncIterator, Literal


@dataclass(slots=True)
class ParallelCapacityLease:
    semaphore: asyncio.Semaphore
    owner_task: asyncio.Task
    state: Literal["held", "suspended", "retired"] = "held"

    def is_owned_by_current_task(self, semaphore: asyncio.Semaphore) -> bool:
        return (
            self.state == "held"
            and self.semaphore is semaphore
            and self.owner_task is asyncio.current_task()
        )

    def release_for_nested_group(self) -> None:
        if self.state != "held":
            raise RuntimeError("Parallel capacity lease is not held")
        self.semaphore.release()
        self.state = "suspended"

    async def reacquire_after_nested_group(self) -> None:
        if self.state in {"held", "retired"}:
            return
        try:
            await self.semaphore.acquire()
        except asyncio.CancelledError:
            self.state = "retired"
            raise
        self.state = "held"

    def retire(self) -> None:
        if self.state == "held":
            self.semaphore.release()
        self.state = "retired"


_CURRENT_PARALLEL_CAPACITY_LEASE: ContextVar[ParallelCapacityLease | None] = ContextVar(
    "graph_current_parallel_capacity_lease",
    default=None,
)


@asynccontextmanager
async def parallel_capacity_slot(
    semaphore: asyncio.Semaphore | None,
) -> AsyncIterator[None]:
    """Acquire one task-owned slot, allowing only same-task reentrancy."""
    if semaphore is None:
        yield
        return

    current = _CURRENT_PARALLEL_CAPACITY_LEASE.get()
    if current is not None and current.is_owned_by_current_task(semaphore):
        yield
        return

    await semaphore.acquire()
    owner_task = asyncio.current_task()
    if owner_task is None:
        semaphore.release()
        raise RuntimeError("Parallel capacity requires a running asyncio task")

    lease = ParallelCapacityLease(semaphore=semaphore, owner_task=owner_task)
    token = _CURRENT_PARALLEL_CAPACITY_LEASE.set(lease)
    try:
        yield
    finally:
        lease.retire()
        _CURRENT_PARALLEL_CAPACITY_LEASE.reset(token)


def suspend_current_parallel_capacity(
    semaphore: asyncio.Semaphore | None,
) -> ParallelCapacityLease | None:
    """Release the current task's slot before it waits for nested children."""
    if semaphore is None:
        return None
    lease = _CURRENT_PARALLEL_CAPACITY_LEASE.get()
    if lease is None or not lease.is_owned_by_current_task(semaphore):
        return None
    lease.release_for_nested_group()
    return lease


@asynccontextmanager
async def suspend_parallel_capacity_while_awaiting(
    semaphore: asyncio.Semaphore | None,
) -> AsyncIterator[None]:
    """Hand the current task's slot to nested children without descendant bypass."""
    lease = suspend_current_parallel_capacity(semaphore)
    try:
        yield
    except asyncio.CancelledError:
        if lease is not None:
            lease.retire()
        raise
    except BaseException:
        if lease is not None:
            await lease.reacquire_after_nested_group()
        raise
    else:
        if lease is not None:
            await lease.reacquire_after_nested_group()


__all__ = [
    "ParallelCapacityLease",
    "parallel_capacity_slot",
    "suspend_current_parallel_capacity",
    "suspend_parallel_capacity_while_awaiting",
]
