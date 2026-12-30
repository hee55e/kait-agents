"""
Filesystem Base - 공통 유틸리티

모든 filesystem 핸들러가 공유하는:
- MIME 타입 추측
"""

import mimetypes
from pathlib import Path

from kait_os_main.core.filesystem import canonicalize_filesystem_path

from .sanitization import sanitize_path


def _guess_mime_type(path: Path) -> str:
    """파일 확장자 기반 MIME 타입 추측"""
    mime_type, _ = mimetypes.guess_type(str(path))
    return mime_type or "application/octet-stream"


async def resolve_path(path_str: str, fs, *, default_to_allowed: bool = True) -> Path:
    """Resolve path with filesystem policy awareness.

    - Sanitizes input path.
    - Maps "." or relative paths into the first allowed directory when possible.
    - Avoids resolving relative paths against CWD (which may be disallowed).
    """
    if not path_str:
        raise ValueError("Path is required")

    sanitized = sanitize_path(path_str)
    canonical = canonicalize_filesystem_path(sanitized)
    path = Path(canonical).expanduser()

    if default_to_allowed and canonical in (".", "./", ""):
        allowed = await fs.allowed_directories()
        if allowed:
            return Path(allowed[0]).resolve()
        return Path(".").resolve()

    if not path.is_absolute():
        allowed = await fs.allowed_directories()
        if allowed:
            return (Path(allowed[0]) / path).resolve()
        return path.resolve()

    return path.resolve()
