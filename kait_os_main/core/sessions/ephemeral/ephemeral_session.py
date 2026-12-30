"""
EphemeralSession - 임시 세션 (DB 없이 인메모리)

테스트/디버깅/단발성 실행용 세션.
- DB 저장 없음 (인메모리)
- TTL 기반 자동 만료
- db=None 허용
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.sessions.base.base_session import BaseSession

logger = logging.getLogger(__name__)


class EphemeralSession(BaseSession):
    """임시 세션 - DB 없이 인메모리 저장

    사용 시나리오:
    - kait_studio Run (그래프 테스트)
    - API 단일 실행 (디버깅)
    - Claude Code 등 AI 어시스턴트의 테스트
    - 프로세서 유닛 단독 테스트

    특징:
    - db=None 허용 (DB 연결 없이 동작)
    - 인메모리 히스토리 (max_messages 제한)
    - TTL 기반 자동 만료 (EphemeralSessionManager에서 관리)
    """

    def __init__(
        self,
        session_id: UUID,
        db: AsyncSession | None,  # None 허용
        owner_id: UUID,
        *,
        max_messages: int = 100,
        ttl_seconds: int = 1800,  # 30분
        metadata: dict[str, Any] | None = None,
    ):
        """
        Args:
            session_id: 세션 식별자
            db: 데이터베이스 세션 (None 허용)
            owner_id: 소유자 ID (테스트용으로 임의 UUID 가능)
            max_messages: 최대 메시지 수 (초과 시 오래된 것 삭제)
            ttl_seconds: 세션 만료 시간 (초)
            metadata: 추가 메타데이터 (테스트 정보 등)
        """
        # BaseSession은 db를 필수로 받지만, 우리는 None도 허용
        # base_path는 임시 경로 사용
        base_path = f"files/ephemeral/{session_id}"

        # db가 None이면 BaseSession 초기화를 우회
        self.session_id = session_id
        self.db = db  # None 가능
        self.owner_id = owner_id
        self.base_path = base_path

        # 인메모리 저장소
        self._history: list[dict[str, Any]] = []
        self._max_messages = max_messages
        self._ttl_seconds = ttl_seconds
        self._created_at = datetime.now(UTC)
        self._last_activity = datetime.now(UTC)
        self._metadata = metadata or {}

        # 핸들러 초기화 (db 없이도 동작하도록)
        self.multimodal_handler = None
        self.message_handler = None

        # db가 있으면 핸들러 초기화
        if db is not None:
            from kait_os_main.core.common.handlers import MultimodalHandler

            self.multimodal_handler = MultimodalHandler()

        logger.debug(f"[EphemeralSession] Created: {session_id}, ttl={ttl_seconds}s, max_messages={max_messages}")

    async def _save_to_history(self, sender_id: UUID, content: Any, attachments: list[dict], metadata: dict | None):
        """인메모리 저장 (DB 없음)"""
        message = {
            "message_id": str(UUID(int=len(self._history))),  # 임시 ID
            "sender_id": str(sender_id),
            "sender_type": metadata.get("sender_type", "user") if metadata else "user",
            "content": content,
            "attachments": attachments or [],
            "metadata": metadata or {},
            "timestamp": datetime.now(UTC).isoformat(),
            "message_order": len(self._history),
        }

        self._history.append(message)
        self._last_activity = datetime.now(UTC)

        # 최대 메시지 수 제한
        if len(self._history) > self._max_messages:
            overflow = len(self._history) - self._max_messages
            self._history = self._history[overflow:]
            logger.debug(f"[EphemeralSession] Trimmed {overflow} old messages")

        return message

    async def get_history(self, limit: int = 50, include_multimodal: bool = True) -> list[dict[str, Any]]:
        """인메모리에서 히스토리 조회"""
        self._last_activity = datetime.now(UTC)

        history = self._history[-limit:] if limit else self._history

        if not include_multimodal:
            # 멀티모달 컨텐츠 제거 (텍스트만)
            filtered = []
            for msg in history:
                filtered_msg = dict(msg)
                if isinstance(filtered_msg.get("content"), list):
                    # 텍스트 파트만 추출
                    text_parts = [
                        p.get("text", "")
                        for p in filtered_msg["content"]
                        if isinstance(p, dict) and p.get("type") == "text"
                    ]
                    filtered_msg["content"] = "\n".join(text_parts)
                filtered.append(filtered_msg)
            return filtered

        return history

    async def save_conversation_turn(
        self,
        user_message: Any,
        ai_response: Any,
        processing_time_ms: int,
        user_attachments: list[dict] | None = None,
        ai_attachments: list[dict] | None = None,
        ai_instance_name: str = None,
        ai_instance_id: UUID | None = None,
        user_metadata: dict[str, Any] | None = None,
        ai_metadata: dict[str, Any] | None = None,
    ) -> None:
        """대화 턴 저장 (사용자 + AI 응답)"""
        # 사용자 메시지 저장
        await self._save_to_history(
            sender_id=self.owner_id,
            content=user_message,
            attachments=user_attachments or [],
            metadata={"sender_type": "user", **(user_metadata or {})},
        )

        # AI 응답 저장
        await self._save_to_history(
            sender_id=ai_instance_id or UUID(int=0),
            content=ai_response,
            attachments=ai_attachments or [],
            metadata={
                "sender_type": "ai",
                "ai_instance_id": str(ai_instance_id) if ai_instance_id else None,
                "ai_instance_name": ai_instance_name,
                "processing_time_ms": processing_time_ms,
                **(ai_metadata or {}),
            },
        )

    # -------------------------------------------------------------------------
    # TTL & Lifecycle
    # -------------------------------------------------------------------------

    def is_expired(self) -> bool:
        """TTL 만료 체크"""
        elapsed = (datetime.now(UTC) - self._last_activity).total_seconds()
        return elapsed > self._ttl_seconds

    def touch(self) -> None:
        """마지막 활동 시간 갱신 (TTL 연장)"""
        self._last_activity = datetime.now(UTC)

    def get_stats(self) -> dict[str, Any]:
        """세션 통계"""
        return {
            "session_id": str(self.session_id),
            "owner_id": str(self.owner_id),
            "message_count": len(self._history),
            "max_messages": self._max_messages,
            "ttl_seconds": self._ttl_seconds,
            "created_at": self._created_at.isoformat(),
            "last_activity": self._last_activity.isoformat(),
            "is_expired": self.is_expired(),
            "remaining_ttl": max(0, self._ttl_seconds - (datetime.now(UTC) - self._last_activity).total_seconds()),
            "metadata": self._metadata,
        }

    def clear(self) -> None:
        """히스토리 초기화"""
        self._history.clear()
        self._last_activity = datetime.now(UTC)
        logger.debug(f"[EphemeralSession] Cleared: {self.session_id}")

    # -------------------------------------------------------------------------
    # Serialization (클라이언트가 히스토리를 들고 다닐 수 있도록)
    # -------------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """직렬화 (클라이언트 전송용)"""
        return {
            "session_id": str(self.session_id),
            "owner_id": str(self.owner_id),
            "history": self._history,
            "stats": self.get_stats(),
            "metadata": self._metadata,
        }

    @classmethod
    def from_history(
        cls, session_id: UUID, owner_id: UUID, history: list[dict[str, Any]], **kwargs
    ) -> "EphemeralSession":
        """히스토리에서 세션 복원 (stateless 모드)"""
        session = cls(session_id, None, owner_id, **kwargs)
        session._history = history
        return session
