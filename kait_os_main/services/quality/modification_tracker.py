# 파일명: services/modification_tracker.py
"""
Modification Tracker Service

Phase 5: Self-Modification
그래프 수정 이력 관리 및 롤백 지원
"""

import copy
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

logger = logging.getLogger(__name__)


@dataclass
class ModificationDelta:
    """수정 내용"""

    type: str  # add_node, remove_node, update_node, update_config, etc.
    target_path: str  # nodes.classifier, edges[0], etc.
    old_value: Any = None
    new_value: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "target_path": self.target_path,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ModificationDelta":
        return cls(
            type=data.get("type", "unknown"),
            target_path=data.get("target_path", ""),
            old_value=data.get("old_value"),
            new_value=data.get("new_value"),
            metadata=data.get("metadata", {}),
        )


@dataclass
class ModificationResult:
    """수정 결과"""

    success: bool
    modification_id: UUID | None = None
    status: str = "pending"
    message: str = ""
    applied_graph: dict | None = None
    quality_before: float | None = None
    quality_after: float | None = None


class ModificationTracker:
    """
    그래프 수정 이력 관리

    핵심 기능:
    - 수정 제안 등록
    - 수정 적용
    - 롤백
    - 자동 롤백 (품질 하락 시)
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def propose_modification(
        self, ai_instance_id: UUID, modification: ModificationDelta, reason: str, suggested_by: str = "ai"
    ) -> ModificationResult:
        """
        수정 제안 등록

        Args:
            ai_instance_id: 수정 대상 AI Instance ID
            modification: 수정 내용
            reason: 수정 이유
            suggested_by: 제안자 (ai, user, system)

        Returns:
            ModificationResult
        """
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.db_models.modification import GraphModification

        try:
            # 1. 현재 그래프 가져오기
            ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id)
            if not ai_instance:
                return ModificationResult(success=False, message=f"AI Instance {ai_instance_id} not found")

            current_graph = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": [], "entry_node_id": None}

            # 2. 수정 적용 (복사본에)
            new_graph = self._apply_delta(copy.deepcopy(current_graph), modification)

            # 3. 현재 품질 점수 가져오기
            quality_before = await self._get_quality_score(ai_instance_id)

            # 4. 수정 기록 생성
            mod_record = GraphModification(
                ai_instance_id=ai_instance_id,
                modification_type=modification.type,
                before_state=current_graph,
                after_state=new_graph,
                modification_delta=modification.to_dict(),
                reason=reason,
                suggested_by=suggested_by,
                quality_before=quality_before,
                status="pending",
            )

            self.db.add(mod_record)
            await self.db.flush()
            await self.db.refresh(mod_record)

            logger.info(
                f"[ModificationTracker] Proposed modification {mod_record.modification_id} "
                f"for AI Instance {ai_instance_id}: {modification.type}"
            )

            return ModificationResult(
                success=True,
                modification_id=mod_record.modification_id,
                status="pending",
                message="Modification proposed successfully",
                quality_before=quality_before,
            )

        except Exception as e:
            logger.error(f"[ModificationTracker] Failed to propose modification: {e}")
            return ModificationResult(success=False, message=f"Failed to propose modification: {str(e)}")

    async def update_sandbox_results(
        self, modification_id: UUID, test_results: dict[str, Any], quality_after_sandbox: float
    ) -> bool:
        """샌드박스 테스트 결과 업데이트"""
        from kait_os_main.db_models.modification import GraphModification

        result = await self.db.execute(
            select(GraphModification).where(GraphModification.modification_id == modification_id)
        )
        mod = result.scalar_one_or_none()

        if not mod:
            return False

        mod.sandbox_test_results = test_results
        mod.quality_after_sandbox = quality_after_sandbox
        mod.status = "sandbox_testing"

        await self.db.flush()
        return True

    async def approve_modification(
        self,
        modification_id: UUID,
        approved_by: UUID | None = None,
        approval_method: str = "auto",
        approval_note: str | None = None,
    ) -> ModificationResult:
        """수정 승인"""
        from kait_os_main.db_models.modification import GraphModification

        result = await self.db.execute(
            select(GraphModification).where(GraphModification.modification_id == modification_id)
        )
        mod = result.scalar_one_or_none()

        if not mod:
            return ModificationResult(success=False, message=f"Modification {modification_id} not found")

        if mod.status not in ["pending", "sandbox_testing"]:
            return ModificationResult(success=False, message=f"Cannot approve modification with status: {mod.status}")

        mod.status = "approved"
        mod.approved_by = approved_by
        mod.approval_method = approval_method
        mod.approval_note = approval_note

        await self.db.flush()

        logger.info(f"[ModificationTracker] Approved modification {modification_id} by {approval_method}")

        return ModificationResult(
            success=True, modification_id=modification_id, status="approved", message="Modification approved"
        )

    async def reject_modification(
        self, modification_id: UUID, rejected_by: UUID | None = None, reason: str = ""
    ) -> ModificationResult:
        """수정 거부"""
        from kait_os_main.db_models.modification import GraphModification

        result = await self.db.execute(
            select(GraphModification).where(GraphModification.modification_id == modification_id)
        )
        mod = result.scalar_one_or_none()

        if not mod:
            return ModificationResult(success=False, message=f"Modification {modification_id} not found")

        mod.status = "rejected"
        mod.approved_by = rejected_by
        mod.approval_note = reason

        await self.db.flush()

        logger.info(f"[ModificationTracker] Rejected modification {modification_id}")

        return ModificationResult(
            success=True, modification_id=modification_id, status="rejected", message=f"Modification rejected: {reason}"
        )

    async def apply_modification(self, modification_id: UUID) -> ModificationResult:
        """
        승인된 수정 적용

        실제 AI Instance의 cognitive_pipeline을 업데이트합니다.
        """
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.db_models.modification import GraphModification

        result = await self.db.execute(
            select(GraphModification).where(GraphModification.modification_id == modification_id)
        )
        mod = result.scalar_one_or_none()

        if not mod:
            return ModificationResult(success=False, message=f"Modification {modification_id} not found")

        if mod.status != "approved":
            return ModificationResult(success=False, message=f"Cannot apply modification with status: {mod.status}")

        try:
            # 실제 그래프 업데이트
            await crud_cognitive_architecture.update_ai_instance(
                db=self.db, ai_instance_id=mod.ai_instance_id, update_data={"cognitive_pipeline": mod.after_state}
            )

            mod.status = "applied"
            mod.applied_at = datetime.utcnow()

            await self.db.flush()

            logger.info(
                f"[ModificationTracker] Applied modification {modification_id} to AI Instance {mod.ai_instance_id}"
            )

            return ModificationResult(
                success=True,
                modification_id=modification_id,
                status="applied",
                message="Modification applied successfully",
                applied_graph=mod.after_state,
            )

        except Exception as e:
            logger.error(f"[ModificationTracker] Failed to apply modification: {e}")
            return ModificationResult(success=False, message=f"Failed to apply modification: {str(e)}")

    async def rollback_modification(
        self, modification_id: UUID, reason: str, reverted_by: UUID | None = None
    ) -> ModificationResult:
        """
        수정 롤백

        이전 상태로 복원합니다.
        """
        from kait_os_main.crud.ai import crud_cognitive_architecture
        from kait_os_main.db_models.modification import GraphModification

        result = await self.db.execute(
            select(GraphModification).where(GraphModification.modification_id == modification_id)
        )
        mod = result.scalar_one_or_none()

        if not mod:
            return ModificationResult(success=False, message=f"Modification {modification_id} not found")

        if mod.status != "applied":
            return ModificationResult(success=False, message=f"Cannot rollback modification with status: {mod.status}")

        if mod.reverted:
            return ModificationResult(success=False, message="Modification already reverted")

        try:
            # 이전 상태로 복원
            await crud_cognitive_architecture.update_ai_instance(
                db=self.db, ai_instance_id=mod.ai_instance_id, update_data={"cognitive_pipeline": mod.before_state}
            )

            mod.reverted = True
            mod.reverted_at = datetime.utcnow()
            mod.revert_reason = reason
            mod.reverted_by = reverted_by
            mod.status = "rolled_back"

            await self.db.flush()

            logger.warning(f"[ModificationTracker] Rolled back modification {modification_id}: {reason}")

            return ModificationResult(
                success=True,
                modification_id=modification_id,
                status="rolled_back",
                message=f"Modification rolled back: {reason}",
                applied_graph=mod.before_state,
            )

        except Exception as e:
            logger.error(f"[ModificationTracker] Failed to rollback: {e}")
            return ModificationResult(success=False, message=f"Failed to rollback: {str(e)}")

    async def check_and_auto_rollback(
        self, ai_instance_id: UUID, quality_threshold: float = 0.1
    ) -> ModificationResult | None:
        """
        품질 하락 시 자동 롤백

        최근 적용된 수정 이후 품질이 threshold 이상 하락하면 롤백합니다.
        """
        from kait_os_main.db_models.modification import GraphModification

        # 최근 적용된 수정 조회
        result = await self.db.execute(
            select(GraphModification)
            .where(
                and_(
                    GraphModification.ai_instance_id == ai_instance_id,
                    GraphModification.status == "applied",
                    GraphModification.reverted == False,
                )
            )
            .order_by(desc(GraphModification.applied_at))
            .limit(1)
        )
        recent_mod = result.scalar_one_or_none()

        if not recent_mod:
            return None

        if recent_mod.quality_before is None:
            return None

        # 현재 품질 확인
        current_quality = await self._get_quality_score(ai_instance_id)
        if current_quality is None:
            return None

        # 품질 하락 계산
        quality_drop = recent_mod.quality_before - current_quality

        if quality_drop > quality_threshold:
            # 자동 롤백
            return await self.rollback_modification(
                modification_id=recent_mod.modification_id,
                reason=f"Auto-rollback: Quality dropped by {quality_drop:.2%} "
                f"({recent_mod.quality_before:.2f} → {current_quality:.2f})",
            )

        # 품질 업데이트
        recent_mod.quality_after_production = current_quality
        await self.db.flush()

        return None

    async def get_modification_history(
        self, ai_instance_id: UUID, limit: int = 20, include_pending: bool = True
    ) -> list[dict]:
        """수정 이력 조회"""
        from kait_os_main.db_models.modification import GraphModification

        conditions = [GraphModification.ai_instance_id == ai_instance_id]
        if not include_pending:
            conditions.append(GraphModification.status != "pending")

        result = await self.db.execute(
            select(GraphModification).where(and_(*conditions)).order_by(desc(GraphModification.created_at)).limit(limit)
        )

        modifications = result.scalars().all()
        return [m.to_dict() for m in modifications]

    def _apply_delta(self, graph: dict, delta: ModificationDelta) -> dict:
        """수정 내용을 그래프에 적용"""
        if delta.type == "add_node":
            node_id = delta.metadata.get("node_id")
            if node_id:
                graph["nodes"][node_id] = delta.new_value

        elif delta.type == "remove_node":
            node_id = delta.metadata.get("node_id")
            if node_id and node_id in graph["nodes"]:
                del graph["nodes"][node_id]
                # 연관 엣지도 제거
                graph["edges"] = [
                    e for e in graph.get("edges", []) if e.get("source") != node_id and e.get("target") != node_id
                ]

        elif delta.type == "update_node":
            node_id = delta.metadata.get("node_id")
            if node_id and node_id in graph["nodes"]:
                if isinstance(delta.new_value, dict):
                    graph["nodes"][node_id].update(delta.new_value)
                else:
                    graph["nodes"][node_id] = delta.new_value

        elif delta.type == "update_config":
            # target_path 파싱 (예: nodes.classifier.llm_config.temperature)
            parts = delta.target_path.split(".")
            target = graph
            for part in parts[:-1]:
                if isinstance(target, dict):
                    target = target.get(part, {})
                elif isinstance(target, list):
                    target = target[int(part)]
            if isinstance(target, dict):
                target[parts[-1]] = delta.new_value

        elif delta.type == "add_edge":
            graph["edges"].append(delta.new_value)

        elif delta.type == "remove_edge":
            edge_index = delta.metadata.get("edge_index")
            if edge_index is not None and edge_index < len(graph["edges"]):
                graph["edges"].pop(edge_index)

        return graph

    async def _get_quality_score(self, ai_instance_id: UUID) -> float | None:
        """AI Instance의 품질 점수 조회"""
        try:
            from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer

            collector = MetricsCollector(self.db)
            metrics = await collector.collect_graph_metrics(ai_instance_id)

            scorer = QualityScorer()
            score_info = scorer.explain_score(metrics)

            return score_info.get("final_score", 0.5)
        except Exception as e:
            logger.debug(f"[ModificationTracker] Could not get quality score: {e}")
            return None
