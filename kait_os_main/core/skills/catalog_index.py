"""Incremental metadata index for Studio's available Skill catalog.

The request-time Skill snapshot remains the runtime invocation owner. This
process-local service only accelerates Studio catalog reads by caching parsed
file metadata behind stat identities and composing it with fresh DB manifests.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Iterable

from kait_os_main.core.skills.contracts import (
    normalize_allowed_skill_names,
    normalize_skill_name,
    SkillManifest,
    SkillSourceKind,
)

from kait_os_main.core.skills.file_sources import (
    SkillFileCandidate,
    discover_managed_skill_roots,
    discover_skill_files,
    discover_workspace_skill_roots,
    get_system_skills_root,
    load_skill_file,
    skill_tree_structure_key,
)
from kait_os_main.core.skills.resolver import resolve_skill_manifests
from kait_os_main.utils.logger import get_logger

logger = get_logger("core.skills.catalog_index")

# Discovery memo bound. One entry per distinct Skill root; workspace-scoped roots
# make the key space open-ended, so the memo is capped rather than unbounded.
_DISCOVERY_CACHE_MAX_ROOTS = 64


@dataclass(frozen=True)
class SkillCatalogRoot:
    path: Path
    source_kind: SkillSourceKind
    priority: int
    standard_strict: bool = True


@dataclass(frozen=True)
class SkillCatalogSnapshot:
    skills: dict[str, SkillManifest]
    fingerprint: str
    source_count: int
    file_count: int
    cache_hits: int
    cache_misses: int
    duration_ms: float
    conflicts: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class _CachedManifest:
    identity_key: tuple[object, ...]
    manifest: SkillManifest


@dataclass(frozen=True)
class _CachedDiscovery:
    structure_key: tuple[object, ...]
    candidates: tuple[SkillFileCandidate, ...]


def _identity_key(identity: dict[str, object]) -> tuple[object, ...]:
    authorship_meta = identity.get("authorship_meta")
    if isinstance(authorship_meta, dict):
        authorship_key: tuple[object, ...] | None = (
            authorship_meta.get("realpath"),
            authorship_meta.get("size"),
            authorship_meta.get("mtime_ns"),
            authorship_meta.get("device"),
            authorship_meta.get("inode"),
        )
    else:
        authorship_key = None
    return (
        identity.get("realpath"),
        identity.get("size"),
        identity.get("mtime_ns"),
        identity.get("device"),
        identity.get("inode"),
        authorship_key,
    )


def _candidate_skill_name(candidate: SkillFileCandidate) -> str | None:
    """Cheap allowlist prefilter key for a discovered candidate.

    ``load_skill_file`` always resolves the manifest name from the package
    directory name: a valid frontmatter name must equal it, and a non-strict
    mismatch still falls back to the directory name. So the directory name is a
    faithful prefilter key and lets a narrow binding skip parsing the hundreds
    of unrelated Skill files in the shared catalog.
    """
    try:
        return normalize_skill_name(candidate.file_path.parent.name)
    except ValueError:
        return None


class SkillCatalogIndexService:
    """Cache parsed file-backed manifests while revalidating stat identity."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._file_cache: dict[tuple[str, str, str, int, bool], _CachedManifest] = {}
        self._discovery_cache: dict[str, _CachedDiscovery] = {}
        self._discovery_walks = 0
        self._discovery_reuses = 0

    def get_snapshot(
        self,
        *,
        metadata: dict[str, object] | None,
        user_file_home: Path | str | None,
        user_manifests: Iterable[SkillManifest],
        allowed_skill_names: Iterable[str] | None = None,
    ) -> SkillCatalogSnapshot:
        started = perf_counter()
        roots = self._roots(metadata=metadata, user_file_home=user_file_home)
        allowed_names = normalize_allowed_skill_names(allowed_skill_names)
        manifests: list[SkillManifest] = []
        live_cache_keys: set[tuple[str, str, str, int, bool]] = set()
        file_count = 0
        cache_hits = 0
        cache_misses = 0

        with self._lock:
            for root in roots:
                for candidate in self._discover(root.path):
                    file_count += 1
                    cache_key = (
                        str(root.path),
                        str(candidate.file_path),
                        root.source_kind.value,
                        root.priority,
                        root.standard_strict,
                    )
                    live_cache_keys.add(cache_key)
                    if allowed_names is not None:
                        prefilter_name = _candidate_skill_name(candidate)
                        if prefilter_name is not None and prefilter_name not in allowed_names:
                            cached_entry = self._file_cache.get(cache_key)
                            if cached_entry is None or cached_entry.manifest.name not in allowed_names:
                                continue
                    identity_key = _identity_key(candidate.artifact_identity)
                    cached = self._file_cache.get(cache_key)
                    if cached is not None and cached.identity_key == identity_key:
                        if allowed_names is None or cached.manifest.name in allowed_names:
                            manifests.append(cached.manifest.model_copy(deep=True))
                        cache_hits += 1
                        continue

                    try:
                        manifest = self._load_candidate(candidate, root=root)
                    except Exception as exc:
                        logger.warning("Failed to index Skill file %s: %s", candidate.file_path, exc)
                        self._file_cache.pop(cache_key, None)
                        continue
                    self._file_cache[cache_key] = _CachedManifest(
                        identity_key=identity_key,
                        manifest=manifest.model_copy(deep=True),
                    )
                    if allowed_names is None or manifest.name in allowed_names:
                        manifests.append(manifest)
                    cache_misses += 1

            admitted_root_paths = {str(root.path) for root in roots}
            for cache_key in list(self._file_cache):
                if cache_key[0] in admitted_root_paths and cache_key not in live_cache_keys:
                    self._file_cache.pop(cache_key, None)

        manifests.extend(
            manifest
            for manifest in user_manifests
            if allowed_names is None or manifest.name in allowed_names
        )
        resolved = resolve_skill_manifests(manifests)
        skills = dict(resolved.skills)
        fingerprint = _body_excluded_snapshot_fingerprint(skills)
        return SkillCatalogSnapshot(
            skills=skills,
            conflicts=tuple(
                {
                    "name": conflict.name,
                    "priority": conflict.priority,
                    "sources": list(conflict.sources),
                }
                for conflict in resolved.conflicts
            ),
            fingerprint=fingerprint,
            source_count=len(manifests),
            file_count=file_count,
            cache_hits=cache_hits,
            cache_misses=cache_misses,
            duration_ms=(perf_counter() - started) * 1000,
        )

    def _discover(self, root_path: Path) -> tuple[SkillFileCandidate, ...]:
        """Return this root's Skill files, re-walking only when the tree changed.

        The manifest cache above avoids re-*parsing* unchanged files, but the walk
        that feeds it was still paying `resolve(strict=True)` per directory and a
        source verification per Skill on every request. Measured 2026-07-30 with a
        100% manifest-cache hit rate, that walk was 1,901 ms of a 1,962 ms
        snapshot — the cache was saving the cheap half.

        Freshness is unchanged: `skill_tree_structure_key` is probed on every
        call, so any add, remove, rename, in-place edit, or reparse swap still
        takes effect on the very next snapshot. Only the expensive verification
        walk is skipped, and only while the key proves the tree identical.

        Caller holds ``self._lock``.
        """
        cache_key = str(root_path)
        structure_key = skill_tree_structure_key(root_path)
        cached = self._discovery_cache.get(cache_key)
        if cached is not None and cached.structure_key == structure_key:
            self._discovery_reuses += 1
            return cached.candidates

        candidates = tuple(discover_skill_files(root_path))
        self._discovery_walks += 1
        # Store the PRE-walk key on purpose. If the tree changed while walking,
        # this key describes the older state, so the next probe mismatches and
        # re-walks — the entry self-heals. Storing a post-walk key would instead
        # certify a possibly half-old candidate list as current and pin it until
        # some unrelated change came along.
        self._discovery_cache[cache_key] = _CachedDiscovery(
            structure_key=structure_key,
            candidates=candidates,
        )
        while len(self._discovery_cache) > _DISCOVERY_CACHE_MAX_ROOTS:
            # Roots vary per request (workspace-scoped), so this is bounded by
            # insertion order rather than by the currently admitted root set;
            # evicting an admitted root only costs one re-walk.
            self._discovery_cache.pop(next(iter(self._discovery_cache)))
        return candidates

    @staticmethod
    def _load_candidate(candidate: SkillFileCandidate, *, root: SkillCatalogRoot) -> SkillManifest:
        return load_skill_file(
            candidate.file_path,
            source_kind=root.source_kind,
            include_body=False,
            priority=root.priority,
            skills_root=candidate.skills_root,
            standard_strict=root.standard_strict,
            expected_artifact_identity=candidate.artifact_identity,
        )

    @staticmethod
    def _roots(
        *,
        metadata: dict[str, object] | None,
        user_file_home: Path | str | None,
    ) -> list[SkillCatalogRoot]:
        roots: list[SkillCatalogRoot] = []
        seen: set[tuple[str, str, int, bool]] = set()

        def add(path: Path | str, source_kind: SkillSourceKind, priority: int, standard_strict: bool = True) -> None:
            candidate = Path(path).expanduser()
            try:
                candidate = candidate.resolve()
            except OSError:
                pass
            key = (str(candidate), source_kind.value, priority, standard_strict)
            if key in seen:
                return
            seen.add(key)
            roots.append(SkillCatalogRoot(candidate, source_kind, priority, standard_strict))

        for root in discover_managed_skill_roots(metadata):
            add(root, SkillSourceKind.MANAGED, 0)
        add(get_system_skills_root(), SkillSourceKind.SYSTEM, 0)
        for workspace_root in discover_workspace_skill_roots(metadata):
            add(workspace_root / ".kait" / "skills", SkillSourceKind.PROJECT, 0)
            add(workspace_root / ".agents" / "skills", SkillSourceKind.PROJECT, 50)
            add(workspace_root / ".claude" / "skills", SkillSourceKind.PROJECT, 100, False)

        home = Path(user_file_home).expanduser() if user_file_home is not None else Path.home()
        add(home / ".kait" / "skills", SkillSourceKind.USER, 25)
        add(home / ".agents" / "skills", SkillSourceKind.USER, 50)
        add(home / ".claude" / "skills", SkillSourceKind.USER, 100, False)
        return roots

    def clear(self) -> None:
        # Mutation paths (`skill_manage`) call this; the discovery memo has to go
        # with the manifest cache or a just-created Skill stays invisible until
        # the tree's structure key happens to move.
        with self._lock:
            self._file_cache.clear()
            self._discovery_cache.clear()

    @property
    def discovery_stats(self) -> dict[str, int]:
        """Walks vs memo reuses, for latency receipts and contract tests."""
        with self._lock:
            return {"walks": self._discovery_walks, "reuses": self._discovery_reuses}


def _stable_jsonish(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _stable_jsonish(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_stable_jsonish(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_stable_jsonish(item) for item in value)
    return value


def _body_excluded_snapshot_fingerprint(manifests: dict[str, SkillManifest]) -> str:
    from hashlib import sha256

    payload: dict[str, str] = {}
    for name, manifest in sorted(manifests.items()):
        manifest_payload = manifest.model_dump(mode="json")
        manifest_payload.pop("body", None)
        payload[name] = sha256(repr(_stable_jsonish(manifest_payload)).encode("utf-8")).hexdigest()
    return sha256(repr(payload).encode("utf-8")).hexdigest()


skill_catalog_index_service = SkillCatalogIndexService()


__all__ = [
    "SkillCatalogIndexService",
    "SkillCatalogSnapshot",
    "skill_catalog_index_service",
]
