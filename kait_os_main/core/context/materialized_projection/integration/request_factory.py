from __future__ import annotations

from typing import Any

from kait_os_main.core.context.filter_params import FilterParamRegistry
from kait_os_main.core.context.materialized_projection.contracts import (
    ProjectionIdentity,
    ProjectionMaterializationRequest,
)
from kait_os_main.core.context.materialized_projection.integration.manifest_policy import MaterializedProjectionPolicy
from kait_os_main.core.context.materialized_projection.keying import stable_projection_digest
from kait_os_main.core.context.materialized_projection.revisions.base import RevisionProviderContext
from kait_os_main.core.context.materialized_projection.revisions.registry import register_builtin_revision_providers


def _resolve_params(names: tuple[str, ...], *, processor: Any, pipeline_state: dict[str, Any], user_id: Any) -> dict[str, Any]:
    if not names:
        return {}
    context = {
        "processor": processor,
        "pipeline_state": pipeline_state,
        "user_id": user_id if user_id is not None else pipeline_state.get("user_id"),
        "session_id": pipeline_state.get("session_id"),
        "ai_instance_id": pipeline_state.get("ai_instance_id"),
    }
    return FilterParamRegistry.resolve_params(list(names), context)


def _fingerprint_named_values(values: dict[str, Any]) -> str | None:
    if not values:
        return None
    return stable_projection_digest(values)


async def build_materialized_projection_request(
    *,
    filter_type: str,
    policy: MaterializedProjectionPolicy,
    processor: Any,
    pipeline_state: dict[str, Any],
    user_id: Any = None,
    session_id: Any = None,
    ai_instance_id: Any = None,
    db_session: Any = None,
) -> ProjectionMaterializationRequest:
    """Build a deterministic materialized projection request from manifest policy."""

    identity_values = _resolve_params(
        policy.identity_dependencies,
        processor=processor,
        pipeline_state=pipeline_state,
        user_id=user_id,
    )
    query_values = _resolve_params(
        policy.query_dependencies,
        processor=processor,
        pipeline_state=pipeline_state,
        user_id=user_id,
    )
    projection_values = _resolve_params(
        policy.projection_dependencies,
        processor=processor,
        pipeline_state=pipeline_state,
        user_id=user_id,
    )
    identity = ProjectionIdentity(
        filter_type=filter_type,
        processor_id=identity_values.get("processor_id") or getattr(processor, "processor_id", None),
        user_id=identity_values.get("user_id") or user_id or pipeline_state.get("user_id"),
        session_id=identity_values.get("session_id") or session_id or pipeline_state.get("session_id"),
        ai_instance_id=identity_values.get("ai_instance_id") or ai_instance_id or pipeline_state.get("ai_instance_id"),
    )
    revision_context = RevisionProviderContext(
        filter_type=filter_type,
        processor=processor,
        pipeline_state=pipeline_state,
        user_id=user_id if user_id is not None else pipeline_state.get("user_id"),
        session_id=session_id if session_id is not None else pipeline_state.get("session_id"),
        ai_instance_id=ai_instance_id if ai_instance_id is not None else pipeline_state.get("ai_instance_id"),
        db_session=db_session,
    )
    revision_vector = await register_builtin_revision_providers().resolve_vector(
        policy.revision_dependencies,
        revision_context,
    )
    return ProjectionMaterializationRequest(
        identity=identity,
        revision_vector=revision_vector,
        budget=policy.budget,
        query_fingerprint=_fingerprint_named_values(query_values),
        projection_fingerprint=_fingerprint_named_values(
            {
                "identity_dependencies": identity_values,
                "projection_dependencies": projection_values,
            }
        ),
        materializer_version=policy.materializer_version,
    )


__all__ = ["build_materialized_projection_request"]
