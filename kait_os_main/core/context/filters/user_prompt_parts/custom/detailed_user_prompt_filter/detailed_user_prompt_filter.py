# 파일명: core/context/filters/detailed_user_prompt_filter

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.context.filters.user_prompt_parts.base.user_prompt_filter.user_prompt_filter import (
    UserPromptFilter,
)
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.db_models.user import User
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


class DetailedUserPromptFilter(UserPromptFilter):
    """UserPromptFilter 결과를 상세 헤더와 함께 장식하는 thin decorator.

    파싱/첨부 처리/URL 확장은 base UserPromptFilter(=SSOT 경로)에 위임한다.
    """
    filter_type = "detailed_user_prompt"

    async def _get_user_info(self, user_id: UUID | None) -> dict[str, Any]:
        """데이터베이스에서 사용자 정보를 직접 조회합니다."""
        if not user_id or not isinstance(self.db, AsyncSession):
            return {"name": "User", "user_id": str(user_id) if user_id else None}

        try:
            if isinstance(user_id, str):
                user_id = UUID(user_id)
            user_query = select(User).where(User.user_id == user_id)
            result = await self.db.execute(user_query)
            user = result.scalar_one_or_none()

            if user:
                preferred_name = (
                    user.username
                    or user.full_name
                    or (user.email.split("@")[0] if user.email else None)
                    or "User"
                )
                # The header is model-visible profile text; a credential-bearing
                # name falls back to the neutral label instead of being projected.
                if is_credential_bearing_text(preferred_name):
                    preferred_name = "User"
                return {"name": preferred_name, "user_id": str(user.user_id)}
        except Exception as e:
            logger.warning(f"Failed to get user info: {e}")

        return {"name": "User", "user_id": str(user_id) if user_id else None}

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """base UserPromptFilter 결과 앞에 상세 헤더를 추가한다."""
        base_parts = await super().apply(processor, pipeline_state)
        if not base_parts:
            return []

        base_part = base_parts[0]
        base_content_parts = to_content_parts(base_part.content)

        parsed_input = pipeline_state.get("_parsed_input")
        parsed_attachments = getattr(parsed_input, "attachments", None) if parsed_input is not None else None
        current_attachments = pipeline_state.get("attachments", [])
        attachment_count = len(current_attachments) if isinstance(current_attachments, list) else 0
        if attachment_count == 0 and isinstance(parsed_attachments, list):
            attachment_count = len(parsed_attachments)

        user_id = pipeline_state.get("user_id")
        user_info = await self._get_user_info(user_id)
        user_name = user_info.get("name", "User")

        input_type = str(pipeline_state.get("input_type") or "text")
        input_type_map = {
            "text": "⌨️ Text",
            "voice": "🎤 Voice",
            "image": "🖼️ Image",
            "video": "🎬 Video",
            "document": "📄 Document",
            "api_call": "📞 API",
            "multimodal": "🎨 Multimodal",
        }
        type_label = input_type_map.get(input_type, input_type.capitalize())
        attachment_summary = f"{attachment_count} file(s)" if attachment_count > 0 else "None"

        header_text = f"""
🗂️ **User Prompt Received**
---
- **From:** {user_name}
- **Timestamp:** {utc_now_iso()}
- **Input Type:** {type_label}
- **Target:** {getattr(processor, 'name', 'unknown')}
- **Attachments:** {attachment_summary}
---
**Content:**
"""

        metadata = dict(base_part.metadata or {})
        metadata["decorator"] = "detailed_v2"
        metadata["source_filter"] = "detailed_user_prompt_filter"

        final_content = [{"type": "text", "text": header_text}] + base_content_parts
        return [ContextPart(type="user_prompt", content=final_content, metadata=metadata)]
