from __future__ import annotations

from pathlib import Path
from typing import Any

from ..contracts.constants import PATH_TOKEN_PATTERNS


def normalize_allowed_paths(paths: list[str] | None) -> list[str]:
    normalized: list[str] = []
    for raw in paths or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            normalized.append(str(Path(raw).expanduser().resolve()))
        except Exception:
            continue

    deduped: list[str] = []
    seen: set[str] = set()
    for item in normalized:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def extract_path_tokens(text: str) -> list[str]:
    if not text:
        return []

    matches: list[str] = []
    for pattern in PATH_TOKEN_PATTERNS:
        for match in pattern.findall(text):
            token = str(match).strip().rstrip(".,;:!?)]}\"'")
            if token:
                matches.append(token)

    deduped: list[str] = []
    seen: set[str] = set()
    for token in matches:
        if token in seen:
            continue
        seen.add(token)
        deduped.append(token)
    return deduped


def is_path_within_allowed(candidate_path: str, allowed_paths: list[str]) -> bool:
    if not allowed_paths:
        return False

    try:
        candidate = Path(candidate_path).expanduser().resolve(strict=False)
    except Exception:
        return False

    for root in allowed_paths:
        try:
            root_path = Path(root).expanduser().resolve(strict=False)
            if hasattr(candidate, "is_relative_to"):
                if candidate.is_relative_to(root_path):
                    return True
                continue
            candidate.relative_to(root_path)
            return True
        except Exception:
            continue
    return False


def resolve_token_to_path(
    *,
    token: str,
    roots: list[str],
    allowed_paths: list[str],
) -> dict[str, Any] | None:
    try:
        path_obj = Path(token).expanduser()
    except Exception:
        return None

    if path_obj.is_absolute():
        resolved = path_obj.resolve(strict=False)
        if not is_path_within_allowed(str(resolved), allowed_paths):
            return None
        return {
            "token": token,
            "resolved_path": str(resolved),
            "exists": bool(resolved.exists()),
            "kind": "absolute",
        }

    for root in roots:
        try:
            candidate = (Path(root) / path_obj).resolve(strict=False)
        except Exception:
            continue
        if not candidate.exists():
            continue
        if not is_path_within_allowed(str(candidate), allowed_paths):
            continue
        return {
            "token": token,
            "resolved_path": str(candidate),
            "exists": True,
            "kind": "relative",
        }

    if not roots:
        return None

    fallback = (Path(roots[0]) / path_obj).resolve(strict=False)
    if not is_path_within_allowed(str(fallback), allowed_paths):
        return None
    return {
        "token": token,
        "resolved_path": str(fallback),
        "exists": bool(fallback.exists()),
        "kind": "relative",
    }


def choose_search_anchor(
    candidates: list[dict[str, Any]],
    active_file_path: str | None,
    allowed_paths: list[str],
) -> str | None:
    for item in candidates:
        resolved = item.get("resolved_path")
        if not resolved:
            continue
        path = Path(resolved)
        if path.exists():
            return str(path if path.is_dir() else path.parent)

    if active_file_path:
        try:
            return str(Path(active_file_path).expanduser().resolve().parent)
        except Exception:
            pass

    if allowed_paths:
        return allowed_paths[0]
    return None


def build_path_hints(
    *,
    user_query: str,
    allowed_paths: list[str],
    viewport_summary: dict[str, Any],
) -> dict[str, Any]:
    raw_tokens = extract_path_tokens(user_query)
    active_file_path = viewport_summary.get("active_file_path")

    roots: list[str] = []
    if active_file_path:
        try:
            roots.append(str(Path(active_file_path).expanduser().resolve().parent))
        except Exception:
            pass
    roots.extend(allowed_paths)

    ordered_roots: list[str] = []
    seen_roots: set[str] = set()
    for root in roots:
        if root in seen_roots:
            continue
        seen_roots.add(root)
        ordered_roots.append(root)

    candidates: list[dict[str, Any]] = []
    for token in raw_tokens[:12]:
        path_info = resolve_token_to_path(token=token, roots=ordered_roots, allowed_paths=allowed_paths)
        if path_info:
            candidates.append(path_info)

    search_anchor = choose_search_anchor(candidates, active_file_path, allowed_paths)
    return {
        "query_path_tokens": raw_tokens[:12],
        "resolved_candidates": candidates[:8],
        "search_anchor": search_anchor,
    }


def build_active_directories(
    *,
    allowed_paths: list[str],
    viewport_summary: dict[str, Any],
    path_hints: dict[str, Any],
) -> dict[str, Any]:
    primary: str | None = None
    primary_source = "none"

    search_anchor = path_hints.get("search_anchor")
    if isinstance(search_anchor, str) and search_anchor.strip():
        candidate = search_anchor.strip()
        if is_path_within_allowed(candidate, allowed_paths):
            primary = candidate
            primary_source = "search_anchor"

    if not primary:
        active_file_path = viewport_summary.get("active_file_path")
        if isinstance(active_file_path, str) and active_file_path.strip():
            try:
                candidate = str(Path(active_file_path).expanduser().resolve().parent)
            except Exception:
                candidate = ""
            if candidate and is_path_within_allowed(candidate, allowed_paths):
                primary = candidate
                primary_source = "active_file"

    if not primary and allowed_paths:
        primary = allowed_paths[0]
        primary_source = "allowed_paths_first"

    ordered_paths: list[str] = []
    seen: set[str] = set()
    if primary:
        ordered_paths.append(primary)
        seen.add(primary)

    for path in allowed_paths:
        if path in seen:
            continue
        seen.add(path)
        ordered_paths.append(path)

    directories: list[dict[str, Any]] = []
    for idx, path in enumerate(ordered_paths):
        directories.append(
            {
                "path": path,
                "role": "primary" if idx == 0 else "secondary",
                "source": primary_source if idx == 0 else "allowed_paths",
                "exists": Path(path).exists(),
            }
        )

    return {
        "primary": primary,
        "primary_source": primary_source,
        "directories": directories,
    }
