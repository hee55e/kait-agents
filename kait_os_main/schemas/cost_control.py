from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

CurrencyCode = Literal["USD", "KRW"]
CostScopeType = Literal["user", "institution", "course", "project", "student", "task", "session"]
CostBreakdownType = Literal[
    "user", "institution", "course", "project", "student", "task", "session", "ai", "provider", "model"
]


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _clean_sha256(value: str) -> str:
    cleaned = str(value or "").strip().lower()
    if len(cleaned) != 64 or any(character not in "0123456789abcdef" for character in cleaned):
        raise ValueError("source_sha256 must be a 64-character hexadecimal digest")
    return cleaned


def _validate_allocation_scope(scope_type: str | None, scope_key: str | None) -> tuple[str | None, str | None]:
    cleaned_key = _clean_optional(scope_key)
    if (scope_type is None) != (cleaned_key is None):
        raise ValueError("allocation_scope_type and allocation_scope_key must be provided together")
    return scope_type, cleaned_key


class SessionCostAttributionUpsert(BaseModel):
    institution_key: str | None = Field(default=None, max_length=255)
    institution_label: str | None = Field(default=None, max_length=255)
    course_key: str | None = Field(default=None, max_length=255)
    course_label: str | None = Field(default=None, max_length=255)
    project_key: str | None = Field(default=None, max_length=255)
    project_label: str | None = Field(default=None, max_length=255)
    student_key: str | None = Field(default=None, max_length=255)
    student_label: str | None = Field(default=None, max_length=255)
    task_key: str | None = Field(default=None, max_length=255)
    task_label: str | None = Field(default=None, max_length=255)
    metadata: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(..., min_length=1, max_length=2000)

    @field_validator(
        "institution_key",
        "institution_label",
        "course_key",
        "course_label",
        "project_key",
        "project_label",
        "student_key",
        "student_label",
        "task_key",
        "task_label",
        mode="before",
    )
    @classmethod
    def clean_strings(cls, value: str | None) -> str | None:
        return _clean_optional(value)


class FxRateUpsert(BaseModel):
    base_currency: CurrencyCode = "USD"
    quote_currency: CurrencyCode = "KRW"
    rate: float = Field(..., gt=0)
    effective_date: date
    source_name: str = Field(..., min_length=1, max_length=120)
    source_ref: str = Field(..., min_length=1, max_length=2000)
    verification_status: Literal["verified", "manual", "stale"] = "verified"
    reason: str = Field(..., min_length=1, max_length=2000)

    @model_validator(mode="after")
    def currencies_must_differ(self):
        if self.base_currency == self.quote_currency:
            raise ValueError("base_currency and quote_currency must differ")
        return self


class CostEvidenceImportBase(BaseModel):
    import_key: str = Field(..., min_length=1, max_length=255)
    period_start: date
    period_end: date
    source_name: str = Field(..., min_length=1, max_length=120)
    source_ref: str = Field(..., min_length=1, max_length=2000)
    source_file_name: str | None = Field(default=None, max_length=255)
    source_sha256: str
    reason: str = Field(..., min_length=1, max_length=2000)

    @field_validator("import_key", "source_name", "source_ref", mode="before")
    @classmethod
    def clean_required_strings(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("value is required")
        return cleaned

    @field_validator("source_file_name", mode="before")
    @classmethod
    def clean_optional_file_name(cls, value: str | None) -> str | None:
        return _clean_optional(value)

    @field_validator("source_sha256", mode="before")
    @classmethod
    def validate_source_sha256(cls, value: str) -> str:
        return _clean_sha256(value)

    @model_validator(mode="after")
    def validate_period(self):
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        return self


class ProviderBillingImportRow(BaseModel):
    provider: str = Field(..., min_length=1, max_length=80)
    currency: CurrencyCode
    amount: float = Field(..., ge=0)
    coverage_status: Literal["complete", "partial"]
    source_kind: Literal["invoice", "billing_export", "billing_api", "manual"]
    source_ref: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def normalize(self):
        self.provider = self.provider.strip().lower()
        if not self.provider:
            raise ValueError("provider is required")
        self.source_ref = _clean_optional(self.source_ref)
        return self


class ProviderBillingImportRequest(CostEvidenceImportBase):
    statements: list[ProviderBillingImportRow] = Field(..., min_length=1, max_length=500)

    @model_validator(mode="after")
    def reject_duplicate_provider_rows(self):
        providers = [row.provider for row in self.statements]
        if len(providers) != len(set(providers)):
            raise ValueError("provider billing import contains duplicate providers for the same period")
        return self


class OperatingCostImportRow(BaseModel):
    entry_key: str = Field(..., min_length=1, max_length=255)
    category: Literal["server", "storage", "support", "software", "other"]
    currency: CurrencyCode
    amount: float = Field(..., ge=0)
    source_kind: Literal["invoice", "billing_export", "timesheet", "manual"]
    source_ref: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)
    allocation_scope_type: CostScopeType | None = None
    allocation_scope_key: str | None = Field(default=None, max_length=255)
    allocation_scope_label: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def normalize(self):
        self.entry_key = self.entry_key.strip()
        if not self.entry_key:
            raise ValueError("entry_key is required")
        self.source_ref = _clean_optional(self.source_ref)
        self.note = _clean_optional(self.note)
        self.allocation_scope_type, self.allocation_scope_key = _validate_allocation_scope(
            self.allocation_scope_type,
            self.allocation_scope_key,
        )
        self.allocation_scope_label = _clean_optional(self.allocation_scope_label)
        if self.allocation_scope_type is None and self.allocation_scope_label is not None:
            raise ValueError("allocation_scope_label requires an allocation scope")
        return self


class OperatingCostImportRequest(CostEvidenceImportBase):
    entries: list[OperatingCostImportRow] = Field(..., min_length=1, max_length=500)

    @model_validator(mode="after")
    def reject_duplicate_entry_keys(self):
        keys = [row.entry_key for row in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("operating cost import contains duplicate entry_key values")
        return self


class ProviderBillingStatementUpsert(BaseModel):
    provider: str = Field(..., min_length=1, max_length=80)
    period_start: date
    period_end: date
    currency: CurrencyCode
    amount: float = Field(..., ge=0)
    coverage_status: Literal["complete", "partial"]
    source_kind: Literal["invoice", "billing_export", "billing_api", "manual"]
    source_ref: str = Field(..., min_length=1, max_length=2000)
    reason: str = Field(..., min_length=1, max_length=2000)

    @model_validator(mode="after")
    def validate_period(self):
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        self.provider = self.provider.strip().lower()
        return self


class OperatingCostCreate(BaseModel):
    entry_key: str = Field(..., min_length=1, max_length=255)
    category: Literal["server", "storage", "support", "software", "other"]
    period_start: date
    period_end: date
    currency: CurrencyCode
    amount: float = Field(..., ge=0)
    source_kind: Literal["invoice", "billing_export", "timesheet", "manual"]
    source_ref: str = Field(..., min_length=1, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)
    reason: str = Field(..., min_length=1, max_length=2000)

    allocation_scope_type: CostScopeType | None = None
    allocation_scope_key: str | None = Field(default=None, max_length=255)
    allocation_scope_label: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validate_period(self):
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        self.entry_key = self.entry_key.strip()
        self.source_ref = self.source_ref.strip()
        self.note = _clean_optional(self.note)
        self.allocation_scope_type, self.allocation_scope_key = _validate_allocation_scope(
            self.allocation_scope_type,
            self.allocation_scope_key,
        )
        self.allocation_scope_label = _clean_optional(self.allocation_scope_label)
        if self.allocation_scope_type is None and self.allocation_scope_label is not None:
            raise ValueError("allocation_scope_label requires an allocation scope")
        return self


class BudgetPolicyUpsert(BaseModel):
    scope_type: CostScopeType
    scope_key: str = Field(..., min_length=1, max_length=255)
    scope_label: str | None = Field(default=None, max_length=255)
    limit_krw: float = Field(..., gt=0)
    status: Literal["active", "disabled"] = "active"
    reason: str = Field(..., min_length=1, max_length=2000)

    @field_validator("scope_key", mode="before")
    @classmethod
    def clean_scope_key(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("scope_key is required")
        return cleaned


class CostMutationReceipt(BaseModel):
    entity_type: str
    entity_id: str
    action: str
    updated_at: datetime | None = None


class CostImportReceipt(BaseModel):
    import_batch_id: UUID
    import_key: str
    import_kind: Literal["provider_billing", "operating_cost"]
    action: Literal["applied", "reused"]
    row_count: int = Field(ge=1)
    created_count: int = Field(ge=0)
    updated_count: int = Field(ge=0)
    reused_count: int = Field(ge=0)
    source_sha256: str
    payload_sha256: str
    created_at: datetime


class CostPeriodDescriptor(BaseModel):
    label: str
    timezone: str
    start_at: datetime
    end_at: datetime
    start_date: date
    end_date: date


class RateCardSourceDescriptor(BaseModel):
    provider: str
    models: list[str] = Field(default_factory=list)
    source_name: str
    source_ref: str
    verified_at: date
    snapshot_file: str
    sha256: str
    pricing_conditions: list[str] = Field(default_factory=list)


class RateCardDescriptor(BaseModel):
    version: str
    source: str
    verified_at: date
    provenance_status: Literal["verified_snapshot", "unverified_override"] = "verified_snapshot"
    sources: list[RateCardSourceDescriptor] = Field(default_factory=list)


class FxRateDescriptor(BaseModel):
    status: Literal["available", "missing", "stale"]
    base_currency: str = "USD"
    quote_currency: str = "KRW"
    rate: float | None = None
    effective_date: date | None = None
    source_name: str | None = None
    source_ref: str | None = None
    verification_status: str | None = None


class CostBreakdownItem(BaseModel):
    scope_type: CostBreakdownType
    scope_key: str
    scope_label: str
    session_count: int = Field(default=0, ge=0)
    substitute_cost_usd: float | None = None
    substitute_cost_krw: float | None = None
    priced_tokens: int = Field(default=0, ge=0)
    unpriced_tokens: int = Field(default=0, ge=0)
    status: Literal["measured", "partial", "unpriced", "fx_missing"]
    pricing_accuracy_status: Literal[
        "exact", "conditional_estimate", "unverified_override", "unpriced", "partial"
    ] = "unpriced"
    accuracy_reasons: list[str] = Field(default_factory=list)
    provider_cost_krw: float | None = None
    provider_cost_basis: Literal["actual_invoice_share", "substitute_usage", "mixed", "none"] = "none"
    operating_cost_krw: float | None = None
    managed_cost_krw: float | None = None
    allocation_status: Literal["measured", "partial", "unpriced", "fx_missing", "unallocated"] = "unallocated"
    allocation_reasons: list[str] = Field(default_factory=list)


class BillingStatementView(BaseModel):
    statement_id: UUID
    import_batch_id: UUID | None = None
    provider: str
    period_start: date
    period_end: date
    currency: str
    amount: float
    amount_krw: float | None = None
    coverage_status: str
    source_kind: str
    source_ref: str
    updated_at: datetime | None = None


class OperatingCostView(BaseModel):
    operating_cost_id: UUID
    import_batch_id: UUID | None = None
    entry_key: str
    category: str
    period_start: date
    period_end: date
    currency: str
    amount: float
    amount_krw: float | None = None
    source_kind: str
    source_ref: str
    note: str | None = None
    allocation_scope_type: CostScopeType | None = None
    allocation_scope_key: str | None = None
    allocation_scope_label: str | None = None


class CostEvidenceImportView(BaseModel):
    import_batch_id: UUID
    import_key: str
    import_kind: Literal["provider_billing", "operating_cost"]
    period_start: date
    period_end: date
    source_name: str
    source_ref: str
    source_file_name: str | None = None
    source_sha256: str
    payload_sha256: str
    row_count: int
    created_count: int
    updated_count: int
    reused_count: int
    created_at: datetime


class BudgetPolicyStatus(BaseModel):
    budget_policy_id: UUID
    scope_type: CostScopeType
    scope_key: str
    scope_label: str
    limit_krw: float
    usage_krw: float | None = None
    usage_ratio: float | None = Field(default=None, ge=0)
    status: Literal["normal", "warning", "exceeded", "unmeasured", "disabled"]
    enforcement_mode: Literal["monitor_only"] = "monitor_only"
    runtime_enforced: bool = False


class CostAttributionCoverage(BaseModel):
    sessions_with_usage: int = Field(default=0, ge=0)
    sessions_with_attribution: int = Field(default=0, ge=0)
    project_attributed_sessions: int = Field(default=0, ge=0)
    student_attributed_sessions: int = Field(default=0, ge=0)
    task_attributed_sessions: int = Field(default=0, ge=0)


class SubstituteCostSummary(BaseModel):
    total_usd: float = Field(default=0, ge=0)
    total_krw: float | None = Field(default=None, ge=0)
    priced_models: int = Field(default=0, ge=0)
    estimated_models: int = Field(default=0, ge=0)
    unpriced_models: int = Field(default=0, ge=0)
    priced_tokens: int = Field(default=0, ge=0)
    unpriced_tokens: int = Field(default=0, ge=0)
    status: Literal["measured", "partial", "unpriced", "fx_missing", "no_usage"]
    pricing_accuracy_status: Literal[
        "exact", "conditional_estimate", "unverified_override", "unpriced", "partial", "no_usage"
    ] = "no_usage"
    accuracy_reasons: list[str] = Field(default_factory=list)


class ActualBillingSummary(BaseModel):
    status: Literal["not_connected", "partial", "complete", "fx_missing"]
    total_krw: float | None = Field(default=None, ge=0)
    providers_with_usage: int = Field(default=0, ge=0)
    providers_reconciled: int = Field(default=0, ge=0)
    statements: list[BillingStatementView] = Field(default_factory=list)


class OperatingCostSummary(BaseModel):
    status: Literal["not_connected", "measured", "fx_missing"]
    total_krw: float | None = Field(default=None, ge=0)
    direct_allocated_krw: float | None = Field(default=None, ge=0)
    shared_unallocated_krw: float | None = Field(default=None, ge=0)
    entries: list[OperatingCostView] = Field(default_factory=list)


class CostAuditEventView(BaseModel):
    audit_event_id: UUID
    action: str
    entity_type: str
    entity_id: str
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    reason: str
    created_at: datetime


class ManagedCostSummary(BaseModel):
    total_krw: float | None = Field(default=None, ge=0)
    complete: bool = False
    actual_provider_share: float | None = Field(default=None, ge=0, le=1)
    basis: str
    notes: list[str] = Field(default_factory=list)
    allocation_status: Literal["complete", "partial", "unavailable"] = "unavailable"
    allocation_reasons: list[str] = Field(default_factory=list)


class CostControlSummaryResponse(BaseModel):
    generated_at: datetime
    period: CostPeriodDescriptor
    rate_card: RateCardDescriptor
    fx: FxRateDescriptor
    managed_cost: ManagedCostSummary
    actual_billing: ActualBillingSummary
    substitute_cost: SubstituteCostSummary
    operating_costs: OperatingCostSummary
    evidence_imports: list[CostEvidenceImportView] = Field(default_factory=list)
    budgets: list[BudgetPolicyStatus] = Field(default_factory=list)
    attribution: CostAttributionCoverage
    breakdowns: dict[str, list[CostBreakdownItem]] = Field(default_factory=dict)
    audit_events: list[CostAuditEventView] = Field(default_factory=list)
    data_status: list[str] = Field(default_factory=list)
