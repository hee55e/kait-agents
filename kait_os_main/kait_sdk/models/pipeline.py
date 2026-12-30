"""
KAIT SDK Context Visibility Models

Token usage and context visibility schemas.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class TokenMetrics(BaseModel):
    """토큰 사용량 메트릭"""

    processor_name: str = Field(..., description="프로세서 이름")
    model: str = Field(..., description="사용 중인 모델")
    context_limit: int = Field(..., description="컨텍스트 창 최대 크기 (토큰)")
    used_tokens: int = Field(..., description="사용된 토큰 수")
    usage_ratio: float = Field(..., description="사용률 (0.0 ~ 1.0)")
    breakdown: dict[str, int] = Field(
        default_factory=dict,
        description="토큰 사용 내역 (system, user, assistant, tool, execution, current)",
    )
    warning: str | None = Field(None, description="경고 레벨 (low, medium, high, critical)")
    warning_message: str | None = Field(None, description="경고 메시지")

    context_trace_source: str = Field(
        "recomputed",
        description="메트릭 출처 (persisted_context_trace, recomputed)",
    )
    context_build_status: str | None = Field(
        None,
        description="ContextBuilder assembly 상태 (completed, partial_failure, error)",
    )
    context_token_trace: dict[str, Any] | None = Field(
        None,
        description="message_metadata.token_usage.context에서 읽은 canonical ContextBuilder trace",
    )
    timestamp: datetime = Field(default_factory=datetime.now, description="측정 시간")


class ProcessorContextState(BaseModel):
    """프로세서별 컨텍스트 상태"""

    processor_id: UUID = Field(..., description="프로세서 ID")
    processor_name: str = Field(..., description="프로세서 이름")
    model: str = Field(..., description="사용 중인 모델")
    token_metrics: TokenMetrics = Field(..., description="토큰 메트릭")
    filters_enabled: list[str] = Field(default_factory=list, description="활성화된 필터 목록")
    history_filter_enabled: bool = Field(True, description="히스토리 필터 활성화 여부")
    tools_enabled: list[str] = Field(default_factory=list, description="활성화된 도구 목록")
    current_step: int | None = Field(None, description="현재 파이프라인 단계")
    total_steps: int | None = Field(None, description="전체 파이프라인 단계 수")
    is_terminal: bool = Field(False, description="터미널 프로세서 여부")


class AIInstanceContextState(BaseModel):
    """AI 인스턴스 전체의 컨텍스트 상태"""

    ai_instance_id: UUID = Field(..., description="AI 인스턴스 ID")
    ai_instance_name: str = Field(..., description="AI 인스턴스 이름")
    session_id: UUID | None = Field(None, description="현재 세션 ID")
    processors: list[ProcessorContextState] = Field(default_factory=list, description="프로세서별 컨텍스트 상태")
    total_tokens_used: int = Field(0, description="전체 사용 토큰")
    max_context_limit: int = Field(0, description="최대 컨텍스트 크기")
    overall_usage_ratio: float = Field(0.0, description="전체 사용률")
    pipeline_status: str = Field("idle", description="파이프라인 상태 (idle, running, completed, error)")
    current_processor_index: int | None = Field(None, description="현재 실행 중인 프로세서 인덱스")
    last_updated: datetime = Field(default_factory=datetime.now, description="마지막 업데이트 시간")


class ContextVisibilityRequest(BaseModel):
    """컨텍스트 가시성 요청"""

    ai_instance_id: UUID = Field(..., description="AI 인스턴스 ID")
    session_id: UUID | None = Field(None, description="세션 ID")
    include_breakdown: bool = Field(True, description="상세 내역 포함 여부")


class ContextVisibilityResponse(BaseModel):
    """컨텍스트 가시성 응답"""

    success: bool = Field(True, description="요청 성공 여부")
    data: AIInstanceContextState = Field(..., description="AI 인스턴스 컨텍스트 상태")
    message: str | None = Field(None, description="추가 메시지")


class ProcessorTokenUpdate(BaseModel):
    """프로세서 토큰 업데이트 이벤트"""

    processor_id: UUID = Field(..., description="프로세서 ID")
    processor_name: str = Field(..., description="프로세서 이름")
    step: int = Field(..., description="현재 단계")
    metrics: TokenMetrics = Field(..., description="토큰 메트릭")
    event_type: str = Field("update", description="이벤트 타입 (initial, update, final)")
    after: str | None = Field(None, description="이벤트 발생 시점 (ai_response, tool_call 등)")


class ContextAlertEvent(BaseModel):
    """컨텍스트 경고 이벤트"""

    processor_id: UUID = Field(..., description="프로세서 ID")
    processor_name: str = Field(..., description="프로세서 이름")
    alert_level: str = Field(..., description="경고 레벨 (warning, critical)")
    message: str = Field(..., description="경고 메시지")
    token_usage: dict[str, Any] = Field(..., description="토큰 사용 정보")
    timestamp: datetime = Field(default_factory=datetime.now, description="경고 발생 시간")


# Backward compatibility alias for deprecated naming
ContextStateResponse = ContextVisibilityResponse
