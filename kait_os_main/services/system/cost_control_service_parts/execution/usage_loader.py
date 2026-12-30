"""Read-model loaders: priced ledger usage and month-scoped evidence rows."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.cost_control import (
    CostBudgetPolicy,
    CostControlAuditEvent,
    CostEvidenceImportBatch,
    OperatingCostEntry,
    ProviderBillingStatement,
    SessionCostAttribution,
)
from kait_os_main.db_models.token_ledger import TokenLedgerEntry

from ..core.accounting import (
    _as_decimal,
    _billable_token_count,
    _bind_datetime,
    _dialect_name,
    _MonthWindow,
    _UsageRecord,
)


class CostUsageLoaderMixin:
    """Load the token ledger usage and month-scoped evidence rows for one user.

    The token ledger stays the usage evidence owner; this mixin only prices
    each grouped row through the shared token-billing facade.
    """

    async def _load_usage_records(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
    ) -> list[_UsageRecord]:
        token_usage = TokenLedgerEntry.token_usage
        model_expr = func.coalesce(
            token_usage["prompt"]["model"].as_string(),
            token_usage["model"].as_string(),
            "",
        )
        cache_creation_expr = func.coalesce(
            token_usage["totals"]["cache_creation_tokens"].as_integer(),
            token_usage["totals"]["cache_creation_input_tokens"].as_integer(),
            token_usage["usage"]["cache_creation_tokens"].as_integer(),
            token_usage["usage"]["cache_creation_input_tokens"].as_integer(),
            token_usage["cache_creation_tokens"].as_integer(),
            token_usage["cache_creation_input_tokens"].as_integer(),
            0,
        )
        dialect = _dialect_name(db)
        stmt = (
            select(
                TokenLedgerEntry.session_id.label("session_id"),
                TokenLedgerEntry.ai_instance_id.label("ai_instance_id"),
                AIInstance.name.label("ai_name"),
                ChatSession.name.label("session_name"),
                SessionCostAttribution.attribution_id.label("attribution_id"),
                SessionCostAttribution.institution_key.label("institution_key"),
                SessionCostAttribution.institution_label.label("institution_label"),
                SessionCostAttribution.course_key.label("course_key"),
                SessionCostAttribution.course_label.label("course_label"),
                SessionCostAttribution.project_key.label("project_key"),
                SessionCostAttribution.project_label.label("project_label"),
                SessionCostAttribution.student_key.label("student_key"),
                SessionCostAttribution.student_label.label("student_label"),
                SessionCostAttribution.task_key.label("task_key"),
                SessionCostAttribution.task_label.label("task_label"),
                model_expr.label("model"),
                func.sum(TokenLedgerEntry.input_tokens).label("input_tokens"),
                func.sum(TokenLedgerEntry.output_tokens).label("output_tokens"),
                func.sum(TokenLedgerEntry.cached_tokens).label("cached_tokens"),
                func.sum(cache_creation_expr).label("cache_creation_tokens"),
                func.sum(TokenLedgerEntry.reasoning_tokens).label("reasoning_tokens"),
            )
            .select_from(TokenLedgerEntry)
            .outerjoin(
                ChatSession,
                and_(
                    ChatSession.session_id == TokenLedgerEntry.session_id,
                    ChatSession.user_id == TokenLedgerEntry.user_id,
                ),
            )
            .outerjoin(
                AIInstance,
                and_(
                    AIInstance.ai_instance_id == TokenLedgerEntry.ai_instance_id,
                    AIInstance.user_id == TokenLedgerEntry.user_id,
                ),
            )
            .outerjoin(
                SessionCostAttribution,
                and_(
                    SessionCostAttribution.session_id == TokenLedgerEntry.session_id,
                    SessionCostAttribution.user_id == TokenLedgerEntry.user_id,
                ),
            )
            .where(
                TokenLedgerEntry.user_id == user_id,
                TokenLedgerEntry.created_at >= _bind_datetime(window.start_at, dialect=dialect),
                TokenLedgerEntry.created_at < _bind_datetime(window.end_at, dialect=dialect),
            )
            .group_by(
                TokenLedgerEntry.session_id,
                TokenLedgerEntry.ai_instance_id,
                AIInstance.name,
                ChatSession.name,
                SessionCostAttribution.attribution_id,
                SessionCostAttribution.institution_key,
                SessionCostAttribution.institution_label,
                SessionCostAttribution.course_key,
                SessionCostAttribution.course_label,
                SessionCostAttribution.project_key,
                SessionCostAttribution.project_label,
                SessionCostAttribution.student_key,
                SessionCostAttribution.student_label,
                SessionCostAttribution.task_key,
                SessionCostAttribution.task_label,
                model_expr,
            )
        )
        rows = (await db.execute(stmt)).mappings().all()
        records: list[_UsageRecord] = []
        for row in rows:
            model = str(row.get("model") or "").strip()
            usage = {
                "input_tokens": max(int(row.get("input_tokens") or 0), 0),
                "output_tokens": max(int(row.get("output_tokens") or 0), 0),
                "cached_tokens": max(int(row.get("cached_tokens") or 0), 0),
                "cache_creation_tokens": max(int(row.get("cache_creation_tokens") or 0), 0),
                "reasoning_tokens": max(int(row.get("reasoning_tokens") or 0), 0),
            }
            billing = build_token_billing_payload(
                usage=usage,
                model_name=model or None,
                scope="month",
            ) or {}
            provider = str(billing.get("provider") or "").strip().lower() or "unknown"
            raw_cost = billing.get("cost_usd")
            cost_usd = _as_decimal(raw_cost) if isinstance(raw_cost, (int, float, Decimal)) else None
            billable_tokens = _billable_token_count(provider=provider, usage=usage)
            records.append(
                _UsageRecord(
                    session_id=row["session_id"],
                    session_name=str(row.get("session_name") or "").strip() or None,
                    ai_instance_id=row.get("ai_instance_id"),
                    ai_name=str(row.get("ai_name") or "").strip() or None,
                    attribution_id=row.get("attribution_id"),
                    institution_key=row.get("institution_key"),
                    institution_label=row.get("institution_label"),
                    course_key=row.get("course_key"),
                    course_label=row.get("course_label"),
                    project_key=row.get("project_key"),
                    project_label=row.get("project_label"),
                    student_key=row.get("student_key"),
                    student_label=row.get("student_label"),
                    task_key=row.get("task_key"),
                    task_label=row.get("task_label"),
                    model=model or "(unrecorded)",
                    provider=provider,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    cached_tokens=usage["cached_tokens"],
                    cache_creation_tokens=usage["cache_creation_tokens"],
                    reasoning_tokens=usage["reasoning_tokens"],
                    cost_usd=cost_usd,
                    estimated=cost_usd is not None and str(billing.get("status") or "") != "final",

                    accuracy_status=str(billing.get("accuracy_status") or "unpriced"),
                    accuracy_reasons=tuple(str(reason) for reason in billing.get("accuracy_reasons") or []),
                    pricing_conditions=dict(billing.get("pricing_conditions") or {}),
                    rate_card_provenance=billing.get("rate_card_provenance"),
                    priced_tokens=billable_tokens if cost_usd is not None else 0,
                    unpriced_tokens=billable_tokens if cost_usd is None else 0,
                )
            )
        return records

    async def _load_billing_statements(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
    ) -> list[ProviderBillingStatement]:
        stmt = (
            select(ProviderBillingStatement)
            .where(
                ProviderBillingStatement.user_id == user_id,
                ProviderBillingStatement.period_start == window.start_date,
                ProviderBillingStatement.period_end == window.end_date,
            )
            .order_by(ProviderBillingStatement.provider.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def _load_operating_costs(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
    ) -> list[OperatingCostEntry]:
        stmt = (
            select(OperatingCostEntry)
            .where(
                OperatingCostEntry.user_id == user_id,
                OperatingCostEntry.period_start == window.start_date,
                OperatingCostEntry.period_end == window.end_date,
            )
            .order_by(OperatingCostEntry.category.asc(), OperatingCostEntry.entry_key.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def _load_evidence_imports(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
    ) -> list[CostEvidenceImportBatch]:
        stmt = (
            select(CostEvidenceImportBatch)
            .where(
                CostEvidenceImportBatch.user_id == user_id,
                CostEvidenceImportBatch.period_start == window.start_date,
                CostEvidenceImportBatch.period_end == window.end_date,
            )
            .order_by(CostEvidenceImportBatch.created_at.desc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def _load_budget_policies(self, db: AsyncSession, *, user_id: UUID) -> list[CostBudgetPolicy]:
        stmt = (
            select(CostBudgetPolicy)
            .where(CostBudgetPolicy.user_id == user_id)
            .order_by(CostBudgetPolicy.scope_type.asc(), CostBudgetPolicy.scope_key.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def _load_audit_events(self, db: AsyncSession, *, user_id: UUID) -> list[CostControlAuditEvent]:
        stmt = (
            select(CostControlAuditEvent)
            .where(CostControlAuditEvent.user_id == user_id)
            .order_by(CostControlAuditEvent.created_at.desc())
            .limit(50)
        )
        return list((await db.execute(stmt)).scalars().all())
