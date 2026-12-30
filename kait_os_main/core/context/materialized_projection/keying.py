from __future__ import annotations

from hashlib import sha256
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import (
    ProjectionMaterializationRequest,
    RevisionVector,
)
from kait_os_main.utils.json_utils import safe_json_dumps, to_json_compatible

_KEY_PREFIX = "context_materialized_projection"
_KEY_VERSION = "v1"


def canonical_projection_payload(value: Any) -> Any:
    """Return JSON-compatible deterministic payload input for digests."""

    return to_json_compatible(value)


def stable_projection_json(value: Any) -> str:
    """Stable JSON serialization for projection keys and revision digests."""

    return safe_json_dumps(
        canonical_projection_payload(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def stable_projection_digest(value: Any) -> str:
    return sha256(stable_projection_json(value).encode("utf-8")).hexdigest()


def revision_vector_digest(vector: RevisionVector) -> str:
    return stable_projection_digest(vector.to_payload())


def build_projection_cache_key(request: ProjectionMaterializationRequest) -> tuple[str, str, str, str, str]:
    """Build a deterministic tuple key safe for pipeline_state run_cache storage."""

    payload = request.to_key_payload()
    revision_digest = revision_vector_digest(request.revision_vector)
    payload["revision_digest"] = revision_digest
    return (
        _KEY_PREFIX,
        _KEY_VERSION,
        request.identity.filter_type,
        request.materializer_version,
        stable_projection_digest(payload),
    )


__all__ = [
    "build_projection_cache_key",
    "canonical_projection_payload",
    "revision_vector_digest",
    "stable_projection_digest",
    "stable_projection_json",
]
