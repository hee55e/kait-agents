# 파일명: kait_os_main/core/context/filters/world_session_filter.py
"""
World Session Context Filter - AI가 월드 세션을 인지하는 필터 (Refactored)

이 필터를 통해 AI는:
1. 현재 월드 세션의 참여자, 규칙, 상호작용 방법을 인지합니다. (시스템 프롬프트 역할)
2. 모든 참여자의 대화 기록을 구조화된 메시지 형식으로 공유받습니다. (대화 기록 역할)
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.tool_activity import (
    extract_tool_activity_from_metadata_payload,
    get_tool_args,
    get_tool_result,
)
from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.core.sessions.world.session_binding import require_world_session_binding
from kait_os_main.db_models.world_session import (
    ParticipantType,
    SessionParticipant,
    WorldSession as WorldSessionModel,
    WorldSessionHistory,
)
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class WorldSessionFilter(BaseContextFilter):
    """
    AI가 월드 세션을 인지하고 다중 참여자 대화에 참여하기 위한 컨텍스트 필터.
    chat_history_filter.py와 아키텍처적 일관성을 유지합니다.
    """
    filter_type = "world_session"

    def __init__(self, db: AsyncSession):
        super().__init__(db)

    async def apply(
        self,
        processor_id: UUID,
        world_session_id: UUID | None = None,
        include_history: bool = True,
        user_id: UUID | None = None,
        ai_instance_id: UUID | None = None,
        **kwargs,
    ) -> ContextPart | None:
        """
        월드 세션 컨텍스트를 생성합니다.

        - content: 세션 정보 및 상호작용 규칙을 담은 시스템 프롬프트
        - metadata.history_messages: 실제 대화 기록 (구조화된 메시지 리스트)
        """
        if isinstance(world_session_id, str):
            try:
                world_session_id = UUID(world_session_id)
            except ValueError:
                logger.error(f"Invalid UUID string for world_session_id: {world_session_id}")
                return None

        if not world_session_id:
            logger.debug(f"No world_session_id provided for processor {processor_id}, skipping filter.")
            return None

        session = await require_world_session_binding(
            self.db,
            world_session_id=world_session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

        # 1. 세션의 모든 참여자 정보 가져오기
        participants = await self._get_participants(world_session_id)

        # 2. LLM에게 전달할 시스템 프롬프트(지침) 생성
        system_prompt_content = self._format_system_prompt(session, participants, ai_instance_id)

        # 3. 구조화된 대화 기록 생성
        history_messages = []
        if include_history:
            history_entries = await self._get_recent_history(world_session_id)
            history_messages = self._convert_history_to_messages(history_entries, ai_instance_id)

        logger.info(f"Generated {len(history_messages)} history messages for World Session {world_session_id}")

        parts = [
            ContextPart(
                type="world_session",
                content=system_prompt_content,
                metadata={
                    "source_filter": "world_session_filter",
                    "session_id": str(world_session_id),
                    "session_name": session.name,
                    "participant_count": len(participants),
                },
            )
        ]

        if history_messages:
            parts.append(
                ContextPart(
                    type="chat_history_messages",
                    content=history_messages,
                    metadata={
                        "source_filter": "world_session_filter",
                        "session_id": str(world_session_id),
                        "message_count": len(history_messages),
                    },
                )
            )

        return parts if len(parts) > 1 else parts[0]

    def _format_system_prompt(
        self, session: WorldSessionModel, participants: list[SessionParticipant], current_id: UUID
    ) -> str:
        """세션 정보와 상호작용 규칙을 설명하는 시스템 프롬프트를 생성합니다."""

        session_info = f"""
=== 🗣️ WORLD SESSION BRIEFING ===
You are participating in a collaborative multi-agent session named "{session.name}".
Your goal is to work with other participants to achieve the user's objectives.

Description: {session.description or "No description provided."}
"""

        participants_info = "=== 👥 PARTICIPANTS ===\n"
        for p in participants:
            is_me = " (This is YOU)" if p.participant_id == current_id else ""
            p_type = "AI" if p.participant_type == ParticipantType.AI else "Human"
            # Preserve the real routing token or omit it. Never invent an @alias.
            mention = "" if is_credential_bearing_text(p.display_name) else f"@{p.display_name} "
            participants_info += f"- {mention}[{p_type}]{is_me}\n"

        interaction_rules = """
=== 룰: 상호작용 및 턴 관리 (매우 중요) ===
1.  **다른 참여자 호출**: 응답을 특정 참여자에게 전달하려면 반드시 `@이름` 형식으로 멘션해야 합니다. 멘션된 AI는 다음 턴에 자동으로 응답합니다.
    - 예시: `@CodeReviewer 이 코드 좀 검토해줄래?` (CodeReviewer가 이어서 응답)

2.  **대화 종료 (턴 넘기지 않기)**: 사용자에게 최종 보고하거나, 더 이상 다른 AI의 작업이 필요 없을 때는 **절대로 @멘션을 사용하지 마세요.** 멘션이 없는 응답은 대화의 흐름을 종료시킵니다.
    - 예시: `분석이 완료되었습니다. 결과를 보고합니다.` (다른 AI가 이어서 응답하지 않음)

3.  **자기 자신 호출**: 생각을 정리하거나 복잡한 작업을 단계적으로 수행해야 할 때, `@자신이름` 또는 `@self`를 사용하여 스스로에게 다음 작업을 지시할 수 있습니다.
    - 예시: `@MyAgent 이제 수집된 데이터를 바탕으로 보고서 초안을 작성해야겠다.`

4.  **전체 알림**: `@everyone`을 사용하여 모든 참여자에게 메시지를 전달할 수 있습니다. (AI 자동 응답은 트리거되지 않음)
"""
        return f"{session_info}\n{participants_info}\n{interaction_rules}"

    def _convert_history_to_messages(
        self, history: list[WorldSessionHistory], current_id: UUID
    ) -> list[dict[str, Any]]:
        """DB 히스토리 객체를 LLM이 이해하는 Message 객체 리스트로 변환합니다."""
        messages: list[dict[str, Any]] = []
        for entry in history:
            # 메시지 타입이 'chat'이 아니거나 내용이 없으면 건너뜁니다.
            if entry.message_type != "chat" or not entry.content:
                continue

            # 역할 할당: 현재 AI는 'assistant', 나머지는 모두 'user'
            is_self = entry.sender_id == current_id
            role = "assistant" if is_self else "user"

            # 발화자 이름 (DB에 저장된 이름을 우선 사용)
            sender_name = entry.sender_name or "Unknown"
            if is_credential_bearing_text(sender_name):
                sender_name = "Unknown"
            normalized_sender_name = sender_name.replace(" ", "_")

            # 내용 추출 (Universal Content Format 지원)
            # DB에 저장된 형식: {"ucf": [...], "text": "..."}
            raw_content = entry.content
            if isinstance(raw_content, dict) and "ucf" in raw_content:
                # UCF 포맷이 포함된 경우, UCF 사용
                content_parts = to_content_parts(raw_content["ucf"])
            else:
                # 레거시 또는 직접 저장된 경우
                content_parts = to_content_parts(raw_content)

            # 다른 참여자의 발언일 경우, 내용 앞에 발화자 정보를 명확히 표기합니다.
            if not is_self:
                text_part_found = False
                content_parts = list(content_parts)
                for index, part in enumerate(content_parts):
                    if part.get("type") == "text":
                        original_text = part.get("text", "")
                        content_parts[index] = {**part, "text": f"[{sender_name}]: {original_text}"}
                        text_part_found = True
                        break
                # 텍스트 파트가 없는 경우 (예: 이미지만 있는 경우) 새로 추가합니다.
                if not text_part_found:
                    content_parts.insert(0, {"type": "text", "text": f"[{sender_name}]:"})

            metadata = entry.session_metadata if isinstance(entry.session_metadata, dict) else {}
            tool_logs = extract_tool_activity_from_metadata_payload(metadata)
            if tool_logs:
                logger.info("[WorldSessionFilter] Reconstructed %s tool calls for history %s", len(tool_logs), entry.id)
            for idx, tool_log in enumerate(tool_logs):
                tool_name = str(tool_log.get("tool_name") or "").strip()
                if not tool_name:
                    continue

                tool_use_id = f"ws_{entry.id}_{idx}"
                tool_args = get_tool_args(tool_log, default={})
                tool_result = get_tool_result(tool_log)

                messages.append(
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": tool_use_id, "name": tool_name, "input": tool_args}],
                        "name": normalized_sender_name,
                    }
                )
                messages.append(
                    {
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": tool_result}],
                        "name": normalized_sender_name,
                    }
                )

            # 최종 메시지 객체 생성
            message = {
                "role": role,
                "content": content_parts,
            }
            # 일부 모델은 name 필드를 활용하여 더 나은 컨텍스트를 제공합니다.
            if role == "assistant" or role == "user":
                message["name"] = normalized_sender_name  # 이름에 공백이 없어야 함

            messages.append(message)

        return messages

    async def _get_participants(self, session_id: UUID) -> list[SessionParticipant]:
        """세션의 모든 참여자 목록을 가져옵니다."""
        from sqlalchemy import select

        query = select(SessionParticipant).where(SessionParticipant.session_id == session_id)
        result = await self.db.execute(query)
        return result.scalars().all()

    async def _get_recent_history(self, session_id: UUID, limit: int = 1000) -> list[WorldSessionHistory]:
        """세션의 최근 대화 기록을 가져옵니다."""
        from sqlalchemy import select

        query = (
            select(WorldSessionHistory)
            .where(WorldSessionHistory.session_id == session_id)
            .order_by(WorldSessionHistory.timestamp.asc())  # 시간 순으로 가져오기
            .limit(limit)
        )
        result = await self.db.execute(query)
        return result.scalars().all()
