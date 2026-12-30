from __future__ import annotations

from pathlib import Path
import uuid
from typing import Any

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.filesystem import FileService

from kait_os_main.core.interfaces.filesystem import AtomicWriteUnsupportedError

from .analyze import build_basic_analysis
from .contracts import (
    ANALYSIS_PROFILE_BASIC,
    ANALYSIS_PROFILE_NONE,
    DEFAULT_ASSET_IMPORT_SUBDIR,
    PERSIST_MODE_REFERENCE_ONLY,
    PERSIST_MODE_WORKSPACE_COPY,
    AssetContractError,
    ResolvedAssetSource,
    canonical_sha256,
    ensure_analysis_profile,
    ensure_persist_mode,
    extension_from_mime_type,
)
from .source_resolver import resolve_source


def _validate_public_workspace_dir(workspace_dir: str) -> None:
    raw_dir = str(workspace_dir or "").strip().replace("\\", "/")
    parts = [part for part in raw_dir.strip("/").split("/") if part]
    if "." in parts or ".." in parts:
        raise AssetContractError(
            "destination.workspace_dir contains invalid traversal segment",
            error_code="invalid_destination",
            detail={"workspace_dir": workspace_dir},
        )


def _public_materialized_path(*, workspace_dir: str, filename: str) -> str:
    raw_dir = str(workspace_dir or "").strip().replace("\\", "/")
    absolute_prefix = "//" if raw_dir.startswith("//") else "/" if raw_dir.startswith("/") else ""
    normalized_dir = raw_dir.strip("/")
    parts = [part for part in normalized_dir.split("/") if part]
    _validate_public_workspace_dir(workspace_dir)
    parts.append(filename)
    return absolute_prefix + "/".join(parts)


def _is_absolute_destination_path(workspace_dir: str) -> bool:
    """True when the caller named an absolute location instead of a managed one."""
    raw = str(workspace_dir or "").strip().replace("\\", "/")
    if raw.startswith("/"):
        return True
    return Path(raw).is_absolute()


def _files_dir_dir(workspace_dir: str) -> Path:
    """Build a KAIT-managed directory under the app-owned files root."""
    normalized = str(workspace_dir or "").strip().replace("\\", "/").strip("/")
    parts = [part for part in normalized.split("/") if part]
    return CoreConfig.FILES_DIR.joinpath(*parts) if parts else Path(CoreConfig.FILES_DIR)


async def _resolve_materialize_destination_dir(
    *,
    workspace_dir: str,
    file_service: FileService,
) -> Path:
    """Pick the owner of a materialize destination from the caller's own input.

    Relative destinations are KAIT-managed storage: they resolve under
    CoreConfig.FILES_DIR deterministically, so the same call lands in the same
    place on every install regardless of which user directories happen to be
    allowed, and the result always carries a /files canonical_url.

    Absolute destinations are a location the caller explicitly chose, so the
    user's filesystem ACL decides whether that location is admissible. The ACL
    is an access gate for user-chosen paths, never the owner of a default.
    """
    if _is_absolute_destination_path(workspace_dir):
        return await file_service.resolve_path(workspace_dir)

    return _files_dir_dir(workspace_dir)


def _workspace_relative_path(*, workspace_dir: str, filename: str) -> str:
    """Build the relative path used for KAIT-managed FILES_DIR copies."""
    normalized_dir = str(workspace_dir or "").strip().replace("\\", "/").strip("/")
    parts = [part for part in normalized_dir.split("/") if part]
    if "." in parts or ".." in parts:
        raise AssetContractError(
            "destination.workspace_dir contains invalid traversal segment",
            error_code="invalid_destination",
            detail={"workspace_dir": workspace_dir},
        )
    parts.append(filename)
    return "/".join(parts)


def _normalize_filename(filename: str | None) -> str | None:
    if filename is None:
        return None

    normalized = str(filename).strip().replace("\\", "/")
    if not normalized:
        return None
    if normalized in {".", ".."} or "/" in normalized:
        raise AssetContractError(
            "destination.filename must be a plain filename",
            error_code="invalid_destination",
            detail={"filename": filename},
        )
    return normalized


def _default_materialized_filename(resolved: ResolvedAssetSource) -> str:
    filename = str(resolved.filename or "").strip()
    if filename:
        return Path(filename).name
    extension = extension_from_mime_type(resolved.mime_type, asset_kind=resolved.asset_kind)
    return f"asset-{uuid.uuid4().hex}{extension}"


def _content_hash_suffix(content_hash: str | None, *, length: int = 12) -> str:
    normalized = str(content_hash or "").strip()
    if ":" in normalized:
        normalized = normalized.split(":", 1)[1]
    normalized = normalized or uuid.uuid4().hex
    return normalized[:length]


def _hash_suffixed_filename(filename: str, resolved: ResolvedAssetSource) -> str:
    normalized = Path(filename)
    suffix = normalized.suffix or extension_from_mime_type(resolved.mime_type, asset_kind=resolved.asset_kind)
    stem = normalized.stem or "asset"
    return f"{stem}-{_content_hash_suffix(resolved.content_hash)}{suffix}"


def _build_materialized_asset(
    *,
    source: ResolvedAssetSource,
    target_path: Path,
) -> ResolvedAssetSource:
    canonical_url: str | None = None
    source_key: str | None = None

    try:
        relative_to_files = target_path.resolve().relative_to(CoreConfig.FILES_DIR.resolve())
        source_key = "/".join(relative_to_files.parts)
        canonical_url = f"/files/{source_key}"
    except Exception:
        canonical_url = None
        source_key = None

    return ResolvedAssetSource(
        source_kind=source.source_kind,
        source_value=source.source_value,
        asset_kind=source.asset_kind,
        reference_kind="workspace_file",
        payload_bytes=source.payload_bytes,
        mime_type=source.mime_type,
        filename=target_path.name,
        byte_size=source.byte_size,
        content_hash=source.content_hash,
        canonical_url=canonical_url,
        resolved_source=str(target_path),
        source_key=source_key,
        local_path=str(target_path),
        workspace_path=str(target_path),
        asset_id=source.asset_id,
        metadata=dict(source.metadata),
    )


async def _admit_atomic_asset_write(
    *,
    file_service: FileService,
    destination_path: Path,
    overwrite: bool,
    public_destination: str | None = None,
) -> Path:
    try:
        return await file_service.admit_atomic_write(destination_path, overwrite=overwrite)
    except AtomicWriteUnsupportedError as exc:
        raise AssetContractError(
            "Destination filesystem cannot guarantee an atomic asset commit",
            error_code="atomic_commit_unsupported",
            detail={
                "destination": public_destination or destination_path.name,
                "overwrite": overwrite,
            },
            status_code=409,
        ) from exc


async def _write_resolved_asset_to_target(
    resolved: ResolvedAssetSource,
    *,
    destination_path: Path,
    overwrite: bool = False,
    context: dict[str, Any] | None = None,
    public_destination: str | None = None,
    atomic_preflight_complete: bool = False,
) -> tuple[ResolvedAssetSource, bool]:
    file_service = FileService.from_context(context)
    destination_exists = await file_service.exists(destination_path)
    if destination_exists:
        if await file_service.is_dir(destination_path):
            raise AssetContractError(
                "Destination is a directory",
                error_code="invalid_destination",
                detail={"destination": public_destination or destination_path.name},
            )
        if not overwrite:
            raise AssetContractError(
                "Destination already exists",
                error_code="destination_exists",
                detail={"destination": public_destination or destination_path.name, "overwrite": False},
            )

    await file_service.mkdir(destination_path.parent, parents=True, exist_ok=True)
    if not atomic_preflight_complete:
        await _admit_atomic_asset_write(
            file_service=file_service,
            destination_path=destination_path,
            overwrite=overwrite,
            public_destination=public_destination,
        )
    try:
        await file_service.write_bytes_atomic(
            destination_path,
            resolved.payload_bytes,
            overwrite=overwrite,
        )
    except AtomicWriteUnsupportedError as exc:
        raise AssetContractError(
            "Destination filesystem cannot guarantee an atomic asset commit",
            error_code="atomic_commit_unsupported",
            detail={
                "destination": public_destination or destination_path.name,
                "overwrite": overwrite,
            },
            status_code=409,
        ) from exc
    except FileExistsError as exc:
        raise AssetContractError(
            "Destination already exists",
            error_code="destination_exists",
            detail={"destination": public_destination or destination_path.name, "overwrite": False},
        ) from exc
    return _build_materialized_asset(source=resolved, target_path=destination_path), destination_exists


async def preflight_asset_persistence(
    *,
    workspace_dir: str,
    overwrite: bool = False,
    context: dict[str, Any] | None = None,
    preferred_filename: str | None = None,
) -> None:
    _validate_public_workspace_dir(workspace_dir)
    filename = _normalize_filename(preferred_filename) or ".asset-atomic-preflight"
    workspace_path = _workspace_relative_path(workspace_dir=workspace_dir, filename=filename)
    destination_path = CoreConfig.FILES_DIR / Path(*workspace_path.split("/"))
    await _admit_atomic_asset_write(
        file_service=FileService.from_context(context),
        destination_path=destination_path,
        overwrite=overwrite,
        public_destination=workspace_path,
    )


async def persist_resolved_asset_to_files(
    resolved: ResolvedAssetSource,
    *,
    workspace_dir: str,
    overwrite: bool = False,
    context: dict[str, Any] | None = None,
    preferred_filename: str | None = None,
    collision_mode: str = "error",
) -> ResolvedAssetSource:
    if collision_mode not in {"error", "reuse_or_hash_suffix"}:
        raise AssetContractError(
            f"Unsupported collision_mode: {collision_mode}",
            error_code="invalid_destination",
            detail={"collision_mode": collision_mode},
        )

    filename = _normalize_filename(preferred_filename) or _default_materialized_filename(resolved)
    workspace_path = _workspace_relative_path(workspace_dir=workspace_dir, filename=filename)
    destination_path = CoreConfig.FILES_DIR / Path(*workspace_path.split("/"))

    if collision_mode == "reuse_or_hash_suffix" and not overwrite:
        file_service = FileService.from_context(context)
        if await file_service.exists(destination_path):
            if await file_service.is_dir(destination_path):
                raise AssetContractError(
                    "Destination is a directory",
                    error_code="invalid_destination",
                    detail={"destination": workspace_path},
                )
            existing_stat = await file_service.stat(destination_path)
            existing_size = int(existing_stat.get("size") or 0) if isinstance(existing_stat, dict) else int(getattr(existing_stat, "st_size", 0) or 0)
            existing_bytes = await file_service.read_bytes(destination_path) if existing_size == resolved.byte_size else None
            if existing_bytes is not None and canonical_sha256(existing_bytes) == resolved.content_hash:
                return _build_materialized_asset(source=resolved, target_path=destination_path)

            fallback_filename = _hash_suffixed_filename(filename, resolved)
            fallback_path = destination_path.with_name(fallback_filename)
            if await file_service.exists(fallback_path):
                if await file_service.is_dir(fallback_path):
                    fallback_workspace_path = _workspace_relative_path(
                        workspace_dir=workspace_dir,
                        filename=fallback_filename,
                    )
                    raise AssetContractError(
                        "Destination is a directory",
                        error_code="invalid_destination",
                        detail={"destination": fallback_workspace_path},
                    )
                fallback_stat = await file_service.stat(fallback_path)
                fallback_size = int(fallback_stat.get("size") or 0) if isinstance(fallback_stat, dict) else int(getattr(fallback_stat, "st_size", 0) or 0)
                existing_fallback_bytes = await file_service.read_bytes(fallback_path) if fallback_size == resolved.byte_size else None
                if existing_fallback_bytes is not None and canonical_sha256(existing_fallback_bytes) == resolved.content_hash:
                    return _build_materialized_asset(source=resolved, target_path=fallback_path)
                fallback_path = fallback_path.with_name(
                    f"{Path(fallback_filename).stem}-{uuid.uuid4().hex[:6]}{Path(fallback_filename).suffix}"
                )

            persisted, _overwritten = await _write_resolved_asset_to_target(
                resolved,
                destination_path=fallback_path,
                overwrite=False,
                context=context,
            )
            return persisted

    persisted, _overwritten = await _write_resolved_asset_to_target(
        resolved,
        destination_path=destination_path,
        overwrite=overwrite,
        context=context,
    )
    return persisted


async def ingest_asset(
    *,
    source_kind: str,
    source_value: str,
    persist_mode: str | None = None,
    destination: dict[str, Any] | None = None,
    analysis_profile: str | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_persist_mode = ensure_persist_mode(persist_mode)
    normalized_analysis_profile = ensure_analysis_profile(analysis_profile)
    resolved = await resolve_source(
        source_kind=source_kind,
        source_value=source_value,
        context=context,
    )

    asset = resolved
    if normalized_persist_mode == PERSIST_MODE_WORKSPACE_COPY:
        workspace_dir = str((destination or {}).get("workspace_dir") or DEFAULT_ASSET_IMPORT_SUBDIR).strip()
        asset = await persist_resolved_asset_to_files(
            resolved,
            workspace_dir=workspace_dir,
            overwrite=bool((destination or {}).get("overwrite", False)),
            context=context,
            preferred_filename=(destination or {}).get("filename"),
        )
    elif normalized_persist_mode != PERSIST_MODE_REFERENCE_ONLY:
        raise AssetContractError(
            f"Unsupported persist_mode: {persist_mode}",
            error_code="invalid_persist_mode",
        )

    result: dict[str, Any] = {
        "asset": asset.asset_payload(),
    }
    if not asset.canonical_url and asset.reference_kind in {"local_file", "workspace_file"}:
        result["renderability"] = {
            "status": "reference_only",
            "hint": "No chat-renderable locator was created. Use assets.materialize with an allowed KAIT files directory and reuse the returned asset.canonical_url when present.",
        }
    if normalized_analysis_profile == ANALYSIS_PROFILE_BASIC:
        result["analysis"] = {
            ANALYSIS_PROFILE_BASIC: build_basic_analysis(asset),
        }
    elif normalized_analysis_profile != ANALYSIS_PROFILE_NONE:
        raise AssetContractError(
            f"Unsupported analysis_profile during ingest: {normalized_analysis_profile}",
            error_code="invalid_analysis_profile",
        )
    return result


async def materialize_asset(
    *,
    source_kind: str,
    source_value: str,
    destination: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(destination, dict):
        raise AssetContractError("destination must be an object", error_code="invalid_destination")

    workspace_dir = str(destination.get("workspace_dir") or DEFAULT_ASSET_IMPORT_SUBDIR).strip()

    _validate_public_workspace_dir(workspace_dir)

    normalized_filename = _normalize_filename(destination.get("filename"))
    overwrite = bool(destination.get("overwrite", False))
    file_service = FileService.from_context(context)
    destination_dir = await _resolve_materialize_destination_dir(
        workspace_dir=workspace_dir,
        file_service=file_service,
    )
    if await file_service.exists(destination_dir) and not await file_service.is_dir(destination_dir):
        raise AssetContractError(
            "destination.workspace_dir is not a directory",
            error_code="invalid_destination",
            detail={"workspace_dir": workspace_dir},
        )

    preflight_filename = normalized_filename or ".asset-atomic-preflight"
    await _admit_atomic_asset_write(
        file_service=file_service,
        destination_path=destination_dir / preflight_filename,
        overwrite=overwrite,
        public_destination=_public_materialized_path(
            workspace_dir=workspace_dir,
            filename=preflight_filename,
        ),
    )

    resolved = await resolve_source(
        source_kind=source_kind,
        source_value=source_value,
        context=context,
    )
    target_filename = normalized_filename or _default_materialized_filename(resolved)

    public_workspace_path = _public_materialized_path(
        workspace_dir=workspace_dir,
        filename=target_filename,
    )

    target_path = destination_dir / target_filename
    materialized_asset, overwritten = await _write_resolved_asset_to_target(
        resolved,
        destination_path=target_path,
        overwrite=overwrite,
        context=context,
        atomic_preflight_complete=True,
        public_destination=public_workspace_path,
    )

    asset_payload = materialized_asset.asset_payload()
    # For the public materialize action, the destination path is owned by
    # materialized.workspace_path. Keeping the same path on asset.workspace_path
    # creates a split public owner and makes downstream callers choose between
    # equivalent fields.
    asset_payload.pop("workspace_path", None)

    return {
        "asset": asset_payload,
        "materialized": {
            "workspace_path": public_workspace_path,
            **({"file_ops_path": str(target_path)} if target_path.is_absolute() else {}),
            "bytes_copied": materialized_asset.byte_size,
            "overwritten": overwritten,
        },
    }


async def export_attachment_to_workspace_via_assets(
    *,
    source_url: str,
    destination: str,
    overwrite: bool = False,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    file_service = FileService.from_context(context)
    resolved_destination = await file_service.resolve_path(destination)
    destination_is_directory = await file_service.exists(resolved_destination) and await file_service.is_dir(resolved_destination)
    await _admit_atomic_asset_write(
        file_service=file_service,
        destination_path=(resolved_destination / ".asset-atomic-preflight" if destination_is_directory else resolved_destination),
        overwrite=overwrite,
        public_destination=destination,
    )

    attachment = await resolve_source(
        source_kind="attachment_url",
        source_value=source_url,
        context=context,
    )

    target_path = resolved_destination
    if destination_is_directory:
        target_path = resolved_destination / attachment.filename

    materialized_attachment, overwritten = await _write_resolved_asset_to_target(
        attachment,
        destination_path=target_path,
        overwrite=overwrite,
        atomic_preflight_complete=True,
        context=context,
    )

    source_path = None
    if attachment.source_key:
        source_path = str(CoreConfig.FILES_DIR / Path(*attachment.source_key.split("/")))

    return {
        "source_url": source_url,
        "source_key": attachment.source_key,
        "source_path": source_path,
        "destination_path": str(target_path),
        "filename": materialized_attachment.filename,
        "mime_type": materialized_attachment.mime_type,
        "bytes_copied": materialized_attachment.byte_size,
        "overwritten": overwritten,
        "message": f"Attachment exported: {materialized_attachment.filename} -> {materialized_attachment.workspace_path or target_path}",
    }


__all__ = [
    "export_attachment_to_workspace_via_assets",
    "ingest_asset",
    "materialize_asset",
    "persist_resolved_asset_to_files",
    "preflight_asset_persistence",
]
