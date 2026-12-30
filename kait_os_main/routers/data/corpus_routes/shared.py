from __future__ import annotations

from typing import Any

from kait_os_main.core.corpus.utils.vfs_paths import (
    ensure_imprint_vfs_metadata,
    fallback_imprint_vfs_path,
    infer_kind_from_imprint_type,
    infer_kind_from_path,
    is_folder_imprint,
    is_tag_imprint,
    normalize_optional_vfs_path,
    parent_vfs_path,
    vfs_path_depth,
)


def _normalize_vfs_path(raw_path: str | None) -> str | None:
    return normalize_optional_vfs_path(raw_path)


def _is_folder_imprint(imprint: Any) -> bool:
    return is_folder_imprint(imprint)


def _infer_kind(imprint: Any, normalized_path: str | None) -> str:
    return infer_kind_from_path(normalized_path, infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None)))


def _is_tag_imprint(imprint: Any) -> bool:
    return is_tag_imprint(imprint)


def _is_visible_corpus_imprint(imprint: Any) -> bool:
    # Hashtags are internal metadata now, not first-class corpus files/nodes.
    return not _is_tag_imprint(imprint)


def _is_visible_corpus_edge(edge: Any) -> bool:
    return str(getattr(edge, "relation_type", "") or "").strip().lower() != "tagged_with"


def _extract_imprint_path(imprint: Any) -> str | None:
    return fallback_imprint_vfs_path(imprint)


def _parent_path(path: str) -> str | None:
    return parent_vfs_path(path)


def _path_depth(path: str | None) -> int:
    return vfs_path_depth(path)


def _ensure_imprint_vfs_metadata(imprint: Any) -> Any:
    return ensure_imprint_vfs_metadata(imprint)
