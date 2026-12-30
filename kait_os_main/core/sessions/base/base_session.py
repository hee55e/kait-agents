"""
BaseSession - 모든 세션의 기반 클래스
리팩토링을 통해 ConversationService와 WorldSessionService의 공통 부분 추출
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.factories import HandlerFactory

# 공통 핸들러들 import (Phase 1에서 이동한 것들)
from kait_os_main.core.common.handlers import MultimodalHandler


class BaseSession(ABC):
    """모든 세션의 기반 클래스

    세션의 핵심 책임:
    1. 히스토리 관리 (주체)
    2. 멀티모달/첨부파일 처리
    3. 참여자 관리 (월드 세션)

    Note: 이것은 기존 ConversationService와 WorldSessionService의
          공통 부분을 추출한 것입니다 (새로운 구현 X)
    """

    def __init__(self, session_id: UUID, db: AsyncSession, owner_id: UUID, base_path: str | None = None):
        """
        Args:
            session_id: 세션 식별자
            db: 데이터베이스 세션
            owner_id: 세션 소유자 ID
            base_path: 파일 저장 기본 경로
        """
        self.session_id = session_id
        self.db = db
        self.owner_id = owner_id

        # 공통 핸들러 초기화 (이미 존재하는 핸들러들 재사용)
        self.multimodal_handler = MultimodalHandler()
        # AttachmentHandler는 컨텍스트 매니저로 생성
        # MessageHandler는 순환 참조 문제로 하위 클래스에서 초기화
        self.message_handler = None

        # 파일 저장 경로
        self.base_path = base_path or f"files/sessions/{session_id}"

    @asynccontextmanager
    async def get_attachment_handler(self) -> AsyncIterator:
        """요청 스코프 AttachmentHandler 생성 (HandlerFactory 사용)"""
        async with HandlerFactory.create_attachment_handler(base_path=self.base_path) as handler:
            yield handler

    async def add_message(
        self, content: Any, sender_id: UUID, attachments: list[dict] | None = None, metadata: dict | None = None
    ) -> dict[str, Any]:
        """메시지 추가 - 공통 핸들러 사용

        이것은 ConversationService의 기존 로직을 재사용합니다
        """

        # 1. 멀티모달 처리 - content 그대로 사용 (이미 처리된 상태)
        multimodal_content = content

        # 2. 첨부파일 처리 (기존 로직 그대로)
        processed_attachments = []
        if attachments:
            async with self.get_attachment_handler() as handler:
                processed_attachments = await handler.process_attachments(attachments)

        # 3. 히스토리에 저장 (하위 클래스에서 구현)
        await self._save_to_history(
            sender_id=sender_id, content=multimodal_content, attachments=processed_attachments, metadata=metadata
        )

        return {"content": multimodal_content, "attachments": processed_attachments, "metadata": metadata}

    @abstractmethod
    async def _save_to_history(self, sender_id: UUID, content: Any, attachments: list[dict], metadata: dict | None):
        """히스토리 저장 - 하위 클래스에서 구현"""
        pass

    @abstractmethod
    async def get_history(self, limit: int = 50, include_multimodal: bool = True) -> list[dict[str, Any]]:
        """히스토리 조회 - 하위 클래스에서 구현"""
        pass
