"""
HITL (Human-in-the-Loop) 처리 헬퍼

HITL 재개 시 필요한 데이터 변환 및 준비 로직

분리 이유:
- 순수 함수로 독립적 테스트 가능
- run_recursion_loop() 복잡도 감소
- HITL 관련 로직 중앙화
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import logging

from kait_os_main.core.common.events import EventType

logger = logging.getLogger(__name__)

# Forward references for type checking
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from kait_os_main.core.execution.processor_types.mixins.recursion.exceptions import HITLResumeInfo



@dataclass
class HITLResumeResult:
    """HITL 재개 처리 결과"""
    
    # 대기 중인 도구 (승인/수정 시)
    pending_tool: dict[str, Any] | None
    
    # 복원된 AI 메시지 내용
    ai_message_content: list[dict[str, Any]] | None
    
    # 시작 iteration
    start_iteration: int
    
    # 복원된 recursion_id
    recursion_id: str | None
    
    # 거절 여부
    is_rejected: bool
    
    # 거절 시 최종 메시지
    rejection_message: str | None = None


@dataclass
class HitlProcessResult:
    """HITL 처리 흐름 제어 결과를 위한 내부 DTO (loop.py 헬퍼)."""

    is_terminated: bool = False
    new_tool_events: list[dict[str, Any]] | None = None
    termination_reason: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    message: str | None = None


def prepare_hitl_resume(
    hitl_resume_info: HITLResumeInfo,
) -> HITLResumeResult:
    """
    HITL 재개 정보를 처리하여 필요한 데이터를 준비합니다.
    
    Args:
        hitl_resume_info: HITL 재개 정보
    
    Returns:
        HITLResumeResult: 처리된 결과
    
    Example:
        >>> from .exceptions import HITLResumeInfo
        >>> info = HITLResumeInfo(
        ...     pending_tool_call={"tool_name": "search", "tool_args": {}},
        ...     recursion_id="rec_123",
        ...     iteration=3,
        ...     decision="approve",
        ... )
        >>> result = prepare_hitl_resume(info)
        >>> result.is_rejected
        False
        >>> result.pending_tool["tool_name"]
        'search'
    """
    # 거절 케이스
    if hitl_resume_info.decision == "reject":
        logger.info("[HITL] Rejected - preparing graceful termination")
        return HITLResumeResult(
            pending_tool=None,
            ai_message_content=None,
            start_iteration=hitl_resume_info.iteration,
            recursion_id=hitl_resume_info.recursion_id,
            is_rejected=True,
            rejection_message="사용자가 도구 실행을 거절했습니다. 다른 방식으로 도움드릴 수 있습니다.",
        )
    
    # 승인/수정 케이스
    pending_tool = hitl_resume_info.pending_tool_call.copy()
    
    # 수정된 인자 적용
    if hitl_resume_info.decision == "modify" and hitl_resume_info.modified_args:
        pending_tool["tool_args"] = hitl_resume_info.modified_args
        logger.debug("[HITL] Using modified args for approved tool execution")
    
    logger.info(
        f"[HITL] Approved/Modified - preparing tool: {pending_tool.get('tool_name')}"
    )
    
    return HITLResumeResult(
        pending_tool=pending_tool,
        ai_message_content=hitl_resume_info.ai_message_content,
        start_iteration=hitl_resume_info.iteration,
        recursion_id=hitl_resume_info.recursion_id,
        is_rejected=False,
        rejection_message=None,
    )


def build_hitl_rejection_event(tool_name: str) -> dict[str, Any]:
    """HITL 거절 이벤트 생성"""
    return {
        "event": EventType.HITL_REJECTED.value,
        "data": {
            "tool_name": tool_name,
            "message": "사용자가 도구 실행을 거절했습니다.",
        },
    }


def build_hitl_resumed_event(
    tool_name: str,
    decision: str,
    iteration: int,
) -> dict[str, Any]:
    """HITL 재개 이벤트 생성"""
    return {
        "event": EventType.HITL_RESUMED.value,
        "data": {
            "tool_name": tool_name,
            "decision": decision,
            "iteration": iteration,
        },
    }


def build_hitl_required_event(
    tool_name: str,
    tool_args: dict[str, Any],
    tool_call_id: str | None,
    reason: str,
    risk_level: str,
    resume_token: str,
    recursion_id: str,
    iteration: int,
    timeout_seconds: float | None = None,
    session_id: str | None = None,
    execution_id: str | None = None,
    interrupt_type: str = "approval",
    questions: list[dict[str, Any]] | None = None,
    durable_transition_receipt: dict[str, Any] | None = None,
    validation_status: str | None = None,
    journal_watermark: int | None = None,
) -> dict[str, Any]:
    """HITL 요청 이벤트 생성

    ``interrupt_type``은 클라이언트가 승인 카드와 질문 카드를 고르는 신호다.
    기본값이 'approval'이라 기존 승인 호출자는 그대로 동작하고, 'question'일
    때만 ``questions``가 실린다. 승인 페이로드에 questions를 얹지 않는다.
    """
    data: dict[str, Any] = {
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_call_id": tool_call_id,
        "reason": reason,
        "risk_level": risk_level,
        "resume_token": resume_token,
        "recursion_id": recursion_id,
        "iteration": iteration,
        "session_id": session_id,
        "execution_id": execution_id,
        "interrupt_type": interrupt_type,
    }
    if timeout_seconds is not None:
        data["timeout_seconds"] = timeout_seconds
    if questions:
        data["questions"] = questions
    if durable_transition_receipt:
        data["durable_transition_receipt"] = durable_transition_receipt
    if validation_status:
        data["validation_status"] = validation_status
    if isinstance(journal_watermark, int) and journal_watermark >= 1:
        data["journal_watermark"] = journal_watermark
    return {
        "event": EventType.HITL_REQUIRED.value,
        "data": data,
    }


def build_hitl_timeout_event(
    tool_name: str,
    resume_token: str,
) -> dict[str, Any]:
    """HITL 타임아웃 이벤트 생성"""
    return {
        "event": EventType.HITL_TIMEOUT.value,
        "data": {"tool_name": tool_name, "resume_token": resume_token},
    }


def build_hitl_approved_event(
    tool_name: str,
    resume_token: str,
) -> dict[str, Any]:
    """HITL 승인 이벤트 생성"""
    return {
        "event": EventType.HITL_APPROVED.value,
        "data": {"tool_name": tool_name, "resume_token": resume_token},
    }


def construct_hitl_resume_response(
    pending_tool: dict[str, Any],
    ai_message_content: list[dict[str, Any]] | str | None,
    llm: Any,
) -> tuple[Any, list[dict[str, Any]]]:
    """
    HITL 재개 시, 대기 중이던 도구 호출을 수행하기 위한 가상의 AI 응답과 도구 호출 목록을 생성합니다.
    
    Args:
        pending_tool: 대기 중이던 도구 정보 (tool_name, tool_args 등)
        ai_message_content: 복원할 AI 메시지 내용 (선택 사항)
        llm: LLM 인스턴스 (Provider 포맷터 확인용)
        
    Returns:
        tuple[Message, list[dict]]: (AI 메시지 객체, 도구 호출 리스트)
    """
    import uuid
    import json
    from kait_os_main.schemas.message import Message as LLMMessage
    from kait_os_main.core.common.enums import ContentPartType
    
    # tool_calls 구성 (HITL에서 저장된 정보로)
    tool_call_id = pending_tool.get("tool_call_id") or f"hitl_resume_{uuid.uuid4().hex[:8]}"
    tool_name = pending_tool.get("tool_name")
    tool_args = pending_tool.get("tool_args", {})

    tool_calls = [
        {
            "id": tool_call_id,
            "name": tool_name,
            "args": tool_args
            if isinstance(tool_args, dict)
            else json.loads(tool_args)
            if isinstance(tool_args, str)
            else {},
        }
    ]

    # AI 메시지 복원 (히스토리 일관성을 위해) - Provider-aware via formatter
    if ai_message_content:
        # 저장된 AI 메시지 내용 복원
        ai_message = LLMMessage.assistant(content=ai_message_content)
    else:
        # Provider별 도구 호출 형식으로 assistant 메시지 생성
        actual_provider = getattr(llm, "provider", llm)
        formatter = getattr(actual_provider, "formatter", None)

        if not formatter:
            from kait_os_main.core.llm_direct.formatters.openai.formatter import OpenAIMessageFormatter
            formatter = OpenAIMessageFormatter()

        if hasattr(formatter, "requires_batched_tool_results") and formatter.requires_batched_tool_results():
            # Anthropic: content에 tool_use 블록 포함
            ai_message = LLMMessage.assistant(
                content=[
                    {
                        "type": ContentPartType.TOOL_USE.value,
                        "id": tool_call_id,
                        "name": tool_name,
                        "input": tool_args,
                    }
                ]
            )
        else:
            # OpenAI/Gemini: tool_calls 필드 사용
            ai_message = LLMMessage.assistant(
                content="",
                tool_calls=[
                    {
                        "id": tool_call_id,
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "arguments": json.dumps(tool_args)
                            if isinstance(tool_args, dict)
                            else tool_args,
                        },
                    }
                ],
            )
            
    return ai_message, tool_calls
