from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Mapping
from uuid import UUID

CoverageScope = Literal["processor_llm_only"]
EnforcementMode = Literal["observe", "hard"]
PricingStatus = Literal["final", "estimated_family_rate", "unpriced_model"]
UsageQuality = Literal[
    "provider_reported",
    "partial_reported",
    "missing_after_transport",
    "not_started",
]
SettlementKind = Literal["observed", "conservative_ceiling", "no_transport_release"]


@dataclass(frozen=True)
class BudgetAccountSpec:
    user_id: UUID
    period_key: str
    period_start: datetime
    period_end: datetime
    enforcement_effective_at: datetime
    enforcement_mode: EnforcementMode = "observe"
    soft_limit_microusd: int | None = None
    hard_limit_microusd: int | None = None
    allow_estimated_pricing: bool = False
    coverage_scope: CoverageScope = "processor_llm_only"
    currency: Literal["USD"] = "USD"


@dataclass(frozen=True)
class BudgetAccountState:
    budget_account_id: UUID
    user_id: UUID
    period_key: str
    period_start: datetime
    period_end: datetime
    enforcement_effective_at: datetime
    enforcement_mode: EnforcementMode
    soft_limit_microusd: int | None
    hard_limit_microusd: int | None
    spent_microusd: int
    reserved_microusd: int
    allow_estimated_pricing: bool
    coverage_scope: CoverageScope
    currency: Literal["USD"] = "USD"

    @property
    def available_microusd(self) -> int | None:
        if self.hard_limit_microusd is None:
            return None
        return self.hard_limit_microusd - self.spent_microusd - self.reserved_microusd


@dataclass(frozen=True)
class ReservationHandle:
    reservation_id: UUID
    budget_account_id: UUID
    user_id: UUID
    idempotency_key: str
    status: Literal["open", "closed", "denied", "expired"]
    attempt_count: int
    expires_at: datetime
    replayed: bool = False


@dataclass(frozen=True)
class LogicalCallContext:
    user_id: UUID
    idempotency_key: str
    step: int
    logical_iteration: int
    execution_id: UUID | None = None
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    processor_id: UUID | None = None
    turn_id: str | None = None
    recursion_id: str | None = None
    expires_at: datetime | None = None
    coverage_scope: CoverageScope = "processor_llm_only"


@dataclass(frozen=True)
class AudienceContext:
    """Explicit caller-supplied audience facts; never inferred from prompt text."""

    age: int | None = None
    guardian_consent_ref: str | None = None
    institution_managed: bool | None = None
    institution_contract_ref: str | None = None
    contract_exception_ref: str | None = None


@dataclass(frozen=True)
class MonetaryRateSnapshot:
    provider: str
    requested_model: str
    resolved_model_key: str | None
    pricing_status: PricingStatus
    rate_card_version: str
    rate_card_source: str
    input_per_million: str | None
    output_per_million: str | None
    cached_input_per_million: str | None = None
    cache_write_per_million: str | None = None
    worst_case_input_per_million: str | None = None
    additive_cache: bool = False
    pricing_conditions: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "requested_model": self.requested_model,
            "resolved_model_key": self.resolved_model_key,
            "pricing_status": self.pricing_status,
            "rate_card_version": self.rate_card_version,
            "rate_card_source": self.rate_card_source,
            "input_per_million": self.input_per_million,
            "output_per_million": self.output_per_million,
            "cached_input_per_million": self.cached_input_per_million,
            "cache_write_per_million": self.cache_write_per_million,
            "worst_case_input_per_million": self.worst_case_input_per_million,
            "additive_cache": self.additive_cache,
            "pricing_conditions": dict(self.pricing_conditions),
            "provenance": dict(self.provenance) if self.provenance is not None else None,
        }


@dataclass(frozen=True)
class PricingQuote:
    rate_snapshot: MonetaryRateSnapshot
    prompt_tokens_estimate: int
    max_output_tokens: int | None
    output_cap_verified: bool
    input_ceiling_microusd: int
    output_ceiling_microusd: int
    known_surcharge_microusd: int = 0
    hold_microusd: int | None = None
    unavailable_reason: str | None = None

    @property
    def pricing_status(self) -> PricingStatus:
        return self.rate_snapshot.pricing_status


@dataclass(frozen=True)
class AttemptUsageReceipt:
    quality: UsageQuality
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cache_creation_tokens: int | None = None
    provider_request_id: str | None = None
    response_model: str | None = None
    raw_usage: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class AdmissionDecision:
    admitted: bool
    decision: Literal["admitted", "denied", "bypassed_observe"]
    reason: str | None
    budget_account_id: UUID
    reservation_id: UUID
    attempt_id: UUID
    attempt_ordinal: int
    requested_hold_microusd: int
    hard_limit_microusd: int | None
    spent_microusd: int
    reserved_microusd: int
    available_microusd: int | None
    pricing_status: PricingStatus
    retryable_after_budget_change: bool = False
    replayed: bool = False


@dataclass(frozen=True)
class SettlementReceipt:
    settlement_receipt_id: UUID
    attempt_id: UUID
    kind: SettlementKind
    usage_quality: UsageQuality
    reserved_before_microusd: int
    settled_microusd: int
    released_microusd: int
    overage_microusd: int
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    cache_creation_tokens: int | None
    replayed: bool = False


@dataclass(frozen=True)
class ProviderPolicySnapshotInput:
    user_id: UUID
    snapshot_key: str
    provider: str
    audience_rule: Literal[
        "adult_only",
        "minor_with_guardian",
        "institution_managed",
        "contract_exception",
    ]
    source_name: str
    source_ref: str
    reviewed_at: datetime
    minimum_age: int | None = None
    guardian_consent_required: bool = False
    institution_contract_required: bool = False
    contract_exception_ref: str | None = None
    source_sha256: str | None = None
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    policy_snapshot: Mapping[str, Any] = field(default_factory=dict)
    created_by_user_id: UUID | None = None


__all__ = [
    "AdmissionDecision",
    "AttemptUsageReceipt",
    "AudienceContext",
    "BudgetAccountSpec",
    "BudgetAccountState",
    "CoverageScope",
    "EnforcementMode",
    "LogicalCallContext",
    "MonetaryRateSnapshot",
    "PricingQuote",
    "PricingStatus",
    "ReservationHandle",
    "ProviderPolicySnapshotInput",
    "SettlementKind",
    "SettlementReceipt",
    "UsageQuality",
]
