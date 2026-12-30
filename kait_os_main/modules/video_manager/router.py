"""
Video Manager Router
비디오 관리 모듈의 FastAPI 라우터
"""

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from kait_os_main.modules.common import ensure_storage_key
from kait_os_main.modules.common.asset_http_cache import (
    build_asset_cache_headers,
    build_not_modified_response,
    build_variant_asset_cache_headers,
    is_asset_not_modified,
)
from kait_os_main.services.system.authn import get_current_user

from .services import StorageService

router = APIRouter(prefix="/video-search", tags=["video-search"])

_storage_service: StorageService | None = None


def _get_storage_service() -> StorageService:
    global _storage_service
    if _storage_service is None:
        _storage_service = StorageService()
    return _storage_service


# ==================== Schemas ====================


class VideoDownloadRequest(BaseModel):
    video_url: str
    title: str
    description: str | None = None
    source: str = "unknown"
    prompt: str | None = None
    model: str | None = None
    duration_seconds: float | None = None
    resolution: str | None = None


# ==================== Endpoints ====================


@router.get("/assets")
async def get_video_assets():
    """비디오 에셋 목록 조회"""
    try:
        return await _get_storage_service().get_local_assets()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/assets/{video_id}")
async def get_video_file(video_id: str, request: Request):
    """비디오 파일 스트리밍"""
    try:
        storage_service = _get_storage_service()
        info = await storage_service.get_asset_info(video_id)
        storage_key = ensure_storage_key(info)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        stat = await storage_service._storage.stat(storage_key)
        headers = build_asset_cache_headers(stat)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        ext = await storage_service.get_asset_extension(video_id)

        # 확장자에 따른 미디어 타입
        media_types = {
            ".mp4": "video/mp4",
            ".webm": "video/webm",
            ".mov": "video/quicktime",
            ".avi": "video/x-msvideo",
            ".mkv": "video/x-matroska",
        }
        media_type = media_types.get(ext.lower(), "video/mp4")

        async def iterfile():
            async with storage_service.open_asset_stream(video_id) as stream:
                while True:
                    chunk = await stream.read(1024 * 64)  # 64KB chunks
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(iterfile(), media_type=media_type, headers=headers)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/assets/{video_id}/poster")
async def get_video_poster(
    video_id: str,
    request: Request,
    max_edge: int = Query(512, ge=32, le=2048),
    output_format: str = Query("webp"),
):
    """비디오 포스터/썸네일 조회"""
    try:
        storage_service = _get_storage_service()
        info = await storage_service.get_asset_info(video_id)
        storage_key = ensure_storage_key(info)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Video file not found")

        stat = await storage_service._storage.stat(storage_key)
        variant_key = f"poster:{int(max_edge)}:{str(output_format).lower()}"
        headers = build_variant_asset_cache_headers(stat, variant_key=variant_key)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        poster_bytes, mime_type = await storage_service.read_poster_bytes(
            video_id,
            max_edge=max_edge,
            output_format=output_format,
        )
        return StreamingResponse(iter([poster_bytes]), media_type=mime_type, headers=headers)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/assets/{video_id}/info")
async def get_video_info(video_id: str):
    """비디오 메타데이터 조회"""
    try:
        return await _get_storage_service().get_asset_info(video_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/download")
async def download_video(
    request: VideoDownloadRequest,
    ai_instance_id: str | None = Query(None),
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    current_user=Depends(get_current_user),
):
    """URL에서 비디오 다운로드"""
    try:
        storage_service = _get_storage_service()
        result = await storage_service.save_downloaded_video(
            video_url=request.video_url,
            title=request.title,
            description=request.description,
            source=request.source,
            prompt=request.prompt,
            model=request.model,
            duration_seconds=request.duration_seconds,
            resolution=request.resolution,
            user_id=str(current_user.user_id),
            owner_ai_instance_id=ai_instance_id,
            created_by_ai_instance_id=ai_instance_id,
            session_id=session_id,
            project_id=project_id,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/upload")
async def upload_video(
    file: UploadFile = File(...),
    title: str | None = None,
    description: str | None = None,
    tags: str = "",
    ai_instance_id: str | None = Query(None),
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    current_user=Depends(get_current_user),
):
    """비디오 파일 업로드"""
    try:
        storage_service = _get_storage_service()
        tags_list = [tag.strip() for tag in tags.split(",") if tag.strip()] if tags else []
        result = await storage_service.save_uploaded_video(
            file,
            title,
            description,
            tags_list,
            user_id=str(current_user.user_id),
            owner_ai_instance_id=ai_instance_id,
            created_by_ai_instance_id=ai_instance_id,
            session_id=session_id,
            project_id=project_id,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/assets/{video_id}")
async def delete_video(video_id: str):
    """비디오 에셋 삭제"""
    try:
        return await _get_storage_service().delete_asset(video_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
