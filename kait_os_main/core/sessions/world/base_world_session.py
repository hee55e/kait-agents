"""
BaseWorldSession - 모든 월드 세션의 기반
프라이빗과 퍼블릭이 공유하는 공통 로직
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.utils import normalize_content
from kait_os_main.core.sessions.base.base_session import BaseSession
from kait_os_main.core.sessions.world.managers import MessageManager, RequestManager, WorldStreamingManager
from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant, SessionType, WorldSessionHistory
from kait_os_main.db_models.world_session import WorldSession as WorldSessionModel
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class BaseWorldSession(BaseSession):
    """모든 월드 세션의 기반 클래스

    공통 기능:
    - 참여자 관리
    - 메시지 라우팅
    - 히스토리 관리
    - 요청 취소
    - 스트리밍
    """

    def __init__(self, session_id: UUID, db: AsyncSession, owner_id: UUID):
        """
        Args:
            session_id: 월드 세션 ID
            db: 데이터베이스 세션
            owner_id: 세션 소유자 ID
        """
        # 월드 세션용 경로
        base_path = f"files/world_sessions/{session_id}"
        super().__init__(session_id, db, owner_id, base_path)

        # 매니저 초기화 (책임 분리)
        self.request_manager = RequestManager(session_id)
        self.message_manager = MessageManager(session_id, db)
        self.streaming_manager = WorldStreamingManager(session_id, self.message_manager)

        # 캐시
        self._participants_cache: list[SessionParticipant] | None = None
        self._session_model: WorldSessionModel | None = None

    # ========== Properties ==========

    @property
    def name(self) -> str | None:
        """세션 이름"""
        return self._session_model.name if self._session_model else None

    @property
    def session_type(self) -> SessionType | None:
        """세션 타입"""
        return self._session_model.session_type if self._session_model else None

    @property
    def description(self) -> str | None:
        """세션 설명"""
        return self._session_model.description if self._session_model else None

    @property
    def session_metadata(self) -> dict | None:
        """세션 메타데이터"""
        return self._session_model.session_metadata if self._session_model else {}

    @property
    def created_at(self) -> datetime | None:
        """세션 생성 시간"""
        return self._session_model.created_at if self._session_model else None

    @property
    def updated_at(self) -> datetime | None:
        """세션 업데이트 시간"""
        return self._session_model.updated_at if self._session_model else None

    @property
    def participants(self) -> list[SessionParticipant]:
        """세션 참여자 목록 - cached"""
        if self._participants_cache is not None:
            return self._participants_cache
        if self._session_model and hasattr(self._session_model, "participants"):
            return self._session_model.participants
        return []

    # ========== Message Management ==========

    async def delete_message(self, message_id: UUID) -> bool:
        """메시지 삭제 (소프트 삭제)

        Args:
            message_id: 삭제할 메시지 ID

        Returns:
            성공 여부
        """
        # 현재 owner_id를 삭제 요청자로 사용
        return await self.message_manager.delete_message(message_id, deleted_by=self.owner_id)

    async def edit_message(self, message_id: UUID, new_content: Any) -> bool:
        """메시지 수정

        Args:
            message_id: 수정할 메시지 ID
            new_content: 새로운 내용

        Returns:
            성공 여부
        """
        # 현재 owner_id를 수정 요청자로 사용
        return await self.message_manager.edit_message(message_id, new_content, edited_by=self.owner_id)

    async def restore_message(self, message_id: UUID) -> bool:
        """삭제된 메시지 복구

        Args:
            message_id: 복구할 메시지 ID

        Returns:
            성공 여부
        """
        return await self.message_manager.restore_message(message_id)

    # ========== 요청 관리 (RequestManager 위임) ==========

    async def cancel_all_requests(self) -> int:
        """모든 진행 중인 요청 취소"""
        result = await self.request_manager.cancel_all()
        cancelled_count = result["cancelled_count"]

        if cancelled_count > 0:
            await self._save_to_history(
                sender_id=self.owner_id,
                content=f"🛑 All requests cancelled ({cancelled_count} tasks)",
                attachments=[],
                metadata={
                    "sender_type": ParticipantType.USER.value,
                    "message_type": "system",
                    "event_type": "requests_cancelled",
                    **result,
                },
            )

        return cancelled_count

    def get_active_requests(self) -> list[dict[str, Any]]:
        """활성 요청 목록 반환"""
        return self.request_manager.get_active_requests()

    # ========== 메시지 관리 (MessageManager 위임) ==========

    async def add_history(
        self,
        session_id: UUID,
        sender_id: UUID,
        sender_type: str | ParticipantType,
        message_type: str,
        content: dict,
        sender_name: str | None = None,
        target_id: UUID | None = None,
        channel_id: int | None = None,
        metadata: dict | None = None,
    ) -> WorldSessionHistory:
        """세션 히스토리에 기록 추가 - MessageManager에 위임

        Args:
            session_id: 세션 ID
            sender_id: 발신자 ID
            sender_type: 발신자 타입
            message_type: 메시지 타입
            content: 메시지 내용
            sender_name: 발신자 이름
            target_id: 대상 ID
            channel_id: 채널 ID
            metadata: 추가 메타데이터

        Returns:
            생성된 히스토리 엔트리
        """
        # sender_type을 ParticipantType으로 변환
        sender_type_enum = self._normalize_participant_type(sender_type)

        # MessageManager에 위임
        history = await self.message_manager.add_message(
            sender_id=sender_id,
            sender_type=sender_type_enum,
            content=content,
            message_type=message_type,
            sender_name=sender_name,
            target_id=target_id,
            channel_id=channel_id,
            metadata=metadata,
        )

        # 세션 마지막 활동 시간 업데이트
        if self._session_model:
            self._session_model.last_activity_at = datetime.utcnow()
            await self.db.commit()

        return history

    async def delete_message(self, message_id: int) -> bool:
        """메시지 삭제 (소프트 삭제)"""
        success = await self.message_manager.delete_message(message_id, self.owner_id)

        # 시스템 메시지 기록을 제거하여 UI에 표시되지 않도록 함
        # if success:
        #     await self._save_to_history(
        #         sender_id=self.owner_id,
        #         content="Message deleted",
        #         attachments=[],
        #         metadata={
        #             'sender_type': ParticipantType.USER.value,
        #             'message_type': 'system',
        #             'event_type': 'message_deleted',
        #             'deleted_message_id': str(message_id)
        #         }
        #     )

        return success

    async def edit_message(self, message_id: int, new_content: str) -> bool:
        """메시지 수정"""
        success = await self.message_manager.edit_message(message_id, new_content, self.owner_id)

        # 시스템 메시지 기록을 제거하여 UI에 표시되지 않도록 함
        # if success:
        #     await self._save_to_history(
        #         sender_id=self.owner_id,
        #         content="Message edited",
        #         attachments=[],
        #         metadata={
        #             'sender_type': ParticipantType.USER.value,
        #             'message_type': 'system',
        #             'event_type': 'message_edited',
        #             'edited_message_id': str(message_id)
        #         }
        #     )

        return success

    async def search_messages(
        self, query: str, sender_id: UUID | None = None, message_type: str | None = None, limit: int = 50
    ) -> list[WorldSessionHistory]:
        """메시지 검색"""
        return await self.message_manager.search_messages(query, sender_id, message_type, limit)

    # ========== 히스토리 관리 (BaseSession 오버라이드) ==========

    async def _save_to_history(self, sender_id: UUID, content: Any, attachments: list[dict], metadata: dict | None):
        """히스토리 저장 - MessageManager 사용"""
        sender_type = metadata.get("sender_type", "USER") if metadata else "USER"
        message_type = metadata.get("message_type", "chat") if metadata else "chat"
        sender_name = metadata.get("sender_name") if metadata else None
        target_id = metadata.get("target_id") if metadata else None

        sender_type_enum = self._normalize_participant_type(sender_type)
        content_dict = self._normalize_content(content)

        if attachments:
            content_dict["attachments"] = attachments

        await self.message_manager.add_message(
            sender_id=sender_id,
            sender_type=sender_type_enum,
            content=content_dict,
            message_type=message_type,
            sender_name=sender_name,
            target_id=target_id,
            metadata=metadata,
        )

        # 세션 업데이트
        await self._update_last_activity()

    async def get_history(self, limit: int = 50, include_multimodal: bool = True) -> list[dict[str, Any]]:
        """월드 세션 히스토리 조회"""
        messages = await self.message_manager.get_messages(limit)

        # 표준 형식으로 변환
        formatted_messages = []
        for entry in messages:
            participant = await self._get_participant(entry.sender_id)

            msg = {
                "id": str(entry.id),
                "sender_id": str(entry.sender_id),
                "sender_type": entry.sender_type.value,
                "sender_name": participant.display_name if participant else "Unknown",
                "message_type": entry.message_type,
                "content": entry.content,
                "timestamp": entry.timestamp.isoformat(),
                "metadata": entry.session_metadata or {},
            }

            if include_multimodal and isinstance(entry.content, dict):
                multimodal_data = entry.content.get("multimodal")
                if multimodal_data:
                    msg["multimodal"] = multimodal_data

            formatted_messages.append(msg)

        return formatted_messages

    # ========== 참여자 관리 ==========

    async def add_participant(
        self,
        participant_id: UUID,
        participant_type: str | ParticipantType,
        display_name: str,
        role: str | None = None,
        permissions: dict | None = None,
    ) -> SessionParticipant:
        """참여자 추가

        Args:
            participant_id: 참여자 ID (users.user_id 또는 ai_instances.ai_instance_id)
            participant_type: 참여자 타입 (USER 또는 AI)
            display_name: 표시 이름
            role: 역할
            permissions: 권한

        Returns:
            생성된 SessionParticipant

        Raises:
            ValueError: 존재하지 않는 participant_id인 경우
        """
        participant_type_enum = self._normalize_participant_type(participant_type)

        # ✅ participant_id 존재 여부 검증
        await self._validate_participant_exists(participant_id, participant_type_enum)

        # Ensure display_name is never None
        if not display_name:
            display_name = f"User_{str(participant_id)[:8]}"

        existing = await self._get_participant(participant_id)
        if existing:
            logger.warning(f"Participant {participant_id} already in session")
            return existing

        participant = SessionParticipant(
            session_id=self.session_id,
            participant_id=participant_id,
            participant_type=participant_type_enum,
            display_name=display_name,
            role=role or "Participant",
            permissions=permissions or {},
        )

        self.db.add(participant)
        await self.db.commit()
        await self.db.refresh(participant)

        self._participants_cache = None

        # 이벤트 기록
        await self._save_to_history(
            sender_id=participant_id,
            content=f"{display_name} joined the session",
            attachments=[],
            metadata={
                "sender_type": participant_type_enum.value,
                "message_type": "event",
                "event_type": "participant_joined",
            },
        )

        return participant

    async def remove_participant(self, participant_id: UUID) -> bool:
        """참여자 제거"""
        participant = await self._get_participant(participant_id)
        if not participant:
            return False

        display_name = participant.display_name

        await self.db.delete(participant)
        await self.db.commit()

        self._participants_cache = None

        # 이벤트 기록
        await self._save_to_history(
            sender_id=participant_id,
            content=f"{display_name} left the session",
            attachments=[],
            metadata={
                "sender_type": participant.participant_type.value,
                "message_type": "event",
                "event_type": "participant_left",
            },
        )

        return True

    async def get_participants(self) -> list[SessionParticipant]:
        """모든 참여자 조회"""
        if self._participants_cache is not None:
            return self._participants_cache

        stmt = (
            select(SessionParticipant)
            .where(SessionParticipant.session_id == self.session_id)
            .order_by(SessionParticipant.joined_at)
        )
        result = await self.db.execute(stmt)
        self._participants_cache = result.scalars().all()

        return self._participants_cache

    # ========== 스트리밍 (StreamingManager 활용) ==========

    async def stream_ai_response(
        self, ai_id: UUID, orchestrator, pipeline, initial_input: str, pipeline_state: dict[str, Any]
    ) -> AsyncIterator[str]:
        """AI 응답 스트리밍"""
        from kait_os_main.crud.ai import crud_cognitive_architecture

        ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_id)
        ai_name = ai_instance.name if ai_instance else "Unknown AI"

        # 태스크 등록
        task = asyncio.current_task()
        if task:
            self.request_manager.register_task(
                task, {"ai_id": str(ai_id), "ai_name": ai_name, "request_type": "ai_response"}
            )

        # 스트리밍
        response_generator = orchestrator.run_pipeline(
            pipeline=pipeline, initial_input=initial_input, pipeline_state=pipeline_state
        )

        async for event in self.streaming_manager.stream_ai_response(
            ai_id=ai_id, ai_name=ai_name, response_generator=response_generator
        ):
            yield event

    # ========== 유틸리티 메서드 ==========

    async def _get_participant(self, participant_id: UUID) -> SessionParticipant | None:
        """참여자 조회"""
        stmt = select(SessionParticipant).where(
            SessionParticipant.session_id == self.session_id, SessionParticipant.participant_id == participant_id
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def _update_last_activity(self):
        """세션 마지막 활동 시간 업데이트"""
        session = await self.db.get(WorldSessionModel, self.session_id)
        if session:
            session.last_activity_at = datetime.utcnow()
            await self.db.commit()

    def _normalize_participant_type(self, participant_type: str | ParticipantType) -> ParticipantType:
        """ParticipantType 정규화"""
        if isinstance(participant_type, str):
            return ParticipantType[participant_type.upper()]
        return participant_type

    async def _validate_participant_exists(self, participant_id: UUID, participant_type: ParticipantType) -> None:
        """participant_id가 실제 존재하는지 검증합니다.

        Args:
            participant_id: 검증할 참여자 ID
            participant_type: 참여자 타입 (USER 또는 AI)

        Raises:
            ValueError: 존재하지 않는 participant_id인 경우
        """
        if participant_type == ParticipantType.USER:
            # users 테이블에서 확인
            from kait_os_main.db_models.user import User

            result = await self.db.execute(select(User.user_id).where(User.user_id == participant_id))
            if not result.scalar_one_or_none():
                logger.warning(f"User not found: {participant_id}")
                raise ValueError(f"존재하지 않는 사용자입니다: {participant_id}")

        elif participant_type == ParticipantType.AI:
            # ai_instances 테이블에서 확인
            from kait_os_main.db_models.cognitive_architecture import AIInstance

            result = await self.db.execute(
                select(AIInstance.ai_instance_id).where(AIInstance.ai_instance_id == participant_id)
            )
            if not result.scalar_one_or_none():
                logger.warning(f"AI instance not found: {participant_id}")
                raise ValueError(f"존재하지 않는 AI 인스턴스입니다: {participant_id}")

        elif participant_type in (ParticipantType.REMOTE_USER, ParticipantType.REMOTE_AI):
            # 원격 참여자는 현재 미지원 (향후 연합 기능)
            logger.warning(f"Remote participant type not supported yet: {participant_type}")
            # 검증 스킵 (향후 구현)
            pass

        else:
            logger.warning(f"Unknown participant type: {participant_type}")
            raise ValueError(f"알 수 없는 참여자 타입입니다: {participant_type}")

    def _normalize_content(self, content: Any) -> dict:
        """컨텐츠 정규화"""
        # 공통 유틸리티 함수 사용
        normalized = normalize_content(content)
        # list의 경우 parts로 변환 (WorldSession 특화)
        if isinstance(content, list) and "text" not in normalized:
            normalized = {"parts": content}
        return normalized
