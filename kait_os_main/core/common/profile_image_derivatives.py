"""Display-size derivatives for the public profile image namespace.

Profile/identity uploads are stored at full camera resolution (often 1254x1254
or larger). Browsers asked to paint such a source into a 24-78px avatar or card
perform a single-pass downscale and produce visible stair-stepping. Serving a
pre-reduced source at roughly the display size is the only lever that measurably
removes that aliasing (CSS ``image-rendering`` has no effect).

This module owns generation and caching for that derivative tier. Serving is
handled by the existing ``/api/v1/assets/images`` static mount for the on-disk
copy, and by ``routers/data/profile_image_derivative.py`` for on-demand
generation.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from kait_os_main.core.common.public_profile_images import (
    CANONICAL_ASSETS_PREFIX,
    parse_profile_upload_url,
    read_public_profile_image,
)
from kait_os_main.core.config import Config as CoreConfig

DERIVATIVE_ROOT_NAME = "derivatives"
PROFILE_DERIVATIVE_FAMILY_DIR = "profile"
# Lossless: at display size a lossy encode adds roughly as much error as the
# aliasing this derivative exists to remove, and flat backgrounds band visibly.
# Lossless WebP at 160px is still ~70x smaller than the 1254px original.
DEFAULT_PROFILE_DERIVATIVE_FORMAT = "webp"
# Bilinear, not Lanczos. At a 10x single-step reduction PIL widens the filter
# support with the ratio, so bilinear behaves as an area average, while Lanczos
# leaves ringing halos on the high-contrast edges of illustration art.
PROFILE_DERIVATIVE_RESAMPLING = "bilinear"
MIN_PROFILE_DERIVATIVE_EDGE = 16
MAX_PROFILE_DERIVATIVE_EDGE = 1024
DEFAULT_PROFILE_DERIVATIVE_EDGE = 160
MAX_PROFILE_SOURCE_BYTES = 32 * 1024 * 1024

# SVG is resolution independent and GIF may be animated; neither is downscaled.
RASTER_PROFILE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})

# Cache-hit buckets. The client rounds a display size up to one of these so a
# handful of files serve every avatar and card size in the app.
PROFILE_DERIVATIVE_EDGE_BUCKETS = (24, 32, 48, 64, 96, 128, 160, 192, 256, 384, 512)


class ProfileDerivativeUnsupported(ValueError):
    """The source cannot be downscaled (vector, animated, or unknown grammar)."""


def normalize_profile_derivative_edge(value: object) -> int:
    try:
        edge = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        edge = DEFAULT_PROFILE_DERIVATIVE_EDGE
    return max(MIN_PROFILE_DERIVATIVE_EDGE, min(MAX_PROFILE_DERIVATIVE_EDGE, edge))


def bucket_profile_derivative_edge(value: object) -> int:
    """Round a requested display size up to the nearest cache bucket."""
    edge = normalize_profile_derivative_edge(value)
    for bucket in PROFILE_DERIVATIVE_EDGE_BUCKETS:
        if bucket >= edge:
            return bucket
    return MAX_PROFILE_DERIVATIVE_EDGE


def resolve_profile_derivative_target(family: str, filename: str) -> tuple[str, str]:
    """Validate the public namespace grammar and return (family, filename)."""
    parsed = parse_profile_upload_url(f"{CANONICAL_ASSETS_PREFIX}{family}/{filename}")
    if parsed is None or parsed[:2] != (family, filename):
        raise ProfileDerivativeUnsupported("Not a public profile image")
    extension = Path(filename).suffix.lower()
    if extension not in RASTER_PROFILE_EXTENSIONS:
        raise ProfileDerivativeUnsupported(f"Unsupported source extension: {extension or '(none)'}")
    return family, filename


def build_profile_derivative_relative_path(
    family: str,
    filename: str,
    *,
    max_edge: int,
    output_format: str = DEFAULT_PROFILE_DERIVATIVE_FORMAT,
) -> str:
    stem = Path(filename).stem
    edge = normalize_profile_derivative_edge(max_edge)
    return (
        f"{DERIVATIVE_ROOT_NAME}/{PROFILE_DERIVATIVE_FAMILY_DIR}/"
        f"{family}/{stem}/{edge}.{output_format}"
    )


def build_profile_derivative_url(
    family: str,
    filename: str,
    *,
    max_edge: int,
    output_format: str = DEFAULT_PROFILE_DERIVATIVE_FORMAT,
) -> str:
    """Static-mount URL of the on-disk derivative (no generation)."""
    relative = build_profile_derivative_relative_path(
        family, filename, max_edge=max_edge, output_format=output_format
    )
    return f"{CANONICAL_ASSETS_PREFIX}{relative}"


def build_profile_derivative_api_url(family: str, filename: str, *, max_edge: int) -> str:
    """On-demand generation URL; generates once, then serves from disk."""
    edge = bucket_profile_derivative_edge(max_edge)
    return f"/api/v1/assets/image-derivative/{family}/{filename}?max_edge={edge}"


def profile_derivative_path(relative_path: str) -> Path:
    return CoreConfig.ASSETS_DIR / relative_path


def _write_atomic(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        dir=str(target.parent), prefix=".tmp-", suffix=target.suffix, delete=False
    )
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, target)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def ensure_profile_image_derivative(
    family: str,
    filename: str,
    *,
    max_edge: int,
    output_format: str = DEFAULT_PROFILE_DERIVATIVE_FORMAT,
) -> tuple[bytes, str]:
    """Return (bytes, mime_type) for the display-size derivative, generating once.

    Reads the original through the same bounded, symlink-checked reader used for
    public delivery, so this cannot become a second read path with weaker rules.
    """
    family, filename = resolve_profile_derivative_target(family, filename)
    edge = normalize_profile_derivative_edge(max_edge)
    relative = build_profile_derivative_relative_path(
        family, filename, max_edge=edge, output_format=output_format
    )
    target = profile_derivative_path(relative)

    if target.is_file():
        try:
            payload = target.read_bytes()
            if payload:
                from kait_os_main.modules.common.derivative_storage import (
                    derivative_image_mime_type,
                )

                return payload, derivative_image_mime_type(
                    output_format, default=DEFAULT_PROFILE_DERIVATIVE_FORMAT
                )
        except OSError:
            pass

    source = read_public_profile_image(family, filename, MAX_PROFILE_SOURCE_BYTES)

    from kait_os_main.modules.common.derivative_storage import (
        derivative_image_mime_type,
    )
    from kait_os_main.modules.image_manager.services.storage_image_ops import (
        build_thumbnail_bytes,
    )

    payload, mime_type = build_thumbnail_bytes(
        source,
        max_edge=edge,
        output_format=output_format,
        lossless=True,
        resampling=PROFILE_DERIVATIVE_RESAMPLING,
    )
    try:
        _write_atomic(target, payload)
    except OSError:
        # A read-only or racing write must not fail the response.
        pass
    return payload, mime_type or derivative_image_mime_type(
        output_format, default=DEFAULT_PROFILE_DERIVATIVE_FORMAT
    )


__all__ = [
    "DEFAULT_PROFILE_DERIVATIVE_EDGE",
    "DEFAULT_PROFILE_DERIVATIVE_FORMAT",
    "MAX_PROFILE_DERIVATIVE_EDGE",
    "MAX_PROFILE_SOURCE_BYTES",
    "MIN_PROFILE_DERIVATIVE_EDGE",
    "PROFILE_DERIVATIVE_EDGE_BUCKETS",
    "ProfileDerivativeUnsupported",
    "RASTER_PROFILE_EXTENSIONS",
    "bucket_profile_derivative_edge",
    "build_profile_derivative_api_url",
    "build_profile_derivative_relative_path",
    "build_profile_derivative_url",
    "ensure_profile_image_derivative",
    "normalize_profile_derivative_edge",
    "profile_derivative_path",
    "resolve_profile_derivative_target",
]
