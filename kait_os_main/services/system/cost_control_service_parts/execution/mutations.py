"""Audited single-row mutations: attribution, FX rate, statements, operating cost, budgets."""
# quality-gate: allow-any because=audit/snapshot state is JSON-compatible untyped data at this boundary; code moved verbatim from cost_control_service.py (cost_control_service split), annotation-level Any count unchanged

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.cost_control import (
    CostBudgetPolicy,
    CostControlAuditEvent,
    CostFxRate,
    OperatingCostEntry,
    ProviderBillingStatement,
    SessionCostAttribution,
)
from kait_os_main.schemas.cost_control import (
    BudgetPolicyUpsert,
    CostMutationReceipt,
    FxRateUpsert,
    OperatingCostCreate,
    ProviderBillingStatementUpsert,
    SessionCostAttributionUpsert,
)

from ..core.accounting import _canonical_decimal_text, _json_compatible, _snapshot
from ..core.errors import CostControlConflictError, CostControlNotFoundError


class CostMutationMixin:
    """Owner-scoped upserts that always leave a before/after audit event."""

    async def upsert_session_attribution(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        session_id: UUID,
        payload: SessionCostAttributionUpsert,
    ) -> CostMutationReceipt:
        owned_session = (
            await db.execute(
                select(ChatSession.session_id).where(
                    ChatSession.session_id == session_id,
                    ChatSession.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if owned_session is None:
            raise CostControlNotFoundError("해당 사용자 범위의 세션을 찾을 수 없습니다.")
        row = (
            await db.execute(
                select(SessionCostAttribution).where(
                    SessionCostAttribution.user_id == user_id,
                    SessionCostAttribution.session_id == session_id,
                )
            )
        ).scalar_one_or_none()
        fields = (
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
            "attribution_metadata",
        )
        before_state = _snapshot(row, fields) if row is not None else None
        action = "update" if row is not None else "create"
        if row is None:
            row = SessionCostAttribution(user_id=user_id, session_id=session_id)
            db.add(row)
        for field_name in fields[:-1]:
            setattr(row, field_name, getattr(payload, field_name))
        row.attribution_metadata = dict(payload.metadata)
        row.updated_by_user_id = actor_user_id
        await db.flush()
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action=f"session_attribution.{action}",
            entity_type="session_cost_attribution",
            entity_id=str(row.attribution_id),
            before_state=before_state,
            after_state=_snapshot(row, fields),
            reason=payload.reason,
        )
        return CostMutationReceipt(
            entity_type="session_cost_attribution",
            entity_id=str(row.attribution_id),
            action=action,
            updated_at=row.updated_at,
        )

    async def upsert_fx_rate(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID | None,
        payload: FxRateUpsert,
    ) -> CostMutationReceipt:
        row = (
            await db.execute(
                select(CostFxRate).where(
                    CostFxRate.user_id == user_id,
                    CostFxRate.base_currency == payload.base_currency,
                    CostFxRate.quote_currency == payload.quote_currency,
                    CostFxRate.effective_date == payload.effective_date,
                    CostFxRate.source_name == payload.source_name,
                )
            )
        ).scalar_one_or_none()
        fields = ("base_currency", "quote_currency", "rate", "effective_date", "source_name", "source_ref", "verification_status")
        before_state = _snapshot(row, fields) if row is not None else None
        action = "update" if row is not None else "create"
        if row is None:
            row = CostFxRate(
                user_id=user_id,
                base_currency=payload.base_currency,
                quote_currency=payload.quote_currency,
                effective_date=payload.effective_date,
                source_name=payload.source_name,
            )
            db.add(row)
        row.rate = Decimal(str(payload.rate))
        row.source_ref = payload.source_ref
        row.verification_status = payload.verification_status
        row.imported_by_user_id = actor_user_id
        await db.flush()
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action=f"fx_rate.{action}",
            entity_type="cost_fx_rate",
            entity_id=str(row.fx_rate_id),
            before_state=before_state,
            after_state=_snapshot(row, fields),
            reason=payload.reason,
        )
        return CostMutationReceipt(entity_type="cost_fx_rate", entity_id=str(row.fx_rate_id), action=action, updated_at=row.updated_at)

    async def upsert_provider_billing_statement(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        payload: ProviderBillingStatementUpsert,
    ) -> CostMutationReceipt:
        row = (
            await db.execute(
                select(ProviderBillingStatement).where(
                    ProviderBillingStatement.user_id == user_id,
                    ProviderBillingStatement.provider == payload.provider,
                    ProviderBillingStatement.period_start == payload.period_start,
                    ProviderBillingStatement.period_end == payload.period_end,
                )
            )
        ).scalar_one_or_none()
        fields = ("provider", "period_start", "period_end", "currency", "amount", "coverage_status", "source_kind", "source_ref")
        before_state = _snapshot(row, fields) if row is not None else None
        action = "update" if row is not None else "create"
        if row is None:
            row = ProviderBillingStatement(
                user_id=user_id,
                provider=payload.provider,
                period_start=payload.period_start,
                period_end=payload.period_end,
            )
            db.add(row)
        row.currency = payload.currency
        row.amount = Decimal(str(payload.amount))
        row.coverage_status = payload.coverage_status
        row.source_kind = payload.source_kind
        row.source_ref = payload.source_ref
        row.imported_by_user_id = actor_user_id
        await db.flush()
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action=f"provider_billing_statement.{action}",
            entity_type="provider_billing_statement",
            entity_id=str(row.statement_id),
            before_state=before_state,
            after_state=_snapshot(row, fields),
            reason=payload.reason,
        )
        return CostMutationReceipt(entity_type="provider_billing_statement", entity_id=str(row.statement_id), action=action, updated_at=row.updated_at)

    async def create_operating_cost(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        payload: OperatingCostCreate,
    ) -> CostMutationReceipt:
        existing = (
            await db.execute(
                select(OperatingCostEntry).where(
                    OperatingCostEntry.user_id == user_id,
                    OperatingCostEntry.entry_key == payload.entry_key,
                )
            )
        ).scalar_one_or_none()
        fields = (
            "entry_key",
            "category",
            "period_start",
            "period_end",
            "currency",
            "amount",
            "source_kind",
            "source_ref",
            "note",
            "allocation_scope_type",
            "allocation_scope_key",
            "allocation_scope_label",
        )
        requested_state = {
            "entry_key": payload.entry_key,
            "category": payload.category,
            "period_start": payload.period_start.isoformat(),
            "period_end": payload.period_end.isoformat(),
            "currency": payload.currency,
            "amount": _canonical_decimal_text(payload.amount),
            "source_kind": payload.source_kind,
            "source_ref": payload.source_ref,
            "note": payload.note,
            "allocation_scope_type": payload.allocation_scope_type,
            "allocation_scope_key": payload.allocation_scope_key,
            "allocation_scope_label": payload.allocation_scope_label,
        }
        if existing is not None:
            existing_state = _snapshot(existing, fields)
            comparable_existing = {**existing_state, "amount": _canonical_decimal_text(existing.amount)}
            if comparable_existing != requested_state:
                raise CostControlConflictError("entry_key가 다른 운영비 내용으로 이미 사용되었습니다.")
            return CostMutationReceipt(
                entity_type="operating_cost_entry",
                entity_id=str(existing.operating_cost_id),
                action="reused",
                updated_at=existing.updated_at,
            )
        row = OperatingCostEntry(
            user_id=user_id,
            entry_key=payload.entry_key,
            category=payload.category,
            period_start=payload.period_start,
            period_end=payload.period_end,
            currency=payload.currency,
            amount=Decimal(str(payload.amount)),
            source_kind=payload.source_kind,
            source_ref=payload.source_ref,
            note=payload.note,
            imported_by_user_id=actor_user_id,

            allocation_scope_type=payload.allocation_scope_type,
            allocation_scope_key=payload.allocation_scope_key,
            allocation_scope_label=payload.allocation_scope_label,
        )
        db.add(row)
        await db.flush()
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action="operating_cost.create",
            entity_type="operating_cost_entry",
            entity_id=str(row.operating_cost_id),
            before_state=None,
            after_state=_snapshot(row, fields),
            reason=payload.reason,
        )
        return CostMutationReceipt(entity_type="operating_cost_entry", entity_id=str(row.operating_cost_id), action="create", updated_at=row.updated_at)

    async def upsert_budget_policy(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        payload: BudgetPolicyUpsert,
    ) -> CostMutationReceipt:
        row = (
            await db.execute(
                select(CostBudgetPolicy).where(
                    CostBudgetPolicy.user_id == user_id,
                    CostBudgetPolicy.scope_type == payload.scope_type,
                    CostBudgetPolicy.scope_key == payload.scope_key,
                    CostBudgetPolicy.period_kind == "monthly",
                )
            )
        ).scalar_one_or_none()
        fields = ("scope_type", "scope_key", "scope_label", "period_kind", "limit_krw", "enforcement_mode", "status", "reason")
        before_state = _snapshot(row, fields) if row is not None else None
        action = "update" if row is not None else "create"
        if row is None:
            row = CostBudgetPolicy(
                user_id=user_id,
                scope_type=payload.scope_type,
                scope_key=payload.scope_key,
                period_kind="monthly",
                enforcement_mode="monitor_only",
            )
            db.add(row)
        row.scope_label = payload.scope_label
        row.limit_krw = Decimal(str(payload.limit_krw))
        row.status = payload.status
        row.reason = payload.reason
        row.updated_by_user_id = actor_user_id
        await db.flush()
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action=f"budget_policy.{action}",
            entity_type="cost_budget_policy",
            entity_id=str(row.budget_policy_id),
            before_state=before_state,
            after_state=_snapshot(row, fields),
            reason=payload.reason,
        )
        return CostMutationReceipt(entity_type="cost_budget_policy", entity_id=str(row.budget_policy_id), action=action, updated_at=row.updated_at)

    async def _append_audit(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID | None,
        action: str,
        entity_type: str,
        entity_id: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
        reason: str,
    ) -> None:
        db.add(
            CostControlAuditEvent(
                user_id=user_id,
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                before_state=_json_compatible(before_state),
                after_state=_json_compatible(after_state),
                reason=reason,
            )
        )
        await db.flush()
