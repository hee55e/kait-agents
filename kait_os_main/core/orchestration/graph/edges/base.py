# 파일명: core/orchestration/graph/edges/base.py
"""
EdgeBase - 모든 엣지 타입의 기본 인터페이스
최소한의 인터페이스로 확장성과 단순성 보장
"""

import logging
from abc import ABC, abstractmethod
from typing import Any

from kait_os_main.core.config import config

logger = logging.getLogger(__name__)


class EdgeBase(ABC):
    """
    엣지 기본 클래스

    모든 엣지는 이 인터페이스를 구현해야 함
    엣지는 현재 노드에서 다음 노드(들)로의 전환 로직을 캡슐화
    """

    def __init__(self, source_node_id: str, metadata: dict[str, Any] = None):
        """
        Args:
            source_node_id: 출발 노드 ID
            metadata: 엣지 메타데이터 (선택적)
        """
        self.source_node_id = source_node_id
        self.metadata = metadata or {}
        self.priority = config.EDGE_PRIORITY_LINEAR  # 기본 우선순위는 LINEAR

    @abstractmethod
    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        이 엣지를 통해 다음 노드(들) 결정

        Args:
            context: 실행 컨텍스트 (프로세서 출력, 상태 등)

        Returns:
            다음 노드 ID 리스트 (빈 리스트 = 종료)
        """
        pass

    def __str__(self) -> str:
        """문자열 표현"""
        return f"{self.__class__.__name__}(from={self.source_node_id})"

    def get_type(self) -> str:
        """엣지 타입 반환"""
        return self.metadata.get("type", "unknown")
