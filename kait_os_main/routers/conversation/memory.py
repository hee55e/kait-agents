# 파일명: routers/memory.py
"""
Memory System API - 유사도 검색 및 품질 통계

이 라우터는 Memory System의 검색 기능을 제공합니다.
MEMORY_ENABLED=true일 때만 의미있게 동작합니다.
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.config import Config
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


async def _list_user_processor_ids(db: AsyncSession, user_id: UUID) -> list[UUID]:
    """Build an explicit allowlist before user-scope Corpus vector search."""
    from kait_os_main.crud.ai import crud_cognitive_architecture

    processors = await crud_cognitive_architecture.list_processor_units(db, user_id)
    return [processor.processor_id for processor in processors if getattr(processor, "processor_id", None)]


# === Request/Response Schemas ===


class GraphSearchRequest(BaseModel):
    """그래프 검색 요청"""

    query: str = Field(..., min_length=1, description="검색 쿼리")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")
    min_quality_score: float | None = Field(None, ge=0.0, le=1.0, description="최소 품질 점수")
    tags: list[str] | None = Field(None, description="태그 필터")
    include_quality_details: bool = Field(default=False, description="품질 상세 정보 포함")


class ProcessorSearchRequest(BaseModel):
    """프로세서 검색 요청"""

    query: str = Field(..., min_length=1, description="검색 쿼리")
    processor_type: str | None = Field(None, description="프로세서 타입 필터 (llm, utcp, chain, custom)")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class GraphSearchResult(BaseModel):
    """그래프 검색 결과"""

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
    """프로세서 검색 결과"""

    processor_id: str
    name: str
    description: str | None = None
    processor_type: str | None = None
    similarity: float


# === Corpus & Session Schemas ===


class CorpusSearchRequest(BaseModel):
    """코퍼스(지식 노드) 검색 요청"""

    query: str = Field(..., min_length=1, description="검색 쿼리")
    processor_id: UUID | None = Field(None, description="특정 프로세서의 코퍼스만 검색")
    imprint_type: str | None = Field(None, description="임프린트 타입 (module, memory, plan, fact)")
    node_type: str | None = Field(None, description="노드 타입 (concept, fact, procedure, memory)")
    folder: str | None = Field(None, description="폴더 루트 경로 필터 (해당 경로와 모든 하위 경로 포함)")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class CorpusSearchResult(BaseModel):
    """코퍼스 검색 결과"""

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
    """세션(대화 기억) 검색 요청"""

    query: str = Field(..., min_length=1, description="검색 쿼리")
    session_id: UUID | None = Field(None, description="특정 세션 내에서만 검색")
    top_k: int = Field(default=10, ge=1, le=50, description="반환할 최대 결과 수")


class SessionSearchResult(BaseModel):
    """세션 검색 결과"""

    turn_id: str
    session_id: str | None = None
    turn_index: int | None = None
    timestamp_start: str | None = None
    timestamp_end: str | None = None
    tools_used: list[str] = []
    similarity: float
    snippet: str | None = None


# === Unified Search Schemas ===


class UnifiedSearchFilters(BaseModel):
    """통합 검색 필터"""

    corpus: dict | None = Field(
        None,
        description="코퍼스 필터 (processor_id 또는 processor_ids allowlist, imprint_type, node_type, folder)",
    )
    session: dict | None = Field(None, description="세션 필터 (session_id)")
    graph: dict | None = Field(None, description="그래프 필터 (tags, min_quality, include_quality_details)")


class UnifiedSearchRequest(BaseModel):
    """3-Domain 통합 검색 요청"""

    query: str = Field(..., min_length=1, description="검색 쿼리")
    domains: list[str] | None = Field(
        default=["corpus", "session", "graph"], description="검색할 도메인 목록 (corpus, session, graph)"
    )
    filters: UnifiedSearchFilters | None = Field(None, description="도메인별 필터")
    top_k: int = Field(default=10, ge=1, le=50, description="도메인당 반환할 최대 결과 수")


class UnifiedSearchMeta(BaseModel):
    """통합 검색 메타정보"""

    query: str
    domains_searched: list[str]
    total_results: int


class UnifiedSearchResponse(BaseModel):
    """3-Domain 통합 검색 응답"""

    corpus: list[CorpusSearchResult] = []
    session: list[SessionSearchResult] = []
    graph: list[GraphSearchResult] = []
    meta: UnifiedSearchMeta


class GraphQualityStats(BaseModel):
    """그래프 품질 통계"""

    ai_instance_id: str
    run_count: int
    success_rate: float
    error_rate: float
    avg_latency_ms: float
    quality_score: float
    confidence: str
    breakdown: dict | None = None


class MemorySystemStatus(BaseModel):
    """Memory System 상태"""

    enabled: bool
    chroma_persist_dir: str
    embedding_model: str
    collections: dict


# === API Endpoints ===


@router.get("/status", response_model=MemorySystemStatus)
async def get_memory_system_status(
    current_user: User = Depends(get_current_active_user),
):
    """
    Memory System 상태 조회

    Returns:
        시스템 활성화 상태 및 설정 정보
    """
    status = {
        "enabled": Config.MEMORY_ENABLED,
        "chroma_persist_dir": Config.CHROMA_PERSIST_DIR,
        "embedding_model": Config.EMBEDDING_MODEL,
        "collections": {},
    }

    if Config.MEMORY_ENABLED:
        try:
            from kait_os_main.core.memory.store.chroma_store import get_graph_store, get_processor_store, get_run_store

            graph_store = get_graph_store(Config.CHROMA_PERSIST_DIR)
            processor_store = get_processor_store(Config.CHROMA_PERSIST_DIR)
            run_store = get_run_store(Config.CHROMA_PERSIST_DIR)

            status["collections"] = {
                "graphs": await graph_store.count(),
                "processors": await processor_store.count(),
                "runs": await run_store.count(),
            }
        except Exception as e:
            logger.error(f"[Memory] Error getting collection counts: {e}")
            status["collections"] = {"error": str(e)}

    return status


@router.post("/search/graphs", response_model=list[GraphSearchResult])
async def search_similar_graphs(
    request: GraphSearchRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    유사한 AI Instance(그래프) 검색

    자연어 쿼리를 기반으로 사용자의 AI Instance 중 유사한 것을 검색합니다.
    품질 점수와 유사도를 조합한 최종 점수로 정렬됩니다.

    Example:
        {"query": "문서 요약해서 블로그로 만드는 파이프라인", "top_k": 5}
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory System이 비활성화되어 있습니다. MEMORY_ENABLED=true로 설정하세요.",
        )

    try:
        from kait_os_main.core.memory.retrievers import SimilaritySearcher

        searcher = SimilaritySearcher(db)
        results = await searcher.search_graphs(
            query=request.query,
            user_id=current_user.user_id,
            top_k=request.top_k,
            min_quality=request.min_quality_score,
            tags=request.tags,
            include_quality_details=request.include_quality_details,
        )

        return results

    except Exception as e:
        logger.error(f"[Memory] Error searching graphs: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"검색 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/search/processors", response_model=list[ProcessorSearchResult])
async def search_similar_processors(
    request: ProcessorSearchRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    유사한 ProcessorUnit 검색

    자연어 쿼리를 기반으로 사용자의 ProcessorUnit 중 유사한 것을 검색합니다.

    Example:
        {"query": "코드 리뷰하는 LLM 프로세서", "processor_type": "llm", "top_k": 5}
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory System이 비활성화되어 있습니다. MEMORY_ENABLED=true로 설정하세요.",
        )

    try:
        from kait_os_main.core.memory.retrievers import SimilaritySearcher

        searcher = SimilaritySearcher(db)
        results = await searcher.search_processors(
            query=request.query,
            user_id=current_user.user_id,
            processor_type=request.processor_type,
            top_k=request.top_k,
        )

        return results

    except Exception as e:
        logger.error(f"[Memory] Error searching processors: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"검색 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/search/corpus", response_model=list[CorpusSearchResult])
async def search_corpus(
    request: CorpusSearchRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    코퍼스(지식 노드) 검색

    NeuralImprint 지식 그래프에서 유사한 노드를 검색합니다.
    깊이(depth)에 따른 가중치가 적용됩니다 (상위 노드일수록 높은 점수).

    Example:
        {"query": "당뇨병 식단 관리", "imprint_type": "fact", "top_k": 10}
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory System이 비활성화되어 있습니다. MEMORY_ENABLED=true로 설정하세요.",
        )

    try:
        from kait_os_main.core.memory.retrievers import SimilaritySearcher

        searcher = SimilaritySearcher(db)
        processor_scope: dict[str, object]
        if request.processor_id is not None:
            processor_scope = {"processor_id": request.processor_id}
        else:
            processor_ids = await _list_user_processor_ids(db, current_user.user_id)
            if not processor_ids:
                return []
            processor_scope = {"processor_ids": processor_ids}

        results = await searcher.search_corpus(
            query=request.query,
            user_id=current_user.user_id,
            **processor_scope,
            imprint_type=request.imprint_type,
            node_type=request.node_type,
            folder=request.folder,
            top_k=request.top_k,
        )

        return results

    except Exception as e:
        logger.error(f"[Memory] Error searching corpus: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"검색 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/search/sessions", response_model=list[SessionSearchResult])
async def search_sessions(
    request: SessionSearchRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    세션(대화 기억) 검색

    과거 대화 턴에서 유사한 내용을 검색합니다.
    User-Assistant 쌍을 하나의 턴으로 그룹화하여 검색합니다.

    Example:
        {"query": "RAG 시스템 설계 관련 대화", "top_k": 10}
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory System이 비활성화되어 있습니다. MEMORY_ENABLED=true로 설정하세요.",
        )

    try:
        from kait_os_main.core.rag_direct.providers.postgres_fts.provider import (
            PostgresFTSProvider,
        )

        # The Chroma session collection was never written to (0 documents, no
        # enqueue caller) and the indexed owner is the turn-search projection.
        # Serve this endpoint from that owner so the surface keeps working.
        provider = PostgresFTSProvider(db)
        turns = await provider.search_session_history(
            query=request.query,
            user_id=current_user.user_id,
            session_id=request.session_id,
            top_k=request.top_k,
        )

        results = []
        for turn in turns:
            metadata = turn.get("metadata") or {}
            content = turn.get("content") or []
            snippet = None
            if isinstance(content, list) and content:
                first = content[0]
                if isinstance(first, dict):
                    snippet = first.get("text")
            if isinstance(snippet, str) and len(snippet) > 500:
                snippet = snippet[:500] + "..."
            tools_used = metadata.get("tools_used") or []
            results.append(
                SessionSearchResult(
                    turn_id=str(turn.get("message_id") or ""),
                    session_id=turn.get("session_id"),
                    turn_index=turn.get("message_order"),
                    timestamp_start=turn.get("timestamp"),
                    timestamp_end=metadata.get("last_message_timestamp"),
                    tools_used=tools_used if isinstance(tools_used, list) else [],
                    similarity=float(turn.get("score") or 0.0),
                    snippet=snippet,
                )
            )

        return results

    except Exception as e:
        logger.error(f"[Memory] Error searching sessions: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"검색 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/search/unified", response_model=UnifiedSearchResponse)
async def unified_search(
    request: UnifiedSearchRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """
    3-Domain 통합 검색

    Corpus(지식), Session(대화 기억), Graph(AI 설계) 세 도메인에서 동시에 검색합니다.
    각 도메인별로 병렬 검색 후 결과를 통합 반환합니다.

    Example:
        {
            "query": "고객 응대 자동화",
            "domains": ["corpus", "graph"],
            "filters": {
                "corpus": {"imprint_type": "module"},
                "graph": {"min_quality": 0.7}
            },
            "top_k": 5
        }

    Returns:
        도메인별 검색 결과와 메타정보
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory System이 비활성화되어 있습니다. MEMORY_ENABLED=true로 설정하세요.",
        )

    # 유효한 도메인 검증
    valid_domains = {"corpus", "session", "graph"}
    if request.domains:
        invalid = set(request.domains) - valid_domains
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"유효하지 않은 도메인: {invalid}. 허용: {valid_domains}",
            )

    try:
        from kait_os_main.core.memory.retrievers import SimilaritySearcher

        searcher = SimilaritySearcher(db)

        # 필터 변환
        filters = None
        if request.filters:
            filters = {
                "corpus": request.filters.corpus or {},
                "session": request.filters.session or {},
                "graph": request.filters.graph or {},
            }

        if "corpus" in (request.domains or ["corpus", "session", "graph"]):
            if filters is None:
                filters = {"corpus": {}, "session": {}, "graph": {}}
            corpus_filters = filters.setdefault("corpus", {})
            if not corpus_filters.get("processor_id") and not corpus_filters.get("processor_ids"):
                processor_ids = await _list_user_processor_ids(db, current_user.user_id)
                if not processor_ids:
                    corpus_filters["processor_ids"] = []
                else:
                    corpus_filters["processor_ids"] = processor_ids

        results = await searcher.unified_search(
            query=request.query,
            user_id=current_user.user_id,
            domains=request.domains,
            filters=filters,
            top_k=request.top_k,
        )

        return UnifiedSearchResponse(
            corpus=results.get("corpus", []),
            session=results.get("session", []),
            graph=results.get("graph", []),
            meta=UnifiedSearchMeta(
                query=results["meta"]["query"],
                domains_searched=results["meta"]["domains_searched"],
                total_results=results["meta"]["total_results"],
            ),
        )

    except Exception as e:
        logger.error(f"[Memory] Error in unified search: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"통합 검색 중 오류가 발생했습니다: {str(e)}"
        )


@router.get("/stats/{ai_instance_id}", response_model=GraphQualityStats)
async def get_graph_quality_stats(
    ai_instance_id: UUID, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    AI Instance 품질 통계 조회

    ExecutionState를 분석하여 성공률, 에러율, 지연시간 등의 품질 지표를 반환합니다.

    Returns:
        품질 점수 및 상세 분석
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Memory System이 비활성화되어 있습니다."
        )

    # 소유권 검증
    from kait_os_main.crud.ai import crud_cognitive_architecture

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI Instance를 찾을 수 없습니다.")
    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 AI Instance에 대한 접근 권한이 없습니다.")

    try:
        from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer

        collector = MetricsCollector(db)
        metrics = await collector.collect_graph_metrics(ai_instance_id)

        scorer = QualityScorer()
        explanation = scorer.explain_score(metrics)

        return GraphQualityStats(
            ai_instance_id=str(ai_instance_id),
            run_count=metrics.run_count,
            success_rate=round(metrics.success_rate, 4),
            error_rate=round(metrics.error_rate, 4),
            avg_latency_ms=round(metrics.avg_latency_ms, 2),
            quality_score=explanation["final_score"],
            confidence=explanation["confidence"],
            breakdown=explanation["breakdown"],
        )

    except Exception as e:
        logger.error(f"[Memory] Error getting quality stats: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"품질 통계 조회 중 오류가 발생했습니다: {str(e)}"
        )


class FailureSummary(BaseModel):
    """실패 분석 요약"""

    ai_instance_id: str
    total_failures: int
    structural_count: int
    transient_count: int
    unknown_count: int
    dominant_type: str | None = None
    common_errors: list[dict] = []
    recommendation: str


@router.get("/failures/{ai_instance_id}", response_model=FailureSummary)
async def get_failure_analysis(
    ai_instance_id: UUID, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    AI Instance 실패 패턴 분석

    최근 실패 기록을 분석하여 구조적 실패와 일시적 실패를 분류합니다.
    - 구조적 실패: 그래프/노드 구조 문제 (수정 필요)
    - 일시적 실패: 네트워크, API 문제 (재시도로 해결 가능)

    Returns:
        실패 요약 및 권장 조치
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Memory System이 비활성화되어 있습니다."
        )

    # 소유권 검증
    from kait_os_main.crud.ai import crud_cognitive_architecture

    ai_instance = await crud_cognitive_architecture.get_ai_instance(db, ai_instance_id)
    if not ai_instance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI Instance를 찾을 수 없습니다.")
    if ai_instance.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="이 AI Instance에 대한 접근 권한이 없습니다.")

    try:
        from kait_os_main.core.memory.quality import FailureClassifier

        classifier = FailureClassifier(db)
        summary = await classifier.get_failure_summary(ai_instance_id)

        # 권장 조치 생성
        if summary["total_failures"] == 0:
            recommendation = "실패 기록이 없습니다. 정상 작동 중입니다."
        elif summary["dominant_type"] == "structural":
            recommendation = "구조적 문제가 감지되었습니다. 그래프 구성이나 노드 설정을 검토하세요."
        elif summary["dominant_type"] == "transient":
            recommendation = "일시적 오류가 주로 발생합니다. 재시도 로직 추가 또는 API 상태를 확인하세요."
        else:
            recommendation = "실패 원인이 다양합니다. 개별 에러 메시지를 확인하세요."

        return FailureSummary(
            ai_instance_id=str(ai_instance_id),
            total_failures=summary["total_failures"],
            structural_count=summary["structural_count"],
            transient_count=summary["transient_count"],
            unknown_count=summary["unknown_count"],
            dominant_type=summary["dominant_type"],
            common_errors=summary["common_errors"],
            recommendation=recommendation,
        )

    except Exception as e:
        logger.error(f"[Memory] Error analyzing failures: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"실패 분석 중 오류가 발생했습니다: {str(e)}"
        )


# === Phase 1: Recommend API (피드백 루프 완성) ===


class RecommendRequest(BaseModel):
    """추천 요청"""

    task_description: str = Field(..., min_length=1, description="수행할 작업 설명")
    target_type: str = Field(default="graph", description="graph 또는 processor")
    top_k: int = Field(default=5, ge=1, le=20, description="추천 개수")
    require_high_quality: bool = Field(default=True, description="고품질만 추천 (0.7+)")


class RecommendResult(BaseModel):
    """추천 결과"""

    target_id: str
    target_type: str
    name: str
    description: str | None = None
    quality_score: float
    confidence: str
    similarity: float
    recommendation_reason: str


@router.post("/recommend", response_model=list[RecommendResult])
async def get_recommendations(
    request: RecommendRequest, current_user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_db)
):
    """
    작업 설명 기반 AI/Processor 추천 (Phase 1 피드백 루프)

    고품질 엔티티만 추천하며, 추천 이유를 설명합니다.
    품질 데이터를 기반으로 최적의 AI Instance나 ProcessorUnit을 추천합니다.

    Example:
        {"task_description": "고객 문의 자동 응대", "top_k": 3}

    Returns:
        품질 점수와 추천 이유가 포함된 추천 목록
    """
    if not Config.MEMORY_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Memory System이 비활성화되어 있습니다."
        )

    try:
        from kait_os_main.core.memory.retrievers import SimilaritySearcher

        searcher = SimilaritySearcher(db)

        # 품질 필터 (require_high_quality=True면 0.7, 아니면 0.0)
        min_quality = 0.7 if request.require_high_quality else 0.0

        if request.target_type == "graph":
            results = await searcher.search_graphs(
                query=request.task_description,
                user_id=current_user.user_id,
                top_k=request.top_k * 2,  # 필터링 여유분
                min_quality=min_quality,
                include_quality_details=True,
            )
        else:
            results = await searcher.search_processors(
                query=request.task_description, user_id=current_user.user_id, top_k=request.top_k * 2
            )

        # 추천 이유 생성 및 결과 조립
        recommendations = []
        for r in results[: request.top_k]:
            quality = r.get("quality_score") or r.get("final_score") or 0.5
            similarity = r.get("similarity", 0.0)
            details = r.get("quality_details", {})

            # 추천 이유 생성
            reasons = []
            if similarity >= 0.8:
                reasons.append(f"작업과 매우 유사 ({similarity:.0%})")
            elif similarity >= 0.6:
                reasons.append(f"작업과 유사 ({similarity:.0%})")
            elif similarity >= 0.4:
                reasons.append(f"관련성 있음 ({similarity:.0%})")

            if quality >= 0.8:
                reasons.append("높은 품질 점수")
            elif quality >= 0.7:
                reasons.append("안정적인 품질")

            run_count = details.get("run_count", 0)
            if run_count >= 20:
                reasons.append(f"충분한 실행 이력 ({run_count}회)")
            elif run_count >= 5:
                reasons.append(f"검증된 실행 이력 ({run_count}회)")

            success_rate = details.get("success_rate", 0)
            if success_rate >= 0.9:
                reasons.append(f"높은 성공률 ({success_rate:.0%})")
            elif success_rate >= 0.8:
                reasons.append(f"안정적인 성공률 ({success_rate:.0%})")

            # confidence 계산
            if run_count >= 20:
                confidence = "high"
            elif run_count >= 5:
                confidence = "medium"
            elif run_count > 0:
                confidence = "low"
            else:
                confidence = "none"

            recommendation = RecommendResult(
                target_id=r.get("ai_instance_id") or r.get("processor_id", "unknown"),
                target_type=request.target_type,
                name=r.get("name", "Unknown"),
                description=r.get("description"),
                quality_score=round(quality, 3),
                confidence=confidence,
                similarity=round(similarity, 3),
                recommendation_reason="; ".join(reasons) if reasons else "기본 추천",
            )
            recommendations.append(recommendation)

        return recommendations

    except Exception as e:
        logger.error(f"[Memory] Error getting recommendations: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"추천 조회 중 오류가 발생했습니다: {str(e)}"
        )
