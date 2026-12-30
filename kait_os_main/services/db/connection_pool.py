"""
Database Connection Pool Manager
사용자별 DB 연결 풀 관리 (10,000+ 동시 사용자 지원)

핵심 기능:
1. 사용자별 DB 연결 풀 격리
2. 연결 재사용으로 성능 향상
3. 자동 연결 회수 (TTL)
4. 연결 제한 관리
5. 헬스 체크
"""

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import QueuePool

logger = logging.getLogger(__name__)


@dataclass
class PoolStats:
    """연결 풀 통계"""

    created_at: datetime = field(default_factory=datetime.now)
    total_connections: int = 0
    active_connections: int = 0
    idle_connections: int = 0
    total_requests: int = 0
    failed_requests: int = 0
    last_used: datetime = field(default_factory=datetime.now)

    def touch(self):
        """사용 시간 업데이트"""
        self.last_used = datetime.now()
        self.total_requests += 1


class UserDatabasePool:
    """
    사용자별 데이터베이스 연결 풀

    각 사용자가 독립적인 DB를 가지는 경우를 위한 연결 풀
    """

    def __init__(
        self,
        user_id: str,
        db_url: str,
        pool_size: int = 5,
        max_overflow: int = 10,
        pool_timeout: float = 30.0,
        echo: bool = False,
    ):
        """
        초기화

        Args:
            user_id: 사용자 ID
            db_url: 데이터베이스 URL
            pool_size: 기본 풀 크기
            max_overflow: 최대 오버플로우 연결 수
            pool_timeout: 연결 타임아웃
            echo: SQL 로깅 여부
        """
        self.user_id = user_id
        self.db_url = db_url
        self.pool_size = pool_size
        self.max_overflow = max_overflow
        self.pool_timeout = pool_timeout
        self.echo = echo

        # 엔진과 세션 팩토리
        self.engine: AsyncEngine | None = None
        self.session_factory: async_sessionmaker | None = None

        # 통계
        self.stats = PoolStats()

        # 락
        self._lock = asyncio.Lock()

    async def initialize(self):
        """연결 풀 초기화"""
        async with self._lock:
            if self.engine is not None:
                return

            # 엔진 생성 (QueuePool 사용)
            self.engine = create_async_engine(
                self.db_url,
                echo=self.echo,
                poolclass=QueuePool,
                pool_size=self.pool_size,
                max_overflow=self.max_overflow,
                pool_timeout=self.pool_timeout,
                pool_recycle=3600,  # 1시간마다 연결 재생성
                pool_pre_ping=True,  # 연결 상태 자동 체크
            )

            # 세션 팩토리 생성
            self.session_factory = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)

            self.stats.total_connections = self.pool_size
            logger.info(f"Initialized DB pool for user {self.user_id}: size={self.pool_size}")

    @asynccontextmanager
    async def get_session(self) -> AsyncSession:
        """
        세션 컨텍스트 매니저

        Usage:
            async with pool.get_session() as session:
                # DB 작업
                pass
        """
        if self.engine is None:
            await self.initialize()

        self.stats.touch()
        self.stats.active_connections += 1

        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                self.stats.failed_requests += 1
                raise
            finally:
                self.stats.active_connections -= 1

    async def close(self):
        """연결 풀 종료"""
        async with self._lock:
            if self.engine:
                await self.engine.dispose()
                self.engine = None
                self.session_factory = None
                logger.info(f"Closed DB pool for user {self.user_id}")

    def get_stats(self) -> dict[str, Any]:
        """통계 반환"""
        return {
            "user_id": self.user_id,
            "created_at": self.stats.created_at.isoformat(),
            "last_used": self.stats.last_used.isoformat(),
            "total_connections": self.stats.total_connections,
            "active_connections": self.stats.active_connections,
            "idle_connections": self.stats.total_connections - self.stats.active_connections,
            "total_requests": self.stats.total_requests,
            "failed_requests": self.stats.failed_requests,
            "success_rate": f"{(1 - self.stats.failed_requests / max(self.stats.total_requests, 1)) * 100:.1f}%",
        }


class DatabaseConnectionManager:
    """
    전역 데이터베이스 연결 관리자

    사용자별 연결 풀을 관리하고 자동으로 정리
    """

    _instance = None
    _instance_lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if not self._initialized:
            # 사용자별 풀 저장 (약한 참조로 자동 정리)
            # 강한 참조를 유지하여 풀 생명주기를 명시적으로 관리한다.
            self._pools: dict[str, UserDatabasePool] = {}
            self._pools_lock = asyncio.Lock()

            # 설정
            self.default_pool_size = 5
            self.default_max_overflow = 10
            self.max_pools = 1000  # 최대 동시 사용자 풀 수
            self.ttl = timedelta(minutes=30)  # 미사용 시 30분 후 정리

            # 정리 작업
            self._cleanup_task = None

            self._initialized = True
            logger.info("DatabaseConnectionManager initialized")

    async def get_pool(self, user_id: str, db_url: str | None = None, **kwargs) -> UserDatabasePool:
        """
        사용자별 연결 풀 가져오기

        Args:
            user_id: 사용자 ID
            db_url: DB URL (없으면 기본값 사용)
            **kwargs: 추가 풀 설정

        Returns:
            UserDatabasePool 인스턴스
        """
        async with self._pools_lock:
            # 기존 풀 확인
            if user_id in self._pools:
                pool = self._pools[user_id]
                pool.stats.touch()
                return pool

            # 풀 수 제한 체크
            if len(self._pools) >= self.max_pools:
                # 가장 오래된 풀 정리
                await self._cleanup_old_pools(1)

            # 새 풀 생성
            if db_url is None:
                # 기본 DB URL 생성 (사용자별 DB 파일)
                import os

                db_dir = os.getenv("USER_DB_DIR", "user_databases")
                os.makedirs(db_dir, exist_ok=True)
                db_path = os.path.join(db_dir, f"user_{user_id}.db")
                db_url = f"sqlite+aiosqlite:///{db_path}"

            pool = UserDatabasePool(
                user_id=user_id,
                db_url=db_url,
                pool_size=kwargs.get("pool_size", self.default_pool_size),
                max_overflow=kwargs.get("max_overflow", self.default_max_overflow),
                pool_timeout=kwargs.get("pool_timeout", 30.0),
                echo=kwargs.get("echo", False),
            )

            await pool.initialize()
            self._pools[user_id] = pool

            logger.info(f"Created new DB pool for user {user_id}")
            return pool

    async def _cleanup_old_pools(self, count: int = 1):
        """오래된 풀 정리"""
        now = datetime.now()
        pools_to_remove = []

        for user_id, pool in list(self._pools.items()):
            if now - pool.stats.last_used > self.ttl:
                pools_to_remove.append(user_id)
                if len(pools_to_remove) >= count:
                    break

        for user_id in pools_to_remove:
            pool = self._pools.pop(user_id, None)
            if pool:
                await pool.close()
                logger.info(f"Cleaned up idle DB pool for user {user_id}")

    async def start_cleanup_task(self):
        """정리 작업 시작"""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.info("Started DB pool cleanup task")

    async def _cleanup_loop(self):
        """주기적 정리 루프"""
        while True:
            try:
                await asyncio.sleep(300)  # 5분마다
                async with self._pools_lock:
                    await self._cleanup_old_pools(10)  # 최대 10개씩 정리
            except asyncio.CancelledError:
                logger.info("DB pool cleanup task cancelled")
                break
            except Exception as e:
                logger.error(f"Error in cleanup loop: {e}")

    async def close_all(self):
        """모든 풀 종료"""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        async with self._pools_lock:
            for pool in list(self._pools.values()):
                await pool.close()
            self._pools.clear()

        logger.info("Closed all database pools")

    def get_stats(self) -> dict[str, Any]:
        """전체 통계 반환"""
        total_active = sum(p.stats.active_connections for p in self._pools.values())
        total_requests = sum(p.stats.total_requests for p in self._pools.values())
        total_failed = sum(p.stats.failed_requests for p in self._pools.values())

        return {
            "total_pools": len(self._pools),
            "max_pools": self.max_pools,
            "total_active_connections": total_active,
            "total_requests": total_requests,
            "total_failed": total_failed,
            "success_rate": f"{(1 - total_failed / max(total_requests, 1)) * 100:.1f}%",
            "pools": [pool.get_stats() for pool in self._pools.values()],
        }


# 전역 인스턴스 접근
def get_db_manager() -> DatabaseConnectionManager:
    """전역 DB 연결 관리자 반환"""
    return DatabaseConnectionManager()


# 편의 함수
@asynccontextmanager
async def get_user_session(user_id: str, db_url: str | None = None):
    """
    사용자 DB 세션 컨텍스트 매니저

    Usage:
        async with get_user_session(user_id) as session:
            # DB 작업
            pass
    """
    manager = get_db_manager()
    pool = await manager.get_pool(user_id, db_url)
    async with pool.get_session() as session:
        yield session
