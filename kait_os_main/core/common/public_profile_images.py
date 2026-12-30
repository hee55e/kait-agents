"""Hostless public profile image namespace and bounded storage reads."""

from __future__ import annotations

import os
import stat
from uuid import UUID

from kait_os_main.core.config import Config as CoreConfig

LEGACY_ASSETS_PREFIX = "/assets/images/"
CANONICAL_ASSETS_PREFIX = "/api/v1/assets/images/"
RAW_LEGACY_ASSETS_PREFIX = "assets/images/"
RAW_CANONICAL_ASSETS_PREFIX = "api/v1/assets/images/"
PROFILE_UPLOAD_FAMILY = "profiles"
IDENTITY_UPLOAD_FAMILY = "identity"
PROFILE_UPLOAD_FAMILIES = frozenset({PROFILE_UPLOAD_FAMILY, IDENTITY_UPLOAD_FAMILY})
PUBLIC_IMAGE_UPLOAD_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


class PublicProfileImageTooLarge(ValueError):
    """An image exceeds the caller's byte budget."""


def profile_upload_url_suffix(value: str) -> str | None:
    """Recognize only hostless paths in the two public profile-upload families."""
    path = value.partition("?")[0].partition("#")[0]
    for prefix in (CANONICAL_ASSETS_PREFIX, LEGACY_ASSETS_PREFIX):
        if path.startswith(prefix):
            suffix = path[len(prefix):]
            if suffix.partition("/")[0] in PROFILE_UPLOAD_FAMILIES:
                return suffix
    return None


def parse_profile_upload_url(value: str) -> tuple[str, str, str] | None:
    suffix = profile_upload_url_suffix(value)
    family, _, filename = (suffix or "").partition("/")
    stem, dot, extension = filename.partition(".")
    mime_type = PUBLIC_IMAGE_UPLOAD_MIME_TYPES.get(dot + extension)
    if mime_type is not None:
        try:
            if str(UUID(stem)) == stem:
                return family, filename, mime_type
        except ValueError:
            pass
    return None


def read_public_profile_image(family: str, filename: str, max_bytes: int) -> bytes:
    # Do not let any caller bypass the exact public namespace grammar.
    parsed = parse_profile_upload_url(f"{CANONICAL_ASSETS_PREFIX}{family}/{filename}")
    if parsed is None or parsed[:2] != (family, filename):
        raise FileNotFoundError("Public profile image not found")
    if max_bytes <= 0:
        raise PublicProfileImageTooLarge(max_bytes)
    path = CoreConfig.ASSETS_DIR.resolve() / family / filename
    try:
        if path.resolve(strict=True) != path:
            raise FileNotFoundError
        entry = path.lstat()
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise FileNotFoundError
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or not opened.st_ino
                or not os.path.samestat(entry, opened)
                or path.resolve(strict=True) != path
                or not os.path.samestat(path.lstat(), opened)
            ):
                raise FileNotFoundError
            payload = handle.read(max_bytes + 1)
    except (FileNotFoundError, NotADirectoryError, RuntimeError):
        raise FileNotFoundError("Public profile image not found") from None
    if len(payload) > max_bytes:
        raise PublicProfileImageTooLarge(max_bytes)
    return payload
