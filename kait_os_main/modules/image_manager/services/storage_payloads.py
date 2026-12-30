from __future__ import annotations

from datetime import datetime
from typing import Any

from kait_os_main.core.common.asset_scope import AssetRole, apply_asset_scope_metadata
from kait_os_main.core.common.asset_gallery_events import build_gallery_asset_event_payload


def build_downloaded_metadata(
    *,
    image_id: str,
    image_url: str,
    storage_key: str,
    title: str,
    description: str | None,
    source: str,
    prompt: str | None = None,
    model: str | None = None,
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
        "id": image_id,
        "original_url": image_url,
        "local_path": None,
        "storage_key": storage_key,
        "title": title,
        "description": description or prompt,
        "source": source,
        "downloaded_at": datetime.now().isoformat(),
        "tags": [],
        "file_size": file_size,
        "generation_info": {"prompt": prompt, "model": model} if prompt or model else {},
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


def build_uploaded_metadata(
    *,
    image_id: str,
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
        "id": image_id,
        "original_url": f"local://{storage_key}",
        "local_path": None,
        "storage_key": storage_key,
        "title": title or original_filename,
        "description": description or "",
        "source": "Local Upload",
        "downloaded_at": datetime.now().isoformat(),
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


def build_base64_metadata(
    *,
    image_id: str,
    source: str,
    storage_key: str,
    title: str | None,
    description: str | None,
    prompt: str | None,
    model: str | None,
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
        "id": image_id,
        "original_url": f"base64://{source}",
        "local_path": None,
        "storage_key": storage_key,
        "title": title or f"{source}_image",
        "description": description or prompt or "",
        "source": source,
        "downloaded_at": datetime.now().isoformat(),
        "tags": [],
        "file_size": file_size,
        "generation_info": {"prompt": prompt, "model": model, "mime_type": mime_type},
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


def build_asset_created_event_payload(
    *,
    asset_id: str,
    source: str,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return build_gallery_asset_event_payload(
        asset_id=asset_id,
        media_type="image",
        source=source,
        tags=tags,
        metadata=metadata,
    )


def build_saved_image_response(*, image_id: str, message: str, include_url: bool = False) -> dict[str, Any]:
    response: dict[str, Any] = {
        "success": True,
        "image_id": image_id,
        "local_path": None,
        "message": message,
    }
    if include_url:
        response["url"] = f"/api/v1/image-search/assets/{image_id}"
    return response


def build_prompt_text(image_meta: dict[str, Any], prompt_type: str) -> str:
    if prompt_type == "description":
        prompt = f"다음 이미지를 자세히 분석해주세요: {image_meta['title']}"
        if image_meta.get("description"):
            prompt += f"\n설명: {image_meta['description']}"
        if image_meta.get("tags"):
            prompt += f"\n태그: {', '.join(image_meta['tags'])}"
        return prompt
    if prompt_type == "style_guide":
        return "이 이미지의 스타일 가이드를 작성해주세요:\n- 색상 팔레트\n- 디자인 요소\n- 분위기\n- 참고할 수 있는 스타일"
    if prompt_type == "content_analysis":
        return "이 이미지의 내용을 분석해주세요:\n- 주요 구성 요소\n- 레이아웃\n- 시각적 특징\n- 메시지나 의미"
    return f"이미지 '{image_meta['title']}'에 대한 일반적인 분석을 해주세요."
