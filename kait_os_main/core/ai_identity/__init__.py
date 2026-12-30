"""AI identity projection helpers.

Phase 1 owns deterministic, non-authoritative visual identity projections.
"""

from .visual_identity import (
    AI_VISUAL_IDENTITY_PROJECTION_VERSION,
    derive_ai_visual_identity,
    namespace_digest,
    normalize_ai_instance_id_for_visual_identity,
    resolve_ai_owned_surface_visual_identity,
    resolve_operator_visual_identity,
)

__all__ = [
    "AI_VISUAL_IDENTITY_PROJECTION_VERSION",
    "derive_ai_visual_identity",
    "namespace_digest",
    "normalize_ai_instance_id_for_visual_identity",
    "resolve_ai_owned_surface_visual_identity",
    "resolve_operator_visual_identity",
]
