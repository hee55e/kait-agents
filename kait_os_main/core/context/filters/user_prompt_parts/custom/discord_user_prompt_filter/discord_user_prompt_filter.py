# 파일명: core/context/filters/user_prompt_parts/custom/discord_user_prompt_filter/discord_user_prompt_filter.py
"""
DiscordUserPromptFilter - Discord 사용자의 현재 메시지를 발화자 정보와 함께 제공

Discord 채널에서 온 메시지의 경우:
- 발화자 이름 표시
- 타임스탬프 포함
- 이모지 없이 깔끔한 형식
"""

import base64
import logging
from datetime import datetime
from typing import Any

import httpx

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class DiscordUserPromptFilter(BaseContextFilter):
    """Discord 사용자 프롬프트 필터"""
    filter_type = "discord_user_prompt"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
    ) -> list[ContextPart]:
        """Discord 사용자 메시지를 구조화된 프롬프트로 변환"""

        # Discord channel context 확인
        discord_channel_id = pipeline_state.get("discord_channel_id")
        if not discord_channel_id:
            return []

        # 현재 입력 가져오기
        original_input = pipeline_state.get("original_user_input")
        if not original_input:
            return []

        # Discord 메시지 정보 가져오기
        discord_username = pipeline_state.get("discord_username", "Unknown")
        discord_timestamp = pipeline_state.get("discord_timestamp")
        discord_user_id = pipeline_state.get("discord_user_id")  # 사용자 ID 추출
        discord_message_id = pipeline_state.get("discord_message_id")  # 메시지 ID 추출

        # 타임스탬프 포맷팅 (Discord UI 스타일: 오전/오후 시:분)
        time_str = ""
        if discord_timestamp:
            try:
                if isinstance(discord_timestamp, str):
                    dt = datetime.fromisoformat(discord_timestamp.replace("Z", "+00:00"))
                else:
                    dt = discord_timestamp

                # 오전/오후 형식으로 변환
                hour = dt.hour
                am_pm = "오전" if hour < 12 else "오후"
                display_hour = hour if hour <= 12 else hour - 12
                if display_hour == 0:
                    display_hour = 12
                time_str = f"{am_pm} {display_hour}:{dt.minute:02d}"
            except (ValueError, AttributeError) as e:
                logger.warning(f"Could not parse Discord timestamp: {e}")
                time_str = "시간 정보 없음"
        else:
            now = datetime.now()
            hour = now.hour
            am_pm = "오전" if hour < 12 else "오후"
            display_hour = hour if hour <= 12 else hour - 12
            if display_hour == 0:
                display_hour = 12
            time_str = f"{am_pm} {display_hour}:{now.minute:02d}"

        # ✅ LLM 멀티모달 content 구조 활용 (Discord Channel Filter와 동일)
        # Part 1: 메타데이터 헤더 (시스템 컨텍스트, 명시적 레이블)
        # Part 2: 실제 메시지 내용

        # 명시적 레이블로 AI가 각 필드를 인식할 수 있게 함
        metadata_text = (
            f"### [Discord Message] user_name: {discord_username}, time: {time_str}, user_id: {discord_user_id}"
        )
        if discord_message_id:
            metadata_text += f", message_id: {discord_message_id}"

        # 원본 입력을 content parts로 변환
        content_parts = to_content_parts(original_input)

        if not content_parts:
            content_parts = []

        # Discord 첨부파일 처리 (현재 메시지)
        discord_attachments = pipeline_state.get("discord_attachments", [])
        for attachment in discord_attachments:
            att_url = attachment.get("url")
            att_content_type = attachment.get("content_type", "")
            att_filename = attachment.get("filename", "unknown")

            if att_content_type.startswith("image/"):
                try:
                    # Discord URL에서 이미지 다운로드 → base64 변환
                    image_data = await self._download_image(att_url)

                    # Base64 인코딩
                    b64_data = base64.b64encode(image_data).decode("utf-8")
                    data_url = f"data:{att_content_type};base64,{b64_data}"

                    # OpenAI/Anthropic/Google 호환 형식
                    content_parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "auto"}})
                    logger.info(f"✅ Downloaded and converted Discord attachment: {att_filename}")
                except Exception as e:
                    logger.error(f"❌ Failed to download Discord attachment {att_filename}: {e}")
                    # Fallback: 에러 메시지 추가
                    content_parts.append({"type": "text", "text": f"[첨부 이미지 로드 실패: {att_filename}]"})

        # ✅ 멀티모달 구조로 포맷팅 (Channel Filter와 동일 패턴)
        final_content = []

        # Part 1: 메타데이터 헤더
        final_content.append({"type": "text", "text": metadata_text})

        # Part 2: 실제 메시지 내용
        if content_parts:
            # 텍스트 파트가 있으면 그대로 추가
            final_content.extend(content_parts)
        else:
            # 미디어만 있는 경우 플레이스홀더
            final_content.append({"type": "text", "text": "[Media Only]"})

        logger.info(f"[DiscordUserPromptFilter] Formatted message from [{discord_username}]")

        return [
            ContextPart(
                type="user_prompt",
                content=final_content,
                metadata={
                    "source": "DiscordUserPromptFilter",
                    "discord_username": discord_username,
                    "channel_id": str(discord_channel_id),
                },
            )
        ]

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
