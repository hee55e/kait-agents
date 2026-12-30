"""
AI-generated content endpoints.
"""

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .router_services import ai_content_service
from .schemas import AIGeneratedContentRequest

router = APIRouter()


@router.post("/assets/ai-generated")
@router.post("/api/v1/assets/ai-generated", include_in_schema=False)
async def register_ai_generated_asset(request: AIGeneratedContentRequest):
    """AI가 생성한 콘텐츠를 영구 에셋으로 등록하는 API"""
    try:
        return await ai_content_service.register_ai_content(
            ai_instance_id=request.ai_instance_id,
            processor_id=request.processor_id,
            title=request.title,
            image_base64=request.image_base64,
            description=request.description,
            content_type=request.content_type,
            prompt=request.prompt,
            model=request.model,
            tags=request.tags,
            metadata=request.metadata,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/ai-content")
async def save_ai_generated_content(request: AIGeneratedContentRequest, file: UploadFile = File(...)):
    """AI 생성 콘텐츠 저장 API (레거시 - 파일 업로드 방식)"""
    try:
        return await ai_content_service.save_ai_content_file(
            file=file,
            title=request.title,
            description=request.description,
            content_type=request.content_type,
            prompt=request.prompt,
            model=request.model,
            tags=request.tags,
            metadata=request.metadata,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/ai-content")
async def get_ai_generated_content():
    """AI 생성 콘텐츠 목록 조회"""
    try:
        return await ai_content_service.get_ai_contents()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/ai-content/{content_id}")
async def get_ai_content_file(content_id: str):
    """AI 생성 콘텐츠 파일 다운로드"""
    try:
        file_path = await ai_content_service.get_ai_content_path(content_id)
        content_info = await ai_content_service.get_ai_content_info(content_id)
        return FileResponse(
            path=file_path,
            filename=content_info.get("original_filename", f"{content_id}.bin"),
            media_type="application/octet-stream",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.delete("/ai-content/{content_id}")
async def delete_ai_generated_content(content_id: str):
    """AI 생성 콘텐츠 삭제"""
    try:
        return await ai_content_service.delete_ai_content(content_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
