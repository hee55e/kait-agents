"""
Debug endpoints for image manager.
"""

from fastapi import APIRouter

from .config import config

router = APIRouter()


@router.get("/debug")
async def debug_environment():
    """환경변수 디버그 정보"""
    api_status = config.get_api_status()
    return {
        "environment": {
            "unsplash_api_key": {
                "configured": api_status["unsplash"]["configured"],
            },
            "pixabay_api_key": {
                "configured": api_status["pixabay"]["configured"],
            },
        },
        "message": "API key configuration status only; secret values are never exposed.",
    }
