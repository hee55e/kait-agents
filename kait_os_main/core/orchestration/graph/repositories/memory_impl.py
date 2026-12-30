# 파일명: core/orchestration/graph/repositories/memory_impl.py
"""
InMemory Repository Implementations

테스트 및 로컬 개발용 메모리 기반 Repository.
DB 없이 그래프 실행 테스트 가능.

사용 예시:
    # 테스트 데이터 준비
    repo = InMemoryGraphRepository()
    repo.ai_instances.add(MockAIInstance(
        ai_instance_id=uuid4(),
        cognitive_pipeline={"nodes": {...}, "edges": [...]}
    ))
    repo.processors.add(MockProcessor(
        processor_id=uuid4(),
        name="test_processor",
        processor_type="llm"
    ))

    # 그래프 로더 실행
    loader = GraphLoader(repo)
    graph, processor_map, _ = await loader.load_graph(ai_instance_id)
"""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from kait_os_main.core.common.checkpoints.memory_store import InMemoryCheckpointStore

@dataclass
class MockAIInstance:
    """테스트용 AI 인스턴스"""

    ai_instance_id: UUID
    cognitive_pipeline: dict[str, Any]
    name: str = "Test AI"
    user_id: UUID = None
    description: str = ""
    triggers: list[dict] = field(default_factory=list)
    connectors: list[dict] = field(default_factory=list)


@dataclass
class MockProcessor:
    """테스트용 프로세서"""

    processor_id: UUID
    name: str
    processor_type: str
    config: dict[str, Any] = field(default_factory=dict)
    perception_config: dict[str, Any] = None
    perception_pipeline: list[UUID] = field(default_factory=list)
    user_id: UUID = None
    description: str = ""
    allowed_tools: list[str] = field(default_factory=list)


@dataclass
class MockUser:
    """테스트용 사용자"""

    user_id: UUID
    email: str
    username: str = "test_user"
    is_active: bool = True

    @property
    def id(self):
        """호환성을 위한 alias"""
        return self.user_id


@dataclass
class MockFilter:
    """테스트용 컨텍스트 필터"""

    filter_id: UUID
    filter_type: str
    config: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    description: str = ""


class InMemoryAIInstanceRepository:
    """메모리 기반 AI 인스턴스 Repository"""

    def __init__(self):
        self._store: dict[UUID, Any] = {}

    def add(self, instance: Any) -> None:
        """인스턴스 추가"""
        self._store[instance.ai_instance_id] = instance

    def clear(self) -> None:
        """모든 데이터 삭제"""
        self._store.clear()

    async def get(self, ai_instance_id: UUID) -> Any | None:
        return self._store.get(ai_instance_id)

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        return [inst for inst in self._store.values() if inst.user_id == user_id]


class InMemoryProcessorRepository:
    """메모리 기반 프로세서 Repository"""

    def __init__(self):
        self._store: dict[UUID, Any] = {}

    def add(self, processor: Any) -> None:
        """프로세서 추가"""
        self._store[processor.processor_id] = processor

    def clear(self) -> None:
        """모든 데이터 삭제"""
        self._store.clear()

    async def get(self, processor_id: UUID) -> Any | None:
        return self._store.get(processor_id)

    async def get_batch(self, processor_ids: list[UUID]) -> list[Any]:
        return [self._store[pid] for pid in processor_ids if pid in self._store]

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        return [proc for proc in self._store.values() if proc.user_id == user_id]


class InMemoryUserRepository:
    """메모리 기반 사용자 Repository"""

    def __init__(self):
        self._store: dict[UUID, Any] = {}
        self._email_index: dict[str, UUID] = {}

    def add(self, user: Any) -> None:
        """사용자 추가"""
        # user_id 우선, 없으면 id 사용 (호환성)
        uid = getattr(user, "user_id", None) or getattr(user, "id", None)
        if uid is None:
            raise ValueError("User must have user_id or id attribute")
        self._store[uid] = user
        if hasattr(user, "email") and user.email:
            self._email_index[user.email] = uid

    def clear(self) -> None:
        """모든 데이터 삭제"""
        self._store.clear()
        self._email_index.clear()

    async def get(self, user_id: UUID) -> Any | None:
        return self._store.get(user_id)

    async def get_by_email(self, email: str) -> Any | None:
        user_id = self._email_index.get(email)
        if user_id:
            return self._store.get(user_id)
        return None


class InMemoryFilterRepository:
    """메모리 기반 필터 Repository"""

    def __init__(self):
        self._store: dict[UUID, Any] = {}
        self._type_index: dict[str, UUID] = {}

    def add(self, filter_obj: Any) -> None:
        """필터 추가"""
        self._store[filter_obj.filter_id] = filter_obj
        if hasattr(filter_obj, "filter_type") and filter_obj.filter_type:
            self._type_index[filter_obj.filter_type] = filter_obj.filter_id

    def clear(self) -> None:
        """모든 데이터 삭제"""
        self._store.clear()
        self._type_index.clear()

    async def list_all(self) -> list[Any]:
        return list(self._store.values())

    async def get_batch(self, filter_ids: list[UUID]) -> list[Any]:
        return [self._store[fid] for fid in filter_ids if fid in self._store]

    async def get_by_type(self, filter_type: str) -> Any | None:
        filter_id = self._type_index.get(filter_type)
        if filter_id:
            return self._store.get(filter_id)
        return None


class InMemoryGraphRepository:
    """
    Composite Repository - 테스트용 메모리 기반

    사용 예시:
        repo = InMemoryGraphRepository()

        # 테스트 데이터 설정
        repo.ai_instances.add(MockAIInstance(...))
        repo.processors.add(MockProcessor(...))

        # 그래프 로더에서 사용
        loader = GraphLoader(repo)
    """

    def __init__(self):
        self._ai_instances = InMemoryAIInstanceRepository()
        self._processors = InMemoryProcessorRepository()
        self._users = InMemoryUserRepository()
        self._filters = InMemoryFilterRepository()

    @property
    def ai_instances(self) -> InMemoryAIInstanceRepository:
        return self._ai_instances

    @property
    def processors(self) -> InMemoryProcessorRepository:
        return self._processors

    @property
    def users(self) -> InMemoryUserRepository:
        return self._users

    @property
    def filters(self) -> InMemoryFilterRepository:
        return self._filters

    def clear_all(self) -> None:
        """모든 Repository 데이터 삭제"""
        self._ai_instances.clear()
        self._processors.clear()
        self._users.clear()
        self._filters.clear()
