"""
Similarity Searcher - 벡터 유사도 검색

ChromaDB를 사용하여 유사한 AI Instance/ProcessorUnit을 검색합니다.

개선 (2024-12-19):
- Query Expansion으로 쿼리 변형 생성
- Reciprocal Rank Fusion (RRF)로 결과 병합
- Multi-query retrieval로 검색 품질 향상
"""

import asyncio
import json
import logging
import posixpath
import time
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability.latency import (
    record_latency_probe,
    resolve_latency_threshold_ms,
)
from kait_os_main.core.config import Config
from kait_os_main.core.corpus.utils.vfs_paths import coerce_vfs_path_with_kind, normalize_vfs_path, path_is_within_root
from kait_os_main.core.memory.embedding import VectorService
from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer
from kait_os_main.core.memory.retrievers.corpus_rerank import (
    rerank_candidates,
    resolve_rerank_settings,
    should_rerank,
)
from kait_os_main.core.memory.store.chroma_store import (
    get_corpus_store,
    get_graph_store,
    get_processor_store,
)
from kait_os_main.crud.corpus import crud_corpus

logger = logging.getLogger(__name__)


# ============================================================
# Query Expansion - 쿼리 변형 생성
# ============================================================

DOMAIN_SYNONYMS = {
    "tech": {
        "machine learning": ["ML", "statistical learning"],
        "deep learning": ["neural networks", "DNN"],
        "kubernetes": ["k8s", "container orchestration"],
        "docker": ["containerization", "containers"],
        "api": ["REST API", "web services"],
        "database": ["DB", "data store"],
    },
    "science": {
        "quantum": ["quantum mechanics", "quantum physics"],
        "genetics": ["genomics", "DNA"],
        "evolution": ["evolutionary biology", "natural selection"],
    },
    "business": {
        "market analysis": ["market research", "competitive intelligence"],
        "financial planning": ["financial management", "budgeting"],
        "product management": ["PM", "product development"],
    },
}


def expand_query(query: str, max_variations: int = 2) -> list[str]:
    """
    쿼리 확장 - 동의어/관련어로 쿼리 변형 생성

    Args:
        query: 원본 쿼리
        max_variations: 최대 변형 수

    Returns:
        [원본 쿼리] + [변형 쿼리들]
    """
    variations = [query]  # 원본 포함
    query_lower = query.lower()

    # 모든 도메인에서 동의어 검색
    for domain_syns in DOMAIN_SYNONYMS.values():
        for term, synonyms in domain_syns.items():
            if term in query_lower:
                for syn in synonyms[:1]:  # 동의어 1개만
                    variation = query_lower.replace(term, syn)
                    if variation != query_lower and variation not in variations:
                        variations.append(variation)
                        if len(variations) > max_variations:
                            return variations

    return variations


def reciprocal_rank_fusion(
    results_list: list[list[dict[str, Any]]], id_key: str = "id", k: int = 60
) -> list[dict[str, Any]]:
    """
    Reciprocal Rank Fusion (RRF) - 여러 검색 결과 통합

    Args:
        results_list: 검색 결과 리스트들 (각각 [{id, ...}, ...])
        id_key: ID 필드명
        k: RRF 상수 (기본 60)

    Returns:
        통합된 결과 리스트 (rrf_score 포함)
    """
    if not results_list:
        return []

    # ID별 점수 및 데이터 집계
    scores: dict[str, float] = defaultdict(float)
    data_map: dict[str, dict[str, Any]] = {}

    for results in results_list:
        for rank, item in enumerate(results):
            item_id = item.get(id_key)
            if not item_id:
                continue

            rrf_score = 1.0 / (k + rank + 1)
            scores[item_id] += rrf_score

            # 첫 번째 출현 데이터 보존
            if item_id not in data_map:
                data_map[item_id] = item.copy()

    # RRF 점수 추가 및 정렬
    fused_results = []
    for item_id, rrf_score in sorted(scores.items(), key=lambda x: x[1], reverse=True):
        result = data_map[item_id]
        result["rrf_score"] = round(rrf_score, 6)
        fused_results.append(result)

    return fused_results


def _resolve_kind_from_imprint_type(imprint_type: Any) -> str:
    normalized = str(imprint_type or "").strip().lower()
    if normalized == "memory":
        return "memory"
    if normalized in {"module", "knowledge"}:
        return "knowledge"
    return "other"


def _is_tag_node(node_type: Any) -> bool:
    return str(node_type or "").strip().lower() == "tag"


def _extract_vfs_path_from_imprint(imprint: Any) -> str:
    metadata = getattr(imprint, "imprint_metadata", None) or {}
    kind = _resolve_kind_from_imprint_type(getattr(imprint, "imprint_type", None))
    if isinstance(metadata, dict):
        for key in ("path", "vfs_path"):
            raw_path = metadata.get(key)
            if isinstance(raw_path, str) and raw_path.strip():
                return coerce_vfs_path_with_kind(raw_path, kind)

        folder = metadata.get("folder")
        name = getattr(imprint, "name", None)
        if isinstance(folder, str) and folder.strip() and name:
            normalized_folder = coerce_vfs_path_with_kind(folder, kind)
            return normalize_vfs_path(f"{normalized_folder.rstrip('/')}/{name}")

    name = getattr(imprint, "name", None) or "untitled"
    return normalize_vfs_path(f"/{kind}/{name}")


def _resolve_folder_from_path(path: str, kind: str) -> str:
    folder = posixpath.dirname(path)
    if folder in {"", "."}:
        return f"/{kind}"
    return normalize_vfs_path(folder)


class SimilaritySearcher:
    """
    벡터 유사도 기반 검색

    ChromaDB에서 쿼리와 유사한 임베딩을 검색하고,
    품질 점수를 고려하여 결과를 랭킹합니다.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.vector_service = VectorService()
        self.metrics_collector = MetricsCollector(db)
        self.quality_scorer = QualityScorer()

    async def search_graphs(
        self,
        query: str,
        user_id: UUID,
        top_k: int = 10,
        min_quality: float | None = None,
        tags: list[str] | None = None,
        include_quality_details: bool = False,
        use_query_expansion: bool = True,
    ) -> list[dict[str, Any]]:
        """
        유사한 AI Instance 검색

        개선: Multi-query retrieval + RRF

        Args:
            query: 검색 쿼리 텍스트
            user_id: 사용자 ID (자신의 그래프만 검색)
            top_k: 반환할 최대 결과 수
            min_quality: 최소 품질 점수 필터 (0.0 ~ 1.0)
            tags: 태그 필터 (하나라도 매칭되면 포함)
            include_quality_details: 품질 상세 정보 포함 여부
            use_query_expansion: 쿼리 확장 사용 여부

        Returns:
            검색 결과 리스트
        """
        try:
            graph_store = get_graph_store(Config.CHROMA_PERSIST_DIR)

            # 필터 조건 구성
            where_filter = {"user_id": str(user_id)}

            # Multi-query retrieval
            if use_query_expansion:
                queries = expand_query(query, max_variations=2)
            else:
                queries = [query]

            all_results_lists = []

            for q in queries:
                # embed_query 사용 (쿼리 전용 전처리)
                query_embedding = await self.vector_service.embed_query(q)

                results = await graph_store.search(
                    query_embedding=query_embedding,
                    n_results=top_k * 3 if use_query_expansion else top_k * 2,
                    where=where_filter,
                )

                if not results.get("ids"):
                    continue

                # 쿼리별 결과 처리
                query_results = []
                ids = results["ids"]
                distances = results["distances"]
                metadatas = results["metadatas"]

                for i, (id_, distance, metadata) in enumerate(zip(ids, distances, metadatas)):
                    if _is_tag_node(metadata.get("node_type")):
                        continue
                    similarity = max(0.0, min(1.0, 1.0 - distance))

                    # 태그 필터
                    if tags:
                        item_tags = metadata.get("tags", "").split(",")
                        if not any(t in item_tags for t in tags):
                            continue

                    # 품질 점수
                    quality_score = metadata.get("quality_score")
                    if quality_score is None and include_quality_details:
                        try:
                            metrics = await self.metrics_collector.collect_graph_metrics(
                                UUID(metadata.get("target_id", id_))
                            )
                            quality_score = self.quality_scorer.calculate_score(metrics)
                        except Exception:
                            quality_score = 0.5

                    # 품질 필터
                    if min_quality is not None:
                        effective_quality = quality_score if quality_score is not None else 0.5
                        if effective_quality < min_quality:
                            continue

                    # 최종 점수 (similarity 70% + quality 30%)
                    effective_quality = quality_score if quality_score is not None else 0.5
                    final_score = 0.7 * similarity + 0.3 * effective_quality

                    result = {
                        "id": metadata.get("target_id", id_),  # RRF용 ID
                        "ai_instance_id": metadata.get("target_id", id_),
                        "name": metadata.get("name", "Unknown"),
                        "description": metadata.get("description"),
                        "category": metadata.get("category"),
                        "tags": metadata.get("tags", "").split(",") if metadata.get("tags") else [],
                        "similarity": round(similarity, 4),
                        "quality_score": round(quality_score, 4) if quality_score is not None else None,
                        "final_score": round(final_score, 4),
                    }

                    if include_quality_details:
                        result["quality_details"] = {
                            "run_count": metadata.get("run_count"),
                            "success_rate": metadata.get("success_rate"),
                            "error_rate": metadata.get("error_rate"),
                            "avg_latency_ms": metadata.get("avg_latency_ms"),
                        }

                    query_results.append(result)

                # 점수로 정렬
                query_results.sort(key=lambda x: x["final_score"], reverse=True)
                all_results_lists.append(query_results)

            if not all_results_lists:
                return []

            # RRF로 결과 통합 (multi-query인 경우)
            if len(all_results_lists) > 1:
                fused_results = reciprocal_rank_fusion(all_results_lists, id_key="id")
                return fused_results[:top_k]
            else:
                return all_results_lists[0][:top_k]

        except Exception as e:
            logger.error(f"[SimilaritySearcher] Error searching graphs: {e}")
            raise

    async def search_processors(
        self, query: str, user_id: UUID, processor_type: str | None = None, top_k: int = 10
    ) -> list[dict[str, Any]]:
        """
        유사한 ProcessorUnit 검색

        Args:
            query: 검색 쿼리 텍스트
            user_id: 사용자 ID
            processor_type: 프로세서 타입 필터 ("llm", "utcp", "chain", plugin-defined")
            top_k: 반환할 최대 결과 수

        Returns:
            검색 결과 리스트
        """
        try:
            # embed_query 사용 (쿼리 전용 전처리)
            query_embedding = await self.vector_service.embed_query(query)

            # 2. ChromaDB 검색
            processor_store = get_processor_store(Config.CHROMA_PERSIST_DIR)

            # 필터 조건 (ChromaDB는 여러 조건일 때 $and 필요)
            filter_conditions = [{"user_id": str(user_id)}]
            if processor_type:
                filter_conditions.append({"processor_type": processor_type})

            if len(filter_conditions) == 1:
                where_filter = filter_conditions[0]
            else:
                where_filter = {"$and": filter_conditions}

            results = await processor_store.search(query_embedding=query_embedding, n_results=top_k, where=where_filter)

            if not results.get("ids"):
                return []

            # 3. 결과 처리
            search_results = []
            ids = results["ids"]
            distances = results["distances"]
            metadatas = results["metadatas"]

            for id_, distance, metadata in zip(ids, distances, metadatas):
                similarity = max(0.0, min(1.0, 1.0 - distance))

                search_results.append(
                    {
                        "processor_id": metadata.get("target_id", id_),
                        "name": metadata.get("name", "Unknown"),
                        "description": metadata.get("description"),
                        "processor_type": metadata.get("processor_type"),
                        "similarity": round(similarity, 4),
                    }
                )

            return search_results

        except Exception as e:
            logger.error(f"[SimilaritySearcher] Error searching processors: {e}")
            raise

    async def search_corpus(
        self,
        query: str,
        user_id: UUID,
        processor_id: UUID | None = None,
        processor_ids: list[UUID] | None = None,
        imprint_type: str | None = None,
        node_type: str | None = None,
        folder: str | None = None,
        top_k: int = 10,
        use_query_expansion: bool = True,
        include_full_content: bool = True,
        deduplicate_by_imprint: bool = True,
    ) -> list[dict[str, Any]]:
        """
        Corpus (NeuralImprint 지식 노드) 검색

        개선 (2024-12-20):
        - Multi-query retrieval + RRF
        - 블록 기반 검색 (Contextual Retrieval)
        - PostgreSQL에서 전체 content 조회
        - imprint_id 기준 중복 제거 옵션

        Args:
            query: 검색 쿼리 텍스트
            user_id: 사용자 ID
            processor_id: 특정 프로세서의 코퍼스만 검색 (선택)
            processor_ids: 명시적 프로세서 allowlist 안의 코퍼스만 검색 (선택, processor_id와 상호 배타적)
            imprint_type: 임프린트 타입 필터 ("module", "memory", "plan", "fact")
            node_type: 노드 타입 필터 ("concept", "fact", "procedure", "memory")
            folder: 폴더 경로 필터
            top_k: 반환할 최대 결과 수
            use_query_expansion: 쿼리 확장 사용 여부
            include_full_content: PostgreSQL에서 전체 content 조회 여부
            deduplicate_by_imprint: 같은 imprint의 여러 블록이 검색되면 최고 점수만 유지

        Returns:
            검색 결과 리스트
        """
        try:
            if processor_id is not None and processor_ids is not None:
                raise ValueError("processor_id and processor_ids are mutually exclusive")
            if processor_id is not None:
                processor_id = UUID(str(processor_id))

            normalized_processor_ids: list[UUID] | None = None
            if processor_ids is not None:
                normalized_processor_ids = list(
                    dict.fromkeys(UUID(str(item)) for item in processor_ids)
                )
                if not normalized_processor_ids:
                    return []

            allowed_processor_ids: set[str]
            if processor_id is not None:
                allowed_processor_ids = {str(processor_id)}
            elif normalized_processor_ids is not None:
                allowed_processor_ids = {str(item) for item in normalized_processor_ids}
            else:
                raise ValueError("processor_id or processor_ids is required for corpus search")

            corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

            # Early return: 빈 컬렉션이면 비싼 쿼리 임베딩 생성을 건너뜀
            total_count = await corpus_store.count()
            if total_count == 0:
                logger.info("CorpusFilter: Corpus collection is empty, skipping semantic search")
                return []

            # 필터 조건 구성 (ChromaDB는 여러 조건일 때 $and 필요)
            filter_conditions = [{"user_id": str(user_id)}]
            folder_root = normalize_vfs_path(folder) if folder else None
            if processor_id:
                filter_conditions.append({"processor_id": str(processor_id)})
            elif normalized_processor_ids is not None:
                filter_conditions.append(
                    {"processor_id": {"$in": [str(item) for item in normalized_processor_ids]}}
                )
            if imprint_type:
                filter_conditions.append({"imprint_type": imprint_type})
            if node_type:
                filter_conditions.append({"node_type": node_type})
            if folder_root and folder_root not in {"", "/"}:
                if self.db is None or not hasattr(self.db, "execute"):
                    if processor_id:
                        scoped_imprints = await crud_corpus.list_imprints(
                            db=self.db,
                            user_id=user_id,
                            processor_id=processor_id,
                        )
                    else:
                        scoped_imprints = []
                else:
                    if processor_id:
                        scoped_imprints = await crud_corpus.list_imprint_summaries(
                            db=self.db,
                            user_id=user_id,
                            processor_id=processor_id,
                        )
                    elif normalized_processor_ids is not None:
                        scoped_imprints = await crud_corpus.list_imprint_summaries_for_processors(
                            db=self.db,
                            user_id=user_id,
                            processor_ids=normalized_processor_ids,
                        )
                    else:
                        scoped_imprints = []

                allowed_imprint_ids = sorted(
                    str(imprint.imprint_id)
                    for imprint in scoped_imprints
                    if path_is_within_root(_extract_vfs_path_from_imprint(imprint), folder_root)
                )
                if not allowed_imprint_ids:
                    logger.info(
                        "[SimilaritySearcher] No corpus imprints matched folder root: %s",
                        folder_root,
                    )
                    return []

                if len(allowed_imprint_ids) == 1:
                    filter_conditions.append({"imprint_id": allowed_imprint_ids[0]})
                else:
                    filter_conditions.append({"imprint_id": {"$in": allowed_imprint_ids}})

            # 단일 조건이면 그대로, 여러 조건이면 $and로 감싸기
            if len(filter_conditions) == 1:
                where_filter = filter_conditions[0]
            else:
                where_filter = {"$and": filter_conditions}

            # Multi-query retrieval
            if use_query_expansion:
                queries = expand_query(query, max_variations=2)
            else:
                queries = [query]

            # 모든 쿼리 임베딩을 병렬로 생성 (캐싱 + 동시 실행)
            embed_started_at = time.perf_counter()
            query_embeddings = await asyncio.gather(*[self.vector_service.embed_query(q) for q in queries])
            record_latency_probe(
                logger,
                phase="corpus_semantic_embed_queries",
                operation="embed_query",
                duration_ms=(time.perf_counter() - embed_started_at) * 1000.0,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CORPUS_SEMANTIC_EMBED_WARNING_MS", 500.0
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CORPUS_SEMANTIC_EMBED_NOTICE_MS", 150.0
                ),
                extra_fields={"query_count": len(queries)},
            )

            all_results_lists = []

            # 블록 기반 검색이므로 더 많이 가져옴 (중복 제거 후 top_k 유지)
            n_results = top_k * 4 if deduplicate_by_imprint else top_k * 2

            # 확장 쿼리별 ChromaDB 조회는 서로 독립이므로 병렬로 실행한다.
            # gather는 입력 순서를 보존하므로 all_results_lists 순서(= RRF 입력 순서)는 순차 실행과 동일하다.
            vector_search_started_at = time.perf_counter()
            search_results = await asyncio.gather(
                *[
                    corpus_store.search(
                        query_embedding=query_embedding, n_results=n_results, where=where_filter
                    )
                    for query_embedding in query_embeddings
                ]
            )
            record_latency_probe(
                logger,
                phase="corpus_semantic_vector_search",
                operation="chroma_search",
                duration_ms=(time.perf_counter() - vector_search_started_at) * 1000.0,
                warning_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CORPUS_SEMANTIC_VECTOR_WARNING_MS", 500.0
                ),
                notice_threshold_ms=resolve_latency_threshold_ms(
                    "KAIT_CORPUS_SEMANTIC_VECTOR_NOTICE_MS", 150.0
                ),
                extra_fields={"query_count": len(queries)},
            )

            for results in search_results:

                # 디버깅: ChromaDB 응답 확인
                logger.info(
                    f"[SimilaritySearcher] ChromaDB response: "
                    f"ids={len(results.get('ids', []))}, "
                    f"documents={len(results.get('documents', []))}, "
                    f"distances={len(results.get('distances', []))}"
                )

                if not results.get("ids"):
                    continue

                # 결과 처리
                query_results = []
                ids = results["ids"]
                distances = results["distances"]
                metadatas = results["metadatas"]
                documents = results.get("documents", [])

                for i, (id_, distance, metadata) in enumerate(zip(ids, distances, metadatas)):
                    similarity = max(0.0, min(1.0, 1.0 - distance))

                    result_processor_id = metadata.get("processor_id")
                    if result_processor_id is None or str(result_processor_id) not in allowed_processor_ids:
                        continue

                    # 깊이 기반 가중치 (약화됨 - 유사도를 더 중시)
                    # 이전: depth가 낮을수록(상위 헤더) 가중치가 높았음 → 항상 문서 앞부분이 반환됨
                    # 개선: 유사도 90% + depth 10%로 변경
                    depth = metadata.get("depth", 3)
                    # depth 0-5 범위를 0.9-1.0으로 정규화 (depth가 높아도 페널티 약함)
                    depth_bonus = max(0.0, min(0.1, 0.1 - depth * 0.02))

                    final_score = similarity * 0.9 + similarity * depth_bonus

                    # imprint_id 추출 (블록 기반: metadata에 저장)
                    imprint_id = metadata.get("imprint_id") or metadata.get("target_id", id_)
                    # 블록 ID에서 imprint_id 추출 (형식: {imprint_id}_{anchor_id})
                    if "_" in str(id_) and not imprint_id:
                        imprint_id = str(id_).rsplit("_", 1)[0]

                    # header_path 파싱 (JSON 문자열 → 리스트)
                    header_path_raw = metadata.get("header_path", [])
                    if isinstance(header_path_raw, str):
                        try:
                            header_path = json.loads(header_path_raw)
                        except (json.JSONDecodeError, TypeError):
                            header_path = []
                    else:
                        header_path = header_path_raw if isinstance(header_path_raw, list) else []

                    result = {
                        "id": imprint_id,  # RRF용 ID (imprint 기준)
                        "block_id": id_,  # 실제 블록 ID
                        "imprint_id": imprint_id,
                        "anchor_id": metadata.get("anchor_id"),
                        "name": metadata.get("name") or metadata.get("document_name", "Unknown"),
                        "processor_id": metadata.get("processor_id"),
                        "imprint_type": metadata.get("imprint_type"),
                        "node_type": metadata.get("node_type"),
                        "path": metadata.get("path"),
                        "folder": metadata.get("folder"),
                        "header_path": header_path,
                        "depth": depth,
                        "similarity": round(similarity, 4),
                        "final_score": round(final_score, 4),
                    }

                    # 블록 텍스트 (ChromaDB의 document = raw_text)
                    if i < len(documents):
                        doc = documents[i]
                        if doc:
                            result["block_text"] = doc
                            # 스니펫은 블록 텍스트의 앞부분
                            result["snippet"] = doc[:300] + "..." if len(doc) > 300 else doc

                    query_results.append(result)

                # 점수로 정렬
                query_results.sort(key=lambda x: x["final_score"], reverse=True)
                all_results_lists.append(query_results)

            if not all_results_lists:
                return []

            # RRF로 결과 통합 (multi-query인 경우)
            if len(all_results_lists) > 1:
                fused_results = reciprocal_rank_fusion(all_results_lists, id_key="id")
            else:
                fused_results = all_results_lists[0]

            # imprint_id 기준 중복 제거 (가장 높은 점수 블록만 유지)
            if deduplicate_by_imprint:
                seen_imprints: set[str] = set()
                deduped_results = []
                for r in fused_results:
                    imprint_id = str(r.get("imprint_id", r.get("id")))
                    if imprint_id not in seen_imprints:
                        seen_imprints.add(imprint_id)
                        deduped_results.append(r)
                fused_results = deduped_results

            # 리랭크는 top_k로 자르기 전에 해야 한다. 정답이 후보 안 깊은 곳에 있을 때
            # 자른 뒤에는 되돌릴 수 없다(실측: 리랭크가 고친 케이스가 depth 8과 18이었다).
            # 게이트는 top-1과 2위의 점수 차이로 판단한다 — 차이가 크면 dense가 이미
            # 답을 낸 질의이므로 204ms를 써서 확인만 하게 된다.
            rerank_settings = resolve_rerank_settings()
            if should_rerank(fused_results, rerank_settings):
                rerank_started_at = time.perf_counter()
                fused_results = await rerank_candidates(query, fused_results, rerank_settings)
                record_latency_probe(
                    logger,
                    phase="corpus_semantic_rerank",
                    operation="listwise_rerank",
                    duration_ms=(time.perf_counter() - rerank_started_at) * 1000.0,
                    warning_threshold_ms=resolve_latency_threshold_ms(
                        "KAIT_CORPUS_RERANK_WARNING_MS", 1500.0
                    ),
                    notice_threshold_ms=resolve_latency_threshold_ms(
                        "KAIT_CORPUS_RERANK_NOTICE_MS", 400.0
                    ),
                    extra_fields={"candidates": min(len(fused_results), rerank_settings.depth)},
                )

            # top_k 적용
            final_results = fused_results[:top_k]

            # PostgreSQL에서 전체 content 조회
            if include_full_content and final_results:
                imprint_ids = []
                for r in final_results:
                    try:
                        iid = r.get("imprint_id")
                        if iid:
                            imprint_ids.append(UUID(str(iid)))
                    except (ValueError, TypeError):
                        continue

                if imprint_ids:
                    if processor_id is not None:
                        imprint_map = await crud_corpus.get_imprints_by_ids_scoped(
                            db=self.db,
                            user_id=user_id,
                            processor_id=processor_id,
                            imprint_ids=imprint_ids,
                        )
                    else:
                        imprint_map = await crud_corpus.get_imprints_by_ids_for_processors_scoped(
                            db=self.db,
                            user_id=user_id,
                            processor_ids=normalized_processor_ids or [],
                            imprint_ids=imprint_ids,
                        )

                    # 결과에 전체 content 추가
                    hydrated_results: list[dict[str, Any]] = []
                    for r in final_results:
                        try:
                            iid = UUID(str(r.get("imprint_id")))
                            imprint = imprint_map.get(iid)
                            if imprint:
                                if _is_tag_node(getattr(imprint, "node_type", None)):
                                    continue
                                path = _extract_vfs_path_from_imprint(imprint)
                                metadata = getattr(imprint, "imprint_metadata", {}) or {}
                                r["content"] = imprint.content
                                r["name"] = imprint.name  # DB의 정확한 이름
                                r["path"] = path
                                folder_value = metadata.get("folder") if isinstance(metadata, dict) else None
                                if isinstance(folder_value, str) and folder_value.strip():
                                    r["folder"] = normalize_vfs_path(folder_value)
                                else:
                                    r["folder"] = _resolve_folder_from_path(
                                        path,
                                        _resolve_kind_from_imprint_type(imprint.imprint_type),
                                    )
                                if not r.get("imprint_type"):
                                    r["imprint_type"] = imprint.imprint_type
                            hydrated_results.append(r)
                        except (ValueError, TypeError):
                            continue
                    final_results = hydrated_results

            return final_results

        except Exception as e:
            logger.error(f"[SimilaritySearcher] Error searching corpus: {e}")
            raise

    async def search_sessions(
        self, query: str, user_id: UUID, session_id: UUID | None = None, top_k: int = 10
    ) -> list[dict[str, Any]]:
        """
        Session Turn (대화 턴) 검색

        과거 대화에서 유사한 턴을 찾아 맥락을 파악합니다.

        Args:
            query: 검색 쿼리 텍스트
            user_id: 사용자 ID
            session_id: 특정 세션 내에서만 검색 (선택)
            top_k: 반환할 최대 결과 수

        Returns:
            검색 결과 리스트
        """
        # The Chroma ``kait_sessions`` collection was never populated (0
        # documents, no enqueue caller) and the indexed owner of session recall
        # is the ``session_turn_search_documents`` projection served by
        # PostgresFTSProvider. Delegate instead of reading an empty collection.
        from kait_os_main.core.rag_direct.providers.postgres_fts.provider import (
            PostgresFTSProvider,
        )

        provider = PostgresFTSProvider(self.db)
        turns = await provider.search_session_history(
            query=query,
            user_id=user_id,
            session_id=session_id,
            top_k=top_k,
        )

        search_results: list[dict[str, Any]] = []
        for turn in turns:
            metadata = turn.get("metadata") or {}
            content = turn.get("content") or []
            snippet = None
            if isinstance(content, list) and content and isinstance(content[0], dict):
                snippet = content[0].get("text")
            if isinstance(snippet, str) and len(snippet) > 500:
                snippet = snippet[:500] + "..."
            tools_used = metadata.get("tools_used") or []
            search_results.append(
                {
                    "turn_id": str(turn.get("message_id") or ""),
                    "session_id": turn.get("session_id"),
                    "turn_index": turn.get("message_order"),
                    "timestamp_start": turn.get("timestamp"),
                    "timestamp_end": metadata.get("last_message_timestamp"),
                    "tools_used": tools_used if isinstance(tools_used, list) else [],
                    "similarity": round(float(turn.get("score") or 0.0), 4),
                    "snippet": snippet,
                }
            )
        return search_results

    async def unified_search(
        self,
        query: str,
        user_id: UUID,
        domains: list[str] | None = None,
        filters: dict[str, dict[str, Any]] | None = None,
        top_k: int = 10,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        3-Domain 통합 검색

        여러 도메인(corpus, session, graph)에서 동시에 검색하여 결과를 병합합니다.

        Args:
            query: 검색 쿼리 텍스트
            user_id: 사용자 ID
            domains: 검색할 도메인 목록 (기본: ["corpus", "session", "graph"])
            filters: 도메인별 필터 조건
                예: {
                    "corpus": {"processor_id": UUID, "imprint_type": "module"},
                    "session": {"session_id": UUID},
                    "graph": {"tags": ["automation"], "min_quality": 0.7}
                }
            top_k: 도메인당 반환할 최대 결과 수

        Returns:
            도메인별 검색 결과 딕셔너리
            {
                "corpus": [...],
                "session": [...],
                "graph": [...],
                "meta": {"query": str, "domains_searched": [...], "total_results": int}
            }
        """
        if domains is None:
            domains = ["corpus", "session", "graph"]

        if filters is None:
            filters = {}

        results = {
            "corpus": [],
            "session": [],
            "graph": [],
            "meta": {"query": query, "domains_searched": domains, "total_results": 0},
        }

        try:
            # 병렬 검색을 위한 태스크 생성
            tasks = []

            if "corpus" in domains:
                corpus_filters = filters.get("corpus", {})
                tasks.append(self._search_corpus_unified(query, user_id, corpus_filters, top_k))
            else:
                tasks.append(self._empty_result())

            if "session" in domains:
                session_filters = filters.get("session", {})
                tasks.append(self._search_session_unified(query, user_id, session_filters, top_k))
            else:
                tasks.append(self._empty_result())

            if "graph" in domains:
                graph_filters = filters.get("graph", {})
                tasks.append(self._search_graph_unified(query, user_id, graph_filters, top_k))
            else:
                tasks.append(self._empty_result())

            # 병렬 실행
            import asyncio

            corpus_results, session_results, graph_results = await asyncio.gather(*tasks, return_exceptions=True)

            # 예외 처리
            if isinstance(corpus_results, Exception):
                logger.error(f"[UnifiedSearch] Corpus search error: {corpus_results}")
                corpus_results = []
            if isinstance(session_results, Exception):
                logger.error(f"[UnifiedSearch] Session search error: {session_results}")
                session_results = []
            if isinstance(graph_results, Exception):
                logger.error(f"[UnifiedSearch] Graph search error: {graph_results}")
                graph_results = []

            results["corpus"] = corpus_results
            results["session"] = session_results
            results["graph"] = graph_results
            results["meta"]["total_results"] = len(corpus_results) + len(session_results) + len(graph_results)

            return results

        except Exception as e:
            logger.error(f"[SimilaritySearcher] Error in unified_search: {e}")
            raise

    async def _empty_result(self) -> list[dict[str, Any]]:
        """빈 결과 반환 (스킵된 도메인용)"""
        return []

    async def _search_corpus_unified(
        self, query: str, user_id: UUID, filters: dict[str, Any], top_k: int
    ) -> list[dict[str, Any]]:
        """Corpus 도메인 내부 검색"""
        return await self.search_corpus(
            query=query,
            user_id=user_id,
            processor_id=filters.get("processor_id"),
            processor_ids=filters.get("processor_ids"),
            imprint_type=filters.get("imprint_type"),
            node_type=filters.get("node_type"),
            folder=filters.get("folder"),
            top_k=top_k,
        )

    async def _search_session_unified(
        self, query: str, user_id: UUID, filters: dict[str, Any], top_k: int
    ) -> list[dict[str, Any]]:
        """Session 도메인 내부 검색"""
        return await self.search_sessions(
            query=query, user_id=user_id, session_id=filters.get("session_id"), top_k=top_k
        )

    async def _search_graph_unified(
        self, query: str, user_id: UUID, filters: dict[str, Any], top_k: int
    ) -> list[dict[str, Any]]:
        """Graph 도메인 내부 검색"""
        return await self.search_graphs(
            query=query,
            user_id=user_id,
            top_k=top_k,
            min_quality=filters.get("min_quality"),
            tags=filters.get("tags"),
            include_quality_details=filters.get("include_quality_details", False),
        )
