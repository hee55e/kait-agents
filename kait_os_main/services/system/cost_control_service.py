"""UTC calendar-month cost-control accounting service.

The token ledger remains the usage evidence owner.  This service builds a monthly
read model from that ledger, prices it through the shared token-billing facade,
and reconciles it with explicit invoices, operating costs, FX evidence, durable
session attribution, monitor-only budgets, and audit events.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.token_billing_parts.contracts.constants import (
    _RATE_CARD_ENV_KEY,
    _RATE_CARD_VERSION,
)
from kait_os_main.core.common.token_billing_parts.contracts.rate_card_provenance import (
    get_rate_card_sources,
)
from kait_os_main.schemas.cost_control import (
    CostControlSummaryResponse,
    CostPeriodDescriptor,
    RateCardDescriptor,
)
from kait_os_main.services.system.fx_rate_feed import FxRateQuote, fetch_usd_krw_quote
from kait_os_main.utils.datetime_utils import get_utc_now

from .cost_control_service_parts import (
    _FX_REFRESH_COOLDOWN_SECONDS,
    CostAllocationMixin,
    CostControlConflictError,
    CostControlNotFoundError,
    CostEvidenceImportMixin,
    CostFxRateMixin,
    CostMutationMixin,
    CostSummaryBuilderMixin,
    CostUsageLoaderMixin,
    _import_batch_view,
    _month_window,
)


class CostControlService(
    CostUsageLoaderMixin,
    CostFxRateMixin,
    CostSummaryBuilderMixin,
    CostAllocationMixin,
    CostEvidenceImportMixin,
    CostMutationMixin,
):
    """Monthly cost-control facade.

    ``get_monthly_summary`` orchestrates the loaders and builders that live in
    ``cost_control_service_parts``; import and mutation entry points are
    inherited from the mixins unchanged.
    """

    def __init__(
        self,
        *,
        now_factory: Callable[[], datetime] = get_utc_now,
        fx_quote_fetcher: Callable[[], Awaitable[FxRateQuote]] | None = fetch_usd_krw_quote,
        fx_refresh_cooldown_seconds: float = _FX_REFRESH_COOLDOWN_SECONDS,
    ) -> None:
        self._now_factory = now_factory
        self._fx_quote_fetcher = fx_quote_fetcher
        self._fx_refresh_cooldown_seconds = fx_refresh_cooldown_seconds
        self._fx_refresh_attempts: dict[UUID, float] = {}

    async def get_monthly_summary(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        month: date | None = None,
    ) -> CostControlSummaryResponse:
        now_utc = self._now_factory()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)
        else:
            now_utc = now_utc.astimezone(UTC)
        window = _month_window(month, now_utc)

        fx_row = await self._load_fx_rate(db, user_id=user_id, window=window)
        refreshed_fx_row = await self._maybe_refresh_fx_rate(
            db, user_id=user_id, window=window, fx_row=fx_row, now_utc=now_utc
        )
        if refreshed_fx_row is not None:
            fx_row = refreshed_fx_row
        fx_descriptor, usable_fx_rate = self._build_fx_descriptor(fx_row, window=window)
        usage_records = await self._load_usage_records(db, user_id=user_id, window=window)
        substitute_summary = self._build_substitute_summary(usage_records, usable_fx_rate)
        breakdowns = self._build_breakdowns(usage_records, user_id=user_id, fx_rate=usable_fx_rate)
        attribution = self._build_attribution_coverage(usage_records)

        statement_rows = await self._load_billing_statements(db, user_id=user_id, window=window)
        actual_billing, complete_statement_krw = self._build_actual_billing(
            statement_rows,
            usage_records=usage_records,
            fx_rate=usable_fx_rate,
        )
        operating_rows = await self._load_operating_costs(db, user_id=user_id, window=window)
        operating_costs = self._build_operating_costs(operating_rows, fx_rate=usable_fx_rate)
        managed_cost = self._build_managed_cost(
            usage_records=usage_records,
            complete_statement_krw=complete_statement_krw,
            actual_billing=actual_billing,
            operating_costs=operating_costs,
            fx_rate=usable_fx_rate,
        )
        allocation_status, allocation_reasons = self._apply_cost_allocations(
            breakdowns,
            usage_records=usage_records,
            complete_statement_krw=complete_statement_krw,
            billing_rows=statement_rows,
            operating_rows=operating_rows,
            user_id=user_id,
            fx_rate=usable_fx_rate,
        )
        managed_cost.allocation_status = allocation_status
        managed_cost.allocation_reasons = allocation_reasons

        import_rows = await self._load_evidence_imports(db, user_id=user_id, window=window)
        evidence_imports = [_import_batch_view(row) for row in import_rows]
        policy_rows = await self._load_budget_policies(db, user_id=user_id)
        budgets = self._build_budget_statuses(
            policy_rows,
            breakdowns=breakdowns,
            managed_cost=managed_cost,
            user_id=user_id,
        )
        audit_rows = await self._load_audit_events(db, user_id=user_id)
        audit_events = [self._audit_view(row) for row in audit_rows]

        data_status: list[str] = []
        if fx_descriptor.status == "missing":
            data_status.append("fx_not_connected")
        elif fx_descriptor.status == "stale":
            data_status.append("fx_stale_not_used")
        if substitute_summary.unpriced_models:
            data_status.append("unpriced_usage_excluded")

        if substitute_summary.pricing_accuracy_status in {"conditional_estimate", "partial"}:
            data_status.append("substitute_cost_conditional_estimate")
        elif substitute_summary.pricing_accuracy_status == "unverified_override":
            data_status.append("substitute_cost_unverified_override")
        if actual_billing.status == "not_connected":
            data_status.append("provider_billing_not_connected")
        elif actual_billing.status == "partial":
            data_status.append("provider_billing_partial_not_added")
        elif actual_billing.status == "fx_missing":
            data_status.append("provider_billing_fx_missing")
        if operating_costs.status == "not_connected":
            data_status.append("operating_costs_not_connected")
        elif operating_costs.status == "fx_missing":
            data_status.append("operating_costs_fx_missing")
        if attribution.sessions_with_attribution < attribution.sessions_with_usage:
            data_status.append("session_attribution_incomplete")
        if budgets:
            data_status.append("budgets_monitor_only_not_runtime_enforced")

        override_active = bool(str(os.getenv(_RATE_CARD_ENV_KEY, "")).strip())
        rate_card_sources = [] if override_active else get_rate_card_sources()

        return CostControlSummaryResponse(
            generated_at=now_utc,
            period=CostPeriodDescriptor(
                label=window.start_date.strftime("%Y-%m"),
                timezone="UTC",
                start_at=window.start_at,
                end_at=window.end_at,
                start_date=window.start_date,
                end_date=window.end_date,
            ),
            rate_card=RateCardDescriptor(
                version=_RATE_CARD_VERSION,
                source=(
                    f"environment override ({_RATE_CARD_ENV_KEY})"
                    if override_active
                    else "verified provider pricing snapshot"
                ),
                verified_at=date.fromisoformat(_RATE_CARD_VERSION),
                provenance_status="unverified_override" if override_active else "verified_snapshot",
                sources=rate_card_sources,
            ),
            fx=fx_descriptor,
            managed_cost=managed_cost,
            actual_billing=actual_billing,
            substitute_cost=substitute_summary,
            operating_costs=operating_costs,
            evidence_imports=evidence_imports,
            budgets=budgets,
            attribution=attribution,
            breakdowns=breakdowns,
            audit_events=audit_events,
            data_status=data_status,
        )

_cost_control_service = CostControlService()


def get_cost_control_service() -> CostControlService:
    return _cost_control_service


__all__ = [
    "CostControlConflictError",
    "CostControlNotFoundError",
    "CostControlService",
    "get_cost_control_service",
]
