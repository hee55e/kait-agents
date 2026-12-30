"""
Image Editing Router

이미지 편집 API 엔드포인트.
image_editing_direct를 통해 다양한 Provider의 이미지 편집 기능을 제공합니다.
"""

import base64
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from kait_os_main.core.image_editing_direct import (
    ImageEditingError,
    ImageEditOperation,
    ProviderAPIError,
    UnsupportedOperationError,
    edit_image,
    get_provider_info,
    list_providers,
    list_providers_for_operation,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/image-editing")


# =============================================================================
# Request/Response Models
# =============================================================================


class ImageEditRequest(BaseModel):
    """이미지 편집 요청"""

    operation: str = Field(..., description="편집 작업 (inpaint, remove_obj, remove_bg 등)")
    provider: str = Field(default="stability", description="사용할 Provider")
    image: str = Field(..., description="원본 이미지 (base64)")
    mask: str | None = Field(None, description="마스크 이미지 (base64, 흰색=수정영역)")
    prompt: str | None = Field(None, description="편집 프롬프트")
    negative_prompt: str | None = Field(None, description="제외할 요소")
    strength: float = Field(default=0.8, ge=0.0, le=1.0, description="원본 유지 정도")


class ImageEditResponse(BaseModel):
    """이미지 편집 응답"""

    success: bool
    image: str | None = Field(None, description="결과 이미지 (base64)")
    revised_prompt: str | None = None
    processing_time: float | None = None
    error: str | None = None


class ProviderInfo(BaseModel):
    """Provider 정보"""

    id: str
    name: str
    supported_operations: list[str]


# =============================================================================
# Endpoints
# =============================================================================


@router.post("/edit", response_model=ImageEditResponse)
async def edit_image_endpoint(request: ImageEditRequest):
    """
    이미지 편집 실행

    지원 작업:
    - inpaint: 마스크 영역을 프롬프트로 재생성
    - remove_obj: 마스크 영역의 객체 제거
    - remove_bg: 배경 제거 (마스크 불필요)
    - outpaint: 이미지 외부 확장
    - img2img: 스타일/컨셉 변환
    - upscale: 해상도 증가
    """
    try:
        # Operation 파싱
        try:
            operation = ImageEditOperation(request.operation)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown operation: {request.operation}. Available: {[op.value for op in ImageEditOperation]}",
            )

        # Base64 디코딩
        try:
            image_bytes = base64.b64decode(request.image)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid base64 image")

        mask_bytes = None
        if request.mask:
            try:
                mask_bytes = base64.b64decode(request.mask)
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid base64 mask")

        # 편집 실행
        result = await edit_image(
            operation=operation,
            image=image_bytes,
            mask=mask_bytes,
            prompt=request.prompt,
            negative_prompt=request.negative_prompt,
            provider=request.provider,
            strength=request.strength,
        )

        # 결과 이미지를 base64로 인코딩
        result_base64 = base64.b64encode(result.primary_image).decode() if result.primary_image else None

        return ImageEditResponse(
            success=True,
            image=result_base64,
            revised_prompt=result.revised_prompt,
            processing_time=result.processing_time,
        )

    except UnsupportedOperationError as e:
        logger.warning(f"Unsupported operation: {e}")
        raise HTTPException(status_code=400, detail=str(e))

    except ProviderAPIError as e:
        logger.error(f"Provider API error: {e}")
        raise HTTPException(status_code=502, detail=str(e))

    except ImageEditingError as e:
        logger.error(f"Image editing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

    except Exception as e:
        logger.exception(f"Unexpected error in image editing: {e}")
        raise HTTPException(status_code=500, detail=f"Image editing failed: {str(e)}")


@router.get("/providers", response_model=list[ProviderInfo])
async def list_available_providers():
    """사용 가능한 Provider 목록"""
    providers = []
    for provider_name in list_providers():
        info = get_provider_info(provider_name)
        if info:
            providers.append(
                ProviderInfo(
                    id=provider_name,
                    name=info.get("display_name", provider_name),
                    supported_operations=info.get("supported_operations", []),
                )
            )
    return providers


@router.get("/providers/{operation}")
async def list_providers_for_op(operation: str):
    """특정 작업을 지원하는 Provider 목록"""
    try:
        op = ImageEditOperation(operation)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown operation: {operation}")

    providers = list_providers_for_operation(op)
    return {"operation": operation, "providers": providers}


@router.get("/operations")
async def list_operations():
    """지원하는 편집 작업 목록"""
    return {
        "operations": [
            {
                "id": op.value,
                "name": op.name,
                "description": _get_operation_description(op),
            }
            for op in ImageEditOperation
        ]
    }


def _get_operation_description(op: ImageEditOperation) -> str:
    """Operation 설명 반환"""
    descriptions = {
        ImageEditOperation.INPAINT: "마스크 영역을 프롬프트에 따라 재생성",
        ImageEditOperation.OUTPAINT: "이미지 외부로 확장",
        ImageEditOperation.SEGMENT: "객체/배경 분리 마스크 생성",
        ImageEditOperation.REMOVE_BG: "배경 제거 (투명)",
        ImageEditOperation.LAYER_DECOMPOSE: "이미지를 레이어로 분해",
        ImageEditOperation.REMOVE_OBJECT: "마스크 영역의 객체 제거",
        ImageEditOperation.IMG2IMG: "스타일/컨셉 변환",
        ImageEditOperation.UPSCALE: "해상도 증가",
        ImageEditOperation.RESTORE_FACE: "얼굴 복원",
        ImageEditOperation.COLORIZE: "흑백 이미지 컬러화",
    }
    return descriptions.get(op, "")
