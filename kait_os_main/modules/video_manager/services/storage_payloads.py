from __future__ import annotations

from datetime import datetime
from typing import Any

from kait_os_main.core.common.asset_scope import AssetRole, apply_asset_scope_metadata


def build_downloaded_video_metadata(
    *,
    video_id: str,
    video_url: str,
    storage_key: str,
    title: str,
    description: str | None,
    source: str,
    prompt: str | None,
    model: str | None,
    duration_seconds: float | None,
    resolution: str | None,
    file_size: int,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    created_by_ai_instance_id: str | None = None,
    session_id: str | None = None,
    project_id: str | None = None,
    source_execution_id: str | None = None,
    asset_role: str = AssetRole.GALLERY_ITEM.value,
    visibility: str | None = None,
) -> dict[str, Any]:
    metadata = {
        "id": video_id,
        "original_url": video_url,
        "local_path": None,
        "storage_key": storage_key,
        "title": title,
        "description": description or prompt,
        "source": source,
        "created_at": datetime.now().isoformat(),
        "tags": [],
        "file_size": file_size,
        "generation_info": {
            "prompt": prompt,
            "model": model,
            "duration_seconds": duration_seconds,
            "resolution": resolution,
        },
    }
    return apply_asset_scope_metadata(
        metadata,
        owner_user_id=owner_user_id,
        owner_ai_instance_id=owner_ai_instance_id,
        created_by_ai_instance_id=created_by_ai_instance_id,
        session_id=session_id,
        project_id=project_id,
        source_execution_id=source_execution_id,
        asset_role=asset_role,
        visibility=visibility,
    )


def build_generated_video_metadata(
    *,
    video_id: str,
    source: str,
    storage_key: str,
    title: str | None,
    description: str | None,
    prompt: str | None,
    model: str | None,
    duration_seconds: float | None,
    resolution: str | None,
    file_size: int,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    created_by_ai_instance_id: str | None = None,
    session_id: str | None = None,
    project_id: str | None = None,
    source_execution_id: str | None = None,
    asset_role: str = AssetRole.GENERATED_OUTPUT.value,
    visibility: str | None = None,
) -> dict[str, Any]:
    metadata = {
        "id": video_id,
        "original_url": f"generated://{source}",
        "local_path": None,
        "storage_key": storage_key,
        "title": title or f"{source}_video",
        "description": description or prompt or "",
        "source": source,
        "created_at": datetime.now().isoformat(),
        "tags": [],
        "file_size": file_size,
        "generation_info": {
            "prompt": prompt,
            "model": model,
            "duration_seconds": duration_seconds,
            "resolution": resolution,
        },
    }
    return apply_asset_scope_metadata(
        metadata,
        owner_user_id=owner_user_id,
        owner_ai_instance_id=owner_ai_instance_id,
        created_by_ai_instance_id=created_by_ai_instance_id,
        session_id=session_id,
        project_id=project_id,
        source_execution_id=source_execution_id,
        asset_role=asset_role,
        visibility=visibility,
    )


def build_uploaded_video_metadata(
    *,
    video_id: str,
    storage_key: str,
    original_filename: str,
    title: str | None,
    description: str | None,
    tags: list[str] | None,
    file_size: int,
    owner_user_id: str | None = None,
    owner_ai_instance_id: str | None = None,
    created_by_ai_instance_id: str | None = None,
    session_id: str | None = None,
    project_id: str | None = None,
    source_execution_id: str | None = None,
    asset_role: str = AssetRole.GALLERY_ITEM.value,
    visibility: str | None = None,
) -> dict[str, Any]:
    metadata = {
        "id": video_id,
        "original_url": f"local://{storage_key}",
        "local_path": None,
        "storage_key": storage_key,
        "title": title or original_filename,
        "description": description or "",
        "source": "Local Upload",
        "created_at": datetime.now().isoformat(),
        "tags": tags or [],
        "file_size": file_size,
        "original_filename": original_filename,
    }
    return apply_asset_scope_metadata(
        metadata,
        owner_user_id=owner_user_id,
        owner_ai_instance_id=owner_ai_instance_id,
        created_by_ai_instance_id=created_by_ai_instance_id,
        session_id=session_id,
        project_id=project_id,
        source_execution_id=source_execution_id,
        asset_role=asset_role,
        visibility=visibility,
    )


def build_saved_video_response(*, video_id: str, message: str) -> dict[str, Any]:
    return {
        "success": True,
        "video_id": video_id,
        "local_path": None,
        "url": f"/api/v1/video-search/assets/{video_id}",
        "message": message,
    }
