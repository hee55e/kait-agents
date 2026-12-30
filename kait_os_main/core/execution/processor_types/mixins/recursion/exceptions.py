"""
Recursion Exceptions

RecursionCancelledException: 사용자 개입으로 재귀 취소
RecursionHITLInterrupt: HITL(Human-in-the-Loop) 필요 시 발생
HITLResumeInfo: HITL 재개 시 전달되는 정보

분리 이유:
- Single Responsibility: 예외/데이터 타입만 담당
- 순환 참조 방지: state.py와 분리하여 import 관계 단순화
"""

from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .state import RecursionState
    from kait_os_main.core.common.interrupts import InterruptInfo


class RecursionCancelledException(Exception):
    """사용자 개입으로 재귀가 취소되었음을 나타내는 예외"""
    pass


class RecursionHITLInterrupt(Exception):
    """
    재귀 루프 내에서 HITL이 필요할 때 발생하는 예외

    재귀 상태를 포함하여 나중에 재개할 수 있도록 합니다.
    """

    def __init__(
        self,
        interrupt_info: "InterruptInfo",
        messages: list,
        iteration: int,
        recursion_state: "RecursionState",
        pending_tool_calls: list[dict[str, Any]],
    ):
        self.interrupt_info = interrupt_info
        self.messages = messages
        self.iteration = iteration
        self.recursion_state = recursion_state
        self.pending_tool_calls = pending_tool_calls
        super().__init__(f"HITL required for tool: {interrupt_info.get('tool_name')}")


@dataclass
class HITLResumeInfo:
    """
    HITL 재개 시 전달되는 정보

    이 정보를 사용하여 recursion loop는 LLM 호출 없이
    대기 중인 도구를 직접 실행하고 loop를 계속합니다.
    """

    # 대기 중인 도구 호출 정보
    pending_tool_call: dict[str, Any]  # {tool_name, tool_args, tool_call_id}

    # 재귀 상태 복원용
    recursion_id: str
    iteration: int

    # 사용자 결정
    decision: str  # "approve" | "reject" | "modify"
    modified_args: dict[str, Any] | None = None

    # AI 메시지 복원용 (tool_use를 포함한 assistant 메시지)
    ai_message_content: list[dict[str, Any]] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HITLResumeInfo":
        """딕셔너리에서 HITLResumeInfo 생성"""
        return cls(
            pending_tool_call=data.get("pending_tool_call", {}),
            recursion_id=data.get("recursion_id", ""),
            iteration=data.get("iteration", 0),
            decision=data.get("decision", "approve"),
            modified_args=data.get("modified_args"),
            ai_message_content=data.get("ai_message_content"),
        )
