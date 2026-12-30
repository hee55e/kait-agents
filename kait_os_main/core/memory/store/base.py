"""
VectorStoreBase - 벡터 저장소 추상 인터페이스

원칙:
- 저장소 구현체 교체 가능하도록 추상화
- ChromaDB, Pinecone, Milvus 등 지원 가능
"""

from abc import ABC, abstractmethod
from typing import Any


class VectorStoreBase(ABC):
    """벡터 저장소 추상 베이스 클래스"""

    @abstractmethod
    async def add(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, Any]],
        documents: list[str] | None = None,
    ) -> None:
        """
        벡터 추가/업데이트

        Args:
            ids: 고유 ID 리스트
            embeddings: 임베딩 벡터 리스트
            metadatas: 메타데이터 리스트
            documents: 원본 텍스트 (선택)
        """
        pass

    @abstractmethod
    async def search(
        self,
        query_embedding: list[float],
        n_results: int = 10,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        벡터 유사도 검색

        Args:
            query_embedding: 쿼리 벡터
            n_results: 반환할 결과 수
            where: 메타데이터 필터
            where_document: 문서 내용 필터

        Returns:
            검색 결과 (ids, distances, metadatas, documents)
        """
        pass

    @abstractmethod
    async def delete(self, ids: list[str] | None = None, where: dict[str, Any] | None = None) -> None:
        """
        벡터 삭제

        Args:
            ids: 삭제할 ID 리스트
            where: 메타데이터 필터로 삭제
        """
        pass

    @abstractmethod
    async def get(self, ids: list[str]) -> dict[str, Any]:
        """
        ID로 벡터 조회

        Args:
            ids: 조회할 ID 리스트

        Returns:
            조회 결과 (ids, embeddings, metadatas, documents)
        """
        pass

    @abstractmethod
    async def count(self) -> int:
        """컬렉션의 총 벡터 수 반환"""
        pass

    @abstractmethod
    async def update_metadata(self, ids: list[str], metadatas: list[dict[str, Any]]) -> None:
        """
        메타데이터만 업데이트 (벡터 재생성 없이)

        Args:
            ids: 업데이트할 ID 리스트
            metadatas: 새 메타데이터 리스트
        """
        pass
