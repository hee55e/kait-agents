"""
Link Preview Router

FastAPI endpoints for link preview functionality.
"""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, HttpUrl

from .service import get_link_preview_service

router = APIRouter(
    prefix="/link-preview",
    tags=["Link Preview"],
)


class LinkPreviewResponse(BaseModel):
    """Link preview response model with extended metadata"""

    url: str
    title: str | None = None
    description: str | None = None
    image: str | None = None
    site_name: str | None = None
    favicon: str | None = None
    # Extended metadata
    og_type: str | None = None
    video: str | None = None
    author: str | None = None
    published_time: str | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "url": "https://github.com",
                "title": "GitHub: Let's build from here",
                "description": "GitHub is where over 100 million developers shape the future of software, together.",
                "image": "https://github.githubassets.com/images/modules/open_graph/github-logo.png",
                "site_name": "GitHub",
                "favicon": "https://github.com/favicon.ico",
                "og_type": "website",
                "video": None,
                "author": None,
                "published_time": None,
            }
        }
    )


class CacheStatsResponse(BaseModel):
    """Cache statistics response"""

    total_entries: int
    valid_entries: int
    error_entries: int
    in_flight_requests: int
    max_cache_size: int


@router.get("", response_model=LinkPreviewResponse)
async def get_link_preview(
    url: HttpUrl = Query(..., description="The URL to fetch preview data from"),
    no_cache: bool = Query(False, description="Skip cache and fetch fresh data"),
):
    """
    Get link preview metadata for a URL.

    Extracts Open Graph, Twitter Card, and standard HTML metadata
    to provide rich link previews.

    **Features:**
    - TTL-based caching (1 hour for success, 5 minutes for errors)
    - LRU eviction (max 1000 entries)
    - Request deduplication (concurrent requests share result)
    - Security checks for internal URLs

    **Extraction Priority:**
    1. Open Graph tags (og:*)
    2. Twitter Card tags (twitter:*)
    3. Standard HTML meta tags
    4. HTML title/description fallbacks

    **Returns:**
    - url: The original URL
    - title: Page title
    - description: Page description (max 300 chars)
    - image: Preview image URL
    - site_name: Site name
    - favicon: Site favicon URL
    - og_type: Open Graph type (article, website, video, etc.)
    - video: Video URL if available
    - author: Content author
    - published_time: Publication timestamp

    **Example:**
    ```bash
    curl "http://localhost:8000/api/link-preview?url=https://github.com"
    ```
    """
    try:
        service = get_link_preview_service()
        preview_data = await service.get_preview(str(url), use_cache=not no_cache)

        return LinkPreviewResponse(
            url=preview_data.url,
            title=preview_data.title,
            description=preview_data.description,
            image=preview_data.image,
            site_name=preview_data.site_name,
            favicon=preview_data.favicon,
            og_type=preview_data.og_type,
            video=preview_data.video,
            author=preview_data.author,
            published_time=preview_data.published_time,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch link preview: {str(e)}")


@router.get("/stats", response_model=CacheStatsResponse)
async def get_cache_stats():
    """
    Get link preview cache statistics.

    **Returns:**
    - total_entries: Total cached entries
    - valid_entries: Non-expired entries
    - error_entries: Cached error responses
    - in_flight_requests: Currently fetching URLs
    - max_cache_size: Maximum cache capacity

    **Example:**
    ```bash
    curl "http://localhost:8000/api/link-preview/stats"
    ```
    """
    try:
        service = get_link_preview_service()
        stats = await service.get_cache_stats()
        return CacheStatsResponse(**stats)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get cache stats: {str(e)}")


@router.post("/clear-cache")
async def clear_preview_cache():
    """
    Clear the link preview cache.

    Useful for debugging or when you want to force refresh
    all cached previews.

    **Returns:**
    - message: Success message

    **Example:**
    ```bash
    curl -X POST "http://localhost:8000/api/link-preview/clear-cache"
    ```
    """
    try:
        service = get_link_preview_service()
        await service.clear_cache()
        return {"message": "Link preview cache cleared successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear cache: {str(e)}")
