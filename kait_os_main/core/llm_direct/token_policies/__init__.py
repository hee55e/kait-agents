"""Provider-neutral token policy helpers for LLM direct runtime."""

from __future__ import annotations

from typing import Any

from .google_media import (
    google_media_token_cost,
    normalize_google_media_resolution_level,
)
from .openai_media import (
    is_openai_vision_model,
    openai_image_token_cost,
    openai_image_token_estimate,
)
from .output_budget import (
    DEFAULT_OUTPUT_HEADROOM_TOKENS,
    DEFAULT_UNKNOWN_OUTPUT_TOKENS,
    parse_positive_int,
    resolve_adaptive_output_budget,
    resolve_manifest_model_max_output,
)


def normalize_media_resolution_level(
    value: Any,
    *,
    model_name: str | None = None,
    allow_ultra_high: bool = False,
) -> str | None:
    """Normalize a provider media-resolution hint without exposing provider modules to runtime callers."""
    if _is_google_media_model(model_name):
        return normalize_google_media_resolution_level(value, allow_ultra_high=allow_ultra_high)
    return None


def resolve_provider_media_token_cost(
    *,
    model_name: str | None,
    media_kind: str,
    resolution: str | None,
    width: int | None = None,
    height: int | None = None,
    detail: Any = None,
) -> int | None:
    """Return provider-specific media token cost when a policy owns the model family.

    OpenAI vision cost is a function of the image's pixel size and ``detail``, so
    those are optional inputs. Without them the policy returns ``None`` and the
    caller keeps its generic estimate instead of assuming a size.
    """
    if (media_kind or "").strip().lower() == "image" and is_openai_vision_model(model_name):
        return openai_image_token_cost(
            model_name=model_name,
            detail=detail,
            width=width,
            height=height,
        )
    if _is_google_media_model(model_name):
        return google_media_token_cost(
            model_name=model_name,
            media_kind=media_kind,
            resolution=resolution,
        )
    return None


def _is_google_media_model(model_name: str | None) -> bool:
    normalized = (model_name or "").lower()
    return "gemini-3" in normalized or "gemini-2.5" in normalized


__all__ = [
    "DEFAULT_OUTPUT_HEADROOM_TOKENS",
    "DEFAULT_UNKNOWN_OUTPUT_TOKENS",
    "is_openai_vision_model",
    "normalize_media_resolution_level",
    "openai_image_token_cost",
    "openai_image_token_estimate",
    "parse_positive_int",
    "resolve_adaptive_output_budget",
    "resolve_manifest_model_max_output",
    "resolve_provider_media_token_cost",
]
