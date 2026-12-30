# 파일명: services/graph_synthesizer.py
"""
Graph Synthesizer Service

Phase 6: Natural Language Interface
템플릿 또는 LLM 기반 그래프 생성
"""

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.schemas.ai_creator import ParsedIntent, SynthesizedGraph, TemplateRecommendations
from kait_os_main.services.ai.graph_generator import GraphGenerator
from kait_os_main.services.ai.graph_validator import GraphValidator, ValidationSeverity

logger = logging.getLogger(__name__)


class GraphSynthesizer:
    """템플릿 또는 LLM 기반 그래프 생성"""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.generator = GraphGenerator(db)
        self.validator = GraphValidator(db)

    async def synthesize(
        self,
        parsed_intent: ParsedIntent,
        recommendations: TemplateRecommendations,
        user_id: UUID,
        provider: str = "openai",
        model: str = "gpt-4o",
    ) -> SynthesizedGraph:
        """
        그래프 합성

        Args:
            parsed_intent: 파싱된 의도
            recommendations: 템플릿 추천 결과
            user_id: 사용자 ID
            provider: LLM 프로바이더
            model: LLM 모델

        Returns:
            SynthesizedGraph: 합성된 그래프

        Raises:
            ValueError: 그래프 생성/검증 실패 시
        """
        logger.info(f"[GraphSynthesizer] Synthesizing graph: recommendation={recommendations.recommendation}")

        if recommendations.recommendation == "template_based" and recommendations.templates:
            # 템플릿 기반 생성
            return await self._from_template(recommendations.templates[0], parsed_intent)
        else:
            # LLM 기반 생성
            return await self._from_scratch(parsed_intent, user_id, provider, model)

    async def _from_template(self, template_info, intent: ParsedIntent) -> SynthesizedGraph:
        """
        템플릿에서 그래프 생성

        Args:
            template_info: 선택된 템플릿 정보
            intent: 파싱된 의도 (커스터마이징용)

        Returns:
            SynthesizedGraph
        """
        from kait_os_main.crud.ai import crud_template

        logger.info(f"[GraphSynthesizer] Creating from template: {template_info.name}")

        # 1. 템플릿 로드
        template = await crud_template.get_template(self.db, template_info.template_id)
        if not template or not template.cognitive_pipeline:
            raise ValueError(f"Template {template_info.template_id} not found or invalid")

        # 2. 템플릿 인스턴스화 (커스터마이징)
        graph = await self._customize_template(template.cognitive_pipeline, intent)

        # 3. 레이아웃 적용 (템플릿에 좌표가 없을 수 있음)
        try:
            from kait_os_main.core.orchestration.graph.layout_engine import LayoutEngine

            layout_engine = LayoutEngine()
            graph = layout_engine.apply_layout(graph)
            logger.info("[GraphSynthesizer] Layout applied to template graph")
        except Exception as e:
            logger.warning(f"[GraphSynthesizer] Layout application failed: {e}")

        # 4. 검증
        validation_result = await self.validator.validate(graph)
        if not validation_result.is_valid:
            logger.warning(
                f"[GraphSynthesizer] Template graph validation failed with {len(validation_result.issues)} issues"
            )
            # 템플릿 기반이므로 경고만 (대부분 유효할 것)

        # 4. 품질 예측 (템플릿 품질 기준)
        predicted_quality = template_info.quality_score

        return SynthesizedGraph(
            cognitive_pipeline=graph,
            processor_units=[],
            predicted_quality=predicted_quality,
            source=f"template:{template_info.template_id}",
        )

    async def _customize_template(self, template_graph: dict[str, Any], intent: ParsedIntent) -> dict[str, Any]:
        """
        템플릿 커스터마이징

        현재는 그대로 반환하지만, 향후 다음과 같은 커스터마이징 가능:
        - 노드 이름 변경
        - LLM 모델 변경
        - 도구 추가/제거
        - 시스템 프롬프트 조정
        """
        # TODO: 의도 기반 커스터마이징 로직 구현
        # 예: intent.constraints의 response_time에 따라 LLM 모델 변경
        return template_graph.copy()

    async def _from_scratch(self, intent: ParsedIntent, user_id: UUID, provider: str, model: str) -> SynthesizedGraph:
        """
        LLM으로 새 그래프 생성

        Args:
            intent: 파싱된 의도
            user_id: 사용자 ID
            provider: LLM 프로바이더
            model: LLM 모델

        Returns:
            SynthesizedGraph

        Raises:
            ValueError: 생성 실패 시
        """
        logger.info("[GraphSynthesizer] Generating new graph from scratch")

        # 1. 의도를 자연어 요청으로 변환
        request = self._intent_to_request(intent)
        logger.debug(f"[GraphSynthesizer] Generated request: {request}")

        # 2. GraphGenerator 호출
        result = await self.generator.generate(
            user_request=request,
            user_id=user_id,
            max_refinements=2,  # 빠른 생성을 위해 재시도 제한
            provider=provider,
            model=model,
        )

        # 3. 검증
        if not result.is_valid:
            error_issues = [
                issue
                for issue in result.validation_issues
                if hasattr(issue, "severity") and issue.severity == ValidationSeverity.ERROR
            ]
            if error_issues:
                raise ValueError(
                    f"Graph generation failed with {len(error_issues)} errors: "
                    f"{error_issues[0].message if error_issues else 'Unknown error'}"
                )

        if not result.graph:
            raise ValueError("Graph generation returned no graph")

        # 4. 품질 예측
        predicted_quality = result.quality_prediction.get("estimated_score", 0.5)

        return SynthesizedGraph(
            cognitive_pipeline=result.graph, processor_units=[], predicted_quality=predicted_quality, source="generated"
        )

    def _intent_to_request(self, intent: ParsedIntent) -> str:
        """
        ParsedIntent를 자연어 요청으로 변환

        GraphGenerator에 전달할 형식으로 구조화
        """
        parts = []

        # 1. 도메인 설명
        domain_descriptions = {
            "customer_support": "고객 응대",
            "sales": "영업 및 판매",
            "data_analysis": "데이터 분석",
            "automation": "자동화",
            "content_generation": "콘텐츠 생성",
            "code_assistant": "코드 작성 지원",
            "other": "일반",
        }
        domain_desc = domain_descriptions.get(intent.domain, intent.domain)
        parts.append(f"{domain_desc}를 위한 AI")

        # 2. 기능 나열
        if intent.capabilities:
            capabilities_desc = ", ".join(intent.capabilities)
            parts.append(f"기능: {capabilities_desc}")

        # 3. 제약사항
        constraints = intent.constraints
        if constraints.get("response_time") == "fast":
            parts.append("빠른 응답 필요")
        elif constraints.get("response_time") == "thorough":
            parts.append("정확하고 상세한 응답 필요")

        if constraints.get("complexity") == "simple":
            parts.append("단순한 워크플로우")
        elif constraints.get("complexity") == "complex":
            parts.append("복잡한 다단계 워크플로우")

        # 4. 키워드 추가
        if intent.keywords:
            keywords_str = ", ".join(intent.keywords[:5])
            parts.append(f"관련 키워드: {keywords_str}")

        return ". ".join(parts)


async def synthesize_graph(
    db: AsyncSession,
    parsed_intent: ParsedIntent,
    recommendations: TemplateRecommendations,
    user_id: UUID,
    provider: str = "openai",
    model: str = "gpt-4o",
) -> SynthesizedGraph:
    """
    편의 함수: 그래프 합성

    Args:
        db: 데이터베이스 세션
        parsed_intent: 파싱된 의도
        recommendations: 템플릿 추천 결과
        user_id: 사용자 ID
        provider: LLM 프로바이더
        model: LLM 모델

    Returns:
        SynthesizedGraph: 합성된 그래프
    """
    synthesizer = GraphSynthesizer(db)
    return await synthesizer.synthesize(
        parsed_intent=parsed_intent, recommendations=recommendations, user_id=user_id, provider=provider, model=model
    )
