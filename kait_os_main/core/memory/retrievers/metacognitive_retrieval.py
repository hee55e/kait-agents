"""
Metacognitive Retrieval System - 메타인지 기반 검색 시스템

메타인지 프레임워크 핵심 원칙 적용:
1. 불확실성 인식 (Uncertainty Awareness)
2. 의도 분류 (Intent Classification)
3. 자기 한계 인식 (Self-Limitation Awareness)

핵심 발견 (2024-12-19 벤치마크):
- 임베딩 모델(text-embedding-3)이 의미적 유사도를 이미 잘 포착함
- 키워드 기반 휴리스틱 재랭킹은 품질을 개선하지 못함
- 메타인지의 가치: 쿼리 분석, 전략 선택, 시스템 한계 인식

실용적 용도:
- 쿼리 의도 분류 -> 다른 시스템에서 활용 (예: 프롬프트 구성)
- 불확실성 감지 -> 사용자에게 명확화 요청
- 전략 선택 -> 향후 고급 검색 기능
"""

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class UncertaintyType(Enum):
    EPISTEMIC = "epistemic"
    AMBIGUITY = "ambiguity"
    VAGUENESS = "vagueness"
    ALEATORY = "aleatory"


class QueryIntent(Enum):
    FACTUAL = "factual"
    PROCEDURAL = "procedural"
    CONCEPTUAL = "conceptual"
    COMPARATIVE = "comparative"
    EXPLORATORY = "exploratory"


class RetrievalStrategy(Enum):
    PRECISE = "precise"
    SEMANTIC = "semantic"
    EXPLORATORY = "exploratory"


@dataclass
class QueryAnalysis:
    original_query: str
    intent: QueryIntent
    uncertainty_type: UncertaintyType
    confidence: float
    key_concepts: list[str]
    strategy: RetrievalStrategy


@dataclass
class MetacognitiveResult:
    id: str
    content: str
    similarity: float
    metadata: dict[str, Any]


INTENT_PATTERNS = {
    QueryIntent.PROCEDURAL: [r"how\s+(?:to|do|can|should)", r"(?:방법|절차|어떻게)"],
    QueryIntent.CONCEPTUAL: [r"what\s+is", r"why", r"(?:무엇|왜|설명|개념)"],
    QueryIntent.COMPARATIVE: [r"vs\.?", r"difference", r"(?:비교|차이)"],
    QueryIntent.FACTUAL: [r"who\s+(?:is|was)", r"when", r"(?:누가|언제|어디)"],
}

STOPWORDS = {
    "the",
    "a",
    "an",
    "is",
    "are",
    "was",
    "were",
    "what",
    "how",
    "why",
    "when",
    "where",
    "who",
    "to",
    "of",
    "and",
    "or",
    "in",
}


def analyze_query(query: str) -> QueryAnalysis:
    query_lower = query.lower()
    intent = QueryIntent.EXPLORATORY
    confidence = 0.5

    for qi, patterns in INTENT_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, query_lower):
                intent = qi
                confidence = 0.8
                break
        if intent != QueryIntent.EXPLORATORY:
            break

    uncertainty = UncertaintyType.EPISTEMIC
    if len(query.split()) <= 2:
        uncertainty = UncertaintyType.VAGUENESS
        confidence *= 0.7

    words = re.findall(r"\w+", query_lower)
    key_concepts = [w for w in words if w not in STOPWORDS and len(w) > 2]

    if confidence > 0.7 and intent == QueryIntent.FACTUAL:
        strategy = RetrievalStrategy.PRECISE
    elif uncertainty != UncertaintyType.EPISTEMIC:
        strategy = RetrievalStrategy.EXPLORATORY
    else:
        strategy = RetrievalStrategy.SEMANTIC

    return QueryAnalysis(
        original_query=query,
        intent=intent,
        uncertainty_type=uncertainty,
        confidence=confidence,
        key_concepts=key_concepts,
        strategy=strategy,
    )


async def metacognitive_search(
    query: str,
    vector_service,
    chroma_store,
    top_k: int = 10,
    debug: bool = False,
    precomputed_embedding: list[float] | None = None,
) -> dict[str, Any]:
    analysis = analyze_query(query)

    if precomputed_embedding is not None:
        query_embedding = precomputed_embedding
    else:
        query_embedding = await vector_service.embed_query(query)

    raw_results = await chroma_store.search(query_embedding=query_embedding, n_results=top_k)

    results = []
    if raw_results.get("ids"):
        for i, id_ in enumerate(raw_results["ids"]):
            distance = raw_results["distances"][i] if raw_results.get("distances") else 0
            similarity = max(0.0, min(1.0, 1.0 - distance))
            results.append(
                MetacognitiveResult(
                    id=id_,
                    content=raw_results["documents"][i][:500] if raw_results.get("documents") else "",
                    similarity=round(similarity, 4),
                    metadata=raw_results["metadatas"][i] if raw_results.get("metadatas") else {},
                )
            )

    return {
        "results": results,
        "analysis": analysis,
        "meta": {
            "query": query,
            "intent": analysis.intent.value,
            "strategy": analysis.strategy.value,
            "confidence": analysis.confidence,
            "key_concepts": analysis.key_concepts,
        },
    }


def get_clarification_prompt(analysis: QueryAnalysis) -> str | None:
    if analysis.confidence > 0.6:
        return None
    if analysis.uncertainty_type == UncertaintyType.AMBIGUITY:
        return f"'{analysis.original_query}'에서 어떤 의미를 찾고 계신가요?"
    if analysis.uncertainty_type == UncertaintyType.VAGUENESS:
        return "좀 더 구체적으로 말씀해 주시겠어요?"
    return None


def should_expand_search(analysis: QueryAnalysis) -> bool:
    return (
        analysis.strategy == RetrievalStrategy.EXPLORATORY
        or analysis.uncertainty_type != UncertaintyType.EPISTEMIC
        or analysis.confidence < 0.5
    )
