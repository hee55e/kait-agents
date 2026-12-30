"""
KAIT SDK Memory System Models
"""

from uuid import UUID
from pydantic import BaseModel, Field


class GraphSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="검색 쿼리")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")
    min_quality_score: float | None = Field(None, ge=0.0, le=1.0, description="최소 품질 점수")
    tags: list[str] | None = Field(None, description="태그 필터")
    include_quality_details: bool = Field(default=False, description="품질 상세 정보 포함")


class ProcessorSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="검색 쿼리")
    processor_type: str | None = Field(None, description="프로세서 타입 필터 (llm, utcp, chain, custom)")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class GraphSearchResult(BaseModel):
    ai_instance_id: str
    name: str
    description: str | None = None
    category: str | None = None
    tags: list[str] = []
    similarity: float
    quality_score: float | None = None
    final_score: float
    quality_details: dict | None = None


class ProcessorSearchResult(BaseModel):
    processor_id: str
    name: str
    description: str | None = None
    processor_type: str | None = None
    similarity: float


class CorpusSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="검색 쿼리")
    processor_id: UUID | None = Field(None, description="특정 프로세서의 코퍼스만 검색")
    imprint_type: str | None = Field(None, description="임프린트 타입 (module, memory, plan, fact)")
    node_type: str | None = Field(None, description="노드 타입 (concept, fact, procedure, memory)")
    folder: str | None = Field(None, description="폴더 루트 경로 필터 (해당 경로와 모든 하위 경로 포함)")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class CorpusSearchResult(BaseModel):
    imprint_id: str
    name: str
    processor_id: str | None = None
    imprint_type: str | None = None
    node_type: str | None = None
    folder: str | None = None
    depth: int = 1
    similarity: float
    final_score: float
    snippet: str | None = None


class SessionSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="검색 쿼리")
    session_id: UUID | None = Field(None, description="특정 세션 내에서만 검색")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class SessionSearchResult(BaseModel):
    turn_id: str
    session_id: str | None = None
    turn_index: int | None = None
    timestamp_start: str | None = None
    timestamp_end: str | None = None
    tools_used: list[str] = []
    similarity: float
    snippet: str | None = None


class UnifiedSearchFilters(BaseModel):
    corpus: dict | None = Field(
        None,
        description="코퍼스 필터 (processor_id 또는 processor_ids allowlist, imprint_type, node_type, folder)",
    )
    session: dict | None = Field(None, description="세션 필터 (session_id)")
    graph: dict | None = Field(None, description="그래프 필터 (tags, min_quality, include_quality_details)")


class UnifiedSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="검색 쿼리")
    domains: list[str] | None = Field(
        default=["corpus", "session", "graph"], description="검색할 도메인 목록 (corpus, session, graph)"
    )
    filters: UnifiedSearchFilters | None = Field(None, description="도메인별 필터")
    top_k: int = Field(default=10, ge=1, le=50, description="도메인당 반환할 최대 결과 수")


class UnifiedSearchMeta(BaseModel):
    query: str
    domains_searched: list[str]
    total_results: int


class UnifiedSearchResponse(BaseModel):
    corpus: list[CorpusSearchResult] = []
    session: list[SessionSearchResult] = []
    graph: list[GraphSearchResult] = []
    meta: UnifiedSearchMeta


class GraphQualityStats(BaseModel):
    ai_instance_id: str
    run_count: int
    success_rate: float
    error_rate: float
    avg_latency_ms: float
    quality_score: float
    confidence: str
    breakdown: dict | None = None


class MemorySystemStatus(BaseModel):
    enabled: bool
    chroma_persist_dir: str
    embedding_model: str
    collections: dict


class FailureSummary(BaseModel):
    ai_instance_id: str
    total_failures: int
    structural_count: int
    transient_count: int
    unknown_count: int
    dominant_type: str | None = None
    common_errors: list[dict] = []
    recommendation: str


class RecommendRequest(BaseModel):
    task_description: str = Field(..., min_length=1, description="수행할 작업 설명")
    target_type: str = Field(default="graph", description="graph 또는 processor")
    top_k: int = Field(default=5, ge=1, le=20, description="추천 개수")
    require_high_quality: bool = Field(default=True, description="고품질만 추천 (0.7+)")


class RecommendResult(BaseModel):
    target_id: str
    target_type: str
    name: str
    description: str | None = None
    quality_score: float
    confidence: str
    similarity: float
    recommendation_reason: str
