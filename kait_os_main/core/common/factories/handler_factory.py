"""
Handler Factory - 핸들러 인스턴스 생성 중앙화
컨텍스트 매니저를 통한 일관된 핸들러 생성 및 관리
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from kait_os_main.core.common.handlers.attachment import AttachmentHandler
from kait_os_main.core.config import Config as CoreConfig

logger = logging.getLogger(__name__)


class HandlerFactory:
    """핸들러 생성 및 관리를 중앙화하는 팩토리"""

    @staticmethod
    @asynccontextmanager
    async def create_attachment_handler(
        base_path: str | None = None, user_id: UUID | None = None, session_id: UUID | None = None, user_config=None
    ) -> AsyncIterator[AttachmentHandler]:
        """AttachmentHandler 생성 (컨텍스트 매니저)

        우선순위:
        1. 명시적 base_path
        2. session_id 기반 경로 (world_sessions/...)
        3. user_id 기반 경로 (attachments/...)
        4. 기본 공유 경로

        Args:
            base_path: 명시적 기본 경로
            user_id: 사용자 ID (개인 세션용)
            session_id: 세션 ID (월드 세션용)
            user_config: UserExecutorConfig (파싱 설정 포함)

        Yields:
            AttachmentHandler: 첨부파일 핸들러 인스턴스
        """
        # Backward compatibility: some callers pass user_id as str(UUID).
        if user_id and isinstance(user_id, str):
            try:
                user_id = UUID(user_id)
            except ValueError as e:
                logger.debug(f"Invalid UUID string '{user_id}': {e}")
                user_id = None

        # user_config 자동 로드 (user_id가 있고 config가 없을 때)
        if user_id and not user_config:
            try:
                from kait_os_main.crud.user import get_user_config
                from kait_os_main.db_models.database import AsyncSessionLocal

                async with AsyncSessionLocal() as db:
                    user_config = await get_user_config(db, user_id)
            except Exception as e:
                logger.warning(f"Failed to load user_config for user {user_id}: {e}")

        # 경로 결정은 Config runtime root를 SSOT로 사용한다.
        storage_root = Path(CoreConfig.STORAGE_ROOT)

        if base_path:
            base_path_obj = Path(base_path)
            handler_path = str(base_path_obj if base_path_obj.is_absolute() else storage_root / base_path_obj)
        elif session_id:
            # 월드 세션용 경로
            handler_path = str(Path(CoreConfig.FILES_DIR) / "world_sessions" / str(session_id))
        elif user_id:
            # 개인 세션용 경로
            handler_path = str(Path(CoreConfig.ATTACHMENTS_DIR) / str(user_id))
        else:
            # 기본 공유 경로
            handler_path = str(Path(CoreConfig.ATTACHMENTS_DIR) / "shared")

        # 핸들러 생성 (user_config 전달)
        handler = AttachmentHandler(base_path=handler_path, user_config=user_config)

        try:
            yield handler
        finally:
            # 필요시 정리 작업
            # 예: 임시 파일 삭제, 리소스 해제 등
            pass

    @staticmethod
    def get_attachment_path(
        user_id: UUID | None = None, session_id: UUID | None = None, world_session: bool = False
    ) -> str:
        """첨부파일 저장 경로 계산

        Args:
            user_id: 사용자 ID
            session_id: 세션 ID
            world_session: 월드 세션 여부

        Returns:
            계산된 경로 문자열 (Config runtime root 기준 절대 경로)
        """
        if world_session and session_id:
            return str(Path(CoreConfig.FILES_DIR) / "world_sessions" / str(session_id))
        elif user_id:
            return str(Path(CoreConfig.ATTACHMENTS_DIR) / str(user_id))
        else:
            return str(Path(CoreConfig.ATTACHMENTS_DIR) / "shared")
