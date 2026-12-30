from __future__ import annotations

from datetime import UTC, datetime

from kait_os_main.core.context.materialized_projection.cache.store import ProjectionCacheStore
from kait_os_main.core.context.materialized_projection.contracts import (
    MaterializedProjection,
    ProjectionCacheDecision,
    ProjectionMaterializationRequest,
)
from kait_os_main.core.context.materialized_projection.integration.manifest_policy import MaterializedProjectionPolicy
from kait_os_main.core.context.materialized_projection.keying import build_projection_cache_key, revision_vector_digest


def task_route_deadline_current(metadata: dict) -> bool:
    """Only route-bearing projections opt in; no DB/revision/TTL side effects."""
    value = metadata.get("task_route_valid_until")
    if value is None:
        return True
    try:
        deadline = datetime.fromisoformat(value)
        return deadline.tzinfo is not None and deadline > datetime.now(UTC)
    except (ValueError, TypeError):
        return False


def context_parts_route_deadline_current(parts) -> bool:
    values = parts if isinstance(parts, list) else [parts]
    return all(task_route_deadline_current(getattr(part, "metadata", None) or {}) for part in values)


def lookup_materialized_projection(
    *,
    policy: MaterializedProjectionPolicy,
    request: ProjectionMaterializationRequest,
    store: ProjectionCacheStore,
) -> ProjectionCacheDecision:
    """Look up a materialized projection without changing filter execution.

    This adapter is intentionally side-effect-light: disabled policy means bypass;
    non-fresh revision vectors mean stale; missing entries mean miss. Future
    ContextBuilder hooks can call this and safely fall back to filter.apply().
    """

    if policy.should_bypass:
        return ProjectionCacheDecision(status="bypass", reason="materialized_projection_disabled")
    if not request.revision_vector.is_fresh:
        return ProjectionCacheDecision(status="stale", reason="revision_vector_not_fresh")

    projection = store.get(build_projection_cache_key(request))
    if projection is None:
        return ProjectionCacheDecision(status="miss", reason="projection_not_cached")
    if not task_route_deadline_current(projection.metadata):
        return ProjectionCacheDecision(status="stale", reason="task_route_deadline_elapsed")
    expected_revision_digest = revision_vector_digest(request.revision_vector)
    if projection.revision_digest != expected_revision_digest:
        return ProjectionCacheDecision(status="stale", reason="revision_digest_mismatch")
    if projection.freshness != "fresh":
        return ProjectionCacheDecision(status="stale", reason=f"projection_freshness_{projection.freshness}")
    return ProjectionCacheDecision(
        status="hit",
        projection=projection,
        reason="projection_fresh",
    )


def store_materialized_projection(
    *,
    request: ProjectionMaterializationRequest,
    projection: MaterializedProjection,
    store: ProjectionCacheStore,
) -> None:
    """Store a projection under the deterministic request cache key."""

    store.set(build_projection_cache_key(request), projection)


__all__ = ["lookup_materialized_projection", "store_materialized_projection"]
