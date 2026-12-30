"""Skill source priority resolver.

This module resolves already-loaded Skill manifests. It does not perform disk,
DB, MCP, or runtime execution I/O.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatch
from dataclasses import dataclass

from kait_os_main.core.skills.contracts import (
    DEFAULT_SKILL_PRIORITY,
    ProcessorSkillProfile,
    SkillManifest,
    SkillSourceKind,
    normalize_skill_name,
)


@dataclass(frozen=True)
class SkillResolutionConflict:
    """Same-priority duplicate requiring qualified/manual resolution."""

    name: str
    priority: int
    sources: tuple[str, ...]


@dataclass(frozen=True)
class SkillResolutionResult:
    """Resolved Skill set and ambiguity diagnostics."""

    skills: dict[str, SkillManifest]
    conflicts: tuple[SkillResolutionConflict, ...] = ()

    def get(self, name: str) -> SkillManifest | None:
        return self.skills.get(normalize_skill_name(name))


def source_priority_index(
    source_kind: SkillSourceKind | str,
    priority: Iterable[SkillSourceKind | str] = DEFAULT_SKILL_PRIORITY,
) -> int:
    """Return lower-is-stronger priority index for a Skill source."""
    source = SkillSourceKind(source_kind).value
    ordered = [SkillSourceKind(item).value for item in priority]
    try:
        return ordered.index(source)
    except ValueError:
        return len(ordered)


def _normalize_active_paths(active_paths: Iterable[str] | None) -> list[str]:
    normalized: list[str] = []
    for raw_path in active_paths or []:
        text = str(raw_path or "").strip().replace("\\", "/")
        if text:
            normalized.append(text)
    return normalized


def _skill_paths_match(manifest: SkillManifest, active_paths: list[str]) -> bool:
    if not manifest.paths:
        return True
    if not active_paths:
        return False
    patterns = [str(pattern or "").strip().replace("\\", "/") for pattern in manifest.paths]
    patterns = [pattern for pattern in patterns if pattern]
    if not patterns:
        return True
    for active_path in active_paths:
        path_candidates = [active_path, active_path.lstrip("/")]
        for pattern in patterns:
            for candidate in path_candidates:
                if fnmatch(candidate, pattern) or fnmatch(candidate, f"**/{pattern}"):
                    return True
    return False


def apply_processor_skill_profile(
    manifests: Iterable[SkillManifest],
    profile: ProcessorSkillProfile,
    *,
    active_paths: Iterable[str] | None = None,
    extra_allowed: Iterable[str] | None = None,
) -> list[SkillManifest]:
    """Filter manifests according to Processor-owned Skill binding profile.

    ``extra_allowed`` widens only the allowlist (a Skill this turn's own search
    returned); execution-mode and path-activation gates still apply.
    """
    if not profile.enabled:
        return []

    allowed = {normalize_skill_name(name) for name in profile.allowed_skills}
    if extra_allowed:
        allowed |= {normalize_skill_name(name) for name in extra_allowed}
    normalized_active_paths = _normalize_active_paths(active_paths)
    filtered: list[SkillManifest] = []
    for manifest in manifests:
        if allowed and manifest.name not in allowed:
            continue
        if manifest.context == "fork" and not profile.execution_modes.fork:
            continue
        if manifest.context == "inline" and not profile.execution_modes.inline:
            continue
        if profile.path_activation and not _skill_paths_match(manifest, normalized_active_paths):
            continue
        filtered.append(manifest)
    return filtered


def resolve_skill_manifests(
    manifests: Iterable[SkillManifest],
    *,
    source_priority: Iterable[SkillSourceKind | str] = DEFAULT_SKILL_PRIORITY,
) -> SkillResolutionResult:
    """Resolve skill names using explicit source priority.

    Rule:
    - lower priority index wins;
    - duplicate names at the same priority are marked as conflicts and omitted;
    - lower-priority candidates never override an existing higher-priority winner.
    """
    by_name: dict[str, list[SkillManifest]] = {}
    for manifest in manifests:
        by_name.setdefault(normalize_skill_name(manifest.name), []).append(manifest)

    resolved: dict[str, SkillManifest] = {}
    conflicts: list[SkillResolutionConflict] = []

    for name, candidates in by_name.items():
        ranked = sorted(
            candidates,
            key=lambda item: (
                source_priority_index(item.source_kind, source_priority),
                item.priority,
                item.source_ref or "",
            ),
        )
        best = ranked[0]
        best_rank = source_priority_index(best.source_kind, source_priority)
        best_manifest_priority = int(best.priority or 0)
        same_rank = [
            item
            for item in ranked
            if source_priority_index(item.source_kind, source_priority) == best_rank
            and int(item.priority or 0) == best_manifest_priority
        ]
        if len(same_rank) > 1:
            conflicts.append(
                SkillResolutionConflict(
                    name=name,
                    priority=best_manifest_priority,
                    sources=tuple(item.source_ref or item.source_kind for item in same_rank),
                )
            )
            continue
        resolved[name] = best

    return SkillResolutionResult(skills=resolved, conflicts=tuple(conflicts))


def resolve_processor_visible_skills(
    manifests: Iterable[SkillManifest],
    profile: ProcessorSkillProfile,
    *,
    active_paths: Iterable[str] | None = None,
    extra_allowed: Iterable[str] | None = None,
) -> SkillResolutionResult:
    """Filter by processor profile, path activation, then resolve by source priority."""
    filtered = apply_processor_skill_profile(
        manifests, profile, active_paths=active_paths, extra_allowed=extra_allowed
    )
    return resolve_skill_manifests(filtered, source_priority=profile.source_priority)
