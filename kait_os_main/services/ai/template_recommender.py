# 파일명: services/template_recommender.py
"""
Template Recommender Service

Phase 6: Natural Language Interface
의도 기반 유사 템플릿 검색 및 추천
"""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_template
from kait_os_main.schemas.ai_creator import ParsedIntent, TemplateInfo, TemplateRecommendations

logger = logging.getLogger(__name__)


class TemplateRecommender:
    """유사 템플릿 검색 및 추천"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def recommend(
        self, parsed_intent: ParsedIntent, min_quality: float = 0.7, top_k: int = 3, user_id: UUID | None = None
    ) -> TemplateRecommendations:
        """
        의도 기반 템플릿 추천

        Args:
            parsed_intent: 파싱된 사용자 의도
            min_quality: 최소 품질 점수 (0.0 ~ 1.0)
            top_k: 반환할 최대 템플릿 수
            user_id: 사용자 ID (사용자 템플릿 포함)

        Returns:
            TemplateRecommendations: 추천 결과
        """
        logger.info(
            f"[TemplateRecommender] Searching templates for domain={parsed_intent.domain}, "
            f"min_quality={min_quality}, top_k={top_k}"
        )

        # 1. 의도를 검색 쿼리로 변환
        query = self._build_search_query(parsed_intent)
        logger.debug(f"[TemplateRecommender] Search query: {query}")

        # 2. 템플릿 검색
        similar_templates = await self._search_templates(
            query=query,
            min_quality=min_quality,
            user_id=user_id,
            limit=top_k * 2,  # 필터링 여유분
        )

        if not similar_templates:
            logger.info("[TemplateRecommender] No templates found, recommending generate_new")
            return TemplateRecommendations(
                templates=[], recommendation="generate_new", reason="No similar templates found"
            )

        # 3. 품질 기반 필터링 및 정렬
        filtered = await self._filter_and_rank(similar_templates, min_quality)
        logger.info(f"[TemplateRecommender] Found {len(filtered)} quality templates")

        # 4. TemplateInfo로 변환
        template_infos = [
            TemplateInfo(
                template_id=t.template_id,
                name=t.name,
                category=t.category or "unknown",
                similarity_score=getattr(t, "_similarity_score", 0.5),  # search_templates에서 추가
                quality_score=t.avg_quality_score or 0.5,
                usage_count=t.use_count or 0,
                description=t.description,
            )
            for t in filtered[:top_k]
        ]

        # 5. 추천 전략 결정
        if template_infos and template_infos[0].similarity_score > 0.85:
            recommendation = "template_based"
            reason = f"High similarity ({template_infos[0].similarity_score:.2f}) with existing template"
        elif template_infos and template_infos[0].quality_score >= 0.7:
            # 품질 임계값 0.8 → 0.7로 낮춤 (template_save_threshold와 일치)
            recommendation = "template_based"
            reason = f"High quality ({template_infos[0].quality_score:.2f}) template found"
        else:
            recommendation = "generate_new"
            reason = "No sufficiently similar or high-quality templates found"

        logger.info(f"[TemplateRecommender] Recommendation: {recommendation} ({reason})")

        return TemplateRecommendations(templates=template_infos, recommendation=recommendation, reason=reason)

    def _build_search_query(self, intent: ParsedIntent) -> str:
        """의도를 검색 쿼리로 변환"""
        parts = [intent.domain, *intent.capabilities, *intent.keywords]
        return " ".join(parts)

    async def _search_templates(self, query: str, min_quality: float, user_id: UUID | None, limit: int) -> list:
        """템플릿 검색"""
        try:
            templates = await crud_template.search_templates(
                db=self.db, query=query, min_quality=min_quality, user_id=user_id, include_public=True, limit=limit
            )
            return templates
        except Exception as e:
            logger.error(f"[TemplateRecommender] Template search failed: {e}", exc_info=True)
            # Rollback transaction to recover from errors (e.g., UndefinedTableError)
            try:
                await self.db.rollback()
            except Exception as rollback_err:
                logger.debug(f"[TemplateRecommender] Rollback also failed: {rollback_err}")
            return []

    async def _filter_and_rank(self, templates: list, min_quality: float) -> list:
        """
        템플릿 필터링 및 정렬

        정렬 기준:
        1. 품질 점수 (quality_score)
        2. 유사도 점수 (similarity_score, 있으면)
        3. 사용 횟수 (usage_count)
        """
        # 품질 필터링
        filtered = [t for t in templates if (t.avg_quality_score or 0) >= min_quality]

        # 정렬: 품질 > 유사도 > 사용 횟수
        filtered.sort(
            key=lambda t: (-(t.avg_quality_score or 0), -getattr(t, "_similarity_score", 0), -(t.use_count or 0))
        )

        return filtered


async def recommend_templates(
    db: AsyncSession, parsed_intent: ParsedIntent, min_quality: float = 0.7, top_k: int = 3, user_id: UUID | None = None
) -> TemplateRecommendations:
    """
    편의 함수: 템플릿 추천

    Args:
        db: 데이터베이스 세션
        parsed_intent: 파싱된 의도
        min_quality: 최소 품질 점수
        top_k: 최대 반환 수
        user_id: 사용자 ID

    Returns:
        TemplateRecommendations: 추천 결과
    """
    recommender = TemplateRecommender(db)
    return await recommender.recommend(
        parsed_intent=parsed_intent, min_quality=min_quality, top_k=top_k, user_id=user_id
    )
