"""
Gallery Router - 통합 미디어 갤러리 API

모든 미디어 유형(이미지, 비디오, 오디오 등)을 통합 관리하는 추상화 레이어
"""

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from kait_os_main.core.common.asset_scope import normalize_scope_id
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.services.data.gallery_inventory import get_gallery_inventory_service
from kait_os_main.services.system.authn import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()


def _current_user_id(current_user) -> str:
    user_id = normalize_scope_id(getattr(current_user, "user_id", None))
    if not user_id:
        raise HTTPException(status_code=401, detail="Authenticated user id is required")
    return user_id


def _metadata_owner_user_id(meta: dict | None) -> str | None:
    if not isinstance(meta, dict):
        return None
    return normalize_scope_id(meta.get("owner_user_id"))


def _assert_delete_authorized(item_id: str, meta: dict | None, *, current_user_id: str) -> None:
    owner_user_id = _metadata_owner_user_id(meta)
    if owner_user_id is None:
        logger.warning("[Gallery] Refusing delete for legacy/unowned asset id=%s", item_id)
        raise HTTPException(status_code=404, detail="Gallery item not found")
    if owner_user_id != current_user_id:
        logger.warning(
            "[Gallery] Refusing cross-user delete for asset id=%s owner_user_id=%s requester=%s",
            item_id,
            owner_user_id,
            current_user_id,
        )
        raise HTTPException(status_code=404, detail="Gallery item not found")


def _delete_event_payload(*, media_type: str, meta: dict | None) -> dict:
    payload = {"media_type": media_type}
    if isinstance(meta, dict):
        for key in (
            "owner_user_id",
            "owner_ai_instance_id",
            "created_by_ai_instance_id",
            "session_id",
            "project_id",
            "source_execution_id",
            "asset_role",
            "visibility",
            "scope_kind",
        ):
            if meta.get(key) is not None:
                payload[key] = meta.get(key)
    return payload


# ==================== Schemas ====================


class MediaItem(BaseModel):
    """통합 미디어 아이템 스키마"""

    id: str
    media_type: Literal["image", "video", "audio", "document"]
    title: str | None = None
    description: str | None = None
    source: str  # gemini_imagen, openai_native, dalle_generate_image, upload, etc.
    url: str  # API URL for accessing the media
    thumbnail_url: str | None = None
    created_at: str
    file_size: int | None = None
    # 이미지 전용
    width: int | None = None
    height: int | None = None
    # 생성 정보
    prompt: str | None = None
    model: str | None = None
    tags: list[str] = []
    owner_user_id: str | None = None
    owner_ai_instance_id: str | None = None
    created_by_ai_instance_id: str | None = None
    session_id: str | None = None
    project_id: str | None = None
    source_execution_id: str | None = None
    asset_role: str | None = None
    visibility: str | None = None
    scope_kind: str | None = None


class GalleryStats(BaseModel):
    """갤러리 통계"""

    total_items: int
    by_type: dict  # {"image": 10, "video": 2, ...}
    by_source: dict  # {"gemini_imagen": 5, "dalle_generate_image": 3, ...}


class GalleryResponse(BaseModel):
    """갤러리 응답 스키마"""

    success: bool
    items: list[MediaItem]
    total: int
    # 필터 정보
    media_type: str | None = None
    source: str | None = None
    stats: GalleryStats | None = None


# ==================== Endpoints ====================


@router.get("/items", response_model=GalleryResponse)
async def get_gallery_items(
    media_type: Literal["image", "video", "audio", "document", "all"] | None = Query("all"),
    source: str | None = Query(None),
    search: str | None = Query(None),
    ai_instance_id: str | None = Query(None),
    include_legacy_unscoped: bool = Query(False),
    include_profile_assets: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user=Depends(get_current_user),
):
    """
    통합 갤러리 아이템 조회

    - media_type: 미디어 유형 필터 (image, video, audio, document, all)
    - source: 소스 필터 (gemini_imagen, openai_native, dalle_generate_image 등)
    - search: 제목/설명 검색
    - limit/offset: 페이지네이션
    """
    try:
        inventory = await get_gallery_inventory_service().query_items(
            media_type=media_type or "all",
            source=source,
            search=search,
            limit=limit,
            offset=offset,
            owner_user_id=str(current_user.user_id),
            owner_ai_instance_id=ai_instance_id,
            include_legacy_unscoped=include_legacy_unscoped,
            include_profile_assets=include_profile_assets,
        )
        return GalleryResponse(
            success=True,
            items=[MediaItem(**item) for item in inventory["items"]],
            total=inventory["total"],
            media_type=media_type if media_type != "all" else None,
            source=source,
            stats=GalleryStats(**inventory["stats"]),
        )

    except Exception as e:
        logger.error(f"[Gallery] Failed to get items: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/stats", response_model=GalleryStats)
async def get_gallery_stats(
    ai_instance_id: str | None = Query(None),
    include_legacy_unscoped: bool = Query(False),
    include_profile_assets: bool = Query(False),
    current_user=Depends(get_current_user),
):
    """갤러리 통계 조회"""
    try:
        return GalleryStats(
            **(
                await get_gallery_inventory_service().get_stats(
                    owner_user_id=str(current_user.user_id),
                    owner_ai_instance_id=ai_instance_id,
                    include_legacy_unscoped=include_legacy_unscoped,
                    include_profile_assets=include_profile_assets,
                )
            )
        )
    except Exception as e:
        logger.error(f"[Gallery] Failed to get stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sources")
async def get_available_sources(
    ai_instance_id: str | None = Query(None),
    include_legacy_unscoped: bool = Query(False),
    include_profile_assets: bool = Query(False),
    current_user=Depends(get_current_user),
):
    """사용 가능한 미디어 소스 목록"""
    try:
        return {
            "sources": await get_gallery_inventory_service().get_sources(
                owner_user_id=str(current_user.user_id),
                owner_ai_instance_id=ai_instance_id,
                include_legacy_unscoped=include_legacy_unscoped,
                include_profile_assets=include_profile_assets,
            )
        }
    except Exception as e:
        logger.error(f"[Gallery] Failed to get sources: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/items/{item_id}")
async def delete_gallery_item(item_id: str, media_type: str = Query("image"), current_user=Depends(get_current_user)):
    """갤러리 아이템 삭제"""
    try:
        requester_user_id = _current_user_id(current_user)

        if media_type == "image":
            from kait_os_main.modules.image_manager.services.storage import StorageService

            storage = StorageService()
            metadata = await storage.load_metadata()
            meta = metadata.get(item_id) if isinstance(metadata, dict) else None
            _assert_delete_authorized(item_id, meta, current_user_id=requester_user_id)
            result = await storage.delete_asset(item_id)

            channel = get_global_channel()
            if channel:
                try:
                    emitter = StateEmitter(user_id=requester_user_id, global_channel=channel)
                    await emitter.emit_asset_event(
                        action="deleted",
                        asset_id=item_id,
                        data=_delete_event_payload(media_type="image", meta=meta),
                    )
                except Exception as e:
                    logger.warning(f"[OrganicSync] Failed to emit asset delete event: {e}")

            return result

        if media_type == "video":
            from kait_os_main.modules.video_manager.services.storage import StorageService as VideoStorage

            storage = VideoStorage()
            metadata = await storage.load_metadata()
            meta = metadata.get(item_id) if isinstance(metadata, dict) else None
            _assert_delete_authorized(item_id, meta, current_user_id=requester_user_id)
            result = await storage.delete_asset(item_id)

            channel = get_global_channel()
            if channel:
                try:
                    emitter = StateEmitter(user_id=requester_user_id, global_channel=channel)
                    await emitter.emit_asset_event(
                        action="deleted",
                        asset_id=item_id,
                        data=_delete_event_payload(media_type="video", meta=meta),
                    )
                except Exception as e:
                    logger.warning(f"[OrganicSync] Failed to emit asset delete event: {e}")

            return result

        if media_type == "audio":
            from kait_os_main.modules.audio_manager.services.storage import StorageService as AudioStorage

            storage = AudioStorage()
            metadata = await storage.load_metadata()
            meta = metadata.get(item_id) if isinstance(metadata, dict) else None
            _assert_delete_authorized(item_id, meta, current_user_id=requester_user_id)
            result = await storage.delete_asset(item_id)

            channel = get_global_channel()
            if channel:
                try:
                    emitter = StateEmitter(user_id=requester_user_id, global_channel=channel)
                    await emitter.emit_asset_event(
                        action="deleted",
                        asset_id=item_id,
                        data=_delete_event_payload(media_type="audio", meta=meta),
                    )
                except Exception as e:
                    logger.warning(f"[OrganicSync] Failed to emit asset delete event: {e}")

            return result

        raise HTTPException(status_code=400, detail=f"Unsupported media type: {media_type}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[Gallery] Failed to delete item: {e}")
        raise HTTPException(status_code=500, detail=str(e))
