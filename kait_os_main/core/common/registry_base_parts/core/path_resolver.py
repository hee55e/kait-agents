from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


class PathResolver:
    """Filesystem/path resolution utility for registry hot-reload flows."""

    @staticmethod
    def normalize_fs_path(path: str | Path) -> Path:
        candidate = path if isinstance(path, Path) else Path(str(path))
        candidate = candidate.expanduser()
        try:
            return candidate.resolve()
        except Exception:
            return candidate.absolute()

    @classmethod
    def is_under_path(cls, path: str | Path, root: str | Path) -> bool:
        normalized_path = cls.normalize_fs_path(path)
        normalized_root = cls.normalize_fs_path(root)
        try:
            normalized_path.relative_to(normalized_root)
            return True
        except ValueError:
            return False

    @classmethod
    def is_under_any_path(cls, path: str | Path, roots: Iterable[str | Path]) -> bool:
        normalized_path = cls.normalize_fs_path(path)
        return any(cls.is_under_path(normalized_path, root) for root in roots)

    @classmethod
    def dedupe_paths(cls, paths: Iterable[str | Path]) -> list[Path]:
        deduped: list[Path] = []
        seen: set[Path] = set()
        for path in paths:
            normalized = cls.normalize_fs_path(path)
            if normalized in seen:
                continue
            seen.add(normalized)
            deduped.append(normalized)
        return deduped

    @classmethod
    def resolve_manifest_candidates_for_paths(
        cls,
        changed_paths: Iterable[str | Path],
        *,
        manifest_index: dict[Path, list[str]],
    ) -> list[Path]:
        candidates: list[Path] = []
        tracked_manifests = cls.dedupe_paths(manifest_index.keys())

        for changed_path in changed_paths:
            normalized = cls.normalize_fs_path(changed_path)
            if normalized.name.lower() == "manifest.json":
                candidates.append(normalized)
                continue

            if normalized.suffix.lower() != ".py":
                continue

            matched_manifest: Path | None = None

            for parent in [normalized.parent, *normalized.parents]:
                candidate_manifest = cls.normalize_fs_path(parent / "manifest.json")
                if candidate_manifest.exists():
                    matched_manifest = candidate_manifest
                    break

                # deleted/renamed module fallback: use tracked manifest rooted at this ancestor.
                ancestor_matches = [tracked for tracked in tracked_manifests if tracked.parent == parent]
                if ancestor_matches:
                    matched_manifest = ancestor_matches[0]
                    break

            if matched_manifest is not None:
                candidates.append(matched_manifest)
                continue

            # last-resort fallback: keep tracked manifests in the same folder.
            for tracked_manifest in tracked_manifests:
                if tracked_manifest.parent == normalized.parent:
                    candidates.append(tracked_manifest)

        return cls.dedupe_paths(candidates)
