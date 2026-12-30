# 파일명: routers/self_modification.py
"""
Self-Modification API

Phase 5: Self-Modification
AI의 자기 수정 기능을 위한 REST API
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_ownership
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


# ============================================================================
# Request/Response Schemas
# ============================================================================


class ModificationDeltaRequest(BaseModel):
    """수정 델타 요청"""

    type: str = Field(..., description="수정 타입 (update_config, add_node, remove_node, add_edge, remove_edge)")
    target_path: str = Field(..., description="수정 대상 경로 (예: nodes.classifier.llm_config.temperature)")
    new_value: Any = Field(None, description="새 값")
    old_value: Any = Field(None, description="이전 값 (optional)")
    metadata: dict[str, Any] = Field(default_factory=dict, description="추가 메타데이터")


class ProposeModificationRequest(BaseModel):
    """수정 제안 요청"""

    ai_instance_id: UUID = Field(..., description="수정 대상 AI Instance ID")
    modification: ModificationDeltaRequest = Field(..., description="수정 내용")
    reason: str = Field(..., description="수정 이유")
    require_approval: bool = Field(False, description="인간 승인 필요 여부")


class ApproveModificationRequest(BaseModel):
    """수정 승인 요청"""

    note: str | None = Field(None, description="승인 메모")


class RejectModificationRequest(BaseModel):
    """수정 거부 요청"""

    reason: str = Field(..., description="거부 이유")


class RollbackModificationRequest(BaseModel):
    """수정 롤백 요청"""

    reason: str = Field(..., description="롤백 이유")


class ModificationResponse(BaseModel):
    """수정 응답"""

    success: bool
    modification_id: UUID | None = None
    status: str
    message: str
    quality_before: float | None = None
    quality_after: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ModificationHistoryItem(BaseModel):
    """수정 이력 항목"""

    modification_id: UUID
    modification_type: str
    status: str
    reason: str
    suggested_by: str
    quality_before: float | None
    quality_after_sandbox: float | None
    quality_after_production: float | None
    created_at: str
    applied_at: str | None
    reverted: bool


class ModificationHistoryResponse(BaseModel):
    """수정 이력 응답"""

    ai_instance_id: UUID
    modifications: list[ModificationHistoryItem]
    total: int


class SandboxTestRequest(BaseModel):
    """샌드박스 테스트 요청"""

    ai_instance_id: UUID = Field(..., description="테스트 대상 AI Instance")
    modification: ModificationDeltaRequest = Field(..., description="테스트할 수정 사항")


class SandboxTestResponse(BaseModel):
    """샌드박스 테스트 응답"""

    success: bool
    reason: str
    is_valid: bool
    validation_issues: list[dict[str, Any]]
    quality_comparison: dict[str, float] | None
    recommendation: str
    execution_time_ms: float


class PolicyUpdateRequest(BaseModel):
    """정책 업데이트 요청"""

    auto_approve_on_improvement: bool | None = None
    auto_approve_on_maintain: bool | None = None
    quality_threshold: float | None = Field(None, ge=0.0, le=1.0)
    allowed_modification_types: list[str] | None = None
    max_modifications_per_day: int | None = Field(None, ge=1, le=100)
    require_sandbox_test: bool | None = None
    auto_rollback_enabled: bool | None = None
    auto_rollback_threshold: float | None = Field(None, ge=0.0, le=1.0)


class PolicyResponse(BaseModel):
    """정책 응답"""

    ai_instance_id: UUID
    auto_approve_on_improvement: bool
    auto_approve_on_maintain: bool
    quality_threshold: float
    allowed_modification_types: list[str]
    max_modifications_per_day: int
    require_sandbox_test: bool
    auto_rollback_enabled: bool
    auto_rollback_threshold: float


# ============================================================================
# API Endpoints
# ============================================================================


@router.post("/propose", response_model=ModificationResponse)
async def propose_modification(
    request: ProposeModificationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    수정 제안

    1. 수정 내용 검증
    2. 샌드박스 테스트
    3. Quality Gate 평가
    4. 결과 반환 (applied/pending_approval/rejected)
    """
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=request.ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
    from kait_os_main.services.quality.modification_tracker import ModificationDelta, ModificationTracker
    from kait_os_main.services.quality.quality_gate import ApprovalMethod, QualityGate

    try:
        # ModificationDelta 생성
        modification = ModificationDelta(
            type=request.modification.type,
            target_path=request.modification.target_path,
            old_value=request.modification.old_value,
            new_value=request.modification.new_value,
            metadata=request.modification.metadata,
        )

        # 샌드박스 테스트
        sandbox = SandboxExecutor(db)
        sandbox_result = await sandbox.test_modification(
            ai_instance_id=request.ai_instance_id, modification=modification
        )

        if not sandbox_result.success:
            return ModificationResponse(
                success=False,
                status="sandbox_failed",
                message=f"샌드박스 테스트 실패: {sandbox_result.reason}",
                details={"validation_issues": sandbox_result.to_dict().get("validation_issues", [])},
            )

        # 수정 제안 등록
        tracker = ModificationTracker(db)
        proposal = await tracker.propose_modification(
            ai_instance_id=request.ai_instance_id, modification=modification, reason=request.reason, suggested_by="user"
        )

        if not proposal.success:
            return ModificationResponse(success=False, status="proposal_failed", message=proposal.message)

        # 샌드박스 결과 업데이트
        await tracker.update_sandbox_results(
            modification_id=proposal.modification_id,
            test_results=sandbox_result.to_dict(),
            quality_after_sandbox=sandbox_result.quality_comparison.after if sandbox_result.quality_comparison else 0.5,
        )

        # Quality Gate 평가
        gate = QualityGate(db)
        policy_override = ApprovalMethod.HITL if request.require_approval else None

        from sqlalchemy.future import select

        from kait_os_main.db_models.modification import GraphModification

        result = await db.execute(
            select(GraphModification).where(GraphModification.modification_id == proposal.modification_id)
        )
        mod_record = result.scalar_one_or_none()

        if not mod_record:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="수정 기록을 찾을 수 없습니다."
            )

        decision = await gate.evaluate(
            modification=mod_record, sandbox_result=sandbox_result, policy_override=policy_override
        )

        # 결정 처리
        if decision.approved is True:
            await tracker.approve_modification(
                modification_id=proposal.modification_id, approval_method=decision.method.value
            )
            apply_result = await tracker.apply_modification(proposal.modification_id)

            return ModificationResponse(
                success=apply_result.success,
                modification_id=proposal.modification_id,
                status="applied",
                message="수정이 성공적으로 적용되었습니다.",
                quality_before=sandbox_result.quality_comparison.before if sandbox_result.quality_comparison else None,
                quality_after=sandbox_result.quality_comparison.after if sandbox_result.quality_comparison else None,
            )

        elif decision.approved is False:
            await tracker.reject_modification(modification_id=proposal.modification_id, reason=decision.reason.value)

            return ModificationResponse(
                success=False,
                modification_id=proposal.modification_id,
                status="rejected",
                message=f"수정이 거부되었습니다: {decision.reason.value}",
                details=decision.details,
            )

        else:
            return ModificationResponse(
                success=True,
                modification_id=proposal.modification_id,
                status="pending_approval",
                message="인간 승인이 필요합니다.",
                details={"prompt": decision.prompt},
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SelfModification] Proposal failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"수정 제안 중 오류: {str(e)}")


@router.post("/approve/{modification_id}", response_model=ModificationResponse)
async def approve_modification(
    modification_id: UUID,
    request: ApproveModificationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """수정 승인 (HITL)"""
    from sqlalchemy.future import select
    from kait_os_main.db_models.modification import GraphModification

    result = await db.execute(
        select(GraphModification).where(GraphModification.modification_id == modification_id)
    )
    mod_record = result.scalar_one_or_none()
    if not mod_record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="수정 기록을 찾을 수 없습니다.")

    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=mod_record.ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.quality.modification_tracker import ModificationTracker

    try:
        tracker = ModificationTracker(db)

        # 승인
        approve_result = await tracker.approve_modification(
            modification_id=modification_id,
            approved_by=current_user.user_id,
            approval_method="manual",
            approval_note=request.note,
        )

        if not approve_result.success:
            return ModificationResponse(
                success=False,
                modification_id=modification_id,
                status=approve_result.status,
                message=approve_result.message,
            )

        # 적용
        apply_result = await tracker.apply_modification(modification_id)

        return ModificationResponse(
            success=apply_result.success,
            modification_id=modification_id,
            status=apply_result.status,
            message=apply_result.message,
        )

    except Exception as e:
        logger.error(f"[SelfModification] Approval failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"수정 승인 중 오류: {str(e)}")


@router.post("/reject/{modification_id}", response_model=ModificationResponse)
async def reject_modification(
    modification_id: UUID,
    request: RejectModificationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """수정 거부"""
    from sqlalchemy.future import select
    from kait_os_main.db_models.modification import GraphModification

    result = await db.execute(
        select(GraphModification).where(GraphModification.modification_id == modification_id)
    )
    mod_record = result.scalar_one_or_none()
    if not mod_record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="수정 기록을 찾을 수 없습니다.")

    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=mod_record.ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.quality.modification_tracker import ModificationTracker

    try:
        tracker = ModificationTracker(db)

        result = await tracker.reject_modification(
            modification_id=modification_id, rejected_by=current_user.user_id, reason=request.reason
        )

        return ModificationResponse(
            success=result.success, modification_id=modification_id, status=result.status, message=result.message
        )

    except Exception as e:
        logger.error(f"[SelfModification] Rejection failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"수정 거부 중 오류: {str(e)}")


@router.post("/rollback/{modification_id}", response_model=ModificationResponse)
async def rollback_modification(
    modification_id: UUID,
    request: RollbackModificationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """수정 롤백"""
    from sqlalchemy.future import select
    from kait_os_main.db_models.modification import GraphModification

    result = await db.execute(
        select(GraphModification).where(GraphModification.modification_id == modification_id)
    )
    mod_record = result.scalar_one_or_none()
    if not mod_record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="수정 기록을 찾을 수 없습니다.")

    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=mod_record.ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.quality.modification_tracker import ModificationTracker

    try:
        tracker = ModificationTracker(db)

        result = await tracker.rollback_modification(
            modification_id=modification_id, reason=request.reason, reverted_by=current_user.user_id
        )

        return ModificationResponse(
            success=result.success, modification_id=modification_id, status=result.status, message=result.message
        )

    except Exception as e:
        logger.error(f"[SelfModification] Rollback failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"롤백 중 오류: {str(e)}")


@router.get("/history/{ai_instance_id}", response_model=ModificationHistoryResponse)
async def get_modification_history(
    ai_instance_id: UUID,
    limit: int = 20,
    include_pending: bool = True,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """수정 이력 조회"""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.quality.modification_tracker import ModificationTracker

    try:
        tracker = ModificationTracker(db)

        history = await tracker.get_modification_history(
            ai_instance_id=ai_instance_id, limit=limit, include_pending=include_pending
        )

        items = []
        for mod in history:
            items.append(
                ModificationHistoryItem(
                    modification_id=mod["modification_id"],
                    modification_type=mod["modification_type"],
                    status=mod["status"],
                    reason=mod["reason"],
                    suggested_by=mod["suggested_by"],
                    quality_before=mod.get("quality_before"),
                    quality_after_sandbox=mod.get("quality_after_sandbox"),
                    quality_after_production=mod.get("quality_after_production"),
                    created_at=mod["created_at"],
                    applied_at=mod.get("applied_at"),
                    reverted=mod.get("reverted", False),
                )
            )

        return ModificationHistoryResponse(ai_instance_id=ai_instance_id, modifications=items, total=len(items))

    except Exception as e:
        logger.error(f"[SelfModification] History query failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"이력 조회 중 오류: {str(e)}")


@router.post("/sandbox-test", response_model=SandboxTestResponse)
async def sandbox_test(
    request: SandboxTestRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """샌드박스 테스트 (적용 없이 테스트만)"""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=request.ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
    from kait_os_main.services.quality.modification_tracker import ModificationDelta

    try:
        modification = ModificationDelta(
            type=request.modification.type,
            target_path=request.modification.target_path,
            old_value=request.modification.old_value,
            new_value=request.modification.new_value,
            metadata=request.modification.metadata,
        )

        sandbox = SandboxExecutor(db)
        result = await sandbox.test_modification(ai_instance_id=request.ai_instance_id, modification=modification)

        return SandboxTestResponse(
            success=result.success,
            reason=result.reason,
            is_valid=not bool(result.validation_issues) if result.validation_issues else True,
            validation_issues=[
                {
                    "severity": str(i.severity.value) if hasattr(i.severity, "value") else str(i.severity),
                    "code": i.code,
                    "message": i.message,
                    "location": i.location,
                    "suggestion": i.suggestion,
                }
                for i in result.validation_issues
            ]
            if result.validation_issues
            else [],
            quality_comparison={
                "before": result.quality_comparison.before,
                "after": result.quality_comparison.after,
                "change": result.quality_comparison.change,
                "change_percent": result.quality_comparison.change_percent,
            }
            if result.quality_comparison
            else None,
            recommendation=result.recommendation.value,
            execution_time_ms=result.execution_time_ms,
        )

    except Exception as e:
        logger.error(f"[SelfModification] Sandbox test failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"샌드박스 테스트 중 오류: {str(e)}"
        )


@router.get("/policy/{ai_instance_id}", response_model=PolicyResponse)
async def get_policy(
    ai_instance_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """수정 정책 조회"""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from sqlalchemy.future import select

    from kait_os_main.db_models.modification import ModificationPolicy

    try:
        result = await db.execute(select(ModificationPolicy).where(ModificationPolicy.ai_instance_id == ai_instance_id))
        policy = result.scalar_one_or_none()

        if not policy:
            # 기본 정책 반환
            return PolicyResponse(
                ai_instance_id=ai_instance_id,
                auto_approve_on_improvement=True,
                auto_approve_on_maintain=True,
                quality_threshold=0.1,
                allowed_modification_types=[],
                max_modifications_per_day=10,
                require_sandbox_test=True,
                auto_rollback_enabled=True,
                auto_rollback_threshold=0.15,
            )

        return PolicyResponse(
            ai_instance_id=ai_instance_id,
            auto_approve_on_improvement=policy.auto_approve_on_improvement,
            auto_approve_on_maintain=policy.auto_approve_on_maintain,
            quality_threshold=policy.quality_threshold,
            allowed_modification_types=policy.allowed_modification_types or [],
            max_modifications_per_day=int(policy.max_modifications_per_day),
            require_sandbox_test=policy.require_sandbox_test,
            auto_rollback_enabled=policy.auto_rollback_enabled,
            auto_rollback_threshold=policy.auto_rollback_threshold,
        )

    except Exception as e:
        logger.error(f"[SelfModification] Policy query failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"정책 조회 중 오류: {str(e)}")


@router.put("/policy/{ai_instance_id}", response_model=PolicyResponse)
async def update_policy(
    ai_instance_id: UUID,
    request: PolicyUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """수정 정책 업데이트"""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from uuid import uuid4

    from sqlalchemy.future import select

    from kait_os_main.db_models.modification import ModificationPolicy

    try:
        result = await db.execute(select(ModificationPolicy).where(ModificationPolicy.ai_instance_id == ai_instance_id))
        policy = result.scalar_one_or_none()

        if not policy:
            # 새 정책 생성
            policy = ModificationPolicy(policy_id=uuid4(), ai_instance_id=ai_instance_id)
            db.add(policy)

        # 업데이트
        if request.auto_approve_on_improvement is not None:
            policy.auto_approve_on_improvement = request.auto_approve_on_improvement
        if request.auto_approve_on_maintain is not None:
            policy.auto_approve_on_maintain = request.auto_approve_on_maintain
        if request.quality_threshold is not None:
            policy.quality_threshold = request.quality_threshold
        if request.allowed_modification_types is not None:
            policy.allowed_modification_types = request.allowed_modification_types
        if request.max_modifications_per_day is not None:
            policy.max_modifications_per_day = request.max_modifications_per_day
        if request.require_sandbox_test is not None:
            policy.require_sandbox_test = request.require_sandbox_test
        if request.auto_rollback_enabled is not None:
            policy.auto_rollback_enabled = request.auto_rollback_enabled
        if request.auto_rollback_threshold is not None:
            policy.auto_rollback_threshold = request.auto_rollback_threshold

        await db.flush()

        return PolicyResponse(
            ai_instance_id=ai_instance_id,
            auto_approve_on_improvement=policy.auto_approve_on_improvement,
            auto_approve_on_maintain=policy.auto_approve_on_maintain,
            quality_threshold=policy.quality_threshold,
            allowed_modification_types=policy.allowed_modification_types or [],
            max_modifications_per_day=int(policy.max_modifications_per_day),
            require_sandbox_test=policy.require_sandbox_test,
            auto_rollback_enabled=policy.auto_rollback_enabled,
            auto_rollback_threshold=policy.auto_rollback_threshold,
        )

    except Exception as e:
        logger.error(f"[SelfModification] Policy update failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"정책 업데이트 중 오류: {str(e)}"
        )


@router.post("/check-auto-rollback/{ai_instance_id}", response_model=ModificationResponse)
async def check_auto_rollback(
    ai_instance_id: UUID,
    quality_threshold: float = 0.1,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """자동 롤백 검사 (품질 하락 시)"""
    ai_instance = await get_or_404(
        crud_cognitive_architecture.get_ai_instance,
        db=db,
        ai_instance_id=ai_instance_id,
        detail="AI 인스턴스를 찾을 수 없습니다.",
    )
    verify_ownership(ai_instance, current_user.user_id, "AI 인스턴스")

    from kait_os_main.services.quality.modification_tracker import ModificationTracker

    try:
        tracker = ModificationTracker(db)

        result = await tracker.check_and_auto_rollback(
            ai_instance_id=ai_instance_id, quality_threshold=quality_threshold
        )

        if result:
            return ModificationResponse(
                success=result.success,
                modification_id=result.modification_id,
                status=result.status,
                message=result.message,
            )
        else:
            return ModificationResponse(success=True, status="no_rollback_needed", message="롤백이 필요하지 않습니다.")

    except Exception as e:
        logger.error(f"[SelfModification] Auto-rollback check failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"자동 롤백 검사 중 오류: {str(e)}"
        )
