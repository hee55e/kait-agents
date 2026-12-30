# 파일명: services/conversation/ai_interaction.py
"""
World Session AI 상호작용 서비스
- @멘션 파싱 및 라우팅
- AI 참여자 인식

Note: 멘션 기반 AI 호출은 향후 다른 방식으로 대체될 예정
"""

import logging
import re
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import UniversalContent, extract_text
from kait_os_main.db_models.world_session import ParticipantType, SessionParticipant

logger = logging.getLogger(__name__)


class AIInteractionService:
    """World Session에서 @멘션 파싱 전담 서비스"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def parse_mentions_and_route(
        self, response_text: UniversalContent, world_session_id: UUID, sender_ai_id: UUID
    ) -> tuple[UUID | None, bool]:
        """
        AI 응답에서 @멘션을 파싱하고 타겟을 결정

        Returns:
            (target_id, should_trigger_ai) - 타겟 AI ID와 트리거 여부
        """
        text = extract_text(response_text)

        # 특수 멘션 먼저 처리 (@self, @everyone, @caller)
        if re.search(r"@self\b", text, re.IGNORECASE):
            logger.info(f"🔄 @self detected - self-invocation by {sender_ai_id}")
            return sender_ai_id, True

        if re.search(r"@everyone\b", text, re.IGNORECASE):
            logger.info("📢 @everyone detected - broadcasting without AI trigger")
            return None, False

        if re.search(r"@caller\b", text, re.IGNORECASE):
            logger.info("↩️ @caller detected - feature not yet implemented")
            return None, False

        # 참여자 기반 정확한 멘션 처리
        try:
            from sqlalchemy import select

            # 모든 참여자 가져오기 (User + AI)
            query = select(SessionParticipant).where(SessionParticipant.session_id == world_session_id)
            result = await self.db.execute(query)
            participants = result.scalars().all()

            # 참여자 이름 맵 생성 (소문자로 정규화)
            participant_map = {}
            for p in participants:
                participant_map[p.display_name.lower()] = p

            # 텍스트에서 모든 @ 위치 찾기
            at_positions = [m.start() for m in re.finditer(r"@", text)]

            # 각 @ 위치에서 참여자 매칭 시도
            for pos in at_positions:
                # @ 뒤의 텍스트 (최대 50자)
                text_after = text[pos + 1 : min(pos + 51, len(text))].lower()

                # 가장 긴 매칭 찾기
                best_match = None
                best_length = 0

                for name, participant in participant_map.items():
                    if text_after.startswith(name):
                        # 이름 뒤 문자 확인 (단어 경계)
                        if len(text_after) > len(name):
                            next_char = text_after[len(name)]
                            # 영문자가 바로 이어지면 스킵 (부분 매칭 방지)
                            if next_char.isalpha() and ord(next_char) < 128:
                                continue

                        # 더 긴 매칭 우선
                        if len(name) > best_length:
                            best_match = participant
                            best_length = len(name)

                # 첫 번째 유효한 매칭 처리
                if best_match:
                    # 자기 자신
                    if best_match.participant_id == sender_ai_id:
                        logger.info(f"🔄 Self-mention: @{best_match.display_name}")
                        return best_match.participant_id, True

                    # AI 참여자
                    if best_match.participant_type == ParticipantType.AI:
                        logger.info(f"🎯 AI mention: @{best_match.display_name}")
                        return best_match.participant_id, True

                    # User 참여자
                    logger.info(f"👤 User mention: @{best_match.display_name}")
                    return best_match.participant_id, False

            logger.info("ℹ️ No valid participant mentions found")
            return None, False

        except Exception as e:
            logger.error(f"Error parsing mentions: {e}")
            return None, False
