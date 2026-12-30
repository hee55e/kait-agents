# 파일명: core/context/filters/system_prompt_parts/custom/discord_system_prompt_filter/discord_system_prompt_filter.py
"""
DiscordSystemPromptFilter - Discord 채널 컨텍스트를 시스템 프롬프트에 자동 주입

Discord 채널에서 온 요청의 경우:
- 채널 정보 (채널 이름, 서버명, 멤버 상태)
- Discord 도구 사용 가이드라인
- 응답 형식 가이드 (헤더 작성 금지)

⚠️ 캐싱 주의사항:
- 멤버 상태는 동적으로 변화하므로 cache_safe=False로 설정

Note: discord_channel_filter에서 시스템 프롬프트 생성 로직을 이관받음
"""

import logging
from typing import Any

from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class DiscordSystemPromptFilter(BaseContextFilter):
    """Discord 시스템 프롬프트 필터 (discord_channel_filter에서 이관됨)"""
    filter_type = "discord_system_prompt"
    requires_database = False

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
        user_id=None,  # builder.py의 generic system_prompt_parts 호출 시그니처에 맞춤
    ) -> list[ContextPart]:
        """Discord 채널 컨텍스트를 시스템 프롬프트에 주입"""

        # Discord channel context 확인
        discord_channel_id = pipeline_state.get("discord_channel_id")
        if not discord_channel_id:
            return []

        # Discord 환경 정보
        server_name = pipeline_state.get("discord_server_name")
        channel_name = pipeline_state.get("discord_channel_name")
        discord_bot_name = pipeline_state.get("discord_bot_name", "AI")
        discord_bot_id = pipeline_state.get("discord_bot_id")
        discord_username = pipeline_state.get("discord_username", "Unknown")
        discord_user_id = pipeline_state.get("discord_user_id")  # 현재 사용자 ID
        members_by_status = pipeline_state.get("discord_members_by_status", {})
        bot_role_ids = pipeline_state.get("discord_bot_role_ids", [])  # 봇이 가진 역할들
        assignable_roles = pipeline_state.get("discord_assignable_roles", [])  # 부여 가능한 역할들

        # Guild ID 추출 (discord_messages의 첫 메시지에서)
        guild_id = None
        discord_messages = pipeline_state.get("discord_messages", [])
        if discord_messages and len(discord_messages) > 0:
            guild_id = discord_messages[0].get("guild_id")

        if not server_name or not channel_name:
            logger.debug("Missing Discord server/channel name, skipping system prompt")
            return []

        # 시스템 프롬프트 생성 (discord_channel_filter의 _build_discord_context_prompt 로직 사용)
        discord_context_prompt = self._build_discord_context_prompt(
            server_name,
            channel_name,
            discord_bot_name,
            discord_bot_id,
            discord_username,
            discord_user_id,
            members_by_status,
            discord_channel_id=discord_channel_id,
            guild_id=guild_id,
            bot_role_ids=bot_role_ids,
            assignable_roles=assignable_roles,
        )

        logger.info(f"[DiscordSystemPromptFilter] Injected Discord context for channel: {channel_name}")

        return [
            ContextPart(
                type="system_prompt",
                content=[{"type": "text", "text": discord_context_prompt}],
                metadata={
                    "source": "DiscordSystemPromptFilter",
                    "channel_id": str(discord_channel_id),
                    "channel_name": channel_name,
                    "guild_name": server_name,
                    "cache_safe": False,  # ⚠️ 멤버 상태 동적 변화 (캐싱 위험)
                },
            )
        ]

    def _build_discord_context_prompt(
        self,
        server_name: str,
        channel_name: str,
        bot_name: str,
        bot_id: str,
        current_user: str,
        current_user_id: str,
        members_by_status: dict[str, list[str]],
        discord_channel_id: str = None,
        guild_id: str = None,
        bot_role_ids: list[dict[str, str]] = None,
        assignable_roles: list[dict[str, Any]] = None,
    ) -> str:
        """Discord UI 스타일 환경 시스템 프롬프트 생성 (discord_channel_filter에서 이관)"""
        prompt_parts = []

        prompt_parts.append("# Discord 환경")
        prompt_parts.append(f"현재 환경은 Discord **{server_name}** 서버의 **#{channel_name}** 채널입니다.")
        prompt_parts.append("")
        prompt_parts.append("**👤 현재 대화 상대:**")
        prompt_parts.append(f"  - 이름: **{current_user}**")
        if current_user_id:
            prompt_parts.append(f"  - User ID: `{current_user_id}`")
        prompt_parts.append("")

        prompt_parts.append("**🆔 Discord ID 정보 (도구 호출 시 사용):**")
        if discord_channel_id:
            prompt_parts.append(f"  - 채널 ID (channel_id): `{discord_channel_id}`")
        if guild_id:
            prompt_parts.append(f"  - 서버 ID (guild_id): `{guild_id}`")
        if bot_id:
            prompt_parts.append(f"  - 봇 ID (user_id): `{bot_id}`")
        prompt_parts.append("")

        # 봇 역할 정보 (Shield ID)
        if bot_role_ids:
            prompt_parts.append("**🛡️ 봇 역할 (Shield ID):**")
            for role in bot_role_ids:
                prompt_parts.append(f"  - {role['name']}: `{role['id']}`")
            prompt_parts.append("")

        # 부여 가능한 역할 목록
        if assignable_roles:
            # position 기준 내림차순 정렬 (높은 권한순)
            sorted_roles = sorted(assignable_roles, key=lambda r: r.get("position", 0), reverse=True)
            prompt_parts.append("**🎭 부여 가능한 역할 (Assignable Roles):**")
            prompt_parts.append("  _(봇 역할보다 낮은 순위의 역할만 부여 가능)_")
            for role in sorted_roles:
                prompt_parts.append(f"  - {role['name']}: `{role['id']}`")
            prompt_parts.append("")

        # 상태별 멤버 목록
        online = members_by_status.get("online", [])
        idle = members_by_status.get("idle", [])
        dnd = members_by_status.get("dnd", [])
        offline = members_by_status.get("offline", [])

        if online:
            prompt_parts.append("**🟢 온라인:**")
            for member in online:
                prompt_parts.append(f"  - {member}")
            prompt_parts.append("")

        if idle:
            prompt_parts.append("**🟡 자리비움:**")
            for member in idle:
                prompt_parts.append(f"  - {member}")
            prompt_parts.append("")

        if dnd:
            prompt_parts.append("**🔴 방해금지:**")
            for member in dnd:
                prompt_parts.append(f"  - {member}")
            prompt_parts.append("")

        if offline:
            prompt_parts.append("**⚫ 오프라인 표시:**")
            for member in offline:
                prompt_parts.append(f"  - {member}")
            prompt_parts.append("")

        # Discord 상식
        prompt_parts.append("**Discord 상식:**")
        prompt_parts.append("- 오프라인 표시는 사용자가 설정할 수 있으며, 실제로는 온라인 상태일 수 있습니다")
        prompt_parts.append("- 오프라인 표시 상태에서도 메시지를 보내고 받을 수 있습니다")
        prompt_parts.append(f"- 현재 대화 중인 사용자의 닉네임은 **{current_user}**입니다")
        prompt_parts.append("")

        # 메시지 형식 안내 (강력한 경고)
        prompt_parts.append("**🚨 중요: 응답 형식 규칙 (반드시 준수)**")
        prompt_parts.append("")
        prompt_parts.append(
            "대화 기록에서 보이는 `### 닉네임 — 시간` 형식은 Discord UI가 자동으로 추가하는 **시각적 요소**입니다."
        )
        prompt_parts.append("")
        prompt_parts.append("**당신의 역할:**")
        prompt_parts.append("- 메시지 **내용만** 작성합니다")
        prompt_parts.append(f"- 당신의 닉네임은 `{bot_name} (Bot)`으로 시스템이 자동 표시합니다")
        prompt_parts.append("")
        prompt_parts.append("**절대 금지:**")
        prompt_parts.append(f"- ❌ `### {bot_name} (Bot) — 오전 5:17` 같은 헤더를 직접 작성")
        prompt_parts.append(f"- ❌ `{bot_name} (Bot):` 같은 발화자 표시를 직접 작성")
        prompt_parts.append("- ❌ 시간 정보를 직접 작성")
        prompt_parts.append("")
        prompt_parts.append("**올바른 예시:**")
        prompt_parts.append("- ✅ 사용자: '안녕'")
        prompt_parts.append("- ✅ 당신의 응답: '안녕하세요! 무엇을 도와드릴까요?'")
        prompt_parts.append(f"- ✅ (시스템이 자동으로 `### {bot_name} (Bot) — 시간`을 앞에 추가합니다)")
        prompt_parts.append("")

        # Discord 도구 사용 가이드라인 추가
        prompt_parts.append("**Discord 도구 사용 가이드라인:**")
        prompt_parts.append("")
        prompt_parts.append("1. **일반 대화 응답**: Discord 도구를 사용하지 마세요. 직접 텍스트로 응답하세요.")
        prompt_parts.append("   - ❌ 잘못된 예: '안녕하세요!' → `discord_send_message` 도구 사용")
        prompt_parts.append("   - ✅ 올바른 예: '안녕하세요!' → 직접 텍스트 응답")
        prompt_parts.append("")
        prompt_parts.append("2. **Discord 도구 사용**: 사용자가 **명시적으로 Discord 작업을 요청**할 때만 사용하세요.")
        prompt_parts.append("   - ✅ '다른 채널에 공지 보내줘'")
        prompt_parts.append("   - ✅ '메시지에 리액션 달아줘'")
        prompt_parts.append("   - ✅ '스레드 만들어줘'")
        prompt_parts.append("")
        prompt_parts.append("**요약: 그냥 평범하게 대화 내용만 작성하세요. 나머지는 시스템이 처리합니다.**")

        return "\n".join(prompt_parts)
