"""
KAIT SDK Event Schemas - SSE 이벤트 데이터 구조 정의

각 SSE 이벤트의 data 필드 구조를 명확히 정의합니다.
"""

from typing import Any, TypedDict

# ============================================================================
# Tool Events
# ============================================================================


class ToolCallEventData(TypedDict, total=False):
    """
    tool_call 이벤트 데이터 구조

    도구가 호출될 때 발생하는 이벤트입니다.

    Example:
        {
            "event": "tool_call",
            "data": {
                "step": 1,
                "processor_name": "main_processor",
                "tool_name": "discord_send_message",
                "arguments": {"channel_id": "123", "message": "Hello"},
                "tool_call_id": "call_abc123",
                "recursion_id": "rec_xyz789"  # optional
            }
        }
    """

    step: int  # 프로세서 스텝 번호
    processor_name: str  # 프로세서 이름
    tool_name: str  # 도구 이름
    arguments: dict[str, Any]  # 도구 입력 파라미터 (SSEHelper 표준)
    tool_args: dict[str, Any]  # 도구 입력 파라미터 (하위 호환성)
    tool_call_id: str  # 도구 호출 ID
    recursion_id: str | None  # 재귀 세션 ID (선택)


class ToolResultEventData(TypedDict, total=False):
    """
    tool_result 이벤트 데이터 구조

    도구 실행이 완료되었을 때 발생하는 이벤트입니다.

    Example:
        {
            "event": "tool_result",
            "data": {
                "step": 1,
                "processor_name": "main_processor",
                "tool_name": "discord_send_message",
                "result": {"success": True, "message": "Message sent successfully"},
                "arguments": {"channel_id": "123", "message": "Hello"},
                "tool_call_id": "call_abc123",
                "contains_image": False,
                "recursion_id": "rec_xyz789"  # optional
            }
        }
    """

    step: int  # 프로세서 스텝 번호
    processor_name: str  # 프로세서 이름
    tool_name: str  # 도구 이름
    result: Any  # 도구 실행 결과 (구조화 payload 포함)
    result_summary: str  # (Deprecated) 도구 실행 결과 요약
    output_summary: str  # (Deprecated) 출력 요약 (하위 호환)
    arguments: dict[str, Any]  # 도구 입력 파라미터 (참조용)
    tool_args: dict[str, Any]  # 도구 입력 파라미터 (하위 호환성)
    tool_call_id: str  # 도구 호출 ID
    contains_image: bool | None  # 이미지 포함 여부
    recursion_id: str | None  # 재귀 세션 ID (선택)


class ToolDelegationEventData(TypedDict):
    """
    tool_delegation 이벤트 데이터 구조

    도구 실행이 다른 프로세서로 위임될 때 발생하는 이벤트입니다.
    """

    from_processor: str  # 위임 시작 프로세서
    to_processor: str  # 위임 대상 프로세서
    delegation_context: dict[str, Any]  # 위임 컨텍스트


# ============================================================================
# Thinking/Reasoning Events (for o1 models)
# ============================================================================


class ThinkingEventData(TypedDict, total=False):
    """
    thinking 이벤트 데이터 구조

    o1 모델 등에서 추론 과정을 스트리밍할 때 발생하는 이벤트입니다.

    Example:
        {
            "event": "thinking",
            "data": {
                "content": "Analyzing the user's request...",
                "step": 1
            }
        }
    """

    content: str  # 추론 내용
    step: int | None  # 프로세서 스텝 번호 (선택)


class ReasoningStartEventData(TypedDict):
    """
    reasoning_start 이벤트 데이터 구조

    추론 모드가 시작될 때 발생하는 이벤트입니다.
    """

    step: int  # 프로세서 스텝 번호


class ReasoningEndEventData(TypedDict):
    """
    reasoning_end 이벤트 데이터 구조

    추론 모드가 종료될 때 발생하는 이벤트입니다.
    """

    step: int  # 프로세서 스텝 번호


# ============================================================================
# Pipeline Events
# ============================================================================


class PipelineStartEventData(TypedDict, total=False):
    """
    pipeline_start 이벤트 데이터 구조

    파이프라인 실행이 시작될 때 발생하는 이벤트입니다.
    """

    pipeline_id: str  # 파이프라인 ID
    total_steps: int  # 총 스텝 수
    ai_instance_name: str | None  # AI 인스턴스 이름 (선택)


class PipelineCompleteEventData(TypedDict, total=False):
    """
    pipeline_complete 이벤트 데이터 구조

    파이프라인 실행이 완료될 때 발생하는 이벤트입니다.
    """

    session_id: str | None  # 세션 ID
    final_response: Any | None  # 최종 응답


# ============================================================================
# Processor Events
# ============================================================================


class ProcessorStartEventData(TypedDict, total=False):
    """
    processor_start 이벤트 데이터 구조

    프로세서 실행이 시작될 때 발생하는 이벤트입니다.
    """

    step: int  # 프로세서 스텝 번호
    processor_name: str  # 프로세서 이름
    processor_type: str  # 프로세서 타입 (llm, utcp, etc.)
    total_steps: int | None  # 총 스텝 수
    show_reasoning: bool | None  # 추론 과정 표시 여부
    reasoning_effort: str | None  # 추론 노력 수준 (low, medium, high)


class ProcessorOutputEventData(TypedDict, total=False):
    """
    processor_output 이벤트 데이터 구조

    프로세서가 출력을 생성할 때 발생하는 이벤트입니다.
    """

    step: int  # 프로세서 스텝 번호
    output: Any  # 프로세서 출력
    processor_name: str | None  # 프로세서 이름
    node_id: str | None  # 노드 ID


class ProcessorCompleteEventData(TypedDict, total=False):
    """
    processor_complete 이벤트 데이터 구조

    프로세서 실행이 완료될 때 발생하는 이벤트입니다.
    메타데이터(토큰 사용량, 실행 시간 등)를 포함합니다.

    Example:
        {
            "event": "processor_complete",
            "data": {
                "step": 1,
                "processor_name": "main_processor",
                "execution_time_ms": 1234.56,
                "execution_time_s": 1.23456,
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "tokens_per_second": 121.75,
                "thinking_time_ms": 500.0,
                "node_id": "node_abc"
            }
        }
    """

    step: int  # 프로세서 스텝 번호
    processor_name: str  # 프로세서 이름
    execution_time_ms: float  # 실행 시간 (밀리초)
    execution_time_s: float  # 실행 시간 (초)
    input_tokens: int | None  # 입력 토큰 수
    output_tokens: int | None  # 출력 토큰 수
    total_tokens: int | None  # 총 토큰 수
    tokens_per_second: float | None  # 초당 토큰 수
    thinking_time_ms: float | None  # 추론 시간 (밀리초)
    node_id: str | None  # 노드 ID


class ProcessorErrorEventData(TypedDict, total=False):
    """
    processor_error 이벤트 데이터 구조

    프로세서 실행 중 오류가 발생했을 때 발생하는 이벤트입니다.
    """

    step: int  # 프로세서 스텝 번호
    error: str  # 오류 메시지
    processor_name: str | None  # 프로세서 이름


# ============================================================================
# Streaming Events
# ============================================================================


class IntermediateTokenEventData(TypedDict, total=False):
    """
    intermediate_token 이벤트 데이터 구조

    LLM이 토큰을 스트리밍할 때 발생하는 이벤트입니다.

    Example:
        {
            "event": "intermediate_token",
            "data": {
                "content": "Hello",
                "step": 1,
                "index": 0
            }
        }
    """

    content: str  # 토큰 내용
    step: int | None  # 프로세서 스텝 번호
    index: int | None  # 토큰 인덱스


class FinalChunkEventData(TypedDict, total=False):
    """
    final_chunk 이벤트 데이터 구조

    스트리밍의 마지막 청크가 전송될 때 발생하는 이벤트입니다.
    """

    content: str  # 최종 내용
    step: int | None  # 프로세서 스텝 번호
    finish_reason: str | None  # 완료 이유 (stop, length, etc.)


# ============================================================================
# Delta Events (Streaming Content)
# ============================================================================


class DeltaEventData(TypedDict, total=False):
    """
    Delta 이벤트 데이터 구조

    processor_output 이벤트의 output.delta 필드에서 사용됩니다.
    스트리밍 중 증분 업데이트를 나타냅니다.
    """

    type: str  # Delta 타입 (text, image, audio, video)
    text: str | None  # 텍스트 델타
    image: dict[str, Any] | None  # 이미지 델타 (url, alt_text 등)
    audio: dict[str, Any] | None  # 오디오 델타 (url, duration 등)
    video: dict[str, Any] | None  # 비디오 델타 (url, duration 등)


# ============================================================================
# Session Events
# ============================================================================


class SessionInitializedEventData(TypedDict):
    """
    session_initialized 이벤트 데이터 구조

    세션이 초기화될 때 발생하는 이벤트입니다.
    """

    session_id: str  # 세션 ID


# ============================================================================
# Error Events
# ============================================================================


class ErrorEventData(TypedDict, total=False):
    """
    error 이벤트 데이터 구조

    일반적인 오류가 발생했을 때 발생하는 이벤트입니다.
    """

    message: str  # 오류 메시지
    # 추가 상세 정보는 임의의 키-값 쌍으로 포함 가능


# ============================================================================
# Attachment Events
# ============================================================================


class AIAttachmentEventData(TypedDict):
    """
    ai_attachment 이벤트 데이터 구조

    AI가 첨부파일을 생성했을 때 발생하는 이벤트입니다.
    """

    # 구조는 첨부파일 타입에 따라 다름
    # 일반적으로 url, type, name 등을 포함


# ============================================================================
# Event Data Union Type
# ============================================================================

EventData = (
    ToolCallEventData
    | ToolResultEventData
    | ToolDelegationEventData
    | ThinkingEventData
    | ReasoningStartEventData
    | ReasoningEndEventData
    | PipelineStartEventData
    | PipelineCompleteEventData
    | ProcessorStartEventData
    | ProcessorOutputEventData
    | ProcessorCompleteEventData
    | ProcessorErrorEventData
    | IntermediateTokenEventData
    | FinalChunkEventData
    | DeltaEventData
    | SessionInitializedEventData
    | ErrorEventData
    | AIAttachmentEventData
    | dict[str, Any]  # Fallback for unknown event types
)
