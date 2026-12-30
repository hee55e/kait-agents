"""Dashboard metrics and runtime monitor router."""

import logging
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.dashboard_metrics import DashboardMetricsResponse
from kait_os_main.schemas.dashboard_runtime_monitor import (
    DashboardRuntimeMonitorControlResponse,
    DashboardRuntimeMonitorResponse,
)
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.services.system.dashboard_metrics_service import get_dashboard_metrics_service
from kait_os_main.services.system.dashboard_runtime_monitor_service import (
    get_dashboard_runtime_monitor_service,
)
from kait_os_main.services.system.authn import get_current_active_user


router = APIRouter(prefix="/dashboard")
logger = logging.getLogger(__name__)


@router.get("/metrics", response_model=DashboardMetricsResponse)
async def get_dashboard_metrics(
    include_usage: bool = Query(False, description="Include usage analytics block."),
    include_usage_details: bool = Query(False, description="Include token-ledger usage breakdown details."),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> DashboardMetricsResponse:
    """현재 사용자 기준 대시보드 지표를 반환합니다."""
    service = get_dashboard_metrics_service()
    started_at = perf_counter()
    response = await service.collect_metrics(
        db=db,
        current_user=current_user,
        include_usage=include_usage,
        include_usage_details=include_usage_details,
    )
    total_ms = (perf_counter() - started_at) * 1000.0
    payload_size_bytes = len(response.model_dump_json().encode("utf-8"))
    usage_payload_size_bytes = len(response.usage.model_dump_json().encode("utf-8"))
    logger.info(
        "[DashboardMetrics] route_complete user_id=%s include_usage=%s include_usage_details=%s total_ms=%.2f payload_size_bytes=%s usage_payload_size_bytes=%s",
        current_user.user_id,
        include_usage,
        include_usage_details,
        total_ms,
        payload_size_bytes,
        usage_payload_size_bytes,
    )
    return response


@router.get("/cache-monitor")
async def get_cache_monitor(
    response: Response,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    until_ms: int | None = Query(None, ge=1, le=253402300799999),
    hours: int = Query(24, ge=1, le=168),
    execution_id: UUID | None = None,
    focus: Literal["all", "first", "recursive", "after_tool", "binding", "drop", "unknown"] = "all",
    offset: int = Query(0, ge=0, le=20000),
):
    from kait_os_main.services.system.cache_monitor import collect

    response.headers["Cache-Control"] = "private, no-store"
    return await collect(db, current_user.user_id, hours=hours, selected=execution_id,
                         focus=focus, offset=offset, until_ms=until_ms)


@router.get("/runtime-monitor", response_model=DashboardRuntimeMonitorResponse)
async def get_dashboard_runtime_monitor(
    limit: int = 100,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> DashboardRuntimeMonitorResponse:
    """관리자용 활성 스트리밍 런타임 모니터 스냅샷."""
    _ = current_user
    service = get_dashboard_runtime_monitor_service()
    return await service.collect_runtime_snapshot(db=db, limit=limit)


@router.post(
    "/runtime-monitor/executions/{execution_id}/cancel",
    response_model=DashboardRuntimeMonitorControlResponse,
)
async def cancel_dashboard_runtime_execution(
    execution_id: UUID,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> DashboardRuntimeMonitorControlResponse:
    """관리자용 단일 활성 execution 중단."""
    _ = current_user
    service = get_dashboard_runtime_monitor_service()
    return await service.cancel_execution(
        db=db,
        execution_id=execution_id,
        reason="Dashboard runtime monitor execution cancel",
    )


@router.post(
    "/runtime-monitor/sessions/{session_id}/cancel",
    response_model=DashboardRuntimeMonitorControlResponse,
)
async def cancel_dashboard_runtime_session(
    session_id: UUID,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> DashboardRuntimeMonitorControlResponse:
    """관리자용 세션 단위 활성 execution 일괄 중단."""
    _ = current_user
    service = get_dashboard_runtime_monitor_service()
    return await service.cancel_session(
        db=db,
        session_id=session_id,
        reason="Dashboard runtime monitor session cancel",
    )


@router.post(
    "/runtime-monitor/cancel-all",
    response_model=DashboardRuntimeMonitorControlResponse,
)
async def cancel_dashboard_runtime_all(
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> DashboardRuntimeMonitorControlResponse:
    """관리자용 전체 활성 execution 일괄 중단."""
    _ = current_user
    service = get_dashboard_runtime_monitor_service()
    return await service.cancel_all(
        db=db,
        reason="Dashboard runtime monitor cancel all",
    )
