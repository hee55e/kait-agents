"""
Ephemeral Session Schemas

임시 세션/테스트 실행용 스키마
"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

# =============================================================================
# Request Schemas
# =============================================================================


class EphemeralRunRequest(BaseModel):
    """임시 실행 요청 (기존 AI Instance 사용)"""

    ai_instance_id: UUID
    message: str = Field(..., min_length=1, description="사용자 입력 메시지")
    session_id: UUID | None = Field(None, description="세션 ID (없으면 새로 생성)")
    attachments: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None


class EphemeralGraphTestRequest(BaseModel):
    """그래프 직접 테스트 요청 (DB 없이)"""

    graph: dict[str, Any] = Field(..., description="cognitive_pipeline (nodes, edges, entry_node_id)")
    input_data: dict[str, Any] = Field(default_factory=lambda: {"message": ""}, description="입력 데이터")
    user_input: str | None = Field(None, description="사용자 입력 텍스트")
    session_id: UUID | None = Field(None, description="세션 ID (없으면 새로 생성)")
    processor_map: dict[str, UUID] | None = Field(default_factory=dict, description="node_id -> processor_id 매핑")
    # LLM Config 오버라이드 (테스트용)
    llm_config_override: dict[str, Any] | None = Field(None, description="LLM 설정 오버라이드")


class EphemeralProcessorTestRequest(BaseModel):
    """프로세서 단독 테스트 요청"""

    processor_type: str = Field(..., description="프로세서 타입 (llm, utcp, chain, custom)")
    config: dict[str, Any] = Field(..., description="프로세서 설정")
    input_data: dict[str, Any] = Field(default_factory=lambda: {"message": ""}, description="입력 데이터")
    user_input: str | None = Field(None, description="사용자 입력 텍스트")
    session_id: UUID | None = Field(None, description="세션 ID")
    allowed_tools: list[str] | None = Field(default_factory=list, description="허용 도구 목록")


class EphemeralSessionListRequest(BaseModel):
    """세션 목록 조회 요청"""

    owner_id: UUID | None = None


# =============================================================================
# Response Schemas
# =============================================================================


class EphemeralSessionStats(BaseModel):
    """세션 통계"""

    session_id: str
    owner_id: str
    message_count: int
    max_messages: int
    ttl_seconds: int
    created_at: str
    last_activity: str
    is_expired: bool
    remaining_ttl: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class EphemeralRunResponse(BaseModel):
    """실행 결과 (비스트리밍)"""

    session_id: str
    success: bool
    output: Any = None
    error: str | None = None
    processing_time_ms: float
    history: list[dict[str, Any]] = Field(default_factory=list)
    stats: EphemeralSessionStats | None = None


class EphemeralManagerStats(BaseModel):
    """매니저 통계"""

    total_sessions: int
    active_sessions: int
    total_messages: int
    cleanup_interval: int
    cleanup_task_running: bool


class EphemeralSessionCreateResponse(BaseModel):
    """세션 생성 결과"""

    session_id: str
    owner_id: str
    created_at: str
    ttl_seconds: int
    message: str = "Session created"
