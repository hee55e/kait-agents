"""Profile image URL validation and sanitization helpers.

Single source of truth for limits applied to user/AI profile images.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from kait_os_main.core.common.public_profile_images import (
    CANONICAL_ASSETS_PREFIX,
    LEGACY_ASSETS_PREFIX,
    RAW_CANONICAL_ASSETS_PREFIX,
    RAW_LEGACY_ASSETS_PREFIX,
)

# External image URL limits
MAX_PROFILE_IMAGE_EXTERNAL_URL_CHARS = 4096

# Embedded data:image/*;base64 payload limits
MAX_PROFILE_IMAGE_DATA_URL_CHARS = 2_000_000


# AI profile galleries are intentionally small and ordered.
MAX_PROFILE_IMAGE_URLS = 5

_RELATIVE_ASSET_PATH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_-]*\.[A-Za-z0-9]+$")

_DATA_IMAGE_PATTERN = re.compile(r"^data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)

_BASE64_VALID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n\t "
_TRANS_TABLE = str.maketrans("", "", _BASE64_VALID_CHARS)


def _normalize(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    return raw


def is_data_image_url(value: str) -> bool:
    if not value.startswith("data:image/"):
        return False
    idx = value.find(";base64,")
    if idx == -1:
        return False
    media_sub = value[11:idx]
    if not media_sub:
        return False
    for c in media_sub.lower():
        if not (c.isalnum() or c in ".+-"):
            return False
    payload = value[idx + 8:]
    if not payload.strip():
        return False
    return len(payload.translate(_TRANS_TABLE)) == 0


def _canonicalize_asset_path(value: str) -> str:
    if value.startswith(RAW_CANONICAL_ASSETS_PREFIX):
        return f"/{value}"
    if value.startswith(RAW_LEGACY_ASSETS_PREFIX):
        return f"{CANONICAL_ASSETS_PREFIX}{value[len(RAW_LEGACY_ASSETS_PREFIX):]}"
    if value.startswith(LEGACY_ASSETS_PREFIX):
        return f"{CANONICAL_ASSETS_PREFIX}{value[len(LEGACY_ASSETS_PREFIX):]}"
    if _RELATIVE_ASSET_PATH_PATTERN.fullmatch(value):
        return f"{CANONICAL_ASSETS_PREFIX}{value}"
    return value


def validate_profile_image_url_input(value: str | None) -> str | None:
    normalized = _normalize(value)
    if normalized is None:
        return None

    if normalized.startswith("data:"):
        if len(normalized) > MAX_PROFILE_IMAGE_DATA_URL_CHARS:
            raise ValueError(
                f"profile_image_url data URI is too large (max {MAX_PROFILE_IMAGE_DATA_URL_CHARS} characters)."
            )
        if not is_data_image_url(normalized):
            raise ValueError("profile_image_url must be a valid image data URL when using data URI.")
        return normalized

    normalized = _canonicalize_asset_path(normalized)

    if len(normalized) > MAX_PROFILE_IMAGE_EXTERNAL_URL_CHARS:
        raise ValueError(
            f"profile_image_url URL is too long (max {MAX_PROFILE_IMAGE_EXTERNAL_URL_CHARS} characters)."
        )
    return normalized


def sanitize_profile_image_url_output(value: str | None) -> str | None:
    normalized = _normalize(value)
    if normalized is None:
        return None

    if normalized.startswith("data:"):
        if len(normalized) > MAX_PROFILE_IMAGE_DATA_URL_CHARS:
            return None
        if not is_data_image_url(normalized):
            return None
        return normalized

    normalized = _canonicalize_asset_path(normalized)
    if not (
        normalized.startswith("/")
        or normalized.startswith("http://")
        or normalized.startswith("https://")
    ):
        return None

    if len(normalized) > MAX_PROFILE_IMAGE_EXTERNAL_URL_CHARS:
        return None
    return normalized



def validate_profile_image_urls_input(value: Iterable[Any] | None) -> list[str]:
    """Canonicalize an ordered profile-image gallery.

    Empty values are omitted and duplicates collapse after single-value
    canonicalization while preserving the first occurrence. The configured
    maximum applies to canonical unique entries.
    """
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        raise ValueError("profile_image_urls must be a list of image URLs.")

    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        canonical = validate_profile_image_url_input(item)
        if canonical is None or canonical in seen:
            continue
        seen.add(canonical)
        normalized.append(canonical)
        if len(normalized) > MAX_PROFILE_IMAGE_URLS:
            raise ValueError(f"profile_image_urls supports at most {MAX_PROFILE_IMAGE_URLS} images.")
    return normalized


def sanitize_profile_image_urls_output(value: Iterable[Any] | None) -> list[str]:
    """Return a safe, ordered, unique gallery for API serialization."""
    if value is None or isinstance(value, (str, bytes)):
        return []

    sanitized: list[str] = []
    seen: set[str] = set()
    for item in value:
        canonical = sanitize_profile_image_url_output(item)
        if canonical is None or canonical in seen:
            continue
        seen.add(canonical)
        sanitized.append(canonical)
        if len(sanitized) >= MAX_PROFILE_IMAGE_URLS:
            break
    return sanitized


def reconcile_profile_image_output(
    profile_image_url: str | None,
    profile_image_urls: Iterable[Any] | None,
) -> tuple[str | None, list[str]]:
    """Project legacy or inconsistent stored rows into the gallery contract.

    ``profile_image_url`` remains the explicit primary authority. It is added to
    the browse list without reordering valid existing entries. A gallery-only
    legacy row falls back to its first entry as primary.
    """
    primary = sanitize_profile_image_url_output(profile_image_url)
    gallery = sanitize_profile_image_urls_output(profile_image_urls)

    if primary is None:
        return (gallery[0] if gallery else None), gallery
    if primary not in gallery:
        if len(gallery) >= MAX_PROFILE_IMAGE_URLS:
            gallery = [*gallery[: MAX_PROFILE_IMAGE_URLS - 1], primary]
        else:
            gallery.append(primary)
    return primary, gallery


def resolve_profile_image_state(
    *,
    existing_profile_image_url: str | None = None,
    existing_profile_image_urls: Iterable[Any] | None = None,
    profile_image_url_supplied: bool,
    profile_image_url: str | None = None,
    profile_image_urls_supplied: bool,
    profile_image_urls: Iterable[Any] | None = None,
) -> tuple[str | None, list[str]]:
    """Resolve one atomic primary/gallery write without conflating browse order.

    Gallery order is presentation order. Setting a primary never reorders it.
    Scalar-only legacy replacement updates the former primary's slot when
    possible, preserving all secondary positions.
    """
    current_primary, current_gallery = reconcile_profile_image_output(
        existing_profile_image_url,
        existing_profile_image_urls,
    )
    incoming_primary = (
        validate_profile_image_url_input(profile_image_url)
        if profile_image_url_supplied
        else current_primary
    )
    incoming_gallery = (
        validate_profile_image_urls_input(profile_image_urls)
        if profile_image_urls_supplied
        else list(current_gallery)
    )

    if profile_image_url_supplied and profile_image_urls_supplied:
        if incoming_primary is None:
            if incoming_gallery:
                raise ValueError("profile_image_url cannot be empty when profile_image_urls is non-empty.")
            return None, []
        if incoming_primary not in incoming_gallery:
            raise ValueError("profile_image_url must be one of profile_image_urls.")
        return incoming_primary, incoming_gallery

    if profile_image_urls_supplied:
        if not incoming_gallery:
            return None, []
        if current_primary is not None and current_primary not in incoming_gallery:
            raise ValueError(
                "profile_image_url must be supplied when removing the current primary from profile_image_urls."
            )
        primary = current_primary if current_primary is not None else incoming_gallery[0]
        return primary, incoming_gallery

    if profile_image_url_supplied:
        if incoming_primary is None:
            return None, []
        if incoming_primary in current_gallery:
            return incoming_primary, current_gallery
        if current_primary in current_gallery:
            updated_gallery = list(current_gallery)
            updated_gallery[updated_gallery.index(current_primary)] = incoming_primary
            return incoming_primary, updated_gallery
        if len(current_gallery) >= MAX_PROFILE_IMAGE_URLS:
            raise ValueError(f"profile_image_urls supports at most {MAX_PROFILE_IMAGE_URLS} images.")
        return incoming_primary, [*current_gallery, incoming_primary]

    return current_primary, current_gallery
