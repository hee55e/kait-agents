# 파일명: schemas/chat_memory.py
# KAIT AI OS - 3단계 기억 모델: 일화 기억 스키마

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ChatMessageBase(BaseModel):
    session_id: UUID
    sender_type: str = Field(...)  # user, ai, or ai:프로세서명
    content: str | list[dict[str, Any]] = Field(...)  # 멀티모달 지원: 문자열 또는 배열
    message_metadata: dict[str, Any] = {}
    processing_time_ms: int | None = None
    # 도구 사용 추적 (LLM 메시지 배열 표준)
    tool_calls: list[dict[str, Any]] | None = None  # assistant 메시지: 도구 호출 목록
    tool_call_id: str | None = None  # tool 메시지: 응답 대상 호출 ID
    # Note: attachments 필드는 DB에서 제거됨 (1adfa2235fc8 마이그레이션)
    # 첨부파일은 content 배열 내 multimodal 형식으로 처리됨


class ChatMessageCreate(ChatMessageBase):
    message_order: int = Field(..., ge=1)


class ChatMessage(ChatMessageBase):
    message_id: UUID
    ai_instance_id: UUID
    user_id: UUID
    message_order: int
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)


class ChatSessionSummary(BaseModel):
    """대화 세션 요약 정보"""

    session_id: UUID
    ai_instance_id: UUID
    user_id: UUID
    message_count: int
    first_message_time: datetime
    last_message_time: datetime
    session_duration_minutes: float
    topics_discussed: list[str] = []


class SteeringHistoryAnnotation(BaseModel):
    input_injection_id: str
    text: str
    state: Literal["not_applied_terminal"]

class ChatMessageResult(BaseModel):
    id: UUID
    filename: str
    media_type: str
    byte_count: int


class ChatMessageResultPublish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=65536)

class ChatMessageResponse(BaseModel):
    """API 응답을 위한 채팅 메시지 스키마"""

    message_id: UUID
    session_id: UUID
    sender_type: str
    content: str | list[dict[str, Any]]  # 멀티모달 지원
    message_order: int
    timestamp: datetime
    message_metadata: dict[str, Any] = {}
    processing_time_ms: int | None = None
    # tool_calls and tool_call_id from DB model
    tool_calls: list[dict[str, Any]] | None = None
    # Backend-owned ordered render tape for thin UI clients. Raw content/tool_calls/metadata remain compatibility/debug fields.
    segments: list[dict[str, object]] | None = None
    tool_call_id: str | None = None
    steering_annotations: list[SteeringHistoryAnnotation] | None = None
    result: ChatMessageResult | None = None
    results: list[ChatMessageResult] | None = None

    model_config = ConfigDict(from_attributes=True)


class ChatMessageHistoryPageResponse(BaseModel):
    """Bounded older-history page response for scroll-up pagination."""

    session_id: UUID
    items: list[ChatMessageResponse]
    limit: int
    before_message_order: int
    oldest_message_order: int | None = None
    newest_message_order: int | None = None
    next_before_message_order: int | None = None
    has_more: bool = False


class ChatMessageLongInputRange(BaseModel):
    unit: str = "unicode_code_point"
    start: int
    end: int


class ChatMessageLongInputRangeResponse(BaseModel):
    """Authenticated range projection for one message-bound durable long input."""

    schema_version: str = Field(alias="schema")
    message_id: UUID
    handle: str
    revision: int
    range: ChatMessageLongInputRange
    text: str
    total_chars: int
    total_utf8_bytes: int
    returned_chars: int
    returned_utf8_bytes: int
    next_offset: int | None = None
    eof: bool
    max_chars_applied: int


    model_config = ConfigDict(populate_by_name=True)


class ConversationHistory(BaseModel):
    """전체 대화 기록"""

    session_id: UUID
    messages: list[ChatMessage]
    summary: ChatSessionSummary | None = None


class ChatMessageUpdate(BaseModel):
    content: str
