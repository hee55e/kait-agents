from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Mapping

from .contracts import AudienceContext


@dataclass(frozen=True)
class AudiencePolicyDecision:
    allowed: bool
    reason: str
    snapshot: dict[str, Any] | None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def evaluate_audience_policy(
    policy: Any | None,
    *,
    context: AudienceContext | None,
    now: datetime,
    required: bool,
) -> AudiencePolicyDecision:
    if policy is None:
        return AudiencePolicyDecision(
            allowed=not required,
            reason="provider_policy_unavailable" if required else "provider_policy_not_required",
            snapshot=None,
        )

    now_utc = _as_utc(now) or now
    effective_at = _as_utc(getattr(policy, "effective_at", None))
    expires_at = _as_utc(getattr(policy, "expires_at", None))
    if getattr(policy, "status", None) != "active":
        return AudiencePolicyDecision(False, "provider_policy_inactive", None)
    if effective_at is not None and effective_at > now_utc:
        return AudiencePolicyDecision(False, "provider_policy_not_effective", None)
    if expires_at is not None and expires_at <= now_utc:
        return AudiencePolicyDecision(False, "provider_policy_expired", None)

    audience = context or AudienceContext()
    rule = str(getattr(policy, "audience_rule", ""))
    minimum_age = getattr(policy, "minimum_age", None)
    allowed = False
    reason = "provider_audience_denied"
    if rule == "adult_only":
        allowed = audience.age is not None and minimum_age is not None and audience.age >= minimum_age
        reason = "provider_audience_allowed" if allowed else "adult_age_not_verified"
    elif rule == "minor_with_guardian":
        adult = audience.age is not None and minimum_age is not None and audience.age >= minimum_age
        guardian = bool(audience.guardian_consent_ref)
        allowed = adult or guardian
        reason = "provider_audience_allowed" if allowed else "guardian_consent_not_verified"
    elif rule == "institution_managed":
        managed = audience.institution_managed is True
        contract_required = bool(getattr(policy, "institution_contract_required", False))
        contract_ok = bool(audience.institution_contract_ref) or not contract_required
        allowed = managed and contract_ok
        reason = "provider_audience_allowed" if allowed else "institution_contract_not_verified"
    elif rule == "contract_exception":
        expected = str(getattr(policy, "contract_exception_ref", "") or "")
        allowed = bool(expected) and audience.contract_exception_ref == expected
        reason = "provider_audience_allowed" if allowed else "contract_exception_not_verified"

    snapshot: Mapping[str, Any] = {
        "policy_snapshot_id": str(getattr(policy, "policy_snapshot_id", "")),
        "snapshot_key": getattr(policy, "snapshot_key", None),
        "provider": getattr(policy, "provider", None),
        "audience_rule": rule,
        "minimum_age": minimum_age,
        "guardian_consent_required": bool(getattr(policy, "guardian_consent_required", False)),
        "institution_contract_required": bool(getattr(policy, "institution_contract_required", False)),
        "source_name": getattr(policy, "source_name", None),
        "source_ref": getattr(policy, "source_ref", None),
        "source_sha256": getattr(policy, "source_sha256", None),
        "reviewed_at": _as_utc(getattr(policy, "reviewed_at", None)).isoformat()
        if getattr(policy, "reviewed_at", None)
        else None,
        "effective_at": effective_at.isoformat() if effective_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
        "decision_reason": reason,
    }
    return AudiencePolicyDecision(allowed, reason, dict(snapshot))


__all__ = ["AudiencePolicyDecision", "evaluate_audience_policy"]
