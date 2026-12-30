"""
Execution Schemas - 비동기 실행 관련 스키마

API 요청/응답을 위한 Pydantic 모델
"""

from datetime import datetime
from typing import Any, Literal, TypedDict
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


class RuntimeActionabilityPayload(BaseModel):
    kind: str
    action_token: str
    checkpoint_id: str | None = None
    execution_id: UUID | None = None
    session_id: UUID | None = None
    issuer: str | None = None
    status: str
    expires_at: datetime | None = None
    tool_name: str | None = None
    risk_level: str | None = None
    message: str | None = None
    interrupt_type: str | None = None
    input_type: str | None = None
    choices: list[str] = Field(default_factory=list)
    questions: list[dict[str, Any]] = Field(default_factory=list)
    pending_output: Any = None
    skeleton_args: dict[str, Any] | None = None
    source_node_id: str | None = None
    continue_node_id: str | None = None
    reject_node_id: str | None = None
    timeout_seconds: float | None = None
    durable_transition_receipt: dict[str, Any] | None = None
    validation_status: str | None = None
    journal_watermark: int | None = None


class RuntimeResiduePayload(BaseModel):
    kind: str
    execution_id: UUID | None = None
    session_id: UUID | None = None
    checkpoint_id: str | None = None
    reason: str | None = None
    message: str | None = None
    source: str | None = None
    recoverable: bool = False
    tool_name: str | None = None
    risk_level: str | None = None
    interrupt_type: str | None = None
    input_type: str | None = None
    choices: list[str] = Field(default_factory=list)
    pending_output: Any = None
    source_node_id: str | None = None
    continue_node_id: str | None = None
    reject_node_id: str | None = None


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
    pending_input_count: int = 0
    pending_input_revision: int = 0
    pending_input_injections: list[dict[str, Any]] = Field(default_factory=list)
    pending_hitl_request: dict[str, Any] | None = None
    runtime_actionability: RuntimeActionabilityPayload | None = None
    runtime_residue: RuntimeResiduePayload | None = None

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


class ExecutionInputInjectionRequest(BaseModel):
    """실행 중 사용자 입력 주입 요청."""

    user_message: Any = Field(..., description="주입할 사용자 메시지 (텍스트 또는 멀티모달)")
    attachments: list[dict[str, Any]] | None = Field(
        None,
        description=(
            "지원하지 않음. 실행 중 주입은 텍스트/UCF user_message만 모델에 전달한다. "
            "비어 있지 않은 attachments는 아무것도 큐잉하지 않고 422 "
            "live_input_attachments_unsupported로 거절되며, 파일은 다음 턴(일반 대화 경로)으로 보낸다."
        ),
    )
    metadata: dict[str, Any] | None = Field(None, description="추가 메타데이터")


class ExecutionInputInjectionResponse(BaseModel):
    """실행 중 사용자 입력 주입 응답."""

    execution_id: UUID
    accepted: bool
    pending_count: int
    message: str
    reason: Literal["already_consumed"] | None = None


class ExecutionProgressUpdate(TypedDict, total=False):
    """Execution progress payload (internal contract)."""

    current_node_id: str | None
    current_step: int | None
    total_steps: int | None


class ExecutionReentryJournalDelta(BaseModel):
    """One durable execution journal row projected for live-turn re-entry catch-up."""

    execution_id: str
    seq: int
    event_type: str | None = None
    source: str | None = None
    payload: dict[str, object] = Field(default_factory=dict)
    created_at: str | None = None


class ExecutionReentryJournalPageResponse(BaseModel):
    """Bounded, seq-ordered page of durable journal deltas after a client watermark.

    The client uses it to fill a `journal_gap` in its `CurrentTurnProjection`
    without replacing already rendered live blocks. `has_more` is true while the
    committed tail is beyond the last delivered seq.
    """

    execution_id: UUID
    after_seq: int
    deltas: list[ExecutionReentryJournalDelta] = Field(default_factory=list)
    next_after_seq: int
    tail_seq: int
    has_more: bool
