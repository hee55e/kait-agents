"""Corpus local-search projection model.

This table is a derived read model for free local PostgreSQL FTS/trigram
corpus discovery. It is not corpus truth; durable corpus state remains owned by
NeuralImprint/CorpusEdge and revision events.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class CorpusSearchDocument(Base):
    """Searchable document derived from one NeuralImprint."""

    __tablename__ = "corpus_search_documents"

    document_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    document_key = Column(String(512), nullable=False)

    user_id = Column(UUIDType(), nullable=False, index=True)
    processor_id = Column(UUIDType(), nullable=False, index=True)
    imprint_id = Column(UUIDType(), nullable=False, index=True)

    path = Column(String(2048), nullable=False)
    folder = Column(String(2048), nullable=False)
    name = Column(String(512), nullable=False)
    kind = Column(String(40), nullable=False)
    imprint_type = Column(String(80), nullable=False)
    node_type = Column(String(80), nullable=False)
    is_on = Column(Boolean, nullable=False, default=False)
    context_projection = Column(String(20), nullable=False, default="index", server_default="index")
    is_dir = Column(Boolean, nullable=False, default=False)

    search_text = Column(Text, nullable=False, default="")
    content_text = Column(Text, nullable=False, default="")
    metadata_text = Column(Text, nullable=False, default="")
    heading_text = Column(Text, nullable=False, default="")
    tags = Column(JSONType(), default=list, nullable=False)
    search_metadata = Column(JSONType(), default=dict, nullable=False)

    source_version = Column(String(64), nullable=False, default="v1")

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "processor_id", "imprint_id", name="uq_corpus_search_user_processor_imprint"),
        UniqueConstraint("user_id", "processor_id", "document_key", name="uq_corpus_search_user_processor_document_key"),
        Index("idx_corpus_search_user_processor", "user_id", "processor_id"),
        Index("idx_corpus_search_user_processor_on", "user_id", "processor_id", "is_on"),
        Index("idx_corpus_search_user_processor_context_projection", "user_id", "processor_id", "context_projection"),
        Index("idx_corpus_search_user_processor_kind", "user_id", "processor_id", "kind"),
        Index("idx_corpus_search_user_processor_folder", "user_id", "processor_id", "folder"),
        Index("idx_corpus_search_user_processor_path", "user_id", "processor_id", "path"),
    )
