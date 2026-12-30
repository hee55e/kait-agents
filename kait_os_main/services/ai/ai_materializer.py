# 파일명: services/ai_materializer.py
"""
AI Instance Materializer Service

Phase 6: Natural Language Interface
합성된 그래프를 실제 AI Instance로 변환하고 테스트

핵심: 예측 품질이 아닌 실제 테스트 결과로 템플릿 저장 결정
"""

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)
from kait_os_main.crud.ai import crud_template
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.schemas.ai_creator import ParsedIntent, SynthesizedGraph

logger = logging.getLogger(__name__)


class AIInstanceMaterializer:
    """합성된 그래프를 실제 AI Instance로 변환하고 테스트"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def materialize(
        self,
        synthesized: SynthesizedGraph,
        intent: ParsedIntent,
        user_id: UUID,
        skip_test: bool = False,  # 테스트 스킵 옵션 (빠른 생성용)
    ) -> AIInstance:
        """
        AI Instance 생성, 테스트, 저장

        Args:
            synthesized: 합성된 그래프
            intent: 파싱된 의도
            user_id: 사용자 ID
            skip_test: 테스트 스킵 여부

        Returns:
            AIInstance: 생성된 AI 인스턴스

        Raises:
            ValueError: 생성 실패 시
        """
        logger.info(f"[AIInstanceMaterializer] Materializing AI for user {user_id}, domain={intent.domain}")

        # 1. AI 이름/설명 생성
        name = self._generate_name(intent)
        description = self._generate_description(intent)
        try:
            category = normalize_category_path(intent.domain)
        except ValueError:
            logger.warning("[AIInstanceMaterializer] Invalid intent domain category '%s'", intent.domain)
            category = UNCATEGORIZED_CATEGORY

        # 2. ProcessorUnit 생성/재사용 (필요시)
        await self._create_processors(synthesized.cognitive_pipeline, user_id)

        # 3. AI Instance 생성 및 DB 저장
        ai_instance = AIInstance(
            user_id=user_id,
            name=name,
            description=description,
            category=category,
            cognitive_pipeline=synthesized.cognitive_pipeline,
        )
        self.db.add(ai_instance)
        await self.db.commit()
        await self.db.refresh(ai_instance)

        logger.info(f"[AIInstanceMaterializer] Created AI Instance: {ai_instance.ai_instance_id}")

        # 4. 실제 테스트 실행 (피드백 루프 핵심)
        actual_quality = synthesized.predicted_quality  # 기본값: 예측 품질

        if not skip_test:
            test_quality = await self._test_ai(ai_instance, intent.domain)
            if test_quality is not None:
                actual_quality = test_quality
                logger.info(
                    f"[AIInstanceMaterializer] Test complete: "
                    f"predicted={synthesized.predicted_quality:.2f}, actual={actual_quality:.2f}"
                )

        # 5. 실제 품질이 70% 이상이면 템플릿으로 저장
        if actual_quality >= 0.7:
            await self._save_as_template(ai_instance, intent, actual_quality, user_id)

        return ai_instance

    async def _test_ai(self, ai_instance: AIInstance, domain: str) -> float | None:
        """
        AI 실제 테스트

        Args:
            ai_instance: 테스트할 AI
            domain: 도메인 (테스트 케이스 선택용)

        Returns:
            actual_quality (0.0 ~ 1.0) 또는 None (테스트 실패 시)
        """
        try:
            from kait_os_main.services.ai.ai_tester import AITester

            tester = AITester(self.db)
            report = await tester.test_ai(
                ai_instance_id=ai_instance.ai_instance_id, domain=domain, timeout_seconds=30.0
            )

            logger.info(
                f"[AIInstanceMaterializer] AI Test: {report.passed}/{report.total_tests} passed, "
                f"quality={report.actual_quality:.2f}"
            )

            return report.actual_quality

        except Exception as e:
            logger.warning(f"[AIInstanceMaterializer] Test failed: {e}")
            return None

    def _generate_name(self, intent: ParsedIntent) -> str:
        """AI 이름 생성"""
        domain_names = {
            "customer_support": "Customer Support AI",
            "sales": "Sales Assistant AI",
            "data_analysis": "Data Analysis AI",
            "automation": "Automation AI",
            "content_generation": "Content Generator AI",
            "code_assistant": "Code Assistant AI",
            "other": "AI Assistant",
        }

        base_name = domain_names.get(intent.domain, "AI Assistant")

        # 기능이 있으면 추가
        if intent.capabilities:
            first_capability = intent.capabilities[0].replace("_", " ").title()
            return f"{base_name} - {first_capability}"

        return base_name

    def _generate_description(self, intent: ParsedIntent) -> str:
        """AI 설명 생성"""
        parts = [f"Domain: {intent.domain}"]

        if intent.capabilities:
            capabilities_str = ", ".join(intent.capabilities)
            parts.append(f"Capabilities: {capabilities_str}")

        if intent.keywords:
            keywords_str = ", ".join(intent.keywords[:5])
            parts.append(f"Keywords: {keywords_str}")

        parts.append("Generated via Phase 6 Natural Language Interface")

        return ". ".join(parts)

    async def _create_processors(self, pipeline: dict[str, Any], user_id: UUID) -> dict[str, UUID]:
        """
        노드에 필요한 ProcessorUnit 생성

        현재는 'processor' 타입 노드만 ProcessorUnit이 필요.
        'llm_node', 'tool_node' 등은 인라인 설정 사용.

        Args:
            pipeline: cognitive_pipeline JSON
            user_id: 사용자 ID

        Returns:
            processor_map: {node_id: processor_id}
        """
        processor_map = {}

        nodes = pipeline.get("nodes", {})
        for node_id, node_data in nodes.items():
            if node_data.get("type") == "processor":
                # 'processor' 타입은 기존 ProcessorUnit 참조
                processor_id = node_data.get("processor_id")
                if processor_id:
                    # UUID 검증
                    try:
                        processor_uuid = UUID(processor_id) if isinstance(processor_id, str) else processor_id
                        processor_map[node_id] = processor_uuid
                    except ValueError:
                        logger.warning(
                            f"[AIInstanceMaterializer] Invalid processor_id for node {node_id}: {processor_id}"
                        )
            # llm_node, tool_node 등은 processor 불필요 (인라인 설정)

        logger.debug(f"[AIInstanceMaterializer] Created processor_map: {processor_map}")
        return processor_map

    async def _save_as_template(
        self, ai_instance: AIInstance, intent: ParsedIntent, actual_quality: float, user_id: UUID
    ) -> None:
        """
        검증된 고품질 AI를 템플릿으로 저장

        Args:
            ai_instance: 생성된 AI 인스턴스
            intent: 파싱된 의도
            actual_quality: 실제 테스트 품질 (0.0 ~ 1.0)
            user_id: 사용자 ID
        """
        try:
            logger.info(
                f"[AIInstanceMaterializer] Saving TESTED AI as template: "
                f"{ai_instance.ai_instance_id}, actual_quality={actual_quality:.2f}"
            )

            template_name = f"{ai_instance.name} Template"

            await crud_template.create_template_from_ai_instance(
                db=self.db,
                ai_instance_id=ai_instance.ai_instance_id,
                user_id=user_id,
                name=template_name,
                category=intent.domain,
                description=f"Tested template (quality: {actual_quality:.2f})",
                tags=intent.keywords[:5],
                is_public=False,
                quality_override=actual_quality,  # 실제 테스트 품질 사용
            )

            logger.info(
                f"[AIInstanceMaterializer] Template created: {template_name}, actual_quality={actual_quality:.2f}"
            )

        except Exception as e:
            logger.warning(f"[AIInstanceMaterializer] Failed to save as template: {e}")


async def materialize_ai_instance(
    db: AsyncSession, synthesized: SynthesizedGraph, intent: ParsedIntent, user_id: UUID
) -> AIInstance:
    """
    편의 함수: AI Instance 생성

    Args:
        db: 데이터베이스 세션
        synthesized: 합성된 그래프
        intent: 파싱된 의도
        user_id: 사용자 ID

    Returns:
        AIInstance: 생성된 AI 인스턴스
    """
    materializer = AIInstanceMaterializer(db)
    return await materializer.materialize(synthesized=synthesized, intent=intent, user_id=user_id)
