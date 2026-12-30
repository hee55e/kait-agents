"""
StreamingManager - 월드 세션 스트리밍 관리
SSE 헬퍼를 활용한 월드 세션 특화 스트리밍
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID

from kait_os_main.core.sessions.world.managers.message_manager import MessageManager
from kait_os_main.db_models.world_session import ParticipantType
from kait_os_main.utils.logger import get_logger
from kait_os_main.utils.sse_helper import sse

logger = get_logger(__name__)


class WorldStreamingManager:
    """월드 세션 전용 스트리밍 매니저

    책임:
    - 월드 세션 이벤트 스트리밍
    - 참여자별 스트림 관리
    - AI 응답 스트리밍 브로드캐스트
    """

    def __init__(self, session_id: UUID, message_manager: MessageManager):
        """
        Args:
            session_id: 월드 세션 ID
            message_manager: 메시지 매니저
        """
        self.session_id = session_id
        self.message_manager = message_manager
        self._active_streams: dict[UUID, bool] = {}  # participant_id -> is_active

    async def stream_ai_response(
        self,
        ai_id: UUID,
        ai_name: str,
        response_generator: AsyncIterator[dict[str, Any]],
        target_participants: list[UUID] | None = None,
    ) -> AsyncIterator[str]:
        """AI 응답을 스트리밍

        Args:
            ai_id: AI ID
            ai_name: AI 이름
            response_generator: AI 응답 생성기
            target_participants: 대상 참여자 목록 (None이면 전체)

        Yields:
            SSE 형식의 스트리밍 이벤트
        """
        # 스트리밍 시작 이벤트
        yield sse.create_event(
            "world_session_stream_start",
            {
                "session_id": str(self.session_id),
                "ai_id": str(ai_id),
                "ai_name": ai_name,
                "timestamp": datetime.utcnow().isoformat(),
                "target_participants": [str(p) for p in target_participants] if target_participants else "all",
            },
        )

        # AI 응답 스트리밍
        accumulated_response = []
        async for event in response_generator:
            # 원본 이벤트 전달
            yield sse.create_event(event.get("event", "unknown"), event.get("data", {}))

            # 텍스트 청크 누적
            if event.get("event") == "llm_token":
                token = event.get("data", {}).get("content", "")
                if token:
                    accumulated_response.append(token)

                    # 월드 세션 특화 이벤트
                    yield sse.create_event(
                        "world_session_ai_token",
                        {"session_id": str(self.session_id), "ai_id": str(ai_id), "ai_name": ai_name, "token": token},
                    )

        # 최종 응답 저장
        final_response = "".join(accumulated_response)
        if final_response:
            # 메시지 매니저에 저장
            await self.message_manager.add_message(
                sender_id=ai_id,
                sender_type=ParticipantType.AI,
                content={"text": final_response},
                message_type="ai_response",
                sender_name=ai_name,
                metadata={
                    "streamed": True,
                    "target_participants": [str(p) for p in target_participants] if target_participants else None,
                },
            )

        # 스트리밍 종료 이벤트
        yield sse.create_event(
            "world_session_stream_end",
            {
                "session_id": str(self.session_id),
                "ai_id": str(ai_id),
                "ai_name": ai_name,
                "final_response": final_response,
                "timestamp": datetime.utcnow().isoformat(),
            },
        )

    async def broadcast_event(
        self, event_type: str, event_data: dict[str, Any], exclude_participants: list[UUID] | None = None
    ) -> AsyncIterator[str]:
        """이벤트를 모든 참여자에게 브로드캐스트

        Args:
            event_type: 이벤트 타입
            event_data: 이벤트 데이터
            exclude_participants: 제외할 참여자 목록

        Yields:
            SSE 형식의 이벤트
        """
        broadcast_data = {"session_id": str(self.session_id), "timestamp": datetime.utcnow().isoformat(), **event_data}

        if exclude_participants:
            broadcast_data["excluded_participants"] = [str(p) for p in exclude_participants]

        yield sse.create_event(event_type, broadcast_data)

    async def stream_participant_action(
        self, participant_id: UUID, participant_name: str, action: str, data: dict[str, Any] | None = None
    ) -> AsyncIterator[str]:
        """참여자 액션 스트리밍

        Args:
            participant_id: 참여자 ID
            participant_name: 참여자 이름
            action: 액션 타입 (typing, reading, etc.)
            data: 추가 데이터

        Yields:
            SSE 형식의 이벤트
        """
        yield sse.create_event(
            f"participant_{action}",
            {
                "session_id": str(self.session_id),
                "participant_id": str(participant_id),
                "participant_name": participant_name,
                "action": action,
                "data": data or {},
                "timestamp": datetime.utcnow().isoformat(),
            },
        )

    async def stream_system_event(
        self, event: str, message: str, metadata: dict[str, Any] | None = None
    ) -> AsyncIterator[str]:
        """시스템 이벤트 스트리밍

        Args:
            event: 이벤트 타입
            message: 이벤트 메시지
            metadata: 추가 메타데이터

        Yields:
            SSE 형식의 이벤트
        """
        yield sse.create_event(
            f"system_{event}",
            {
                "session_id": str(self.session_id),
                "message": message,
                "metadata": metadata or {},
                "timestamp": datetime.utcnow().isoformat(),
            },
        )

    def register_participant_stream(self, participant_id: UUID) -> None:
        """참여자 스트림 등록"""
        self._active_streams[participant_id] = True
        logger.debug(f"[StreamingManager] Participant {participant_id} stream registered")

    def unregister_participant_stream(self, participant_id: UUID) -> None:
        """참여자 스트림 해제"""
        self._active_streams.pop(participant_id, None)
        logger.debug(f"[StreamingManager] Participant {participant_id} stream unregistered")

    def is_participant_streaming(self, participant_id: UUID) -> bool:
        """참여자 스트리밍 상태 확인"""
        return self._active_streams.get(participant_id, False)

    def get_active_stream_count(self) -> int:
        """활성 스트림 수 반환"""
        return len([p for p in self._active_streams.values() if p])
