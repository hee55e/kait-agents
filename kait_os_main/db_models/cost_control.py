from __future__ import annotations

from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)

from .database import Base
from .types import JSONType, UUIDType


class SessionCostAttribution(Base):
    """Explicit, durable business attribution for one conversation session.

    Null means unassigned. Readers must never infer project/student/task identity from
    names, AI instances, or message text.
    """

    __tablename__ = "session_cost_attributions"

    attribution_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(
        UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    institution_key = Column(String(255), nullable=True)
    institution_label = Column(String(255), nullable=True)
    course_key = Column(String(255), nullable=True)
    course_label = Column(String(255), nullable=True)
    project_key = Column(String(255), nullable=True)
    project_label = Column(String(255), nullable=True)
    student_key = Column(String(255), nullable=True)
    student_label = Column(String(255), nullable=True)
    task_key = Column(String(255), nullable=True)
    task_label = Column(String(255), nullable=True)
    attribution_metadata = Column("metadata", JSONType(), nullable=False, default=dict)
    updated_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "session_id", name="uq_session_cost_attributions_user_session"),
        Index("ix_session_cost_attributions_user_project", "user_id", "project_key"),
        Index("ix_session_cost_attributions_user_student", "user_id", "student_key"),
        Index("ix_session_cost_attributions_user_task", "user_id", "task_key"),
    )


class CostFxRate(Base):
    __tablename__ = "cost_fx_rates"

    fx_rate_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    base_currency = Column(String(3), nullable=False)
    quote_currency = Column(String(3), nullable=False)
    rate = Column(Numeric(20, 8), nullable=False)
    effective_date = Column(Date, nullable=False)
    source_name = Column(String(120), nullable=False)
    source_ref = Column(Text, nullable=False)
    verification_status = Column(String(20), nullable=False, default="verified", server_default="verified")
    imported_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "base_currency",
            "quote_currency",
            "effective_date",
            "source_name",
            name="uq_cost_fx_rates_identity",
        ),
        CheckConstraint("rate > 0", name="ck_cost_fx_rates_positive"),
        CheckConstraint(
            "verification_status IN ('verified', 'manual', 'stale')",
            name="ck_cost_fx_rates_status",
        ),
        Index(
            "ix_cost_fx_rates_lookup",
            "user_id",
            "base_currency",
            "quote_currency",
            "effective_date",
        ),
    )


class CostEvidenceImportBatch(Base):
    """One atomic normalized import of external cost evidence.

    ``source_sha256`` identifies the owner-supplied file/export while
    ``payload_sha256`` identifies the normalized rows applied by KAIT.  Reusing an
    import key with a different normalized payload is a conflict, never an update.
    """

    __tablename__ = "cost_evidence_import_batches"

    import_batch_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    import_key = Column(String(255), nullable=False)
    import_kind = Column(String(30), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    source_name = Column(String(120), nullable=False)
    source_ref = Column(Text, nullable=False)
    source_file_name = Column(String(255), nullable=True)
    source_sha256 = Column(String(64), nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    row_count = Column(Integer, nullable=False)
    created_count = Column(Integer, nullable=False, default=0, server_default="0")
    updated_count = Column(Integer, nullable=False, default=0, server_default="0")
    reused_count = Column(Integer, nullable=False, default=0, server_default="0")
    imported_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "import_key", name="uq_cost_evidence_import_user_key"),
        CheckConstraint("period_end > period_start", name="ck_cost_evidence_import_period"),
        CheckConstraint(
            "import_kind IN ('provider_billing', 'operating_cost')",
            name="ck_cost_evidence_import_kind",
        ),
        CheckConstraint("row_count > 0", name="ck_cost_evidence_import_row_count"),
        CheckConstraint(
            "created_count >= 0 AND updated_count >= 0 AND reused_count >= 0",
            name="ck_cost_evidence_import_counts_nonnegative",
        ),
        CheckConstraint(
            "created_count + updated_count + reused_count = row_count",
            name="ck_cost_evidence_import_counts_total",
        ),
        Index("ix_cost_evidence_import_user_period", "user_id", "period_start", "period_end"),
    )


class ProviderBillingStatement(Base):
    __tablename__ = "provider_billing_statements"

    statement_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(80), nullable=False)

    import_batch_id = Column(
        UUIDType(),
        ForeignKey("cost_evidence_import_batches.import_batch_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    currency = Column(String(3), nullable=False)
    amount = Column(Numeric(20, 6), nullable=False)
    coverage_status = Column(String(20), nullable=False)
    source_kind = Column(String(30), nullable=False)
    source_ref = Column(Text, nullable=False)
    imported_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "user_id", "provider", "period_start", "period_end", name="uq_provider_billing_statement_period"
        ),
        CheckConstraint("period_end > period_start", name="ck_provider_billing_statement_period"),
        CheckConstraint("amount >= 0", name="ck_provider_billing_statement_amount"),
        CheckConstraint(
            "coverage_status IN ('complete', 'partial')",
            name="ck_provider_billing_statement_coverage",
        ),
        CheckConstraint(
            "source_kind IN ('invoice', 'billing_export', 'billing_api', 'manual')",
            name="ck_provider_billing_statement_source",
        ),
        Index("ix_provider_billing_user_period", "user_id", "period_start", "period_end"),
    )


class OperatingCostEntry(Base):
    __tablename__ = "operating_cost_entries"

    operating_cost_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    category = Column(String(30), nullable=False)
    import_batch_id = Column(
        UUIDType(),
        ForeignKey("cost_evidence_import_batches.import_batch_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    allocation_scope_type = Column(String(30), nullable=True)
    allocation_scope_key = Column(String(255), nullable=True)
    allocation_scope_label = Column(String(255), nullable=True)

    entry_key = Column(String(255), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    currency = Column(String(3), nullable=False)
    amount = Column(Numeric(20, 6), nullable=False)
    source_kind = Column(String(30), nullable=False)
    source_ref = Column(Text, nullable=False)
    note = Column(Text, nullable=True)
    imported_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "entry_key", name="uq_operating_cost_entry_key"),
        CheckConstraint("period_end > period_start", name="ck_operating_cost_entry_period"),
        CheckConstraint("amount >= 0", name="ck_operating_cost_entry_amount"),
        CheckConstraint(
            "category IN ('server', 'storage', 'support', 'software', 'other')",
            name="ck_operating_cost_entry_category",
        ),
        CheckConstraint(
            "source_kind IN ('invoice', 'billing_export', 'timesheet', 'manual')",
            name="ck_operating_cost_entry_source",
        ),
        CheckConstraint(
            "allocation_scope_type IS NULL OR allocation_scope_type IN ('user', 'institution', 'course', 'project', 'student', 'task', 'session')",
            name="ck_operating_cost_allocation_scope_type",
        ),
        CheckConstraint(
            "(allocation_scope_type IS NULL AND allocation_scope_key IS NULL) OR (allocation_scope_type IS NOT NULL AND allocation_scope_key IS NOT NULL)",
            name="ck_operating_cost_allocation_scope_pair",
        ),
        Index("ix_operating_cost_user_period", "user_id", "period_start", "period_end"),

        Index(
            "ix_operating_cost_user_allocation",
            "user_id",
            "allocation_scope_type",
            "allocation_scope_key",
            "period_start",
        ),
    )


class CostBudgetPolicy(Base):
    __tablename__ = "cost_budget_policies"

    budget_policy_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    scope_type = Column(String(30), nullable=False)
    scope_key = Column(String(255), nullable=False)
    scope_label = Column(String(255), nullable=True)
    period_kind = Column(String(20), nullable=False, default="monthly", server_default="monthly")
    limit_krw = Column(Numeric(20, 2), nullable=False)
    enforcement_mode = Column(String(30), nullable=False, default="monitor_only", server_default="monitor_only")
    status = Column(String(20), nullable=False, default="active", server_default="active")
    reason = Column(Text, nullable=False)
    updated_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "user_id", "scope_type", "scope_key", "period_kind", name="uq_cost_budget_policy_scope"
        ),
        CheckConstraint(
            "scope_type IN ('user', 'institution', 'course', 'project', 'student', 'task', 'session')",
            name="ck_cost_budget_policy_scope_type",
        ),
        CheckConstraint("period_kind = 'monthly'", name="ck_cost_budget_policy_period_kind"),
        CheckConstraint("limit_krw > 0", name="ck_cost_budget_policy_limit"),
        CheckConstraint("enforcement_mode = 'monitor_only'", name="ck_cost_budget_policy_enforcement"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_cost_budget_policy_status"),
        Index("ix_cost_budget_policy_user_status", "user_id", "status", "scope_type"),
    )


class CostControlAuditEvent(Base):
    __tablename__ = "cost_control_audit_events"

    audit_event_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    actor_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    action = Column(String(80), nullable=False)
    entity_type = Column(String(80), nullable=False)
    entity_id = Column(String(255), nullable=False)
    before_state = Column(JSONType(), nullable=True)
    after_state = Column(JSONType(), nullable=True)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_cost_control_audit_user_created", "user_id", "created_at"),
        Index("ix_cost_control_audit_entity", "entity_type", "entity_id", "created_at"),
    )


class CostBudgetAccount(Base):
    """Atomic USD micro-unit authority for one user and UTC calendar month."""

    __tablename__ = "cost_budget_accounts"

    budget_account_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    period_key = Column(String(7), nullable=False)
    period_start = Column(DateTime(timezone=True), nullable=False)
    period_end = Column(DateTime(timezone=True), nullable=False)
    currency = Column(String(3), nullable=False, default="USD", server_default="USD")
    coverage_scope = Column(
        String(40), nullable=False, default="processor_llm_only", server_default="processor_llm_only"
    )
    status = Column(String(20), nullable=False, default="active", server_default="active")
    enforcement_mode = Column(String(20), nullable=False, default="observe", server_default="observe")
    soft_limit_microusd = Column(BigInteger, nullable=True)
    hard_limit_microusd = Column(BigInteger, nullable=True)
    spent_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    reserved_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    allow_estimated_pricing = Column(Boolean, nullable=False, default=False, server_default=false())
    enforcement_effective_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "period_key", "currency", name="uq_cost_budget_account_user_period_currency"),
        CheckConstraint("period_start < period_end", name="ck_cost_budget_account_period"),
        CheckConstraint("currency = 'USD'", name="ck_cost_budget_account_currency"),
        CheckConstraint("coverage_scope = 'processor_llm_only'", name="ck_cost_budget_account_coverage"),
        CheckConstraint("status IN ('active', 'closed')", name="ck_cost_budget_account_status"),
        CheckConstraint("enforcement_mode IN ('observe', 'hard')", name="ck_cost_budget_account_enforcement"),
        CheckConstraint("soft_limit_microusd IS NULL OR soft_limit_microusd >= 0", name="ck_cost_budget_account_soft_limit"),
        CheckConstraint("hard_limit_microusd IS NULL OR hard_limit_microusd >= 0", name="ck_cost_budget_account_hard_limit"),
        CheckConstraint("spent_microusd >= 0", name="ck_cost_budget_account_spent"),
        CheckConstraint("reserved_microusd >= 0", name="ck_cost_budget_account_reserved"),
        CheckConstraint(
            "soft_limit_microusd IS NULL OR hard_limit_microusd IS NULL OR soft_limit_microusd <= hard_limit_microusd",
            name="ck_cost_budget_account_limit_order",
        ),
        CheckConstraint(
            "enforcement_mode <> 'hard' OR hard_limit_microusd IS NOT NULL",
            name="ck_cost_budget_account_hard_requires_limit",
        ),
        Index("ix_cost_budget_account_user_status", "user_id", "status", "period_start"),
    )


class CostProviderPolicySnapshot(Base):
    """Immutable, provenance-bearing provider audience/contract policy snapshot.

    The runtime evaluates only explicit audience context against this snapshot. It
    never infers age, guardian consent, or institution status from user content.
    """

    __tablename__ = "cost_provider_policy_snapshots"

    policy_snapshot_id = Column(UUIDType(), primary_key=True, default=uuid4)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    snapshot_key = Column(String(255), nullable=False)
    provider = Column(String(80), nullable=False)
    status = Column(String(20), nullable=False, default="active", server_default="active")
    audience_rule = Column(String(40), nullable=False)
    minimum_age = Column(Integer, nullable=True)
    guardian_consent_required = Column(Boolean, nullable=False, default=False, server_default=false())
    institution_contract_required = Column(Boolean, nullable=False, default=False, server_default=false())
    contract_exception_ref = Column(Text, nullable=True)
    source_name = Column(String(160), nullable=False)
    source_ref = Column(Text, nullable=False)
    source_sha256 = Column(String(64), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=False)
    effective_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    policy_snapshot = Column(JSONType(), nullable=False, default=dict)
    created_by_user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "snapshot_key", name="uq_cost_provider_policy_snapshot_user_key"),
        CheckConstraint("status IN ('active', 'superseded', 'expired')", name="ck_cost_provider_policy_snapshot_status"),
        CheckConstraint(
            "audience_rule IN ('adult_only', 'minor_with_guardian', 'institution_managed', 'contract_exception')",
            name="ck_cost_provider_policy_snapshot_audience_rule",
        ),
        CheckConstraint("minimum_age IS NULL OR minimum_age >= 0", name="ck_cost_provider_policy_snapshot_minimum_age"),
        CheckConstraint("expires_at IS NULL OR expires_at > reviewed_at", name="ck_cost_provider_policy_snapshot_expiry"),
        Index("ix_cost_provider_policy_lookup", "user_id", "provider", "status", "reviewed_at"),
    )


class CostReservation(Base):
    __tablename__ = "cost_reservations"

    reservation_id = Column(UUIDType(), primary_key=True, default=uuid4)
    budget_account_id = Column(
        UUIDType(), ForeignKey("cost_budget_accounts.budget_account_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    idempotency_key = Column(String(512), nullable=False, unique=True)
    source = Column(String(40), nullable=False, default="processor_llm", server_default="processor_llm")
    coverage_scope = Column(
        String(40), nullable=False, default="processor_llm_only", server_default="processor_llm_only"
    )
    status = Column(String(20), nullable=False, default="open", server_default="open")
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    execution_id = Column(UUIDType(), ForeignKey("execution_states.execution_id", ondelete="SET NULL"), nullable=True)
    session_id = Column(UUIDType(), ForeignKey("chat_sessions.session_id", ondelete="SET NULL"), nullable=True)
    ai_instance_id = Column(UUIDType(), ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"), nullable=True)
    processor_id = Column(UUIDType(), ForeignKey("processor_units.processor_id", ondelete="SET NULL"), nullable=True)
    turn_id = Column(String(255), nullable=True)
    recursion_id = Column(String(255), nullable=True)
    step = Column(Integer, nullable=False)
    logical_iteration = Column(Integer, nullable=False)
    attempt_count = Column(Integer, nullable=False, default=0, server_default="0")
    total_reserved_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    total_settled_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    total_released_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    deny_reason = Column(String(120), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    closed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("source = 'processor_llm'", name="ck_cost_reservation_source"),
        CheckConstraint("coverage_scope = 'processor_llm_only'", name="ck_cost_reservation_coverage"),
        CheckConstraint("status IN ('open', 'closed', 'denied', 'expired')", name="ck_cost_reservation_status"),
        CheckConstraint("step >= 0", name="ck_cost_reservation_step"),
        CheckConstraint("logical_iteration >= 0", name="ck_cost_reservation_iteration"),
        CheckConstraint("attempt_count >= 0", name="ck_cost_reservation_attempt_count"),
        CheckConstraint(
            "total_reserved_microusd >= 0 AND total_settled_microusd >= 0 AND total_released_microusd >= 0",
            name="ck_cost_reservation_totals",
        ),
        Index("ix_cost_reservation_user_status_created", "user_id", "status", "created_at"),
    )


class CostProviderAttempt(Base):
    __tablename__ = "cost_provider_attempts"

    attempt_id = Column(UUIDType(), primary_key=True, default=uuid4)
    reservation_id = Column(
        UUIDType(), ForeignKey("cost_reservations.reservation_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    policy_snapshot_id = Column(
        UUIDType(), ForeignKey("cost_provider_policy_snapshots.policy_snapshot_id", ondelete="SET NULL"), nullable=True
    )
    attempt_ordinal = Column(Integer, nullable=False)
    idempotency_key = Column(String(640), nullable=False, unique=True)
    status = Column(String(30), nullable=False)
    provider = Column(String(80), nullable=False)
    requested_model = Column(String(255), nullable=False)
    resolved_model_key = Column(String(255), nullable=True)
    pricing_status = Column(String(40), nullable=False)
    rate_card_version = Column(String(40), nullable=False)
    rate_card_source = Column(String(80), nullable=False)
    rate_snapshot = Column(JSONType(), nullable=False, default=dict)
    audience_policy_snapshot = Column(JSONType(), nullable=True)
    prompt_tokens_estimate = Column(BigInteger, nullable=False)
    max_output_tokens = Column(BigInteger, nullable=True)
    output_cap_verified = Column(Boolean, nullable=False, default=False, server_default=false())
    input_ceiling_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    output_ceiling_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    known_surcharge_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    requested_hold_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    reserved_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    hard_limit_microusd = Column(BigInteger, nullable=True)
    account_spent_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    account_reserved_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    available_microusd = Column(BigInteger, nullable=True)
    admission_mode = Column(String(20), nullable=False)
    admission_decision = Column(String(30), nullable=False)
    admission_reason = Column(String(120), nullable=True)
    transport_state = Column(String(30), nullable=False, default="not_started", server_default="not_started")
    invocation_committed_at = Column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    provider_request_id = Column(String(255), nullable=True)
    response_model = Column(String(255), nullable=True)
    emitted_payload = Column(Boolean, nullable=False, default=False, server_default=false())
    failure_type = Column(String(120), nullable=True)
    failure_code = Column(String(120), nullable=True)
    retry_reason = Column(String(255), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finalized_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("reservation_id", "attempt_ordinal", name="uq_cost_provider_attempt_reservation_ordinal"),
        CheckConstraint("attempt_ordinal >= 1", name="ck_cost_provider_attempt_ordinal"),
        CheckConstraint(
            "status IN ('reserved', 'invoking', 'settled', 'released', 'denied', 'expired_unknown')",
            name="ck_cost_provider_attempt_status",
        ),
        CheckConstraint(
            "pricing_status IN ('final', 'estimated_family_rate', 'unpriced_model')",
            name="ck_cost_provider_attempt_pricing_status",
        ),
        CheckConstraint("prompt_tokens_estimate >= 0", name="ck_cost_provider_attempt_prompt_tokens"),
        CheckConstraint(
            "max_output_tokens IS NULL OR max_output_tokens >= 0",
            name="ck_cost_provider_attempt_output_tokens",
        ),
        CheckConstraint(
            "input_ceiling_microusd >= 0 AND output_ceiling_microusd >= 0 AND known_surcharge_microusd >= 0",
            name="ck_cost_provider_attempt_quote_amounts",
        ),
        CheckConstraint(
            "requested_hold_microusd >= 0 AND reserved_microusd >= 0",
            name="ck_cost_provider_attempt_reserved",
        ),
        CheckConstraint(
            "hard_limit_microusd IS NULL OR hard_limit_microusd >= 0",
            name="ck_cost_provider_attempt_hard_limit",
        ),
        CheckConstraint(
            "account_spent_microusd >= 0 AND account_reserved_microusd >= 0",
            name="ck_cost_provider_attempt_account_snapshot",
        ),
        CheckConstraint("admission_mode IN ('observe', 'hard')", name="ck_cost_provider_attempt_admission_mode"),
        CheckConstraint(
            "admission_decision IN ('admitted', 'denied', 'bypassed_observe')",
            name="ck_cost_provider_attempt_decision",
        ),
        CheckConstraint(
            "transport_state IN ('not_started', 'invoke_committed', 'response_observed')",
            name="ck_cost_provider_attempt_transport_state",
        ),
        Index("ix_cost_provider_attempt_status_lease", "status", "lease_expires_at"),
    )


class CostSettlementReceipt(Base):
    __tablename__ = "cost_settlement_receipts"

    settlement_receipt_id = Column(UUIDType(), primary_key=True, default=uuid4)
    attempt_id = Column(
        UUIDType(), ForeignKey("cost_provider_attempts.attempt_id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    idempotency_key = Column(String(700), nullable=False, unique=True)
    kind = Column(String(40), nullable=False)
    usage_quality = Column(String(40), nullable=False)
    input_tokens = Column(BigInteger, nullable=True)
    output_tokens = Column(BigInteger, nullable=True)
    cached_tokens = Column(BigInteger, nullable=True)
    cache_creation_tokens = Column(BigInteger, nullable=True)
    reserved_before_microusd = Column(BigInteger, nullable=False)
    settled_microusd = Column(BigInteger, nullable=False)
    released_microusd = Column(BigInteger, nullable=False)
    overage_microusd = Column(BigInteger, nullable=False, default=0, server_default="0")
    currency = Column(String(3), nullable=False, default="USD", server_default="USD")
    rate_card_version = Column(String(40), nullable=False)
    rate_snapshot = Column(JSONType(), nullable=False, default=dict)
    usage_snapshot = Column(JSONType(), nullable=True)
    provider_receipt = Column(JSONType(), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "kind IN ('observed', 'conservative_ceiling', 'no_transport_release')",
            name="ck_cost_settlement_receipt_kind",
        ),
        CheckConstraint(
            "usage_quality IN ('provider_reported', 'partial_reported', 'missing_after_transport', 'not_started')",
            name="ck_cost_settlement_receipt_usage_quality",
        ),
        CheckConstraint(
            "reserved_before_microusd >= 0 AND settled_microusd >= 0 AND released_microusd >= 0 AND overage_microusd >= 0",
            name="ck_cost_settlement_receipt_amounts",
        ),
        CheckConstraint("currency = 'USD'", name="ck_cost_settlement_receipt_currency"),
        Index("ix_cost_settlement_receipt_created", "created_at"),
    )
