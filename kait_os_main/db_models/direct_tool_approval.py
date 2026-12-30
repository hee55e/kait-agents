"""Durable owner decision and one-shot claim for sessionless direct tools."""
from __future__ import annotations

from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, Index, Integer, String, UniqueConstraint

from .database import Base
from .types import JSONType, UUIDType


class DirectToolApproval(Base):
    __tablename__ = 'direct_tool_approvals'

    request_id = Column(UUIDType(), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False)
    retry_key = Column(String(160), nullable=False)
    request_digest = Column(String(64), nullable=False)
    tool_name = Column(String(80), nullable=False)
    profile_name = Column(String(40), nullable=False)
    raw_args = Column(JSONType(), nullable=False)
    prepared_args = Column(JSONType(), nullable=False)
    prepared_fingerprint = Column(String(200), nullable=False)
    schema_digest = Column(String(64), nullable=False)
    policy_snapshot = Column(JSONType(), nullable=False)
    reason = Column(String(1000), nullable=False)
    risk_level = Column(String(40), nullable=False)
    status = Column(String(30), nullable=False)
    version = Column(Integer, nullable=False)
    decision = Column(String(20), nullable=True)
    claim_id = Column(UUIDType(), nullable=True)
    response = Column(JSONType(), nullable=True)
    created_at = Column(BigInteger, nullable=False)  # UTC Unix seconds; SQLite-safe comparisons.
    expires_at = Column(BigInteger, nullable=False)
    decided_at = Column(BigInteger, nullable=True)
    claimed_at = Column(BigInteger, nullable=True)
    completed_at = Column(BigInteger, nullable=True)

    __table_args__ = (
        UniqueConstraint('user_id', 'retry_key', name='uq_direct_tool_approval_owner_retry'),
        CheckConstraint('version > 0', name='ck_direct_tool_approval_version'),
        CheckConstraint("status IN ('pending','approved','rejected','cancelled','expired','dispatching','completed','failed','held')", name='ck_direct_tool_approval_status'),
        CheckConstraint('expires_at > created_at', name='ck_direct_tool_approval_expiry'),
        Index('ix_direct_tool_approval_owner_created', 'user_id', 'created_at'),
        Index('ix_direct_tool_approval_status_expiry', 'status', 'expires_at'),
        Index('ix_direct_tool_approval_status_completed', 'status', 'completed_at'),
    )
