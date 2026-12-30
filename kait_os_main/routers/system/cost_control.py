"""User-scoped monthly cost-control dashboard and admin evidence mutations."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.schemas.cost_control import (
    BudgetPolicyUpsert,
    CostControlSummaryResponse,
    CostImportReceipt,
    CostMutationReceipt,
    FxRateUpsert,
    OperatingCostCreate,
    OperatingCostImportRequest,
    ProviderBillingImportRequest,
    ProviderBillingStatementUpsert,
    SessionCostAttributionUpsert,
)
from kait_os_main.services.system.authn import get_current_active_user
from kait_os_main.services.system.cost_control_service import (
    CostControlConflictError,
    CostControlNotFoundError,
    get_cost_control_service,
)

router = APIRouter(prefix="/dashboard/cost-control")


@router.get("/monthly", response_model=CostControlSummaryResponse)
async def get_monthly_cost_control(
    month: date | None = Query(
        default=None,
        description="UTC calendar month. Any day in the requested month is accepted; omitted means the current UTC month.",
    ),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> CostControlSummaryResponse:
    """Return the authenticated user's server-computed UTC monthly accounting view."""

    return await get_cost_control_service().get_monthly_summary(
        db,
        user_id=current_user.user_id,
        month=month,
    )


@router.put("/sessions/{session_id}/attribution", response_model=CostMutationReceipt)
async def upsert_session_cost_attribution(
    session_id: UUID,
    payload: SessionCostAttributionUpsert,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostMutationReceipt:
    """Persist explicit session attribution without inferring business identity."""

    try:
        receipt = await get_cost_control_service().upsert_session_attribution(
            db,
            user_id=current_user.user_id,
            actor_user_id=current_user.user_id,
            session_id=session_id,
            payload=payload,
        )
    except CostControlNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await db.commit()
    return receipt


@router.put("/fx-rates", response_model=CostMutationReceipt)
async def upsert_cost_fx_rate(
    payload: FxRateUpsert,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostMutationReceipt:
    """Persist one sourced FX observation used by monthly accounting."""

    receipt = await get_cost_control_service().upsert_fx_rate(
        db,
        user_id=current_user.user_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )
    await db.commit()
    return receipt


@router.post("/imports/provider-billing", response_model=CostImportReceipt)
async def import_provider_billing(
    payload: ProviderBillingImportRequest,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostImportReceipt:
    """Atomically import one normalized provider billing export or invoice batch."""

    try:
        receipt = await get_cost_control_service().import_provider_billing(
            db,
            user_id=current_user.user_id,
            actor_user_id=current_user.user_id,
            payload=payload,
        )
    except CostControlConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    await db.commit()
    return receipt


@router.post("/imports/operating-costs", response_model=CostImportReceipt)
async def import_operating_costs(
    payload: OperatingCostImportRequest,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostImportReceipt:
    """Atomically import sourced server, storage, support, software, or other costs."""

    try:
        receipt = await get_cost_control_service().import_operating_costs(
            db,
            user_id=current_user.user_id,
            actor_user_id=current_user.user_id,
            payload=payload,
        )
    except CostControlConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    await db.commit()
    return receipt


@router.put("/provider-statements", response_model=CostMutationReceipt)
async def upsert_provider_billing_statement(
    payload: ProviderBillingStatementUpsert,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostMutationReceipt:
    """Persist a complete or partial provider billing statement as evidence."""

    receipt = await get_cost_control_service().upsert_provider_billing_statement(
        db,
        user_id=current_user.user_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )
    await db.commit()
    return receipt


@router.post("/operating-costs", response_model=CostMutationReceipt)
async def create_operating_cost(
    payload: OperatingCostCreate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostMutationReceipt:
    """Create an idempotent sourced operating-cost entry."""

    try:
        receipt = await get_cost_control_service().create_operating_cost(
            db,
            user_id=current_user.user_id,
            actor_user_id=current_user.user_id,
            payload=payload,
        )
    except CostControlConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    await db.commit()
    return receipt


@router.put("/budgets", response_model=CostMutationReceipt)
async def upsert_cost_budget_policy(
    payload: BudgetPolicyUpsert,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> CostMutationReceipt:
    """Persist a monitor-only monthly budget; this endpoint never enables runtime blocking."""

    receipt = await get_cost_control_service().upsert_budget_policy(
        db,
        user_id=current_user.user_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )
    await db.commit()
    return receipt


__all__ = ["router"]
