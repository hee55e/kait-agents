from __future__ import annotations

from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import MaterializedProjection


def build_projection_envelope(projection: MaterializedProjection, *, source_filter: str) -> dict[str, Any]:
    """Build a diagnostics/provenance envelope for a materialized projection."""

    envelope = projection.to_envelope()
    envelope["source_filter"] = source_filter
    envelope["owner"] = "ContextBuilder.materialized_projection"
    envelope["version"] = "v1"
    return envelope


__all__ = ["build_projection_envelope"]
