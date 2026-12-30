"""
Token Ledger Model - 세션/턴 단위 토큰 사용량 원장

목적:
- 세션 기준 누적 토큰 히스토리를 DB에서 직접 조회 가능하게 유지
- UI/분석에서 turn-by-turn 사용량, 누적량, grid 스냅샷을 재사용
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, UniqueConstraint, func

from .database import Base
from .types import JSONType, UUIDType


class TokenLedgerEntry(Base):
    """
    토큰 원장 엔트리 (entry-key idempotent mutable projection).

    - 1 row ~= assistant 응답 1회(또는 turn 요약 1회); same entry_key replay는 UPDATE
    - 누적 값(cumulative_*)을 함께 저장해 세션 추이를 빠르게 조회
    """

    __tablename__ = "token_ledger"

    ledger_id = Column(UUIDType(), primary_key=True, default=uuid4)
    entry_key = Column(String(255), nullable=False, unique=True)

    session_id = Column(UUIDType(), nullable=False, index=True)
    user_id = Column(UUIDType(), nullable=False, index=True)
    ai_instance_id = Column(UUIDType(), nullable=True, index=True)
    message_id = Column(UUIDType(), nullable=True, index=True)

    sender_type = Column(String(32), nullable=False, default="ai")
    message_order = Column(Integer, nullable=True)
    turn_index = Column(Integer, nullable=True, index=True)
    iteration = Column(Integer, nullable=True)

    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    cached_tokens = Column(Integer, nullable=False, default=0)
    reasoning_tokens = Column(Integer, nullable=False, default=0)

    cumulative_input_tokens = Column(Integer, nullable=False, default=0)
    cumulative_output_tokens = Column(Integer, nullable=False, default=0)
    cumulative_total_tokens = Column(Integer, nullable=False, default=0)

    # Pricing projection — small-column copies of facts that otherwise live inside the
    # TOASTed ``token_usage`` blob (measured: reading them from jsonb costs ~3.1 s per
    # 30-day window against tens of ms from columns, identical answers).
    #
    # * ``usage_model`` copies ``token_usage.prompt.model`` verbatim (raw model string,
    #   NOT the resolved rate-card key).
    # * ``cache_creation_tokens`` copies the provider-reported cache-write count.
    # * ``long_context_*`` is the per-request pricing-condition partition: of this
    #   entry's tokens, the share contributed by requests that INDIVIDUALLY crossed the
    #   provider's long-context threshold (see token_billing_parts/contracts/long_context.py).
    #   A turn-rollup entry is split by its ``token_usage.iterations`` records.
    # * ``pricing_rules_version`` fingerprints the partition vocabulary; readers must
    #   treat a NULL/mismatched version as "partition unknown" (count it, price the
    #   entry at the base rate) — never as zeros.
    # All columns are nullable with no default so the ALTER is catalog-only; NULL means
    # "not yet projected", which readers distinguish from a measured zero.
    usage_model = Column(String(255), nullable=True)
    cache_creation_tokens = Column(BigInteger, nullable=True)
    long_context_input_tokens = Column(BigInteger, nullable=True)
    long_context_output_tokens = Column(BigInteger, nullable=True)
    long_context_cached_tokens = Column(BigInteger, nullable=True)
    long_context_request_count = Column(Integer, nullable=True)
    # Delimited membership string (``,name,``) of the per-request pricing conditions
    # this entry proves were at the base rate. Empty (``,``) means stamped and nothing
    # proven; NULL means never stamped, which readers must not read as base.
    pricing_conditions_at_base = Column(String(255), nullable=True)
    pricing_rules_version = Column(String(16), nullable=True)

    token_usage = Column(JSONType(), nullable=True)
    token_grid = Column(JSONType(), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)

    __table_args__ = (
        UniqueConstraint("entry_key", name="uq_token_ledger_entry_key"),
        Index("ix_token_ledger_session_turn_created", "session_id", "turn_index", "created_at"),
        Index("ix_token_ledger_session_created", "session_id", "created_at"),
        Index("ix_token_ledger_user_created", "user_id", "created_at"),
    )
