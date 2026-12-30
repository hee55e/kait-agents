"""Filesystem path canonicalization helpers (SSOT)."""

from __future__ import annotations

import os
import re
import unicodedata
from urllib.parse import unquote, urlparse

_WINDOWS_DRIVE_PATH_RE = re.compile(r"^(?P<drive>[A-Za-z]):(?P<sep>[\\/])?(?P<rest>.*)$")
_WSL_MOUNT_PATH_RE = re.compile(r"^/mnt/(?P<drive>[A-Za-z])(?:/(?P<rest>.*))?$")
# Detect likely malformed drive paths: single letter + \ or / but no colon
# e.g., "D\path" which was almost certainly meant to be "D:\path"
_MALFORMED_DRIVE_RE = re.compile(r"^[A-Za-z][\\/]")


def _sanitize_raw_path(raw_path: str) -> str:
    text = str(raw_path or "")
    text = text.replace("\x00", "").strip().strip("'\"")
    if not text:
        return ""
    return unicodedata.normalize("NFC", text)


def _normalize_file_uri(raw_path: str, target_os: str) -> str:
    text = raw_path
    if not text.lower().startswith("file://"):
        return text

    parsed = urlparse(text)
    file_path = unquote(parsed.path or "")
    if target_os == "nt" and re.match(r"^/[A-Za-z]:/", file_path):
        return file_path[1:]
    return file_path or text


def _to_posix_path(raw_path: str) -> str:
    win_match = _WINDOWS_DRIVE_PATH_RE.match(raw_path)
    if win_match:
        drive = win_match.group("drive").lower()
        rest = (win_match.group("rest") or "").replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"

    if raw_path.startswith("\\\\"):
        return raw_path.replace("\\", "/")

    if "\\" in raw_path:
        return raw_path.replace("\\", "/")
    return raw_path


def _to_windows_path(raw_path: str) -> str:
    wsl_match = _WSL_MOUNT_PATH_RE.match(raw_path.replace("\\", "/"))
    if wsl_match:
        drive = wsl_match.group("drive").upper()
        rest = (wsl_match.group("rest") or "").replace("/", "\\")
        return f"{drive}:\\{rest}" if rest else f"{drive}:\\"

    win_match = _WINDOWS_DRIVE_PATH_RE.match(raw_path)
    if win_match:
        drive = win_match.group("drive").upper()
        rest = (win_match.group("rest") or "").replace("/", "\\")
        return f"{drive}:\\{rest}" if rest else f"{drive}:\\"

    if "/" in raw_path:
        return raw_path.replace("/", "\\")
    return raw_path


def canonicalize_filesystem_path(raw_path: str, *, target_os: str | None = None) -> str:
    """
    Canonicalize user-provided paths before pathlib resolution.

    - file:// URI 정규화
    - Windows drive path <-> WSL mount path 변환
    - 플랫폼 불일치 시 경로 구분자 정리

    Raises:
        ValueError: If the path looks like a malformed Windows drive path
                    (e.g., ``D\\path`` instead of ``D:\\path``).
    """
    normalized = _sanitize_raw_path(raw_path)
    if not normalized:
        return normalized

    os_name = (target_os or os.name).lower()
    normalized = _normalize_file_uri(normalized, os_name)

    if os_name == "nt":
        # Reject malformed drive paths: "D\path" (missing colon)
        # These would be silently treated as relative paths, placing files
        # in unexpected locations under the first allowed directory.
        if _MALFORMED_DRIVE_RE.match(normalized) and not _WINDOWS_DRIVE_PATH_RE.match(normalized):
            letter = normalized[0]
            corrected = f"{letter}:{normalized[1:]}"
            raise ValueError(
                f"Malformed path '{raw_path}': looks like a Windows drive path "
                f"with missing colon. Did you mean '{corrected}'?"
            )
        return _to_windows_path(normalized)
    return _to_posix_path(normalized)


def is_root_like_path(path_text: str, *, target_os: str | None = None) -> bool:
    """Return True when the path points to filesystem/drive root."""
    text = canonicalize_filesystem_path(path_text, target_os=target_os).strip()
    if not text:
        return False

    os_name = (target_os or os.name).lower()
    if os_name == "nt":
        return bool(re.match(r"^[A-Za-z]:\\?$", text))

    if text == "/":
        return True
    return bool(re.match(r"^/mnt/[A-Za-z]/?$", text))


__all__ = [
    "canonicalize_filesystem_path",
    "is_root_like_path",
]

