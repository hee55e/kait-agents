from __future__ import annotations

from dataclasses import dataclass

from .contracts import AdmissionDecision


class CostControlError(RuntimeError):
    """Base error for the independent monetary cost-control authority."""


class CostControlConflictError(CostControlError):
    """An idempotency identity was reused with incompatible immutable facts."""


class CostControlUnavailableError(CostControlError):
    """The monetary authority cannot prove a safe durable outcome."""


class CostSettlementInvariantError(CostControlError):
    """A persisted balance/attempt invariant prevents safe settlement."""


@dataclass(eq=False)
class CostAdmissionDenied(CostControlError):
    decision: AdmissionDecision

    def __str__(self) -> str:
        return f"cost admission denied: {self.decision.reason or 'unspecified'}"


__all__ = [
    "CostAdmissionDenied",
    "CostControlConflictError",
    "CostControlError",
    "CostControlUnavailableError",
    "CostSettlementInvariantError",
]
