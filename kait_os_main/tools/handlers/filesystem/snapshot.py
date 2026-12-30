"""Filesystem workspace snapshot tools."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any

from kait_os_main.core.filesystem import FileService
from kait_os_main.core.filesystem.recovery import RECOVERY_ACTIONS, RecoveryDeniedError, active_recovery

from .contracts import attach_contract_meta, filesystem_public_handler
from .core.errors import FS_NOT_FOUND, FS_VALIDATION_FAILED
from .core.limits import build_limit_guard
from .core.params import coerce_int, coerce_str_list

SNAPSHOT_ROOT_REL = Path(".kait-runtime/fs_snapshots")
VALID_SNAPSHOT_ACTIONS = {"create", "list", "restore", "delete"}


def _snapshot_relative_path(value: Any, *, single_component: bool = False) -> Path:
    """Snapshot identifiers and manifest paths are local, never path capabilities."""
    if not isinstance(value, str) or not value or "\x00" in value or ":" in value:
        raise ValueError("Snapshot path must be a nonempty relative name")
    windows = PureWindowsPath(value)
    parts = value.replace("\\", "/").split("/")
    if windows.drive or windows.root or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Snapshot path must stay inside its root")
    if single_component and len(parts) != 1:
        raise ValueError("snapshot_id must be one local name")
    return Path(*parts)


def _snapshot_child(root: Path, relative: Path) -> Path:
    child = root / relative
    if not child.resolve().is_relative_to(root.resolve()):
        raise ValueError("Snapshot path resolves outside its root")
    return child


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_excluded(path: Path, patterns: list[str]) -> bool:
    path_text = path.as_posix()
    for pattern in patterns:
        normalized = pattern.strip()
        if not normalized:
            continue
        if fnmatch.fnmatch(path.name, normalized) or fnmatch.fnmatch(path_text, normalized):
            return True
    return False


async def _snapshot_root(file_service: FileService, *, action: str) -> Path:
    root = await file_service.resolve_path(
        str(SNAPSHOT_ROOT_REL), default_to_allowed=True, capability='read' if action == 'list' else 'write',
    )
    if action == 'create' and not await file_service.exists(root):
        await file_service.mkdir(root, parents=True, exist_ok=True)
    return root


async def _list_snapshot_ids(file_service: FileService, snapshot_root: Path) -> list[str]:
    if not await file_service.exists(snapshot_root):
        return []

    entries = await file_service.iterdir(snapshot_root)
    ids: list[str] = []
    for entry in entries:
        try:
            if await file_service.is_dir(entry):
                ids.append(entry.name)
        except Exception:
            continue
    return sorted(ids)


def _build_snapshot_guard(params: dict[str, Any], max_files: int):
    return build_limit_guard(
        params,
        tool_name="workspace_snapshot",
        defaults={
            "max_nodes": max_files,
            "max_total_bytes": coerce_int(params.get("max_total_bytes", 200_000_000), 200_000_000, minimum=1),
            "time_budget_ms": 15000,
            "max_results": max_files,
        },
    )


def _snapshot_common_response_kwargs(*, guard, warnings: list[str]) -> dict[str, Any]:
    return {
        "truncated": guard.truncated,
        "limits": guard.limits_payload(),
        "warnings": warnings + guard.warnings,
    }


async def _handle_list_action(
    *,
    file_service: FileService,
    snapshot_root: Path,
    guard,
    warnings: list[str],
) -> dict[str, Any]:
    items = []
    for sid in await _list_snapshot_ids(file_service, snapshot_root):
        manifest_path = snapshot_root / sid / "manifest.json"
        item = {"snapshot_id": sid, "manifest_path": str(manifest_path), "has_manifest": False}
        if await file_service.exists(manifest_path):
            try:
                item["has_manifest"] = True
                manifest = json.loads(await file_service.read_text(manifest_path, encoding="utf-8"))
                item["created_at"] = manifest.get("created_at")
                item["source_path"] = manifest.get("source_path")
                item["file_count"] = manifest.get("file_count")
                item["total_bytes"] = manifest.get("total_bytes")
            except Exception as manifest_error:
                item["warning"] = f"manifest_read_error: {manifest_error}"
        items.append(item)

    return attach_contract_meta(
        {
            "snapshot_root": str(snapshot_root),
            "snapshots": items,
            "count": len(items),
        },
        truncated=False,
        limits=guard.limits_payload(),
        warnings=warnings,
    )


async def _handle_delete_action(
    *,
    file_service: FileService,
    snapshot_root: Path,
    snapshot_id: str | None,
    guard,
    warnings: list[str],
) -> dict[str, Any]:
    if not snapshot_id:
        return {"error": "snapshot_id is required for delete", "error_code": FS_VALIDATION_FAILED}

    target = snapshot_root / str(snapshot_id)
    if not await file_service.exists(target):
        return {"error": f"Snapshot not found: {snapshot_id}", "error_code": FS_NOT_FOUND}

    await file_service.rmtree(target)
    return attach_contract_meta(
        {
            "snapshot_root": str(snapshot_root),
            "snapshot_id": str(snapshot_id),
            "deleted": True,
        },
        truncated=False,
        limits=guard.limits_payload(),
        warnings=warnings,
    )


async def _resolve_source_root(file_service: FileService, target_path: str) -> tuple[Path | None, dict[str, Any] | None]:
    source_root = await file_service.resolve_path(str(target_path), default_to_allowed=True)
    if not await file_service.exists(source_root):
        return None, {"error": f"Path does not exist: {source_root}", "error_code": FS_NOT_FOUND}
    if not await file_service.is_dir(source_root):
        return None, {"error": f"Path is not a directory: {source_root}", "error_code": "FS_NOT_DIR"}
    return source_root, None


async def _copy_snapshot_files(
    *,
    file_service: FileService,
    source_root: Path,
    files_dir: Path,
    include_glob: str,
    exclude_patterns: list[str],
    max_files: int,
    guard,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], int, int]:
    candidates = await file_service.glob(source_root, include_glob, recursive=True)
    file_entries: list[dict[str, Any]] = []
    copied_files = 0
    copied_bytes = 0

    for candidate in sorted(candidates, key=lambda p: str(p)):
        if not guard.can_continue():
            warnings.append("Stopped snapshot creation due to time budget.")
            break

        try:
            if not await file_service.is_file(candidate):
                continue
        except Exception:
            continue

        rel = candidate.relative_to(source_root)
        if _is_excluded(rel, exclude_patterns):
            continue

        if copied_files >= max_files:
            guard.mark_truncated(f"max_files reached ({max_files})")
            warnings.append(f"max_files reached ({max_files}).")
            break

        content = await file_service.read_bytes(candidate)
        file_size = len(content)
        if not guard.try_consume(add_nodes=1, add_bytes=file_size, add_results=1):
            warnings.append("Snapshot size guard reached; partial snapshot returned.")
            break

        destination = files_dir / rel
        await file_service.mkdir(destination.parent, parents=True, exist_ok=True)
        await file_service.write_bytes(destination, content)

        file_entries.append(
            {
                "relative_path": rel.as_posix(),
                "size": file_size,
                "sha256": _sha256_bytes(content),
            }
        )
        copied_files += 1
        copied_bytes += file_size

    return file_entries, copied_files, copied_bytes


async def _handle_create_action(
    *,
    file_service: FileService,
    snapshot_root: Path,
    target_path: str,
    snapshot_id: str | None,
    include_glob: str,
    exclude_patterns: list[str],
    max_files: int,
    guard,
    warnings: list[str],
) -> dict[str, Any]:
    source_root, source_error = await _resolve_source_root(file_service, target_path)
    if source_error:
        return source_error
    assert source_root is not None

    sid = str(snapshot_id or f"snap-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}")
    snapshot_dir = snapshot_root / sid
    files_dir = snapshot_dir / "files"
    if await file_service.exists(snapshot_dir):
        return {"error": f"Snapshot already exists: {sid}", "error_code": FS_VALIDATION_FAILED}

    await file_service.mkdir(files_dir, parents=True, exist_ok=False)
    file_entries, copied_files, copied_bytes = await _copy_snapshot_files(
        file_service=file_service,
        source_root=source_root,
        files_dir=files_dir,
        include_glob=include_glob,
        exclude_patterns=exclude_patterns,
        max_files=max_files,
        guard=guard,
        warnings=warnings,
    )

    manifest = {
        "snapshot_id": sid,
        "created_at": _utc_now_iso(),
        "source_path": str(source_root),
        "include_glob": include_glob,
        "exclude_patterns": exclude_patterns,
        "file_count": copied_files,
        "total_bytes": copied_bytes,
        "truncated": guard.truncated,
        "warnings": warnings + guard.warnings,
        "files": file_entries,
    }
    manifest_path = snapshot_dir / "manifest.json"
    await file_service.write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return attach_contract_meta(
        {
            "snapshot_root": str(snapshot_root),
            "snapshot_id": sid,
            "manifest_path": str(manifest_path),
            "source_path": str(source_root),
            "file_count": copied_files,
            "total_bytes": copied_bytes,
            "truncated": guard.truncated,
        },
        **_snapshot_common_response_kwargs(guard=guard, warnings=warnings),
    )


async def _load_snapshot_manifest(
    *,
    file_service: FileService,
    snapshot_dir: Path,
    snapshot_id: str,
) -> tuple[dict[str, Any] | None, Path, dict[str, Any] | None]:
    manifest_path = snapshot_dir / "manifest.json"
    files_dir = snapshot_dir / "files"
    if not await file_service.exists(manifest_path):
        return None, files_dir, {"error": f"Snapshot manifest not found: {snapshot_id}", "error_code": FS_NOT_FOUND}

    try:
        manifest = json.loads(await file_service.read_text(manifest_path, encoding="utf-8"))
        return manifest, files_dir, None
    except Exception as manifest_error:
        return (
            None,
            files_dir,
            {"error": f"Invalid snapshot manifest: {manifest_error}", "error_code": FS_VALIDATION_FAILED},
        )


async def _restore_files_from_manifest(
    *,
    file_service: FileService,
    files_dir: Path,
    restore_root: Path,
    files: list[dict[str, Any]],
    guard,
    warnings: list[str],
) -> tuple[int, int]:
    restored = 0
    restored_bytes = 0
    for file_entry in files:
        if not guard.can_continue():
            warnings.append("Stopped restore due to time budget.")
            break

        rel_path = file_entry.get("relative_path")
        if not rel_path:
            continue

        relative = _snapshot_relative_path(rel_path)
        src = _snapshot_child(files_dir, relative)
        dst = _snapshot_child(restore_root, relative)
        if not await file_service.exists(src):
            warnings.append(f"Snapshot file missing: {rel_path}")
            continue

        content = await file_service.read_bytes(src)
        if not guard.try_consume(add_nodes=1, add_bytes=len(content), add_results=1):
            warnings.append("Restore exceeded guard limits; partial restore returned.")
            break

        await file_service.mkdir(dst.parent, parents=True, exist_ok=True)
        await file_service.write_bytes(dst, content)
        restored += 1
        restored_bytes += len(content)

    return restored, restored_bytes


async def _handle_restore_action(
    *,
    file_service: FileService,
    snapshot_root: Path,
    snapshot_id: str | None,
    target_path: str,
    guard,
    warnings: list[str],
) -> dict[str, Any]:
    if not snapshot_id:
        return {"error": "snapshot_id is required for restore", "error_code": FS_VALIDATION_FAILED}

    snapshot_dir = snapshot_root / str(snapshot_id)
    manifest, files_dir, manifest_error = await _load_snapshot_manifest(
        file_service=file_service,
        snapshot_dir=snapshot_dir,
        snapshot_id=str(snapshot_id),
    )
    if manifest_error:
        return manifest_error
    restore_root = await file_service.resolve_path(str(target_path), default_to_allowed=True, capability='write')
    # Validate every row before the first write so malformed later entries
    # cannot leave earlier files partially restored.
    try:
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
            raise ValueError("Snapshot manifest must contain a files array")
        for entry in manifest["files"]:
            if not isinstance(entry, dict):
                raise ValueError("Snapshot file entry must be an object")
            relative = _snapshot_relative_path(entry.get("relative_path"))
            _snapshot_child(files_dir, relative)
            _snapshot_child(restore_root, relative)
    except ValueError as exc:
        return {"error": str(exc), "error_code": FS_VALIDATION_FAILED}
    await file_service.mkdir(restore_root, parents=True, exist_ok=True)

    restored, restored_bytes = await _restore_files_from_manifest(
        file_service=file_service,
        files_dir=files_dir,
        restore_root=restore_root,
        files=list(manifest.get("files", [])),
        guard=guard,
        warnings=warnings,
    )

    return attach_contract_meta(
        {
            "snapshot_root": str(snapshot_root),
            "snapshot_id": str(snapshot_id),
            "restore_path": str(restore_root),
            "restored_files": restored,
            "restored_bytes": restored_bytes,
            "truncated": guard.truncated,
        },
        **_snapshot_common_response_kwargs(guard=guard, warnings=warnings),
    )


@filesystem_public_handler()
async def workspace_snapshot(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    """Create/list/restore/delete snapshots under .kait-runtime/fs_snapshots."""
    action = str(params.get("action", "")).strip().lower()
    if action in RECOVERY_ACTIONS:
        grant = active_recovery()
        if grant is None or grant.request.action != action or grant.request.receipt != params.get('snapshot_id'):
            return {'error': 'file_recovery.admission_required', 'error_code': FS_VALIDATION_FAILED}
        try:
            return await grant.execute()
        except RecoveryDeniedError as exc:
            return {'error': str(exc), 'error_code': FS_VALIDATION_FAILED}
    target_path = str(params.get("path", "."))
    snapshot_id = params.get("snapshot_id")
    include_glob = str(params.get("include_glob", "**/*"))
    exclude_patterns = coerce_str_list(
        params.get("exclude_patterns", ["**/.git/**", "**/node_modules/**", "**/venv/**"])
    )
    max_files = coerce_int(params.get("max_files", 5000), 5000, minimum=1, maximum=100000)
    guard = _build_snapshot_guard(params, max_files)

    if action not in VALID_SNAPSHOT_ACTIONS:
        return {
            "error": "action must be one of create|list|restore|delete",
            "error_code": FS_VALIDATION_FAILED,
        }

    try:
        local_id = _snapshot_relative_path(snapshot_id, single_component=True) if snapshot_id is not None else None
    except ValueError as exc:
        return {"error": str(exc), "error_code": FS_VALIDATION_FAILED}
    file_service = FileService.from_context(context)
    snapshot_root = await _snapshot_root(file_service, action=action)
    try:
        if local_id is not None:
            _snapshot_child(snapshot_root, local_id)
    except ValueError as exc:
        return {"error": str(exc), "error_code": FS_VALIDATION_FAILED}
    warnings: list[str] = []

    if action == "list":
        return await _handle_list_action(
            file_service=file_service,
            snapshot_root=snapshot_root,
            guard=guard,
            warnings=warnings,
        )
    if action == "delete":
        return await _handle_delete_action(
            file_service=file_service,
            snapshot_root=snapshot_root,
            snapshot_id=snapshot_id,
            guard=guard,
            warnings=warnings,
        )
    if action == "create":
        return await _handle_create_action(
            file_service=file_service,
            snapshot_root=snapshot_root,
            target_path=target_path,
            snapshot_id=str(snapshot_id) if snapshot_id is not None else None,
            include_glob=include_glob,
            exclude_patterns=exclude_patterns,
            max_files=max_files,
            guard=guard,
            warnings=warnings,
        )
    return await _handle_restore_action(
        file_service=file_service,
        snapshot_root=snapshot_root,
        snapshot_id=str(snapshot_id) if snapshot_id is not None else None,
        target_path=target_path,
        guard=guard,
        warnings=warnings,
    )


__all__ = ["workspace_snapshot"]
