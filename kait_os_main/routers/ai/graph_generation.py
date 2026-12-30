# 파일명: routers/graph_generation.py
"""
Graph Generation API

Phase 4: AI-Based Graph Generation
자연어 요청에서 cognitive_pipeline을 자동으로 생성합니다.
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


# ============================================================================
# Request/Response Schemas
# ============================================================================


class GenerateGraphRequest(BaseModel):
    """그래프 생성 요청"""

    description: str = Field(..., description="AI가 수행할 작업에 대한 자연어 설명")
    category: str | None = Field(None, description="AI 카테고리 (예: customer_support, automation)")
    provider: str | None = Field("openai", description="사용할 LLM 프로바이더")
    model: str | None = Field("gpt-4o", description="사용할 LLM 모델")
    max_refinements: int | None = Field(3, ge=1, le=5, description="최대 재시도 횟수")


class ValidationIssueResponse(BaseModel):
    """검증 문제 응답"""

    severity: str
    code: str
    message: str
    location: str | None = None
    suggestion: str | None = None


class GenerateGraphResponse(BaseModel):
    """그래프 생성 응답"""

    is_valid: bool
    cognitive_pipeline: dict[str, Any] | None
    validation_issues: list[ValidationIssueResponse]
    quality_prediction: dict[str, Any]
    refinement_attempts: int


class ValidateGraphRequest(BaseModel):
    """그래프 검증 요청"""

    cognitive_pipeline: dict[str, Any] = Field(..., description="검증할 그래프 JSON")


class ValidateGraphResponse(BaseModel):
    """그래프 검증 응답"""

    is_valid: bool
    issues: list[ValidationIssueResponse]


class RelayoutRequest(BaseModel):
    """그래프 재레이아웃 요청"""

    cognitive_pipeline: dict[str, Any] = Field(..., description="레이아웃을 적용할 그래프 JSON")


class RelayoutResponse(BaseModel):
    """그래프 재레이아웃 응답"""

    cognitive_pipeline: dict[str, Any] = Field(..., description="좌표가 계산된 그래프 JSON")
    layout_applied: bool = Field(..., description="레이아웃 적용 성공 여부")


# ============================================================================
# API Endpoints
# ============================================================================


@router.post("/generate", response_model=GenerateGraphResponse)
async def generate_graph(
    request: GenerateGraphRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    자연어 설명에서 그래프 생성

    LLM이 요구사항을 분석하여 실행 가능한 cognitive_pipeline을 생성합니다.

    Args:
        request: 생성 요청 (설명, 카테고리, LLM 설정)

    Returns:
        GenerateGraphResponse: 생성된 그래프와 검증 결과
    """
    from kait_os_main.services.ai.graph_generator import GraphGenerator

    try:
        generator = GraphGenerator(db)
        result = await generator.generate(
            user_request=request.description,
            user_id=current_user.user_id,
            max_refinements=request.max_refinements or 3,
            provider=request.provider or "openai",
            model=request.model or "gpt-4o",
        )

        # ValidationIssue → ValidationIssueResponse 변환
        validation_issues = []
        for issue in result.validation_issues:
            validation_issues.append(
                ValidationIssueResponse(
                    severity=issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity),
                    code=issue.code,
                    message=issue.message,
                    location=issue.location,
                    suggestion=issue.suggestion,
                )
            )

        return GenerateGraphResponse(
            is_valid=result.is_valid,
            cognitive_pipeline=result.graph,
            validation_issues=validation_issues,
            quality_prediction=result.quality_prediction,
            refinement_attempts=result.refinement_attempts,
        )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"[GraphGeneration] Generation failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"그래프 생성 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/validate", response_model=ValidateGraphResponse)
async def validate_graph(
    request: ValidateGraphRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    기존 그래프 검증

    구조적/의미적 유효성을 검사합니다.

    Args:
        request: 검증할 그래프 JSON

    Returns:
        ValidateGraphResponse: 검증 결과
    """
    from kait_os_main.services.ai.graph_validator import GraphValidator

    try:
        validator = GraphValidator(db)
        result = await validator.validate(request.cognitive_pipeline)

        # ValidationIssue → ValidationIssueResponse 변환
        issues = []
        for issue in result.issues:
            issues.append(
                ValidationIssueResponse(
                    severity=issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity),
                    code=issue.code,
                    message=issue.message,
                    location=issue.location,
                    suggestion=issue.suggestion,
                )
            )

        return ValidateGraphResponse(is_valid=result.is_valid, issues=issues)

    except Exception as e:
        logger.error(f"[GraphGeneration] Validation failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"그래프 검증 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/validate-sync", response_model=ValidateGraphResponse)
async def validate_graph_sync(request: ValidateGraphRequest, current_user: User = Depends(get_current_active_user)):
    """
    그래프 동기 검증 (구조적 검증만)

    DB 조회 없이 구조적 유효성만 검사합니다.
    빠른 검증이 필요할 때 사용합니다.

    Args:
        request: 검증할 그래프 JSON

    Returns:
        ValidateGraphResponse: 검증 결과 (구조적 검증만)
    """
    from kait_os_main.services.ai.graph_validator import GraphValidator

    try:
        validator = GraphValidator(db=None)  # DB 없이 구조적 검증만
        result = validator.validate_sync(request.cognitive_pipeline)

        # ValidationIssue → ValidationIssueResponse 변환
        issues = []
        for issue in result.issues:
            issues.append(
                ValidationIssueResponse(
                    severity=issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity),
                    code=issue.code,
                    message=issue.message,
                    location=issue.location,
                    suggestion=issue.suggestion,
                )
            )

        return ValidateGraphResponse(is_valid=result.is_valid, issues=issues)

    except Exception as e:
        logger.error(f"[GraphGeneration] Sync validation failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"그래프 검증 중 오류가 발생했습니다: {str(e)}"
        )


@router.post("/relayout", response_model=RelayoutResponse)
async def relayout_graph(request: RelayoutRequest, current_user: User = Depends(get_current_active_user)):
    """
    기존 그래프의 레이아웃 재계산

    노드의 x, y 좌표를 지능적으로 계산하여 겹침 없이 배치합니다.

    Use cases:
    - 사용자가 노드를 수동으로 추가/삭제 후 자동 정리
    - 가져온(imported) 그래프의 초기 레이아웃
    - 좌표 없는 그래프에 레이아웃 적용

    Args:
        request: 레이아웃을 적용할 그래프 JSON

    Returns:
        RelayoutResponse: 좌표가 계산된 그래프 JSON
    """
    from kait_os_main.core.orchestration.graph.layout_engine import LayoutEngine

    try:
        layout_engine = LayoutEngine()
        relayouted_graph = layout_engine.apply_layout(request.cognitive_pipeline)

        logger.info(f"[GraphGeneration] Relayout applied to graph with {len(relayouted_graph.get('nodes', {}))} nodes")

        return RelayoutResponse(cognitive_pipeline=relayouted_graph, layout_applied=True)

    except Exception as e:
        logger.error(f"[GraphGeneration] Relayout failed: {e}", exc_info=True)
        # 레이아웃 실패 시 원본 반환
        return RelayoutResponse(cognitive_pipeline=request.cognitive_pipeline, layout_applied=False)
