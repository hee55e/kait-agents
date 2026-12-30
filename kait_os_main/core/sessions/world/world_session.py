"""
WorldSession - 월드 세션 팩토리 및 인터페이스
프라이빗/퍼블릭 세션을 적절히 생성하고 관리
"""

from typing import Any
from uuid import UUID

from kait_os_main.core.sessions.base.base_session import BaseSession
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from kait_os_main.core.sessions.world.private.private_world_session import PrivateWorldSession
from kait_os_main.core.sessions.world.public.public_world_session import PublicWorldSession
from kait_os_main.db_models.world_session import SessionParticipant, SessionType
from kait_os_main.db_models.world_session import WorldSession as WorldSessionModel
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class WorldSession(BaseSession):
    """월드 세션 팩토리

    실제 세션 타입에 따라 PrivateWorldSession 또는 PublicWorldSession 생성
    """

    def __new__(cls, session_id: UUID, db: AsyncSession, owner_id: UUID, session_type: SessionType = None):
        """세션 타입에 따라 적절한 클래스 인스턴스 생성

        Args:
            session_id: 세션 ID
            db: 데이터베이스 세션
            owner_id: 소유자 ID
            session_type: 세션 타입

        Note:
            이 메서드는 session_type이 미리 알려진 경우에만 직접 사용해야 합니다.
            DB에서 세션을 조회해야 하는 경우에는 get_world_session()을 사용하세요.
        """
        # session_type이 제공되지 않은 경우 기본값 사용
        if session_type is None:
            # DB 조회가 필요한 경우 get_world_session() 사용 권장
            logger.warning(
                "Creating WorldSession without session_type - defaulting to PRIVATE. Use get_world_session() for DB lookup."
            )
            session_type = SessionType.PRIVATE

        # 세션 타입에 따라 적절한 인스턴스 생성
        if session_type == SessionType.PRIVATE:
            return PrivateWorldSession(session_id, db, owner_id)
        elif session_type == SessionType.PUBLIC:
            return PublicWorldSession(session_id, db, owner_id)
        else:
            raise ValueError(f"Unknown session type: {session_type}")

    async def _save_to_history(
        self, sender_id: UUID, content: Any, attachments: list[dict], metadata: dict[str, Any] | None
    ) -> None:
        """WorldSession는 팩토리 엔트리포인트이므로 직접 저장은 지원하지 않습니다."""
        raise NotImplementedError(
            "WorldSession is a session factory entrypoint. Use concrete session instances directly."
        )

    async def get_history(self, limit: int = 50, include_multimodal: bool = True) -> list[dict[str, Any]]:
        """WorldSession는 팩토리 엔트리포인트이므로 직접 히스토리 조회는 지원하지 않습니다."""
        raise NotImplementedError(
            "WorldSession is a session factory entrypoint. Use concrete session instances directly."
        )

    @staticmethod
    async def create_world_session(
        db: AsyncSession,
        owner_id: UUID,
        name: str,
        session_type: SessionType = SessionType.PRIVATE,
        description: str | None = None,
        **kwargs,
    ) -> PrivateWorldSession | PublicWorldSession:
        """월드 세션 생성 (프라이빗/퍼블릭)

        Args:
            db: 데이터베이스 세션
            owner_id: 소유자 ID
            name: 세션 이름
            session_type: 세션 타입
            description: 세션 설명
            **kwargs: 추가 설정 (team_type, auto_invite_ais 등)

        Returns:
            생성된 월드 세션 인스턴스
        """
        if session_type == SessionType.PUBLIC:
            raise NotImplementedError("Public world sessions are planned for future release.")

        # 프라이빗 세션 생성
        return await PrivateWorldSession.create(
            db=db,
            owner_id=owner_id,
            name=name,
            description=description,
            team_type=kwargs.get("team_type"),  # None이면 AI 초대 안함
            auto_invite_ais=kwargs.get("auto_invite_ais"),
        )

    @staticmethod
    async def get_world_session(db: AsyncSession, session_id: UUID) -> PrivateWorldSession | PublicWorldSession | None:
        """월드 세션 조회

        Args:
            db: 데이터베이스 세션
            session_id: 세션 ID

        Returns:
            월드 세션 인스턴스 또는 None
        """
        # Eagerly load participants to avoid lazy loading issues
        stmt = (
            select(WorldSessionModel)
            .options(selectinload(WorldSessionModel.participants))
            .where(WorldSessionModel.session_id == session_id)
        )

        result = await db.execute(stmt)
        session_model = result.scalar_one_or_none()

        if not session_model:
            return None

        # 세션 타입에 따라 적절한 인스턴스 생성
        if session_model.session_type == SessionType.PRIVATE:
            session = PrivateWorldSession(session_id=session_id, db=db, owner_id=session_model.owner_id)
        elif session_model.session_type == SessionType.PUBLIC:
            session = PublicWorldSession(session_id=session_id, db=db, owner_id=session_model.owner_id)
        else:
            raise ValueError(f"Unknown session type: {session_model.session_type}")

        session._session_model = session_model
        return session

    @staticmethod
    async def get_user_sessions(
        db: AsyncSession, user_id: UUID, include_public: bool = False
    ) -> list[WorldSessionModel]:
        """사용자가 참여중인 세션 목록 조회

        Args:
            db: 데이터베이스 세션
            user_id: 사용자 ID
            include_public: 퍼블릭 세션 포함 여부

        Returns:
            세션 모델 리스트
        """
        query = (
            select(WorldSessionModel)
            .join(SessionParticipant, WorldSessionModel.session_id == SessionParticipant.session_id)
            .where(SessionParticipant.participant_id == user_id)
        )

        if not include_public:
            query = query.where(WorldSessionModel.session_type == SessionType.PRIVATE)

        result = await db.execute(query)
        return result.scalars().all()

    @staticmethod
    async def check_user_access(db: AsyncSession, session_id: UUID, user_id: UUID) -> bool:
        """사용자의 세션 접근 권한 확인

        Args:
            db: 데이터베이스 세션
            session_id: 세션 ID
            user_id: 사용자 ID

        Returns:
            접근 가능 여부
        """
        session = await WorldSession.get_world_session(db, session_id)
        if not session:
            return False

        return await session.check_access(user_id)
