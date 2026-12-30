"""Policy and path-resolution helpers for file-browser routes."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)

_DIFF_PREFIXES = ("a/", "b/", "a\\", "b\\")
_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_WSL_MOUNT_RE = re.compile(r"^/mnt/([A-Za-z])/(.*)$")


def _collect_existing_directories(paths: list[str]) -> set[Path]:
    resolved_paths: set[Path] = set()
    for raw in paths:
        candidate = Path(str(raw or "").strip())
        if not candidate.exists() or not candidate.is_dir():
            continue
        try:
            resolved_paths.add(candidate.resolve())
        except Exception:
            continue
    return resolved_paths


def _get_allowed_base_paths() -> set[Path]:
    """허용된 기본 경로 목록 반환 (legacy fallback)."""
    allowed: set[Path] = set()

    home_dir = Path.home()
    if home_dir.exists():
        try:
            allowed.add(home_dir.resolve())
        except Exception:
            pass

    extra_paths = os.getenv("FILE_BROWSER_ALLOWED_PATHS", "")
    if extra_paths:
        extra_candidates = [part.strip() for part in extra_paths.split(os.pathsep) if part.strip()]
        allowed.update(_collect_existing_directories(extra_candidates))

    if os.name == "nt" and is_truthy_env_var("FILE_BROWSER_ALLOW_DRIVE_ROOTS", default="false"):
        import string
        from ctypes import windll

        bitmask = windll.kernel32.GetLogicalDrives()
        for letter in string.ascii_uppercase:
            if bitmask & 1:
                drive_path = Path(f"{letter}:\\")
                if drive_path.exists():
                    try:
                        allowed.add(drive_path.resolve())
                    except Exception:
                        pass
            bitmask >>= 1

    return allowed


def _normalize_config_allowed_paths(paths: list[str] | None) -> set[Path]:
    """Normalize configured allowed paths without requiring current existence."""
    normalized: set[Path] = set()
    for raw in paths or []:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            normalized.add(Path(text).expanduser().resolve(strict=False))
        except Exception:
            continue
    return normalized


def _is_path_allowed(target_path: Path, allowed_bases: set[Path], *, unrestricted: bool = False) -> bool:
    if unrestricted:
        return True

    try:
        resolved = target_path.resolve()

        if target_path.is_symlink():
            real_path = target_path.resolve(strict=True)
            resolved = real_path

        for allowed_base in allowed_bases:
            try:
                resolved.relative_to(allowed_base)
                return True
            except ValueError:
                continue

        if resolved in allowed_bases:
            return True

        return False

    except (OSError, ValueError) as e:
        logger.warning(f"Path validation error: {e}")
        return False


def _is_protected_delete_root(target_path: Path, allowed_bases: set[Path], *, unrestricted: bool) -> bool:
    """Block destructive delete at filesystem roots even in unrestricted mode."""
    try:
        resolved = target_path.resolve()
    except Exception:
        return False

    if resolved.parent == resolved:
        return True

    if not unrestricted and resolved in allowed_bases:
        return True

    return False


def _clean_input_path(raw_path: str) -> str:
    cleaned = str(raw_path or "").strip().strip("'\"")
    if not cleaned:
        return ""
    if cleaned.startswith("file://"):
        parsed = urlparse(cleaned)
        file_part = unquote(parsed.path or "")
        if os.name == "nt" and re.match(r"^/[A-Za-z]:/", file_part):
            return file_part[1:]
        return file_part or cleaned
    return cleaned


def _expand_raw_path_candidates(raw_path: str) -> list[str]:
    cleaned = _clean_input_path(raw_path)
    if not cleaned:
        return []

    candidates: list[str] = []
    seen: set[str] = set()

    def add(item: str) -> None:
        key = item.strip()
        if not key or key in seen:
            return
        seen.add(key)
        candidates.append(key)

    for prefix in _DIFF_PREFIXES:
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
            add(cleaned[len(prefix) :])

    if os.name == "nt":
        wsl_match = _WSL_MOUNT_RE.match(cleaned.replace("\\", "/"))
        if wsl_match:
            drive = wsl_match.group(1).upper()
            rest = wsl_match.group(2).replace("/", "\\")
            add(f"{drive}:\\{rest}")
    else:
        win_match = _WINDOWS_DRIVE_RE.match(cleaned)
        if win_match:
            drive = win_match.group(1).lower()
            rest = win_match.group(2).replace("\\", "/")
            add(f"/mnt/{drive}/{rest}")

    add(cleaned)
    return candidates


def _is_windows_absolute_like(path_text: str) -> bool:
    return bool(_WINDOWS_DRIVE_RE.match(path_text.strip()))


def _build_path_candidates(raw_path: str, allowed_bases: set[Path]) -> list[Path]:
    direct_candidates = _expand_raw_path_candidates(raw_path)
    if not direct_candidates:
        return []

    ordered_bases = sorted(allowed_bases, key=lambda p: len(str(p)))
    candidates: list[Path] = []
    seen: set[str] = set()

    def add_candidate(path_obj: Path) -> None:
        try:
            resolved = path_obj.resolve()
        except Exception:
            resolved = path_obj
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        candidates.append(resolved)

    for raw in direct_candidates:
        raw_text = str(raw).strip()
        p = Path(raw)
        if p.is_absolute():
            add_candidate(p)
            continue

        # POSIX 런타임에서 "D:\\foo"를 상대경로로 오해해 allowed root 아래로 붙이는 것을 차단
        if _is_windows_absolute_like(raw_text):
            if os.name == "nt":
                add_candidate(Path(raw_text))
            continue

        add_candidate((Path.cwd() / p))
        for base in ordered_bases:
            add_candidate(base / p)

    return candidates


def _resolve_allowed_candidate(
    raw_path: str,
    allowed_bases: set[Path],
    *,
    require_existing: bool,
    unrestricted: bool = False,
) -> tuple[Path | None, bool]:
    if unrestricted:
        candidates = _build_path_candidates(raw_path, allowed_bases)
        if not candidates:
            return None, False
        if not require_existing:
            return candidates[0], True
        for candidate in candidates:
            if candidate.exists():
                return candidate, True
        return candidates[0], False

    first_allowed: Path | None = None
    for candidate in _build_path_candidates(raw_path, allowed_bases):
        if not _is_path_allowed(candidate, allowed_bases, unrestricted=unrestricted):
            continue
        if first_allowed is None:
            first_allowed = candidate
        if not require_existing:
            return candidate, True
        if candidate.exists():
            return candidate, True
    return first_allowed, False


def _pick_default_start_path(allowed_bases: set[Path], *, unrestricted: bool) -> Path | None:
    """Select a policy-aligned default start path for directory browsing."""
    if unrestricted:
        try:
            return Path.home().resolve(strict=False)
        except Exception:
            return Path.cwd().resolve(strict=False)

    if not allowed_bases:
        return None

    try:
        cwd = Path.cwd().resolve(strict=False)
        if _is_path_allowed(cwd, allowed_bases, unrestricted=False):
            return cwd
    except Exception:
        pass

    try:
        home_dir = Path.home().resolve(strict=False)
        if _is_path_allowed(home_dir, allowed_bases, unrestricted=False):
            return home_dir
    except Exception:
        pass

    existing_dirs = sorted(
        (path for path in allowed_bases if path.exists() and path.is_dir()),
        key=lambda path: (-len(str(path)), str(path).lower()),
    )
    if existing_dirs:
        return existing_dirs[0]

    ordered_paths = sorted(allowed_bases, key=lambda path: (-len(str(path)), str(path).lower()))
    return ordered_paths[0] if ordered_paths else None
