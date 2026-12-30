"""
Execution Control Mode System
프로세서 실행을 수동/자동으로 제어하는 시스템
"""

import asyncio
import logging
from datetime import datetime
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class ExecutionMode(Enum):
    """실행 모드"""

    AUTO = "auto"  # 기존 자동 모드
    MANUAL = "manual"  # 수동 제어 모드


class ControlLevel:
    """제어 레벨 (다중 선택 가능)"""

    def __init__(self):
        self.tool_calls = True  # 도구 호출 전 승인 (기본: 수동)
        self.iterations = False  # 재귀 반복마다 체크
        self.processor_boundary = False  # 프로세서 경계에서 체크

    def to_dict(self):
        return {
            "tool_calls": self.tool_calls,
            "iterations": self.iterations,
            "processor_boundary": self.processor_boundary,
        }

    @classmethod
    def from_dict(cls, data: dict):
        control = cls()
        control.tool_calls = data.get("tool_calls", True)  # 기본값: 도구 호출 체크
        control.iterations = data.get("iterations", False)
        control.processor_boundary = data.get("processor_boundary", False)
        return control


class ControlQueueManager:
    """
    세션별 제어 큐 관리
    IPC 메커니즘을 통한 프로세서 간 통신 제어
    """

    # 세션별 큐와 설정 (메모리 기반)
    _queues: dict[str, asyncio.Queue] = {}
    _modes: dict[str, ExecutionMode] = {}
    _control_levels: dict[str, ControlLevel] = {}  # 다중 제어 레벨
    _feedback_queues: dict[str, list] = {}  # 피드백 전용 큐

    @classmethod
    def get_or_create_queue(cls, session_id: str) -> asyncio.Queue:
        """세션별 제어 큐 가져오기 (없으면 생성)"""
        if session_id not in cls._queues:
            cls._queues[session_id] = asyncio.Queue(maxsize=100)
            # Queue created for session
        return cls._queues[session_id]

    @classmethod
    def get_feedback_queue(cls, session_id: str) -> list:
        """세션별 피드백 큐 가져오기"""
        if session_id not in cls._feedback_queues:
            cls._feedback_queues[session_id] = []
        return cls._feedback_queues[session_id]

    @classmethod
    def set_mode(cls, session_id: str, mode: ExecutionMode, control_levels: dict[str, bool] | None = None):
        """세션 실행 모드 설정"""
        cls._modes[session_id] = mode

        # 제어 레벨 설정 (다중 선택 가능)
        if control_levels:
            if session_id not in cls._control_levels:
                cls._control_levels[session_id] = ControlLevel()

            control = cls._control_levels[session_id]
            control.tool_calls = control_levels.get("tool_calls", True)
            control.iterations = control_levels.get("iterations", False)
            control.processor_boundary = control_levels.get("processor_boundary", False)

            logger.debug(
                f"Control mode: {mode.value}, Tools: {control.tool_calls}, Iterations: {control.iterations}, Processor: {control.processor_boundary}"
            )
        else:
            logger.debug(f"Control mode set: {mode.value}")

    @classmethod
    def get_mode(cls, session_id: str) -> ExecutionMode:
        """세션 실행 모드 가져오기 (기본: AUTO)"""
        return cls._modes.get(session_id, ExecutionMode.AUTO)

    @classmethod
    def get_control_levels(cls, session_id: str) -> ControlLevel:
        """세션 제어 레벨 가져오기"""
        if session_id not in cls._control_levels:
            cls._control_levels[session_id] = ControlLevel()
        return cls._control_levels[session_id]

    @classmethod
    async def add_feedback(cls, session_id: str, feedback: str):
        """피드백 추가 (자동 모드용)"""
        feedback_queue = cls.get_feedback_queue(session_id)
        feedback_entry = {"content": feedback, "timestamp": datetime.now().isoformat()}
        feedback_queue.append(feedback_entry)

        # 최대 10개 유지
        if len(feedback_queue) > 10:
            feedback_queue.pop(0)

        logger.debug(f"Feedback added: {feedback[:30]}...")

    @classmethod
    async def send_decision(cls, session_id: str, decision: dict[str, Any]):
        """체크포인트 결정 전송 (수동 모드용)"""
        queue = cls.get_or_create_queue(session_id)

        try:
            await queue.put(decision)
            logger.debug(f"Decision sent: {decision.get('action')}")
        except asyncio.QueueFull:
            logger.warning(f"[ControlQueue] Queue full for session {session_id}, decision dropped")
            raise Exception("Control queue is full")

    @classmethod
    async def wait_for_decision(cls, session_id: str, timeout: float = 300) -> dict[str, Any] | None:
        """체크포인트에서 사용자 결정 대기"""
        queue = cls.get_or_create_queue(session_id)

        try:
            decision = await asyncio.wait_for(queue.get(), timeout=timeout)
            logger.debug(f"Decision received: {decision.get('action')}")
            return decision
        except TimeoutError:
            logger.warning(f"[ControlQueue] Timeout waiting for decision in session {session_id}")
            return None

    @classmethod
    def check_feedback(cls, session_id: str) -> dict[str, Any] | None:
        """피드백 확인 (논블로킹)"""
        feedback_queue = cls.get_feedback_queue(session_id)

        if feedback_queue:
            # 가장 최근 피드백 반환 (제거하지 않음)
            return feedback_queue[-1]
        return None

    @classmethod
    def consume_feedback(cls, session_id: str, count: int = 1) -> list:
        """피드백 소비 (제거하면서 반환)"""
        feedback_queue = cls.get_feedback_queue(session_id)

        consumed = []
        for _ in range(min(count, len(feedback_queue))):
            if feedback_queue:
                consumed.append(feedback_queue.pop(0))

        return consumed

    @classmethod
    def cleanup(cls, session_id: str):
        """세션 종료 시 정리"""
        if session_id in cls._queues:
            # 큐에 남은 아이템 정리
            queue = cls._queues[session_id]
            while not queue.empty():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

            del cls._queues[session_id]
            # Queue cleaned up

        cls._modes.pop(session_id, None)
        cls._control_levels.pop(session_id, None)
        cls._feedback_queues.pop(session_id, None)

    @classmethod
    def get_session_info(cls, session_id: str) -> dict[str, Any]:
        """세션 정보 조회"""
        control_levels = cls.get_control_levels(session_id)
        return {
            "session_id": session_id,
            "mode": cls.get_mode(session_id).value,
            "control_levels": control_levels.to_dict(),
            "has_queue": session_id in cls._queues,
            "feedback_count": len(cls.get_feedback_queue(session_id)),
            "queue_size": cls._queues[session_id].qsize() if session_id in cls._queues else 0,
        }

    @classmethod
    def get_all_sessions(cls) -> list:
        """모든 활성 세션 목록"""
        sessions = set()
        sessions.update(cls._queues.keys())
        sessions.update(cls._modes.keys())
        sessions.update(cls._control_levels.keys())
        sessions.update(cls._feedback_queues.keys())
        return list(sessions)
