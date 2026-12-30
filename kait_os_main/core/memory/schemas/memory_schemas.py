"""
Memory System 데이터 모델

임베딩 메타데이터, 검색 결과 등 정의
"""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EmbeddingLevel(str, Enum):
    """임베딩 계층 레벨"""

    GRAPH = "graph"  # AI Instance (전체 파이프라인)
    PROCESSOR = "processor"  # ProcessorUnit (개별 프로세서)
    RUN = "run"  # ExecutionState (실행 로그)
    CORPUS = "corpus"  # NeuralImprint (지식 노드)
    SESSION = "session"  # ChatMessage Turn (대화 기억)


class EmbeddingMetadata(BaseModel):
    """ChromaDB에 저장되는 임베딩 메타데이터"""

    # 식별
    level: EmbeddingLevel
    target_id: str  # UUID 문자열
    user_id: str  # 소유자 UUID

    # 기본 정보
    name: str
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None

    # ProcessorUnit 전용
    processor_type: str | None = None  # "llm", "utcp", "chain", plugin-defined

    # ExecutionState 전용
    ai_instance_id: str | None = None  # 실행한 AI Instance
    status: str | None = None  # "completed", "failed"

    # Corpus (NeuralImprint) 전용
    processor_id: str | None = None  # 소속 프로세서 ID
    imprint_type: str | None = None  # "module", "memory", "plan", "fact"
    node_type: str | None = None  # "concept", "fact", "procedure", "memory"
    folder: str | None = None  # 폴더 루트 경로 (해당 경로와 하위 경로 필터용)
    depth: int | None = None  # 헤더 깊이 (가중치용)

    # Session (ChatMessage Turn) 전용
    session_id: str | None = None  # 세션 ID
    turn_index: int | None = None  # 턴 인덱스
    timestamp_start: str | None = None  # 턴 시작 시각
    timestamp_end: str | None = None  # 턴 종료 시각
    tools_used: list[str] | None = None  # 사용된 도구 목록

    # 품질 메트릭 (Graph/Processor)
    quality_score: float | None = Field(None, ge=0.0, le=1.0)
    success_rate: float | None = Field(None, ge=0.0, le=1.0)
    error_rate: float | None = Field(None, ge=0.0, le=1.0)
    avg_latency_ms: float | None = None
    run_count: int | None = None

    # 시간 정보
    created_at: str | None = None
    updated_at: str | None = None

    def to_chroma_metadata(self) -> dict[str, Any]:
        """ChromaDB 호환 메타데이터로 변환 (None 제외)"""
        data = {
            "level": self.level.value,
            "target_id": self.target_id,
            "user_id": self.user_id,
            "name": self.name,
        }

        # 선택적 필드 (None이 아닌 것만)
        if self.description:
            data["description"] = self.description
        if self.category:
            data["category"] = self.category
        if self.tags:
            data["tags"] = ",".join(self.tags)  # ChromaDB는 리스트 미지원
        if self.processor_type:
            data["processor_type"] = self.processor_type
        if self.ai_instance_id:
            data["ai_instance_id"] = self.ai_instance_id
        if self.status:
            data["status"] = self.status
        if self.quality_score is not None:
            data["quality_score"] = self.quality_score
        if self.success_rate is not None:
            data["success_rate"] = self.success_rate
        if self.error_rate is not None:
            data["error_rate"] = self.error_rate
        if self.avg_latency_ms is not None:
            data["avg_latency_ms"] = self.avg_latency_ms
        if self.run_count is not None:
            data["run_count"] = self.run_count
        if self.created_at:
            data["created_at"] = self.created_at
        if self.updated_at:
            data["updated_at"] = self.updated_at

        # Corpus 전용 필드
        if self.processor_id:
            data["processor_id"] = self.processor_id
        if self.imprint_type:
            data["imprint_type"] = self.imprint_type
        if self.node_type:
            data["node_type"] = self.node_type
        if self.folder:
            data["folder"] = self.folder
        if self.depth is not None:
            data["depth"] = self.depth

        # Session 전용 필드
        if self.session_id:
            data["session_id"] = self.session_id
        if self.turn_index is not None:
            data["turn_index"] = self.turn_index
        if self.timestamp_start:
            data["timestamp_start"] = self.timestamp_start
        if self.timestamp_end:
            data["timestamp_end"] = self.timestamp_end
        if self.tools_used:
            data["tools_used"] = ",".join(self.tools_used)  # ChromaDB는 리스트 미지원

        return data


class SearchResult(BaseModel):
    """검색 결과"""

    target_id: str  # 원본 객체 ID
    level: EmbeddingLevel  # 임베딩 레벨
    similarity: float  # 유사도 (0~1)
    quality_score: float | None = None

    # 메타데이터
    name: str
    description: str | None = None
    category: str | None = None
    tags: list[str] | None = None

    # 랭킹 점수 (similarity * weight + quality_score * weight)
    final_score: float | None = None

    @classmethod
    def from_chroma_result(cls, id: str, distance: float, metadata: dict[str, Any]) -> "SearchResult":
        """ChromaDB 결과에서 생성"""
        # cosine distance → similarity (1 - distance)
        similarity = max(0.0, min(1.0, 1.0 - distance))

        # tags 문자열 → 리스트
        tags_str = metadata.get("tags", "")
        tags = tags_str.split(",") if tags_str else None

        return cls(
            target_id=metadata.get("target_id", id),
            level=EmbeddingLevel(metadata.get("level", "graph")),
            similarity=similarity,
            quality_score=metadata.get("quality_score"),
            name=metadata.get("name", "Unknown"),
            description=metadata.get("description"),
            category=metadata.get("category"),
            tags=tags,
        )


class IndexingResult(BaseModel):
    """인덱싱 작업 결과"""

    success: bool
    target_id: str
    level: EmbeddingLevel
    operation: str = "upsert"  # "upsert" | "delete"
    message: str | None = None
    error: str | None = None
