# 파일명: db_models/chat_memory.py
# KAIT AI OS - 3단계 기억 모델: 일화 기억 (Episodic Memory)

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, event
from sqlalchemy.sql import func

from kait_os_main.core.common.message_analytics_projection import (
    build_message_analytics_projection,
)

from .database import Base
from .types import JSONType, UUIDType


class ChatMessage(Base):
    """
    일화 기억 (Episodic Memory): 특정 대화 세션의 모든 대화 원문 기록
    """

    __tablename__ = "chat_messages"

    message_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    session_id = Column(UUIDType(), nullable=False, index=True)
    ai_instance_id = Column(
        UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(UUIDType(), nullable=False, index=True)

    # 메시지 정보
    message_order = Column(Integer, nullable=False)  # 세션 내 메시지 순서
    sender_type = Column(String, nullable=False)  # 'user' 또는 'ai'
    content = Column(JSONType(), nullable=False)  # 메시지 내용 (텍스트 또는 멀티모달 배열)

    # 메타데이터
    timestamp = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    message_metadata = Column(JSONType(), default=dict)  # 추가 메타데이터

    # AI 관련 정보 (AI 메시지인 경우)
    processing_time_ms = Column(Integer, nullable=True)  # 처리 시간 (밀리초)

    # 도구 사용 추적 (LLM 메시지 배열 표준)
    tool_calls = Column(
        JSONType(), nullable=True
    )  # assistant 메시지: 도구 호출 목록 [{"id": "call_123", "name": "tool_name", "args": {...}}]
    tool_call_id = Column(String(255), nullable=True, index=True)  # tool 메시지: 응답 대상 호출 ID

    # ── 분석 투영(물리화) ─────────────────────────────────────────────────────
    # message_metadata에서 유도되는 값을 쓰기 시점에 계산해 저장한다. jsonb는 부분
    # 읽기가 불가능해 키 하나를 읽어도 blob 전체(라이브 최대 3.1MB)를 압축 해제하므로,
    # 읽기 시점 유도는 같은 답을 156배 느리게 낸다(실측). NULL은 "이 역할에는 해당
    # 없음" 또는 "아직 투영되지 않음"이며, 측정된 0이 아니다.
    # analytics_rules_version은 어휘 지문이라 규칙이 바뀌면 기존 행이 stale로 드러난다
    # — 읽는 쪽은 값과 stale 수를 같은 패스에서 세고, stale이 있으면 유도로 폴백한다.
    # owner: core/common/message_analytics_projection.py
    is_conversation_turn = Column(Boolean, nullable=True)
    analytics_client = Column(String(32), nullable=True)
    witnessed_input_tokens = Column(Integer, nullable=True)
    witnessed_output_tokens = Column(Integer, nullable=True)
    analytics_rules_version = Column(String(16), nullable=True)

    __table_args__ = (
        Index("idx_chat_messages_user_timestamp", "user_id", "timestamp"),
        Index("idx_chat_messages_user_sender_timestamp", "user_id", "sender_type", "timestamp"),
        # Model-context history is ordered within one session on every turn.
        Index("ix_chat_messages_session_order", "session_id", "message_order"),
        # Compaction boundary lookup must not detoast every message in long sessions.
        Index(
            "ix_chat_messages_compaction_summary",
            "session_id",
            "message_order",
            postgresql_where=(
                "(message_metadata ->> 'session_compaction_snapshot_id') IS NOT NULL"
            ),
        ),
        # Covers the activity block. `sender_type` joined the INCLUDE list because the
        # merged 30d pass needs it alongside processing_time_ms, and without it the
        # planner fell back to a Seq Scan over the 1.5 GB heap (EXPLAIN: 196,685 buffer
        # reads for 546k rows).
        Index(
            "idx_chat_messages_dashboard_activity_cover",
            "user_id",
            "timestamp",
            postgresql_include=["session_id", "ai_instance_id", "processing_time_ms", "sender_type"],
        ),
        # Covers every dashboard aggregate that reads the analytics projection, so those
        # queries never touch the heap (and therefore never touch TOAST).
        Index(
            "idx_chat_messages_analytics_projection",
            "user_id",
            "sender_type",
            "timestamp",
            postgresql_include=[
                "session_id",
                "message_order",
                "is_conversation_turn",
                "analytics_client",
                "witnessed_input_tokens",
                "witnessed_output_tokens",
                "analytics_rules_version",
            ],
        ),
    )


# Populating the projection here rather than at each call site: there are four places
# that build a ChatMessage today, and a fifth added later would silently write NULLs.
# The metadata is already an in-memory dict at this point, so this costs microseconds
# and never detoasts.
def _apply_analytics_projection(_mapper, _connection, target: "ChatMessage") -> None:
    projection = build_message_analytics_projection(
        sender_type=target.sender_type,
        metadata=target.message_metadata,
    )
    for field, value in projection.items():
        setattr(target, field, value)


event.listen(ChatMessage, "before_insert", _apply_analytics_projection)
# Metadata is rewritten after insert (incremental projection upserts), so the derived
# columns have to be recomputed or they would describe a superseded payload.
event.listen(ChatMessage, "before_update", _apply_analytics_projection)
