"""Month summary builders: substitute cost, breakdowns, billing, operating cost, budgets."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from kait_os_main.db_models.cost_control import (
    CostBudgetPolicy,
    CostControlAuditEvent,
    OperatingCostEntry,
    ProviderBillingStatement,
)
from kait_os_main.schemas.cost_control import (
    ActualBillingSummary,
    BillingStatementView,
    BudgetPolicyStatus,
    CostAttributionCoverage,
    CostAuditEventView,
    CostBreakdownItem,
    ManagedCostSummary,
    OperatingCostSummary,
    OperatingCostView,
    SubstituteCostSummary,
)

from ..core.accounting import (
    _BREAKDOWN_ORDER,
    _as_decimal,
    _BreakdownAccumulator,
    _currency_to_krw,
    _money_float,
    _scope_identity,
    _UsageRecord,
)


class CostSummaryBuilderMixin:
    """Project loaded evidence into the monthly summary read model.

    Builders are pure functions of their inputs; they never touch the DB.
    """

    def _build_substitute_summary(
        self,
        records: list[_UsageRecord],
        fx_rate: Decimal | None,
    ) -> SubstituteCostSummary:
        if not records:
            return SubstituteCostSummary(
                total_usd=0,
                total_krw=0,
                status="no_usage",
                pricing_accuracy_status="no_usage",
            )
        total_usd = sum((record.cost_usd or Decimal("0") for record in records), Decimal("0"))
        by_model: dict[str, dict[str, bool]] = defaultdict(lambda: {"priced": False, "estimated": False, "unpriced": False})
        for record in records:
            state = by_model[record.model]
            if record.cost_usd is None:
                state["unpriced"] = True
            else:
                state["priced"] = True
                state["estimated"] = state["estimated"] or record.estimated
        priced_models = sum(1 for state in by_model.values() if state["priced"])
        estimated_models = sum(1 for state in by_model.values() if state["estimated"])
        unpriced_models = sum(1 for state in by_model.values() if state["unpriced"])
        priced_tokens = sum(record.priced_tokens for record in records)
        unpriced_tokens = sum(record.unpriced_tokens for record in records)

        accuracy_statuses = {record.accuracy_status for record in records}
        accuracy_reasons = list(
            dict.fromkeys(reason for record in records for reason in record.accuracy_reasons)
        )
        if unpriced_models and priced_models:
            pricing_accuracy_status = "partial"
        elif unpriced_models:
            pricing_accuracy_status = "unpriced"
        elif "unverified_override" in accuracy_statuses:
            pricing_accuracy_status = "unverified_override"
        elif any(status != "exact" for status in accuracy_statuses):
            pricing_accuracy_status = "conditional_estimate"
        else:
            pricing_accuracy_status = "exact"
        if priced_models == 0 and unpriced_models:
            status = "unpriced"
        elif unpriced_models or estimated_models:
            status = "partial"
        elif fx_rate is None:
            status = "fx_missing"
        else:
            status = "measured"
        return SubstituteCostSummary(
            total_usd=_money_float(total_usd) or 0,
            total_krw=_money_float(total_usd * fx_rate, places=2) if fx_rate is not None else None,
            priced_models=priced_models,
            estimated_models=estimated_models,
            unpriced_models=unpriced_models,
            priced_tokens=priced_tokens,
            unpriced_tokens=unpriced_tokens,
            status=status,

            pricing_accuracy_status=pricing_accuracy_status,
            accuracy_reasons=accuracy_reasons,
        )

    def _build_breakdowns(
        self,
        records: list[_UsageRecord],
        *,
        user_id: UUID,
        fx_rate: Decimal | None,
    ) -> dict[str, list[CostBreakdownItem]]:
        output: dict[str, list[CostBreakdownItem]] = {}
        for scope_type in _BREAKDOWN_ORDER:
            buckets: dict[str, _BreakdownAccumulator] = {}
            for record in records:
                scope_key, scope_label = _scope_identity(record, scope_type, user_id)
                bucket = buckets.setdefault(
                    scope_key,
                    _BreakdownAccumulator(
                        scope_type=scope_type,
                        scope_key=scope_key,
                        scope_label=scope_label,
                    ),
                )
                bucket.session_ids.add(str(record.session_id))
                bucket.priced_tokens += record.priced_tokens
                bucket.unpriced_tokens += record.unpriced_tokens
                if record.cost_usd is not None:
                    bucket.cost_usd += record.cost_usd
                    bucket.has_priced_cost = True
                    bucket.estimated = bucket.estimated or record.estimated

                    bucket.accuracy_statuses.add(record.accuracy_status)
                    bucket.accuracy_reasons.update(record.accuracy_reasons)
            items: list[CostBreakdownItem] = []
            for bucket in buckets.values():
                cost_usd = bucket.cost_usd if bucket.has_priced_cost else None
                if bucket.unpriced_tokens and not bucket.has_priced_cost:
                    status = "unpriced"
                elif bucket.unpriced_tokens or bucket.estimated:
                    status = "partial"
                elif fx_rate is None:
                    status = "fx_missing"
                else:
                    status = "measured"
                items.append(
                    CostBreakdownItem(
                        scope_type=scope_type,
                        scope_key=bucket.scope_key,
                        scope_label=bucket.scope_label,
                        session_count=len(bucket.session_ids),
                        substitute_cost_usd=_money_float(cost_usd),
                        substitute_cost_krw=(
                            _money_float(cost_usd * fx_rate, places=2)
                            if cost_usd is not None and fx_rate is not None
                            else None
                        ),
                        priced_tokens=bucket.priced_tokens,
                        unpriced_tokens=bucket.unpriced_tokens,
                        status=status,

                        pricing_accuracy_status=(
                            "partial"
                            if bucket.unpriced_tokens and bucket.has_priced_cost
                            else "unpriced"
                            if bucket.unpriced_tokens
                            else "unverified_override"
                            if "unverified_override" in bucket.accuracy_statuses
                            else "conditional_estimate"
                            if any(value != "exact" for value in bucket.accuracy_statuses)
                            else "exact"
                        ),
                        accuracy_reasons=sorted(bucket.accuracy_reasons),
                    )
                )
            items.sort(
                key=lambda item: (
                    item.substitute_cost_krw if item.substitute_cost_krw is not None else -1,
                    item.priced_tokens + item.unpriced_tokens,
                    item.scope_label,
                ),
                reverse=True,
            )
            output[scope_type] = items
        return output

    def _build_attribution_coverage(self, records: list[_UsageRecord]) -> CostAttributionCoverage:
        sessions = {record.session_id for record in records}
        attributed = {record.session_id for record in records if record.attribution_id is not None}
        projects = {record.session_id for record in records if record.project_key}
        students = {record.session_id for record in records if record.student_key}
        tasks = {record.session_id for record in records if record.task_key}
        return CostAttributionCoverage(
            sessions_with_usage=len(sessions),
            sessions_with_attribution=len(attributed),
            project_attributed_sessions=len(projects),
            student_attributed_sessions=len(students),
            task_attributed_sessions=len(tasks),
        )

    def _build_actual_billing(
        self,
        rows: list[ProviderBillingStatement],
        *,
        usage_records: list[_UsageRecord],
        fx_rate: Decimal | None,
    ) -> tuple[ActualBillingSummary, dict[str, Decimal]]:
        providers_with_usage = {record.provider for record in usage_records}
        complete_statement_krw: dict[str, Decimal] = {}
        views: list[BillingStatementView] = []
        complete_conversion_missing = False
        for row in rows:
            amount_krw = _currency_to_krw(row.currency, _as_decimal(row.amount), fx_rate)
            views.append(
                BillingStatementView(
                    statement_id=row.statement_id,
                    import_batch_id=row.import_batch_id,
                    provider=row.provider,
                    period_start=row.period_start,
                    period_end=row.period_end,
                    currency=row.currency,
                    amount=float(row.amount),
                    amount_krw=_money_float(amount_krw, places=2),
                    coverage_status=row.coverage_status,
                    source_kind=row.source_kind,
                    source_ref=row.source_ref,
                    updated_at=row.updated_at,
                )
            )
            if row.coverage_status == "complete":
                if amount_krw is None:
                    complete_conversion_missing = True
                else:
                    complete_statement_krw[row.provider] = amount_krw
        reconciled = providers_with_usage & set(complete_statement_krw)
        partial_exists = any(row.coverage_status == "partial" for row in rows)
        if not rows:
            status = "not_connected"
        elif complete_conversion_missing:
            status = "fx_missing"
        elif partial_exists or (providers_with_usage and reconciled != providers_with_usage):
            status = "partial"
        else:
            status = "complete"
        total_krw = (
            _money_float(sum(complete_statement_krw.values(), Decimal("0")), places=2)
            if complete_statement_krw and not complete_conversion_missing
            else None
        )
        return (
            ActualBillingSummary(
                status=status,
                total_krw=total_krw,
                providers_with_usage=len(providers_with_usage),
                providers_reconciled=len(reconciled),
                statements=views,
            ),
            complete_statement_krw,
        )

    def _build_operating_costs(
        self,
        rows: list[OperatingCostEntry],
        *,
        fx_rate: Decimal | None,
    ) -> OperatingCostSummary:
        if not rows:
            return OperatingCostSummary(status="not_connected", total_krw=None, entries=[])
        entries: list[OperatingCostView] = []
        converted: list[Decimal] = []
        direct_allocated: list[Decimal] = []
        shared_unallocated: list[Decimal] = []
        conversion_missing = False
        for row in rows:
            amount_krw = _currency_to_krw(row.currency, _as_decimal(row.amount), fx_rate)
            if amount_krw is None:
                conversion_missing = True
            else:
                converted.append(amount_krw)
                if row.allocation_scope_type and row.allocation_scope_key:
                    direct_allocated.append(amount_krw)
                else:
                    shared_unallocated.append(amount_krw)
            entries.append(
                OperatingCostView(
                    operating_cost_id=row.operating_cost_id,
                    import_batch_id=row.import_batch_id,
                    entry_key=row.entry_key,
                    category=row.category,
                    period_start=row.period_start,
                    period_end=row.period_end,
                    currency=row.currency,
                    amount=float(row.amount),
                    amount_krw=_money_float(amount_krw, places=2),
                    source_kind=row.source_kind,
                    source_ref=row.source_ref,
                    note=row.note,
                    allocation_scope_type=row.allocation_scope_type,
                    allocation_scope_key=row.allocation_scope_key,
                    allocation_scope_label=row.allocation_scope_label,
                )
            )
        return OperatingCostSummary(
            status="fx_missing" if conversion_missing else "measured",
            total_krw=None if conversion_missing else _money_float(sum(converted, Decimal("0")), places=2),
            direct_allocated_krw=(
                None if conversion_missing else _money_float(sum(direct_allocated, Decimal("0")), places=2)
            ),
            shared_unallocated_krw=(
                None if conversion_missing else _money_float(sum(shared_unallocated, Decimal("0")), places=2)
            ),
            entries=entries,
        )

    def _build_managed_cost(
        self,
        *,
        usage_records: list[_UsageRecord],
        complete_statement_krw: dict[str, Decimal],
        actual_billing: ActualBillingSummary,
        operating_costs: OperatingCostSummary,
        fx_rate: Decimal | None,
    ) -> ManagedCostSummary:
        provider_substitute_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        provider_has_unpriced: dict[str, bool] = defaultdict(bool)

        provider_has_estimated: dict[str, bool] = defaultdict(bool)
        for record in usage_records:
            if record.cost_usd is None:
                provider_has_unpriced[record.provider] = True
            else:
                provider_substitute_usd[record.provider] += record.cost_usd

                provider_has_estimated[record.provider] = (
                    provider_has_estimated[record.provider] or record.estimated
                )

        providers = {record.provider for record in usage_records} | set(complete_statement_krw)
        provider_total_krw = Decimal("0")
        actual_total_krw = Decimal("0")
        provider_basis_complete = True
        used_substitute = False

        substitute_accuracy_complete = True
        for provider in providers:
            if provider in complete_statement_krw:
                amount = complete_statement_krw[provider]
                provider_total_krw += amount
                actual_total_krw += amount
                continue
            substitute_usd = provider_substitute_usd.get(provider, Decimal("0"))
            if provider_has_unpriced.get(provider) or fx_rate is None:
                provider_basis_complete = False
                continue
            provider_total_krw += substitute_usd * fx_rate
            used_substitute = True

            if provider_has_estimated.get(provider):
                substitute_accuracy_complete = False

        notes: list[str] = []
        if used_substitute:
            notes.append("완전 청구서가 없는 공급자는 검증 단가표 기반 대체원가를 사용했습니다.")

        if not substitute_accuracy_complete:
            notes.append("요청별 가격 조건이 보존되지 않은 대체원가는 합계에 포함하지만 완전 확정값으로 표시하지 않습니다.")
        if any(row.coverage_status == "partial" for row in actual_billing.statements):
            notes.append("부분 청구서는 증거로만 표시하며 대체원가에 더하지 않았습니다.")
        if not provider_basis_complete:
            notes.append("미가격 사용량 또는 환율 부재로 공급자 비용 전체를 KRW로 확정할 수 없습니다.")
        if operating_costs.status == "not_connected":
            notes.append("서버·저장·지원 등 운영비 원자료가 연결되지 않아 전체 관리원가를 확정하지 않았습니다.")
        elif operating_costs.status == "fx_missing":
            notes.append("운영비 환산에 필요한 환율이 없어 전체 관리원가를 확정하지 않았습니다.")

        total_krw: Decimal | None = None
        if provider_basis_complete and operating_costs.status == "measured" and operating_costs.total_krw is not None:
            total_krw = provider_total_krw + _as_decimal(operating_costs.total_krw)
        complete = (
            total_krw is not None
            and actual_billing.status == "complete"
            and operating_costs.status == "measured"
            and not any(provider_has_unpriced.values())
            and substitute_accuracy_complete
        )
        actual_share = None
        if provider_total_krw > 0:
            actual_share = float((actual_total_krw / provider_total_krw).quantize(Decimal("0.000001")))
        basis = "complete invoices replace same-provider substitute cost; remaining providers use priced ledger usage; operating costs are separate"
        return ManagedCostSummary(
            total_krw=_money_float(total_krw, places=2),
            complete=complete,
            actual_provider_share=actual_share,
            basis=basis,
            notes=notes,
        )

    def _build_budget_statuses(
        self,
        rows: list[CostBudgetPolicy],
        *,
        breakdowns: dict[str, list[CostBreakdownItem]],
        managed_cost: ManagedCostSummary,
        user_id: UUID,
    ) -> list[BudgetPolicyStatus]:
        lookup: dict[tuple[str, str], CostBreakdownItem] = {}
        for scope_type, items in breakdowns.items():
            for item in items:
                lookup[(scope_type, item.scope_key)] = item
        output: list[BudgetPolicyStatus] = []
        for row in rows:
            if row.scope_type == "user" and row.scope_key in {str(user_id), "self", "current"}:
                usage_krw = managed_cost.total_krw
            else:
                item = lookup.get((row.scope_type, row.scope_key))
                if item is None:
                    usage_krw = 0.0
                elif item.managed_cost_krw is not None and item.allocation_status == "measured":
                    usage_krw = item.managed_cost_krw
                else:
                    usage_krw = None
            limit_krw = float(row.limit_krw)
            ratio = (float(usage_krw) / limit_krw) if usage_krw is not None and limit_krw > 0 else None
            if row.status == "disabled":
                status = "disabled"
            elif usage_krw is None:
                status = "unmeasured"
            elif ratio is not None and ratio >= 1:
                status = "exceeded"
            elif ratio is not None and ratio >= 0.8:
                status = "warning"
            else:
                status = "normal"
            output.append(
                BudgetPolicyStatus(
                    budget_policy_id=row.budget_policy_id,
                    scope_type=row.scope_type,
                    scope_key=row.scope_key,
                    scope_label=row.scope_label or row.scope_key,
                    limit_krw=limit_krw,
                    usage_krw=usage_krw,
                    usage_ratio=round(ratio, 6) if ratio is not None else None,
                    status=status,
                    enforcement_mode="monitor_only",
                    runtime_enforced=False,
                )
            )
        return output

    @staticmethod
    def _audit_view(row: CostControlAuditEvent) -> CostAuditEventView:
        return CostAuditEventView(
            audit_event_id=row.audit_event_id,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            before_state=row.before_state,
            after_state=row.after_state,
            reason=row.reason,
            created_at=row.created_at,
        )
