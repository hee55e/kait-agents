# 파일명: core/orchestration/graph/edges/linear.py
"""
LinearEdge - 순차 실행 엣지
가장 단순한 엣지 타입: 무조건 다음 노드로 진행
"""

import logging
from typing import Any

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase

logger = logging.getLogger(__name__)


class LinearEdge(EdgeBase):
    """
    선형 엣지 - 무조건 다음 노드로 전달

    기존 next_node_id와 동일한 동작
    조건 없이 항상 지정된 다음 노드로 진행
    """

    def __init__(self, source_node_id: str, target_node_id: str, metadata: dict[str, Any] = None):
        """
        Args:
            source_node_id: 출발 노드 ID
            target_node_id: 목표 노드 ID
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)
        self.target_node_id = target_node_id
        self.priority = config.EDGE_PRIORITY_LINEAR  # 선형은 항상 마지막 폴백

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        항상 target_node_id를 반환

        Args:
            context: 실행 컨텍스트 (무시됨)

        Returns:
            target_node_id를 포함한 리스트
        """
        if self.target_node_id:
            logger.debug(f"[LinearEdge] {self.source_node_id} -> {self.target_node_id}")
            return [self.target_node_id]
        else:
            logger.debug(f"[LinearEdge] {self.source_node_id} -> END (no target)")
            return []  # 다음 노드 없음 = 종료
