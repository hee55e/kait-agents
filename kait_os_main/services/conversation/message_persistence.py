# 파일명: services/conversation/message_persistence.py
"""
메시지 저장 서비스
- 개인/월드 세션 메시지 저장
- 백그라운드 태스크 처리
- 세션 메타데이터 관리

Note: SessionRegistry를 통해 세션을 생성합니다.
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main import db_models
from kait_os_main.core.common.content import UniversalContent, ensure_ucf, extract_text
from kait_os_main.core.common.metadata_persistence import sanitize_message_metadata_for_persistence
from kait_os_main.core.sessions import BaseSession
from kait_os_main.core.sessions.world.session_binding import (
    require_world_session_binding as require_world_session_execution_binding,
)
from kait_os_main.db_models.world_session import SessionType

logger = logging.getLogger(__name__)


class MessagePersistenceService:
    """메시지 저장 전담 서비스"""

    def __init__(self, db: AsyncSession, user_id: UUID | None = None):
        self.db = db
        self.user_id = user_id

    async def require_world_session_binding(
        self,
        *,
        world_session_id: UUID,
        ai_instance_id: UUID,
    ):
        return await require_world_session_execution_binding(
            self.db,
            world_session_id=world_session_id,
            user_id=self.user_id,
            ai_instance_id=ai_instance_id,
        )

    async def save_to_world_session(
        self,
        world_session_id: UUID,
        sender_id: UUID,
        sender_name: str,
        sender_type: str,
        content: UniversalContent,
        target_id: UUID | None = None,
        metadata: dict | None = None,
    ):
        """월드 세션에 메시지 저장"""
        try:
            await self.require_world_session_binding(
                world_session_id=world_session_id,
                ai_instance_id=sender_id,
            )
            # WorldSession 팩토리 패턴 사용 (session_type=PRIVATE 필요)
            from kait_os_main.core.sessions import WorldSession

            world_session = WorldSession(world_session_id, self.db, None, session_type=SessionType.PRIVATE)

            ucf_content = ensure_ucf(content)
            content_payload = {"ucf": ucf_content, "text": extract_text(ucf_content)}

            metadata_payload = sanitize_message_metadata_for_persistence(metadata)

            await world_session.add_history(
                session_id=world_session_id,
                sender_id=sender_id,
                sender_type=getattr(db_models.world_session.ParticipantType, sender_type.upper()),
                sender_name=sender_name,
                message_type="chat",
                content=content_payload,
                target_id=target_id,
                metadata=metadata_payload,
            )

            # WebSocket removed - using polling/SSE instead

            logger.info(f"✅ 월드 세션 히스토리에 저장 및 브로드캐스트: {world_session_id}")
        except Exception as e:
            logger.error(f"Failed to save to world session: {e}")
            raise

    def schedule_personal_session_save(
        self,
        background_tasks: BackgroundTasks,
        personal_session: BaseSession,
        ai_instance_id: UUID,
        user_message: UniversalContent,
        ai_response: UniversalContent,
        processing_time_ms: int,
        user_attachments: list | None = None,
        ai_attachments: list | None = None,
        ai_instance_name: str = None,
        ai_metadata: dict | None = None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
    ):
        """개인 세션 저장을 백그라운드 태스크로 예약"""
        from kait_os_main.core.sessions import PersonalSession

        # 세션 메타데이터 업데이트
        background_tasks.add_task(
            personal_session.upsert_session_metadata,
            ai_instance_id=ai_instance_id,
            session_name=PersonalSession.make_default_session_name(user_message),
        )

        # 대화 턴 저장
        background_tasks.add_task(
            personal_session.save_conversation_turn,
            user_message=user_message,
            ai_response=ai_response,
            processing_time_ms=processing_time_ms,
            user_attachments=user_attachments,
            ai_attachments=ai_attachments,
            ai_instance_name=ai_instance_name,
            ai_instance_id=ai_instance_id,
            ai_metadata=ai_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
        )

        logger.info(f"✅ 개인 세션 메시지 저장 예약: {personal_session.session_id}")

    async def save_user_message_to_world_session(
        self, world_session_id: UUID, user_id: UUID, message: UniversalContent, attachments: list | None = None
    ):
        """사용자 메시지를 월드 세션에 저장 및 브로드캐스트"""
        try:
            from kait_os_main.core.sessions import WorldSession

            world_session = WorldSession(world_session_id, self.db, user_id, session_type=SessionType.PRIVATE)

            ucf_content = ensure_ucf(message)
            content_payload = {"ucf": ucf_content, "text": extract_text(ucf_content)}
            if attachments:
                content_payload["attachments"] = attachments

            await world_session.add_history(
                session_id=world_session_id,
                sender_id=user_id,
                sender_type=db_models.world_session.ParticipantType.USER,
                sender_name="User",
                message_type="chat",
                content=content_payload,
            )

            # WebSocket removed - using polling/SSE instead

            logger.info(f"✅ 사용자 메시지 저장 및 브로드캐스트: {world_session_id}")
        except Exception as e:
            logger.error(f"Failed to save user message: {e}")

    async def upsert_incremental_ai_message(
        self,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        message_id: UUID | None = None,
        content: UniversalContent | None = None,
        tool_calls: list[dict] | None = None,
        ai_metadata: dict[str, Any] | None = None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
        processing_time_ms: int | None = None,
    ) -> UUID:
        """점진적 AI 메시지 저장 (upsert)"""
        from kait_os_main.core.common.repositories import MessageRepository

        repo = MessageRepository(self.db)
        return await repo.upsert_assistant_message(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            message_id=message_id,
            content=content,
            tool_calls=tool_calls,
            ai_metadata=ai_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
            processing_time_ms=processing_time_ms,

            ledger_owner_path="message_persistence.upsert_incremental_ai_message",
        )

    async def save_user_message(
        self,
        session_id: UUID,
        ai_instance_id: UUID | None,
        content: UniversalContent,
        input_type: str = "text",
        metadata: dict[str, Any] | None = None,
    ) -> UUID:
        """사용자 메시지 단독 저장 (Fail-Safe용)."""
        from kait_os_main.core.common.repositories import MessageRepository

        metadata_payload = dict(metadata) if isinstance(metadata, dict) else {}
        metadata_payload["input_type"] = input_type
        repo = MessageRepository(self.db)
        msg = await repo.save_message(
            session_id=session_id,
            sender_id=self.user_id,
            ai_instance_id=ai_instance_id,
            content=content,
            sender_type="user",
            metadata=metadata_payload,
        )
        return msg.message_id

    async def save_ai_message(
        self,
        session_id: UUID,
        ai_instance_id: UUID | None,
        content: UniversalContent,
        tokens_used: int = 0,
        processing_time_ms: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> UUID:
        """AI 메시지 단독 저장 (Fail-Safe/에러 처리용)"""
        from kait_os_main.core.common.repositories import MessageRepository

        repo = MessageRepository(self.db)
        
        final_meta = dict(metadata or {})
            
        msg = await repo.save_message(
            session_id=session_id,
            sender_id=self.user_id, # 요청자 ID
            ai_instance_id=ai_instance_id,
            content=content,
            sender_type="ai",
            metadata=final_meta,
            processing_time_ms=processing_time_ms,
            ledger_owner_path="message_persistence.save_ai_message",
        )
        return msg.message_id
