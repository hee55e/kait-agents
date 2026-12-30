"""
DirectRAG - Unified RAG Interface

Provides a consistent interface across all RAG providers,
hiding provider-specific differences behind a unified abstraction.

Key method: get_context() - returns context text regardless of provider mode.

Usage:
    from kait_os_main.core.rag_direct import DirectRAG

    # Gemini (LLM_TOOL mode)
    rag = DirectRAG(provider="gemini", api_key="...")
    context = await rag.get_context("휴가 정책", store_ids=["store-123"])

    # PostgresFTS (MANUAL mode)
    rag = DirectRAG(provider="postgres_fts", db=session)
    context = await rag.get_context("지난 미팅 내용", store_ids=[user_id])
"""

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .base import (
    BaseRAGProvider,
    ChunkingConfig,
    RAGDocument,
    RAGMode,
    RAGResult,
    RAGStore,
)

logger = logging.getLogger(__name__)


class DirectRAG:
    """
    통합 RAG 인터페이스 (DirectLLM 패턴)

    Provider 차이를 삼키고 동일한 인터페이스 제공.
    핵심 가치: get_context()로 Provider 무관하게 컨텍스트 텍스트 반환.
    """

    def __init__(self, provider: str, api_key: str = None, db: AsyncSession = None, **config):
        """
        DirectRAG 초기화

        Args:
            provider: RAG 제공자 (gemini, postgres_fts 등)
            api_key: API 키 (외부 서비스용)
            db: AsyncSession (PostgresFTS용)
            **config: 추가 설정
        """
        self.provider_name = provider.lower()
        self.api_key = api_key
        self.db = db
        self.config = config

        # 제공자 인스턴스 생성
        self._provider = self._create_provider()

    def _create_provider(self) -> BaseRAGProvider:
        """Provider 팩토리"""
        from inspect import signature

        from .providers import create_rag_provider, get_rag_provider_class

        provider_class = get_rag_provider_class(self.provider_name)
        init_params = signature(provider_class.__init__).parameters

        if "db" in init_params and not self.db:
            raise ValueError(
                "This RAG provider requires 'db'. Use: DirectRAG(provider='postgres_fts', db=session)"
            )

        return create_rag_provider(
            self.provider_name,
            api_key=self.api_key,
            db=self.db,
            **self.config,
        )

    # ===== 핵심 동일 추상화 =====

    async def get_context(self, query: str, store_ids: str | list[str] = None, top_k: int = 5, **kwargs) -> str:
        """
        Provider 차이를 숨기고 컨텍스트 텍스트만 반환

        이것이 DirectRAG의 핵심 가치!
        - RAGFilter는 이 메서드만 호출하면 됨
        - Provider가 Gemini든 PostgresFTS든 신경쓸 필요 없음

        Args:
            query: 검색 쿼리
            store_ids: RAG Store ID(s) 또는 user_id (PostgresFTS)
            top_k: 반환할 결과 수
            **kwargs: Provider별 추가 옵션

        Returns:
            컨텍스트에 주입할 텍스트 (빈 문자열 가능)
        """
        if store_ids is None:
            store_ids = []
        elif isinstance(store_ids, str):
            store_ids = [store_ids]

        try:
            # LLM_TOOL 모드 (Gemini 등): answer generation 시도
            if self._provider.mode == RAGMode.LLM_TOOL and self._provider.supports_answer_generation:
                result = await self._provider.search_with_generation(
                    store_ids=store_ids, query=query, top_k=top_k, **kwargs
                )
                if result.answer:
                    return result.answer

            # MANUAL 모드 또는 answer 없음: chunks 사용
            result = await self._provider.search(store_ids=store_ids, query=query, top_k=top_k, **kwargs)
            return result.get_context_text(top_k)

        except Exception as e:
            logger.error(f"[DirectRAG] get_context failed: {e}")
            return ""

    async def search(self, store_ids: str | list[str], query: str, top_k: int = 5, **kwargs) -> RAGResult:
        """
        검색 결과 원본 반환 (고급 사용자용)

        get_context()와 달리 RAGResult 전체를 반환.
        chunks, answer, tool_config 등 상세 정보 필요시 사용.
        """
        if isinstance(store_ids, str):
            store_ids = [store_ids]

        return await self._provider.search(store_ids, query, top_k, **kwargs)

    async def search_with_generation(
        self, store_ids: str | list[str], query: str, model: str = None, top_k: int = 5, **kwargs
    ) -> RAGResult:
        """검색 + 답변 생성 (지원하는 Provider만)"""
        if isinstance(store_ids, str):
            store_ids = [store_ids]

        return await self._provider.search_with_generation(
            store_ids=store_ids, query=query, model=model or self.config.get("model"), top_k=top_k, **kwargs
        )

    # ===== Store 관리 =====

    async def create_store(self, name: str, metadata: dict[str, Any] | None = None, **kwargs) -> RAGStore:
        """새 RAG Store 생성"""
        return await self._provider.create_store(name, metadata, **kwargs)

    async def get_store(self, store_id: str) -> RAGStore | None:
        """Store 조회"""
        return await self._provider.get_store(store_id)

    async def list_stores(self) -> list[RAGStore]:
        """모든 Store 목록"""
        return await self._provider.list_stores()

    async def delete_store(self, store_id: str, force: bool = False) -> bool:
        """Store 삭제"""
        return await self._provider.delete_store(store_id, force)

    # ===== Document 관리 =====

    async def upload_document(
        self,
        store_id: str,
        content: str | bytes,
        filename: str,
        content_type: str = "text/plain",
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """문서 업로드 및 인덱싱"""
        return await self._provider.upload_document(
            store_id=store_id,
            content=content,
            filename=filename,
            content_type=content_type,
            metadata=metadata,
            chunking_config=chunking_config,
        )

    async def list_documents(self, store_id: str) -> list[RAGDocument]:
        """Store 내 문서 목록"""
        return await self._provider.list_documents(store_id)

    async def delete_document(self, store_id: str, document_id: str) -> bool:
        """문서 삭제"""
        return await self._provider.delete_document(store_id, document_id)

    # ===== 유틸리티 =====

    @property
    def provider(self) -> BaseRAGProvider:
        """내부 Provider 인스턴스 접근"""
        return self._provider

    @property
    def mode(self) -> RAGMode:
        """Provider의 RAG 모드"""
        return self._provider.mode

    @property
    def supports_answer_generation(self) -> bool:
        """답변 생성 지원 여부"""
        return self._provider.supports_answer_generation

    @property
    def supports_metadata_filter(self) -> bool:
        """메타데이터 필터 지원 여부"""
        return self._provider.supports_metadata_filter

    def get_tool_spec(self, store_ids: str | list[str]) -> dict[str, Any]:
        """LLM Tool 스펙 반환 (LLM_TOOL 모드용)"""
        return self._provider.get_tool_spec(store_ids)

    @staticmethod
    def list_providers() -> list[str]:
        """사용 가능한 Provider 목록"""
        from .providers import list_rag_providers

        return list_rag_providers()

    @staticmethod
    def parse_store_ref(full_id: str) -> tuple[str, str]:
        """
        Store ID 파싱: 'provider:store_id' → (provider, store_id)

        Examples:
            'gemini:fileSearchStores/abc' → ('gemini', 'fileSearchStores/abc')
            'fileSearchStores/abc' → ('gemini', 'fileSearchStores/abc')  # 기본값
        """
        if ":" in full_id:
            provider, store_id = full_id.split(":", 1)
            return provider, store_id
        return "gemini", full_id  # 기본 Provider

    async def close(self):
        """리소스 정리"""
        if hasattr(self._provider, "close"):
            await self._provider.close()
