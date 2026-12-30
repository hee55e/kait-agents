"""
Image Manager Router
이미지 관리 모듈의 FastAPI 라우터 (Facade)
"""

from fastapi import APIRouter

from .router_ai_content import router as ai_content_router
from .router_analysis import router as analysis_router
from .router_assets import router as assets_router
from .router_debug import router as debug_router
from .router_search import router as search_router

router = APIRouter(prefix="/image-search", tags=["image-search"])
router.include_router(search_router)
router.include_router(assets_router)
router.include_router(analysis_router)
router.include_router(ai_content_router)
router.include_router(debug_router)

__all__ = ["router"]
