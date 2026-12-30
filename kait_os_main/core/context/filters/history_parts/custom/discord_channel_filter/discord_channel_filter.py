# 파일명: kait_os_main/core/context/filters/discord_channel_filter.py
"""
Discord Channel Context Filter - AI가 Discord 채널을 인지하는 필터

이 필터를 통해 AI는:
1. Discord 채널의 모든 사용자 메시지를 볼 수 있습니다
2. 각 발언자를 [username]: message 형식으로 구분합니다 (Discord 사용자 이름)
3. 멀티모달 콘텐츠(이미지 등)도 포함됩니다

주의:
- KAIT 사용자(service_owner@kait.local)는 서비스 제공자/세계관 제작자
- Discord 사용자(철수, 영희)는 실제 대화 참여자
- 이 필터는 Discord 사용자들의 대화를 AI에게 보여주는 역할
"""

import base64
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.context import ContextPart
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)


class DiscordChannelFilter(BaseContextFilter):
    """
    AI가 Discord 채널의 전체 대화 기록을 인지하고 다중 사용자 대화에 참여하기 위한 컨텍스트 필터.
    world_session_filter.py와 유사한 아키텍처를 따릅니다.
    """
    filter_type = "discord_channel"
    requires_database = False

    def __init__(self, db: AsyncSession):
        super().__init__(db)

    async def apply(
        self,
        session_id: UUID,
        perception_config: Any,
        user_id: str | None = None,
        ai_instance_id: UUID | None = None,
        attachments_current: list | None = None,
        pipeline_state: dict | None = None,
        **kwargs,
    ) -> list[ContextPart]:
        """
        Discord 채널 컨텍스트를 생성합니다.
        chat_history_filter와 동일한 패턴을 따릅니다.

        ⚠️ 캐싱 주의사항:
        - History Messages: 캐싱 안전 (불변 데이터)
        - System Prompt: 캐싱 위험 (멤버 상태 동적 변화)

        → 해결: System Prompt는 별도 처리 (cache_safe=False 플래그)

        Returns:
            List[ContextPart]: Discord 환경 시스템 프롬프트 + 채널 대화 기록
        """
        if not pipeline_state:
            logger.debug("No pipeline_state provided, skipping Discord channel filter.")
            return []

        discord_channel_id = pipeline_state.get("discord_channel_id")
        discord_messages = pipeline_state.get("discord_messages")

        if not discord_channel_id or not discord_messages:
            logger.debug("No discord_channel_id or discord_messages in pipeline_state, skipping filter.")
            return []

        # Discord 환경 정보
        discord_bot_id = pipeline_state.get("discord_bot_id")
        discord_bot_name = pipeline_state.get("discord_bot_name", "AI")

        # 구조화된 대화 기록 생성
        history_messages = await self._convert_discord_to_messages(
            discord_messages, discord_bot_id=discord_bot_id, discord_bot_name=discord_bot_name
        )

        if not history_messages:
            logger.debug("No convertible Discord messages produced")
            return []

        # ✅ [chat_history_filter 패턴] 마지막 메시지 제외 (UserPromptFilter와 중복 방지)
        # Discord 봇은 channel.history()로 현재 메시지를 포함한 히스토리를 가져오므로
        # 마지막 메시지는 UserPromptFilter에서 처리하도록 제거
        if history_messages:
            history_messages.pop()
            logger.info(
                f"Removed last Discord message to prevent duplication. Remaining: {len(history_messages)} messages"
            )

        if not history_messages:
            logger.debug("No history messages after removing current message")
            return []

        logger.info(f"Generated {len(history_messages)} history messages for Discord Channel {discord_channel_id}")

        # ✨ 대화 기록만 반환 (시스템 프롬프트는 discord_system_prompt_filter에서 처리)
        return [
            ContextPart(
                type="chat_history_messages",
                content=history_messages,
                metadata={
                    "channel_id": str(discord_channel_id),
                    "message_count": len(history_messages),
                    "cache_safe": True,  # ✅ 불변 데이터 (캐싱 안전)
                },
            )
        ]

    async def _convert_discord_to_messages(
        self, discord_messages: list[dict], discord_bot_id: str | None = None, discord_bot_name: str | None = None
    ) -> list[dict[str, Any]]:
        """Discord 메시지를 LLM이 이해하는 Message 객체 리스트로 변환합니다."""
        messages = []

        for msg in discord_messages:
            # Discord 메시지 구조:
            # {
            #   "author": {"username": "user123", "id": "123456"},
            #   "content": "Hello world",
            #   "attachments": [...],
            #   "embeds": [...],
            #   "timestamp": "2025-01-23T12:00:00"
            # }

            author = msg.get("author", {})
            author_id = author.get("id", "")
            username = author.get("username", "Unknown")
            content_text = msg.get("content", "")
            timestamp_str = msg.get("timestamp", "")
            message_id = msg.get("id", "")  # Message ID 추출

            # ✅ Role 구분: Discord bot = assistant, 다른 사용자 = user
            is_bot = discord_bot_id and author_id == discord_bot_id
            role = "assistant" if is_bot else "user"

            # 봇인 경우 (Bot) 표시 추가
            display_name = username
            if is_bot and discord_bot_name:
                display_name = f"{discord_bot_name} (Bot)"

            # 타임스탬프 포맷팅 (Discord UI 스타일: 오전/오후 시:분)
            time_str = ""
            if timestamp_str:
                try:
                    dt = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
                    # 오전/오후 형식으로 변환
                    hour = dt.hour
                    am_pm = "오전" if hour < 12 else "오후"
                    display_hour = hour if hour <= 12 else hour - 12
                    if display_hour == 0:
                        display_hour = 12
                    time_str = f"{am_pm} {display_hour}:{dt.minute:02d}"
                except ValueError:
                    logger.warning(f"Could not parse Discord timestamp: {timestamp_str}")
                    time_str = "시간 정보 없음"

            # ✅ LLM 멀티모달 content 구조 활용
            content_parts = []

            # 🔑 핵심: User 메시지에만 메타데이터 헤더 추가, Assistant는 순수 메시지만
            if role == "user":
                # Part 1: 메타데이터 헤더 (시스템 컨텍스트, User만)
                metadata_text = (
                    f"### [Discord Message] user_name: {display_name}, time: {time_str}, user_id: {author_id}"
                )
                if message_id:
                    metadata_text += f", message_id: {message_id}"

                content_parts.append({"type": "text", "text": metadata_text})

                # Part 2: 실제 메시지 내용
                if content_text:
                    content_parts.append({"type": "text", "text": content_text})
                else:
                    # 미디어만 있는 경우 (이미지 자체가 표시되므로 텍스트 불필요)
                    pass
            else:
                # Assistant 메시지: 메타데이터 없이 순수 메시지만
                if content_text:
                    content_parts.append({"type": "text", "text": content_text})
                else:
                    # 미디어만 있는 경우 (이미지 자체가 표시되므로 텍스트 불필요)
                    pass

            # 첨부파일 처리 (이미지 등)
            attachments = msg.get("attachments", [])
            for attachment in attachments:
                att_url = attachment.get("url")
                att_content_type = attachment.get("content_type") or ""  # None 방지
                att_filename = attachment.get("filename", "unknown")

                if att_content_type and att_content_type.startswith("image/"):
                    try:
                        # Discord URL에서 이미지 다운로드 → base64 변환
                        image_data = await self._download_image(att_url)

                        # Base64 인코딩
                        b64_data = base64.b64encode(image_data).decode("utf-8")
                        data_url = f"data:{att_content_type};base64,{b64_data}"

                        # OpenAI/Anthropic/Google 호환 형식
                        content_parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "auto"}})
                        logger.info(f"✅ Downloaded and converted Discord image: {att_filename}")
                    except Exception as e:
                        logger.error(f"❌ Failed to download Discord image {att_filename}: {e}")
                        # Fallback: 에러 메시지 추가
                        content_parts.append({"type": "text", "text": f"[이미지 로드 실패: {att_filename}]"})

            # 최종 메시지 객체 생성
            message = {"role": role, "content": content_parts}

            # name 필드 추가 (OpenAI 지원 + 참여자 구분)
            # 공백을 언더스코어로 치환 (OpenAI API 요구사항)
            message["name"] = display_name.replace(" ", "_").replace("(", "").replace(")", "")

            messages.append(message)

        return messages

    async def _download_image(self, url: str, timeout: int = 10) -> bytes:
        """
        Discord URL에서 이미지를 다운로드합니다.

        Args:
            url: Discord CDN URL
            timeout: 타임아웃 (초)

        Returns:
            bytes: 이미지 바이너리 데이터

        Raises:
            Exception: 다운로드 실패 시
        """
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.content
