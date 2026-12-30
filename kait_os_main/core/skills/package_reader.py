"""Read-only progressive disclosure for one resolved Skill package.

The catalog remains metadata-only. Callers must first resolve a winner manifest,
then use this module to expose that winner's physical package root or a bounded
virtual ``SKILL.md`` for source owners without a filesystem package.
"""

from __future__ import annotations

import mimetypes
import os
import re
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml

from kait_os_main.core.common.archive_policy import is_link_or_reparse_point
from kait_os_main.core.skills.contracts import SkillManifest, SkillSourceKind

SKILL_PACKAGE_MAX_ENTRIES = 2_000
SKILL_PACKAGE_MAX_DEPTH = 12
SKILL_PACKAGE_TEXT_MAX_BYTES = 256_000

_TEXT_SUFFIXES = frozenset(
    {
        ".c",
        ".cc",
        ".conf",
        ".cpp",
        ".css",
        ".csv",
        ".go",
        ".h",
        ".hpp",
        ".html",
        ".ini",
        ".java",
        ".js",
        ".json",
        ".jsx",
        ".md",
        ".mjs",
        ".py",
        ".rb",
        ".rs",
        ".sh",
        ".sql",
        ".svg",
        ".toml",
        ".ts",
        ".tsx",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)

_TEXT_FILENAMES = frozenset(
    {
        "dockerfile",
        "license",
        "license.txt",
        "makefile",
        "notice",
        "readme",
        "skill.md",
    }
)


class SkillPackageReadError(LookupError):
    """Base package-read contract error."""

    error_code = "skill_package_unavailable"


class SkillPackageSecurityError(SkillPackageReadError):
    """The requested package/path violated containment or reparse policy."""

    error_code = "skill_package_security_error"


class SkillPackagePathError(SkillPackageReadError):
    """The requested package-relative path is malformed or unavailable."""

    error_code = "skill_package_path_error"


@dataclass(frozen=True)
class PhysicalSkillPackage:
    root: Path
    skills_root: Path


def is_file_backed_skill(manifest: SkillManifest) -> bool:
    source_kind = str(manifest.source_kind or "").strip()
    if source_kind in {
        SkillSourceKind.MANAGED.value,
        SkillSourceKind.SYSTEM.value,
        SkillSourceKind.PROJECT.value,
    }:
        return True
    if source_kind != SkillSourceKind.USER.value:
        return False
    metadata = dict(manifest.metadata or {})
    source_ref = str(manifest.source_ref or "")
    has_db_locator = re.match(r"^\s*user_skill\s*:", source_ref, flags=re.IGNORECASE) is not None
    return not (
        has_db_locator
        or any(str(key).strip().casefold() in {"skill_id", "user_id"} for key in metadata)
    )


def resolve_physical_skill_package(manifest: SkillManifest) -> PhysicalSkillPackage:
    """Resolve and revalidate the selected winner's physical package owner."""
    if not is_file_backed_skill(manifest):
        raise SkillPackageReadError(f"Skill has no physical package root: {manifest.name}")

    source_ref = str(manifest.source_ref or "").strip()
    if not source_ref:
        raise SkillPackageReadError(f"Skill package owner locator is missing: {manifest.name}")
    root = Path(source_ref)
    metadata = dict(manifest.metadata or {})
    raw_skills_root = str(metadata.get("skills_root") or "").strip()
    skills_root = Path(raw_skills_root) if raw_skills_root else root.parent

    try:
        if _is_reparse_or_symlink(skills_root) or _is_reparse_or_symlink(root):
            raise SkillPackageSecurityError("Skill package root cannot be a symlink, junction, or reparse point")
        root_real = root.resolve(strict=True)
        skills_root_real = skills_root.resolve(strict=True)
    except SkillPackageReadError:
        raise
    except OSError as exc:
        raise SkillPackageReadError(f"Skill package root is unavailable: {manifest.name}") from exc

    if not root_real.is_dir() or not _is_path_inside(root_real, skills_root_real):
        raise SkillPackageSecurityError("Skill package root resolved outside its admitted skills root")

    skill_file = root_real / "SKILL.md"
    raw_file_path = str(metadata.get("file_path") or "").strip()
    try:
        if _is_reparse_or_symlink(skill_file) or not skill_file.is_file():
            raise SkillPackageSecurityError("Resolved Skill package does not own a regular SKILL.md")
        skill_file_real = skill_file.resolve(strict=True)
    except SkillPackageReadError:
        raise
    except OSError as exc:
        raise SkillPackageReadError(f"Resolved SKILL.md is unavailable: {manifest.name}") from exc
    if not _is_path_inside(skill_file_real, root_real):
        raise SkillPackageSecurityError("Resolved SKILL.md escaped the selected package root")
    if raw_file_path:
        try:
            expected_file = Path(raw_file_path).resolve(strict=True)
        except OSError as exc:
            raise SkillPackageReadError(f"Resolved winner file owner is unavailable: {manifest.name}") from exc
        if expected_file != skill_file_real:
            raise SkillPackageSecurityError("Resolved winner manifest does not match the package SKILL.md owner")

    # Reuse the canonical file loader to enforce the winner snapshot's artifact
    # identity (including the authorship sidecar) before exposing any package
    # entry. A post-catalog package mutation therefore fails closed instead of
    # letting Studio browse a different artifact under the same name.
    from kait_os_main.core.skills.file_sources import load_skill_file

    expected_identity = metadata.get("artifact_identity")
    standard_strict = str(metadata.get("validation_mode") or "standard_strict") != "claude_compat"
    try:
        revalidated = load_skill_file(
            skill_file_real,
            skill_name=manifest.name,
            source_kind=SkillSourceKind(str(manifest.source_kind)),
            include_body=False,
            priority=int(manifest.priority or 0),
            skills_root=skills_root_real,
            standard_strict=standard_strict,
            expected_artifact_identity=(dict(expected_identity) if isinstance(expected_identity, dict) else None),
        )
    except Exception as exc:
        raise SkillPackageSecurityError(f"Resolved Skill package changed or failed owner validation: {manifest.name}") from exc
    if revalidated.name != manifest.name or Path(str(revalidated.source_ref)).resolve(strict=True) != root_real:
        raise SkillPackageSecurityError("Resolved winner manifest no longer owns the selected package root")

    return PhysicalSkillPackage(root=root_real, skills_root=skills_root_real)


def list_physical_skill_package(
    package: PhysicalSkillPackage,
    *,
    max_entries: int = SKILL_PACKAGE_MAX_ENTRIES,
    max_depth: int = SKILL_PACKAGE_MAX_DEPTH,
    text_max_bytes: int = SKILL_PACKAGE_TEXT_MAX_BYTES,
) -> tuple[list[dict[str, object]], bool]:
    """Return a flat bounded tree without loading file contents."""
    entries: list[dict[str, object]] = []
    pending: deque[tuple[Path, PurePosixPath, int]] = deque([(package.root, PurePosixPath("."), 0)])
    truncated = False

    while pending:
        current, relative_dir, depth = pending.popleft()
        _validate_directory_owner(current, package.root)
        try:
            children = sorted(os.scandir(current), key=lambda item: (not item.is_dir(follow_symlinks=False), item.name.casefold()))
        except OSError as exc:
            raise SkillPackageReadError(f"Skill package directory is unreadable: {relative_dir.as_posix()}") from exc

        for child in children:
            if len(entries) >= max_entries:
                truncated = True
                return entries, truncated
            child_path = Path(child.path)
            child_relative = PurePosixPath(child.name) if relative_dir == PurePosixPath(".") else relative_dir / child.name
            try:
                child_stat = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise SkillPackageReadError(f"Skill package entry is unavailable: {child_relative.as_posix()}") from exc
            if is_link_or_reparse_point(child_stat):
                raise SkillPackageSecurityError(
                    f"Skill package contains a symlink, junction, or reparse point: {child_relative.as_posix()}"
                )

            if stat.S_ISDIR(child_stat.st_mode):
                entries.append(
                    {
                        "path": child_relative.as_posix(),
                        "name": child.name,
                        "kind": "directory",
                        "size_bytes": None,
                        "media_type": None,
                        "read_status": "directory",
                    }
                )
                if depth + 1 < max_depth:
                    pending.append((child_path, child_relative, depth + 1))
                else:
                    truncated = True
                continue

            if not stat.S_ISREG(child_stat.st_mode):
                raise SkillPackageSecurityError(f"Skill package contains a non-regular entry: {child_relative.as_posix()}")
            size_bytes = int(child_stat.st_size)
            media_type = _media_type(child.name)
            text_candidate = _is_text_candidate(child.name, media_type)
            entries.append(
                {
                    "path": child_relative.as_posix(),
                    "name": child.name,
                    "kind": "file",
                    "size_bytes": size_bytes,
                    "media_type": media_type,
                    "read_status": (
                        "too_large" if text_candidate and size_bytes > text_max_bytes else "text" if text_candidate else "binary"
                    ),
                }
            )

    return entries, truncated


def read_physical_skill_package_file(
    package: PhysicalSkillPackage,
    relative_path: str,
    *,
    text_max_bytes: int = SKILL_PACKAGE_TEXT_MAX_BYTES,
) -> dict[str, object]:
    normalized = normalize_package_relative_path(relative_path)
    target = package.root.joinpath(*normalized.parts)
    _validate_directory_owner(package.root, package.root)
    _validate_path_components(package.root, normalized)
    try:
        target_stat = target.lstat()
    except FileNotFoundError as exc:
        raise SkillPackagePathError(f"Skill package file not found: {normalized.as_posix()}") from exc
    except OSError as exc:
        raise SkillPackageReadError(f"Skill package file is unavailable: {normalized.as_posix()}") from exc
    if is_link_or_reparse_point(target_stat):
        raise SkillPackageSecurityError("Skill package file cannot be a symlink, junction, or reparse point")
    if not stat.S_ISREG(target_stat.st_mode):
        raise SkillPackagePathError(f"Skill package path is not a regular file: {normalized.as_posix()}")
    try:
        target_real = target.resolve(strict=True)
    except OSError as exc:
        raise SkillPackageReadError(f"Skill package file is unavailable: {normalized.as_posix()}") from exc
    if not _is_path_inside(target_real, package.root):
        raise SkillPackageSecurityError("Skill package file resolved outside the selected package root")

    size_bytes = int(target_stat.st_size)
    media_type = _media_type(target.name)
    base = {
        "path": normalized.as_posix(),
        "name": target.name,
        "size_bytes": size_bytes,
        "media_type": media_type,
        "encoding": None,
        "content": None,
        "read_status": "binary",
        "unsupported_reason": "Binary package files are metadata-only",
    }
    if not _is_text_candidate(target.name, media_type):
        return base
    if size_bytes > text_max_bytes:
        return {
            **base,
            "read_status": "too_large",
            "unsupported_reason": f"Text file exceeds the {text_max_bytes}-byte read limit",
        }
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise SkillPackageReadError(f"Skill package file is unreadable: {normalized.as_posix()}") from exc
    if len(raw) > text_max_bytes:
        return {
            **base,
            "size_bytes": len(raw),
            "read_status": "too_large",
            "unsupported_reason": f"Text file exceeds the {text_max_bytes}-byte read limit",
        }
    if b"\x00" in raw:
        return base
    try:
        content = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return {
            **base,
            "unsupported_reason": "Package file is not valid UTF-8 text",
        }
    return {
        **base,
        "encoding": "utf-8",
        "content": content,
        "read_status": "text",
        "unsupported_reason": None,
    }


def virtual_skill_markdown(manifest: SkillManifest) -> str:
    """Render a deterministic virtual SKILL.md for non-physical owners."""
    frontmatter: dict[str, object] = {
        "name": manifest.name,
        "description": manifest.description or "",
    }
    optional = {
        "when_to_use": manifest.when_to_use,
        "category": manifest.category,
        "tags": list(manifest.tags or []),
        "usage_examples": [item.model_dump() for item in manifest.usage_examples],
        "allowed-tools": list(manifest.allowed_tools or []),
        "argument-hint": manifest.argument_hint,
        "arguments": list(manifest.arguments or []),
        "context": str(manifest.context) if manifest.context else None,
        "model": manifest.model,
        "effort": manifest.effort,
        "version": manifest.version,
        "license": manifest.license,
        "compatibility": manifest.compatibility,
    }
    for key, value in optional.items():
        if value not in (None, "", []):
            frontmatter[key] = value
    header = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{header}\n---\n{manifest.body or ''}"


def virtual_skill_file_entry(content: str, *, text_max_bytes: int = SKILL_PACKAGE_TEXT_MAX_BYTES) -> dict[str, object]:
    size_bytes = len(content.encode("utf-8"))
    return {
        "path": "SKILL.md",
        "name": "SKILL.md",
        "kind": "file",
        "size_bytes": size_bytes,
        "media_type": "text/markdown",
        "read_status": "text" if size_bytes <= text_max_bytes else "too_large",
    }


def virtual_skill_file_read(content: str, *, text_max_bytes: int = SKILL_PACKAGE_TEXT_MAX_BYTES) -> dict[str, object]:
    size_bytes = len(content.encode("utf-8"))
    if size_bytes > text_max_bytes:
        return {
            "path": "SKILL.md",
            "name": "SKILL.md",
            "size_bytes": size_bytes,
            "media_type": "text/markdown",
            "encoding": None,
            "content": None,
            "read_status": "too_large",
            "unsupported_reason": f"Text file exceeds the {text_max_bytes}-byte read limit",
        }
    return {
        "path": "SKILL.md",
        "name": "SKILL.md",
        "size_bytes": size_bytes,
        "media_type": "text/markdown",
        "encoding": "utf-8",
        "content": content,
        "read_status": "text",
        "unsupported_reason": None,
    }


def normalize_package_relative_path(value: str) -> PurePosixPath:
    raw = str(value or "").strip()
    if not raw or "\\" in raw or "\x00" in raw:
        raise SkillPackagePathError("Skill package path must be a non-empty POSIX relative path")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise SkillPackagePathError("Skill package path traversal is not allowed")
    if any(":" in part for part in path.parts):
        raise SkillPackagePathError("Skill package path contains an invalid drive or scheme segment")
    return path


def _validate_path_components(root: Path, relative_path: PurePosixPath) -> None:
    current = root
    for part in relative_path.parts:
        current = current / part
        try:
            current_stat = current.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise SkillPackageReadError(f"Skill package path is unavailable: {relative_path.as_posix()}") from exc
        if is_link_or_reparse_point(current_stat):
            raise SkillPackageSecurityError(
                f"Skill package path crosses a symlink, junction, or reparse point: {relative_path.as_posix()}"
            )


def _validate_directory_owner(path: Path, package_root: Path) -> None:
    try:
        path_stat = path.lstat()
        path_real = path.resolve(strict=True)
    except OSError as exc:
        raise SkillPackageReadError(f"Skill package directory is unavailable: {path}") from exc
    if not stat.S_ISDIR(path_stat.st_mode) or is_link_or_reparse_point(path_stat):
        raise SkillPackageSecurityError("Skill package traversal crossed a symlink, junction, or reparse point")
    if not _is_path_inside(path_real, package_root):
        raise SkillPackageSecurityError("Skill package traversal escaped the selected package root")


def _is_text_candidate(name: str, media_type: str) -> bool:
    suffix = Path(name).suffix.casefold()
    return name.casefold() in _TEXT_FILENAMES or suffix in _TEXT_SUFFIXES or media_type.startswith("text/")


def _media_type(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _is_path_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        return is_link_or_reparse_point(path.lstat())
    except OSError:
        return False


SkillPackageAvailability = Literal["directory", "virtual", "unsupported"]

__all__ = [
    "SKILL_PACKAGE_MAX_DEPTH",
    "SKILL_PACKAGE_MAX_ENTRIES",
    "SKILL_PACKAGE_TEXT_MAX_BYTES",
    "PhysicalSkillPackage",
    "SkillPackagePathError",
    "SkillPackageReadError",
    "SkillPackageSecurityError",
    "is_file_backed_skill",
    "list_physical_skill_package",
    "normalize_package_relative_path",
    "read_physical_skill_package_file",
    "resolve_physical_skill_package",
    "virtual_skill_file_entry",
    "virtual_skill_file_read",
    "virtual_skill_markdown",
]
