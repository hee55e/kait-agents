"""Compiled matching for the shared broad-filesystem exclusion contract."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any

from kait_os_main.core.common.sensitive_file_source import private_recovery_path

_EXCLUDE_UNION_CHUNK_SIZE = 64
_EXCLUDE_MATCHER_CACHE_MAX = 64


def _has_wildcard(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "[", "]", "{", "}"))


def _expand_leading_double_star(pattern: str) -> list[str]:
    candidates: list[str] = []
    current = str(pattern or "").strip()
    while current:
        if current not in candidates:
            candidates.append(current)
        if not current.startswith("**/"):
            break
        current = current[3:]
    return candidates


def _compile_union_regexes(patterns: list[str]) -> list[re.Pattern[str]]:
    translated: list[str] = []
    seen: set[str] = set()
    for wildcard_pattern in patterns:
        if not wildcard_pattern:
            continue
        normcased = os.path.normcase(wildcard_pattern)
        if normcased in seen:
            continue
        seen.add(normcased)
        translated.append(f"(?:{fnmatch.translate(normcased)})")
    return [
        re.compile("|".join(translated[index : index + _EXCLUDE_UNION_CHUNK_SIZE]))
        for index in range(0, len(translated), _EXCLUDE_UNION_CHUNK_SIZE)
    ]


def _expand_wildcard_pattern_candidates(normalized: str) -> list[str]:
    pattern_candidates: list[str] = []
    for wildcard_pattern in _expand_leading_double_star(normalized.rstrip("/")):
        pattern_candidates.append(wildcard_pattern)
        if not wildcard_pattern.startswith("**/"):
            pattern_candidates.append(f"**/{wildcard_pattern}")
        if wildcard_pattern.endswith("/**"):
            base_pattern = wildcard_pattern[:-3].rstrip("/")
            if base_pattern:
                pattern_candidates.extend([base_pattern, f"{base_pattern}/"])
                if not base_pattern.startswith("**/"):
                    pattern_candidates.extend([f"**/{base_pattern}", f"**/{base_pattern}/"])
    return pattern_candidates


class ExcludeMatcher:
    """Per-policy compiled exclude matcher reusable by scan and index consumers."""

    __slots__ = (
        "_quarantine",
        "_wildcards",
        "_exact_names",
        "_exact_paths",
        "_resolved_policy_root",
        "_has_quarantine",
    )

    def __init__(self, exclude_patterns: list[str], policy_root: Path | None = None) -> None:
        root_quarantine_patterns = getattr(exclude_patterns, "root_quarantine_patterns", frozenset())
        self._quarantine: list[tuple[list[re.Pattern[str]], str]] = []
        wildcard_variants: list[str] = []
        exact_names: set[str] = set()
        self._exact_paths: list[str] = []
        self._resolved_policy_root: Path | None = None
        if policy_root is not None:
            try:
                self._resolved_policy_root = policy_root.expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                self._resolved_policy_root = None

        for pattern in exclude_patterns:
            normalized = str(pattern or "").strip().replace("\\", "/")
            if not normalized:
                continue
            if normalized in root_quarantine_patterns:
                base_pattern = normalized[:-3].rstrip("/") if normalized.endswith("/**") else ""
                self._quarantine.append(
                    (
                        _compile_union_regexes(_expand_leading_double_star(normalized.rstrip("/"))),
                        base_pattern,
                    )
                )
                continue
            if _has_wildcard(normalized):
                wildcard_variants.extend(_expand_wildcard_pattern_candidates(normalized))
                continue
            exact = normalized.strip("/")
            if not exact:
                continue
            if "/" in exact:
                self._exact_paths.append(exact)
            else:
                exact_names.add(exact)

        self._wildcards = _compile_union_regexes(wildcard_variants)
        self._exact_names = frozenset(exact_names)
        self._has_quarantine = bool(self._quarantine)

    def _relative_to_policy_root(self, path: Path) -> Path | None:
        resolved_root = self._resolved_policy_root
        if resolved_root is None:
            return None
        try:
            # Workspace-index entries and admitted filesystem paths are already
            # canonical absolute paths. Avoid a filesystem-touching resolve()
            # for every candidate in warm scans; relative/ambiguous callers
            # still take the defensive resolution path.
            if path.is_absolute() and ".." not in path.parts:
                return path.relative_to(resolved_root)
            resolved_path = (resolved_root / path).resolve()
            return resolved_path.relative_to(resolved_root)
        except (OSError, RuntimeError, ValueError):
            return None

    def matches_relative(
        self,
        relative_path: str,
        *,
        name: str | None = None,
        apply_quarantine: bool = True,
    ) -> bool:
        """Match a canonical policy-root-relative path without filesystem work."""

        path_str = str(relative_path or "").replace("\\", "/").strip("/")
        parts = tuple(part for part in path_str.split("/") if part and part != ".")
        entry_name = str(name or (parts[-1] if parts else ""))
        if private_recovery_path(path_str) or private_recovery_path(entry_name):
            return True
        path_candidates = [
            os.path.normcase(candidate)
            for candidate in (entry_name, path_str, f"{path_str}/" if path_str else path_str)
            if candidate and candidate != "."
        ]
        for regex in self._wildcards:
            for candidate in path_candidates:
                if regex.match(candidate):
                    return True
        if self._exact_names:
            for part in parts:
                if part in self._exact_names:
                    return True
        for exact in self._exact_paths:
            if (
                path_str == exact
                or path_str.startswith(f"{exact}/")
                or path_str.endswith(f"/{exact}")
                or f"/{exact}/" in f"/{path_str}/"
            ):
                return True
        if not self._has_quarantine or not apply_quarantine:
            return False
        for regexes, base_pattern in self._quarantine:
            for regex in regexes:
                for candidate in path_candidates:
                    if regex.match(candidate):
                        return True
            if base_pattern and path_str == base_pattern:
                return True
        return False

    def matches(self, path: Path) -> bool:
        if private_recovery_path(path):
            return True
        policy_relative = self._relative_to_policy_root(path)
        if self._resolved_policy_root is not None:
            if policy_relative is None:
                return False
            match_path = policy_relative
        else:
            match_path = path
        path_str = match_path.as_posix().rstrip("/")
        if path_str == ".":
            path_str = ""
        return self.matches_relative(
            path_str,
            name=match_path.name,
            apply_quarantine=policy_relative is not None,
        )

    def __call__(self, path: Path) -> bool:
        return self.matches(path)


_EXCLUDE_MATCHER_CACHE: dict[tuple[Any, ...], ExcludeMatcher] = {}


def build_exclude_matcher(
    exclude_patterns: list[str],
    policy_root: Path | None = None,
) -> ExcludeMatcher:
    key = (
        tuple(exclude_patterns),
        frozenset(getattr(exclude_patterns, "root_quarantine_patterns", frozenset())),
        str(policy_root) if policy_root is not None else None,
    )
    cached = _EXCLUDE_MATCHER_CACHE.get(key)
    if cached is not None:
        return cached
    matcher = ExcludeMatcher(exclude_patterns, policy_root)
    if len(_EXCLUDE_MATCHER_CACHE) >= _EXCLUDE_MATCHER_CACHE_MAX:
        _EXCLUDE_MATCHER_CACHE.clear()
    _EXCLUDE_MATCHER_CACHE[key] = matcher
    return matcher


def should_exclude(
    path: Path,
    exclude_patterns: list[str],
    *,
    policy_root: Path | None = None,
) -> bool:
    if not exclude_patterns:
        return private_recovery_path(path)
    return build_exclude_matcher(exclude_patterns, policy_root).matches(path)


__all__ = ["ExcludeMatcher", "build_exclude_matcher", "should_exclude"]
