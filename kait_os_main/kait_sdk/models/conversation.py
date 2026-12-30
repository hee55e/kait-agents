"""
KAIT SDK Conversation Models - Chat messages, sessions, and turn requests
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .ucf import UniversalContent


class Attachment(BaseModel):
    """첨부파일"""

    filename: str
    content_base64: str
    mime: str | None = None


class ConversationTurnRequest(BaseModel):
    """
    대화 턴 요청

    user_message는 다음 형식을 지원합니다:
    1. 단순 텍스트: "Hello, world!"
    2. 멀티모달 UCF: [{"type": "text", "text": "..."}, {"type": "image_url", "image_url": "..."}]

    Example:
        # 텍스트만
        ConversationTurnRequest(
            ai_instance_id=ai_id,
            user_message="Hello!"
        )

        # 이미지 포함
        from kait_os_main.kait_sdk.models import text_part, image_url_part

        ConversationTurnRequest(
            ai_instance_id=ai_id,
            user_message=[
                text_part("What's in this image?"),
                image_url_part("https://example.com/image.jpg")
            ]
        )
    """

    ai_instance_id: UUID
    session_id: UUID | None = None
    session_seed: UUID | None = None
    user_message: UniversalContent = Field(
        ..., description="사용자 메시지 (텍스트 문자열 또는 멀티모달 content parts 리스트)"
    )
    attachments: list[Attachment] | None = None
    client_secrets: dict | None = None
    custom_tools: list[dict] | None = None
    input_type: str = "text"
    world_session_id: UUID | None = None
    metadata: dict[str, Any] | None = None
    start_node_id: str | None = None
    filter_params: dict[str, Any] | None = None  # 외부 필터 파라미터 (Discord channel history 등)


class ConversationTurnResponse(BaseModel):
    """대화 턴 응답"""

    session_id: UUID
    ai_message: str


class ChatMessage(BaseModel):
    """채팅 메시지"""

    message_id: UUID
    session_id: UUID
    ai_instance_id: UUID
    user_id: UUID
    role: str
    content: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SaveInterruptedMessageRequest(BaseModel):
    """
    중단된 대화 턴 저장 요청

    사용자가 중단 버튼(ESC)을 누르면:
    1. 프론트엔드가 수집한 스트리밍 데이터를 이 스키마로 전송
    2. DB에 저장되어 히스토리에 남음

    취소(Cancel)와의 차이:
    - 중단(Interrupt): 현재까지 생성된 내용 저장 O
    - 취소(Cancel): 스트림만 끊고 저장 X
    """

    session_id: UUID = Field(..., description="세션 ID")
    user_message: UniversalContent | None = Field(None, description="사용자 메시지 (텍스트 또는 멀티모달, optional)")
    content: UniversalContent = Field(..., description="AI가 생성한 부분 응답 (텍스트 또는 멀티모달)")
    attachments: list[Attachment] | None = Field(
        default=None,
        description="첨부파일 (중단 시점까지 업로드된 파일들, optional)",
    )
    ai_instance_id: UUID | None = Field(None, description="AI 인스턴스 ID")
    cognitive_segments: list[dict[str, Any]] | None = Field(default_factory=list, description="인지 세그먼트")
    user_metadata: dict[str, Any] | None = Field(None, description="사용자 메타데이터")
    reason: str | None = Field(None, description="중단 reason (optional, backend reconciliation)")
    processing_time_ms: int | None = Field(0, description="처리 시간 (밀리초)")


class ManualSessionCompactionRequest(BaseModel):
    """수동 세션 compact 요청"""

    processor_id: UUID | None = Field(
        None,
        description="요약 LLM을 명시적으로 고를 processor_id. 없으면 runnable LLM processor가 정확히 하나일 때만 자동 선택합니다.",
    )
    custom_instructions: str | None = Field(
        None,
        description="수동 compact 요약에만 적용되는 추가 지시문",
    )


class SessionCompactionResponse(BaseModel):
    """수동 세션 compact 결과"""

    status: str = Field("applied", description="수동 compact 적용 결과")
    snapshot_id: UUID = Field(..., description="생성된 compact snapshot 식별자")
    cutoff_message_order: int = Field(..., description="summary boundary가 대체한 마지막 message_order")
    compacted_prompt_messages: int = Field(..., description="prompt에서 summary로 치환된 메시지 수")
    mode: str = Field(..., description="compact mode")
    summary_text: str = Field(..., description="생성된 compact summary")
    preserved_state: dict[str, Any] | None = Field(None, description="보존된 파일/도구/계획 상태")
    created_at: datetime = Field(..., description="summary 생성 시각 (UTC)")
    target_prompt_budget: int | None = Field(None, description="compact 이후 목표 prompt budget")

    board_handoff_attempted: int = Field(0, ge=0, description="기록을 시도한 Board compaction handoff 수")
    board_handoff_recorded: int = Field(0, ge=0, description="성공적으로 기록한 Board compaction handoff 수")
    board_handoff_failed: int = Field(0, ge=0, description="summary 성공 이후 best-effort 기록에 실패한 Board handoff 수")


class ConversationTokenPreviewRequest(BaseModel):
    """Composer payload used to estimate the next conversation turn token cost."""

    ai_instance_id: UUID
    user_message: UniversalContent = ""
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    viewport_summary: str | None = None


class ConversationTokenPreviewResponse(BaseModel):
    """Server token estimate for an unsent conversation payload."""

    draft_tokens: int = Field(..., ge=0)
    model: str | None = None
    tokenizer: str
    exactness: Literal["tokenizer", "heuristic"]


class VoiceObservationFields(BaseModel):
    """Content-free browser playback facts accepted for a voice event."""

    model_config = ConfigDict(extra="forbid")

    chunk_bytes: int | None = Field(None, ge=0, le=128 * 1024 * 1024)
    chunk_index: int | None = Field(None, ge=0)
    decode_seq: int | None = Field(None, ge=0)
    duration_ms: float | None = Field(None, ge=0, le=60 * 60 * 1000)
    sample_rate: float | None = Field(None, ge=1, le=768_000)
    channel_count: int | None = Field(None, ge=1, le=64)
    segment_is_last: bool | None = None
    schedule_seq: int | None = Field(None, ge=0)
    start_at_context_s: float | None = Field(None, ge=0)
    current_context_s: float | None = Field(None, ge=0)
    lead_ms: float | None = Field(None, ge=0, le=60 * 1000)
    observer_kind: Literal["analyser"] | None = None
    peak: float | None = Field(None, ge=0, le=16)
    elapsed_ms: float | None = Field(None, ge=0, le=60 * 60 * 1000)
    reason: Literal[
        "timeout",
        "interrupted",
        "context_closed",
        "context_replaced",
        "observer_unavailable",
        "no_source",
        "playback_ended",
        "unmounted",
    ] | None = None


class VoiceObservationRequest(BaseModel):
    """Browser-clock voice fact bound to a server-issued playback id."""

    model_config = ConfigDict(extra="forbid")

    event: Literal[
        "client.audio_chunk.received",
        "client.audio_segment.decoded",
        "client.audio_segment.scheduled",
        "client.audio_render.observed",
        "client.audio_render.not_observed",
    ]
    capture_id: str | None = Field(None, max_length=128)
    turn_id: str = Field(..., min_length=1, max_length=128)
    playback_id: str = Field(..., min_length=1, max_length=128)
    transport: Literal["http", "websocket"]
    client_monotonic_ms: float = Field(..., ge=0)
    client_time_origin_ms: float = Field(..., ge=0)
    fields: VoiceObservationFields = Field(default_factory=VoiceObservationFields)


class VoiceObservationResponse(BaseModel):
    accepted: Literal[True] = True


class VoicePlaybackAckRequest(BaseModel):
    """음성 재생 ACK 요청 (세그먼트 기반)"""

    playback_id: str = Field(..., description="서버가 발급한 playback id")
    played_segment_ids: list[str] = Field(default_factory=list, description="완료 재생된 세그먼트 ID 목록")
    active_segment_id: str | None = Field(None, description="현재 재생 중인 세그먼트 ID")
    active_elapsed_ms: float | None = Field(None, description="현재 세그먼트 경과 재생 시간(ms)")
    active_total_ms: float | None = Field(None, description="현재 세그먼트 전체 길이(ms)")


class VoicePlaybackAckResponse(BaseModel):
    """음성 재생 ACK 응답"""

    partial_text: str = ""
    total_text: str = ""
    completion_ratio: float = 0.0
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None


class ChatSession(BaseModel):
    """채팅 세션"""

    session_id: UUID
    user_id: UUID
    ai_instance_id: UUID
    name: str | None = None
    summary: str | None = None
    is_pinned: bool = False
    pinned_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ChatSessionListItem(BaseModel):
    """세션 목록 응답 행"""

    session_id: UUID
    ai_instance_id: UUID
    name: str | None = None
    summary: str | None = None
    message_count: int = 0
    display_message_count: int = 0
    last_message_time: datetime | None = None
    duration_minutes: float = 0
    preview: str | None = None
    is_pinned: bool = False
    pinned_at: datetime | None = None
    execution_status: str | None = None
    delivery_status: str | None = None
    runtime_execution_source: str | None = None
    runtime_active_count: int = 0
    runtime_active_execution_ids: list[str] = Field(default_factory=list)
    runtime_active_execution_sources: dict[str, str] = Field(default_factory=dict)
    runtime_pending_input_count: int = 0
    runtime_pending_input_revision: int = 0
    runtime_pending_hitl_request: dict[str, Any] | None = None


class ChatSessionListResponse(BaseModel):
    """AI 인스턴스 범위 세션 목록 응답"""

    ai_instance_id: UUID
    sessions: list[ChatSessionListItem] = Field(default_factory=list)
    total_count: int = 0
    filters_applied: dict[str, Any] = Field(default_factory=dict)
    message: str = ""


class ChatSessionUpdate(BaseModel):
    """채팅 세션 업데이트"""

    name: str | None = None
    summary: str | None = None
    is_pinned: bool | None = None


class ChatMessageUpdate(BaseModel):
    """채팅 메시지 업데이트 요청"""

    content: str = Field(..., description="수정할 메시지 내용")
