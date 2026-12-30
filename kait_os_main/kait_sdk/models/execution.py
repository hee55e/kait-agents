"""
KAIT SDK Execution Models - 비동기 실행 관련 스키마
"""

from datetime import datetime
from typing import Any, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ExecutionStartRequest(BaseModel):
    """실행 시작 요청"""

    ai_instance_id: UUID = Field(..., description="AI 인스턴스 ID")
    session_id: UUID | None = Field(None, description="채팅 세션 ID (선택)")
    user_message: Any = Field(..., description="사용자 메시지 (텍스트 또는 멀티모달)")
    input_type: str = Field("text", description="입력 타입")
    attachments: list[dict[str, Any]] | None = Field(None, description="첨부파일")
    metadata: dict[str, Any] | None = Field(None, description="추가 메타데이터")
    interrupt_mode: str | None = Field(
        None, description="중단 처리 모드 (save|cancel). save=클라이언트 저장, cancel=백엔드 저장/취소"
    )


class ExecutionStartResponse(BaseModel):
    """실행 시작 응답"""

    execution_id: UUID = Field(..., description="실행 ID")
    status: str = Field(..., description="현재 상태")
    events_url: str = Field(..., description="이벤트 구독 URL")
    status_url: str = Field(..., description="상태 조회 URL")


class ExecutionStatusResponse(BaseModel):
    """실행 상태 응답"""

    execution_id: UUID
    session_id: UUID | None
    ai_instance_id: UUID
    status: str
    current_node_id: str | None
    current_step: int
    total_steps: int
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    run_cache: dict[str, Any] | None = None
    error_info: dict[str, Any] | None = None
    error_traceback: str | None = None

    model_config = ConfigDict(from_attributes=True)


class ExecutionResultResponse(BaseModel):
    """실행 결과 응답 (완료 시)"""

    execution_id: UUID
    status: str
    final_output: Any | None = None
    completed_at: datetime | None = None
    processing_time_ms: int | None = None

    model_config = ConfigDict(from_attributes=True)


class ExecutionListItem(BaseModel):
    """실행 목록 아이템"""

    execution_id: UUID
    ai_instance_id: UUID
    status: str
    created_at: datetime
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class ExecutionListResponse(BaseModel):
    """실행 목록 응답"""

    executions: list[ExecutionListItem]
    total: int


class CancelExecutionResponse(BaseModel):
    """실행 취소 응답"""

    execution_id: UUID
    cancelled: bool
    message: str


class ExecutionProgressUpdate(TypedDict, total=False):
    """Execution progress payload (internal contract)."""

    current_node_id: str | None
    current_step: int | None
    total_steps: int | None
