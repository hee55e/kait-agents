"""
PersonalSession - 개인 세션 (1:1 대화)
기존 ConversationService의 개인 세션 로직을 재사용
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import UniversalContent, extract_text
from kait_os_main.core.common.repositories import MessageRepository
from kait_os_main.core.sessions.base.base_session import BaseSession
from kait_os_main.core.sessions.personal.session_binding import require_personal_session_binding
from kait_os_main.db_models.models import ChatSession

logger = logging.getLogger(__name__)


class PersonalSession(BaseSession):
    """개인 세션 - 1:1 대화

    기존 ConversationService의 개인 세션 관련 로직을 그대로 사용
    """

    def __init__(self, session_id: UUID, db: AsyncSession, owner_id: UUID):
        """
        Args:
            session_id: 세션 식별자
            db: 데이터베이스 세션
            owner_id: 사용자 ID
        """
        # 개인 세션용 경로
        base_path = f"files/attachments/{owner_id}"
        super().__init__(session_id, db, owner_id, base_path)

    async def _save_to_history(self, sender_id: UUID, content: Any, attachments: list[dict], metadata: dict | None):
        """히스토리 저장 - MessageRepository 사용"""
        try:
            # MessageRepository를 통한 저장
            repo = MessageRepository(self.db)
            message = await repo.save_message(
                session_id=self.session_id,
                sender_id=sender_id,
                content=content,
                sender_type=metadata.get("sender_type", "user") if metadata else "user",
                ai_instance_id=metadata.get("ai_instance_id") if metadata else None,
                attachments=attachments,
                metadata=metadata,
            )
            return message

        except Exception as e:
            logger.error(f"Failed to save message to history: {e}")
            raise

    async def get_history(self, limit: int = 50, include_multimodal: bool = True) -> list[dict[str, Any]]:
        """개인 세션 히스토리 조회 - MessageRepository 사용"""
        repo = MessageRepository(self.db)
        return await repo.get_session_history(
            session_id=self.session_id,
            limit=limit,
            include_multimodal=include_multimodal,
        )

    async def save_conversation_turn(
        self,
        user_message: UniversalContent,
        ai_response: UniversalContent,
        processing_time_ms: int,
        user_attachments: list[dict] | None = None,
        ai_attachments: list[dict] | None = None,
        ai_instance_name: str = None,
        ai_instance_id: UUID | None = None,
        user_metadata: dict[str, Any] | None = None,  # Add user_metadata
        ai_metadata: dict[str, Any] | None = None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
    ) -> None:
        """대화 턴 저장 - MessageRepository 사용

        Args:
            user_message: 사용자 메시지
            ai_response: AI 응답
            processing_time_ms: 처리 시간
            user_attachments: 사용자 첨부파일
            ai_attachments: AI 생성 첨부파일
            ai_instance_name: AI 인스턴스 이름
            ai_instance_id: AI 인스턴스 ID
            user_metadata: 사용자 요청 메타데이터
            ai_metadata: AI 응답 메타데이터
        """
        import traceback

        logger.info("[PersonalSession] save_conversation_turn called from:")
        for line in traceback.format_stack()[-5:-1]:
            logger.info(line.strip())

        repo = MessageRepository(self.db)
        await repo.save_conversation_turn(
            session_id=self.session_id,
            user_id=self.owner_id,
            user_message=user_message,
            ai_response=ai_response,
            ai_instance_id=ai_instance_id,
            user_attachments=user_attachments,
            ai_attachments=ai_attachments,
            processing_time_ms=processing_time_ms,
            ai_instance_name=ai_instance_name,
            user_metadata=user_metadata,  # Pass down
            ai_metadata=ai_metadata,
            canonical_turn_transcript=canonical_turn_transcript,
        )

    async def upsert_session_metadata(self, ai_instance_id: UUID, session_name: str | None = None) -> None:
        """세션 메타데이터 생성 또는 업데이트 - ConversationService에서 이동

        Args:
            ai_instance_id: AI 인스턴스 ID
            session_name: 세션 이름 (선택)

        Note:
            트랜잭션은 호출자가 관리합니다 (commit/rollback 없음)
        """
        # ``session_id`` possession is not authority.  Re-check the immutable
        # user/AI binding in the same transaction that creates or updates the
        # metadata row so preflight/write phase separation cannot overwrite a
        # foreign session.
        existing = await require_personal_session_binding(
            self.db,
            session_id=self.session_id,
            user_id=self.owner_id,
            ai_instance_id=ai_instance_id,
            allow_create=True,
        )

        if not existing:
            # 새 세션 생성
            now = datetime.now(UTC)
            new_session = ChatSession(
                session_id=self.session_id,
                user_id=self.owner_id,
                ai_instance_id=ai_instance_id,
                name=session_name or f"Session {now.strftime('%Y-%m-%d %H:%M')}",
                created_at=now,
                updated_at=now,
            )
            self.db.add(new_session)
            logger.info(f"Created new personal session: {self.session_id}")
        else:
            # 기존 세션 업데이트
            update_values: dict[str, Any] = {"ai_instance_id": ai_instance_id}
            if session_name and not existing.name:
                update_values["name"] = session_name

            update_stmt = (
                update(ChatSession)
                .where(ChatSession.session_id == self.session_id)
                .values(**update_values)
            )

            await self.db.execute(update_stmt)
            logger.debug(f"Updated personal session metadata: {self.session_id}")

    async def process_and_save_attachments(self, attachments: list[dict], persist: bool = True) -> list[dict]:
        """첨부파일 처리 및 저장 - ConversationService에서 이동

        Args:
            attachments: 첨부파일 리스트
            persist: DB에 저장 여부

        Returns:
            처리된 첨부파일 리스트
        """
        if not attachments:
            return []

        processed = []
        async with self.get_attachment_handler() as handler:
            for attachment in attachments:
                try:
                    # 첨부파일 처리 (base64 디코딩, 파일 저장 등)
                    processed_attachment = await handler.process_attachment(
                        attachment=attachment, session_id=self.session_id, user_id=self.owner_id
                    )

                    if persist and processed_attachment:
                        # DB에 저장이 필요한 경우 추가 처리
                        # (이미 AttachmentHandler에서 처리되므로 skip)
                        pass

                    processed.append(processed_attachment)

                except Exception as e:
                    logger.error(f"Failed to process attachment: {e}")
                    # 실패한 첨부파일은 건너뛰고 계속 진행
                    continue

        return processed

    @staticmethod
    def preserve_multimodal_metadata(content: Any) -> dict[str, Any]:
        """멀티모달 메타데이터 추출"""
        if not isinstance(content, list):
            return {}

        return {
            "has_images": any(p.get("type") in ["image", "image_url"] for p in content if isinstance(p, dict)),
            "has_text": any(p.get("type") == "text" for p in content if isinstance(p, dict)),
            "total_parts": len(content),
        }

    @staticmethod
    def make_default_session_name(user_message: UniversalContent | None) -> str:
        """첫 사용자 메시지에서 기본 세션명 생성"""
        text = extract_text(user_message)

        text = text.replace("\r", " ").replace("\n", " ")
        text = " ".join(text.split())

        if not text:
            return datetime.now(UTC).strftime("대화 %Y-%m-%d %H:%M")

        max_len = 30
        return text[:max_len] + ("…" if len(text) > max_len else "")
