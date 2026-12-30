from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func

from .database import Base
from .types import JSONType, UUIDType


class DelegationSessionLineage(Base):
    """Which AI-network delegation tree one worker session belongs to, and how deep.

    One row per worker session (the lane). Every execution that runs in the
    session -- the first ticket, later tickets, and continuations created by
    other owners -- reads the same row, so a continuation never resets the
    depth. The admission owner is
    ``kait_os_main/services/execution/delegation_admission.py``; this table owns
    only the lineage record, never tickets, results, or queue state.
    """

    __tablename__ = "delegation_session_lineages"

    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    # Tree key: the root conversation session id, or a derived per-(user, caller AI)
    # id for callers without a session (``root_scope_kind='direct'``). Not a
    # foreign key on purpose: a direct scope has no session row.
    root_scope_id = Column(UUIDType(), nullable=False)
    root_scope_kind = Column(String(20), nullable=False)
    # Owner AI of the root scope; together with root_scope_id it is the tree mutex key.
    root_ai_instance_id = Column(UUIDType(), nullable=False)
    parent_session_id = Column(UUIDType(), nullable=True)
    parent_ai_instance_id = Column(UUIDType(), nullable=True)
    depth = Column(Integer, nullable=False)
    # Ordered chain of AI ids from the first delegating AI in the root (the
    # caller) down to this session's AI. The root session's owner AI is only the
    # tree lock key, never an ancestor (see delegation_admission.DelegationLineage).
    ancestor_ai_ids = Column(JSONType(), nullable=False)
    # Limits frozen when the tree grew into this session; admission only tightens them.
    max_delegation_depth = Column(Integer, nullable=False)
    max_concurrent_delegations = Column(Integer, nullable=False)
    last_ticket_id = Column(
        UUIDType(),
        ForeignKey("execution_states.execution_id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_delegation_session_lineages_user_root", "user_id", "root_scope_id"),
        CheckConstraint("depth >= 1 AND depth <= 10", name="ck_delegation_session_lineages_depth"),
        CheckConstraint(
            "max_delegation_depth >= 1 AND max_delegation_depth <= 10",
            name="ck_delegation_session_lineages_max_depth",
        ),
        CheckConstraint(
            "max_concurrent_delegations >= 1 AND max_concurrent_delegations <= 100",
            name="ck_delegation_session_lineages_max_concurrent",
        ),
        CheckConstraint(
            "root_scope_kind IN ('conversation', 'direct')",
            name="ck_delegation_session_lineages_root_scope_kind",
        ),
    )
