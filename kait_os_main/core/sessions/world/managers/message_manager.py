"""
MessageManager - 월드 세션 메시지 관리
메시지 CRUD 작업을 담당
"""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.utils import normalize_content
from kait_os_main.db_models.world_session import ParticipantType, WorldSessionHistory
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class MessageManager:
    """월드 세션 메시지 관리

    책임:
    - 메시지 추가/조회/수정/삭제
    - 메시지 히스토리 관리
    - 메시지 메타데이터 처리
    """

    def __init__(self, session_id: UUID, db: AsyncSession):
        """
        Args:
            session_id: 월드 세션 ID
            db: 데이터베이스 세션
        """
        self.session_id = session_id
        self.db = db

    async def add_message(
        self,
        sender_id: UUID,
        sender_type: ParticipantType,
        content: dict,
        message_type: str = "chat",
        sender_name: str | None = None,
        target_id: UUID | None = None,
        channel_id: int | None = None,
        metadata: dict | None = None,
    ) -> WorldSessionHistory:
        """메시지 추가

        Args:
            sender_id: 발신자 ID
            sender_type: 발신자 타입
            content: 메시지 내용
            message_type: 메시지 타입
            sender_name: 발신자 이름
            target_id: 대상 ID
            channel_id: 채널 ID
            metadata: 추가 메타데이터

        Returns:
            생성된 메시지 엔트리
        """
        history = WorldSessionHistory(
            session_id=self.session_id,
            sender_id=sender_id,
            sender_type=sender_type,
            sender_name=sender_name,
            message_type=message_type,
            content=content,
            target_id=target_id,
            channel_id=channel_id,
            session_metadata=metadata or {},
        )

        self.db.add(history)
        await self.db.commit()
        await self.db.refresh(history)

        logger.debug(f"[MessageManager] Message added to session {self.session_id}")
        return history

    async def get_messages(
        self, limit: int = 50, offset: int = 0, include_deleted: bool = False
    ) -> list[WorldSessionHistory]:
        """메시지 조회

        Args:
            limit: 조회할 메시지 수
            offset: 시작 위치
            include_deleted: 삭제된 메시지 포함 여부

        Returns:
            메시지 리스트
        """
        query = select(WorldSessionHistory).where(WorldSessionHistory.session_id == self.session_id)

        # 삭제된 메시지 필터링
        if not include_deleted:
            # SQLAlchemy에서 JSON 필드 쿼리는 복잡하므로
            # 일단 모두 가져온 후 파이썬에서 필터링
            pass

        query = query.order_by(WorldSessionHistory.timestamp.desc())
        query = query.limit(limit).offset(offset)

        result = await self.db.execute(query)
        messages = result.scalars().all()

        # 삭제된 메시지 필터링 (Python에서 처리)
        if not include_deleted:
            messages = [m for m in messages if not (m.session_metadata and m.session_metadata.get("deleted"))]

        # 시간순 정렬 (오래된 것부터)
        messages.reverse()

        return messages

    async def delete_message(self, message_id: int, deleted_by: UUID) -> bool:
        """메시지 삭제 (실제 삭제)

        Args:
            message_id: 삭제할 메시지 ID
            deleted_by: 삭제 요청자 ID

        Returns:
            성공 여부
        """
        try:
            logger.info(f"[MessageManager] Attempting to delete message {message_id} from session {self.session_id}")
            message = await self.db.get(WorldSessionHistory, message_id)

            if not message:
                logger.warning(f"[MessageManager] Message {message_id} not found in database")
                return False

            if message.session_id != self.session_id:
                logger.warning(
                    f"[MessageManager] Message {message_id} belongs to different session: {message.session_id} != {self.session_id}"
                )
                return False

            # 실제로 데이터베이스에서 삭제
            await self.db.delete(message)
            await self.db.commit()

            logger.info(f"[MessageManager] Message {message_id} permanently deleted from database")
            return True

        except Exception as e:
            logger.error(f"[MessageManager] Failed to delete message: {e}")
            await self.db.rollback()
            return False

    async def edit_message(self, message_id: int, new_content: Any, edited_by: UUID) -> bool:
        """메시지 수정

        Args:
            message_id: 수정할 메시지 ID
            new_content: 새로운 내용
            edited_by: 수정 요청자 ID

        Returns:
            성공 여부
        """
        try:
            message = await self.db.get(WorldSessionHistory, message_id)

            if not message or message.session_id != self.session_id:
                logger.warning(f"[MessageManager] Message {message_id} not found")
                return False

            # 삭제된 메시지는 수정 불가
            if message.session_metadata and message.session_metadata.get("deleted"):
                logger.warning(f"[MessageManager] Cannot edit deleted message {message_id}")
                return False

            # 수정 히스토리 보존
            if not message.session_metadata:
                message.session_metadata = {}
            if "edit_history" not in message.session_metadata:
                message.session_metadata["edit_history"] = []

            message.session_metadata["edit_history"].append(
                {
                    "previous_content": message.content,
                    "edited_at": datetime.utcnow().isoformat(),
                    "edited_by": str(edited_by),
                }
            )

            # 내용 업데이트
            message.content = self._normalize_content(new_content)
            message.session_metadata["edited"] = True
            message.session_metadata["last_edited_at"] = datetime.utcnow().isoformat()
            message.session_metadata["last_edited_by"] = str(edited_by)

            await self.db.commit()

            logger.info(f"[MessageManager] Message {message_id} edited")
            return True

        except Exception as e:
            logger.error(f"[MessageManager] Failed to edit message: {e}")
            await self.db.rollback()
            return False

    async def get_message(self, message_id: int) -> WorldSessionHistory | None:
        """특정 메시지 조회

        Args:
            message_id: 메시지 ID

        Returns:
            메시지 객체 또는 None
        """
        message = await self.db.get(WorldSessionHistory, message_id)

        if message and message.session_id == self.session_id:
            return message
        return None

    async def restore_message(self, message_id: int) -> bool:
        """삭제된 메시지 복구

        Args:
            message_id: 복구할 메시지 ID

        Returns:
            성공 여부
        """
        try:
            message = await self.db.get(WorldSessionHistory, message_id)

            if not message or message.session_id != self.session_id:
                return False

            if message.session_metadata:
                message.session_metadata.pop("deleted", None)
                message.session_metadata.pop("deleted_at", None)
                message.session_metadata.pop("deleted_by", None)
                message.session_metadata["restored_at"] = datetime.utcnow().isoformat()

            await self.db.commit()

            logger.info(f"[MessageManager] Message {message_id} restored")
            return True

        except Exception as e:
            logger.error(f"[MessageManager] Failed to restore message: {e}")
            await self.db.rollback()
            return False

    def _normalize_content(self, content: Any) -> dict:
        """컨텐츠를 딕셔너리 형식으로 정규화"""
        # 공통 유틸리티 함수 사용
        normalized = normalize_content(content)
        # list의 경우 parts로 변환 (WorldSession 특화)
        if isinstance(content, list) and "text" not in normalized:
            normalized = {"parts": content}
        return normalized

    @staticmethod
    def _extract_searchable_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return extract_text(content)
        if isinstance(content, dict):
            text_value = content.get("text")
            if isinstance(text_value, str):
                return text_value
            nested = content.get("content")
            if nested is None:
                nested = content.get("parts")
            if nested is not None:
                return MessageManager._extract_searchable_text(nested)
            if content.get("type") == "text":
                return extract_text([content])
            return ""
        if isinstance(content, (bytes, bytearray, memoryview)):
            return bytes(content).decode("utf-8", errors="replace")
        if isinstance(content, (int, float, bool)):
            return json.dumps(content, ensure_ascii=False)
        return ""

    async def search_messages(
        self, query: str, sender_id: UUID | None = None, message_type: str | None = None, limit: int = 50
    ) -> list[WorldSessionHistory]:
        """메시지 검색

        Args:
            query: 검색어
            sender_id: 발신자 필터
            message_type: 메시지 타입 필터
            limit: 최대 결과 수

        Returns:
            검색 결과
        """
        stmt = select(WorldSessionHistory).where(WorldSessionHistory.session_id == self.session_id)

        if sender_id:
            stmt = stmt.where(WorldSessionHistory.sender_id == sender_id)

        if message_type:
            stmt = stmt.where(WorldSessionHistory.message_type == message_type)

        stmt = stmt.limit(limit)

        result = await self.db.execute(stmt)
        messages = result.scalars().all()

        # Python에서 텍스트 검색 (간단한 구현)
        if query:
            filtered = []
            for msg in messages:
                content_str = self._extract_searchable_text(msg.content)
                if query.lower() in content_str.lower():
                    filtered.append(msg)
            return filtered

        return messages
