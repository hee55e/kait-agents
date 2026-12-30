# 파일명: schemas/world_session.py
"""
World Session Pydantic Schemas
월드 세션 관련 요청/응답 스키마
"""

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SessionType(str, Enum):
    """세션 타입 - DB enum과 일치"""

    PRIVATE = "private"
    PUBLIC = "public"
    INVITE_ONLY = "invite_only"


class ParticipantType(str, Enum):
    """참가자 타입 - DB enum과 일치"""

    USER = "user"
    AI = "ai"
    REMOTE_USER = "remote_user"
    REMOTE_AI = "remote_ai"


class TurnAction(str, Enum):
    """턴 액션 - DB enum과 일치"""

    COMPLETE = "complete"
    INVOKE_AI = "invoke_ai"
    CONTINUE = "continue"
    DELEGATE = "delegate"


class WorldSessionCreate(BaseModel):
    """월드 세션 생성 요청"""

    session_id: UUID | None = None
    name: str = Field(..., min_length=1, max_length=255, description="세션 이름")
    participant_ids: list[UUID] | None = Field(None, min_length=2, max_length=8, description="그룹에 초대할 기존 AI들")
    session_type: SessionType = Field(SessionType.PRIVATE, description="세션 타입")
    description: str | None = Field(None, max_length=1000, description="세션 설명")


class WorldSessionUpdate(BaseModel):
    """월드 세션 업데이트 요청"""

    name: str | None = Field(None, description="세션 이름")
    description: str | None = Field(None, max_length=1000, description="세션 설명")
    session_metadata: dict[str, Any] | None = Field(None, description="세션 메타데이터")


class ParticipantInfo(BaseModel):
    """참가자 정보"""

    id: int
    participant_id: UUID
    participant_type: str  # Changed to str to accept enum values
    display_name: str
    role: str | None = None
    avatar_url: str | None = None
    permissions: dict | None = None
    is_online: bool = True
    last_seen_at: datetime | None = None
    joined_at: datetime
    ai_config: dict | None = None

    model_config = ConfigDict(from_attributes=True)


class WorldSessionResponse(BaseModel):
    """월드 세션 응답"""

    session_id: UUID
    name: str
    owner_id: UUID
    session_type: str  # Changed to str to accept enum values
    description: str | None
    max_participants: int = 10
    is_active: bool = True
    private_config: dict | None = None
    public_config: dict | None = None
    session_metadata: dict | None = None
    participants: list[ParticipantInfo] = []
    created_at: datetime
    updated_at: datetime | None
    last_activity_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class ParticipantAdd(BaseModel):
    """참가자 추가 요청"""

    participant_id: UUID = Field(..., description="참가자 ID (AI 인스턴스 ID)")


class MessageRecord(BaseModel):
    """메시지 기록 요청"""

    sender_id: UUID | None = None  # 제공되지 않으면 current_user 사용
    sender_type: ParticipantType | None = ParticipantType.USER
    sender_name: str | None = None
    message_content: str
    target_id: UUID | None = None
    turn_action: TurnAction | None = None
    attachments: list[dict[str, Any]] | None = None  # 첨부 파일 추가


class SessionHistoryResponse(BaseModel):
    """세션 히스토리 응답"""

    id: int
    session_id: UUID
    sender_id: UUID
    sender_type: str  # Changed to str to accept enum values
    sender_name: str | None = None
    message_type: str
    content: dict[str, Any]  # JSON 타입으로 변경
    target_id: UUID | None = None
    channel_id: int | None = None
    session_metadata: dict[str, Any] | None = None
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)


class SessionChannelCreate(BaseModel):
    """세션 채널 생성 요청"""

    channel_name: str = Field(..., description="채널 이름")
    channel_type: str = Field("group", description="채널 타입: direct, group, topic")
    participants: list[UUID] = Field(default_factory=list, description="참여자 UUID 리스트")
    is_private: bool = Field(False, description="비공개 채널 여부")


class SessionChannelResponse(BaseModel):
    """세션 채널 응답"""

    id: int
    session_id: UUID
    channel_name: str
    channel_type: str
    participants: list[UUID]
    is_private: bool
    created_by: UUID
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
