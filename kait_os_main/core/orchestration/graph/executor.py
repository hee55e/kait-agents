# 파일명: core/orchestration/graph/executor.py
"""
GraphExecutor - 그래프 실행 엔진
노드 순회, 프로세서 실행, 조건 평가를 담당
"""

from __future__ import annotations

import logging
from typing import Any

from .execution.branch_runner import BranchRunner
from .execution.checkpoint_manager import CheckpointManager
from .execution.concurrency import get_global_parallel_semaphore
from .execution.finalizer import ExecutionFinalizer
from .execution.interrupt_manager import InterruptManager
from .execution.node_router import NodeRouter
from .execution.node_utils import get_processor_attr
from .execution.parallel_executor import ParallelExecutor
from .execution.traversal_state import TraversalState
from .execution_context import ExecutionContext
from .executor_mixins import (
    GraphExecutorCheckpointMixin,
    GraphExecutorExecutionMixin,
    GraphExecutorFinalizationMixin,
    GraphExecutorNodeStreamMixin,
    GraphExecutorParallelMixin,
    GraphExecutorRuntimeMixin,
)
from .nodes.registry import NodeTypeRegistry

logger = logging.getLogger(__name__)


class GraphExecutor(
    GraphExecutorExecutionMixin,
    GraphExecutorParallelMixin,
    GraphExecutorFinalizationMixin,
    GraphExecutorRuntimeMixin,
    GraphExecutorNodeStreamMixin,
    GraphExecutorCheckpointMixin,
):
    """Graph execution orchestrator (façade over execution mixins).

    핵심 목적
    --------
    믹스인에 분산된 실행 책임을 `GraphExecutor` 단일 진입점 관점에서
    이해할 수 있도록 라이프사이클을 고정한다.

    High-level sequence (execute_graph)
    -----------------------------------
    1) validate graph
    2) initialize execution context (+ repositories/checkpoint wiring)
    3) build loop dependencies (router/state/emitters)
    4) run traversal loop (node routing / branch / merge / interrupt)
    5) finalize and cleanup runtime state

    참고
    ----
    - 상세 알고리즘은 mixin / execution/* 모듈이 담당한다.
    - 본 클래스는 "조립/흐름"과 "공유 런타임 의존성"을 명확히 유지한다.
    """

    # Guardrail: protect against unexpected cyclic traversal explosion.
    EMERGENCY_MAX_VISITS = 100

    def __init__(
        self,
        db=None,
        user_repo=None,
        checkpoint_store=None,
        unit_of_work=None,
    ):
        # Infrastructure dependencies
        self.db = db
        self.unit_of_work = unit_of_work
        self._user_repo = user_repo
        self.edge_manager = None

        # Runtime checkpoint / interrupt integration. The UoW path opens a fresh
        # checkpoint store only for save/load/delete operations; no store may keep
        # a graph/provider-wait session alive.
        self.checkpoint_manager = CheckpointManager(checkpoint_store, db) if checkpoint_store else None
        if checkpoint_store or unit_of_work is not None:
            logger.info("[GraphExecutor] Checkpoint/Interrupt support enabled.")

        # Per-run state (set during execute_graph, cleared in final cleanup)
        self._current_ctx: ExecutionContext | None = None
        self._current_state: TraversalState | None = None

        # Node routing infrastructure
        self.node_registry = NodeTypeRegistry.get_initialized_instance()
        self.node_router = NodeRouter(self.node_registry)

        # Parallel/branch/finalization executors share one semaphore for global throttling
        self._parallel_semaphore = get_global_parallel_semaphore()
        self.branch_runner = BranchRunner(
            self.node_router,
            parallel_semaphore=self._parallel_semaphore,
            unit_of_work=unit_of_work,
        )
        self.parallel_executor = ParallelExecutor(
            self.branch_runner,
            parallel_semaphore=self._parallel_semaphore,
            unit_of_work=unit_of_work,
        )
        self.finalizer = ExecutionFinalizer()
        self.interrupt_manager = InterruptManager(self.finalizer)

        # Suspended branch bookkeeping (await/HITL merge semantics)
        self._pending_suspended_branches = 0
        self._suspended_branch_ids: set[str] = set()

    def _get_proc_attr(self, processor: Any, attr: str, default: Any = None) -> Any:
        return get_processor_attr(processor, attr, default)

    def build_interrupted_event(self, reason: str = "cancelled", *, error: BaseException | None = None) -> Any | None:
        last_node_id = self._current_state.last_executed_node_id if self._current_state else None
        return self.interrupt_manager.build_interrupted_event(self._current_ctx, last_node_id, reason, error=error)

    @property
    def user_repo(self):
        if self._user_repo:
            return self._user_repo
        if self.db:
            from .repositories.sqlalchemy_impl import SQLAlchemyUserRepository

            return SQLAlchemyUserRepository(self.db)

        logger.debug("[GraphExecutor] user_repo is None - user context will be unavailable")
        return None
