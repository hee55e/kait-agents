# 파일명: core/orchestration/graph/edges/interrupt.py
"""
InterruptEdge - Human-in-the-Loop 인터럽트 엣지
실행 중단 후 사용자 승인을 기다리는 엣지
"""

import logging
from enum import Enum
from typing import Any

from kait_os_main.core.common.interrupts import InterruptInfo
from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.context_keys import INTERRUPT_REQUESTED
from kait_os_main.core.orchestration.graph.signals import INTERRUPT_SIGNAL

logger = logging.getLogger(__name__)



class InterruptType(Enum):
    """인터럽트 타입"""

    APPROVAL = "approval"  # 승인 대기 (approve/reject)
    CONFIRMATION = "confirmation"  # 확인 대기 (yes/no)
    INPUT = "input"  # 추가 입력 대기
    REVIEW = "review"  # 리뷰 대기 (수정 가능)


class InterruptEdge(EdgeBase):
    """
    인터럽트 엣지 - Human-in-the-loop 구현

    특징:
    - 실행 중단 후 사용자 승인/입력 대기
    - 체크포인트 자동 저장 트리거
    - 타임아웃 지원
    - 다양한 인터럽트 타입 지원

    사용 예시:
        {
            "source": "llm_processor",
            "target": "final_response",
            "type": "interrupt",
            "data": {
                "continue_node_id": "final_response",
                "interrupt_type": "approval",
                "interrupt_message": "LLM 응답을 확인해주세요",
                "timeout_seconds": 300
            }
        }
    """

    def __init__(
        self,
        source_node_id: str,
        continue_node_id: str,  # 승인 후 이동할 노드
        interrupt_type: str = "approval",
        interrupt_message: str | None = None,  # 사용자에게 표시할 메시지
        timeout_seconds: int | None = None,  # 타임아웃 (None = 무제한)
        reject_node_id: str | None = None,  # 거부 시 이동할 노드 (None = 종료)
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            continue_node_id: 승인 후 이동할 노드
            interrupt_type: 인터럽트 타입 (approval, confirmation, input, review)
            interrupt_message: 사용자에게 표시할 메시지
            timeout_seconds: 타임아웃 (초)
            reject_node_id: 거부 시 이동할 노드
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)
        self.continue_node_id = continue_node_id
        self.interrupt_type = InterruptType(interrupt_type)
        self.interrupt_message = interrupt_message or self._default_message()
        self.timeout_seconds = timeout_seconds
        self.reject_node_id = reject_node_id
        # 인터럽트는 높은 우선순위 (conditional과 동일)
        self.priority = config.EDGE_PRIORITY_CONDITIONAL

    def _default_message(self) -> str:
        """인터럽트 타입에 따른 기본 메시지"""
        messages = {
            InterruptType.APPROVAL: "계속 진행하시겠습니까?",
            InterruptType.CONFIRMATION: "확인해주세요.",
            InterruptType.INPUT: "추가 입력이 필요합니다.",
            InterruptType.REVIEW: "결과를 검토해주세요.",
        }
        return messages.get(self.interrupt_type, "입력 대기 중...")

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        인터럽트 시그널 반환

        이 엣지는 항상 "__INTERRUPT__" 시그널을 반환.
        GraphExecutor가 이를 감지하고:
        1. 체크포인트 저장
        2. 클라이언트에 interrupt_requested 이벤트 전송
        3. 실행 중단

        Args:
            context: 실행 컨텍스트

        Returns:
            ["__INTERRUPT__"] - 인터럽트 시그널
        """
        # 인터럽트 메타데이터 설정
        interrupt_info: InterruptInfo = {
            "source_node_id": self.source_node_id,
            "continue_node_id": self.continue_node_id,
            "reject_node_id": self.reject_node_id,
            "interrupt_type": self.interrupt_type.value,
            "message": self.interrupt_message,
            "timeout_seconds": self.timeout_seconds,
        }
        context[INTERRUPT_REQUESTED] = interrupt_info

        # 현재 출력을 인터럽트 컨텍스트에 포함
        current_output = context.get("output") or context.get("current_input")
        if current_output:
            context[INTERRUPT_REQUESTED]["pending_output"] = current_output

        logger.info(
            f"[InterruptEdge] Interrupt requested: type={self.interrupt_type.value}, "
            f"continue_node={self.continue_node_id}"
        )

        return [INTERRUPT_SIGNAL]

    def get_interrupt_info(self) -> InterruptInfo:
        """인터럽트 엣지 정보"""
        return {
            "type": "interrupt",
            "source": self.source_node_id,
            "continue_node": self.continue_node_id,
            "reject_node": self.reject_node_id,
            "interrupt_type": self.interrupt_type.value,
            "message": self.interrupt_message,
            "timeout_seconds": self.timeout_seconds,
        }

    @property
    def edge_info(self) -> dict[str, Any]:
        """엣지 정보 (메타데이터용)"""
        return self.get_interrupt_info()
