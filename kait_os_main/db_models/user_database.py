# 파일명: db_models/user_database.py
"""
사용자별 데이터베이스 격리 시스템
각 사용자마다 독립된 DB 연결과 세션을 관리
"""

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from typing import Any

from sqlalchemy.exc import IllegalStateChangeError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

logger = logging.getLogger(__name__)


class UserDatabaseManager:
    """
    사용자별 DB 연결 관리자

    특징:
    - 사용자별 독립 DB 엔진
    - 연결 풀 재사용
    - 자동 연결 정리
    - 10K+ 사용자 지원
    """

    def __init__(
        self, base_config: dict[str, Any] | None = None, max_engines: int = 1000, engine_ttl_seconds: int = 3600
    ):
        """
        초기화

        Args:
            base_config: 기본 DB 설정
            max_engines: 최대 엔진 수 (메모리 보호)
            engine_ttl_seconds: 엔진 TTL (1시간 기본)
        """
        self._engines: dict[str, AsyncEngine] = {}
        self._engine_locks = defaultdict(asyncio.Lock)
        self._engine_last_used: dict[str, float] = {}
        self._base_config = base_config or self._get_default_config()
        self._max_engines = max_engines
        self._engine_ttl = engine_ttl_seconds

        # 통계
        self._stats = {"engines_created": 0, "engines_reused": 0, "engines_cleaned": 0}

        logger.info(f"[UserDatabaseManager] Initialized with max_engines={max_engines}, ttl={engine_ttl_seconds}s")

    def _get_default_config(self) -> dict[str, Any]:
        """기본 DB 설정"""
        return {
            "pool_size": 5,  # 사용자당 작은 풀
            "max_overflow": 5,
            "pool_timeout": 30,
            "pool_recycle": 1800,
            "echo": False,
            "pool_pre_ping": True,
            "connect_args": {"server_settings": {"jit": "off"}, "command_timeout": 60, "timeout": 60},
        }

    def _get_user_database_url(self, user_id: str) -> str:
        """
        사용자별 DB URL 생성

        전략:
        1. 사용자별 독립 DB: user_{user_id}
        2. 샤딩: 사용자 ID 해시로 샤드 선택
        3. 스키마 격리: 단일 DB 내 스키마 분리
        """
        # 환경변수에서 전략 선택
        strategy = os.getenv("USER_DB_STRATEGY", "individual")

        if strategy == "individual":
            # 옵션 1: 사용자별 독립 DB
            host = os.getenv("DB_HOST", "localhost")
            port = os.getenv("DB_PORT", "5432")
            user = os.getenv("DB_USER", "postgres")
            password = os.getenv("DB_PASSWORD", "")

            # 사용자별 DB 이름
            db_name = f"kait_user_{user_id}"

            return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db_name}"

        elif strategy == "sharding":
            # 옵션 2: 샤딩 (해시 기반)
            shard_count = int(os.getenv("DB_SHARD_COUNT", "10"))
            shard_id = hash(user_id) % shard_count

            host = os.getenv(f"DB_SHARD_{shard_id}_HOST", "localhost")
            port = os.getenv(f"DB_SHARD_{shard_id}_PORT", "5432")
            user = os.getenv("DB_USER", "postgres")
            password = os.getenv("DB_PASSWORD", "")
            db_name = f"kait_shard_{shard_id}"

            return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db_name}"

        elif strategy == "schema":
            # 옵션 3: 스키마 격리
            host = os.getenv("DB_HOST", "localhost")
            port = os.getenv("DB_PORT", "5432")
            user = os.getenv("DB_USER", "postgres")
            password = os.getenv("DB_PASSWORD", "")
            db_name = os.getenv("DB_NAME", "kait_os_main_db")

            # 스키마 이름을 옵션으로 전달
            schema = f"user_{user_id}"
            return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db_name}?options=-csearch_path={schema}"

        else:
            raise ValueError(f"Unknown USER_DB_STRATEGY: {strategy}")

    async def get_engine(self, user_id: str) -> AsyncEngine:
        """
        사용자별 엔진 가져오기 (재사용 또는 생성)

        Args:
            user_id: 사용자 ID

        Returns:
            AsyncEngine: 사용자 전용 엔진
        """
        import time

        # 이미 존재하면 재사용
        if user_id in self._engines:
            self._engine_last_used[user_id] = time.time()
            self._stats["engines_reused"] += 1
            return self._engines[user_id]

        # 새로 생성 (락으로 보호)
        async with self._engine_locks[user_id]:
            # 더블 체크
            if user_id in self._engines:
                return self._engines[user_id]

            # 엔진 수 제한 체크
            if len(self._engines) >= self._max_engines:
                # 오래된 엔진 정리
                await self._cleanup_old_engines()

                # 여전히 초과하면 에러
                if len(self._engines) >= self._max_engines:
                    raise RuntimeError(f"Maximum engine limit reached: {self._max_engines}")

            # 새 엔진 생성
            db_url = self._get_user_database_url(user_id)

            # 사용자별 작은 연결 풀 사용
            engine = create_async_engine(
                db_url,
                poolclass=QueuePool,  # 또는 NullPool for 더 적은 메모리
                **self._base_config,
            )

            self._engines[user_id] = engine
            self._engine_last_used[user_id] = time.time()
            self._stats["engines_created"] += 1

            logger.info(f"[UserDatabaseManager] Created engine for user {user_id[:8]}...")

            return engine

    async def _cleanup_old_engines(self):
        """오래된 엔진 정리"""
        import time

        current_time = time.time()

        to_remove = []
        for user_id, last_used in self._engine_last_used.items():
            if current_time - last_used > self._engine_ttl:
                to_remove.append(user_id)

        for user_id in to_remove:
            await self.close_engine(user_id)
            self._stats["engines_cleaned"] += 1

        if to_remove:
            logger.info(f"[UserDatabaseManager] Cleaned {len(to_remove)} expired engines")

    async def close_engine(self, user_id: str):
        """
        엔진 종료

        Args:
            user_id: 사용자 ID
        """
        if user_id in self._engines:
            engine = self._engines[user_id]
            await engine.dispose()
            del self._engines[user_id]

            if user_id in self._engine_last_used:
                del self._engine_last_used[user_id]

            logger.debug(f"[UserDatabaseManager] Closed engine for user {user_id[:8]}...")

    @asynccontextmanager
    async def get_session(self, user_id: str):
        """
        사용자별 DB 세션 컨텍스트 매니저

        Args:
            user_id: 사용자 ID

        Yields:
            AsyncSession: DB 세션
        """
        engine = await self.get_engine(user_id)

        # 세션 팩토리 생성 (엔진별)
        async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        session = async_session()
        try:
            yield session
            await session.commit()
        except Exception:
            try:
                await session.rollback()
            except IllegalStateChangeError as exc:
                logger.warning("[UserDB] Rollback skipped (user=%s): %s", user_id[:8], exc)
                with suppress(Exception):
                    await session.invalidate()
            raise
        finally:
            try:
                await session.close()
            except IllegalStateChangeError as exc:
                logger.warning("[UserDB] Close failed (user=%s): %s", user_id[:8], exc)
                with suppress(Exception):
                    await session.invalidate()
                with suppress(Exception):
                    await session.close()

    async def close_all(self):
        """모든 엔진 종료"""
        logger.info(f"[UserDatabaseManager] Closing all {len(self._engines)} engines...")

        for user_id in list(self._engines.keys()):
            await self.close_engine(user_id)

        self._engines.clear()
        self._engine_locks.clear()
        self._engine_last_used.clear()

    def get_stats(self) -> dict[str, Any]:
        """통계 반환"""
        return {
            **self._stats,
            "active_engines": len(self._engines),
            "engine_ids": list(self._engines.keys())[:10],  # 처음 10개만
        }


# 싱글톤 인스턴스 (애플리케이션 생명주기 동안 유지)
_user_db_manager: UserDatabaseManager | None = None


def get_user_db_manager() -> UserDatabaseManager:
    """
    사용자 DB 매니저 싱글톤 가져오기

    Note: 매니저 자체는 싱글톤이지만, 각 사용자 연결은 격리됨
    """
    global _user_db_manager
    if _user_db_manager is None:
        _user_db_manager = UserDatabaseManager()
    return _user_db_manager


# FastAPI 의존성 주입용
async def get_user_db(user_id: str):
    """
    FastAPI 의존성: 사용자별 DB 세션

    Usage:
        @router.post("/api/endpoint")
        async def endpoint(
            db: AsyncSession = Depends(lambda: get_user_db(current_user.id))
        ):
            ...
    """
    manager = get_user_db_manager()
    async with manager.get_session(user_id) as session:
        yield session
