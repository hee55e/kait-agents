from __future__ import annotations

from datetime import datetime
from typing import Any

from kait_os_main.core.common.asset_scope import AssetRole, apply_asset_scope_metadata


def build_downloaded_audio_metadata(
    *,
    audio_id: str,
    audio_url: str,
    storage_key: str,
    title: str,
    description: str | None,
    source: str,
    prompt: str | None,
    model: str | None,
    duration_seconds: float | None,
    mime_type: str | None,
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
        "id": audio_id,
        "original_url": audio_url,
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
            "mime_type": mime_type,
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


def build_generated_audio_metadata(
    *,
    audio_id: str,
    source: str,
    storage_key: str,
    title: str | None,
    description: str | None,
    prompt: str | None,
    model: str | None,
    duration_seconds: float | None,
    mime_type: str | None,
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
        "id": audio_id,
        "original_url": f"generated://{source}",
        "local_path": None,
        "storage_key": storage_key,
        "title": title or f"{source}_audio",
        "description": description or prompt or "",
        "source": source,
        "created_at": datetime.now().isoformat(),
        "tags": [],
        "file_size": file_size,
        "generation_info": {
            "prompt": prompt,
            "model": model,
            "duration_seconds": duration_seconds,
            "mime_type": mime_type,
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


def build_uploaded_audio_metadata(
    *,
    audio_id: str,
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
        "id": audio_id,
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


def build_saved_audio_response(*, audio_id: str, message: str) -> dict[str, Any]:
    return {
        "success": True,
        "audio_id": audio_id,
        "local_path": None,
        "url": f"/api/v1/audio-search/assets/{audio_id}",
        "message": message,
    }
