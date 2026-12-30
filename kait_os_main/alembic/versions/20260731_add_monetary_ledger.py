"""add processor LLM monetary admission and settlement ledger

Revision ID: 20260731_add_monetary_ledger
Revises: 20260731_add_cost_import_batch
Create Date: 2026-07-31
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20260731_add_monetary_ledger"
down_revision = "20260731_add_cost_import_batch"
branch_labels = None
depends_on = None

_UUID = sa.String(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "cost_budget_accounts",
        sa.Column("budget_account_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("period_key", sa.String(length=7), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="USD"),
        sa.Column(
            "coverage_scope",
            sa.String(length=40),
            nullable=False,
            server_default="processor_llm_only",
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("enforcement_mode", sa.String(length=20), nullable=False, server_default="observe"),
        sa.Column("soft_limit_microusd", sa.BigInteger()),
        sa.Column("hard_limit_microusd", sa.BigInteger()),
        sa.Column("spent_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("reserved_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("allow_estimated_pricing", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enforcement_effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "user_id",
            "period_key",
            "currency",
            name="uq_cost_budget_account_user_period_currency",
        ),
        sa.CheckConstraint("period_start < period_end", name="ck_cost_budget_account_period"),
        sa.CheckConstraint("currency = 'USD'", name="ck_cost_budget_account_currency"),
        sa.CheckConstraint(
            "coverage_scope = 'processor_llm_only'",
            name="ck_cost_budget_account_coverage",
        ),
        sa.CheckConstraint("status IN ('active', 'closed')", name="ck_cost_budget_account_status"),
        sa.CheckConstraint(
            "enforcement_mode IN ('observe', 'hard')",
            name="ck_cost_budget_account_enforcement",
        ),
        sa.CheckConstraint(
            "soft_limit_microusd IS NULL OR soft_limit_microusd >= 0",
            name="ck_cost_budget_account_soft_limit",
        ),
        sa.CheckConstraint(
            "hard_limit_microusd IS NULL OR hard_limit_microusd >= 0",
            name="ck_cost_budget_account_hard_limit",
        ),
        sa.CheckConstraint("spent_microusd >= 0", name="ck_cost_budget_account_spent"),
        sa.CheckConstraint("reserved_microusd >= 0", name="ck_cost_budget_account_reserved"),
        sa.CheckConstraint(
            "soft_limit_microusd IS NULL OR hard_limit_microusd IS NULL "
            "OR soft_limit_microusd <= hard_limit_microusd",
            name="ck_cost_budget_account_limit_order",
        ),
        sa.CheckConstraint(
            "enforcement_mode <> 'hard' OR hard_limit_microusd IS NOT NULL",
            name="ck_cost_budget_account_hard_requires_limit",
        ),
    )
    op.create_index(
        "ix_cost_budget_accounts_user_id",
        "cost_budget_accounts",
        ["user_id"],
    )
    op.create_index(
        "ix_cost_budget_account_user_status",
        "cost_budget_accounts",
        ["user_id", "status", "period_start"],
    )

    op.create_table(
        "cost_provider_policy_snapshots",
        sa.Column("policy_snapshot_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("snapshot_key", sa.String(length=255), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("audience_rule", sa.String(length=40), nullable=False),
        sa.Column("minimum_age", sa.Integer()),
        sa.Column("guardian_consent_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("institution_contract_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("contract_exception_ref", sa.Text()),
        sa.Column("source_name", sa.String(length=160), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(length=64)),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("policy_snapshot", _JSON, nullable=False),
        sa.Column(
            "created_by_user_id",
            _UUID,
            sa.ForeignKey("users.user_id", ondelete="SET NULL"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "user_id",
            "snapshot_key",
            name="uq_cost_provider_policy_snapshot_user_key",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'superseded', 'expired')",
            name="ck_cost_provider_policy_snapshot_status",
        ),
        sa.CheckConstraint(
            "audience_rule IN ('adult_only', 'minor_with_guardian', "
            "'institution_managed', 'contract_exception')",
            name="ck_cost_provider_policy_snapshot_audience_rule",
        ),
        sa.CheckConstraint(
            "minimum_age IS NULL OR minimum_age >= 0",
            name="ck_cost_provider_policy_snapshot_minimum_age",
        ),
        sa.CheckConstraint(
            "expires_at IS NULL OR expires_at > reviewed_at",
            name="ck_cost_provider_policy_snapshot_expiry",
        ),
    )
    op.create_index(
        "ix_cost_provider_policy_snapshots_user_id",
        "cost_provider_policy_snapshots",
        ["user_id"],
    )
    op.create_index(
        "ix_cost_provider_policy_lookup",
        "cost_provider_policy_snapshots",
        ["user_id", "provider", "status", "reviewed_at"],
    )

    op.create_table(
        "cost_reservations",
        sa.Column("reservation_id", _UUID, primary_key=True),
        sa.Column(
            "budget_account_id",
            _UUID,
            sa.ForeignKey("cost_budget_accounts.budget_account_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=512), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False, server_default="processor_llm"),
        sa.Column(
            "coverage_scope",
            sa.String(length=40),
            nullable=False,
            server_default="processor_llm_only",
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "execution_id",
            _UUID,
            sa.ForeignKey("execution_states.execution_id", ondelete="SET NULL"),
        ),
        sa.Column(
            "session_id",
            _UUID,
            sa.ForeignKey("chat_sessions.session_id", ondelete="SET NULL"),
        ),
        sa.Column(
            "ai_instance_id",
            _UUID,
            sa.ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"),
        ),
        sa.Column(
            "processor_id",
            _UUID,
            sa.ForeignKey("processor_units.processor_id", ondelete="SET NULL"),
        ),
        sa.Column("turn_id", sa.String(length=255)),
        sa.Column("recursion_id", sa.String(length=255)),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("logical_iteration", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_reserved_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("total_settled_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("total_released_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("deny_reason", sa.String(length=120)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("idempotency_key", name="uq_cost_reservation_idempotency_key"),
        sa.CheckConstraint("source = 'processor_llm'", name="ck_cost_reservation_source"),
        sa.CheckConstraint(
            "coverage_scope = 'processor_llm_only'",
            name="ck_cost_reservation_coverage",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'denied', 'expired')",
            name="ck_cost_reservation_status",
        ),
        sa.CheckConstraint("step >= 0", name="ck_cost_reservation_step"),
        sa.CheckConstraint("logical_iteration >= 0", name="ck_cost_reservation_iteration"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_cost_reservation_attempt_count"),
        sa.CheckConstraint(
            "total_reserved_microusd >= 0 AND total_settled_microusd >= 0 "
            "AND total_released_microusd >= 0",
            name="ck_cost_reservation_totals",
        ),
    )
    op.create_index(
        "ix_cost_reservations_budget_account_id",
        "cost_reservations",
        ["budget_account_id"],
    )
    op.create_index(
        "ix_cost_reservations_user_id",
        "cost_reservations",
        ["user_id"],
    )
    op.create_index(
        "ix_cost_reservation_user_status_created",
        "cost_reservations",
        ["user_id", "status", "created_at"],
    )

    op.create_table(
        "cost_provider_attempts",
        sa.Column("attempt_id", _UUID, primary_key=True),
        sa.Column(
            "reservation_id",
            _UUID,
            sa.ForeignKey("cost_reservations.reservation_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "policy_snapshot_id",
            _UUID,
            sa.ForeignKey("cost_provider_policy_snapshots.policy_snapshot_id", ondelete="SET NULL"),
        ),
        sa.Column("attempt_ordinal", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=640), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("requested_model", sa.String(length=255), nullable=False),
        sa.Column("resolved_model_key", sa.String(length=255)),
        sa.Column("pricing_status", sa.String(length=40), nullable=False),
        sa.Column("rate_card_version", sa.String(length=40), nullable=False),
        sa.Column("rate_card_source", sa.String(length=80), nullable=False),
        sa.Column("rate_snapshot", _JSON, nullable=False),
        sa.Column("audience_policy_snapshot", _JSON),
        sa.Column("prompt_tokens_estimate", sa.BigInteger(), nullable=False),
        sa.Column("max_output_tokens", sa.BigInteger()),
        sa.Column("output_cap_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("input_ceiling_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_ceiling_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("known_surcharge_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("requested_hold_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("reserved_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("hard_limit_microusd", sa.BigInteger()),
        sa.Column("account_spent_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("account_reserved_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("available_microusd", sa.BigInteger()),
        sa.Column("admission_mode", sa.String(length=20), nullable=False),
        sa.Column("admission_decision", sa.String(length=30), nullable=False),
        sa.Column("admission_reason", sa.String(length=120)),
        sa.Column("transport_state", sa.String(length=30), nullable=False, server_default="not_started"),
        sa.Column("invocation_committed_at", sa.DateTime(timezone=True)),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("provider_request_id", sa.String(length=255)),
        sa.Column("response_model", sa.String(length=255)),
        sa.Column("emitted_payload", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failure_type", sa.String(length=120)),
        sa.Column("failure_code", sa.String(length=120)),
        sa.Column("retry_reason", sa.String(length=255)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finalized_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "reservation_id",
            "attempt_ordinal",
            name="uq_cost_provider_attempt_reservation_ordinal",
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_cost_provider_attempt_idempotency_key"),
        sa.CheckConstraint("attempt_ordinal >= 1", name="ck_cost_provider_attempt_ordinal"),
        sa.CheckConstraint(
            "status IN ('reserved', 'invoking', 'settled', 'released', 'denied', 'expired_unknown')",
            name="ck_cost_provider_attempt_status",
        ),
        sa.CheckConstraint(
            "pricing_status IN ('final', 'estimated_family_rate', 'unpriced_model')",
            name="ck_cost_provider_attempt_pricing_status",
        ),
        sa.CheckConstraint(
            "prompt_tokens_estimate >= 0",
            name="ck_cost_provider_attempt_prompt_tokens",
        ),
        sa.CheckConstraint(
            "max_output_tokens IS NULL OR max_output_tokens >= 0",
            name="ck_cost_provider_attempt_output_tokens",
        ),
        sa.CheckConstraint(
            "input_ceiling_microusd >= 0 AND output_ceiling_microusd >= 0 "
            "AND known_surcharge_microusd >= 0",
            name="ck_cost_provider_attempt_quote_amounts",
        ),
        sa.CheckConstraint(
            "requested_hold_microusd >= 0 AND reserved_microusd >= 0",
            name="ck_cost_provider_attempt_reserved",
        ),
        sa.CheckConstraint(
            "hard_limit_microusd IS NULL OR hard_limit_microusd >= 0",
            name="ck_cost_provider_attempt_hard_limit",
        ),
        sa.CheckConstraint(
            "account_spent_microusd >= 0 AND account_reserved_microusd >= 0",
            name="ck_cost_provider_attempt_account_snapshot",
        ),
        sa.CheckConstraint(
            "admission_mode IN ('observe', 'hard')",
            name="ck_cost_provider_attempt_admission_mode",
        ),
        sa.CheckConstraint(
            "admission_decision IN ('admitted', 'denied', 'bypassed_observe')",
            name="ck_cost_provider_attempt_decision",
        ),
        sa.CheckConstraint(
            "transport_state IN ('not_started', 'invoke_committed', 'response_observed')",
            name="ck_cost_provider_attempt_transport_state",
        ),
    )
    op.create_index(
        "ix_cost_provider_attempts_reservation_id",
        "cost_provider_attempts",
        ["reservation_id"],
    )
    op.create_index(
        "ix_cost_provider_attempt_status_lease",
        "cost_provider_attempts",
        ["status", "lease_expires_at"],
    )

    op.create_table(
        "cost_settlement_receipts",
        sa.Column("settlement_receipt_id", _UUID, primary_key=True),
        sa.Column(
            "attempt_id",
            _UUID,
            sa.ForeignKey("cost_provider_attempts.attempt_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=700), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("usage_quality", sa.String(length=40), nullable=False),
        sa.Column("input_tokens", sa.BigInteger()),
        sa.Column("output_tokens", sa.BigInteger()),
        sa.Column("cached_tokens", sa.BigInteger()),
        sa.Column("cache_creation_tokens", sa.BigInteger()),
        sa.Column("reserved_before_microusd", sa.BigInteger(), nullable=False),
        sa.Column("settled_microusd", sa.BigInteger(), nullable=False),
        sa.Column("released_microusd", sa.BigInteger(), nullable=False),
        sa.Column("overage_microusd", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="USD"),
        sa.Column("rate_card_version", sa.String(length=40), nullable=False),
        sa.Column("rate_snapshot", _JSON, nullable=False),
        sa.Column("usage_snapshot", _JSON),
        sa.Column("provider_receipt", _JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("attempt_id", name="uq_cost_settlement_receipt_attempt_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_cost_settlement_receipt_idempotency_key"),
        sa.CheckConstraint(
            "kind IN ('observed', 'conservative_ceiling', 'no_transport_release')",
            name="ck_cost_settlement_receipt_kind",
        ),
        sa.CheckConstraint(
            "usage_quality IN ('provider_reported', 'partial_reported', "
            "'missing_after_transport', 'not_started')",
            name="ck_cost_settlement_receipt_usage_quality",
        ),
        sa.CheckConstraint(
            "reserved_before_microusd >= 0 AND settled_microusd >= 0 "
            "AND released_microusd >= 0 AND overage_microusd >= 0",
            name="ck_cost_settlement_receipt_amounts",
        ),
        sa.CheckConstraint("currency = 'USD'", name="ck_cost_settlement_receipt_currency"),
    )
    op.create_index(
        "ix_cost_settlement_receipt_created",
        "cost_settlement_receipts",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_cost_settlement_receipt_created", table_name="cost_settlement_receipts")
    op.drop_table("cost_settlement_receipts")

    op.drop_index("ix_cost_provider_attempt_status_lease", table_name="cost_provider_attempts")
    op.drop_index("ix_cost_provider_attempts_reservation_id", table_name="cost_provider_attempts")
    op.drop_table("cost_provider_attempts")

    op.drop_index("ix_cost_reservation_user_status_created", table_name="cost_reservations")
    op.drop_index("ix_cost_reservations_user_id", table_name="cost_reservations")
    op.drop_index("ix_cost_reservations_budget_account_id", table_name="cost_reservations")
    op.drop_table("cost_reservations")

    op.drop_index("ix_cost_provider_policy_lookup", table_name="cost_provider_policy_snapshots")
    op.drop_index("ix_cost_provider_policy_snapshots_user_id", table_name="cost_provider_policy_snapshots")
    op.drop_table("cost_provider_policy_snapshots")

    op.drop_index("ix_cost_budget_account_user_status", table_name="cost_budget_accounts")
    op.drop_index("ix_cost_budget_accounts_user_id", table_name="cost_budget_accounts")
    op.drop_table("cost_budget_accounts")
