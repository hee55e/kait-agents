"""
AwaitEdge - 다중 입력 대기 엣지 (Pull-based)

노드의 await_inputs 필드에서 자동 생성되는 엣지.
"이 노드는 특정 소스들이 모두 완료되어야 실행된다"는 의존성을 표현.

실제 await 조건 체크는 GraphExecutor에서 수행됨.
이 엣지는 시각화 및 그래프 구조 표현용.

Usage in node:
{
    "id": "generate_concepts",
    "type": "llm_node",
    "await_inputs": [
        {"source": "location_details", "include": true},
        {"source": "weather_details", "include": true},
        {"source": "genre", "include": false}  // 기다리지만 인풋에는 안 넣음
    ],
    "input_merge_strategy": "concat"  // or "dict", "list"
}
"""

import logging
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    AWAIT_DEPENDENCIES,
    AWAIT_RECEIVED,
    BRANCH_SUSPENSION_REASON,
    AWAITING_SOURCES,
    PARALLEL_EXECUTION_EDGES,
    SUSPENDED_TARGET,
)

logger = logging.getLogger(__name__)


class AwaitEdge(EdgeBase):
    """
    대기 엣지 - 다중 소스가 완료될 때까지 대기

    traverse()는 항상 target(s)를 반환.
    실제 await 조건 체크는 GraphExecutor._check_await_condition()에서 수행.

    Attributes:
        source_node_id: 소스 노드 ID (이 노드의 출력을 기다림)
        target_node_id: 타겟 노드 ID (실행될 노드) - 단일 타겟 또는 첫 번째 타겟
        targets: 다중 타겟 리스트 (병합된 await 엣지의 경우)
        include_in_input: True면 소스 출력을 타겟 인풋에 포함
    """

    def __init__(
        self, source_node_id: str, target_node_id: str, metadata: dict[str, Any] = None, include_in_input: bool = True
    ):
        """
        Args:
            source_node_id: 소스 노드 ID (기다릴 노드)
            target_node_id: 타겟 노드 ID (실행될 노드)
            metadata: 엣지 메타데이터 (targets 배열 포함 가능)
            include_in_input: 소스 출력을 타겟 인풋에 포함할지 여부
        """
        super().__init__(source_node_id, metadata)
        self.target_node_id = target_node_id
        self.include_in_input = include_in_input
        self.priority = config.EDGE_PRIORITY_LINEAR - 1  # linear보다 약간 높은 우선순위

        # 🔧 FIX: 병합된 await 엣지의 다중 타겟 지원
        # metadata에 targets 배열이 있으면 사용, 없으면 단일 타겟
        self.targets: list[str] = []
        if metadata:
            self.targets = metadata.get("targets", [])
        if not self.targets and target_node_id:
            self.targets = [target_node_id]

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        await 의존성이 충족된 타겟 노드만 반환.

        AwaitEdge는 타겟 노드의 모든 await 소스가 완료되었을 때만 타겟을 반환합니다.
        이를 통해 별도의 필터링 없이 엣지 자체에서 의존성을 관리합니다.

        Args:
            context: 실행 컨텍스트 (ctx: ExecutionContext 포함)

        Returns:
            의존성이 충족된 target_node_id(들) 리스트
            충족되지 않으면 빈 리스트 반환 (브랜치 중단)
        """
        # ctx가 edge_context에 포함되어 있으면 의존성 체크 수행
        ctx = context.get("ctx")
        targets_to_check = self.targets if self.targets else ([self.target_node_id] if self.target_node_id else [])

        if not targets_to_check:
            logger.debug(f"[AwaitEdge] {self.source_node_id} -> END (no target)")
            return []

        # ctx가 없으면 기존 동작 유지 (모든 타겟 반환)
        if not ctx:
            logger.debug(f"[AwaitEdge] {self.source_node_id} -> {targets_to_check} (no ctx, returning all targets)")
            return targets_to_check

        # 의존성이 충족된 타겟만 필터링
        ready_targets = []
        suspended_targets = []  # 의존성 미충족 타겟 추적

        deps = ctx.await_dependencies
        received = ctx.await_received

        for target in targets_to_check:
            if ctx.has_await_dependencies(target):
                target_deps = deps.get(target, [])
                target_received = received.get(target, {})
                is_satisfied = ctx.are_await_dependencies_satisfied(target)

                logger.debug(
                    f"[AwaitEdge] Target '{target}': deps={target_deps}, "
                    f"received={list(target_received.keys())}, satisfied={is_satisfied}"
                )

                if is_satisfied:
                    ready_targets.append(target)
                    logger.info(
                        f"[AwaitEdge] ✅ {self.source_node_id} -> {target}: "
                        f"await deps SATISFIED (include_in_input={self.include_in_input})"
                    )
                else:
                    # 의존성 미충족 - 이 타겟은 반환하지 않음
                    pending_sources = [s for s in target_deps if s not in target_received]
                    suspended_targets.append(
                        {
                            "target": target,
                            "awaiting_sources": pending_sources,
                        }
                    )
                    logger.info(
                        f"[AwaitEdge] ⏳ {self.source_node_id} -> {target}: "
                        f"await deps NOT satisfied, awaiting: {pending_sources}"
                    )
            else:
                # await 엣지는 의존성 등록이 필수 - 없으면 실행을 보류
                logger.warning(
                    "[AwaitEdge] %s -> %s: no await deps registered; skipping to avoid premature execution",
                    self.source_node_id,
                    target,
                )

        # ✅ 의존성 미충족으로 브랜치가 중단되는 경우 suspension 신호 설정
        if not ready_targets and suspended_targets:
            first_suspended = suspended_targets[0]
            context[BRANCH_SUSPENSION_REASON] = "await_dependencies"
            context[SUSPENDED_TARGET] = first_suspended["target"]
            context[AWAITING_SOURCES] = first_suspended["awaiting_sources"]
            logger.info(
                f"[AwaitEdge] 🔴 SUSPENDED: branch from '{self.source_node_id}' suspended, "
                f"awaiting {first_suspended['awaiting_sources']} for target '{first_suspended['target']}'"
            )

        # ✅ 여러 타겟이 동시에 ready면 병렬 실행으로 마킹
        if len(ready_targets) > 1:
            context[PARALLEL_EXECUTION_EDGES] = [(self.source_node_id, t) for t in ready_targets]
            logger.info(
                f"[AwaitEdge] 🔀 PARALLEL: {len(ready_targets)} targets ready from '{self.source_node_id}': {ready_targets}"
            )

        return ready_targets

    def get_type(self) -> str:
        """엣지 타입 반환"""
        return "await"
