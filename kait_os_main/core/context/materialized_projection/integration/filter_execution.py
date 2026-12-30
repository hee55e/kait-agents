from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.context.materialized_projection.budget import apply_projection_budget
from kait_os_main.core.context.materialized_projection.cache import RunCacheProjectionStore
from kait_os_main.core.context.materialized_projection.contracts import MaterializedProjection
from kait_os_main.core.context.materialized_projection.integration.builder_adapter import (
    lookup_materialized_projection,
    store_materialized_projection,
)
from kait_os_main.core.context.materialized_projection.integration.manifest_policy import get_materialized_projection_policy
from kait_os_main.core.context.materialized_projection.integration.request_factory import build_materialized_projection_request
from kait_os_main.core.context.materialized_projection.keying import revision_vector_digest
from kait_os_main.core.context.materialized_projection.read_model import materialized_projection_to_context_part
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


def _projection_diagnostic(
    *,
    operation: str,
    status: str,
    reason: str,
    revision_vector: Any = None,
    budget: Any = None,
    projection: MaterializedProjection | None = None,
    budgeted: Any = None,
    error: Exception | None = None,
) -> dict[str, Any]:
    diagnostic: dict[str, Any] = {
        "version": "v1",
        "owner": "ContextBuilder.materialized_projection",
        "operation": operation,
        "status": str(status or "unknown"),
        "reason": str(reason or "unspecified"),
    }
    if revision_vector is not None and hasattr(revision_vector, "to_payload"):
        diagnostic["revision_vector"] = revision_vector.to_payload()
        diagnostic["revision_fresh"] = bool(getattr(revision_vector, "is_fresh", False))
    if budget is not None and hasattr(budget, "to_payload"):
        diagnostic["budget"] = budget.to_payload()
    if projection is not None:
        diagnostic.update(
            {
                "estimated_tokens": int(projection.estimated_tokens),
                "truncated": bool(projection.truncated),
                "freshness": str(projection.freshness),
                "materializer_version": str(projection.materializer_version),
            }
        )
    if budgeted is not None:
        diagnostic.update(
            {
                "estimated_tokens": int(getattr(budgeted, "estimated_tokens", 0) or 0),
                "truncated": bool(getattr(budgeted, "truncated", False)),
                "overflow": str(getattr(budgeted, "overflow", "") or ""),
                "max_tokens": getattr(budgeted, "max_tokens", None),
            }
        )
    if error is not None:
        diagnostic["error_type"] = type(error).__name__
    return diagnostic


async def try_get_materialized_projection_context_parts(
    *,
    db_session: Any,
    filter_name: str,
    manifest_model: Any,
    processor: Any,
    pipeline_state: dict[str, Any],
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    dirty: bool = False,
) -> tuple[dict[str, Any], list[ContextPart] | None]:
    """Return opt-in materialized projection ContextParts or None.

    Status values are diagnostic only. Any failure falls back to existing
    filter.apply() execution.
    """

    policy = get_materialized_projection_policy(manifest_model)
    if not policy.enabled:
        return _projection_diagnostic(
            operation="lookup",
            status="bypass",
            reason="materialized_projection_disabled",
            budget=policy.budget,
        ), None

    if dirty:
        invalidated_count = RunCacheProjectionStore(pipeline_state).invalidate_filter(filter_name)
        diagnostic = _projection_diagnostic(
            operation="lookup",
            status="bypass",
            reason="dirty_filter_requires_fresh_execution",
            budget=policy.budget,
        )
        diagnostic["invalidated_projection_count"] = invalidated_count
        return diagnostic, None
    request = None
    try:
        request = await build_materialized_projection_request(
            filter_type=filter_name,
            policy=policy,
            processor=processor,
            pipeline_state=pipeline_state,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            db_session=db_session,
        )
        decision = lookup_materialized_projection(
            policy=policy,
            request=request,
            store=RunCacheProjectionStore(pipeline_state),
        )
        diagnostic = _projection_diagnostic(
            operation="lookup",
            status=decision.status,
            reason=decision.reason or "cache_decision_without_reason",
            revision_vector=request.revision_vector,
            budget=request.budget,
            projection=decision.projection,
        )
        if not decision.should_use_projection or decision.projection is None:
            return diagnostic, None
        return diagnostic, [
            materialized_projection_to_context_part(
                decision.projection,
                source_filter=filter_name,
                extra_metadata={
                    "materialized_projection_cache_status": "hit",
                    "materialized_projection_diagnostic": diagnostic,
                },
            )
        ]
    except Exception as exc:
        logger.warning(
            "Materialized projection lookup failed for filter '%s'; falling back to filter.apply(): %s",
            filter_name,
            exc,
        )
        return _projection_diagnostic(
            operation="lookup",
            status="fallback",
            reason="lookup_exception",
            revision_vector=getattr(request, "revision_vector", None),
            budget=getattr(request, "budget", policy.budget),
            error=exc,
        ), None


async def store_materialized_projection_from_context_parts(
    *,
    db_session: Any,
    filter_name: str,
    manifest_model: Any,
    processor: Any,
    pipeline_state: dict[str, Any],
    session_id: Any,
    user_id: Any,
    ai_instance_id: Any,
    context_parts: list[ContextPart],
) -> dict[str, Any]:
    """Store a fresh single-part filter result as an opt-in materialized projection."""

    policy = get_materialized_projection_policy(manifest_model)
    if not policy.enabled:
        return _projection_diagnostic(
            operation="store",
            status="bypass",
            reason="materialized_projection_disabled",
            budget=policy.budget,
        )
    if len(context_parts) != 1 or not isinstance(context_parts[0], ContextPart):
        return _projection_diagnostic(
            operation="store",
            status="skipped_shape",
            reason="single_context_part_required",
            budget=policy.budget,
        )
    request = None
    try:
        request = await build_materialized_projection_request(
            filter_type=filter_name,
            policy=policy,
            processor=processor,
            pipeline_state=pipeline_state,
            user_id=user_id,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            db_session=db_session,
        )
        if not request.revision_vector.is_fresh:
            return _projection_diagnostic(
                operation="store",
                status="skipped_stale_revision",
                reason="revision_vector_not_fresh",
                revision_vector=request.revision_vector,
                budget=request.budget,
            )
        source_part = context_parts[0]
        budgeted = apply_projection_budget(source_part.content, request.budget)
        projection = MaterializedProjection(
            content=budgeted.content,
            context_part_type=source_part.type,
            metadata=dict(source_part.metadata or {}),
            revision_digest=revision_vector_digest(request.revision_vector),
            budget=request.budget,
            materializer_version=request.materializer_version,
            estimated_tokens=budgeted.estimated_tokens,
            truncated=budgeted.truncated,
        )
        store_materialized_projection(
            request=request,
            projection=projection,
            store=RunCacheProjectionStore(pipeline_state),
        )
        return _projection_diagnostic(
            operation="store",
            status="stored",
            reason="projection_stored",
            revision_vector=request.revision_vector,
            budget=request.budget,
            projection=projection,
            budgeted=budgeted,
        )
    except Exception as exc:
        logger.warning(
            "Materialized projection store failed for filter '%s'; keeping filter.apply() result: %s",
            filter_name,
            exc,
        )
        return _projection_diagnostic(
            operation="store",
            status="fallback",
            reason="store_exception",
            revision_vector=getattr(request, "revision_vector", None),
            budget=getattr(request, "budget", policy.budget),
            error=exc,
        )


__all__ = [
    "try_get_materialized_projection_context_parts",
    "store_materialized_projection_from_context_parts",
]
