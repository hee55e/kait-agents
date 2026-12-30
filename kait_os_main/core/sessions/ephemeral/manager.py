"""
EphemeralSessionManager - 임시 세션 캐싱 및 TTL 관리

싱글톤 패턴으로 전역 세션 캐시 관리.
PersonalSession의 DB 기반 조회/생성 패턴을 인메모리로 구현.
"""

import asyncio
import logging
import threading
from typing import Any, Optional
from uuid import UUID, uuid4

from .ephemeral_session import EphemeralSession

logger = logging.getLogger(__name__)


class EphemeralSessionManager:
    """임시 세션 매니저 - 싱글톤

    기존 PersonalSession의 session_id 기반 조회/생성 패턴을 따름:
    - session_id로 캐시에서 조회
    - 없으면 새로 생성하고 캐시에 저장
    - TTL 만료되면 자동 삭제
    """

    _instance: Optional["EphemeralSessionManager"] = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> "EphemeralSessionManager":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._sessions: dict[UUID, EphemeralSession] = {}
        self._sessions_lock = threading.RLock()
        self._cleanup_task: asyncio.Task | None = None
        self._cleanup_interval = 60  # 60초마다 만료 세션 정리
        self._initialized = True

        logger.info("[EphemeralSessionManager] Initialized")

    # -------------------------------------------------------------------------
    # Session CRUD (PersonalSession 패턴 따름)
    # -------------------------------------------------------------------------

    def get_or_create(self, session_id: UUID | None = None, owner_id: UUID | None = None, **kwargs) -> EphemeralSession:
        """세션 조회 또는 생성

        PersonalSession 패턴:
        - session_id 있으면 기존 세션 반환
        - 없으면 새로 생성

        Args:
            session_id: 세션 ID (없으면 새로 생성)
            owner_id: 소유자 ID (없으면 임의 생성)
            **kwargs: EphemeralSession 생성 인자

        Returns:
            EphemeralSession 인스턴스
        """
        with self._sessions_lock:
            # 기존 세션 조회
            if session_id and session_id in self._sessions:
                session = self._sessions[session_id]
                if not session.is_expired():
                    session.touch()
                    return session
                else:
                    # 만료된 세션 제거
                    del self._sessions[session_id]
                    logger.debug(f"[EphemeralSessionManager] Removed expired session: {session_id}")

            # 새 세션 생성
            if session_id is None:
                session_id = uuid4()
            if owner_id is None:
                owner_id = uuid4()

            session = EphemeralSession(
                session_id=session_id,
                db=None,  # DB 없이 동작
                owner_id=owner_id,
                **kwargs,
            )
            self._sessions[session_id] = session

            logger.info(f"[EphemeralSessionManager] Created session: {session_id}")
            return session

    def get(self, session_id: UUID) -> EphemeralSession | None:
        """세션 조회 (없으면 None)"""
        with self._sessions_lock:
            session = self._sessions.get(session_id)
            if session:
                if session.is_expired():
                    del self._sessions[session_id]
                    return None
                session.touch()
            return session

    def delete(self, session_id: UUID) -> bool:
        """세션 삭제"""
        with self._sessions_lock:
            if session_id in self._sessions:
                del self._sessions[session_id]
                logger.info(f"[EphemeralSessionManager] Deleted session: {session_id}")
                return True
            return False

    def list_sessions(self, owner_id: UUID | None = None) -> list[dict[str, Any]]:
        """세션 목록 조회"""
        with self._sessions_lock:
            sessions = []
            for session in self._sessions.values():
                if session.is_expired():
                    continue
                if owner_id and session.owner_id != owner_id:
                    continue
                sessions.append(session.get_stats())
            return sessions

    # -------------------------------------------------------------------------
    # TTL Cleanup
    # -------------------------------------------------------------------------

    async def start_cleanup_task(self):
        """백그라운드 정리 태스크 시작"""
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.info("[EphemeralSessionManager] Cleanup task started")

    async def stop_cleanup_task(self):
        """백그라운드 정리 태스크 중지"""
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            logger.info("[EphemeralSessionManager] Cleanup task stopped")

    async def _cleanup_loop(self):
        """만료 세션 정리 루프"""
        while True:
            try:
                await asyncio.sleep(self._cleanup_interval)
                self._cleanup_expired()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[EphemeralSessionManager] Cleanup error: {e}")

    def _cleanup_expired(self) -> int:
        """만료 세션 정리 (동기)"""
        with self._sessions_lock:
            expired_ids = [sid for sid, session in self._sessions.items() if session.is_expired()]
            for sid in expired_ids:
                del self._sessions[sid]

            if expired_ids:
                logger.info(f"[EphemeralSessionManager] Cleaned up {len(expired_ids)} expired sessions")
            return len(expired_ids)

    # -------------------------------------------------------------------------
    # Stats
    # -------------------------------------------------------------------------

    def get_stats(self) -> dict[str, Any]:
        """매니저 통계"""
        with self._sessions_lock:
            active = sum(1 for s in self._sessions.values() if not s.is_expired())
            total_messages = sum(len(s._history) for s in self._sessions.values())

            return {
                "total_sessions": len(self._sessions),
                "active_sessions": active,
                "total_messages": total_messages,
                "cleanup_interval": self._cleanup_interval,
                "cleanup_task_running": self._cleanup_task is not None and not self._cleanup_task.done(),
            }

    def clear_all(self) -> int:
        """모든 세션 삭제 (테스트용)"""
        with self._sessions_lock:
            count = len(self._sessions)
            self._sessions.clear()
            logger.warning(f"[EphemeralSessionManager] Cleared all {count} sessions")
            return count


# 전역 싱글톤 인스턴스
ephemeral_manager = EphemeralSessionManager()
