"""World Session Response Router
AI 응답에서 타겟을 추출하고 적절한 대상에게 라우팅
"""

import re
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class WorldSessionResponseRouter:
    """월드 세션 내 응답 라우팅 처리"""

    # 응답 타겟 패턴
    TARGET_PATTERN = r"\[RESPONSE_TARGET:\s*([^\]]+)\]"
    MENTION_PATTERN = r"^@([\w\s]+?)\s+"

    @staticmethod
    def extract_response_target(response_text: str) -> tuple[str, str]:
        """응답에서 타겟 정보 추출

        Returns:
            (target_type, cleaned_response)
            target_type: "USER", "AI:name", "USER:name", "CALLING_AI", "BROADCAST"
            cleaned_response: 타겟 태그가 제거된 응답
        """
        # 1. 먼저 @ 멘션 형식 확인
        mention_match = re.match(WorldSessionResponseRouter.MENTION_PATTERN, response_text)
        if mention_match:
            mentioned_name = mention_match.group(1).strip()
            cleaned = response_text[mention_match.end() :].strip()

            # 특수 멘션 처리
            if mentioned_name.lower() == "everyone":
                return "BROADCAST", cleaned
            elif mentioned_name.lower() == "caller":
                return "CALLING_AI", cleaned
            else:
                # 일반 참여자 멘션 - 나중에 구분할 예정
                return f"MENTION:{mentioned_name}", cleaned

        # 2. [RESPONSE_TARGET:...] 형식 확인
        target_match = re.search(WorldSessionResponseRouter.TARGET_PATTERN, response_text)
        if target_match:
            target = target_match.group(1).strip()
            # 태그 제거
            cleaned = re.sub(WorldSessionResponseRouter.TARGET_PATTERN, "", response_text).strip()
            return target, cleaned

        # 기본값: USER
        return "USER", response_text

    @staticmethod
    async def route_response(
        db: AsyncSession, session_id: UUID, sender_id: UUID, response_text: str, calling_ai_id: UUID | None = None
    ) -> dict[str, Any]:
        """응답을 적절한 대상에게 라우팅

        Args:
            db: DB 세션
            session_id: 월드 세션 ID
            sender_id: 응답한 AI의 ID
            response_text: AI 응답 텍스트
            calling_ai_id: 이 AI를 호출한 AI의 ID (있는 경우)

        Returns:
            라우팅 결과 정보
        """

        # 타겟 추출
        target_type, cleaned_response = WorldSessionResponseRouter.extract_response_target(response_text)

        result = {
            "original_response": response_text,
            "cleaned_response": cleaned_response,
            "target_type": target_type,
            "target_id": None,
            "target_name": None,
            "action": "respond",
        }

        # 타겟별 처리
        if target_type == "USER":
            result["target_id"] = None  # 기본 사용자
            result["target_name"] = "User"
            result["action"] = "respond_to_user"

        elif target_type.startswith("MENTION:"):
            # @ 멘션으로 특정 참여자 지정
            mentioned_name = target_type[8:].strip()
            participant = await WorldSessionResponseRouter._find_participant_by_name(db, session_id, mentioned_name)
            if participant:
                result["target_id"] = participant.participant_id
                result["target_name"] = participant.display_name
                if participant.participant_type == ParticipantType.AI:
                    result["action"] = "invoke_ai"
                    result["target_type"] = f"AI:{participant.display_name}"
                else:
                    result["action"] = "respond_to_user"
                    result["target_type"] = f"USER:{participant.display_name}"
            else:
                logger.warning(f"Participant '{mentioned_name}' not found. Defaulting to USER.")
                result["target_type"] = "USER"
                result["target_name"] = "User"
                result["action"] = "respond_to_user"

        elif target_type == "CALLING_AI":
            if calling_ai_id:
                # 호출한 AI 정보 가져오기
                calling_ai = await WorldSessionResponseRouter._get_participant(db, session_id, calling_ai_id)
                if calling_ai:
                    result["target_id"] = calling_ai_id
                    result["target_name"] = calling_ai.display_name
                    result["action"] = "respond_to_calling_ai"
                else:
                    # 호출한 AI를 찾을 수 없음 - 사용자에게 응답
                    result["target_type"] = "USER"
                    result["target_name"] = "User"
                    result["action"] = "respond_to_user"
            else:
                # 호출한 AI가 없음 - 사용자에게 응답
                result["target_type"] = "USER"
                result["target_name"] = "User"
                result["action"] = "respond_to_user"

        elif target_type.startswith("AI:"):
            # 특정 AI 지정
            ai_name = target_type[3:].strip()
            target_ai = await WorldSessionResponseRouter._find_ai_by_name(db, session_id, ai_name)
            if target_ai:
                result["target_id"] = target_ai.participant_id
                result["target_name"] = target_ai.display_name
                result["action"] = "invoke_ai"
            else:
                logger.warning(f"AI '{ai_name}' not found in session. Defaulting to USER.")
                result["target_type"] = "USER"
                result["target_name"] = "User"
                result["action"] = "respond_to_user"

        elif target_type == "BROADCAST":
            result["target_id"] = None
            result["target_name"] = "All Participants"
            result["action"] = "broadcast"

        else:
            # 알 수 없는 타겟 - 기본값 USER
            logger.warning(f"Unknown target type: {target_type}. Defaulting to USER.")
            result["target_type"] = "USER"
            result["target_name"] = "User"
            result["action"] = "respond_to_user"

        logger.info(
            f"Response routed: {result['action']} to {result['target_name']} (target_type: {result['target_type']})"
        )

        return result

    @staticmethod
    async def _get_participant(db: AsyncSession, session_id: UUID, participant_id: UUID) -> SessionParticipant | None:
        """참여자 정보 가져오기"""
        from sqlalchemy import select

        query = select(SessionParticipant).where(
            SessionParticipant.session_id == session_id, SessionParticipant.participant_id == participant_id
        )
        result = await db.execute(query)
        return result.scalar_one_or_none()

    @staticmethod
    async def _find_ai_by_name(db: AsyncSession, session_id: UUID, ai_name: str) -> SessionParticipant | None:
        """이름으로 AI 참여자 찾기"""
        from sqlalchemy import select

        query = select(SessionParticipant).where(
            SessionParticipant.session_id == session_id,
            SessionParticipant.participant_type == ParticipantType.AI,
            SessionParticipant.display_name.ilike(f"%{ai_name}%"),
        )
        result = await db.execute(query)
        return result.scalar_one_or_none()

    @staticmethod
    async def _find_participant_by_name(db: AsyncSession, session_id: UUID, name: str) -> SessionParticipant | None:
        """이름으로 모든 타입의 참여자 찾기 (USER 포함)"""
        from sqlalchemy import select

        query = select(SessionParticipant).where(
            SessionParticipant.session_id == session_id, SessionParticipant.display_name.ilike(f"%{name}%")
        )
        result = await db.execute(query)
        return result.scalar_one_or_none()
