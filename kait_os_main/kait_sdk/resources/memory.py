"""
Memory Resource

API wrapper for Memory System search and analytics.
"""

from uuid import UUID

from kait_os_main.kait_sdk.models import (
    CorpusSearchRequest,
    CorpusSearchResult,
    FailureSummary,
    GraphQualityStats,
    GraphSearchRequest,
    GraphSearchResult,
    MemorySystemStatus,
    ProcessorSearchRequest,
    ProcessorSearchResult,
    RecommendRequest,
    RecommendResult,
    SessionSearchRequest,
    SessionSearchResult,
    UnifiedSearchRequest,
    UnifiedSearchResponse,
)
from kait_os_main.kait_sdk.resources.base import BaseResource


class MemoryResource(BaseResource):
    """Memory System API operations."""

    async def status(self) -> MemorySystemStatus:
        response = await self._request("GET", "/api/v1/memory/status")
        return MemorySystemStatus(**response)

    async def search_graphs(self, request: GraphSearchRequest) -> list[GraphSearchResult]:
        response = await self._request(
            "POST",
            "/api/v1/memory/search/graphs",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return [GraphSearchResult(**item) for item in response]

    async def search_processors(self, request: ProcessorSearchRequest) -> list[ProcessorSearchResult]:
        response = await self._request(
            "POST",
            "/api/v1/memory/search/processors",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return [ProcessorSearchResult(**item) for item in response]

    async def search_corpus(self, request: CorpusSearchRequest) -> list[CorpusSearchResult]:
        response = await self._request(
            "POST",
            "/api/v1/memory/search/corpus",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return [CorpusSearchResult(**item) for item in response]

    async def search_sessions(self, request: SessionSearchRequest) -> list[SessionSearchResult]:
        response = await self._request(
            "POST",
            "/api/v1/memory/search/sessions",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return [SessionSearchResult(**item) for item in response]

    async def search_unified(self, request: UnifiedSearchRequest) -> UnifiedSearchResponse:
        response = await self._request(
            "POST",
            "/api/v1/memory/search/unified",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return UnifiedSearchResponse(**response)

    async def get_stats(self, ai_instance_id: UUID) -> GraphQualityStats:
        response = await self._request("GET", f"/api/v1/memory/stats/{ai_instance_id}")
        return GraphQualityStats(**response)

    async def get_failures(self, ai_instance_id: UUID) -> FailureSummary:
        response = await self._request("GET", f"/api/v1/memory/failures/{ai_instance_id}")
        return FailureSummary(**response)

    async def recommend(self, request: RecommendRequest) -> list[RecommendResult]:
        response = await self._request(
            "POST",
            "/api/v1/memory/recommend",
            json=request.model_dump(mode="json", exclude_none=True),
        )
        return [RecommendResult(**item) for item in response]
