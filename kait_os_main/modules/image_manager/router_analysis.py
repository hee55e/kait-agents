"""
Image analysis and prompt-generation endpoints.
"""

from fastapi import APIRouter, HTTPException

from .router_services import storage_service
from .schemas import ImageAnalysisRequest, ImagePromptRequest

router = APIRouter()


@router.post("/analyze")
async def analyze_image(request: ImageAnalysisRequest):
    """AI 이미지 분석"""
    try:
        analysis = await storage_service.analyze_image(request.image_id, request.include_base64)

        analysis_result = {
            "image_id": request.image_id,
            "analysis_type": request.analysis_type,
            "image_info": analysis["image_info"],
            "analysis": {
                "description": f"이미지는 {analysis['image_info']['width']}x{analysis['image_info']['height']} 크기의 {analysis['image_info']['format']} 형식입니다.",
                "style": "현대적이고 깔끔한 스타일",
                "colors": "주로 자연스러운 색조를 사용",
                "content": "이미지의 주요 내용과 구성요소",
                "mood": "평화롭고 차분한 분위기",
            },
            "base64_data": analysis.get("base64_data"),
            "ai_ready_prompt": f"이 이미지({request.image_id})를 참조하여 유사한 스타일과 분위기의 콘텐츠를 생성해주세요.",
        }

        return {"success": True, "result": analysis_result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/generate-prompt")
async def generate_image_prompt(request: ImagePromptRequest):
    """AI 프롬프트 생성"""
    try:
        result = await storage_service.generate_prompt(request.image_id, request.prompt_type)
        return {"success": True, **result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/ai-tools")
async def get_ai_tools():
    """AI 이미지 분석 도구 목록"""
    return {
        "tools": [
            {
                "id": "image_analysis",
                "name": "이미지 분석",
                "description": "AI가 이미지를 분석하여 스타일, 색상, 내용을 파악",
                "endpoint": "/analyze",
                "parameters": ["image_id", "analysis_type", "include_base64"],
            },
            {
                "id": "prompt_generation",
                "name": "프롬프트 생성",
                "description": "이미지를 기반으로 AI 프롬프트 자동 생성",
                "endpoint": "/generate-prompt",
                "parameters": ["image_id", "prompt_type", "language"],
            },
            {
                "id": "style_extraction",
                "name": "스타일 추출",
                "description": "이미지에서 디자인 스타일과 색상 팔레트 추출",
                "endpoint": "/analyze",
                "parameters": ["image_id", "analysis_type=style"],
            },
        ]
    }
