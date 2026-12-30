from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.asset_scope import (
    AssetRole,
    AssetScopeKind,
    AssetVisibility,
    apply_asset_scope_metadata,
    get_asset_role,
    is_profile_asset,
    normalize_scope_id,
)

MEDIA_KINDS = ("image", "video", "audio")
_MANUAL_UPLOAD_SOURCES = {"Local Upload", "Video Upload", "Audio Upload", "upload", "video_upload", "audio_upload"}


@dataclass(slots=True)
class LegacyAssetScopeBackfillResult:
    media_type: str
    scanned: int = 0
    updated: int = 0
    skipped: int = 0
    already_scoped: int = 0
    normalized_manual_uploads: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "media_type": self.media_type,
            "scanned": self.scanned,
            "updated": self.updated,
            "skipped": self.skipped,
            "already_scoped": self.already_scoped,
            "normalized_manual_uploads": self.normalized_manual_uploads,
        }


def _is_manual_gallery_upload(entry: dict[str, Any]) -> bool:
    if not isinstance(entry, dict):
        return False
    source = str(entry.get("source") or "").strip()
    role = get_asset_role(entry)
    return source in _MANUAL_UPLOAD_SOURCES and role == AssetRole.GALLERY_ITEM.value


def normalize_manual_upload_scope_entry(entry: dict[str, Any]) -> dict[str, Any]:
    normalized_user = normalize_scope_id(entry.get("owner_user_id"))
    if not normalized_user:
        return dict(entry)
    updated = apply_asset_scope_metadata(
        dict(entry),
        owner_user_id=normalized_user,
        owner_ai_instance_id=None,
        created_by_ai_instance_id=None,
        session_id=entry.get("session_id"),
        project_id=entry.get("project_id"),
        source_execution_id=entry.get("source_execution_id"),
        asset_role=AssetRole.GALLERY_ITEM.value,
        visibility=AssetVisibility.PRIVATE_USER.value,
        scope_kind=AssetScopeKind.USER.value,
    )
    # apply_asset_scope_metadata preserves nullable owner fields to avoid data
    # loss in normal writes; this explicit repair path is allowed to clear the
    # accidentally inherited AI scope for manual Gallery uploads.
    updated["owner_ai_instance_id"] = None
    updated["created_by_ai_instance_id"] = None
    updated["visibility"] = AssetVisibility.PRIVATE_USER.value
    updated["scope_kind"] = AssetScopeKind.USER.value
    return updated


def _has_v2_scope(entry: dict[str, Any]) -> bool:
    if entry.get("schema_version") == 2:
        return True
    return bool(entry.get("owner_user_id") or entry.get("owner_ai_instance_id") or entry.get("scope_kind"))


def _resolve_legacy_role(entry: dict[str, Any], *, include_profile_hints: bool) -> str:
    existing_role = get_asset_role(entry)
    if existing_role and existing_role != AssetRole.GALLERY_ITEM.value:
        return existing_role
    if include_profile_hints and is_profile_asset(entry, include_legacy_hints=True):
        return AssetRole.PROFILE_IMAGE.value
    return AssetRole.GALLERY_ITEM.value


def build_backfilled_asset_scope_entry(
    entry: dict[str, Any],
    *,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    include_profile_hints: bool = True,
) -> dict[str, Any]:
    """Return one legacy metadata entry upgraded to asset metadata v2.

    If owner_user_id is omitted, the entry remains explicitly legacy-unscoped
    instead of inventing ownership.
    """

    role = _resolve_legacy_role(entry, include_profile_hints=include_profile_hints)
    normalized_user = normalize_scope_id(owner_user_id)
    normalized_ai = normalize_scope_id(owner_ai_instance_id)

    if normalized_user:
        return apply_asset_scope_metadata(
            dict(entry),
            owner_user_id=normalized_user,
            owner_ai_instance_id=normalized_ai,
            created_by_ai_instance_id=normalized_ai,
            asset_role=role,
        )

    return apply_asset_scope_metadata(
        dict(entry),
        owner_user_id=None,
        owner_ai_instance_id=None,
        created_by_ai_instance_id=None,
        asset_role=role,
        visibility=AssetVisibility.LEGACY_UNSCOPED.value,
        scope_kind=AssetScopeKind.LEGACY_UNSCOPED.value,
    )


def backfill_metadata_document(
    metadata: dict[str, Any],
    *,
    media_type: str,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    include_profile_hints: bool = True,
    normalize_manual_uploads_user_root: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    result = LegacyAssetScopeBackfillResult(media_type=media_type)
    updated_document = deepcopy(metadata) if isinstance(metadata, dict) else {}

    for asset_id, raw_entry in list(updated_document.items()):
        result.scanned += 1
        if not isinstance(raw_entry, dict):
            result.skipped += 1
            continue
        if _has_v2_scope(raw_entry):
            if (
                normalize_manual_uploads_user_root
                and _is_manual_gallery_upload(raw_entry)
                and normalize_scope_id(raw_entry.get("owner_user_id"))
                and (normalize_scope_id(raw_entry.get("owner_ai_instance_id")) or normalize_scope_id(raw_entry.get("created_by_ai_instance_id")))
            ):
                updated_document[asset_id] = normalize_manual_upload_scope_entry(raw_entry)
                result.updated += 1
                result.normalized_manual_uploads += 1
            else:
                result.already_scoped += 1
            continue
        updated_document[asset_id] = build_backfilled_asset_scope_entry(
            raw_entry,
            owner_user_id=owner_user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            include_profile_hints=include_profile_hints,
        )
        result.updated += 1

    return updated_document, result.as_dict()


async def _storage_service_for_media(media_type: str):
    if media_type == "image":
        from kait_os_main.modules.image_manager.services.storage import StorageService
    elif media_type == "video":
        from kait_os_main.modules.video_manager.services.storage import StorageService
    elif media_type == "audio":
        from kait_os_main.modules.audio_manager.services.storage import StorageService
    else:
        raise ValueError(f"Unsupported media_type: {media_type}")
    return StorageService()


async def backfill_legacy_asset_scope_metadata(
    *,
    media_types: list[str] | tuple[str, ...] = MEDIA_KINDS,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    include_profile_hints: bool = True,
    normalize_manual_uploads_user_root: bool = False,
    write: bool = False,
) -> dict[str, Any]:
    reports: list[dict[str, Any]] = []
    for media_type in media_types:
        if media_type not in MEDIA_KINDS:
            raise ValueError(f"Unsupported media_type: {media_type}")
        service = await _storage_service_for_media(media_type)
        metadata = await service.load_metadata()
        updated, report = backfill_metadata_document(
            metadata,
            media_type=media_type,
            owner_user_id=owner_user_id,
            owner_ai_instance_id=owner_ai_instance_id,
            include_profile_hints=include_profile_hints,
            normalize_manual_uploads_user_root=normalize_manual_uploads_user_root,
        )
        if write and report["updated"]:
            await service.save_metadata(updated)
        reports.append(report)

    return {
        "success": True,
        "dry_run": not write,
        "owner_user_id": normalize_scope_id(owner_user_id),
        "owner_ai_instance_id": normalize_scope_id(owner_ai_instance_id),
        "reports": reports,
        "updated_total": sum(int(item.get("updated", 0)) for item in reports),
        "normalized_manual_uploads_total": sum(int(item.get("normalized_manual_uploads", 0)) for item in reports),
    }


__all__ = [
    "MEDIA_KINDS",
    "backfill_metadata_document",
    "backfill_legacy_asset_scope_metadata",
    "build_backfilled_asset_scope_entry",
    "normalize_manual_upload_scope_entry",
]
