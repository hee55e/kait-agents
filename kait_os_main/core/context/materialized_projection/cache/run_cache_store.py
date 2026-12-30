from __future__ import annotations

import copy
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import MaterializedProjection, ProjectionBudget
from kait_os_main.schemas.context_keys import PIPELINE_STATE_RUN_CACHE

from kait_os_main.utils.json_utils import clone_json_value

MATERIALIZED_PROJECTION_CACHE = "_context_materialized_projection_cache"


class RunCacheProjectionStore:
    """Projection cache backed by pipeline_state['_run_cache'].

    This first store is request/session-runtime scoped only. It does not introduce
    a global cache authority and therefore preserves current production behavior
    unless explicitly used by an opt-in integration layer.
    """

    def __init__(self, pipeline_state: dict[str, Any]) -> None:
        self.pipeline_state = pipeline_state

    def _bucket(self) -> dict[tuple[str, ...], MaterializedProjection]:
        run_cache = self.pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            run_cache = {}
            self.pipeline_state[PIPELINE_STATE_RUN_CACHE] = run_cache
        bucket = run_cache.get(MATERIALIZED_PROJECTION_CACHE)
        if not isinstance(bucket, dict):
            bucket = {}
            run_cache[MATERIALIZED_PROJECTION_CACHE] = bucket
        return bucket

    @staticmethod
    def _clone_projection_content(content: Any) -> Any:
        if isinstance(content, (dict, list, tuple, set, frozenset)):
            return clone_json_value(content)
        if content is None or isinstance(content, (str, int, float, bool, bytes)):
            return content
        return copy.deepcopy(content)

    @staticmethod
    def _clone_projection(projection: MaterializedProjection) -> MaterializedProjection:
        return MaterializedProjection(
            content=RunCacheProjectionStore._clone_projection_content(projection.content),
            context_part_type=projection.context_part_type,
            metadata=clone_json_value(projection.metadata),
            revision_digest=projection.revision_digest,
            budget=ProjectionBudget(
                max_tokens=projection.budget.max_tokens,
                overflow=projection.budget.overflow,
                chars_per_token=projection.budget.chars_per_token,
            ),
            materializer_version=projection.materializer_version,
            estimated_tokens=projection.estimated_tokens,
            truncated=projection.truncated,
            freshness=projection.freshness,
        )

    def get(self, key: tuple[str, ...]) -> MaterializedProjection | None:
        value = self._bucket().get(key)
        if not isinstance(value, MaterializedProjection):
            return None
        return self._clone_projection(value)

    def set(self, key: tuple[str, ...], projection: MaterializedProjection) -> None:
        self._bucket()[key] = self._clone_projection(projection)

    def delete(self, key: tuple[str, ...]) -> None:
        self._bucket().pop(key, None)


    def invalidate_filter(self, filter_type: str) -> int:
        normalized_filter_type = str(filter_type or "").strip()
        if not normalized_filter_type:
            return 0
        bucket = self._bucket()
        matching_keys = [
            key
            for key in bucket
            if isinstance(key, tuple)
            and len(key) >= 3
            and key[0] == "context_materialized_projection"
            and key[2] == normalized_filter_type
        ]
        for key in matching_keys:
            bucket.pop(key, None)
        return len(matching_keys)


__all__ = ["MATERIALIZED_PROJECTION_CACHE", "RunCacheProjectionStore"]
