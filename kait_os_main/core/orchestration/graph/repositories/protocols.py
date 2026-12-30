# 파일명: core/orchestration/graph/repositories/protocols.py
"""
Repository Protocol Definitions

Python Protocol을 사용한 인터페이스 정의.
구현체는 이 인터페이스를 따르기만 하면 됨 (duck typing).
"""

from typing import Any, Protocol, runtime_checkable
from uuid import UUID


@runtime_checkable
class AIInstanceRepository(Protocol):
    """AI 인스턴스 저장소 인터페이스"""

    async def get(self, ai_instance_id: UUID) -> Any | None:
        """
        AI 인스턴스 조회

        Args:
            ai_instance_id: AI 인스턴스 ID

        Returns:
            AI 인스턴스 객체 또는 None
            반환 객체는 다음 속성을 가져야 함:
            - ai_instance_id: UUID
            - cognitive_pipeline: Dict (그래프 구조)
            - name: str
            - user_id: UUID
        """
        ...

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        """사용자의 모든 AI 인스턴스 조회"""
        ...


@runtime_checkable
class ProcessorRepository(Protocol):
    """프로세서 저장소 인터페이스"""

    async def get(self, processor_id: UUID) -> Any | None:
        """
        프로세서 조회

        Args:
            processor_id: 프로세서 ID

        Returns:
            ProcessorUnit 객체 또는 None
            반환 객체는 다음 속성을 가져야 함:
            - processor_id: UUID
            - name: str
            - processor_type: str
            - config: Dict
            - perception_config: Optional[Dict]
            - perception_pipeline: Optional[List[UUID]]
        """
        ...

    async def get_batch(self, processor_ids: list[UUID]) -> list[Any]:
        """
        여러 프로세서 배치 조회 (N+1 방지)

        Args:
            processor_ids: 프로세서 ID 리스트

        Returns:
            ProcessorUnit 리스트
        """
        ...

    async def list_by_user(self, user_id: UUID) -> list[Any]:
        """사용자의 모든 프로세서 조회"""
        ...


@runtime_checkable
class UserRepository(Protocol):
    """사용자 저장소 인터페이스"""

    async def get(self, user_id: UUID) -> Any | None:
        """
        사용자 조회

        Args:
            user_id: 사용자 ID

        Returns:
            User 객체 또는 None
        """
        ...

    async def get_by_email(self, email: str) -> Any | None:
        """이메일로 사용자 조회"""
        ...


@runtime_checkable
class FilterRepository(Protocol):
    """컨텍스트 필터 저장소 인터페이스"""

    async def list_all(self) -> list[Any]:
        """
        모든 필터 조회

        Returns:
            ContextFilter 리스트
            각 객체는 다음 속성을 가져야 함:
            - filter_id: UUID
            - filter_type: str
            - config: Optional[Dict]
        """
        ...

    async def get_batch(self, filter_ids: list[UUID]) -> list[Any]:
        """
        여러 필터 배치 조회

        Args:
            filter_ids: 필터 ID 리스트

        Returns:
            ContextFilter 리스트
        """
        ...

    async def get_by_type(self, filter_type: str) -> Any | None:
        """필터 타입으로 조회"""
        ...


@runtime_checkable
class CheckpointStore(Protocol):
    """
    체크포인트 저장소 인터페이스

    그래프 실행 상태를 저장하고 복원하여:
    - 장시간 실행 재개
    - Human-in-the-loop 인터럽트/재개
    - 디버깅 및 재실행
    """

    async def save(self, checkpoint_id: str, session_id: str, ai_instance_id: str, state: dict[str, Any]) -> None:
        """
        체크포인트 저장

        Args:
            checkpoint_id: 고유 체크포인트 ID
            session_id: 세션 ID
            ai_instance_id: AI 인스턴스 ID
            state: 저장할 상태 딕셔너리
        """
        ...

    async def load(self, checkpoint_id: str) -> dict[str, Any] | None:
        """
        체크포인트 로드

        Args:
            checkpoint_id: 체크포인트 ID

        Returns:
            저장된 상태 또는 None
        """
        ...

    async def delete(self, checkpoint_id: str) -> bool:
        """
        체크포인트 삭제

        Args:
            checkpoint_id: 체크포인트 ID

        Returns:
            삭제 성공 여부
        """
        ...

    async def list_by_session(self, session_id: str) -> list[dict[str, Any]]:
        """
        세션의 모든 체크포인트 조회

        Args:
            session_id: 세션 ID

        Returns:
            체크포인트 메타데이터 리스트
        """
        ...

    async def cleanup_expired(self, max_age_seconds: int = 86400) -> int:
        """
        만료된 체크포인트 정리

        Args:
            max_age_seconds: 최대 보관 시간 (기본 24시간)

        Returns:
            삭제된 체크포인트 수
        """
        ...


# Composite Repository for convenience
@runtime_checkable
class GraphRepository(Protocol):
    """
    그래프 로딩에 필요한 모든 Repository를 포함하는 Composite 인터페이스

    사용 예시:
        repo = SQLAlchemyGraphRepository(db)
        ai_instance = await repo.ai_instances.get(ai_instance_id)
        processors = await repo.processors.get_batch(processor_ids)
    """

    @property
    def ai_instances(self) -> AIInstanceRepository:
        """AI 인스턴스 Repository"""
        ...

    @property
    def processors(self) -> ProcessorRepository:
        """프로세서 Repository"""
        ...

    @property
    def users(self) -> UserRepository:
        """사용자 Repository"""
        ...

    @property
    def filters(self) -> FilterRepository:
        """필터 Repository"""
        ...
