from __future__ import annotations

import posixpath
import re
from typing import Any

VFS_ROOT_KINDS = {"knowledge", "memory", "other"}
# Keep Unicode letters/numbers so non-ASCII names do not collapse to "untitled".
_INVALID_SEGMENT_CHARS = re.compile(r"[^\w.-]+", re.UNICODE)


def normalize_vfs_path(path: Any) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        return "/"
    if not raw.startswith("/"):
        raw = "/" + raw
    normalized = posixpath.normpath(raw)
    if normalized == ".":
        return "/"
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if normalized.startswith("/.."):
        return "/"
    return normalized


def normalize_optional_vfs_path(path: Any) -> str | None:
    if path is None:
        return None
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        return None
    return normalize_vfs_path(raw)


def path_is_within_root(path: Any, root: Any) -> bool:
    normalized_path = normalize_vfs_path(path)
    normalized_root = normalize_vfs_path(root)
    if normalized_root in {"", "/"}:
        return True
    return normalized_path == normalized_root or normalized_path.startswith(f"{normalized_root}/")


def infer_kind_from_imprint_type(imprint_type: Any) -> str:
    normalized = str(imprint_type or "").strip().lower()
    if normalized in {"memory", "memory_summary"}:
        return "memory"
    if normalized in {"module", "knowledge"}:
        return "knowledge"
    return "other"


def infer_kind_from_path(path: Any, default_kind: Any = "knowledge") -> str:
    normalized_default = str(default_kind or "").strip().lower() or "knowledge"
    if normalized_default not in VFS_ROOT_KINDS:
        normalized_default = "knowledge"

    normalized = normalize_optional_vfs_path(path)
    if not normalized:
        return normalized_default

    parts = [segment for segment in normalized.strip("/").split("/") if segment]
    if parts and parts[0].lower() in VFS_ROOT_KINDS:
        return parts[0].lower()
    return normalized_default


def coerce_vfs_path_with_kind(path: Any, kind: Any) -> str:
    normalized = normalize_vfs_path(path)
    normalized_kind = str(kind or "").strip().lower() or "knowledge"
    if normalized_kind not in VFS_ROOT_KINDS:
        normalized_kind = "knowledge"

    if normalized in {"", "/"}:
        return f"/{normalized_kind}"

    parts = [segment for segment in normalized.strip("/").split("/") if segment]
    if parts and parts[0].lower() in VFS_ROOT_KINDS:
        return normalized

    return normalize_vfs_path(f"/{normalized_kind}{normalized}")


def sanitize_vfs_segment(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "untitled"
    raw = raw.replace("\\", "/").split("/")[-1]
    safe = _INVALID_SEGMENT_CHARS.sub("-", raw).strip("-._")
    return safe or "untitled"


def is_tag_imprint(imprint: Any) -> bool:
    return str(getattr(imprint, "node_type", "") or "").strip().lower() == "tag"


def is_folder_imprint(imprint: Any) -> bool:
    metadata = getattr(imprint, "imprint_metadata", None) or {}
    if isinstance(metadata, dict) and "is_dir" in metadata:
        return bool(metadata.get("is_dir"))
    return str(getattr(imprint, "node_type", "") or "").strip().lower() == "folder"


def join_kind_path(kind: Any, folder: Any, name: Any) -> str:
    normalized_kind = str(kind or "").strip().lower() or "knowledge"
    if normalized_kind not in VFS_ROOT_KINDS:
        normalized_kind = "knowledge"

    clean_folder = normalize_optional_vfs_path(folder)
    clean_folder_text = clean_folder.lstrip("/") if clean_folder else ""
    if clean_folder_text:
        top = clean_folder_text.split("/", 1)[0].lower()
        if top in VFS_ROOT_KINDS:
            base = "/" + clean_folder_text
        else:
            base = f"/{normalized_kind}/{clean_folder_text}"
    else:
        base = f"/{normalized_kind}"

    segment = sanitize_vfs_segment(name)
    return normalize_vfs_path(f"{base}/{segment}")


def resolve_vfs_path_from_imprint(imprint: Any) -> str:
    if is_tag_imprint(imprint):
        return ""
    kind = infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None))
    metadata = getattr(imprint, "imprint_metadata", None) or {}
    if isinstance(metadata, dict):
        for key in ("path", "vfs_path"):
            raw_path = metadata.get(key)
            if isinstance(raw_path, str) and raw_path.strip():
                return coerce_vfs_path_with_kind(raw_path, kind)

    folder = metadata.get("folder") if isinstance(metadata, dict) else None
    return join_kind_path(kind, folder, getattr(imprint, "name", "untitled"))


def resolve_vfs_path_from_search_result(result: dict[str, Any]) -> str:
    if str(result.get("node_type", "") or "").strip().lower() == "tag":
        return ""
    kind = infer_kind_from_imprint_type(result.get("imprint_type"))
    for key in ("path", "vfs_path"):
        raw_path = result.get(key)
        if isinstance(raw_path, str) and raw_path.strip():
            return coerce_vfs_path_with_kind(raw_path, kind)

    folder = result.get("folder")
    name = result.get("name") or result.get("imprint_id") or "untitled"
    return join_kind_path(kind, folder, name)


def parent_vfs_path(path: Any) -> str | None:
    normalized = normalize_optional_vfs_path(path)
    if not normalized:
        return None
    parts = [part for part in normalized.strip("/").split("/") if part]
    if len(parts) <= 1:
        return None
    return "/" + "/".join(parts[:-1])


def vfs_path_depth(path: Any) -> int:
    normalized = normalize_optional_vfs_path(path)
    if not normalized:
        return 0
    return len([part for part in normalized.strip("/").split("/") if part])


def ensure_imprint_vfs_metadata(imprint: Any) -> Any:
    path = fallback_imprint_vfs_path(imprint)
    if not path:
        return imprint

    metadata = getattr(imprint, "imprint_metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
        setattr(imprint, "imprint_metadata", metadata)

    metadata["path"] = path
    kind = infer_kind_from_path(path, infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None)))
    metadata["folder"] = parent_vfs_path(path) or f"/{kind}"
    metadata["is_dir"] = is_folder_imprint(imprint)
    return imprint


def fallback_imprint_vfs_path(imprint: Any) -> str | None:
    if is_tag_imprint(imprint):
        return None

    kind = infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None))
    metadata = getattr(imprint, "imprint_metadata", None) or {}
    if isinstance(metadata, dict):
        for key in ("path", "vfs_path"):
            raw_path = metadata.get(key)
            if isinstance(raw_path, str) and raw_path.strip():
                return coerce_vfs_path_with_kind(raw_path, kind)

        folder = metadata.get("folder")
        name = getattr(imprint, "name", None)
        if isinstance(folder, str) and folder.strip() and name:
            normalized_folder = coerce_vfs_path_with_kind(folder, kind)
            return normalize_vfs_path(f"{normalized_folder.rstrip('/')}/{name}")

    name = getattr(imprint, "name", None) or "untitled"
    return normalize_vfs_path(f"/{kind}/{name}")


def repair_imprint_vfs_metadata_from_structure(imprints: list[Any], edges: list[Any]) -> None:
    by_id = {
        getattr(imprint, "imprint_id", None): imprint
        for imprint in imprints
        if getattr(imprint, "imprint_id", None) is not None
    }
    parents_by_child: dict[Any, list[Any]] = {}
    for edge in edges:
        if str(getattr(edge, "relation_type", "") or "").strip().lower() != "part_of":
            continue
        child_id = getattr(edge, "source_id", None)
        parent_id = getattr(edge, "target_id", None)
        if child_id is None or parent_id is None:
            continue
        parents_by_child.setdefault(child_id, []).append(parent_id)

    cache: dict[Any, str | None] = {}
    visiting: set[Any] = set()

    def _pick_parent(imprint: Any, candidate_ids: list[Any]) -> Any | None:
        candidates = [by_id[parent_id] for parent_id in candidate_ids if parent_id in by_id and is_folder_imprint(by_id[parent_id])]
        if not candidates:
            return None

        metadata = getattr(imprint, "imprint_metadata", None) or {}
        current_path = normalize_vfs_path(metadata.get("path")) if isinstance(metadata, dict) and metadata.get("path") else None
        current_folder = normalize_vfs_path(metadata.get("folder")) if isinstance(metadata, dict) and metadata.get("folder") else None

        scored: list[tuple[int, int, str, Any]] = []
        for candidate in candidates:
            candidate_path = _resolve(candidate)
            if not candidate_path:
                continue
            score = 0
            if current_folder and current_folder == candidate_path:
                score += 3
            if current_path and current_path.startswith(f"{candidate_path}/"):
                score += 2
            depth = candidate_path.count("/")
            scored.append((-score, -depth, candidate_path, candidate))

        if not scored:
            return candidates[0]
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return scored[0][3]

    def _resolve(imprint: Any) -> str | None:
        imprint_id = getattr(imprint, "imprint_id", None)
        if imprint_id in cache:
            return cache[imprint_id]
        if imprint_id in visiting:
            return fallback_imprint_vfs_path(imprint)
        if is_tag_imprint(imprint):
            cache[imprint_id] = None
            return None

        visiting.add(imprint_id)
        try:
            parent = _pick_parent(imprint, parents_by_child.get(imprint_id, []))
            if parent is not None:
                parent_path = _resolve(parent)
                metadata = getattr(imprint, "imprint_metadata", None) or {}
                explicit_path = None
                explicit_folder = None
                if isinstance(metadata, dict):
                    if any(
                        isinstance(metadata.get(key), str) and metadata.get(key).strip()
                        for key in ("path", "vfs_path")
                    ):
                        explicit_path = fallback_imprint_vfs_path(imprint)
                    explicit_folder = normalize_optional_vfs_path(metadata.get("folder"))

                # A coherent explicit locator is durable identity even when the
                # user-facing folder name differs from its path segment.  Structural
                # repair is a fallback for missing/stale paths; it must not synthesize
                # a new path (and therefore a new optimistic-concurrency version)
                # solely from display names.
                declared_parent = explicit_folder or parent_vfs_path(explicit_path)
                if parent_path and explicit_path and declared_parent == parent_path:
                    cache[imprint_id] = explicit_path
                    return explicit_path

                name = str(getattr(imprint, "name", "") or "").strip()
                if parent_path and name:
                    resolved = normalize_vfs_path(f"{parent_path}/{name}")
                    cache[imprint_id] = resolved
                    return resolved

            resolved = fallback_imprint_vfs_path(imprint)
            cache[imprint_id] = resolved
            return resolved
        finally:
            visiting.discard(imprint_id)

    for imprint in imprints:
        if is_tag_imprint(imprint):
            continue
        path = _resolve(imprint)
        if not path:
            continue
        metadata = getattr(imprint, "imprint_metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
            setattr(imprint, "imprint_metadata", metadata)
        metadata["path"] = path
        folder = posixpath.dirname(path)
        if folder in {"", "."}:
            folder = f"/{infer_kind_from_imprint_type(getattr(imprint, 'imprint_type', None))}"
        metadata["folder"] = normalize_vfs_path(folder)
        metadata["is_dir"] = is_folder_imprint(imprint)
