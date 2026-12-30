"""OpenAI vision image token policy helpers.

Source: developers.openai.com image-input cost guide (2026-12). Two tokenization
families exist and they are not interchangeable:

- **patch-based**: after the model's own resize rule the image is covered by
  32x32 patches, and the patch count is multiplied by a per-model factor.
- **tile-based**: a fixed base token count plus 512x512 tiles.

An unrecognized model returns ``None`` so the caller keeps its generic estimate
instead of silently applying the wrong formula to a different provider's model.

The 30,000-patch ceiling is a hard provider admission limit: a request over it is
refused rather than downscaled. We trim locally before sending (see
``multimodal_parts.execution.image``), so the estimate models the size that
actually goes on the wire.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

_PATCH_EDGE = 32
_TILE_EDGE = 512
_MAX_PROVIDER_PATCHES = 30_000


def count_image_patches(width: int, height: int) -> int:
    """Count 32x32 patches covering the image; a partial edge patch still counts."""
    if width <= 0 or height <= 0:
        return 0
    return math.ceil(width / _PATCH_EDGE) * math.ceil(height / _PATCH_EDGE)


@dataclass(frozen=True)
class _PatchSizing:
    """One detail level's resize rule.

    ``box`` is a square envelope the image must fit inside (aspect preserved, no
    upscaling). ``max_patches`` is the resize-time patch budget; ``None`` means
    this level does not resize for patches.
    """

    box: int
    max_patches: int | None = None


@dataclass(frozen=True)
class _PatchFamily:
    multiplier: float
    levels: dict[str, _PatchSizing]
    default_level: str


def _levels_512_2500_65535() -> dict[str, _PatchSizing]:
    """gpt-6-astra: low is a 512 box, high is 2,500 patches, original keeps size."""
    return {
        "low": _PatchSizing(box=512),
        "high": _PatchSizing(box=65_535, max_patches=2_500),
        "original": _PatchSizing(box=65_535),
        "auto": _PatchSizing(box=65_535),
    }


def _levels_512_2048_2500() -> dict[str, _PatchSizing]:
    """gpt-5.6 family: high also fits a 2048 box, not just the patch budget."""
    return {
        "low": _PatchSizing(box=512),
        "high": _PatchSizing(box=2_048, max_patches=2_500),
        "original": _PatchSizing(box=65_535),
        "auto": _PatchSizing(box=65_535),
    }


def _levels_512_2500_10000_6000() -> dict[str, _PatchSizing]:
    """gpt-5.5: original is bounded at 10,000 patches and a 6,000 side."""
    return {
        "low": _PatchSizing(box=512),
        "high": _PatchSizing(box=2_048, max_patches=2_500),
        "original": _PatchSizing(box=6_000, max_patches=10_000),
        "auto": _PatchSizing(box=6_000, max_patches=10_000),
    }


def _levels_6144_low_2500_high() -> dict[str, _PatchSizing]:
    """gpt-5.4 family: low is *cheaper-looking but larger* than high (6,144 patches)."""
    return {
        "low": _PatchSizing(box=2_048, max_patches=6_144),
        "high": _PatchSizing(box=2_048, max_patches=2_500),
        "original": _PatchSizing(box=6_000, max_patches=10_000),
        "auto": _PatchSizing(box=2_048, max_patches=2_500),
    }


def _levels_6144_all() -> dict[str, _PatchSizing]:
    """gpt-5.2 / gpt-4.1-mini: every level shares one rule; original unsupported."""
    sizing = _PatchSizing(box=2_048, max_patches=6_144)
    return {"low": sizing, "high": sizing, "auto": sizing}


# Longest key wins, so gpt-4.1-mini never falls through to the gpt-4.1 tile rule.
# The published table names the flagship ``gpt-6-astra``; our provider ids carry
# a minor version (``gpt-6.2-astra``/``gpt-6.3-astra``), so each is listed.
_PATCH_FAMILIES: tuple[tuple[str, _PatchFamily], ...] = (
    ("gpt-6.3-astra", _PatchFamily(1.2, _levels_512_2500_65535(), "auto")),
    ("gpt-6.2-astra", _PatchFamily(1.2, _levels_512_2500_65535(), "auto")),
    ("gpt-6-astra", _PatchFamily(1.2, _levels_512_2500_65535(), "auto")),
    ("gpt-5.6-sol", _PatchFamily(1.2, _levels_512_2048_2500(), "auto")),
    ("gpt-5.6-terra", _PatchFamily(1.2, _levels_512_2048_2500(), "auto")),
    ("gpt-5.6-luna", _PatchFamily(1.2, _levels_512_2048_2500(), "auto")),
    ("gpt-5.5", _PatchFamily(1.2, _levels_512_2500_10000_6000(), "auto")),
    ("gpt-5.4-mini", _PatchFamily(1.2, _levels_6144_low_2500_high(), "high")),
    ("gpt-5.4-nano", _PatchFamily(1.2, _levels_6144_low_2500_high(), "high")),
    ("gpt-5.4", _PatchFamily(1.2, _levels_6144_low_2500_high(), "high")),
    ("gpt-5.2", _PatchFamily(1.2, _levels_6144_all(), "high")),
    ("gpt-4.1-mini", _PatchFamily(1.62, _levels_6144_all(), "high")),
)

# model prefix -> (base tokens, tokens per 512x512 tile)
_TILE_FAMILIES: tuple[tuple[str, tuple[int, int]], ...] = (
    ("gpt-5.1", (70, 140)),
    ("gpt-4o-mini", (2_833, 5_667)),
    ("gpt-4o", (85, 170)),
    ("gpt-4.1", (85, 170)),
)


def _match_family(model_name: str | None, families) -> tuple:
    normalized = (model_name or "").strip().lower()
    if not normalized:
        return ()
    for prefix, family in families:
        if normalized == prefix or normalized.startswith(f"{prefix}-"):
            return (prefix, family)
    return ()


def normalize_openai_image_detail(value) -> str:
    """Normalize a ``detail`` value; unknown or missing becomes ``auto``."""
    if isinstance(value, dict):
        value = value.get("detail")
    if not isinstance(value, str):
        return "auto"
    normalized = value.strip().lower()
    return normalized if normalized in {"low", "high", "original", "auto"} else "auto"


def _fit_box(width: int, height: int, box: int) -> tuple[int, int]:
    """Shrink into a square envelope, preserving aspect; never upscale."""
    if box <= 0:
        return width, height
    longest = max(width, height)
    if longest <= box:
        return width, height
    scale = box / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def _fit_patch_budget(width: int, height: int, max_patches: int | None) -> tuple[int, int]:
    """Shrink to the largest aspect-preserving size inside the patch budget.

    This is the documented closed form (steps B-C), not a search: the adjustment
    term pulls the shrink factor back until *both* axes land on whole patch
    boundaries, and the final size floors. A binary search over the long edge
    looks equivalent but is not — it drifts from the documented result on about
    a third of sizes because it never applies that two-axis adjustment.
    """
    if not max_patches or max_patches <= 0:
        return width, height
    if count_image_patches(width, height) <= max_patches:
        return width, height

    shrink_factor = math.sqrt((_PATCH_EDGE**2 * max_patches) / (width * height))
    scaled_width = width * shrink_factor / _PATCH_EDGE
    scaled_height = height * shrink_factor / _PATCH_EDGE
    adjusted_shrink_factor = shrink_factor * min(
        math.floor(scaled_width) / scaled_width,
        math.floor(scaled_height) / scaled_height,
    )
    return (
        max(1, math.floor(width * adjusted_shrink_factor)),
        max(1, math.floor(height * adjusted_shrink_factor)),
    )


def _resize_for_patch_sizing(
    width: int,
    height: int,
    sizing: _PatchSizing,
    *,
    admission_clamp: bool,
) -> tuple[int, int]:
    fitted_width, fitted_height = _fit_box(width, height, sizing.box)
    fitted_width, fitted_height = _fit_patch_budget(
        fitted_width, fitted_height, sizing.max_patches
    )
    if admission_clamp:
        # The provider refuses an over-budget image rather than shrinking it, and
        # our send-side guard trims to the same ceiling before it goes out. With
        # the clamp the estimate describes the bytes that are actually sent.
        fitted_width, fitted_height = _fit_patch_budget(
            fitted_width, fitted_height, _MAX_PROVIDER_PATCHES
        )
    return fitted_width, fitted_height


def _tile_resize(width: int, height: int) -> tuple[int, int]:
    fitted_width, fitted_height = _fit_box(width, height, 2_048)
    short_side = min(fitted_width, fitted_height)
    if short_side > 768:
        scale = 768 / short_side
        if fitted_width <= fitted_height:
            fitted_width = 768
            fitted_height = max(1, math.floor(fitted_height * scale))
        else:
            fitted_height = 768
            fitted_width = max(1, math.floor(fitted_width * scale))
    return fitted_width, fitted_height


def _tile_count(width: int, height: int) -> int:
    return math.ceil(width / _TILE_EDGE) * math.ceil(height / _TILE_EDGE)


@dataclass(frozen=True)
class OpenAIImageTokenEstimate:
    """One image's cost together with the arithmetic behind it.

    ``admitted`` is False when the provider would refuse the image outright — the
    patch count after resizing is over 30,000 — and then ``tokens`` is None
    because nothing is billed. ``adjusted_width``/``adjusted_height``,
    ``patch_count`` and ``multiplier`` are the figures a cost calculator shows
    under its detail disclosure.
    """

    tokens: int | None
    admitted: bool
    reason: str | None
    detail: str
    adjusted_width: int | None
    adjusted_height: int | None
    patch_count: int | None
    multiplier: float | None


def openai_image_token_estimate(
    *,
    model_name: str | None,
    detail,
    width: int | None,
    height: int | None,
    admission_clamp: bool = False,
) -> OpenAIImageTokenEstimate | None:
    """Documented cost verdict for one image, or ``None`` when the model is unknown.

    Defaults to the calculator's behaviour: resize for the model and detail level,
    then refuse if the patch count still exceeds 30,000. Pass ``admission_clamp``
    to instead describe the trimmed bytes our send-side guard transmits.
    """
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width <= 0 or height <= 0:
        return None

    normalized_detail = normalize_openai_image_detail(detail)

    patch_match = _match_family(model_name, _PATCH_FAMILIES)
    if patch_match:
        _prefix, family = patch_match
        sizing = family.levels.get(normalized_detail) or family.levels[family.default_level]
        fitted_width, fitted_height = _resize_for_patch_sizing(
            width, height, sizing, admission_clamp=admission_clamp
        )
        patches = count_image_patches(fitted_width, fitted_height)
        # The 30,000 limit is checked before the multiplier, and the provider
        # refuses instead of shrinking further, so this is a verdict not a cost.
        over_budget = patches > _MAX_PROVIDER_PATCHES
        return OpenAIImageTokenEstimate(
            tokens=None if over_budget else math.ceil(patches * family.multiplier),
            admitted=not over_budget,
            reason="patch_limit_exceeded" if over_budget else None,
            detail=normalized_detail,
            adjusted_width=fitted_width,
            adjusted_height=fitted_height,
            patch_count=patches,
            multiplier=family.multiplier,
        )

    tile_match = _match_family(model_name, _TILE_FAMILIES)
    if tile_match:
        _prefix, (base, per_tile) = tile_match
        if normalized_detail == "low":
            return OpenAIImageTokenEstimate(
                tokens=base,
                admitted=True,
                reason=None,
                detail=normalized_detail,
                adjusted_width=width,
                adjusted_height=height,
                patch_count=None,
                multiplier=None,
            )
        fitted_width, fitted_height = _tile_resize(width, height)
        return OpenAIImageTokenEstimate(
            tokens=_tile_count(fitted_width, fitted_height) * per_tile + base,
            admitted=True,
            reason=None,
            detail=normalized_detail,
            adjusted_width=fitted_width,
            adjusted_height=fitted_height,
            patch_count=None,
            multiplier=None,
        )

    return None


def openai_image_token_cost(
    *,
    model_name: str | None,
    detail,
    width: int | None,
    height: int | None,
) -> int | None:
    """Estimated input tokens for one image, or ``None`` when the model is unknown.

    ``width``/``height`` are the *original* pixel dimensions. Without them the
    caller cannot apply a size-dependent rule and should keep its generic
    estimate rather than assume a size.

    This applies the send-side admission clamp, so the value describes the bytes
    our guard actually transmits. For the calculator's own verdict — including an
    outright refusal — use :func:`openai_image_token_estimate`.
    """
    estimate = openai_image_token_estimate(
        model_name=model_name,
        detail=detail,
        width=width,
        height=height,
        admission_clamp=True,
    )
    if estimate is None:
        return None
    return estimate.tokens


def is_openai_vision_model(model_name: str | None) -> bool:
    return bool(_match_family(model_name, _PATCH_FAMILIES) or _match_family(model_name, _TILE_FAMILIES))


__all__ = [
    "OpenAIImageTokenEstimate",
    "count_image_patches",
    "is_openai_vision_model",
    "normalize_openai_image_detail",
    "openai_image_token_cost",
    "openai_image_token_estimate",
]
