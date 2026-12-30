"""
Image asset storage endpoints.
"""

import mimetypes

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from kait_os_main.core.common.asset_scope import is_asset_visible_to_scope, normalize_scope_id
from kait_os_main.modules.common import ensure_storage_key
from kait_os_main.modules.common.asset_http_cache import (
    build_asset_cache_headers,
    build_not_modified_response,
    build_variant_asset_cache_headers,
    is_asset_not_modified,
)
from kait_os_main.services.system.authn import get_current_user

from .router_services import storage_service
from .schemas import ImageDownloadRequest

router = APIRouter()


def _resolve_asset_media_type(meta: dict) -> str:
    if not isinstance(meta, dict):
        return "image/jpeg"

    candidates = [
        meta.get("storage_key"),
        meta.get("original_filename"),
        meta.get("local_path"),
        meta.get("original_url"),
    ]
    for candidate in candidates:
        if not candidate:
            continue
        mime_type, _ = mimetypes.guess_type(str(candidate))
        if mime_type and mime_type.startswith("image/"):
            return mime_type
    return "image/jpeg"


@router.post("/download")
async def download_image(request: ImageDownloadRequest, current_user=Depends(get_current_user)):
    """이미지 다운로드 API"""
    try:
        result = await storage_service.save_downloaded_image(
            request.image_url,
            request.title,
            request.description,
            request.source,
            user_id=str(current_user.user_id),
        )
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/upload")
async def upload_local_image(
    file: UploadFile = File(...),
    title: str | None = None,
    description: str | None = None,
    tags: str = "",
    ai_instance_id: str | None = Query(None),
    session_id: str | None = Query(None),
    project_id: str | None = Query(None),
    current_user=Depends(get_current_user),
):
    """로컬 이미지 업로드"""
    try:
        tags_list = [tag.strip() for tag in tags.split(",") if tag.strip()] if tags else []
        result = await storage_service.save_uploaded_image(
            file=file,
            title=title,
            description=description,
            tags=tags_list,
            user_id=str(current_user.user_id),
            owner_ai_instance_id=ai_instance_id,
            created_by_ai_instance_id=ai_instance_id,
            session_id=session_id,
            project_id=project_id,
        )
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets")
async def get_local_assets(current_user=Depends(get_current_user)):
    """로컬 이미지 에셋 목록 조회 (legacy compatibility, user-scoped)."""
    try:
        current_user_id = str(current_user.user_id)
        result = await storage_service.get_local_assets()
        assets = result.get("assets", []) if isinstance(result, dict) else []
        scoped_assets = [
            asset for asset in assets
            if isinstance(asset, dict)
            and is_asset_visible_to_scope(asset, owner_user_id=current_user_id)
        ]
        return {**result, "assets": scoped_assets, "count": len(scoped_assets)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{image_id}")
async def get_asset_file(image_id: str, request: Request):
    """이미지 파일 스트리밍 조회 (Abstract Storage Support)"""
    try:
        metadata = await storage_service.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        meta = metadata[image_id]
        storage_key = ensure_storage_key(meta)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Image file not found")

        stat = await storage_service._storage.stat(storage_key)
        headers = build_asset_cache_headers(stat)
        media_type = _resolve_asset_media_type(meta if isinstance(meta, dict) else {"storage_key": storage_key})
        if media_type == "image/svg+xml" or str(storage_key).lower().endswith(".svg"):
            from kait_os_main.modules.image_manager.services.storage_image_ops import MAX_STATIC_SVG_BYTES, validate_static_svg_bytes
            from kait_os_main.services.assets.contracts import STATIC_SVG_RESPONSE_HEADERS
            if stat["size"] > MAX_STATIC_SVG_BYTES:
                raise HTTPException(status_code=415, detail="SVG exceeds static-vector admission limit")
            try:
                svg_body = await storage_service.read_asset_bytes(image_id)
                validate_static_svg_bytes(svg_body)
            except ValueError as exc:
                raise HTTPException(status_code=415, detail="Unsupported static SVG") from exc
            media_type = "image/svg+xml"
            headers.update(STATIC_SVG_RESPONSE_HEADERS)
            import hashlib
            headers["ETag"] = '"' + hashlib.sha256(svg_body).hexdigest() + '"'
            if is_asset_not_modified(request, headers):
                return build_not_modified_response(headers)
            # Validation and delivery must refer to exactly the same bytes.
            return Response(content=svg_body, media_type=media_type, headers=headers)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        async def iterfile():
            async with storage_service.open_asset_stream(image_id) as stream:
                while True:
                    chunk = await stream.read(1024 * 64)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(iterfile(), media_type=media_type, headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail="Image not found")
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/assets/{image_id}/thumbnail")
async def get_asset_thumbnail(
    image_id: str,
    request: Request,
    max_edge: int = Query(512, ge=32, le=2048),
    output_format: str = Query("webp"),
):
    """이미지 썸네일/프리뷰 조회"""
    try:
        metadata = await storage_service.load_metadata()
        if image_id not in metadata:
            raise HTTPException(status_code=404, detail="Image not found")

        meta = metadata[image_id]
        storage_key = ensure_storage_key(meta)
        if not storage_key or not await storage_service._storage.exists(storage_key):
            raise HTTPException(status_code=404, detail="Image file not found")

        if str(storage_key).lower().endswith(".svg"):
            raise HTTPException(status_code=415, detail="SVG raster thumbnails are unsupported; use the original static SVG URL")
        stat = await storage_service._storage.stat(storage_key)
        variant_key = f"thumbnail:{int(max_edge)}:{str(output_format).lower()}"
        headers = build_variant_asset_cache_headers(stat, variant_key=variant_key)
        if is_asset_not_modified(request, headers):
            return build_not_modified_response(headers)

        thumbnail_bytes, mime_type = await storage_service.read_thumbnail_bytes(
            image_id,
            max_edge=max_edge,
            output_format=output_format,
        )
        return StreamingResponse(iter([thumbnail_bytes]), media_type=mime_type, headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail="Image not found")
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete("/assets/{image_id}")
async def delete_asset(image_id: str, current_user=Depends(get_current_user)):
    """로컬 이미지 에셋 삭제 (legacy compatibility, user-scoped)."""
    try:
        metadata = await storage_service.load_metadata()
        meta = metadata.get(image_id) if isinstance(metadata, dict) else None
        owner_user_id = normalize_scope_id(meta.get("owner_user_id") if isinstance(meta, dict) else None)
        if owner_user_id is None or owner_user_id != str(current_user.user_id):
            raise HTTPException(status_code=404, detail="Image not found")
        return await storage_service.delete_asset(image_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
