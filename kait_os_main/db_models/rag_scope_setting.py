"""Per-RAG-scope embedding settings.

The RAG scope concept had no owner: the write/search switches were environment
variables and the embedding identity was one process-wide value, so the settings
surface could only report them. This table is that missing owner.

A row is keyed by ``scope`` (what is embedded) plus ``scope_key`` (which
partition owns the setting):

* ``process`` — one global row; the corpus default.
* ``ai:<ai_instance_id>`` — the session axis.
* ``user:<user_id>`` — the repo axis.

An absent row means "inherit the global default", so an empty table reproduces
the previous behaviour exactly and every existing collection name stays byte
identical. That is a compatibility requirement, not a convenience: the live
corpus collection is ``kait_corpus_431bd6ce``, derived from the global identity,
and a different fingerprint would orphan 69,958 vectors behind a new name.

``write_enabled``/``search_enabled`` are nullable on purpose: ``NULL`` means
"inherit", which is a different statement from ``False`` ("the Owner switched
this off"). Collapsing the two would make an unset scope look deliberately
disabled.
"""

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from .database import Base
from .types import JSONType, UUIDType


class RagScopeSetting(Base):
    """One RAG scope's embedding settings, as the Owner set them."""

    __tablename__ = "rag_scope_settings"
    __table_args__ = (
        UniqueConstraint("scope", "scope_key", name="uq_rag_scope_settings_scope_key"),
    )

    setting_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)

    # ACL subject. Not part of the key: a ``process`` row is global by nature,
    # and an ``ai:``/``user:`` row already carries its partition in ``scope_key``.
    owner_user_id = Column(
        UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )

    # 'corpus' | 'session' | 'repo'
    scope = Column(String(16), nullable=False, index=True)
    # 'process' | 'ai:<uuid>' | 'user:<uuid>'
    scope_key = Column(String(120), nullable=False)

    # NULL = inherit the global default; False = explicitly off.
    write_enabled = Column(Boolean, nullable=True)
    search_enabled = Column(Boolean, nullable=True)

    # NULL = inherit the process-wide embedding identity.
    embedding_provider = Column(String(64), nullable=True)
    embedding_model = Column(String(200), nullable=True)
    embedding_dimension = Column(Integer, nullable=True)

    # The collapsed per-scope detail subtree (for example the corpus
    # "global / specific processors / none only" selection). Free-form by design:
    # the shape belongs to each scope, not to this table.
    settings = Column(JSONType(), nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<RagScopeSetting(scope={self.scope}, key={self.scope_key})>"
