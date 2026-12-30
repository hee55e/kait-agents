# 파일명: services/ai_creator.py
"""
AI Creator Service

Phase 6: Natural Language Interface
자연어 요청에서 완성된 AI Instance를 생성하는 오케스트레이션 서비스
"""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.core.common.enums import EdgeType
from kait_os_main.schemas.ai_creator import CreateAIResponse, CreateOptions, GraphSummary
from kait_os_main.services.ai.ai_materializer import AIInstanceMaterializer
from kait_os_main.services.ai.graph_synthesizer import GraphSynthesizer
from kait_os_main.services.ai.intent_parser import IntentParser
from kait_os_main.services.ai.template_recommender import TemplateRecommender

logger = logging.getLogger(__name__)


class AICreator:
    """
    자연어 요청에서 AI Instance 생성

    전체 흐름:
    1. IntentParser: 자연어 → ParsedIntent
    2. TemplateRecommender: 유사 템플릿 검색
    3. GraphSynthesizer: 그래프 생성 (템플릿 or LLM)
    4. AIInstanceMaterializer: AI Instance 생성 및 저장
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.intent_parser = IntentParser()
        self.template_recommender = TemplateRecommender(db)
        self.graph_synthesizer = GraphSynthesizer(db)
        self.ai_materializer = AIInstanceMaterializer(db)

    async def create(self, user_request: str, user_id: UUID, options: CreateOptions | None = None) -> CreateAIResponse:
        """
        자연어 요청에서 AI Instance 생성

        Args:
            user_request: 사용자의 자연어 요청
            user_id: 사용자 ID
            options: 생성 옵션

        Returns:
            CreateAIResponse: 생성된 AI 정보

        Raises:
            ValueError: 생성 실패 시
        """
        options = options or CreateOptions()

        logger.info(f"[AICreator] Starting AI creation for user {user_id}: {user_request[:100]}...")

        # 1. 의도 파싱
        logger.info("[AICreator] Step 1/4: Parsing intent")
        parsed_intent = await self.intent_parser.parse(user_request, user_id)
        logger.info(f"[AICreator] Intent parsed: action={parsed_intent.action}, domain={parsed_intent.domain}")

        # 2. 템플릿 추천
        logger.info("[AICreator] Step 2/4: Searching templates")
        recommendations = await self.template_recommender.recommend(
            parsed_intent=parsed_intent, min_quality=options.min_quality_threshold or 0.6, top_k=3, user_id=user_id
        )
        logger.info(
            f"[AICreator] Templates found: {len(recommendations.templates)}, "
            f"recommendation={recommendations.recommendation}"
        )

        # 3. 그래프 합성 (Quality Threshold 체크 포함)
        logger.info("[AICreator] Step 3/4: Synthesizing graph")

        max_synthesis_attempts = 3
        synthesized = None
        quality_threshold = options.min_quality_threshold or 0.6

        for attempt in range(max_synthesis_attempts):
            synthesized = await self.graph_synthesizer.synthesize(
                parsed_intent=parsed_intent,
                recommendations=recommendations,
                user_id=user_id,
                provider=options.preferred_provider or "openai",
                model=options.preferred_model or "gpt-4o",
            )

            logger.info(
                f"[AICreator] Synthesis attempt {attempt + 1}/{max_synthesis_attempts}: "
                f"source={synthesized.source}, predicted_quality={synthesized.predicted_quality:.2f}"
            )

            # Quality 체크
            if synthesized.predicted_quality >= quality_threshold:
                logger.info(
                    f"[AICreator] Quality threshold met: {synthesized.predicted_quality:.2f} >= {quality_threshold:.2f}"
                )
                break
            elif attempt < max_synthesis_attempts - 1:
                logger.warning(
                    f"[AICreator] Quality below threshold: "
                    f"{synthesized.predicted_quality:.2f} < {quality_threshold:.2f}, retrying..."
                )
            else:
                logger.warning(
                    f"[AICreator] All {max_synthesis_attempts} attempts had quality below threshold, "
                    f"proceeding with quality={synthesized.predicted_quality:.2f}"
                )

        # 4. AI Instance 생성
        logger.info("[AICreator] Step 4/4: Materializing AI instance")
        ai_instance = await self.ai_materializer.materialize(
            synthesized=synthesized, intent=parsed_intent, user_id=user_id
        )
        logger.info(f"[AICreator] AI instance created: {ai_instance.ai_instance_id}")

        # 5. 응답 생성
        response = self._build_response(ai_instance, synthesized)

        logger.info(
            f"[AICreator] AI creation completed: {response.ai_instance_id}, quality={response.predicted_quality:.2f}"
        )

        return response

    def _build_response(self, ai_instance: AIInstance, synthesized) -> CreateAIResponse:
        """CreateAIResponse 생성"""
        pipeline = ai_instance.cognitive_pipeline or {}

        # 그래프 요약 생성
        graph_summary = self._build_graph_summary(pipeline)
        lifecycle_status = "active" if getattr(ai_instance, "is_active", True) else "inactive"

        return CreateAIResponse(
            ai_instance_id=ai_instance.ai_instance_id,
            name=ai_instance.name,
            status=lifecycle_status,
            predicted_quality=synthesized.predicted_quality,
            graph_summary=graph_summary,
            test_url="/api/v1/conversation/execute",
            source=synthesized.source,
        )

    def _build_graph_summary(self, pipeline: dict) -> GraphSummary:
        """그래프 요약 생성"""
        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])

        # 노드 타입별 개수
        node_types = {}
        for node_data in nodes.values():
            node_type = node_data.get("type", "unknown")
            node_types[node_type] = node_types.get(node_type, 0) + 1

        # 엣지 타입별 개수
        edge_types = {}
        for edge in edges:
            edge_type = edge.get("type", EdgeType.LINEAR.value)
            edge_types[edge_type] = edge_types.get(edge_type, 0) + 1

        # 복잡도 계산
        total_nodes = len(nodes)
        total_edges = len(edges)

        if total_nodes == 1:
            complexity = "simple"
        elif total_nodes <= 5 and all(t == EdgeType.LINEAR.value for t in edge_types.keys()):
            complexity = "moderate"
        else:
            complexity = "complex"

        return GraphSummary(
            total_nodes=total_nodes,
            total_edges=total_edges,
            node_types=node_types,
            edge_types=edge_types,
            entry_node=pipeline.get("entry_node_id", "unknown"),
            complexity=complexity,
        )


async def create_ai_from_request(
    db: AsyncSession, user_request: str, user_id: UUID, options: CreateOptions | None = None
) -> CreateAIResponse:
    """
    편의 함수: 자연어 요청에서 AI 생성

    Args:
        db: 데이터베이스 세션
        user_request: 사용자의 자연어 요청
        user_id: 사용자 ID
        options: 생성 옵션

    Returns:
        CreateAIResponse: 생성된 AI 정보
    """
    creator = AICreator(db)
    return await creator.create(user_request=user_request, user_id=user_id, options=options)
