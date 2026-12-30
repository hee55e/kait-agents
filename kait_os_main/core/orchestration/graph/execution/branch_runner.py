"""Branch execution helpers for parallel edges."""

from __future__ import annotations

import asyncio

from .branch_runner_mixins import (
    BranchRunnerCoreMixin,
    BranchRunnerExecutionMixin,
    BranchRunnerIterationMixin,
    BranchRunnerNestedParallelMixin,
    BranchRunnerTransitionMixin,
)
from .node_router import NodeRouter


class BranchRunner(
    BranchRunnerExecutionMixin,
    BranchRunnerIterationMixin,
    BranchRunnerTransitionMixin,
    BranchRunnerNestedParallelMixin,
    BranchRunnerCoreMixin,
):
    """Executes a branch path until it reaches the merge node."""

    def __init__(
        self,
        node_router: NodeRouter,
        parallel_semaphore: asyncio.Semaphore | None = None,
        unit_of_work=None,
    ) -> None:
        self._node_router = node_router
        self._parallel_semaphore = parallel_semaphore
        self.unit_of_work = unit_of_work
