"""
Message Handler - 메시지 히스토리 및 컨텍스트 관리
"""

import logging
from typing import Any

from kait_os_main.core.common.content import is_multimodal
from kait_os_main.schemas.message import Message

logger = logging.getLogger(__name__)


class MessageHandler:
    """메시지 히스토리 및 컨텍스트 관리를 담당하는 핸들러"""

    def __init__(self, session_id: str | None, db, user_id: str | None = None):
        self.session_id = session_id
        self.db = db
        self.user_id = user_id  # 사용자 격리를 위한 필터

    async def prepare_system_message(self, context) -> Any:
        """
        시스템 메시지를 준비

        Args:
            context: 시스템 컨텍스트 (str 또는 BuildContextResponse 객체)

        Returns:
            system_prompt: 시스템 프롬프트 (텍스트 또는 멀티모달 배열)
        """
        if hasattr(context, "final_text_prompt"):
            # BuildContextResponse 객체인 경우
            system_content = []

            # 텍스트 파트 추가
            if context.final_text_prompt:
                system_content.append({"type": "text", "text": context.final_text_prompt})

            # 시스템 메시지용 컨텐츠 (멀티모달 배열 또는 텍스트)
            system_prompt = system_content if len(system_content) > 1 else context.final_text_prompt
        else:
            # 문자열 형식 지원
            system_prompt = str(context)

        return system_prompt

    async def initialize_message_history(
        self,
        has_chat_history_filter: bool,
        execution_logs: list[dict[str, Any]],
        system_prompt: Any,
        step: int,
        total_steps: int,
    ) -> list[Message]:
        """
        메시지 히스토리 초기화

        Returns:
            List[Message]: 초기화된 메시지 리스트
        """
        _ = (has_chat_history_filter, execution_logs, step, total_steps)
        messages = [Message.system(system_prompt)]
        logger.info("[MessageHandler] Structured context owns history; using system message only")

        for idx, msg in enumerate(messages):
            try:
                logger.debug(
                    "[MessageHandler] message[%s] role=%s type=%s",
                    idx,
                    getattr(msg, "role", "unknown"),
                    type(getattr(msg, "content", None)).__name__,
                )
            except Exception as e:
                logger.warning(f"[MessageHandler] Failed to log message[{idx}]: {e}")

        return messages

    async def restore_db_messages(
        self,
        messages: list[Message],
        has_chat_history_filter: bool,
        execution_logs: list[dict[str, Any]],
        message_repository=None,  # 의존성 주입으로 변경
    ) -> tuple[list[Message], bool]:
        """
        DB에서 멀티모달 메시지 확인 및 복원

        Args:
            messages: 기존 메시지 리스트
            has_chat_history_filter: 히스토리 필터 활성화 여부
            execution_logs: 실행 로그
            message_repository: MessageRepository 인스턴스 (선택적)

        Returns:
            tuple: (messages, has_multimodal_in_db)
        """
        _ = (has_chat_history_filter, execution_logs, message_repository)
        logger.info("[MessageHandler] Structured context owns history; skipping DB history restoration")
        return messages, False

    def check_multimodal_in_history(self, messages: list[Message]) -> bool:
        """
        메시지 히스토리에 멀티모달 콘텐츠가 있는지 확인

        Returns:
            bool: 멀티모달 콘텐츠 존재 여부
        """
        for msg in messages:
            if hasattr(msg, "content") and is_multimodal(getattr(msg, "content", None)):
                return True
        return False
