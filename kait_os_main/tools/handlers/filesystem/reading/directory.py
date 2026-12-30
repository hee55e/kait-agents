"""Filesystem reading: directory-centric handlers."""

from __future__ import annotations

import fnmatch
import logging
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from kait_os_main.core.filesystem import FileService, build_exclude_matcher
from kait_os_main.core.runtime import service_ports

from ..core.base import _guess_mime_type
from ..contracts import attach_contract_meta_with_guard, filesystem_public_handler
from ..core.access import attach_mount_origin, resolve_accessible_path
from ..core.errors import FS_INTERNAL_ERROR, FS_VALIDATION_FAILED
from ..core.limits import build_limit_guard
from ..core.params import coerce_bool
from ..core.size_fields import apply_size_fields
from .common import normalize_exclude_patterns

logger = logging.getLogger(__name__)


def _normalize_pagination(params: dict[str, Any]) -> tuple[int | None, int, int]:
    limit = params.get("limit")
    offset = params.get("offset", 0)
    page = params.get("page")
    page_size = params.get("page_size", 50)

    try:
        offset = int(offset)
    except Exception:
        offset = 0
    try:
        if limit is not None:
            limit = int(limit)
    except Exception:
        limit = None
    try:
        page_size = int(page_size)
    except Exception:
        page_size = 50

    if page is not None:
        page = max(1, int(page))  # 1-based
        limit = page_size
        offset = (page - 1) * page_size
    elif offset > 0 and limit is None:
        # offset supplied without limit/page → use page_size as implicit limit
        # so that offset is not silently ignored.
        limit = page_size

    return limit, offset, page_size



def _normalize_listing_pattern(pattern: str | None) -> str | None:
    if pattern is None:
        return None
    normalized = str(pattern).strip()
    if not normalized or normalized == "*":
        return None
    return normalized


def _matches_listing_pattern(item: Path, *, base_path: Path, pattern: str | None) -> bool:
    if not pattern:
        return True
    if fnmatch.fnmatch(item.name, pattern):
        return True
    try:
        relative = item.relative_to(base_path).as_posix()
    except Exception:
        relative = item.as_posix()
    return fnmatch.fnmatch(relative, pattern)


async def _build_directory_item(fs, *, item: Path, base_path: Path, recursive: bool) -> tuple[dict[str, Any], bool, int]:
    is_dir = await fs.is_dir(item)
    stat = await fs.stat(item)
    is_file = not is_dir
    if recursive:
        try:
            display_name = item.relative_to(base_path).as_posix()
        except Exception:
            display_name = item.name or str(item)
    else:
        display_name = item.name

    entry = {
        "name": display_name,
        "type": "directory" if is_dir else "file",
        "modified": datetime.fromtimestamp(stat["mtime"]).isoformat(),
        "_mtime": stat["mtime"],
    }
    file_size = int(stat["size"]) if is_file else 0
    if is_file:
        apply_size_fields(
            entry,
            on_disk_bytes=file_size,
            normalized_utf8_bytes=file_size,
        )
    return entry, is_dir, file_size


def _sort_directory_items(
    items: list[dict[str, Any]],
    *,
    sort_by: str,
    sort_order: str,
    group_directories: bool,
) -> list[dict[str, Any]]:
    reverse = str(sort_order).lower() == "desc"

    def sort_value(entry: dict[str, Any]) -> Any:
        if sort_by == "size":
            return entry.get("size_bytes_on_disk", entry.get("size", 0))
        if sort_by == "modified":
            return entry.get("_mtime", 0)
        return entry.get("name", "")

    if group_directories:
        dirs = [i for i in items if i.get("type") == "directory"]
        files = [i for i in items if i.get("type") != "directory"]
        sorted_items = sorted(dirs, key=sort_value, reverse=reverse) + sorted(files, key=sort_value, reverse=reverse)
    else:
        sorted_items = sorted(items, key=sort_value, reverse=reverse)

    for item in sorted_items:
        item.pop("_mtime", None)
    return sorted_items


def _estimate_entry_bytes(entry: dict[str, Any]) -> int:
    return len(str(entry).encode("utf-8", errors="ignore"))


async def _collect_directory_listing(
    fs,
    *,
    base_path: Path,
    recursive: bool,
    max_depth: int | None,
    include_hidden: bool,
    pattern: str | None,
    filter_type: str,
    is_excluded,
    guard,
) -> tuple[list[dict[str, Any]], int, int, int, int]:
    items: list[dict[str, Any]] = []
    file_count = 0
    directory_count = 0
    total_size = 0
    stat_error_count = 0
    warning_cap = 5
    dirs_to_visit = deque([(base_path, 0)])

    while dirs_to_visit and guard.can_continue() and not guard.truncated:
        current_dir, current_depth = dirs_to_visit.popleft()
        try:
            entries = await fs.iterdir(current_dir)
        except PermissionError:
            continue
        except Exception as exc:
            logger.debug("Could not list directory %s: %s", current_dir, exc)
            continue

        for item in sorted(entries, key=lambda p: p.name):
            if guard.truncated:
                break
            if not guard.can_continue():
                break
            if not include_hidden and item.name.startswith("."):
                continue
            if is_excluded(item):
                continue
            if not guard.try_consume(add_nodes=1):
                break

            try:
                entry, is_dir, file_size = await _build_directory_item(fs, item=item, base_path=base_path, recursive=recursive)
            except Exception as exc:
                stat_error_count += 1
                if stat_error_count <= warning_cap:
                    logger.warning("Could not stat %s: %s", item, exc)
                elif stat_error_count == warning_cap + 1:
                    logger.warning("Additional stat errors suppressed for list_directory.")
                continue

            if recursive and is_dir and (max_depth is None or current_depth + 1 < max_depth):
                dirs_to_visit.append((item, current_depth + 1))

            if not _matches_listing_pattern(item, base_path=base_path, pattern=pattern):
                continue
            if filter_type == "files" and is_dir:
                continue
            if filter_type == "directories" and not is_dir:
                continue

            if not guard.try_consume(add_results=1, add_bytes=_estimate_entry_bytes(entry)):
                break

            if is_dir:
                directory_count += 1
            else:
                file_count += 1
                total_size += file_size
            items.append(entry)

        if not recursive:
            break

    return items, file_count, directory_count, total_size, stat_error_count


@filesystem_public_handler(default_view="compact")
async def list_directory(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """디렉토리 내용 나열 (사용자별 권한, 페이지네이션 지원)."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path", ".")
    requested_path = str(path)
    recursive = params.get("recursive", False)
    max_depth = None
    if recursive and params.get("max_depth") is not None:
        try:
            max_depth = max(1, int(params.get("max_depth")))
        except (TypeError, ValueError):
            max_depth = None
    include_hidden = coerce_bool(params.get("include_hidden", False), False)
    pattern = _normalize_listing_pattern(params.get("pattern"))
    filter_type = params.get("filter_type", "all")
    sort_by = params.get("sort_by", "name")
    sort_order = params.get("sort_order", "asc")
    group_directories = params.get("group_directories", True)
    exclude_patterns = normalize_exclude_patterns(params.get("exclude_patterns", []))
    limit, offset, _ = _normalize_pagination(params)
    expected_results = max(200, offset + (limit if limit is not None else 200))
    guard_defaults = {
        "max_nodes": max(3000, expected_results * (10 if recursive else 3)),
        "max_total_bytes": 8 * 1024 * 1024,
        "time_budget_ms": 1800 if recursive else 3000,
        "max_results": max(1500, expected_results * (4 if recursive else 2)),
    }
    guard = build_limit_guard(params, tool_name="list_directory", defaults=guard_defaults)
    is_excluded = build_exclude_matcher(exclude_patterns) if exclude_patterns else lambda _target: False

    try:
        path, path_error = await resolve_accessible_path(
            file_service,
            path,
            require_exists=True,
            require_dir=True,
        )
        if path_error:
            return path_error
        assert path is not None
        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")

        items, file_count, directory_count, total_size, stat_error_count = await _collect_directory_listing(
            fs,
            base_path=path,
            recursive=recursive,
            max_depth=max_depth,
            include_hidden=include_hidden,
            pattern=pattern,
            filter_type=str(filter_type),
            is_excluded=is_excluded,
            guard=guard,
        )

        sorted_items = _sort_directory_items(
            items,
            sort_by=str(sort_by),
            sort_order=str(sort_order),
            group_directories=bool(group_directories),
        )
        total_count = len(sorted_items)

        if limit is not None:
            paginated_items = sorted_items[offset : offset + limit]
            has_more = (offset + limit) < total_count
        else:
            paginated_items = sorted_items
            has_more = False

        warnings = list(guard.warnings)
        if stat_error_count > 0:
            warnings.append(f"Skipped {stat_error_count} entries due to stat/read errors.")
        if guard.truncated and not any("Partial result returned" in warning for warning in warnings):
            warnings.append("Listing exceeded active guard limits; partial result returned.")

        result = {
            "path": str(path),
            "items": paginated_items,
            "total_count": total_count,
            "returned_count": len(paginated_items),
            "file_count": file_count,
            "directory_count": directory_count,
            "total_size": total_size,
            "total_size_bytes_on_disk": total_size,
            "truncated": guard.truncated,
        }

        if limit is not None:
            pagination = {
                "offset": offset,
                "limit": limit,
                "has_more": has_more,
                "page": (offset // limit) + 1 if limit > 0 else 1,
                "total_pages": (total_count + limit - 1) // limit if limit > 0 else 1,
            }
            if has_more:
                pagination["next_cursor"] = offset + len(paginated_items)
            if offset > 0:
                pagination["previous_cursor"] = max(0, offset - limit)
            if guard.truncated:
                pagination["listing_may_be_incomplete"] = True
            result["pagination"] = pagination
        return attach_mount_origin(
            attach_contract_meta_with_guard(
                result,
                guard=guard,
                warnings=warnings,
                include_guard_warnings=False,
            ),
            mount_origin,
        )
    except Exception as e:
        logger.error("Error listing directory: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


@filesystem_public_handler()
async def get_file_info(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """파일 정보 조회."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path")
    requested_path = str(path) if path else ""

    if not path:
        return {
            "error": "Path is required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"field": "path", "expected": "non-empty string"},
        }

    try:
        path, path_error = await resolve_accessible_path(
            file_service,
            path,
            require_exists=True,
        )
        if path_error:
            return path_error
        assert path is not None
        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")

        stat = await fs.stat(path)
        is_dir = await fs.is_dir(path)
        is_file = await fs.is_file(path)
        is_symlink = await fs.is_symlink(path)

        info = {
            "path": str(path),
            "name": path.name,
            "type": "directory" if is_dir else "file",
            "created": datetime.fromtimestamp(stat["ctime"]).isoformat(),
            "modified": datetime.fromtimestamp(stat["mtime"]).isoformat(),
            "accessed": datetime.fromtimestamp(stat["atime"]).isoformat(),
            "permissions": oct(stat["mode"])[-3:],
            "is_symlink": is_symlink,
            "is_hidden": path.name.startswith("."),
        }
        apply_size_fields(
            info,
            on_disk_bytes=int(stat["size"]),
            normalized_utf8_bytes=int(stat["size"]),
        )
        if is_file:
            info["extension"] = path.suffix
            info["mime_type"] = _guess_mime_type(path)
        return attach_mount_origin(info, mount_origin)
    except Exception as e:
        logger.error("Error getting file info: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


@filesystem_public_handler(default_view="compact")
async def list_allowed_directories(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """허용된 디렉토리 목록 반환 (사용자별)."""
    _ = params
    file_service = FileService.from_context(context)
    fs = file_service.fs

    try:
        fs_config = await service_ports.load_filesystem_config(context or {})
        if bool(getattr(fs_config, "unrestricted", False)):
            return {
                "directories": [],
                "unrestricted": True,
                "message": "Path restrictions are disabled. All directories are accessible.",
            }

        allowed_dirs = await fs.allowed_directories()
        directories: list[dict[str, Any]] = []
        for dir_path in allowed_dirs:
            try:
                p = Path(dir_path).resolve()
            except Exception:
                continue

            try:
                exists = await fs.exists(p)
            except Exception:
                exists = False

            directories.append({"path": str(p), "name": p.name or dir_path, "exists": exists})

        return {"directories": directories, "message": "These directories and their subdirectories are accessible"}
    except Exception as e:
        logger.error("Error listing allowed directories: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


async def _build_tree_node(
    fs,
    *,
    dir_path: Path,
    current_depth: int,
    max_depth: int,
    include_hidden: bool,
    is_excluded,
    guard,
    stats: dict[str, int],
) -> dict[str, Any] | None:
    if not guard.try_consume(add_nodes=1, add_results=1):
        return None

    is_dir = await fs.is_dir(dir_path)
    size = 0
    if not is_dir:
        try:
            size = int((await fs.stat(dir_path))["size"])
        except Exception:
            size = 0

    if is_dir:
        stats["total_directories"] += 1
    else:
        stats["total_files"] += 1
        stats["total_size"] += size
        if not guard.try_consume(add_bytes=max(0, size)):
            return None

    tree = {
        "name": dir_path.name or str(dir_path),
        "type": "directory" if is_dir else "file",
        "path": str(dir_path),
        "size": size,
    }
    if not is_dir:
        return tree
    if current_depth >= max_depth:
        tree["children"] = []
        return tree

    children = []
    try:
        entries = await fs.iterdir(dir_path)
        for item in sorted(entries, key=lambda p: p.name):
            if not guard.can_continue():
                break
            if not include_hidden and item.name.startswith("."):
                continue
            if is_excluded(item):
                continue
            child = await _build_tree_node(
                fs,
                dir_path=item,
                current_depth=current_depth + 1,
                max_depth=max_depth,
                include_hidden=include_hidden,
                is_excluded=is_excluded,
                guard=guard,
                stats=stats,
            )
            if child:
                children.append(child)
    except PermissionError:
        pass

    tree["children"] = children
    return tree


def _fallback_tree(path: Path) -> dict[str, Any]:
    return {
        "name": path.name or str(path),
        "type": "directory",
        "path": str(path),
        "size": 0,
        "children": [],
    }


@filesystem_public_handler(default_view="compact")
async def directory_tree(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """디렉토리 트리 구조 반환."""
    file_service = FileService.from_context(context)
    fs = file_service.fs
    path = params.get("path", ".")
    requested_path = str(path)
    max_depth = params.get("max_depth", 3)
    include_hidden = coerce_bool(params.get("include_hidden", False), False)
    exclude_patterns = normalize_exclude_patterns(params.get("exclude_patterns", []))
    guard = build_limit_guard(params, tool_name="directory_tree")

    try:
        max_depth = max(1, int(max_depth))
    except Exception:
        max_depth = 3

    try:
        path, path_error = await resolve_accessible_path(
            file_service,
            path,
            require_exists=True,
        )
        if path_error:
            return path_error
        assert path is not None

        stats = {"total_files": 0, "total_directories": 0, "total_size": 0}
        is_excluded = build_exclude_matcher(exclude_patterns)
        tree = await _build_tree_node(
            fs,
            dir_path=path,
            current_depth=0,
            max_depth=max_depth,
            include_hidden=include_hidden,
            is_excluded=is_excluded,
            guard=guard,
            stats=stats,
        )

        warnings = list(guard.warnings)
        if tree is None:
            tree = _fallback_tree(path)
            warnings.append("No tree node returned due to active limits.")

        mount_origin = await file_service.resolve_mount_metadata(requested_path, capability="read")
        return attach_mount_origin(
            attach_contract_meta_with_guard(
                {"tree": tree, "stats": stats, "truncated": guard.truncated},
                guard=guard,
                warnings=warnings,
                include_guard_warnings=False,
            ),
            mount_origin,
        )
    except Exception as e:
        logger.error("Error building directory tree: %s", e)
        return {"error": str(e), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "directory_tree",
    "get_file_info",
    "list_allowed_directories",
    "list_directory",
]
