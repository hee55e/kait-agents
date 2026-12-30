from datetime import datetime
from enum import Enum
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_serializer


class CorpusScope(str, Enum):
    """
    3대 코퍼스 영역 정의 (The Trinity)
    """

    USER = "user"  # 사용자 정의 노트/데이터 (Private)
    SYSTEM = "system"  # AI 자율 로그/면역 체계 (Hidden/Shared)
    REGISTRY = "registry"  # 프로세서/툴 정의 (Static/Versioned)


class StorageType(str, Enum):
    """
    Hybrid Storage 전략을 위한 저장소 유형
    """

    DATABASE = "database"  # DB 컬럼에 직접 내용 저장 (Small Text/Metadata)
    FILE = "file"  # 로컬 파일 시스템 참조 (Large Content)
    URL = "url"  # 외부 웹/클라우드 리소스 참조


class CorpusNode(BaseModel):
    """
    KAIT 지식 그래프의 기본 단위 (Standard Node)
    """

    id: UUID = Field(default_factory=uuid4)
    scope: CorpusScope

    # [Isolation] 격리 및 소유권
    user_id: UUID | None = None  # 소유자 (User/System)
    processor_id: UUID | None = None  # 격리된 실행 컨텍스트 (특정 프로세서 전용 지식인 경우)

    # [Content] 내용 및 저장 방식
    name: str  # 노드 이름 (파일명/제목)
    description: str | None = None  # 요약/설명
    node_type: str = "general"  # concept, fact, log, tool, file ...

    storage_type: StorageType = StorageType.DATABASE
    content: str | None = None  # StorageType.DATABASE일 때 실제 텍스트
    reference: str | None = None  # StorageType.FILE/URL일 때 경로/URI

    # [Metadata]
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)

    # [Embedding]
    embedding_status: str = "raw"  # raw, embedded
    vector_id: str | None = None  # VectorDB ID

    @field_serializer("id", "user_id", "processor_id", "vector_id", when_used="json")
    def _serialize_uuid_fields(self, value: UUID | str | None):
        if isinstance(value, UUID):
            return str(value)
        return value

    @field_serializer("created_at", "updated_at", when_used="json")
    def _serialize_datetime_fields(self, value: datetime):
        return value.isoformat()


class ICorpusScopeHandler(Protocol):
    """
    각 Scope(User/System/Registry)가 구현해야 할 인터페이스
    """

    async def get_node(
        self,
        node_id: UUID,
        *,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
    ) -> CorpusNode | None:
        """DB-backed scopes must require and enforce user_id + processor_id."""
        ...

    async def search(
        self,
        query: str,
        user_id: UUID | None = None,
        processor_id: UUID | None = None,
        **kwargs,
    ) -> list[CorpusNode]:
        """DB-backed scopes must not perform an unscoped search."""
        ...

    async def add_node(self, node: CorpusNode) -> CorpusNode: ...
