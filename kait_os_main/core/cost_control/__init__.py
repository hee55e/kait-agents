"""Processor-LLM monetary cost-control authority.

This package owns USD micro-unit admission and settlement for
``coverage_scope=processor_llm_only``.  Dashboard/token-billing projections stay
separate and are pricing/evidence inputs only.
"""

from .contracts import (
    AdmissionDecision,
    AttemptUsageReceipt,
    AudienceContext,
    BudgetAccountSpec,
    LogicalCallContext,
    MonetaryRateSnapshot,
    PricingQuote,
    SettlementReceipt,
)
from .lifecycle import AttemptLifecycleRecorder, AttemptLifecycleSnapshot
from .service import MonetaryCostControlService

__all__ = [
    "AdmissionDecision",
    "AttemptLifecycleRecorder",
    "AttemptLifecycleSnapshot",
    "AttemptUsageReceipt",
    "AudienceContext",
    "BudgetAccountSpec",
    "LogicalCallContext",
    "MonetaryCostControlService",
    "MonetaryRateSnapshot",
    "PricingQuote",
    "SettlementReceipt",
]
