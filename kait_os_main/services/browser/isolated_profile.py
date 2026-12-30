"""Named browser profiles that KAIT owns, one independent browser store per name.

Why this module exists
----------------------
Until now a "profile" in this codebase did not isolate anything. `profile` on a Browser-Use
session resolves to the owner's *real* Chrome installation and only switches which profile
directory inside it is used (``get_chrome_profile_path(None)`` + ``profile_directory``). That
is reuse of the owner's browser, not separation from it: cookies, extensions, saved logins and
the browser's own state all live in the owner's Chrome, and two "profiles" are two directories
inside the same installation.

Aside's sub-profiles are the other thing: a name that owns its own browser store, so being
signed into one account there does not touch any other. This module is that storage owner. A
name maps to one directory under KAIT's own files root, and a browser launched with it starts
from that directory instead of the owner's Chrome.

Design rules
------------
* **The mapping is stable.** The same name always returns the same directory, across sessions
  and restarts, or a "profile" would lose its cookies every time it was used.
* **Different names never collide.** The directory carries a short digest of the exact name,
  so two names that sanitize to the same text still get separate stores.
* **Nothing here touches the owner's Chrome.** The root is KAIT's own files root. No function
  in this module reads or writes a Chrome user-data directory.
* **Creating a directory is explicit.** :func:`isolated_profile_user_data_dir` only computes a
  path; :func:`ensure_isolated_profile_user_data_dir` creates it. A read-only caller (a
  listing, an availability row) must not create directories as a side effect.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

# Browser-Use config key naming a profile KAIT owns. Deliberately distinct from `profile`,
# which selects a profile directory inside the owner's installed Chrome.
ISOLATED_PROFILE_CONFIG_FIELD = "isolated_profile"

# A profile name is a label the owner or an AI chooses, not a path. Keep the characters that
# survive a round trip through a directory name and refuse the rest, instead of silently
# rewriting a name into something the caller cannot recognise later.
_PROFILE_NAME_MAX_LENGTH = 64
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_DIGEST_LENGTH = 8


def _normalize_profile_name(name: object) -> str | None:
    if not isinstance(name, str):
        return None
    normalized = name.strip()
    return normalized or None


def isolated_profile_slug(name: object) -> str | None:
    """The directory-safe part of a profile name, or None when the name is unusable.

    The slug is for humans reading the filesystem; identity is the digest appended by
    :func:`isolated_profile_user_data_dir`. A name made only of characters that cannot appear
    in a directory still gets a slug so the directory is recognisable.
    """

    normalized = _normalize_profile_name(name)
    if normalized is None:
        return None
    if len(normalized) > _PROFILE_NAME_MAX_LENGTH:
        return None
    slug = _UNSAFE_NAME_CHARS.sub("-", normalized).strip("-._")
    if not slug:
        slug = "profile"
    return slug[:48]


def isolated_profiles_root() -> Path:
    """KAIT's own root for named browser profiles. Never created here.

    Follows the existing browser-artifacts convention (``browser_downloads_root`` is
    ``FILES_DIR/browser/downloads``), so browser-owned data stays under one folder.
    """

    from kait_os_main.core.config import Config

    return Path(Config.FILES_DIR).resolve() / "browser" / "profiles"


def isolated_profile_user_data_dir(name: object) -> Path | None:
    """The directory a named profile owns, or None when the name is unusable.

    Pure: computes the path and never creates, reads, or writes anything.
    """

    slug = isolated_profile_slug(name)
    normalized = _normalize_profile_name(name)
    if slug is None or normalized is None:
        return None
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]
    return isolated_profiles_root() / f"{slug}-{digest}"


def ensure_isolated_profile_user_data_dir(name: object) -> Path | None:
    """The same directory, created if missing. Call this only where a store is really needed."""

    directory = isolated_profile_user_data_dir(name)
    if directory is None:
        return None
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def is_isolated_profile_dir(path: object) -> bool:
    """Whether a path is one of these profile stores (used to keep cleanup inside the root)."""

    if not isinstance(path, (str, Path)):
        return False
    try:
        candidate = Path(path).resolve()
        root = isolated_profiles_root()
    except OSError:
        return False
    return candidate == root or root in candidate.parents


__all__ = [
    "ISOLATED_PROFILE_CONFIG_FIELD",
    "ensure_isolated_profile_user_data_dir",
    "is_isolated_profile_dir",
    "isolated_profile_slug",
    "isolated_profile_user_data_dir",
    "isolated_profiles_root",
]
