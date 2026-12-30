"""World Session Models - 프라이빗/퍼블릭 월드 세션 관리

프라이빗 월드 세션: 개인 AI 팀 구성 (현재 핵심)
퍼블릭 월드 세션: 다른 사용자와의 연합 (미래 확장)
"""

import enum
import uuid

from sqlalchemy import Boolean, Column, DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class SessionType(enum.Enum):
    """월드 세션 타입"""

    PRIVATE = "private"  # 개인 AI 팀 (기본값)
    PUBLIC = "public"  # 공개 월드 (미래)
    INVITE_ONLY = "invite_only"  # 초대 전용


class ParticipantType(enum.Enum):
    """참여자 타입"""

    USER = "user"  # 사용자
    AI = "ai"  # AI 인스턴스
    REMOTE_USER = "remote_user"  # 원격 사용자 (퍼블릭용)
    REMOTE_AI = "remote_ai"  # 원격 AI (퍼블릭용)


class TurnAction(enum.Enum):
    """턴 액션 타입"""

    COMPLETE = "complete"  # 턴 종료
    INVOKE_AI = "invoke_ai"  # 다른 AI 호출
    CONTINUE = "continue"  # 대화 계속
    DELEGATE = "delegate"  # 작업 위임


class WorldSession(Base):
    """월드 세션 - AI들과 사용자가 함께 하는 공간"""

    __tablename__ = "world_sessions"

    # 기본 필드
    session_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    description = Column(String(1000))
    session_type = Column(
        Enum(SessionType, values_callable=lambda obj: [e.value for e in obj]), default=SessionType.PRIVATE
    )

    # 소유자 정보 (CASCADE: 사용자 삭제 시 세션도 함께 삭제)
    owner_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)

    # 세션 설정
    max_participants = Column(Integer, default=10)  # 최대 참여자 수
    is_active = Column(Boolean, default=True)

    # 프라이빗 세션 전용 설정
    private_config = Column(JSONType(), default=dict)  # AI 팀 구성, 역할 정의 등
    """
    private_config 예시:
    {
        "team_type": "coding_team",  # 코딩팀, 연구팀, 창작팀 등
        "auto_invite_ais": ["ai_uuid1", "ai_uuid2"],  # 자동 초대할 AI들
        "default_roles": {
            "ai_uuid1": "architect",
            "ai_uuid2": "developer"
        }
    }
    """

    # 퍼블릭 세션 전용 설정 (미래 확장)
    public_config = Column(JSONType(), default=dict)
    """
    public_config 예시 (미래):
    {
        "federation_enabled": false,
        "auth_token": null,
        "allowed_domains": [],
        "discovery_settings": {}
    }
    """

    # 메타데이터
    session_metadata = Column(JSONType(), default=dict)  # 추가 설정, UI 커스터마이징 등

    # 타임스탬프
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    last_activity_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # 관계
    owner = relationship("User", back_populates="owned_world_sessions")
    participants = relationship("SessionParticipant", back_populates="session", cascade="all, delete-orphan")
    history = relationship("WorldSessionHistory", back_populates="session", cascade="all, delete-orphan")
    channels = relationship("SessionChannel", back_populates="session", cascade="all, delete-orphan")


class SessionParticipant(Base):
    """세션 참여자 - User 또는 AIInstance"""

    __tablename__ = "session_participants"

    id = Column(Integer, primary_key=True)
    session_id = Column(UUIDType(), ForeignKey("world_sessions.session_id"), nullable=False)

    # 참여자 식별
    participant_id = Column(UUIDType(), nullable=False)  # User ID or AIInstance ID
    participant_type = Column(Enum(ParticipantType, values_callable=lambda obj: [e.value for e in obj]), nullable=False)

    # 참여자 정보
    display_name = Column(String(255), nullable=False)
    role = Column(String(100))  # architect, developer, reviewer, assistant 등
    avatar_url = Column(String(500))  # 프로필 이미지

    # 권한 설정
    permissions = Column(JSONType(), default=dict)
    """
    permissions 예시:
    {
        "can_invite": true,
        "can_remove_others": false,
        "can_use_tools": ["web_search", "code_executor"],
        "can_call_others": true
    }
    """

    # 상태
    is_online = Column(Boolean, default=True)
    last_seen_at = Column(DateTime(timezone=True), server_default=func.now())
    joined_at = Column(DateTime(timezone=True), server_default=func.now())

    # AI 전용 필드
    ai_config = Column(JSONType(), default=dict)  # AI별 특수 설정
    """
    ai_config 예시:
    {
        "auto_respond": true,  # 자동 응답 여부
        "response_style": "concise",  # 응답 스타일
        "expertise_areas": ["python", "architecture"],
        "personality_traits": ["helpful", "critical"]
    }
    """

    # 관계
    session = relationship("WorldSession", back_populates="participants")

    # 제약 조건 - 동일 세션에 동일 참여자 중복 방지
    __table_args__ = (UniqueConstraint("session_id", "participant_id", name="uq_session_participant"),)


class WorldSessionHistory(Base):
    """세션 히스토리 - 모든 상호작용 기록"""

    __tablename__ = "session_history"

    id = Column(Integer, primary_key=True)
    session_id = Column(UUIDType(), ForeignKey("world_sessions.session_id"), nullable=False)

    # 발신자 정보
    sender_id = Column(UUIDType(), nullable=False)
    sender_type = Column(Enum(ParticipantType, values_callable=lambda obj: [e.value for e in obj]), nullable=False)
    sender_name = Column(String(255))

    # 메시지 정보
    message_type = Column(String(50), nullable=False)  # chat, tool_call, event, ai_call
    content = Column(JSONType(), nullable=False)
    """
    content 예시:
    - chat: {"text": "안녕하세요", "attachments": []}
    - tool_call: {"tool": "web_search", "args": {...}, "result": {...}}
    - ai_call: {"target_ai": "uuid", "request": "코드 리뷰해줘", "response": "..."}
    - event: {"type": "participant_joined", "data": {...}}
    """

    # 타겟 정보 (특정 대상에게 보낸 경우)
    target_id = Column(UUIDType())  # 갠톡용
    channel_id = Column(Integer, ForeignKey("session_channels.id"))  # 채널 메시지

    # 메타데이터
    session_metadata = Column(JSONType(), default=dict)
    timestamp = Column(DateTime(timezone=True), server_default=func.now())

    # 관계
    session = relationship("WorldSession", back_populates="history")
    channel = relationship("SessionChannel", back_populates="messages")


class SessionChannel(Base):
    """세션 내 서브 채널 - 갠톡, 단톡 지원"""

    __tablename__ = "session_channels"

    id = Column(Integer, primary_key=True)
    session_id = Column(UUIDType(), ForeignKey("world_sessions.session_id"), nullable=False)

    # 채널 정보
    channel_name = Column(String(255), nullable=False)
    channel_type = Column(String(50), nullable=False)  # direct, group, topic

    # 참여자 (JSONB로 UUID 리스트 저장)
    participants = Column(JSONType(), nullable=False, default=list)

    # 설정
    is_private = Column(Boolean, default=False)
    created_by = Column(UUIDType(), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # 관계
    session = relationship("WorldSession", back_populates="channels")
    messages = relationship("WorldSessionHistory", back_populates="channel")
