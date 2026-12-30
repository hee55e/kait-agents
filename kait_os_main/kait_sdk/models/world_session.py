"""
KAIT SDK World Session Models - Multi-participant sessions and messaging
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .enums import ParticipantType, SessionType, TurnAction


class WorldSessionCreate(BaseModel):
    """World Session 생성 요청"""

    session_id: UUID | None = None
    name: str = Field(..., description="세션 이름")
    session_type: SessionType = Field(SessionType.PRIVATE, description="세션 타입")
    description: str | None = Field(None, description="세션 설명")


class WorldSessionUpdate(BaseModel):
    """World Session 업데이트 요청"""

    name: str | None = Field(None, description="세션 이름")
    description: str | None = Field(None, description="세션 설명")
    session_metadata: dict[str, Any] | None = Field(None, description="세션 메타데이터")


class ParticipantInfo(BaseModel):
    """참가자 정보"""

    id: int
    participant_id: UUID
    participant_type: str
    display_name: str
    role: str | None = None
    avatar_url: str | None = None
    permissions: dict[str, Any] | None = None
    is_online: bool = True
    last_seen_at: datetime | None = None
    joined_at: datetime
    ai_config: dict[str, Any] | None = None

    model_config = ConfigDict(from_attributes=True)


class WorldSession(BaseModel):
    """World Session"""

    session_id: UUID
    name: str
    owner_id: UUID
    session_type: str
    description: str | None
    max_participants: int = 10
    is_active: bool = True
    private_config: dict[str, Any] | None = None
    public_config: dict[str, Any] | None = None
    session_metadata: dict[str, Any] | None = None
    participants: list[ParticipantInfo] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime | None = None
    last_activity_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class ParticipantAdd(BaseModel):
    """참가자 추가 요청"""

    participant_id: UUID = Field(..., description="참가자 ID (AI 인스턴스 ID)")


class MessageRecord(BaseModel):
    """메시지 기록 요청"""

    sender_id: UUID | None = None
    sender_type: ParticipantType | None = ParticipantType.USER
    sender_name: str | None = None
    message_content: str
    target_id: UUID | None = None
    turn_action: TurnAction | None = None
    attachments: list[dict[str, Any]] | None = None


class SessionHistoryMessage(BaseModel):
    """세션 히스토리 메시지"""

    id: int
    session_id: UUID
    sender_id: UUID
    sender_type: str
    sender_name: str | None = None
    message_type: str
    content: dict[str, Any]
    target_id: UUID | None = None
    channel_id: int | None = None
    session_metadata: dict[str, Any] | None = None
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)
