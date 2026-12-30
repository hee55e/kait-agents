"""add durable cost-control accounting and attribution tables

Revision ID: 20260731_add_cost_control_ledger
Revises: 20260730_add_message_analytics_projection
Create Date: 2026-07-31
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260731_add_cost_control_ledger"
down_revision = "20260730_add_message_analytics_projection"
branch_labels = None
depends_on = None

_UUID = sa.String(length=36).with_variant(postgresql.UUID(as_uuid=True), "postgresql")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "session_cost_attributions",
        sa.Column("attribution_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", _UUID, sa.ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False),
        sa.Column("institution_key", sa.String(length=255)),
        sa.Column("institution_label", sa.String(length=255)),
        sa.Column("course_key", sa.String(length=255)),
        sa.Column("course_label", sa.String(length=255)),
        sa.Column("project_key", sa.String(length=255)),
        sa.Column("project_label", sa.String(length=255)),
        sa.Column("student_key", sa.String(length=255)),
        sa.Column("student_label", sa.String(length=255)),
        sa.Column("task_key", sa.String(length=255)),
        sa.Column("task_label", sa.String(length=255)),
        sa.Column("metadata", _JSON, nullable=False, server_default=sa.text("'{}'::jsonb") if op.get_bind().dialect.name == "postgresql" else sa.text("'{}'")),
        sa.Column("updated_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", name="uq_session_cost_attributions_session_id"),
        sa.UniqueConstraint("user_id", "session_id", name="uq_session_cost_attributions_user_session"),
    )
    op.create_index("ix_session_cost_attributions_user_id", "session_cost_attributions", ["user_id"])
    op.create_index("ix_session_cost_attributions_user_project", "session_cost_attributions", ["user_id", "project_key"])
    op.create_index("ix_session_cost_attributions_user_student", "session_cost_attributions", ["user_id", "student_key"])
    op.create_index("ix_session_cost_attributions_user_task", "session_cost_attributions", ["user_id", "task_key"])

    op.create_table(
        "cost_fx_rates",
        sa.Column("fx_rate_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("base_currency", sa.String(length=3), nullable=False),
        sa.Column("quote_currency", sa.String(length=3), nullable=False),
        sa.Column("rate", sa.Numeric(20, 8), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("source_name", sa.String(length=120), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("verification_status", sa.String(length=20), nullable=False, server_default="verified"),
        sa.Column("imported_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("rate > 0", name="ck_cost_fx_rates_positive"),
        sa.CheckConstraint("verification_status IN ('verified', 'manual', 'stale')", name="ck_cost_fx_rates_status"),
        sa.UniqueConstraint("user_id", "base_currency", "quote_currency", "effective_date", "source_name", name="uq_cost_fx_rates_identity"),
    )
    op.create_index("ix_cost_fx_rates_user_id", "cost_fx_rates", ["user_id"])
    op.create_index("ix_cost_fx_rates_lookup", "cost_fx_rates", ["user_id", "base_currency", "quote_currency", "effective_date"])

    op.create_table(
        "provider_billing_statements",
        sa.Column("statement_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("coverage_status", sa.String(length=20), nullable=False),
        sa.Column("source_kind", sa.String(length=30), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("imported_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("period_end > period_start", name="ck_provider_billing_statement_period"),
        sa.CheckConstraint("amount >= 0", name="ck_provider_billing_statement_amount"),
        sa.CheckConstraint("coverage_status IN ('complete', 'partial')", name="ck_provider_billing_statement_coverage"),
        sa.CheckConstraint("source_kind IN ('invoice', 'billing_export', 'billing_api', 'manual')", name="ck_provider_billing_statement_source"),
        sa.UniqueConstraint("user_id", "provider", "period_start", "period_end", name="uq_provider_billing_statement_period"),
    )
    op.create_index("ix_provider_billing_statements_user_id", "provider_billing_statements", ["user_id"])
    op.create_index("ix_provider_billing_user_period", "provider_billing_statements", ["user_id", "period_start", "period_end"])

    op.create_table(
        "operating_cost_entries",
        sa.Column("operating_cost_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),

        sa.Column("entry_key", sa.String(length=255), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("source_kind", sa.String(length=30), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("imported_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "entry_key", name="uq_operating_cost_entry_key"),
        sa.CheckConstraint("period_end > period_start", name="ck_operating_cost_entry_period"),
        sa.CheckConstraint("amount >= 0", name="ck_operating_cost_entry_amount"),
        sa.CheckConstraint("category IN ('server', 'storage', 'support', 'software', 'other')", name="ck_operating_cost_entry_category"),
        sa.CheckConstraint("source_kind IN ('invoice', 'billing_export', 'timesheet', 'manual')", name="ck_operating_cost_entry_source"),
    )
    op.create_index("ix_operating_cost_entries_user_id", "operating_cost_entries", ["user_id"])
    op.create_index("ix_operating_cost_user_period", "operating_cost_entries", ["user_id", "period_start", "period_end"])

    op.create_table(
        "cost_budget_policies",
        sa.Column("budget_policy_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope_type", sa.String(length=30), nullable=False),
        sa.Column("scope_key", sa.String(length=255), nullable=False),
        sa.Column("scope_label", sa.String(length=255)),
        sa.Column("period_kind", sa.String(length=20), nullable=False, server_default="monthly"),
        sa.Column("limit_krw", sa.Numeric(20, 2), nullable=False),
        sa.Column("enforcement_mode", sa.String(length=30), nullable=False, server_default="monitor_only"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("updated_by_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("scope_type IN ('user', 'institution', 'course', 'project', 'student', 'task', 'session')", name="ck_cost_budget_policy_scope_type"),
        sa.CheckConstraint("period_kind = 'monthly'", name="ck_cost_budget_policy_period_kind"),
        sa.CheckConstraint("limit_krw > 0", name="ck_cost_budget_policy_limit"),
        sa.CheckConstraint("enforcement_mode = 'monitor_only'", name="ck_cost_budget_policy_enforcement"),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_cost_budget_policy_status"),
        sa.UniqueConstraint("user_id", "scope_type", "scope_key", "period_kind", name="uq_cost_budget_policy_scope"),
    )
    op.create_index("ix_cost_budget_policies_user_id", "cost_budget_policies", ["user_id"])
    op.create_index("ix_cost_budget_policy_user_status", "cost_budget_policies", ["user_id", "status", "scope_type"])

    op.create_table(
        "cost_control_audit_events",
        sa.Column("audit_event_id", _UUID, primary_key=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", _UUID, sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("entity_type", sa.String(length=80), nullable=False),
        sa.Column("entity_id", sa.String(length=255), nullable=False),
        sa.Column("before_state", _JSON),
        sa.Column("after_state", _JSON),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_cost_control_audit_events_user_id", "cost_control_audit_events", ["user_id"])
    op.create_index("ix_cost_control_audit_user_created", "cost_control_audit_events", ["user_id", "created_at"])
    op.create_index("ix_cost_control_audit_entity", "cost_control_audit_events", ["entity_type", "entity_id", "created_at"])


def downgrade() -> None:
    op.drop_table("cost_control_audit_events")
    op.drop_table("cost_budget_policies")
    op.drop_table("operating_cost_entries")
    op.drop_table("provider_billing_statements")
    op.drop_table("cost_fx_rates")
    op.drop_table("session_cost_attributions")
