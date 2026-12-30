"""
Session Factory - 세션 인스턴스 생성 중앙화
모든 세션 타입의 생성을 일관되게 관리

Note: 내부적으로 SessionRegistry에 위임합니다.
"""

import logging
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

# TYPE_CHECKING을 사용하여 순환 참조 방지
if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class SessionFactory:
    """세션 생성 및 관리를 중앙화하는 팩토리

    내부적으로 SessionRegistry에 위임하여 일관된 패턴 유지.
    """

    @classmethod
    def create_session(cls, session_type: str, session_id: UUID, db: AsyncSession, owner_id: UUID, **kwargs):
        """세션 인스턴스 생성

        Args:
            session_type: 세션 타입 ("personal" 또는 "world")
            session_id: 세션 ID
            db: 데이터베이스 세션
            owner_id: 소유자 ID
            **kwargs: 추가 파라미터 (WorldSession의 경우 session_type 등)

        Returns:
            BaseSession 인스턴스

        Raises:
            ValueError: 알 수 없는 세션 타입
        """
        # SessionRegistry에 위임
        from kait_os_main.core.sessions.registry import session_registry

        logger.debug(f"Creating {session_type} session: {session_id}")
        return session_registry.create(
            session_type=session_type, session_id=session_id, db=db, owner_id=owner_id, **kwargs
        )

    @classmethod
    def load_session(
        cls, session_type: str, session_id: UUID, db: AsyncSession, owner_id: UUID, **kwargs
    ):
        """세션 로드 (create와 동일하지만 의미적 명확성을 위해 제공)"""
        return cls.create_session(session_type, session_id, db, owner_id, **kwargs)

    @classmethod
    def get_session_path(cls, session_type: str, session_id: UUID) -> str:
        """세션별 파일 저장 경로 계산

        Args:
            session_type: 세션 타입
            session_id: 세션 ID

        Returns:
            계산된 경로 문자열
        """
        if session_type == "world":
            return f"files/world_sessions/{session_id}"
        elif session_type == "personal":
            return f"files/sessions/{session_id}"
        else:
            return f"files/sessions/{session_id}"

    @classmethod
    def is_valid_session_type(cls, session_type: str) -> bool:
        """유효한 세션 타입인지 확인

        Args:
            session_type: 확인할 세션 타입

        Returns:
            유효 여부
        """
        from kait_os_main.core.sessions.registry import session_registry

        return session_registry.can_handle(session_type)
