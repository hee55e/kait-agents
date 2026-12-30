# 파일명: db_models/corpus.py

import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class NeuralImprint(Base):
    """
    코퍼스 그래프의 노드 (지식 조각)

    embedding_status 상태:
    - 'raw': 텍스트만 존재 (⚪ Gray)
    - 'embedded': Vector 생성됨 (🟢 Green) - RAG 검색 가능
    - 'mined': LLM 분석 완료 (🟣 Purple) - 관계 엣지 생성됨
    """

    __tablename__ = "neural_imprints"

    imprint_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    processor_id = Column(
        UUIDType(), ForeignKey("processor_units.processor_id", ondelete="CASCADE"), nullable=False, index=True
    )

    # 기본 필드
    imprint_type = Column(String, nullable=False)  # 'module', 'memory', 'plan' 등
    name = Column(String, nullable=False)
    content = Column(String)
    imprint_metadata = Column(JSONType(), default=dict)
    is_on = Column(Boolean, nullable=False, default=False)
    context_projection = Column(String(20), nullable=False, default="index", server_default="index")

    # [NEW] 그래프 노드 타입 (시각화 분류용)
    node_type = Column(String, default="concept")  # concept, fact, procedure, memory

    # [NEW] 시각화용 좌표
    visual_x = Column(Float, nullable=True)
    visual_y = Column(Float, nullable=True)

    # [NEW] 임베딩 상태 추적
    embedding_status = Column(String, default="raw", nullable=False)  # raw, embedded, mined
    embedded_at = Column(DateTime, nullable=True)  # 임베딩 생성 시각
    vector_id = Column(String, nullable=True)  # Vector DB 참조 ID

    # [NEW] 임베딩 활성화 제어
    embed_enabled = Column(Boolean, default=True, nullable=False)  # 이 노드 임베딩 활성화 여부
    embed_inherited = Column(Boolean, default=True, nullable=False)  # 부모 설정 상속 여부 (False면 오버라이드)

    # 관계 정의
    user = relationship("User", back_populates="neural_imprints")
    processor = relationship("ProcessorUnit", back_populates="neural_imprints")

    # CorpusEdge 관계 (source/target 양방향)
    outgoing_edges = relationship(
        "CorpusEdge", foreign_keys="CorpusEdge.source_id", back_populates="source", cascade="all, delete-orphan"
    )
    incoming_edges = relationship(
        "CorpusEdge", foreign_keys="CorpusEdge.target_id", back_populates="target", cascade="all, delete-orphan"
    )


class CorpusRevisionEvent(Base):
    """Append-only corpus mutation/version evidence ledger.

    `NeuralImprint` remains the current-state/content SSOT. This ledger stores
    immutable before/after mutation facts and intentionally does not cascade on
    `imprint_id` so delete history survives imprint deletion.
    """

    __tablename__ = "corpus_revision_events"

    event_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    processor_id = Column(UUIDType(), nullable=False, index=True)
    imprint_id = Column(UUIDType(), nullable=False, index=True)

    operation = Column(String(40), nullable=False)
    source_surface = Column(String(40), nullable=False, default="tool", server_default="tool")
    actor_id = Column(UUIDType(), nullable=True)
    actor_type = Column(String(40), nullable=False, default="user", server_default="user")

    request_id = Column(String(255), nullable=True)
    correlation_id = Column(UUIDType(), nullable=True)
    bulk_operation_id = Column(UUIDType(), nullable=True)
    parent_event_id = Column(UUIDType(), nullable=True)

    before_version = Column(String(64), nullable=True)
    after_version = Column(String(64), nullable=True)
    before_content_hash = Column(String(64), nullable=True)
    after_content_hash = Column(String(64), nullable=True)
    version_alg = Column(String(40), nullable=False, default="sha256:c14n:v1", server_default="sha256:c14n:v1")

    unified_diff = Column(Text, nullable=True)
    field_diff = Column(JSONType(), nullable=True)
    changed_fields = Column(JSONType(), nullable=True)
    change_reason = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_corpus_revision_events_user_processor_imprint_created", "user_id", "processor_id", "imprint_id", "created_at"),
        Index("ix_corpus_revision_events_processor_created", "processor_id", "created_at"),
        Index("ix_corpus_revision_events_bulk_operation", "bulk_operation_id"),
        Index("ix_corpus_revision_events_request", "request_id"),
    )


class CorpusRevisionState(Base):
    """O(1) source-owned corpus freshness read model.

    This table is not content truth. It is a compact revision cursor maintained by
    corpus mutation/index write paths so ContextBuilder materialized projections
    can test freshness without scanning NeuralImprint/CorpusEdge rows.
    """

    __tablename__ = "corpus_revision_states"

    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    processor_id = Column(UUIDType(), primary_key=True)

    content_revision = Column(String(128), nullable=False, default="content:v1:0:init", server_default="content:v1:0:init")
    embedding_index_revision = Column(String(128), nullable=False, default="embedding:v1:0:init", server_default="embedding:v1:0:init")
    search_projection_revision = Column(String(128), nullable=False, default="search:v1:0:init", server_default="search:v1:0:init")

    content_event_count = Column(Integer, nullable=False, default=0, server_default="0")
    embedding_event_count = Column(Integer, nullable=False, default=0, server_default="0")
    search_event_count = Column(Integer, nullable=False, default=0, server_default="0")

    last_content_event_id = Column(UUIDType(), nullable=True)
    last_embedding_event_id = Column(UUIDType(), nullable=True)
    last_search_event_id = Column(UUIDType(), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_corpus_revision_states_user_processor", "user_id", "processor_id"),
    )


class CorpusProjectionWorkItem(Base):
    """Recoverable derived-projection work; never corpus content truth."""

    __tablename__ = "corpus_projection_work_items"

    work_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    processor_id = Column(UUIDType(), nullable=False, index=True)
    imprint_id = Column(UUIDType(), nullable=True, index=True)

    projection_type = Column(String(40), nullable=False, default="search", server_default="search")
    operation = Column(String(40), nullable=False)
    status = Column(String(20), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    payload = Column(JSONType(), nullable=True)
    last_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_corpus_projection_work_pending",
            "projection_type",
            "status",
            "created_at",
        ),
        Index(
            "ix_corpus_projection_work_scope",
            "user_id",
            "processor_id",
            "status",
        ),
    )


class CorpusEdge(Base):
    """
    코퍼스 그래프의 엣지 (지식 간 관계/시냅스)

    relation_type:
    - 'part_of': 폴더 구조 (구조적)
    - 'references': [[하이퍼링크]] (명시적)
    - 'related_to': 의미적 유사 (AI 추론)
    - 'contradicts': 모순 관계 (AI 추론)
    - 'requires': 선행 지식 (AI 추론)
    - 'supports': 지지 관계 (AI 추론)

    provenance:
    - 'manual': public/manual producer or conservative legacy fallback
    - 'wikilink': automatic [[wikilink]] extraction
    - 'hierarchy': automatic part_of/VFS hierarchy producer
    - 'mined': verified semantic mining producer
    """

    __tablename__ = "corpus_edges"

    edge_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # CASCADE: 프로세서/노드 삭제 시 연관 엣지 자동 삭제
    processor_id = Column(
        UUIDType(), ForeignKey("processor_units.processor_id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_id = Column(UUIDType(), ForeignKey("neural_imprints.imprint_id", ondelete="CASCADE"), nullable=False)
    target_id = Column(UUIDType(), ForeignKey("neural_imprints.imprint_id", ondelete="CASCADE"), nullable=False)

    relation_type = Column(String, nullable=False)  # part_of, references, related_to, contradicts, requires
    provenance = Column(String(20), nullable=False, default="manual", server_default="manual")
    weight = Column(Float, default=1.0)
    is_directed = Column(Boolean, default=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    processor = relationship("ProcessorUnit")
    source = relationship("NeuralImprint", foreign_keys=[source_id], back_populates="outgoing_edges")
    target = relationship("NeuralImprint", foreign_keys=[target_id], back_populates="incoming_edges")

    # [성능] 복합 인덱스 - 그래프 순회 최적화
    __table_args__ = (
        CheckConstraint(
            "provenance IN ('manual', 'wikilink', 'hierarchy', 'mined')",
            name="ck_corpus_edges_provenance",
        ),
        Index("ix_corpus_edges_source_target", "source_id", "target_id"),
        Index("ix_corpus_edges_processor", "processor_id"),
    )
