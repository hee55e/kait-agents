# 파일명: services/orchestrator_manager.py
"""
Orchestrator 싱글톤 매니저
AI 인스턴스별로 Orchestrator를 재사용하여 메모리 효율성과 성능을 개선합니다.
"""

import asyncio
import contextvars
import logging
import os
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import resolve_user_uuid
from kait_os_main.core.orchestration import CognitiveOrchestratorService

logger = logging.getLogger(__name__)

_MAX_INSTANCES_ENV = "KAIT_ORCHESTRATOR_CACHE_MAX_INSTANCES"
_TTL_MINUTES_ENV = "KAIT_ORCHESTRATOR_CACHE_TTL_MINUTES"
_CLEANUP_INTERVAL_ENV = "KAIT_ORCHESTRATOR_CACHE_CLEANUP_INTERVAL_SECONDS"


def _env_int(env_name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(env_name, "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


class OrchestratorManager:
    """
    AI 인스턴스별로 CognitiveOrchestratorService를 관리하는 싱글톤 매니저.

    특징:
    - AI 인스턴스별로 하나의 Orchestrator 인스턴스만 유지
    - 메모리 효율을 위한 LRU 캐시 및 TTL 관리
    - asyncio-safe
    """

    # 클래스 레벨 변수 (싱글톤)
    _entries: dict[str, tuple[CognitiveOrchestratorService, datetime]] = {}
    _global_lock = asyncio.Lock()

    # 설정 (env override 가능 - 배포 환경마다 다른 부하 특성을 코드 수정 없이 튜닝)
    MAX_INSTANCES = _env_int(_MAX_INSTANCES_ENV, 100)  # 최대 캐시 크기
    TTL_MINUTES = _env_int(_TTL_MINUTES_ENV, 30)  # 30분 동안 사용하지 않으면 제거
    CLEANUP_INTERVAL_SECONDS = _env_int(_CLEANUP_INTERVAL_ENV, 300)  # 5분마다 정리

    # 정리 태스크
    _cleanup_task: asyncio.Task | None = None
    _eviction_count: int = 0

    @classmethod
    async def get_orchestrator(cls, ai_instance_id: UUID, user: Any) -> CognitiveOrchestratorService:
        """
        AI 인스턴스에 대한 Orchestrator를 가져오거나 생성합니다.

        Args:
            ai_instance_id: AI 인스턴스 ID
            user: 현재 사용자

        Returns:
            CognitiveOrchestratorService 인스턴스
        """
        user_id = cls._resolve_user_id(user)
        if user_id is None:
            raise ValueError("Cannot resolve user_id for orchestrator cache key")

        key = cls._make_key(ai_instance_id, user_id)

        async with cls._global_lock:
            entry = cls._entries.get(key)
            if entry is not None:
                orchestrator, _ = entry
                orchestrator.bind_user(user)
                cls._entries[key] = (orchestrator, datetime.now())
                logger.debug(f"Reusing existing orchestrator for AI {ai_instance_id}")
                return orchestrator

            # 캐시 크기 확인 및 정리
            if len(cls._entries) >= cls.MAX_INSTANCES:
                cls._evict_oldest_locked()

            # 새 인스턴스 생성 (DB는 생성자에 전달하지 않음)
            logger.info(f"Creating new orchestrator for AI {ai_instance_id}")
            orchestrator = CognitiveOrchestratorService(user)

            # 캐시에 저장
            cls._entries[key] = (orchestrator, datetime.now())

            # 정리 태스크 시작 (최초 인스턴스 생성 시)
            if not cls._cleanup_task or cls._cleanup_task.done():
                # 장수 태스크는 요청 ContextVar를 상속하지 않도록 빈 컨텍스트에서 실행
                cls._cleanup_task = asyncio.create_task(
                    cls._periodic_cleanup(),
                    context=contextvars.Context(),
                )

            return orchestrator

    @classmethod
    async def invalidate(cls, ai_instance_id: UUID, user_id: UUID):
        """
        특정 AI 인스턴스의 Orchestrator를 캐시에서 제거합니다.

        Args:
            ai_instance_id: AI 인스턴스 ID
            user_id: 사용자 ID
        """
        key = cls._make_key(ai_instance_id, user_id)
        cleanup_task_to_cancel: asyncio.Task | None = None

        async with cls._global_lock:
            if cls._remove_cached_key_locked(key):
                logger.info(f"Invalidating orchestrator for AI {ai_instance_id}")
            if not cls._entries and cls._cleanup_task and not cls._cleanup_task.done():
                cleanup_task_to_cancel = cls._cleanup_task
                cls._cleanup_task = None

        if cleanup_task_to_cancel is not None:
            cleanup_task_to_cancel.cancel()
            try:
                await cleanup_task_to_cancel
            except asyncio.CancelledError:
                pass
            logger.info("Stopped idle orchestrator cleanup task after cache invalidation")

    @classmethod
    async def clear_all(cls):
        """모든 캐시된 Orchestrator를 제거합니다."""
        async with cls._global_lock:
            logger.info(f"Clearing all {len(cls._entries)} cached orchestrators")
            cls._entries.clear()

            if cls._cleanup_task and not cls._cleanup_task.done():
                cls._cleanup_task.cancel()
                try:
                    await cls._cleanup_task
                except asyncio.CancelledError:
                    pass
                cls._cleanup_task = None

    @classmethod
    def get_stats(cls) -> dict:
        """캐시 통계를 반환합니다."""
        if len(cls._entries) == 0:
            return {
                "cached_instances": 0,
                "max_instances": cls.MAX_INSTANCES,
                "ttl_minutes": cls.TTL_MINUTES,
                "total_evictions": cls._eviction_count,
                "oldest_access": None,
                "newest_access": None,
            }

        # NOTE: this is a snapshot read for observability; approximate values are acceptable
        access_times = [last_access for _, last_access in cls._entries.values()]
        return {
            "cached_instances": len(cls._entries),
            "max_instances": cls.MAX_INSTANCES,
            "ttl_minutes": cls.TTL_MINUTES,
            "total_evictions": cls._eviction_count,
            "oldest_access": min(access_times),
            "newest_access": max(access_times),
        }

    @classmethod
    def _make_key(cls, ai_instance_id: UUID, user_id: UUID) -> str:
        """캐시 키 생성"""
        return f"{user_id}:{ai_instance_id}"

    @staticmethod
    def _resolve_user_id(user: Any) -> UUID | None:
        """Detach-safe user_id resolver for cache-key generation."""
        return resolve_user_uuid(user)

    @classmethod
    def _remove_cached_key_locked(cls, key: str) -> bool:
        """전역 락 구간에서 캐시 항목 제거."""
        existed = key in cls._entries
        cls._entries.pop(key, None)
        return existed

    @classmethod
    def _evict_oldest_locked(cls) -> None:
        """전역 락 구간에서 가장 오래 사용하지 않은 인스턴스 제거."""
        if not cls._entries:
            return

        oldest_key = min(cls._entries, key=lambda cache_key: cls._entries[cache_key][1])
        cls._eviction_count += 1
        logger.warning(
            "Evicting oldest orchestrator due to cache pressure: key=%s cached=%d max_instances=%d total_evictions=%d "
            "(tune via %s if evictions are frequent)",
            oldest_key,
            len(cls._entries),
            cls.MAX_INSTANCES,
            cls._eviction_count,
            _MAX_INSTANCES_ENV,
        )
        cls._remove_cached_key_locked(oldest_key)

    @classmethod
    async def _periodic_cleanup(cls):
        """주기적으로 만료된 인스턴스 정리"""
        try:
            while True:
                try:
                    async with cls._global_lock:
                        if not cls._entries:
                            logger.info("Cleanup task exiting because orchestrator cache is empty")
                            break

                    await asyncio.sleep(cls.CLEANUP_INTERVAL_SECONDS)

                    now = datetime.now()
                    ttl_delta = timedelta(minutes=cls.TTL_MINUTES)
                    expired_count = 0
                    async with cls._global_lock:
                        for key, (_, last_access) in list(cls._entries.items()):
                            if now - last_access <= ttl_delta:
                                continue
                            if cls._remove_cached_key_locked(key):
                                logger.info(f"Removing expired orchestrator: {key}")
                                expired_count += 1

                    if expired_count:
                        logger.info(f"Cleaned up {expired_count} expired orchestrators")
                except asyncio.CancelledError:
                    logger.info("Cleanup task cancelled")
                    break
                except Exception as e:
                    logger.error(f"Error in periodic cleanup: {e}")
                    from kait_os_main.core.config import config

                    await asyncio.sleep(config.CLEANUP_ERROR_RETRY_DELAY)  # 에러 시 재시도
        finally:
            current_task = asyncio.current_task()
            if cls._cleanup_task is current_task:
                cls._cleanup_task = None
