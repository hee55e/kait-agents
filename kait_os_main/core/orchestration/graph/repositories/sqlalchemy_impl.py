# 파일명: core/orchestration/graph/repositories/sqlalchemy_impl.py
"""
SQLAlchemy Repository Implementations

기존 CRUD 함수를 래핑하여 Repository 인터페이스 구현.
프로덕션 환경에서 사용.
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession


class SQLAlchemyAIInstanceRepository:
    """SQLAlchemy 기반 AI 인스턴스 Repository"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, ai_instance_id: UUID) -> Any | None:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        return await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id=ai_instance_id)

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        return await crud_cognitive_architecture.list_ai_instances(self.db, user_id=user_id)


class SQLAlchemyProcessorRepository:
    """SQLAlchemy 기반 프로세서 Repository"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, processor_id: UUID) -> Any | None:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        return await crud_cognitive_architecture.get_processor_unit(self.db, processor_id=processor_id)

    async def get_batch(self, processor_ids: list[UUID]) -> list[Any]:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        return await crud_cognitive_architecture.get_processor_units_batch(self.db, processor_ids=processor_ids)

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        from kait_os_main.crud.ai import crud_cognitive_architecture

        return await crud_cognitive_architecture.list_processor_units(self.db, user_id=user_id)


class SQLAlchemyUserRepository:
    """SQLAlchemy 기반 사용자 Repository"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, user_id: UUID) -> Any | None:
        from kait_os_main.crud.auth import crud_user

        return await crud_user.get_user(self.db, user_id)

    async def get_by_email(self, email: str) -> Any | None:
        from kait_os_main.crud.auth import crud_user

        return await crud_user.get_user_by_email(self.db, email)


class SQLAlchemyFilterRepository:
    """SQLAlchemy 기반 필터 Repository"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_all(self) -> list[Any]:
        from kait_os_main.crud.ai import crud_context_filter

        return await crud_context_filter.list_filters(self.db)

    async def get_batch(self, filter_ids: list[UUID]) -> list[Any]:
        from kait_os_main.crud.ai import crud_context_filter

        return await crud_context_filter.get_filters_bulk(self.db, filter_ids)

    async def get_by_type(self, filter_type: str) -> Any | None:
        from kait_os_main.crud.ai import crud_context_filter

        return await crud_context_filter.get_filter_by_type(self.db, filter_type)


class SQLAlchemyGraphRepository:
    """
    Composite Repository - 모든 Repository를 포함

    사용 예시:
        repo = SQLAlchemyGraphRepository(db)
        loader = GraphLoader(repo)
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self._ai_instances = SQLAlchemyAIInstanceRepository(db)
        self._processors = SQLAlchemyProcessorRepository(db)
        self._users = SQLAlchemyUserRepository(db)
        self._filters = SQLAlchemyFilterRepository(db)

    @property
    def ai_instances(self) -> SQLAlchemyAIInstanceRepository:
        return self._ai_instances

    @property
    def processors(self) -> SQLAlchemyProcessorRepository:
        return self._processors

    @property
    def users(self) -> SQLAlchemyUserRepository:
        return self._users

    @property
    def filters(self) -> SQLAlchemyFilterRepository:
        return self._filters
