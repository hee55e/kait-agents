# 파일명: core/orchestration/graph/repositories/__init__.py
"""
Graph Repository Interfaces

프레임워크화를 위한 Repository 패턴 인터페이스.
DB 없이 그래프 실행 테스트 가능, 다른 백엔드로 교체 가능.

사용 예시:
    # 프로덕션 (기존 방식 - DB 직접 전달)
    loader = GraphLoader(db=db_session)

    # 프로덕션 (Repository 사용)
    repo = SQLAlchemyGraphRepository(db_session)
    loader = GraphLoader(repository=repo)

    # 테스트 (InMemory)
    from .memory_impl import InMemoryGraphRepository, MockAIInstance
    repo = InMemoryGraphRepository()
    repo.ai_instances.add(MockAIInstance(...))
    loader = GraphLoader(repository=repo)
"""

from .memory_impl import (
    InMemoryAIInstanceRepository,
    InMemoryFilterRepository,
    InMemoryProcessorRepository,
    InMemoryUserRepository,
)
from .protocols import (
    AIInstanceRepository,
    FilterRepository,
    ProcessorRepository,
    UserRepository,
)
from .sqlalchemy_impl import (
    SQLAlchemyAIInstanceRepository,
    SQLAlchemyFilterRepository,
    SQLAlchemyProcessorRepository,
    SQLAlchemyUserRepository,
)

__all__ = [
    # Protocols (interfaces)
    "AIInstanceRepository",
    "ProcessorRepository",
    "UserRepository",
    "FilterRepository",
    # SQLAlchemy implementations (production)
    "SQLAlchemyAIInstanceRepository",
    "SQLAlchemyProcessorRepository",
    "SQLAlchemyUserRepository",
    "SQLAlchemyFilterRepository",
    # InMemory implementations (testing)
    "InMemoryAIInstanceRepository",
    "InMemoryProcessorRepository",
    "InMemoryUserRepository",
    "InMemoryFilterRepository",
]
