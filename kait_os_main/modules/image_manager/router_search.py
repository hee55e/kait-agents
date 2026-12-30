"""
Image search endpoints.
"""

from fastapi import APIRouter, HTTPException, status

from .config import config
from .router_services import search_service
from .schemas import ImageSearchRequest
from .search_contracts import (
    ImageSearchCredentialsNotConfiguredError,
    InvalidImageSearchSourceError,
)

router = APIRouter()


@router.post("/search")
async def search_images(request: ImageSearchRequest):
    """이미지 검색 API"""
    try:
        page = getattr(request, "page", 1)
        count = getattr(request, "count", 30)

        results, total_results = await search_service.search_images(request.source, request.query, count, page)

        total_pages = (total_results + count - 1) // count if total_results > 0 else 1

        return {
            "success": True,
            "results": results,
            "query": request.query,
            "count": len(results),
            "total_results": total_results,
            "current_page": page,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
            "mock": any(isinstance(item, dict) and item.get("mock") is True for item in results),
        }
    except ImageSearchCredentialsNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.detail()) from exc
    except InvalidImageSearchSourceError as exc:
        raise HTTPException(status_code=422, detail=exc.detail()) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/sources")
async def get_available_sources():
    """사용 가능한 이미지 소스 목록"""
    api_status = config.get_api_status()
    mock_mode_enabled = config.is_mock_search_enabled()

    return {
        "mock_mode_enabled": mock_mode_enabled,
        "sources": [
            {
                "id": "unsplash",
                "name": "Unsplash",
                "description": "High-quality free stock photos",
                "requires_api_key": True,
                "api_key_configured": api_status["unsplash"]["configured"],
            },
            {
                "id": "pixabay",
                "name": "Pixabay",
                "description": "Free stock photos and illustrations",
                "requires_api_key": True,
                "api_key_configured": api_status["pixabay"]["configured"],
            },
            {
                "id": "pexels",
                "name": "Pexels",
                "description": "Free stock photos and videos",
                "requires_api_key": True,
                "api_key_configured": api_status["pexels"]["configured"],
            },
        ]
    }
