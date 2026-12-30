# 파일명: crud/crud_template.py
"""
Template CRUD Operations

Phase 3: Template & Pattern System
AI Instance를 템플릿으로 저장하고, 템플릿에서 새 AI Instance를 생성합니다.
"""

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.db_models.template import AITemplate, TemplatePattern

logger = logging.getLogger(__name__)


# ============================================================================
# AITemplate CRUD
# ============================================================================


async def create_template_from_ai_instance(
    db: AsyncSession,
    ai_instance_id: UUID,
    user_id: UUID,
    name: str,
    category: str,
    description: str | None = None,
    tags: list[str] | None = None,
    is_public: bool = False,
    quality_override: float | None = None,
) -> AITemplate:
    """
    기존 AI Instance에서 템플릿 생성

    1. AI Instance 로드
    2. 품질 메트릭 수집 (Memory System 연동 또는 override 사용)
    3. 프로세서 설정 추출
    4. 템플릿 생성 및 commit

    Args:
        quality_override: 품질 점수 override (제공 시 Memory System 건너뜀)
    """
    # 1. AI Instance 로드
    result = await db.execute(select(AIInstance).where(AIInstance.ai_instance_id == ai_instance_id))
    ai_instance = result.scalar_one_or_none()

    if not ai_instance:
        raise ValueError(f"AI Instance {ai_instance_id} not found")

    # 2. 품질 메트릭 수집
    if quality_override is not None:
        # Override 사용 (Phase 6에서 사용)
        quality_score = quality_override
        success_rate = 0.0
        latency_ms = 0.0
        logger.info(f"[TemplateCRUD] Using quality override: {quality_score:.2f}")
    else:
        # Memory System 사용 (기존 방식)
        quality_score = 0.0
        success_rate = 0.0
        latency_ms = 0.0

        try:
            from kait_os_main.core.config import Config

            if Config.MEMORY_ENABLED:
                from kait_os_main.core.memory.quality import MetricsCollector, QualityScorer

                collector = MetricsCollector(db)
                metrics = await collector.collect_graph_metrics(ai_instance_id)

                scorer = QualityScorer()
                score_info = scorer.explain_score(metrics)

                quality_score = score_info.get("final_score", 0.0)
                success_rate = metrics.get("success_rate", 0.0)
                latency_ms = metrics.get("avg_latency_ms", 0.0)
        except Exception as e:
            logger.warning(f"[TemplateCRUD] Failed to collect quality metrics: {e}")

    # 3. 프로세서 설정 추출
    processor_configs = await _extract_processor_configs(db, ai_instance.cognitive_pipeline)

    # 4. 템플릿 생성
    template = AITemplate(
        name=name,
        description=description or ai_instance.description,
        category=category,
        tags=tags or [],
        cognitive_pipeline=ai_instance.cognitive_pipeline,
        processor_configs=processor_configs,
        avg_quality_score=quality_score,
        avg_success_rate=success_rate,
        avg_latency_ms=latency_ms,
        source_ai_instance_id=ai_instance_id,
        created_by=user_id,
        is_public=is_public,
    )

    db.add(template)
    await db.commit()  # commit 추가 (flush 대신)
    await db.refresh(template)

    logger.info(
        f"[TemplateCRUD] Created template '{name}' from AI Instance {ai_instance_id}, quality={quality_score:.2f}"
    )
    return template


async def _extract_processor_configs(db: AsyncSession, cognitive_pipeline: dict | None) -> dict[str, Any]:
    """그래프에서 프로세서 설정 추출.

    프로세서 참조 노드는 노드마다 개별 SELECT(N+1)를 돌리지 않고 단일 배치 조회로
    해석한다. (get_processors_by_ai_instance와 동일한 anti-N+1 패턴 —
    crud_cognitive_architecture.get_processor_units_batch 재사용)
    """
    if not cognitive_pipeline:
        return {}

    nodes = cognitive_pipeline.get("nodes", {})

    # 1) 프로세서 참조 노드의 processor_id를 파싱해 모은다(잘못된 UUID는 기존대로 skip+warn).
    processor_uuid_by_node: dict[str, UUID] = {}
    for node_id, node_data in nodes.items():
        if node_data.get("type", "") != "processor":
            continue
        processor_id = node_data.get("processor_id")
        if not processor_id:
            continue
        try:
            processor_uuid_by_node[node_id] = UUID(processor_id)
        except (ValueError, TypeError) as e:
            logger.warning(f"[TemplateCRUD] Invalid processor_id {processor_id!r} on node {node_id}: {e}")

    # 2) 참조된 ProcessorUnit을 한 번에 배치 조회(N+1 제거).
    units_by_id: dict[UUID, ProcessorUnit] = {}
    if processor_uuid_by_node:
        # 로컬 import로 crud 모듈 간 import 사이클 위험을 원천 차단.
        from kait_os_main.crud.ai.crud_cognitive_architecture import get_processor_units_batch

        try:
            units = await get_processor_units_batch(db, list(dict.fromkeys(processor_uuid_by_node.values())))
            units_by_id = {unit.processor_id: unit for unit in units}
        except Exception as e:
            logger.warning(f"[TemplateCRUD] Failed to batch-load processor units: {e}")

    # 3) 원래 노드 순서를 유지하며 configs를 구성(기존 동작과 동일).
    configs = {}
    for node_id, node_data in nodes.items():
        node_type = node_data.get("type", "")

        if node_type == "processor":
            processor = units_by_id.get(processor_uuid_by_node.get(node_id))
            if processor:
                configs[node_id] = {
                    "type": "processor",
                    "processor_type": processor.processor_type,
                    "config": processor.config,
                    "allowed_tools": list(processor.allowed_tools) if processor.allowed_tools else [],
                    "perception_pipeline": [str(p) for p in processor.perception_pipeline]
                    if processor.perception_pipeline
                    else [],
                }

        elif node_type in ("llm_node", "tool_node", "api_node", "script_node"):
            # 인라인 노드는 그대로 저장
            configs[node_id] = {"type": node_type, **{k: v for k, v in node_data.items() if k != "type"}}

    return configs


async def get_template(db: AsyncSession, template_id: UUID) -> AITemplate | None:
    """템플릿 조회"""
    result = await db.execute(select(AITemplate).where(AITemplate.template_id == template_id))
    return result.scalar_one_or_none()


async def list_templates(
    db: AsyncSession, user_id: UUID | None = None, include_public: bool = True
) -> list[AITemplate]:
    """템플릿 목록 조회"""
    conditions = []

    visibility_conditions = []
    if include_public:
        visibility_conditions.append(AITemplate.is_public == True)
    if user_id:
        visibility_conditions.append(AITemplate.created_by == user_id)

    if visibility_conditions:
        conditions.append(or_(*visibility_conditions))

    stmt = select(AITemplate)
    if conditions:
        stmt = stmt.where(and_(*conditions))
    stmt = stmt.order_by(AITemplate.avg_quality_score.desc())

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def search_templates(
    db: AsyncSession,
    query: str | None = None,
    category: str | None = None,
    min_quality: float = 0.0,
    tags: list[str] | None = None,
    user_id: UUID | None = None,
    include_public: bool = True,
    limit: int = 20,
    offset: int = 0,
) -> list[AITemplate]:
    """템플릿 검색"""
    conditions = []

    # 가시성 조건
    visibility_conditions = []
    if include_public:
        visibility_conditions.append(AITemplate.is_public == True)
    if user_id:
        visibility_conditions.append(AITemplate.created_by == user_id)
    if visibility_conditions:
        conditions.append(or_(*visibility_conditions))

    # 필터 조건
    if category:
        conditions.append(AITemplate.category == category)

    if min_quality > 0:
        conditions.append(AITemplate.avg_quality_score >= min_quality)

    if query:
        # Split query into keywords for tag matching
        query_keywords = [kw.strip() for kw in query.lower().split() if kw.strip()]

        # Build search conditions: name OR description OR category OR any tag
        search_conditions = [
            AITemplate.name.ilike(f"%{query}%"),
            AITemplate.description.ilike(f"%{query}%"),
            AITemplate.category.ilike(f"%{query}%"),
        ]

        # Add tag conditions (check if any keyword appears in tags)
        for keyword in query_keywords:
            # PostgreSQL ARRAY contains check (case-insensitive)
            search_conditions.append(func.lower(func.array_to_string(AITemplate.tags, " ")).contains(keyword))

        conditions.append(or_(*search_conditions))

    if tags:
        # ARRAY 포함 검색
        for tag in tags:
            conditions.append(AITemplate.tags.contains([tag]))

    # 쿼리 실행
    stmt = select(AITemplate)
    if conditions:
        stmt = stmt.where(and_(*conditions))
    stmt = stmt.order_by(AITemplate.avg_quality_score.desc()).offset(offset).limit(limit)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_top_templates_by_category(db: AsyncSession, category: str, limit: int = 5) -> list[AITemplate]:
    """카테고리별 상위 품질 템플릿"""
    result = await db.execute(
        select(AITemplate)
        .where(and_(AITemplate.category == category, AITemplate.is_public == True, AITemplate.avg_quality_score >= 0.7))
        .order_by(AITemplate.avg_quality_score.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def instantiate_template(
    db: AsyncSession, template_id: UUID, user_id: UUID, name: str, description: str | None = None
) -> AIInstance:
    """
    템플릿에서 새 AI Instance 생성

    1. 템플릿 로드
    2. 새 AI Instance 생성
    3. ProcessorUnit 복제 (필요 시)
    4. 사용 통계 업데이트
    """
    # 1. 템플릿 로드
    template = await get_template(db, template_id)
    if not template:
        raise ValueError(f"Template {template_id} not found")

    # 2. AI Instance 생성
    from kait_os_main.crud.ai import create_ai_instance
    from kait_os_main.schemas.cognitive_architecture import AIInstanceCreate

    ai_instance = await create_ai_instance(
        db=db,
        user_id=user_id,
        ai_instance_data=AIInstanceCreate(
            name=name,
            description=description or template.description,
            cognitive_pipeline=template.cognitive_pipeline,
            category=template.category,
            tags=list(template.tags) if template.tags else [],
        ),
    )

    # 3. ProcessorUnit 복제 및 매핑
    await _clone_processors_for_instance(db, template, ai_instance, user_id)

    # 4. 사용 통계 업데이트
    template.instantiation_count += 1
    template.use_count += 1

    await db.flush()
    await db.refresh(ai_instance)

    logger.info(f"[TemplateCRUD] Instantiated template '{template.name}' as AI Instance '{name}'")
    return ai_instance


async def _clone_processors_for_instance(
    db: AsyncSession, template: AITemplate, ai_instance: AIInstance, user_id: UUID
) -> None:
    """프로세서 유닛 복제 및 cognitive_pipeline 업데이트"""
    processor_configs = template.processor_configs or {}
    node_mapping: dict[str, str] = {}  # old_processor_id -> new_processor_id

    for node_id, config in processor_configs.items():
        if config.get("type") == "processor" and config.get("processor_type"):
            # ProcessorUnit 복제
            from kait_os_main.crud.ai import create_processor_unit
            from kait_os_main.schemas.cognitive_architecture import ProcessorUnitCreate

            new_processor = await create_processor_unit(
                db=db,
                user_id=user_id,
                processor_data=ProcessorUnitCreate(
                    name=f"{template.name}_{node_id}",
                    processor_type=config["processor_type"],
                    config=config.get("config", {}),
                    allowed_tools=config.get("allowed_tools", []),
                    perception_pipeline=[],  # UUID 변환 필요하므로 빈 배열
                    perception_config={},
                ),
            )

            # 매핑 저장
            old_processor_id = ai_instance.cognitive_pipeline.get("nodes", {}).get(node_id, {}).get("processor_id")
            if old_processor_id:
                node_mapping[node_id] = str(new_processor.processor_id)

    # cognitive_pipeline 업데이트
    if node_mapping:
        pipeline = dict(ai_instance.cognitive_pipeline)  # 복사본 생성
        nodes = dict(pipeline.get("nodes", {}))

        for node_id, new_processor_id in node_mapping.items():
            if node_id in nodes:
                nodes[node_id] = dict(nodes[node_id])
                nodes[node_id]["processor_id"] = new_processor_id

        pipeline["nodes"] = nodes
        ai_instance.cognitive_pipeline = pipeline


async def update_template(db: AsyncSession, template_id: UUID, update_data: dict[str, Any]) -> AITemplate | None:
    """템플릿 업데이트"""
    template = await get_template(db, template_id)
    if not template:
        return None

    for key, value in update_data.items():
        if hasattr(template, key) and key not in ("template_id", "created_at", "created_by"):
            setattr(template, key, value)

    await db.flush()
    await db.refresh(template)
    return template


async def delete_template(db: AsyncSession, template_id: UUID) -> bool:
    """템플릿 삭제"""
    template = await get_template(db, template_id)
    if not template:
        return False

    await db.delete(template)
    await db.flush()
    return True


# ============================================================================
# TemplatePattern CRUD
# ============================================================================


async def create_pattern(
    db: AsyncSession,
    name: str,
    pattern_structure: dict,
    description: str | None = None,
    applicable_categories: list[str] | None = None,
    discovered_from_templates: list[str] | None = None,
) -> TemplatePattern:
    """패턴 생성"""
    pattern = TemplatePattern(
        name=name,
        description=description,
        pattern_structure=pattern_structure,
        applicable_categories=applicable_categories or [],
        discovered_from_templates=discovered_from_templates or [],
    )

    db.add(pattern)
    await db.flush()
    await db.refresh(pattern)

    logger.info(f"[TemplateCRUD] Created pattern '{name}'")
    return pattern


async def get_pattern(db: AsyncSession, pattern_id: UUID) -> TemplatePattern | None:
    """패턴 조회"""
    result = await db.execute(select(TemplatePattern).where(TemplatePattern.pattern_id == pattern_id))
    return result.scalar_one_or_none()


async def list_patterns(db: AsyncSession, category: str | None = None, limit: int = 20) -> list[TemplatePattern]:
    """패턴 목록 조회"""
    stmt = select(TemplatePattern)

    if category:
        stmt = stmt.where(TemplatePattern.applicable_categories.contains([category]))

    stmt = stmt.order_by(TemplatePattern.usage_count.desc()).limit(limit)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def increment_pattern_usage(db: AsyncSession, pattern_id: UUID) -> bool:
    """패턴 사용 횟수 증가"""
    pattern = await get_pattern(db, pattern_id)
    if not pattern:
        return False

    pattern.usage_count += 1
    await db.flush()
    return True
