"""
Image Manager Schemas
이미지 관리 모듈의 Pydantic 모델 정의
"""

from typing import Any

from pydantic import BaseModel

from .search_contracts import ImageSearchSource


class ImageSearchRequest(BaseModel):
    """이미지 검색 요청"""

    query: str
    count: int = 30
    page: int = 1
    source: ImageSearchSource = "unsplash"


class ImageDownloadRequest(BaseModel):
    """이미지 다운로드 요청"""

    image_url: str
    title: str
    description: str | None = None
    source: str = "unknown"


class ImageUploadRequest(BaseModel):
    """이미지 업로드 요청"""

    title: str
    description: str | None = None
    tags: list[str] = []


class ImageAnalysisRequest(BaseModel):
    """이미지 분석 요청"""

    image_id: str
    analysis_type: str = "general"  # general, style, content, colors
    include_base64: bool = False


class ImagePromptRequest(BaseModel):
    """이미지 프롬프트 생성 요청"""

    image_id: str
    prompt_type: str = "description"  # description, style_guide, content_analysis
    language: str = "ko"


class AIGeneratedContentRequest(BaseModel):
    """AI 생성 콘텐츠 요청"""

    ai_instance_id: str
    processor_id: str
    title: str
    description: str | None = None
    content_type: str = "image"  # image, video, audio, text
    prompt: str | None = None
    model: str | None = None
    tags: list[str] = []
    metadata: dict | None = None
    image_base64: str | None = None


class ImageMetadata(BaseModel):
    """이미지 메타데이터"""

    id: str
    original_url: str
    local_path: str
    title: str
    description: str | None
    source: str
    width: int | None = None
    height: int | None = None
    file_size: int | None = None
    downloaded_at: str
    tags: list[str] = []


class ImageSearchResult(BaseModel):
    """이미지 검색 결과"""

    id: str
    url: str
    thumbnail: str
    title: str
    description: str
    source: str
    width: int
    height: int
    file_size: str
    license: str
    photographer: str | None = None


class ImageSearchResponse(BaseModel):
    """이미지 검색 응답"""

    success: bool
    results: list[dict[str, Any]]
    query: str
    count: int
    total_results: int
    current_page: int
    total_pages: int
    has_next: bool
    has_prev: bool


class AIContentMetadata(BaseModel):
    """AI 생성 콘텐츠 메타데이터"""

    id: str
    title: str
    description: str | None = None
    content_type: str
    local_path: str
    source: str = "ai_generated"
    generation_details: dict[str, Any]
    tags: list[str] = []
    metadata: dict[str, Any] = {}
    file_size: int
    created_at: str
