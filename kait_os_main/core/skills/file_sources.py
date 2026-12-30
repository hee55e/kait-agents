"""File-backed Agent Skills source loading.

Portable package contract:

    <skills-root>/[category-or-package/...]/<skill-name>/SKILL.md

The Agent Skills specification owns the package itself (``<skill-name>/SKILL.md``)
but does not mandate a storage root. KAIT scans its native roots plus the
cross-client ``.agents/skills`` convention with bounded recursion. Category and
package directories above a Skill are organization metadata, not invocation
identity. ``.claude/skills`` remains a lower-priority compatibility root.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from kait_os_main.core.skills.contracts import (
    DEFAULT_SKILL_CATEGORY,
    creator_label_from_source,
    looks_like_source_url,
    normalize_allowed_skill_names,
    normalize_portable_skill_name,
    normalize_skill_name,
    SkillActorKind,
    SkillAuthorship,
    SkillCreationOrigin,
    SkillFrontmatter,
    SkillManifest,
    SkillProvenance,
    SkillSourceKind,
)
from kait_os_main.core.skills.mcp_conversion import parse_skill_markdown
from kait_os_main.utils.logger import get_logger

logger = get_logger("core.skills.file_sources")

# Agent Skills implementor guidance recommends bounded recursive discovery
# (typically depth 4-6 and at most about 2,000 directories).
DEFAULT_SKILL_DISCOVERY_MAX_DEPTH = 6
DEFAULT_SKILL_DISCOVERY_MAX_DIRECTORIES = 2_000
DEFAULT_SKILL_FILE_MAX_BYTES = 256_000
# The one filename that makes a directory a Skill package. Shared by the walk and
# by `skill_tree_structure_key`, which must agree on it to stay in step.
SKILL_FILE_NAME = "SKILL.md"
SKILL_AUTHORSHIP_META_FILE_NAME = "KAIT_SKILL_META.json"
SKILL_AUTHORSHIP_META_MAX_BYTES = 64_000
_SKILL_DISCOVERY_EXCLUDED_DIRECTORIES = frozenset(
    {".git", ".hg", ".svn", "__pycache__", "node_modules", "assets", "references", "scripts", "evals"}
)


@dataclass(frozen=True)
class SkillFileCandidate:
    """A stat-identified SKILL.md candidate admitted by bounded discovery."""

    file_path: Path
    skills_root: Path
    artifact_identity: dict[str, object]


def discover_managed_skill_roots(metadata: dict[str, Any] | None = None) -> list[Path]:
    """Resolve admin/policy-managed Skill roots.

    Managed Skills are read-only policy/admin supplied artifacts. They are not
    user-created DB rows and do not make ProcessorUnit or AIInstance a storage
    owner. Runtime admission is explicit through request metadata or environment
    configuration and then resolved by the same source-priority pipeline as
    every other Skill source.

    Supported inputs:
    - request metadata: ``managed_skill_roots`` / ``managed_skills_roots`` /
      ``managed_skill_dirs`` as a string or list of strings.
    - environment: ``KAIT_MANAGED_SKILL_ROOTS`` or ``KAIT_MANAGED_SKILL_DIRS``
      as JSON list or OS-path-separated string.
    """
    raw_values: list[Any] = []
    if isinstance(metadata, dict):
        for key in ("managed_skill_roots", "managed_skills_roots", "managed_skill_dirs"):
            if key in metadata:
                raw_values.append(metadata.get(key))

    for env_key in ("KAIT_MANAGED_SKILL_ROOTS", "KAIT_MANAGED_SKILL_DIRS"):
        value = os.getenv(env_key)
        if value:
            raw_values.append(value)

    roots: list[Path] = []
    seen: set[str] = set()
    for value in raw_values:
        for item in _coerce_path_list(value):
            path = Path(item).expanduser()
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            key = str(resolved)
            if key not in seen:
                seen.add(key)
                roots.append(resolved)
    return roots


def _coerce_path_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    # Prefer the platform path separator. On Windows this avoids splitting the
    # drive designator in paths like E:\managed\skills. Semicolon is accepted
    # as a cross-platform operator/admin convenience.
    separators = [os.pathsep]
    if ";" not in separators:
        separators.append(";")
    items = [text]
    for separator in separators:
        if separator and separator in text:
            items = [part for chunk in items for part in chunk.split(separator)]
    return [item.strip() for item in items if item.strip()]


def load_managed_skill_manifests(
    metadata: dict[str, Any] | None = None,
    *,
    include_body: bool = False,
    allowed_skill_names: Iterable[str] | None = None,
) -> list[SkillManifest]:
    """Load admin/policy-managed file-backed Skills from explicit roots."""
    manifests: list[SkillManifest] = []
    for root in discover_managed_skill_roots(metadata):
        manifests.extend(
            load_skill_directory(
                root,
                source_kind=SkillSourceKind.MANAGED,
                include_body=include_body,
                priority=0,
                allowed_skill_names=allowed_skill_names,
            )
        )
    return manifests


def get_system_skills_root() -> Path:
    return Path(__file__).resolve().parents[2] / "skills"


def discover_workspace_skill_roots(metadata: dict[str, Any] | None) -> list[Path]:
    """Extract workspace/project roots from request metadata.

    Supported metadata keys intentionally cover common client spellings without
    making any one UI surface the owner.
    """
    if not isinstance(metadata, dict):
        return []
    candidates: list[Any] = []
    for key in ("workspace_root", "workspace_path", "project_root", "root_path", "cwd", "working_directory"):
        candidates.append(metadata.get(key))
    workspace = metadata.get("workspace")
    if isinstance(workspace, dict):
        for key in ("root", "root_path", "path", "cwd", "working_directory"):
            candidates.append(workspace.get(key))
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        path = Path(candidate.strip()).expanduser()
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def load_system_skill_manifests(
    *,
    include_body: bool = False,
    allowed_skill_names: Iterable[str] | None = None,
) -> list[SkillManifest]:
    return load_skill_directory(
        get_system_skills_root(),
        source_kind=SkillSourceKind.SYSTEM,
        include_body=include_body,
        allowed_skill_names=allowed_skill_names,
    )


def load_user_file_skill_manifests(
    user_home: Path | str | None = None,
    *,
    include_body: bool = False,
    allowed_skill_names: Iterable[str] | None = None,
) -> list[SkillManifest]:
    """Load user-global Skills from KAIT-native and compatibility roots.

    Precedence within the ``user`` source kind is:

    1. ``~/.kait/skills`` (KAIT-native user library, priority 25)
    2. ``~/.agents/skills`` (cross-client Agent Skills convention, priority 50)
    3. ``~/.claude/skills`` (Claude compatibility, priority 100)

    DB-backed UserSkill rows remain the highest user-owned form at priority 0.
    The open Agent Skills artifact standard does not mandate these roots; they
    are explicit client discovery policy.
    """
    home = Path(user_home).expanduser() if user_home is not None else Path.home()
    manifests: list[SkillManifest] = []

    manifests.extend(
        load_skill_directory(
            home / ".kait" / "skills",
            source_kind=SkillSourceKind.USER,
            include_body=include_body,
            priority=25,
            allowed_skill_names=allowed_skill_names,
        )
    )
    manifests.extend(
        load_skill_directory(
            home / ".agents" / "skills",
            source_kind=SkillSourceKind.USER,
            include_body=include_body,
            priority=50,
            allowed_skill_names=allowed_skill_names,
        )
    )
    manifests.extend(
        load_skill_directory(
            home / ".claude" / "skills",
            source_kind=SkillSourceKind.USER,
            include_body=include_body,
            priority=100,
            allowed_skill_names=allowed_skill_names,
            standard_strict=False,
        )
    )
    return manifests


def load_project_skill_manifests(
    workspace_roots: Iterable[Path | str],
    *,
    include_body: bool = False,
    allowed_skill_names: Iterable[str] | None = None,
) -> list[SkillManifest]:
    """Load project Skills with deterministic same-source precedence.

    ``.kait/skills`` is the KAIT-native override, ``.agents/skills`` is the
    cross-client Agent Skills convention, and ``.claude/skills`` is the legacy
    compatibility fallback. The portable format itself does not mandate roots.
    """
    manifests: list[SkillManifest] = []
    for workspace_root in workspace_roots:
        root = Path(workspace_root).expanduser()
        manifests.extend(
            load_skill_directory(
                root / ".kait" / "skills",
                source_kind=SkillSourceKind.PROJECT,
                include_body=include_body,
                priority=0,
                allowed_skill_names=allowed_skill_names,
            )
        )
        manifests.extend(
            load_skill_directory(
                root / ".agents" / "skills",
                source_kind=SkillSourceKind.PROJECT,
                include_body=include_body,
                priority=50,
                allowed_skill_names=allowed_skill_names,
            )
        )
        manifests.extend(
            load_skill_directory(
                root / ".claude" / "skills",
                source_kind=SkillSourceKind.PROJECT,
                include_body=include_body,
                priority=100,
                allowed_skill_names=allowed_skill_names,
                standard_strict=False,
            )
        )
    return manifests


def load_skill_directory(
    skills_root: Path | str,
    *,
    source_kind: SkillSourceKind,
    include_body: bool = False,
    priority: int = 0,
    allowed_skill_names: Iterable[str] | None = None,
    max_depth: int = DEFAULT_SKILL_DISCOVERY_MAX_DEPTH,
    max_directories: int = DEFAULT_SKILL_DISCOVERY_MAX_DIRECTORIES,
    standard_strict: bool = True,
) -> list[SkillManifest]:
    """Discover portable ``<skill-name>/SKILL.md`` packages recursively.

    Direct children remain supported. Category/package wrappers may add nesting,
    but traversal is bounded, skips resource/dependency directories, and never
    follows symlinks or junctions.
    """
    root = Path(skills_root)
    if not root.exists() or not root.is_dir() or max_depth < 1 or max_directories < 1:
        return []
    if _is_reparse_or_symlink(root):
        logger.warning("Skipping Skill root that is a symlink or junction: %s", root)
        return []
    try:
        root_realpath = root.resolve(strict=True)
    except OSError as exc:
        logger.warning("Skipping Skill root with unresolved realpath %s: %s", root, exc)
        return []

    allowed_names = normalize_allowed_skill_names(allowed_skill_names)
    manifests: list[SkillManifest] = []
    for candidate in discover_skill_files(
        root_realpath,
        max_depth=max_depth,
        max_directories=max_directories,
    ):
        try:
            manifest = load_skill_file(
                candidate.file_path,
                source_kind=source_kind,
                include_body=include_body,
                priority=priority,
                skills_root=candidate.skills_root,
                standard_strict=standard_strict,
                expected_artifact_identity=candidate.artifact_identity,
            )
            if allowed_names is None or manifest.name in allowed_names:
                manifests.append(manifest)
        except Exception as exc:
            logger.warning("Failed to load Skill file %s: %s", candidate.file_path, exc)
    return manifests


def discover_skill_files(
    skills_root: Path | str,
    *,
    max_depth: int = DEFAULT_SKILL_DISCOVERY_MAX_DEPTH,
    max_directories: int = DEFAULT_SKILL_DISCOVERY_MAX_DIRECTORIES,
) -> list[SkillFileCandidate]:
    """Discover SKILL.md paths and stat identities without reading file bodies."""
    root = Path(skills_root)
    if not root.exists() or not root.is_dir() or max_depth < 1 or max_directories < 1:
        return []
    if _is_reparse_or_symlink(root):
        logger.warning("Skipping Skill root that is a symlink or junction: %s", root)
        return []
    try:
        root_realpath = root.resolve(strict=True)
    except OSError as exc:
        logger.warning("Skipping Skill root with unresolved realpath %s: %s", root, exc)
        return []

    candidates: list[SkillFileCandidate] = []
    seen_realpaths: set[str] = set()
    pending: deque[tuple[Path, int]] = deque([(root_realpath, 0)])
    visited_directories = 0

    while pending:
        current, depth = pending.popleft()
        if visited_directories >= max_directories:
            logger.warning("Skill discovery directory limit reached: root=%s limit=%s", root, max_directories)
            break
        visited_directories += 1
        try:
            children = sorted(os.scandir(current), key=lambda entry: entry.name.lower())
        except OSError as exc:
            logger.warning("Skipping unreadable Skill discovery directory %s: %s", current, exc)
            continue

        for entry in children:
            if entry.name in _SKILL_DISCOVERY_EXCLUDED_DIRECTORIES:
                continue
            try:
                if not entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                    continue
            except OSError:
                continue

            child = Path(entry.path)
            if _is_reparse_or_symlink(child):
                logger.warning("Skipping Skill directory that is a symlink or junction: %s", child)
                continue
            try:
                child_realpath = child.resolve(strict=True)
            except OSError as exc:
                logger.warning("Skipping Skill directory with unresolved realpath %s: %s", child, exc)
                continue
            if not _is_path_inside(child_realpath, root_realpath):
                logger.warning("Skipping Skill directory outside its root: root=%s directory=%s", root, child)
                continue

            skill_file = child / SKILL_FILE_NAME
            if skill_file.is_file():
                try:
                    skill_file_realpath, identity = _verify_skill_file_source(
                        skill_file, skills_root=root_realpath, root_realpath=root_realpath
                    )
                except Exception as exc:
                    logger.warning("Skipping invalid Skill file %s: %s", skill_file, exc)
                else:
                    realpath_key = str(skill_file_realpath)
                    if realpath_key not in seen_realpaths:
                        seen_realpaths.add(realpath_key)
                        candidates.append(
                            SkillFileCandidate(
                                file_path=skill_file_realpath,
                                skills_root=root_realpath,
                                artifact_identity=identity,
                            )
                        )
                # A portable Skill package owns this directory. Resource folders
                # below it are invocation-time assets, not nested catalog roots.
                continue

            if depth + 1 < max_depth:
                pending.append((child_realpath, depth + 1))

    return candidates


def skill_tree_structure_key(
    skills_root: Path | str,
    *,
    max_depth: int = DEFAULT_SKILL_DISCOVERY_MAX_DEPTH,
    max_directories: int = DEFAULT_SKILL_DISCOVERY_MAX_DIRECTORIES,
) -> tuple[object, ...]:
    """Cheap change-detection key over the tree ``discover_skill_files`` walks.

    Same traversal rules, but only the syscalls a directory enumeration already
    pays for: no ``Path.resolve(strict=True)`` per directory and no
    ``_verify_skill_file_source`` per Skill. Those two are what make discovery
    expensive — measured 2026-07-30 over 493 Skills in 4 roots, the full walk
    cost 1,459 ms against 115 ms for this key.

    **This key must stay at least as sensitive as the walk.** Every filesystem
    change that could alter ``discover_skill_files``' result has to change this
    key, or a caller caching on it serves a stale catalog. It therefore records
    the directory layout, each ``SKILL.md`` size/mtime, and symlink/reparse
    flags — the flags so that a directory swapped for a junction invalidates
    instead of silently reusing an already-verified entry. Over-sensitivity is
    safe (it only costs one re-walk); under-sensitivity is a correctness bug.
    Change the walk, change this.
    """
    root = Path(skills_root)
    if max_depth < 1 or max_directories < 1:
        return ("disabled",)
    try:
        root_stat = root.lstat()
    except OSError:
        return ("missing", str(root))
    if not stat.S_ISDIR(root_stat.st_mode):
        return ("not-a-directory", str(root))
    if _is_reparse_or_symlink(root):
        return ("reparse-root", str(root))

    parts: list[object] = []
    pending: deque[tuple[Path, int]] = deque([(root, 0)])
    visited_directories = 0

    while pending:
        current, depth = pending.popleft()
        if visited_directories >= max_directories:
            parts.append(("directory-limit", visited_directories))
            break
        visited_directories += 1
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name.lower())
        except OSError:
            parts.append(("unreadable", str(current)))
            continue

        skill_file_fact: tuple[object, ...] | None = None
        authorship_meta_fact: tuple[object, ...] | None = None
        child_directories: list[tuple[object, ...]] = []
        for entry in entries:
            if entry.name in _SKILL_DISCOVERY_EXCLUDED_DIRECTORIES:
                continue
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError:
                child_directories.append((entry.name, "unstatable"))
                continue
            reparse_flags = _entry_reparse_flags(entry, entry_stat)
            if not stat.S_ISDIR(entry_stat.st_mode):
                # Only SKILL.md decides discovery; other files are package assets.
                if entry.name == SKILL_FILE_NAME:
                    skill_file_fact = (
                        int(entry_stat.st_size),
                        int(entry_stat.st_mtime_ns),
                        *reparse_flags,
                    )
                elif entry.name.casefold() == SKILL_AUTHORSHIP_META_FILE_NAME.casefold():
                    authorship_meta_fact = (
                        int(entry_stat.st_size),
                        int(entry_stat.st_mtime_ns),
                        *reparse_flags,
                    )
                continue
            child_directories.append((entry.name, *reparse_flags))

        parts.append((str(current), skill_file_fact, authorship_meta_fact, tuple(child_directories)))

        # Mirrors the walk: a directory holding SKILL.md is a portable package,
        # so what is under it is invocation-time assets, not further catalog.
        if skill_file_fact is not None:
            continue
        if depth + 1 >= max_depth:
            continue
        for child in child_directories:
            if len(child) < 3 or child[1] or child[2]:
                # unstatable, symlink, or reparse point: the walk refuses to descend.
                continue
            pending.append((current / str(child[0]), depth + 1))

    return (visited_directories, tuple(parts))


def _entry_reparse_flags(entry: os.DirEntry[str], entry_stat: os.stat_result) -> tuple[bool, bool]:
    """Symlink/reparse flags for a scanned entry, without extra syscalls.

    ``os.scandir`` already carries these bits, so reading them here costs nothing
    while keeping ``skill_tree_structure_key`` sensitive to the reparse swaps that
    ``_is_reparse_or_symlink`` rejects during the real walk.
    """
    try:
        is_symlink = entry.is_symlink()
    except OSError:
        is_symlink = False
    file_attributes = getattr(entry_stat, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    has_reparse_point = bool(file_attributes & reparse_attribute)
    return (is_symlink, has_reparse_point)


def _is_path_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_reparse_or_symlink(path: Path) -> bool:
    """Detect a symlink or Windows junction with one non-following stat call."""
    try:
        path_stat = path.lstat()
    except OSError:
        return False

    if stat.S_ISLNK(path_stat.st_mode):
        return True

    mount_point_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return mount_point_tag is not None and getattr(path_stat, "st_reparse_tag", None) == mount_point_tag


def _authorship_meta_path(skill_file: Path) -> Path:
    return skill_file.parent / SKILL_AUTHORSHIP_META_FILE_NAME


def _authorship_meta_identity(skill_file: Path) -> dict[str, object] | None:
    meta_path = _authorship_meta_path(skill_file)
    if not meta_path.exists():
        return None
    if _is_reparse_or_symlink(meta_path) or not meta_path.is_file():
        raise ValueError("Skill authorship metadata must be a regular file")
    stat_result = meta_path.stat()
    if int(stat_result.st_size) > SKILL_AUTHORSHIP_META_MAX_BYTES:
        raise ValueError("Skill authorship metadata exceeds byte limit")
    return {
        "realpath": str(meta_path.resolve(strict=True)),
        "size": int(stat_result.st_size),
        "mtime_ns": int(stat_result.st_mtime_ns),
        "device": int(stat_result.st_dev),
        "inode": int(stat_result.st_ino),
    }


def _load_file_skill_authorship(skill_file: Path, *, source_kind: SkillSourceKind) -> SkillAuthorship:
    if source_kind == SkillSourceKind.SYSTEM:
        return SkillAuthorship.system_bundled()

    meta_path = _authorship_meta_path(skill_file)
    if not meta_path.exists():
        return SkillAuthorship(creation_origin=SkillCreationOrigin.FILE_PACKAGE, verified=False)
    try:
        if _authorship_meta_identity(skill_file) is None:
            raise ValueError("Skill authorship metadata is unavailable")
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("schema") != "kait.skill_authorship.v1":
            raise ValueError("unsupported Skill authorship metadata schema")
        raw_authorship = payload.get("authorship")
        if not isinstance(raw_authorship, dict):
            raise ValueError("Skill authorship metadata is missing authorship")
        raw_provenance = payload.get("provenance")
        if raw_authorship.get("provenance") is None and isinstance(raw_provenance, dict):
            # Provenance (where the package came from) is recorded beside
            # authorship. Attach it so a repository locator is never mistaken
            # for the creator's name.
            raw_authorship = {**raw_authorship, "provenance": raw_provenance}
        authorship = SkillAuthorship.model_validate(raw_authorship)
        if authorship.creator.kind == SkillActorKind.AI.value:
            raise ValueError("file-backed Skills cannot self-assert AI creator identity")
        if looks_like_source_url(authorship.creator.display_name):
            # Older intake wrote the repository URL into creator.display_name.
            # The locator belongs to provenance; the creator is a readable name
            # derived from it, or unknown when no name can be derived.
            source = (authorship.provenance.source if authorship.provenance else None) or authorship.creator.display_name
            label = creator_label_from_source(source)
            provenance = authorship.provenance or SkillProvenance(source=source)
            authorship = authorship.model_copy(update={
                "creator": authorship.creator.model_copy(update={"display_name": label or "Unknown creator"}),
                "provenance": provenance,
            })
        return authorship.model_copy(update={"verified": False})
    except Exception as exc:
        logger.warning("Ignoring invalid Skill authorship metadata %s: %s", meta_path, exc)
        return SkillAuthorship(creation_origin=SkillCreationOrigin.FILE_PACKAGE, verified=False)


def _skill_artifact_identity(skill_file: Path, *, realpath: str | None = None) -> dict[str, object]:
    stat = skill_file.stat()
    identity = {
        "realpath": realpath if realpath is not None else str(skill_file.resolve(strict=True)),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "device": int(stat.st_dev),
        "inode": int(stat.st_ino),
    }
    identity["authorship_meta"] = _authorship_meta_identity(skill_file)
    return identity


def _verify_skill_file_source(
    file_path: Path,
    *,
    skills_root: Path,
    expected_artifact_identity: dict[str, object] | None = None,
    root_realpath: Path | None = None,
) -> tuple[Path, dict[str, object]]:
    """Revalidate containment, reparse policy, and snapshot file identity."""
    root_realpath = root_realpath if root_realpath is not None else skills_root.resolve(strict=True)
    if _is_reparse_or_symlink(skills_root) or _is_reparse_or_symlink(file_path.parent):
        raise ValueError("Skill root/package cannot be a symlink or junction")
    if _is_reparse_or_symlink(file_path):
        raise ValueError("SKILL.md cannot be a symlink or reparse point")
    file_realpath = file_path.resolve(strict=True)
    package_realpath = file_path.parent.resolve(strict=True)
    if not _is_path_inside(package_realpath, root_realpath) or not _is_path_inside(file_realpath, root_realpath):
        raise ValueError("Skill artifact resolved outside its admitted root")
    identity = _skill_artifact_identity(file_path, realpath=str(file_realpath))
    if int(identity["size"]) > DEFAULT_SKILL_FILE_MAX_BYTES:
        raise ValueError(
            f"SKILL.md exceeds discovery byte limit: {identity['size']} > {DEFAULT_SKILL_FILE_MAX_BYTES}"
        )
    if expected_artifact_identity and identity != expected_artifact_identity:
        raise ValueError("Skill artifact changed after request snapshot creation")
    return file_realpath, identity


def _derive_compat_description(body: str, *, fallback: str) -> str:
    """Derive a bounded catalog description only for compatibility-mode imports."""
    for raw_line in (body or "").splitlines():
        line = raw_line.strip().lstrip("#").strip()
        if line and not line.startswith(("```", "---")):
            return line[:1024]
    return f"Imported compatibility Skill: {fallback}"


def load_skill_file(
    path: Path | str,
    *,
    skill_name: str | None = None,
    source_kind: SkillSourceKind,
    include_body: bool = False,
    priority: int = 0,
    skills_root: Path | str | None = None,
    standard_strict: bool = True,
    expected_artifact_identity: dict[str, object] | None = None,
) -> SkillManifest:
    file_path = Path(path)
    root = Path(skills_root).resolve() if skills_root is not None else file_path.parent.parent.resolve()
    file_path, artifact_identity = _verify_skill_file_source(
        file_path,
        skills_root=root,
        expected_artifact_identity=expected_artifact_identity,
        root_realpath=root,
    )
    with file_path.open('rb') as stream:
        raw_bytes = stream.read(DEFAULT_SKILL_FILE_MAX_BYTES + 1)
    if len(raw_bytes) != artifact_identity['size'] or len(raw_bytes) > DEFAULT_SKILL_FILE_MAX_BYTES:
        raise ValueError('Skill size changed during read')
    raw = raw_bytes.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    parsed = parse_skill_markdown(raw)
    frontmatter = SkillFrontmatter.from_raw_frontmatter(parsed.frontmatter)
    declared_name = str(frontmatter.name or "").strip()
    parent_name = file_path.parent.name
    validation_errors: list[str] = []
    if not declared_name:
        validation_errors.append("frontmatter name is required")
    else:
        try:
            normalize_portable_skill_name(declared_name)
        except ValueError as exc:
            validation_errors.append(str(exc))
        if declared_name != parent_name:
            validation_errors.append(
                f"Agent Skill name must match its parent directory: name={declared_name!r} directory={parent_name!r}"
            )
    if not frontmatter.description:
        validation_errors.append("frontmatter description is required")
    elif len(frontmatter.description) > 1024:
        validation_errors.append("frontmatter description must be <= 1024 characters")
    if frontmatter.compatibility and len(frontmatter.compatibility) > 500:
        validation_errors.append("frontmatter compatibility must be <= 500 characters")
    if standard_strict and validation_errors:
        raise ValueError("; ".join(validation_errors))

    name = normalize_portable_skill_name(declared_name) if not validation_errors else normalize_skill_name(parent_name)
    if skill_name is not None and normalize_skill_name(skill_name) != name:
        raise ValueError(f"Requested Skill name mismatch: expected {skill_name!r}, resolved {name!r}")
    if not frontmatter.description:
        frontmatter.description = _derive_compat_description(parsed.body, fallback=name)
    try:
        relative_package_path = file_path.parent.relative_to(root).as_posix()
    except ValueError:
        relative_package_path = file_path.parent.name
    return SkillManifest.from_frontmatter(
        name=name,
        frontmatter=frontmatter,
        source_kind=source_kind,
        source_ref=str(file_path.parent),
        priority=priority,
        body=parsed.body if include_body else None,
        metadata={
            "file_path": str(file_path),
            "skills_root": str(root),
            "relative_package_path": relative_package_path,
            "category": frontmatter.category or DEFAULT_SKILL_CATEGORY,
            "tags": list(frontmatter.tags or []),
            "agent_skills_portable": True,
            "standard_valid": not validation_errors,
            "standard_validation_errors": validation_errors,
            "validation_mode": "standard_strict" if standard_strict else "claude_compat",
            "artifact_identity": artifact_identity,
            "skill_file_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        },
        category=frontmatter.category or DEFAULT_SKILL_CATEGORY,
        tags=list(frontmatter.tags or []),
        authorship=_load_file_skill_authorship(file_path, source_kind=source_kind),
    )
