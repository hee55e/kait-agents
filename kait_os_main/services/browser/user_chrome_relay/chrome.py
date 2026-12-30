"""The connector extension id, and the Google Chrome names kept from before Edge was supported.

Locating the owner's browser and opening the connect page belong to ``browsers.py`` (one
family table for Chrome and Edge). :func:`find_chrome_executable` and
:func:`open_connect_page_in_chrome` are that table's ``chrome`` row under their old names.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path

from .browsers import BROWSER_FAMILY_CHROME, find_browser_executable, open_connect_page, require_browser_executable
from .policy import EXTENSION_ID_PATTERN

_ID_ALPHABET = "abcdefghijklmnop"


def extension_id_from_public_key(public_key_b64: str) -> str:
    """Chromium extension id for a manifest ``key`` (base64 DER SubjectPublicKeyInfo).

    Chromium (Chrome and Edge alike) hashes the DER bytes with SHA-256, keeps the first 16
    bytes and maps each hex digit 0-f onto the letters a-p.
    """
    try:
        der = base64.b64decode("".join(public_key_b64.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("manifest key is not valid base64") from exc
    if not der:
        raise ValueError("manifest key is empty")
    digest = hashlib.sha256(der).hexdigest()[:32]
    return "".join(_ID_ALPHABET[int(ch, 16)] for ch in digest)


def extension_id_from_manifest(manifest_path: str | os.PathLike[str]) -> str:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    key = manifest.get("key")
    if not isinstance(key, str) or not key:
        raise ValueError("manifest has no 'key'; the unpacked extension id would depend on its folder path")
    extension_id = extension_id_from_public_key(key)
    assert EXTENSION_ID_PATTERN.fullmatch(extension_id)
    return extension_id


def find_chrome_executable() -> Path:
    """Locate the owner's Google Chrome (stable) executable or raise ``BrowserNotFoundError``.

    The ``chrome`` row of ``browsers.BROWSER_FAMILIES``, the same lookup the runtime
    availability read-model reports to Studio.
    """
    return require_browser_executable(BROWSER_FAMILY_CHROME, find=find_browser_executable)


def open_connect_page_in_chrome(
    connect_url: str,
    *,
    executable: str | os.PathLike[str] | None = None,
    profile_directory: str | None = None,
) -> None:
    """:func:`browsers.open_connect_page` for Google Chrome."""
    open_connect_page(
        connect_url,
        family=BROWSER_FAMILY_CHROME,
        executable=executable if executable is not None else find_chrome_executable(),
        profile_directory=profile_directory,
    )
