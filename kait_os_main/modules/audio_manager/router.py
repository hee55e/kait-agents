"""
Audio Manager Router
오디오 관리 모듈의 FastAPI 라우터
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from starlette.responses import StreamingResponse

from kait_os_main.modules.common import ensure_storage_key
from kait_os_main.modules.common.asset_http_cache import (
    build_asset_cache_headers,
    build_not_modified_response,
    build_variant_asset_cache_headers,
    is_asset_not_modified,
)
from kait_os_main.services.system.authn import get_current_user

from .services import StorageService

router = APIRouter(prefix="/audio-search", tags=["audio-search"])

_storage_service: StorageService | None = None


def _get_storage_service() -> StorageService:
    global _storage_service
    if _storage_service is None:
        _storage_service = StorageService()
    return _storage_service


class AudioDownloadRequest(BaseModel):
    audio_url: str
    title: str
    description: str | None = None
    source: str = "unknown"
    prompt: str | None = None
    model: str | None = None
    duration_seconds: float | None = None
    mime_type: str | None = None


@router.get("/assets")
async def get_audio_assets():
    """오디오 에셋 목록 조회"""
    try:
        return await _get_storage_service().get_local_assets()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{audio_id}")
async def get_audio_file(audio_id: str, request: Request):
    """오디오 파일 스트리밍"""
    try:
        storage_service = _get_storage_service()
        info = await storage_service.get_asset_info(audio_id)
        storage_key = ensure_storage_key(info)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        stat = await storage_service._storage.stat(storage_key)
        headers = build_asset_cache_headers(stat)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        ext = await storage_service.get_asset_extension(audio_id)

        media_types = {
            ".mp3": "audio/mpeg",
            ".wav": "audio/wav",
            ".m4a": "audio/mp4",
            ".aac": "audio/aac",
            ".ogg": "audio/ogg",
            ".flac": "audio/flac",
        }
        media_type = media_types.get(ext.lower(), "audio/mpeg")

        async def iterfile():
            async with storage_service.open_asset_stream(audio_id) as stream:
                while True:
                    chunk = await stream.read(1024 * 64)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(iterfile(), media_type=media_type, headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{audio_id}/waveform")
async def get_audio_waveform(
    audio_id: str,
    request: Request,
    max_width: int = Query(1024, ge=64, le=4096),
    height: int = Query(256, ge=32, le=1024),
    output_format: str = Query("png"),
):
    """오디오 파형 프리뷰 조회"""
    try:
        storage_service = _get_storage_service()
        info = await storage_service.get_asset_info(audio_id)
        storage_key = ensure_storage_key(info)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        stat = await storage_service._storage.stat(storage_key)
        variant_key = f"waveform:{int(max_width)}:{int(height)}:{str(output_format).lower()}"
        headers = build_variant_asset_cache_headers(stat, variant_key=variant_key)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        waveform_bytes, mime_type = await storage_service.read_waveform_bytes(
            audio_id,
            max_width=max_width,
            height=height,
            output_format=output_format,
        )
        return StreamingResponse(iter([waveform_bytes]), media_type=mime_type, headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{audio_id}/cover")
async def get_audio_cover(
    audio_id: str,
    request: Request,
    max_edge: int = Query(1024, ge=64, le=2048),
    output_format: str = Query("png"),
):
    """오디오 임베디드 커버 아트 조회"""
    try:
        storage_service = _get_storage_service()
        info = await storage_service.get_asset_info(audio_id)
        storage_key = ensure_storage_key(info)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Audio file not found")

        stat = await storage_service._storage.stat(storage_key)
        variant_key = f"cover:{int(max_edge)}:{str(output_format).lower()}"
        headers = build_variant_asset_cache_headers(stat, variant_key=variant_key)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        cover_bytes, mime_type = await storage_service.read_cover_bytes(
            audio_id,
            max_edge=max_edge,
            output_format=output_format,
        )
        return StreamingResponse(iter([cover_bytes]), media_type=mime_type, headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{audio_id}/info")
async def get_audio_info(audio_id: str):
    """오디오 메타데이터 조회"""
    try:
        return await _get_storage_service().get_asset_info(audio_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/download")
async def download_audio(
    request: AudioDownloadRequest,
    ai_instance_id: str | None = Query(None),
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    current_user=Depends(get_current_user),
):
    """URL에서 오디오 다운로드"""
    try:
        storage_service = _get_storage_service()
        return await storage_service.save_downloaded_audio(
            audio_url=request.audio_url,
            title=request.title,
            description=request.description,
            source=request.source,
            prompt=request.prompt,
            model=request.model,
            duration_seconds=request.duration_seconds,
            mime_type=request.mime_type,
            user_id=str(current_user.user_id),
            owner_ai_instance_id=ai_instance_id,
            created_by_ai_instance_id=ai_instance_id,
            session_id=session_id,
            project_id=project_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/upload")
async def upload_audio(
    file: UploadFile = File(...),
    title: str | None = None,
    description: str | None = None,
    tags: str = "",
    ai_instance_id: str | None = Query(None),
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    current_user=Depends(get_current_user),
):
    """오디오 파일 업로드"""
    try:
        storage_service = _get_storage_service()
        tags_list = [tag.strip() for tag in tags.split(",") if tag.strip()] if tags else []
        return await storage_service.save_uploaded_audio(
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
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete("/assets/{audio_id}")
async def delete_audio(audio_id: str):
    """오디오 에셋 삭제"""
    try:
        return await _get_storage_service().delete_asset(audio_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
