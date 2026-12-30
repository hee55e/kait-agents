from __future__ import annotations

from typing import Any

PROVIDER_CATEGORIES: dict[str, dict[str, Any]] = {
    "common": {
        "name": "일반",
        "name_en": "Common",
        "order": 1,
        "description": "일반적인 용도의 도구 타입",
    },
    "advanced": {
        "name": "고급",
        "name_en": "Advanced",
        "order": 2,
        "description": "고급 사용자를 위한 도구 타입",
    },
    "system": {
        "name": "시스템",
        "name_en": "System",
        "order": 3,
        "description": "시스템 내부용 도구 타입",
        "hidden": True,
    },
}

OUTPUT_TYPES: list[dict[str, Any]] = [
    {
        "type": "text",
        "name": "Text (텍스트/JSON)",
        "description": "일반 텍스트 또는 JSON 응답",
        "icon": "file-text",
    },
    {
        "type": "image",
        "name": "Image (이미지)",
        "description": "이미지 생성 도구 (DALL-E, Midjourney 등). 실행 중 이미지 프리뷰 스켈레톤이 표시됩니다.",
        "icon": "image",
        "skeleton": True,
        "preview_config": {
            "dimensions_from_input": "size",
            "default_dimensions": {"width": 1024, "height": 1024},
            "format": "png",
        },
    },
    {
        "type": "video",
        "name": "Video (비디오)",
        "description": "비디오 생성 도구 (Sora, Veo 등). 실행 중 비디오 프리뷰 스켈레톤과 진행률이 표시됩니다.",
        "icon": "video",
        "skeleton": True,
        "preview_config": {
            "dimensions_from_input": "size",
            "duration_from_input": "seconds",
            "default_dimensions": {"width": 1280, "height": 720},
            "default_duration": 8,
            "format": "mp4",
        },
        "timing_config": {"estimated_seconds": 180, "show_progress_bar": True},
    },
    {
        "type": "audio",
        "name": "Audio (오디오)",
        "description": "오디오 생성 또는 처리 도구. 실행 중 웨이브폼 스켈레톤이 표시됩니다.",
        "icon": "audio-lines",
        "skeleton": True,
    },
]

TOOL_CATEGORIES: list[dict[str, str]] = [
    {"type": "custom", "name": "Custom", "description": "사용자 정의 도구"},
    {"type": "api", "name": "API", "description": "API 호출 도구"},
    {"type": "data", "name": "Data", "description": "데이터 처리 도구"},
    {"type": "utility", "name": "Utility", "description": "유틸리티 도구"},
    {"type": "ai", "name": "AI", "description": "AI 관련 도구"},
]
