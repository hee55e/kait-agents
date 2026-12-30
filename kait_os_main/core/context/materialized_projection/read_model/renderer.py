from __future__ import annotations

from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import MaterializedProjection
from kait_os_main.core.context.materialized_projection.read_model.envelope import build_projection_envelope
from kait_os_main.schemas.context import ContextPart


def materialized_projection_to_context_part(
    projection: MaterializedProjection,
    *,
    source_filter: str,
    extra_metadata: dict[str, Any] | None = None,
) -> ContextPart:
    """Convert a materialized projection into a normal ContextPart."""

    metadata = dict(projection.metadata)
    metadata["materialized_projection"] = build_projection_envelope(projection, source_filter=source_filter)
    if extra_metadata:
        metadata.update(extra_metadata)
    return ContextPart(
        type=projection.context_part_type,
        content=projection.content,
        metadata=metadata,
    )


__all__ = ["materialized_projection_to_context_part"]
