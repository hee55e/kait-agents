"""
PrivateWorldSession - 프라이빗 월드 세션
소유자만 참여자를 초대할 수 있는 비공개 세션
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.sessions.world.base_world_session import BaseWorldSession
from kait_os_main.db_models.user import User
from kait_os_main.db_models.world_session import ParticipantType, SessionType
from kait_os_main.db_models.world_session import WorldSession as WorldSessionModel
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class PrivateWorldSession(BaseWorldSession):
    """프라이빗 월드 세션

    특징:
    - 소유자만 AI 초대 가능
    - 초대된 참여자만 접근 가능
    - 팀 타입별 자동 AI 구성
    """

    def __init__(self, session_id: UUID, db: AsyncSession, owner_id: UUID):
        super().__init__(session_id, db, owner_id)
        # session_type is set via _session_model, not directly

    async def check_access(self, user_id: UUID) -> bool:
        """접근 권한 확인

        Args:
            user_id: 확인할 사용자 ID

        Returns:
            접근 가능 여부
        """
        # 소유자는 항상 접근 가능
        if user_id == self.owner_id:
            return True

        # 참여자인지 확인
        participant = await self._get_participant(user_id)
        return participant is not None

    async def can_invite(self, inviter_id: UUID) -> bool:
        """초대 권한 확인

        Args:
            inviter_id: 초대하려는 사용자 ID

        Returns:
            초대 가능 여부
        """
        # 프라이빗 세션에서는 소유자만 초대 가능
        return inviter_id == self.owner_id

    async def auto_invite_team_ais(self, team_type: str) -> list[dict[str, Any]]:
        """팀 타입에 따른 AI 자동 초대

        Args:
            team_type: 팀 타입 (general, development, creative 등)

        Returns:
            초대된 AI 목록
        """
        invited_ais = []

        # 팀 타입별 기본 AI 구성
        team_configs = {
            "general": ["assistant", "analyst"],
            "development": ["developer", "reviewer", "tester"],
            "creative": ["writer", "designer", "critic"],
            "research": ["researcher", "data_analyst", "summarizer"],
        }

        ai_roles = team_configs.get(team_type, ["assistant"])

        # AI 인스턴스 조회 및 초대
        from kait_os_main.crud.ai import crud_cognitive_architecture

        # 사용자의 모든 AI 인스턴스 가져오기
        ai_instances = await crud_cognitive_architecture.list_ai_instances(self.db, self.owner_id)

        # role에 맞는 AI 찾기 (이름이나 설명에 role 키워드가 포함된 AI)
        for role in ai_roles:
            matching_ai = None
            for ai in ai_instances:
                # AI 이름이나 설명에 role 키워드가 포함되어 있는지 확인
                if role.lower() in ai.name.lower() or (ai.description and role.lower() in ai.description.lower()):
                    matching_ai = ai
                    break

            # 매칭되는 AI가 없으면 첫 번째 AI 사용 (있는 경우)
            if not matching_ai and ai_instances:
                matching_ai = ai_instances[0]

            if matching_ai:
                await self.add_participant(
                    participant_id=matching_ai.ai_instance_id,
                    participant_type=ParticipantType.AI,
                    display_name=matching_ai.name,
                    role=role,
                    permissions={"can_message": True, "can_mention_others": True, "can_be_mentioned": True},
                )
                invited_ais.append({"id": str(matching_ai.ai_instance_id), "name": matching_ai.name, "role": role})

                # 같은 AI를 여러 번 초대하지 않도록 리스트에서 제거
                ai_instances = [ai for ai in ai_instances if ai.ai_instance_id != matching_ai.ai_instance_id]

        logger.info(f"[PrivateWorldSession] Auto-invited {len(invited_ais)} AIs for team type: {team_type}")
        return invited_ais

    @staticmethod
    async def create(
        db: AsyncSession,
        owner_id: UUID,
        name: str,
        description: str | None = None,
        team_type: str | None = None,  # None이면 AI 자동 초대 안함
        auto_invite_ais: list[UUID] | None = None,
    ) -> "PrivateWorldSession":
        """프라이빗 세션 생성

        Args:
            db: 데이터베이스 세션
            owner_id: 소유자 ID
            name: 세션 이름
            description: 세션 설명
            team_type: 팀 타입
            auto_invite_ais: 자동 초대할 AI ID 목록

        Returns:
            생성된 프라이빗 세션
        """
        # DB에 세션 생성
        session_model = WorldSessionModel(
            name=name,
            description=description,
            session_type=SessionType.PRIVATE,
            owner_id=owner_id,
            private_config={
                "team_type": team_type or "none",
                "auto_invite_ais": [str(ai_id) for ai_id in auto_invite_ais] if auto_invite_ais else [],
                "owner_exclusive": True,
            },
            session_metadata={
                "created_from": "private_team_builder",
                "team_type": team_type or "none",
                "version": "2.0",
            },
        )

        db.add(session_model)
        await db.commit()
        await db.refresh(session_model)

        # 세션 인스턴스 생성
        session = PrivateWorldSession(session_id=session_model.session_id, db=db, owner_id=owner_id)
        session._session_model = session_model

        # 소유자를 참여자로 추가
        from sqlalchemy import select as sql_select

        stmt = sql_select(User).where(User.user_id == owner_id)
        result = await db.execute(stmt)
        owner = result.scalar_one_or_none()
        owner_name = None
        if owner:
            owner_name = owner.username or owner.full_name or owner.email.split("@")[0] if owner.email else None
        owner_name = owner_name or "Session Owner"

        await session.add_participant(
            participant_id=owner_id,
            participant_type=ParticipantType.USER,
            display_name=owner_name,
            role="owner",
            permissions={
                "can_invite": True,
                "can_remove_others": True,
                "can_configure": True,
                "can_delete_session": True,
            },
        )

        # AI 자동 초대
        if auto_invite_ais:
            for ai_id in auto_invite_ais:
                from kait_os_main.crud.ai import crud_cognitive_architecture

                ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_id, owner_id)
                if ai_instance:
                    await session.add_participant(
                        participant_id=ai_id,
                        participant_type=ParticipantType.AI,
                        display_name=ai_instance.name,
                        role=ai_instance.name,
                        permissions={"can_message": True, "can_mention_others": True},
                    )
        elif team_type and team_type != "none":
            # team_type에 따른 자동 초대 (명시적으로 'none'이 아닌 경우만)
            await session.auto_invite_team_ais(team_type)

        logger.info(f"[PrivateWorldSession] Created: {name} ({session_model.session_id})")
        return session

    async def transfer_ownership(self, new_owner_id: UUID) -> bool:
        """소유권 이전

        Args:
            new_owner_id: 새 소유자 ID

        Returns:
            성공 여부
        """
        # 새 소유자가 참여자인지 확인
        new_owner = await self._get_participant(new_owner_id)
        if not new_owner:
            logger.warning(f"[PrivateWorldSession] Cannot transfer to non-participant: {new_owner_id}")
            return False

        # 소유권 이전
        self.owner_id = new_owner_id
        if self._session_model:
            self._session_model.owner_id = new_owner_id
            await self.db.commit()

        # 권한 업데이트
        new_owner.role = "owner"
        new_owner.permissions = {
            "can_invite": True,
            "can_remove_others": True,
            "can_configure": True,
            "can_delete_session": True,
        }
        await self.db.commit()

        # 이벤트 기록
        await self._save_to_history(
            sender_id=self.owner_id,
            content=f"Ownership transferred to {new_owner.display_name}",
            attachments=[],
            metadata={
                "sender_type": ParticipantType.USER.value,
                "message_type": "system",
                "event_type": "ownership_transferred",
                "new_owner_id": str(new_owner_id),
            },
        )

        logger.info(f"[PrivateWorldSession] Ownership transferred to {new_owner_id}")
        return True
