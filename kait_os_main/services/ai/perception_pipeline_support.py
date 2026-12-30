from __future__ import annotations

import logging
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_context_filter, crud_cognitive_architecture

logger = logging.getLogger(__name__)


async def resolve_perception_pipeline_refs(
    db: AsyncSession,
    *,
    user_id,
    pipeline_input: list[object] | None,
    raise_http: bool = False,
) -> list[UUID]:
    """Resolve perception pipeline refs from UUID-or-name input into filter UUIDs."""
    if not pipeline_input:
        return []

    converted_pipeline: list[UUID] = []
    logger.info("[PerceptionPipeline] Original pipeline refs: %s", pipeline_input)

    for item in pipeline_input:
        try:
            converted_pipeline.append(UUID(str(item)))
            logger.debug("[PerceptionPipeline] '%s' is already a UUID", item)
            continue
        except (ValueError, AttributeError):
            pass

        context_filter = await crud_context_filter.get_filter_by_name(db, name=str(item))
        if context_filter is not None:
            converted_pipeline.append(context_filter.filter_id)
            logger.info("[PerceptionPipeline] Converted '%s' -> %s", item, context_filter.filter_id)
            continue

        logger.warning("[PerceptionPipeline] Filter name '%s' not found in database", item)
        if raise_http:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"필터를 찾을 수 없습니다: {item}",
            )
        raise ValueError(f"필터를 찾을 수 없습니다: {item}")

    await crud_cognitive_architecture.validate_perception_pipeline(db, converted_pipeline, user_id)
    logger.info("[PerceptionPipeline] Resolved pipeline refs: %s", converted_pipeline)
    return converted_pipeline
