"Parallel branch execution utilities."

from __future__ import annotations

import asyncio

from .branch_runner import BranchRunner
from .parallel_executor_mixins import (
    ParallelExecutorBranchMixin,
    ParallelExecutorCoreMixin,
    ParallelExecutorEventLoopMixin,
    ParallelExecutorResultMixin,
)


class ParallelExecutor(
    ParallelExecutorCoreMixin,
    ParallelExecutorEventLoopMixin,
    ParallelExecutorBranchMixin,
    ParallelExecutorResultMixin,
):
    """Runs multiple branches concurrently until a merge point."""

    def __init__(
        self,
        branch_runner: BranchRunner,
        parallel_semaphore: asyncio.Semaphore | None = None,
        cancel_on_error: bool = False,
        unit_of_work=None,
    ) -> None:
        self._branch_runner = branch_runner
        self._parallel_semaphore = parallel_semaphore
        self._cancel_on_error = cancel_on_error
        self.unit_of_work = unit_of_work
