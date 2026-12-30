"""Google/Gemini media token policy helpers."""

from __future__ import annotations

from typing import Any

_GLOBAL_LEVELS = {
    "unspecified": "MEDIA_RESOLUTION_UNSPECIFIED",
    "media_resolution_unspecified": "MEDIA_RESOLUTION_UNSPECIFIED",
    "low": "MEDIA_RESOLUTION_LOW",
    "media_resolution_low": "MEDIA_RESOLUTION_LOW",
    "medium": "MEDIA_RESOLUTION_MEDIUM",
    "media_resolution_medium": "MEDIA_RESOLUTION_MEDIUM",
    "high": "MEDIA_RESOLUTION_HIGH",
    "media_resolution_high": "MEDIA_RESOLUTION_HIGH",
}

_PART_LEVELS = {
    **_GLOBAL_LEVELS,
    "ultra_high": "MEDIA_RESOLUTION_ULTRA_HIGH",
    "media_resolution_ultra_high": "MEDIA_RESOLUTION_ULTRA_HIGH",
}


def is_gemini_3_family_model(model_name: str | None) -> bool:
    return "gemini-3" in (model_name or "").lower()


def is_gemini_25_family_model(model_name: str | None) -> bool:
    return "gemini-2.5" in (model_name or "").lower()


def supports_google_part_media_resolution(model_name: str | None, api_version: str | None) -> bool:
    return is_gemini_3_family_model(model_name) and (api_version or "").lower() == "v1alpha"


def normalize_google_media_resolution_level(value: Any, *, allow_ultra_high: bool = False) -> str | None:
    raw_value = value
    if isinstance(raw_value, dict):
        raw_value = (
            raw_value.get("level")
            or raw_value.get("media_resolution")
            or raw_value.get("mediaResolution")
        )

    raw_value = getattr(raw_value, "value", raw_value)
    if not isinstance(raw_value, str):
        return None

    normalized_key = raw_value.strip().lower().replace("-", "_").replace(" ", "_")
    if not normalized_key:
        return None

    mapping = _PART_LEVELS if allow_ultra_high else _GLOBAL_LEVELS
    return mapping.get(normalized_key)


def build_google_part_media_resolution(value: Any) -> dict[str, str] | None:
    level = normalize_google_media_resolution_level(value, allow_ultra_high=True)
    if not level:
        return None
    return {"level": level}


def google_media_token_cost(
    *,
    model_name: str | None,
    media_kind: str,
    resolution: str | None,
) -> int | None:
    """Return Gemini media token cost for a normalized media kind/resolution."""
    normalized_kind = (media_kind or "").strip().lower()
    if is_gemini_3_family_model(model_name):
        return _gemini3_media_token_cost(normalized_kind, resolution)
    if is_gemini_25_family_model(model_name):
        return _gemini25_media_token_cost(normalized_kind, resolution)
    return None


def _gemini3_media_token_cost(media_kind: str, resolution: str | None) -> int | None:
    if media_kind == "image":
        return {
            None: 1120,
            "MEDIA_RESOLUTION_UNSPECIFIED": 1120,
            "MEDIA_RESOLUTION_LOW": 280,
            "MEDIA_RESOLUTION_MEDIUM": 560,
            "MEDIA_RESOLUTION_HIGH": 1120,
            "MEDIA_RESOLUTION_ULTRA_HIGH": 2240,
        }.get(resolution, 1120)
    if media_kind == "video":
        return {
            None: 70,
            "MEDIA_RESOLUTION_UNSPECIFIED": 70,
            "MEDIA_RESOLUTION_LOW": 70,
            "MEDIA_RESOLUTION_MEDIUM": 70,
            "MEDIA_RESOLUTION_HIGH": 280,
            "MEDIA_RESOLUTION_ULTRA_HIGH": 280,
        }.get(resolution, 70)
    if media_kind == "pdf":
        return {
            None: 560,
            "MEDIA_RESOLUTION_UNSPECIFIED": 560,
            "MEDIA_RESOLUTION_LOW": 280,
            "MEDIA_RESOLUTION_MEDIUM": 560,
            "MEDIA_RESOLUTION_HIGH": 1120,
            "MEDIA_RESOLUTION_ULTRA_HIGH": 1120,
        }.get(resolution, 560)
    return None


def _gemini25_media_token_cost(media_kind: str, resolution: str | None) -> int | None:
    if media_kind == "image":
        return {
            None: 2304,
            "MEDIA_RESOLUTION_UNSPECIFIED": 2304,
            "MEDIA_RESOLUTION_LOW": 64,
            "MEDIA_RESOLUTION_MEDIUM": 256,
            "MEDIA_RESOLUTION_HIGH": 2304,
            "MEDIA_RESOLUTION_ULTRA_HIGH": 2304,
        }.get(resolution, 2304)
    if media_kind in {"video", "pdf"}:
        return {
            None: 256,
            "MEDIA_RESOLUTION_UNSPECIFIED": 256,
            "MEDIA_RESOLUTION_LOW": 64,
            "MEDIA_RESOLUTION_MEDIUM": 256,
            "MEDIA_RESOLUTION_HIGH": 256,
            "MEDIA_RESOLUTION_ULTRA_HIGH": 256,
        }.get(resolution, 256)
    return None
