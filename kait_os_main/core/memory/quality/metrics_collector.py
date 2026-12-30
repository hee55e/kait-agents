"""
Metrics Collector - ExecutionState에서 품질 메트릭 수집

AI Instance/ProcessorUnit의 실행 이력을 분석하여 품질 지표를 계산합니다.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass
class GraphMetrics:
    """AI Instance 품질 메트릭"""

    run_count: int = 0
    success_rate: float = 0.0
    error_rate: float = 0.0
    avg_latency_ms: float = 0.0
    last_run_at: datetime | None = None

    @classmethod
    def empty(cls) -> "GraphMetrics":
        """실행 기록 없음"""
        return cls()


class MetricsCollector:
    """
    ExecutionState 테이블에서 메트릭 수집
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def collect_graph_metrics(self, ai_instance_id: UUID, limit: int = 100) -> GraphMetrics:
        """
        AI Instance의 최근 실행 기록에서 메트릭 계산

        Args:
            ai_instance_id: AI Instance ID
            limit: 분석할 최근 실행 수 (기본 100)

        Returns:
            GraphMetrics 객체
        """
        from kait_os_main.db_models.execution_state import ExecutionState

        # 최근 실행 조회
        result = await self.db.execute(
            select(ExecutionState)
            .where(ExecutionState.ai_instance_id == ai_instance_id)
            .order_by(ExecutionState.created_at.desc())
            .limit(limit)
        )
        runs = result.scalars().all()

        if not runs:
            return GraphMetrics.empty()

        # 메트릭 계산
        total = len(runs)
        successes = sum(1 for r in runs if r.status == "completed")
        failures = sum(1 for r in runs if r.status == "failed")

        # 실행 시간 계산 (완료된 실행만)
        durations = []
        for r in runs:
            if r.completed_at and r.started_at:
                duration_ms = (r.completed_at - r.started_at).total_seconds() * 1000
                durations.append(duration_ms)

        return GraphMetrics(
            run_count=total,
            success_rate=successes / total if total > 0 else 0.0,
            error_rate=failures / total if total > 0 else 0.0,
            avg_latency_ms=sum(durations) / len(durations) if durations else 0.0,
            last_run_at=runs[0].created_at if runs else None,
        )

    async def collect_processor_metrics(self, processor_id: UUID, limit: int = 100) -> GraphMetrics:
        """
        ProcessorUnit이 사용된 실행 기록에서 메트릭 계산

        주의: ProcessorUnit은 여러 AI Instance에서 사용될 수 있으므로,
        관련된 모든 ExecutionState를 분석합니다.

        Args:
            processor_id: ProcessorUnit ID
            limit: 분석할 최근 실행 수

        Returns:
            GraphMetrics 객체
        """
        from sqlalchemy import String, cast

        from kait_os_main.db_models.cognitive_architecture import AIInstance
        from kait_os_main.db_models.execution_state import ExecutionState

        processor_id_str = str(processor_id)

        # Step 1: 이 ProcessorUnit을 cognitive_pipeline에서 사용하는 AI Instance 조회
        # cognitive_pipeline JSONB를 text로 캐스팅해서 processor_id 포함 여부 확인
        ai_result = await self.db.execute(
            select(AIInstance.ai_instance_id).where(
                cast(AIInstance.cognitive_pipeline, String).contains(processor_id_str)
            )
        )
        ai_instance_ids = [row[0] for row in ai_result.fetchall()]

        if not ai_instance_ids:
            return GraphMetrics.empty()

        # Step 2: 해당 AI Instance들의 ExecutionState 조회
        result = await self.db.execute(
            select(ExecutionState)
            .where(ExecutionState.ai_instance_id.in_(ai_instance_ids))
            .order_by(ExecutionState.created_at.desc())
            .limit(limit)
        )
        runs = result.scalars().all()

        if not runs:
            return GraphMetrics.empty()

        # Step 3: 메트릭 계산
        total = len(runs)
        successes = sum(1 for r in runs if r.status == "completed")
        failures = sum(1 for r in runs if r.status == "failed")

        # 실행 시간 계산 (완료된 실행만)
        durations = []
        for r in runs:
            if r.completed_at and r.started_at:
                duration_ms = (r.completed_at - r.started_at).total_seconds() * 1000
                durations.append(duration_ms)

        return GraphMetrics(
            run_count=total,
            success_rate=successes / total if total > 0 else 0.0,
            error_rate=failures / total if total > 0 else 0.0,
            avg_latency_ms=sum(durations) / len(durations) if durations else 0.0,
            last_run_at=runs[0].created_at if runs else None,
        )

    async def get_failure_pattern(self, ai_instance_id: UUID, limit: int = 10) -> list[dict]:
        """
        최근 실패 패턴 분석

        Args:
            ai_instance_id: AI Instance ID
            limit: 분석할 실패 수

        Returns:
            실패 정보 리스트
        """
        from kait_os_main.db_models.execution_state import ExecutionState

        result = await self.db.execute(
            select(ExecutionState)
            .where(ExecutionState.ai_instance_id == ai_instance_id, ExecutionState.status == "failed")
            .order_by(ExecutionState.created_at.desc())
            .limit(limit)
        )
        failed_runs = result.scalars().all()

        return [
            {
                "execution_id": str(r.execution_id),
                "error_info": r.error_info,
                "error_traceback": r.error_traceback[:500] if r.error_traceback else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in failed_runs
        ]
