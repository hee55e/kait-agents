"""Helpers for locating UTCP assets without relying on folder-name superstition."""

from __future__ import annotations

import json
from pathlib import Path
from functools import lru_cache
from typing import Any


def get_utcp_categories_root(*, package_root: Path | None = None) -> Path:
    base = package_root or Path(__file__).resolve().parents[1]
    return base / "utcp" / "categories"


def normalize_utcp_category_key(value: Any) -> str:
    return str(value or "").strip().replace("\\", "/").strip("/")


def iter_utcp_tool_manifests(*, categories_root: Path | None = None) -> list[Path]:
    root = categories_root or get_utcp_categories_root()
    if not root.exists():
        return []
    return sorted(path for path in root.rglob("*.json") if path.name != "category.json")


def find_utcp_tool_manifest(tool_name: str, *, categories_root: Path | None = None) -> Path | None:
    requested = str(tool_name or "").strip()
    if not requested:
        return None

    for manifest_path in iter_utcp_tool_manifests(categories_root=categories_root):
        manifest = _load_json(manifest_path)
        if isinstance(manifest, dict) and str(manifest.get("name") or "").strip() == requested:
            return manifest_path
    return None


@lru_cache(maxsize=128)
def get_utcp_input_default(tool_name: str, field_name: str, *, auth_mode: str | None = None) -> Any:
    """Read an explicitly requested default from its declarative manual owner.

    This is not generic default insertion. Callers opt in only for defaults
    that their execution contract already admits. Missing contracts fail closed.
    """
    manifest_path = find_utcp_tool_manifest(tool_name)
    if manifest_path is None:
        raise ValueError(f"Missing UTCP manifest: {tool_name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    field = manifest["inputs"]["properties"][field_name]
    return field.get("default_by_auth_mode", {}).get(auth_mode, field["default"])


def find_utcp_category_dir_for_tool(tool_name: str, *, categories_root: Path | None = None) -> Path | None:
    root = categories_root or get_utcp_categories_root()
    manifest_path = find_utcp_tool_manifest(tool_name, categories_root=root)
    if manifest_path is None:
        return None

    for parent in manifest_path.parents:
        category_json = parent / "category.json"
        if category_json.exists():
            return parent
        if parent == root:
            break
    return None


def resolve_utcp_category_dir(category: str, *, categories_root: Path | None = None) -> Path | None:
    requested = normalize_utcp_category_key(category)
    if not requested:
        return None

    root = categories_root or get_utcp_categories_root()
    direct = root / requested
    if direct.exists():
        return direct

    for category_json in sorted(root.rglob("category.json")):
        parent = category_json.parent
        try:
            relative_key = normalize_utcp_category_key(parent.relative_to(root).as_posix())
        except ValueError:
            continue
        if relative_key == requested:
            return parent

        manifest = _load_json(category_json)
        manifest_name = normalize_utcp_category_key(manifest.get("name")) if isinstance(manifest, dict) else ""
        if manifest_name == requested:
            return parent

    return None


def resolve_utcp_manifest_path(
    path_or_name: str | Path,
    *,
    repo_root: Path | None = None,
    categories_root: Path | None = None,
) -> Path | None:
    candidate = Path(path_or_name)
    if candidate.is_absolute() and candidate.exists():
        return candidate

    resolved_repo_root = repo_root or Path(__file__).resolve().parents[2]
    repo_candidate = (resolved_repo_root / candidate).resolve()
    if repo_candidate.exists():
        return repo_candidate

    if candidate.suffix.lower() == ".json":
        return find_utcp_tool_manifest(candidate.stem, categories_root=categories_root)
    return None


def resolve_utcp_repo_relative_manifest(
    path_or_name: str | Path,
    *,
    repo_root: Path | None = None,
    categories_root: Path | None = None,
) -> str | None:
    resolved_repo_root = repo_root or Path(__file__).resolve().parents[2]
    manifest_path = resolve_utcp_manifest_path(
        path_or_name,
        repo_root=resolved_repo_root,
        categories_root=categories_root,
    )
    if manifest_path is None:
        return None
    return manifest_path.resolve().relative_to(resolved_repo_root.resolve()).as_posix()


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return None
    if isinstance(data, dict):
        return data
    return None


__all__ = [
    "find_utcp_category_dir_for_tool",
    "find_utcp_tool_manifest",
    "get_utcp_categories_root",
    "iter_utcp_tool_manifests",
    "normalize_utcp_category_key",
    "resolve_utcp_category_dir",
    "resolve_utcp_manifest_path",
    "resolve_utcp_repo_relative_manifest",
]
