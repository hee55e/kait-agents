"""Global concurrency controls for graph execution.

이 모듈은 병렬 브랜치 실행 시 DB 커넥션 풀 고갈을 방지하기 위한
전역 세마포어를 제공합니다.

문제점:
- 기존: GraphExecutor 인스턴스마다 별도 세마포어 생성
- 결과: 여러 그래프가 동시 실행되면 세마포어 제한 무효화
- 위험: DB 커넥션 풀 고갈 (Starvation)

해결책:
- 전역 싱글톤 세마포어로 전체 시스템의 동시 브랜치 수 제한
- 의존성 주입 가능하도록 설계 (테스트 용이성)
"""

from __future__ import annotations

import asyncio
import logging

from kait_os_main.core.config import config as Config

logger = logging.getLogger(__name__)


class GlobalConcurrencyManager:
    """전역 동시성 관리자 (싱글톤)

    병렬 브랜치 실행 시 DB 세션 수를 전역적으로 제한합니다.

    Usage:
        # 기본 사용
        semaphore = GlobalConcurrencyManager.get_parallel_semaphore()

        async with semaphore:
            # DB 세션 사용
            pass

        # 커스텀 제한 설정
        GlobalConcurrencyManager.configure(max_parallel_branches=5)
    """

    _instance: GlobalConcurrencyManager | None = None
    _lock = asyncio.Lock()

    def __init__(self, max_parallel_branches: int = 10):
        self._max_parallel_branches = max_parallel_branches
        self._parallel_semaphore: asyncio.Semaphore | None = None
        self._db_session_semaphore: asyncio.Semaphore | None = None
        logger.info(
            "[GlobalConcurrencyManager] Initialized with max_parallel_branches=%d",
            max_parallel_branches,
        )

    @classmethod
    def get_instance(cls) -> GlobalConcurrencyManager:
        """싱글톤 인스턴스 반환"""
        if cls._instance is None:
            max_parallel = getattr(Config, "EDGE_PARALLEL_MAX_CONCURRENT", 10)
            cls._instance = cls(max_parallel_branches=max(max_parallel, 1))
        return cls._instance

    @classmethod
    def configure(
        cls,
        max_parallel_branches: int | None = None,
    ) -> GlobalConcurrencyManager:
        """전역 설정 변경

        NOTE: 런타임 중 호출 시 기존 세마포어가 리셋됩니다.
        서버 시작 시에만 호출하는 것을 권장합니다.
        """
        instance = cls.get_instance()
        if max_parallel_branches is not None:
            instance._max_parallel_branches = max_parallel_branches
            instance._parallel_semaphore = None  # 재생성 트리거
            instance._db_session_semaphore = None
            logger.info(
                "[GlobalConcurrencyManager] Reconfigured: max_parallel_branches=%d",
                max_parallel_branches,
            )
        return instance

    @classmethod
    def reset(cls) -> None:
        """테스트용: 싱글톤 리셋"""
        cls._instance = None

    def get_parallel_semaphore(self) -> asyncio.Semaphore:
        """병렬 브랜치 실행용 세마포어 반환

        동시에 실행 가능한 병렬 브랜치 수를 제한합니다.
        """
        if self._parallel_semaphore is None:
            self._parallel_semaphore = asyncio.Semaphore(self._max_parallel_branches)
            logger.debug(
                "[GlobalConcurrencyManager] Created parallel semaphore (limit=%d)",
                self._max_parallel_branches,
            )
        return self._parallel_semaphore

    def get_db_session_semaphore(self) -> asyncio.Semaphore:
        """DB 세션용 세마포어 반환

        동시에 열 수 있는 DB 세션 수를 제한합니다.
        parallel semaphore보다 약간 여유있게 설정 (pending 작업 고려)
        """
        if self._db_session_semaphore is None:
            # DB 커넥션 풀 크기의 80% 정도로 제한
            db_limit = max(self._max_parallel_branches + 5, 15)
            self._db_session_semaphore = asyncio.Semaphore(db_limit)
            logger.debug(
                "[GlobalConcurrencyManager] Created DB session semaphore (limit=%d)",
                db_limit,
            )
        return self._db_session_semaphore

    @property
    def max_parallel_branches(self) -> int:
        return self._max_parallel_branches

    @property
    def current_parallel_usage(self) -> int:
        """현재 사용 중인 병렬 슬롯 수"""
        if self._parallel_semaphore is None:
            return 0
        # Semaphore._value는 내부 속성이지만 디버깅 용도로 접근
        return self._max_parallel_branches - getattr(self._parallel_semaphore, "_value", self._max_parallel_branches)


# ============================================================================
# Convenience functions
# ============================================================================


def get_global_parallel_semaphore() -> asyncio.Semaphore:
    """전역 병렬 세마포어 반환 (단축 함수)"""
    return GlobalConcurrencyManager.get_instance().get_parallel_semaphore()


def get_global_db_session_semaphore() -> asyncio.Semaphore:
    """전역 DB 세션 세마포어 반환 (단축 함수)"""
    return GlobalConcurrencyManager.get_instance().get_db_session_semaphore()
