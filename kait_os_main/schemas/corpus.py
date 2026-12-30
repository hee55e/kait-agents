# 파일명: schemas/corpus.py

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_INDEX,
    ContextProjection,
    coerce_context_projection,
    normalize_context_projection,
)

# ============================================================================
# NeuralImprint (Node) Schemas
# ============================================================================


class NeuralImprintBase(BaseModel):
    imprint_type: str
    name: str
    content: str | None = None
    imprint_metadata: dict[str, Any] = {}
    context_projection: ContextProjection | None = None
    @model_validator(mode="before")
    @classmethod
    def _normalize_public_context_projection_input(cls, data):
        if isinstance(data, dict):
            source = dict(data)
            if "context_projection" in source:
                projection = coerce_context_projection(source.get("context_projection"))
                if projection is not None:
                    source["context_projection"] = projection
            return source
        return data

    @model_validator(mode="after")
    def _sync_context_projection(self):
        projection = normalize_context_projection(self.context_projection)
        self.context_projection = projection
        return self


class NeuralImprintCreate(NeuralImprintBase):
    processor_id: UUID | None = None  # URL 파라미터로 전달되므로 body에서는 선택적
    node_type: str | None = "concept"  # concept, fact, procedure, memory


class NeuralImprintUpdate(BaseModel):
    """업데이트용 스키마 - 모든 필드 선택적 (부분 업데이트 지원)"""

    name: str | None = None
    content: str | None = None
    imprint_type: str | None = None
    imprint_metadata: dict[str, Any] | None = None
    context_projection: ContextProjection | None = None
    node_type: str | None = None
    embed_enabled: bool | None = None
    embed_inherited: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_public_update_input(cls, data):
        if isinstance(data, dict):
            source = dict(data)
            if source.get("context_projection") is not None:
                projection = coerce_context_projection(source.get("context_projection"))
                if projection is not None:
                    source["context_projection"] = projection
            return source
        return data

    @model_validator(mode="after")
    def _sync_context_projection(self):
        if self.context_projection is not None:
            self.context_projection = normalize_context_projection(self.context_projection)
        return self


class NeuralImprint(NeuralImprintBase):
    imprint_id: UUID
    user_id: UUID
    processor_id: UUID

    # [NEW] 그래프 관련 필드
    node_type: str | None = "concept"
    visual_x: float | None = None
    visual_y: float | None = None
    embedding_status: str = "raw"  # raw, embedded, mined
    embedded_at: datetime | None = None
    vector_id: str | None = None

    # [NEW] 임베딩 활성화 제어
    embed_enabled: bool = True
    embed_inherited: bool = True

    model_config = ConfigDict(from_attributes=True)


class NodePositionUpdate(BaseModel):
    """노드 위치 업데이트 요청"""

    x: float
    y: float


class EmbedToggleRequest(BaseModel):
    """임베딩 활성화 토글 요청"""

    embed_enabled: bool
    cascade: bool = False  # True이면 자식 노드들도 적용


class EmbedStatsResponse(BaseModel):
    """임베딩 통계 응답"""

    total: int
    embedded: int
    pending: int  # raw 상태
    failed: int  # 현재는 0 (향후 확장)
    disabled: int  # embed_enabled=False


class CorpusAutoIndexRequest(BaseModel):
    """프로세서 단위 코퍼스 자동 인덱싱 온오프 요청."""

    enabled: bool


class CorpusAutoIndexResponse(BaseModel):
    """프로세서 단위 자동 인덱싱 스위치의 유효값.

    ``source``는 명시 저장값(``processor_config``)과 기본값(``default``)을 구분해
    UI가 "아직 안 건드림"과 "명시적으로 켬"을 혼동하지 않게 한다.
    """

    enabled: bool
    source: Literal["processor_config", "default"]
    default_enabled: bool


class CorpusEmbeddingModelInfo(BaseModel):
    """Embedding Direct manifest에서 안전하게 투영한 모델 정보."""

    id: str
    dimensions: int | None = None
    max_input_tokens: int | None = None
    supports: list[str] = Field(default_factory=list)


class CorpusEmbeddingProviderInfo(BaseModel):
    """등록된 embedding provider의 공개 catalog/readiness 정보."""

    id: str
    display_name: str
    description: str | None = None
    operational_status: str
    ready: bool
    readiness_reason: str | None = None
    models: list[CorpusEmbeddingModelInfo] = Field(default_factory=list)


class CorpusEmbeddingRuntimeResponse(BaseModel):
    """Corpus가 실제로 사용하는 process-wide embedding runtime의 읽기 전용 투영."""

    scope: Literal["process"] = "process"
    read_only: bool = True
    settings_source: Literal["process_config"] = "process_config"
    effective_source: Literal["process_config", "initialized_vector_service"]
    provider: str
    model: str
    dimensions: int | None = None
    batch_size: int
    memory_enabled: bool
    ready: bool
    readiness_reason: str | None = None
    providers: list[CorpusEmbeddingProviderInfo] = Field(default_factory=list)
    applies_to_new_embeddings: bool = True
    automatic_reindex: bool = False
    existing_vectors_migrated: bool = False


class RagScopeRuntime(BaseModel):
    """One RAG scope's vector layer, as it actually is right now.

    The fields are deliberately about observed state, not configuration: a gauge
    that renders intent instead of reality is the failure mode this exists to
    avoid. ``vector_count`` is what the collection holds, ``ready`` is whether
    the collection could be opened at all, and ``collection`` names the physical
    collection so the embedding-identity fingerprint is visible.
    """

    scope: Literal["corpus", "session", "repo"]
    axis: Literal["process", "ai", "user"]
    label: str
    collection: str
    write_enabled: bool
    search_enabled: bool
    vector_count: int = 0
    ready: bool = False
    readiness_reason: str | None = None
    # What this scope's vector layer is built over, so a reader can tell why two
    # scopes with the same provider have different counts.
    unit: str
    source_count: int | None = None
    source_detail: str | None = None
    # The identity this scope actually resolves to. Stated per row rather than once
    # for the whole response, because a scope can pin its own model: a single
    # response-level provider would then be a claim about the wrong scope.
    effective_provider: str | None = None
    effective_model: str | None = None
    effective_dimensions: int | None = None
    # True when this row's identity comes from a stored override rather than the
    # process-wide configuration. The surface needs the difference to show whether
    # a model was chosen here or merely inherited.
    identity_overridden: bool = False
    # Whether this row can be written from the processor the surface is looking at.
    # Not every scope is addressable from every processor: the session scope is
    # partitioned per AI instance, and a processor that belongs to no graph has no
    # instance to point at. The read still falls back to the global row, so the
    # state is visible; saying so is what keeps a switch from looking flippable
    # when the server would refuse it.
    editable: bool = True
    edit_blocked_reason: str | None = None


class RagScopesRuntimeResponse(BaseModel):
    """All RAG scopes in one read-only projection for the settings surface.

    One request rather than three, because the three rows are meant to be read
    together: a single scope reporting ``ready`` while another is empty is the
    comparison that matters, and three independent requests would show three
    snapshots taken at three different moments.
    """

    read_only: bool = True
    provider: str
    model: str
    dimensions: int | None = None
    ready: bool
    readiness_reason: str | None = None
    scopes: list[RagScopeRuntime] = Field(default_factory=list)


class RagScopeSettingUpdate(BaseModel):
    """A partial update to one RAG scope's settings.

    Every field is optional and ``None`` means "leave this alone", which is what
    makes a partial update safe: switching a scope off must not silently reset the
    model it was pinned to.

    ``clear_*`` flags exist because ``None`` cannot express "remove the override
    and inherit again" — the same distinction the store itself makes between
    ``NULL`` (inherit) and ``False`` (off). Without them, an override could be set
    but never removed from this surface.
    """

    write_enabled: bool | None = None
    search_enabled: bool | None = None
    embedding_provider: str | None = Field(default=None, max_length=64)
    embedding_model: str | None = Field(default=None, max_length=200)
    embedding_dimension: int | None = Field(default=None, gt=0)
    settings: dict[str, Any] | None = None

    clear_write_enabled: bool = False
    clear_search_enabled: bool = False
    clear_identity: bool = False
    clear_settings: bool = False

    @model_validator(mode="after")
    def _reject_contradiction(self):
        if self.clear_identity and (
            self.embedding_provider is not None
            or self.embedding_model is not None
            or self.embedding_dimension is not None
        ):
            raise ValueError(
                "clear_identity cannot be combined with an embedding identity field: "
                "one removes the override, the other sets it"
            )
        return self


class BulkMoveImprintsRequest(BaseModel):
    """여러 노드를 폴더 계층 내에서 이동합니다."""

    imprint_ids: list[UUID] = Field(..., min_length=1)
    target_folder_id: UUID | None = None


class BulkMoveImprintItem(BaseModel):
    """노드 이동 결과 상세"""

    imprint_id: UUID
    old_path: str | None = None
    new_path: str | None = None
    moved_descendants: int = 0


class BulkMoveImprintsResponse(BaseModel):
    """노드 이동 결과"""

    moved: int
    failed: int = 0
    items: list[BulkMoveImprintItem] = []


# ============================================================================
# CorpusEdge Schemas
# ============================================================================

RelationType = Literal[
    "part_of",  # 폴더 구조 (구조적)
    "references",  # [[하이퍼링크]] (명시적)
    "related_to",  # 의미적 유사 (AI 추론)
    "contradicts",  # 모순 관계 (AI 추론)
    "requires",  # 선행 지식 (AI 추론)
    "supports",  # 지지 관계 (AI 추론)
]

EdgeProvenance = Literal["manual", "wikilink", "hierarchy", "mined"]


class CorpusEdgeCreate(BaseModel):
    """엣지 생성 요청"""

    source_id: UUID
    target_id: UUID
    relation_type: str = Field(
        ..., description="관계 유형: part_of, references, related_to, contradicts, requires, supports"
    )
    provenance: EdgeProvenance = "manual"
    weight: float = Field(default=1.0, ge=0.0, le=1.0)
    is_directed: bool = False


class CorpusEdge(BaseModel):
    """엣지 응답"""

    edge_id: UUID
    processor_id: UUID
    source_id: UUID
    target_id: UUID
    relation_type: str
    provenance: EdgeProvenance
    weight: float
    is_directed: bool
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


# ============================================================================
# Graph Data Schemas (Visualization)
# ============================================================================


class GraphNode(BaseModel):
    """시각화용 노드 데이터"""

    id: str
    label: str
    type: str = "concept"
    status: str = "raw"  # raw, embedded, mined
    context_projection: ContextProjection = CONTEXT_PROJECTION_INDEX
    x: float | None = None
    y: float | None = None


class GraphEdge(BaseModel):
    """시각화용 엣지 데이터"""

    id: str
    source: str
    target: str
    type: str  # relation_type
    provenance: EdgeProvenance
    weight: float = 1.0
    directed: bool = False


class GraphData(BaseModel):
    """전체 그래프 데이터 (프론트엔드 시각화용)"""

    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []


# ============================================================================
# Corpus Revision Event Schemas
# ============================================================================


class CorpusMutationDiffContent(BaseModel):
    format: Literal["unified"] = "unified"
    patch: str
    truncated: bool = False
    before_hash: str | None = None
    after_hash: str | None = None


class CorpusMutationDiffEnvelope(BaseModel):
    schema_: str = Field(default="kait.corpus.mutation_diff.v1", alias="schema")
    apply_status: Literal["applied", "dry_run"]
    event_id: UUID | str | None = None
    bulk_operation_id: UUID | str | None = None
    parent_event_id: UUID | str | None = None
    imprint_id: UUID | str | None = None
    processor_id: UUID | str | None = None
    path: str | None = None
    operation: str
    before_version: str | None = None
    after_version: str | None = None
    version_alg: str = "sha256:c14n:v1"
    content: CorpusMutationDiffContent | None = None
    fields: dict[str, dict[str, Any]] = {}
    actor: dict[str, Any] = {}

    model_config = ConfigDict(populate_by_name=True)


class CorpusRevisionEvent(BaseModel):
    event_id: UUID
    user_id: UUID
    processor_id: UUID
    imprint_id: UUID
    operation: str
    source_surface: str
    actor_id: UUID | None = None
    actor_type: str = "user"
    request_id: str | None = None
    correlation_id: UUID | None = None
    bulk_operation_id: UUID | None = None
    parent_event_id: UUID | None = None
    before_version: str | None = None
    after_version: str | None = None
    before_content_hash: str | None = None
    after_content_hash: str | None = None
    version_alg: str = "sha256:c14n:v1"
    unified_diff: str | None = None
    field_diff: dict[str, Any] | None = None
    changed_fields: list[str] | None = None
    change_reason: str | None = None
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
