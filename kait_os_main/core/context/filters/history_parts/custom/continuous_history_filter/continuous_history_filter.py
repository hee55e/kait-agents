# 파일명: core/context/filters/history_parts/custom/continuous_history_filter/continuous_history_filter.py
"""
ContinuousHistoryFilter - 세션 경계를 넘어선 연속 대화 히스토리 필터

동작 방식:
- 특정 AI 인스턴스와의 모든 대화를 시간순으로 가져옵니다
- 세션 ID와 무관하게 연속된 맥락을 유지합니다
- 토큰 제한 내에서 최대한의 히스토리를 포함합니다

사용 사례:
- 리깅된 버츄얼 모델과의 자연스러운 대화
- 장기 기억이 필요한 AI 캐릭터
- 세션이 자주 초기화되는 환경
"""

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select

from kait_os_main.core.common.content import extract_text, to_content_parts
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.core.runtime.service_ports import normalize_canonical_turn_transcript
from kait_os_main.core.context.filters.history_parts.base.history_policy import (
    extract_entry_metadata,
    remove_trailing_user_message,
    resolve_history_limit,
    should_allow_empty_assistant_entry,
)
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.user import User
from kait_os_main.schemas.cognitive_architecture import PerceptionConfig
from kait_os_main.schemas.context import ContextPart

from kait_os_main.utils.json_utils import clone_json_value

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class ContinuousHistoryFilter(BaseContextFilter):
    """
    세션 경계를 넘어선 연속 대화 히스토리 필터

    특정 AI 인스턴스와 사용자 간의 모든 대화를 시간순으로 제공합니다.
    """
    filter_type = "continuous_history"

    def __init__(self, db_connection):
        """
        Args:
            db_connection: 데이터베이스 연결
        """
        super().__init__(db_connection)
        self._user_name_cache = {}
        self._ai_name_cache = {}

    async def apply(
        self,
        session_id: UUID,
        perception_config: PerceptionConfig,
        user_id: UUID = None,
        ai_instance_id: UUID = None,
        attachments_current: list[dict[str, Any]] | None = None,
        pipeline_state: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        """연속된 대화 히스토리 반환 (모든 세션)"""

        if not ai_instance_id:
            logger.debug("[ContinuousHistoryFilter] No ai_instance_id provided; skipping")
            return []

        if not user_id:
            logger.debug("[ContinuousHistoryFilter] No user_id provided; skipping")
            return []

        limit = self._resolve_history_limit(perception_config)
        token_limit = self._resolve_token_limit(perception_config)

        try:
            history = await self._get_continuous_history(
                ai_instance_id=ai_instance_id,
                user_id=user_id,
                limit=limit,
                token_limit=token_limit,
            )
        except Exception as exc:
            logger.warning(f"[ContinuousHistoryFilter] Failed to load history: {exc}", exc_info=True)
            return []

        if not history:
            logger.debug("[ContinuousHistoryFilter] No continuous history found")
            return []

        # 마지막 사용자 입력을 제외하여 UserPromptFilter와의 중복 방지
        history, removed_last_user = remove_trailing_user_message(history)
        if removed_last_user:
            logger.debug("[ContinuousHistoryFilter] Removed the last user message to prevent duplication.")

        # 실제 사용자/AI 이름 조회
        user_name = await self._get_user_name(user_id)
        ai_name = await self._get_ai_name(ai_instance_id)

        # 메시지 변환
        message_payload = self._convert_history_to_messages(history, user_name, ai_name)

        # 타임스탬프 사용 안내 메시지 추가 (첫 번째로)
        if message_payload:
            timestamp_note = {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "# Context Metadata Guidelines\n\n"
                            "Messages below contain timestamps and speaker names in format: [Icon] YYYY-MM-DD HH:MM:SS [Name]\n\n"
                            "**IMPORTANT INSTRUCTIONS:**\n"
                            "1. Use timestamps to understand WHEN events occurred (temporal context)\n"
                            "2. Use speaker names to understand WHO said what\n"
                            "3. NEVER repeat or reference the timestamp format (YYYY-MM-DD HH:MM:SS) in your responses\n"
                            "4. NEVER repeat the icon emoji (💬/🗨️) in your responses\n"
                            "5. When referring to past events, use natural language: 'yesterday', 'last week', 'a few months ago', etc.\n\n"
                            "These metadata headers are for YOUR internal understanding only. Respond naturally as if in a normal conversation."
                        ),
                    }
                ],
            }
            message_payload.insert(0, timestamp_note)
        if not message_payload:
            logger.debug("[ContinuousHistoryFilter] No convertible messages produced from history")
            return []

        metadata = {
            "message_count": len(message_payload),
            "limit": limit,
            "token_limit": token_limit,
            "ai_instance_id": str(ai_instance_id),
            "continuous_mode": True,
            "context_note": "Timestamps are for temporal context awareness only. Do not reference or repeat them in your responses unless specifically asked.",
        }

        logger.info(
            "[ContinuousHistoryFilter] Returning %s continuous history messages (limit=%s, token_limit=%s)",
            len(message_payload),
            limit,
            token_limit,
        )

        return [
            ContextPart(
                type="chat_history_messages",
                content=message_payload,
                metadata=metadata,
            )
        ]

    async def _get_continuous_history(
        self, ai_instance_id: UUID, user_id: UUID, limit: int, token_limit: int
    ) -> list[dict[str, Any]]:
        """AI 인스턴스와의 모든 대화를 시간순으로 조회"""

        # 모든 세션에서 해당 AI와 사용자 간의 대화를 가져옴
        stmt = (
            select(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.session_id)
            .where(and_(ChatSession.ai_instance_id == ai_instance_id, ChatSession.user_id == user_id))
            .order_by(ChatMessage.timestamp.desc())  # 최신부터
        )

        result = await self.db.execute(stmt)
        messages = result.scalars().all()

        if not messages:
            return []

        # 토큰 제한 적용
        limited_messages = []
        total_tokens = 0

        for msg in messages:
            # 대략적인 토큰 추정 (4글자 = 1토큰)
            # 정확한 계산이 필요하면 tiktoken 사용
            content_str = extract_text(msg.content) if msg.content else ""
            estimated_tokens = len(content_str) / 4

            if limit and len(limited_messages) >= limit:
                break

            if token_limit and (total_tokens + estimated_tokens > token_limit):
                break

            limited_messages.append(msg)
            total_tokens += estimated_tokens

        # 시간순으로 다시 정렬 (오래된 것부터)
        limited_messages.reverse()

        # 딕셔너리로 변환
        history = []
        for msg in limited_messages:
            history.append(
                {
                    "message_id": str(msg.message_id),
                    "session_id": str(msg.session_id),
                    "sender_type": msg.sender_type,
                    "content": msg.content,
                    "tool_call_id": msg.tool_call_id,
                    "timestamp": msg.timestamp.isoformat() if msg.timestamp else None,
                    "message_order": msg.message_order,
                    "metadata": msg.message_metadata or {},  # metadata 포함
                }
            )

        logger.info(
            f"[ContinuousHistoryFilter] Loaded {len(history)} messages "
            f"(estimated {int(total_tokens)} tokens) from {len(set(m['session_id'] for m in history))} sessions"
        )

        return history

    async def _get_user_name(self, user_id: UUID | None) -> str:
        """데이터베이스에서 사용자 이름 조회 (캐싱)"""
        if not user_id:
            return "User"

        # 캐시 확인
        if user_id in self._user_name_cache:
            return self._user_name_cache[user_id]

        try:
            if isinstance(user_id, str):
                user_id = UUID(user_id)

            stmt = select(User).where(User.user_id == user_id)
            result = await self.db.execute(stmt)
            user = result.scalar_one_or_none()

            if user:
                # username > full_name > email 앞부분 > "User" 순으로 우선순위
                preferred_name = (
                    user.username or user.full_name or (user.email.split("@")[0] if user.email else None) or "User"
                )
                # The sender name is model-visible history text; a credential-bearing
                # profile field falls back to the neutral label instead of being projected.
                if is_credential_bearing_text(preferred_name):
                    preferred_name = "User"
                self._user_name_cache[user_id] = preferred_name
                return preferred_name
        except Exception as e:
            logger.warning(f"[ContinuousHistoryFilter] Failed to get user name: {e}")

        return "User"

    async def _get_ai_name(self, ai_instance_id: UUID | None) -> str:
        """데이터베이스에서 AI 인스턴스 이름 조회 (캐싱)"""
        if not ai_instance_id:
            return "AI"

        # 캐시 확인
        if ai_instance_id in self._ai_name_cache:
            return self._ai_name_cache[ai_instance_id]

        try:
            if isinstance(ai_instance_id, str):
                ai_instance_id = UUID(ai_instance_id)

            stmt = select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id)
            result = await self.db.execute(stmt)
            ai_instance = result.scalar_one_or_none()

            if ai_instance and ai_instance.name:
                self._ai_name_cache[ai_instance_id] = ai_instance.name
                return ai_instance.name
        except Exception as e:
            logger.warning(f"[ContinuousHistoryFilter] Failed to get AI name: {e}")

        return "AI"

    def _convert_history_to_messages(
        self, history: list[dict[str, Any]], user_name: str = "User", ai_name: str = "AI"
    ) -> list[dict[str, Any]]:
        """대화 기록을 LLM 메시지 형식으로 변환 (타임스탬프 포함)"""
        messages: list[dict[str, Any]] = []
        consumed_transcript_turns: set[tuple[str, ...]] = set()

        for entry in history:
            sender_type = (entry.get("sender_type") or "assistant").lower()
            role = self._map_sender_to_role(sender_type)
            metadata = extract_entry_metadata(entry)
            raw_content = entry.get("content")
            content_parts = to_content_parts(raw_content)

            # DB에서 조회한 실제 이름 사용
            sender_name = entry.get("sender_name")
            if not sender_name and role == "user":
                sender_name = user_name
            elif not sender_name and role == "assistant":
                sender_name = ai_name

            # 아이콘 선택
            icon = "💬" if role == "user" else "🗨️"

            # 타임스탬프 파싱 (년-월-일 시:분:초 형식)
            timestamp_obj = entry.get("timestamp")
            time_str = "[No Timestamp]"
            if isinstance(timestamp_obj, datetime):
                time_str = timestamp_obj.strftime("%Y-%m-%d %H:%M:%S")
            elif isinstance(timestamp_obj, str):
                try:
                    parsed_time = datetime.fromisoformat(timestamp_obj.replace("Z", "+00:00"))
                    time_str = parsed_time.strftime("%Y-%m-%d %H:%M:%S")
                except ValueError:
                    logger.debug(f"[ContinuousHistoryFilter] Could not parse timestamp: {timestamp_obj}")

            # tool rows must remain canonical tool turns; do not decorate them as assistant text.
            if role == "tool":
                tool_call_id = self._normalize_tool_call_id(entry.get("tool_call_id"))
                if not content_parts and not tool_call_id:
                    logger.debug(
                        "[ContinuousHistoryFilter] Skipping tool message %s due to empty content and missing tool_call_id",
                        entry.get("message_id"),
                    )
                    continue

                message: dict[str, Any] = {
                    "role": "tool",
                    "content": content_parts,
                }
                if tool_call_id:
                    message["tool_call_id"] = tool_call_id
                tool_name = str(entry.get("tool_name") or entry.get("name") or "").strip()
                if tool_name:
                    message["name"] = tool_name
                for key in ("message_id", "timestamp", "message_order", "session_id"):
                    value = entry.get(key)
                    if value is not None:
                        message[key] = value
                occurrence_metadata = self._project_recursion_occurrence_metadata(metadata)
                if occurrence_metadata:
                    message["metadata"] = occurrence_metadata
                messages.append(message)
                continue

            canonical_turn_transcript = normalize_canonical_turn_transcript(metadata.get("canonical_turn_transcript"))
            transcript_turn_selector = self._build_transcript_turn_selector(metadata, entry)
            if canonical_turn_transcript:
                if transcript_turn_selector and transcript_turn_selector in consumed_transcript_turns:
                    continue
                messages.extend(
                    self._build_messages_from_canonical_turn_transcript(
                        canonical_turn_transcript=canonical_turn_transcript,
                        sender_name=sender_name,
                    )
                )
                if transcript_turn_selector:
                    consumed_transcript_turns.add(transcript_turn_selector)
                continue

            # canonical_turn_transcript가 없는 assistant tool history는 재구성하지 않는다.
            # completed history authority는 canonical_turn_transcript 단일 owner로 유지한다.

            # 컨텐츠 변환
            allow_empty = role == "assistant" and should_allow_empty_assistant_entry(
                entry=entry,
                metadata=metadata,
            )

            if not content_parts and not allow_empty:
                logger.debug(
                    "[ContinuousHistoryFilter] Skipping message %s due to empty content",
                    entry.get("message_id"),
                )
                continue

            # 텍스트 추출 및 미디어 확인
            text_from_parts = [p.get("text", "") for p in content_parts if p.get("type") == "text"]
            has_media = any(p.get("type") != "text" for p in content_parts)

            full_text = "\n".join(text_from_parts)
            if has_media:
                full_text += "\n[🖼️ Media Attached]"

            # 헤더 추가 (타임스탬프 + 발화자) - LLM이 볼 수 있도록 컨텐츠에 포함
            header = f"{icon} {time_str} [{sender_name}]"
            decorated_text_part = {"type": "text", "text": f"{header}\n{full_text}"}

            # 텍스트가 아닌 파트 보존
            non_text_parts = [p for p in content_parts if p.get("type") != "text"]
            final_content = [decorated_text_part] + non_text_parts
            message: dict[str, Any] = {"role": role, "content": final_content, "name": sender_name}

            # 메타데이터 추가 (시스템/UI용)
            for key in ("message_id", "timestamp", "message_order", "session_id"):
                value = entry.get(key)
                if value is not None:
                    message[key] = value
            occurrence_metadata = self._project_recursion_occurrence_metadata(metadata)
            if occurrence_metadata:
                message["metadata"] = occurrence_metadata

            messages.append(message)

        return messages

    @staticmethod
    def _build_transcript_turn_selector(metadata: dict[str, Any], entry: dict[str, Any]) -> tuple[str, ...] | None:
        selector: list[str] = []
        if isinstance(metadata, dict):
            turn_id = str(metadata.get("turn_id") or "").strip()
            execution_id = str(metadata.get("execution_id") or "").strip()
            if execution_id:
                selector.append(f"execution:{execution_id}")
            if turn_id:
                selector.append(f"turn:{turn_id}")
        session_id = str(entry.get("session_id") or "").strip()
        if session_id:
            selector.append(f"session:{session_id}")
        return tuple(selector) if selector else None

    @staticmethod
    def _build_messages_from_canonical_turn_transcript(
        canonical_turn_transcript: list[dict[str, Any]],
        sender_name: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in canonical_turn_transcript:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role not in {"assistant", "tool"}:
                continue
            message: dict[str, Any] = {
                "role": role,
                "content": clone_json_value(to_content_parts(item.get("content"))),
            }
            for key in ("message_id", "message_order"):
                value = item.get(key)
                if value is not None:
                    message[key] = value
            if role == "assistant":
                message["name"] = sender_name
            tool_call_id = str(item.get("tool_call_id") or "").strip()
            if role == "tool" and tool_call_id:
                message["tool_call_id"] = tool_call_id
            tool_name = str(item.get("name") or "").strip()
            if role == "tool" and tool_name:
                message["name"] = tool_name
            occurrence_metadata = ContinuousHistoryFilter._project_recursion_occurrence_metadata(
                item.get("metadata")
            )
            if occurrence_metadata:
                message["metadata"] = occurrence_metadata
            messages.append(message)
        return messages

    @staticmethod
    def _project_recursion_occurrence_metadata(metadata: Any) -> dict[str, Any] | None:
        if not isinstance(metadata, dict):
            return None
        projected = {
            key: clone_json_value(metadata.get(key))
            for key in (
                "recursion_occurrence_group",
                "recursion_occurrence_index",
                "recursion_occurrence_expected_rows",
            )
            if metadata.get(key) is not None
        }
        return projected or None

    @staticmethod
    def _map_sender_to_role(sender_type: str) -> str:
        if sender_type == "user":
            return "user"
        if sender_type in {"tool", "function"}:
            return "tool"
        return "assistant"

    @staticmethod
    def _normalize_tool_call_id(value: Any) -> str:
        if value in (None, ""):
            return ""
        normalized = str(value).strip()
        return normalized or ""

    def _resolve_history_limit(self, perception_config: PerceptionConfig) -> int:
        """
        히스토리 메시지 수 제한 추출 (커스텀 설정 지원)

        기본값: 0 (무제한, token_limit으로 제한)
        최대값: 1000
        """
        return resolve_history_limit(
            perception_config,
            default_limit=0,
            max_limit=1000,
            filter_key="continuous_history_filter",
            respect_pipeline_enabled=True,
        )

    def _resolve_token_limit(self, perception_config: PerceptionConfig) -> int:
        """토큰 제한 추출 (커스텀 설정 지원)"""
        default_token_limit = 100000  # 기본 100K 토큰
        cfg = perception_config

        # continuous_history_filter 전용 설정 확인
        if isinstance(cfg, dict):
            filter_cfg = cfg.get("continuous_history_filter", {})
            token_limit = filter_cfg.get("token_limit") or cfg.get("continuous_token_limit") or cfg.get("token_limit")
        else:
            filter_cfg = getattr(cfg, "continuous_history_filter", {})
            if isinstance(filter_cfg, dict):
                token_limit = (
                    filter_cfg.get("token_limit")
                    or getattr(cfg, "continuous_token_limit", None)
                    or getattr(cfg, "token_limit", None)
                )
            else:
                token_limit = getattr(cfg, "token_limit", None)

        if isinstance(token_limit, int) and token_limit > 0:
            return token_limit

        return default_token_limit
