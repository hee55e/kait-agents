"""
KAIT SDK - Universal Content Format (UCF)

UCF는 텍스트와 멀티모달 데이터를 하나의 표현으로 통합합니다.
OpenAI, Anthropic 등 최신 LLM API의 content 구조와 호환됩니다.

UCF Rules:
    * 순수 텍스트는 문자열로 표현 (하위 호환성)
    * 멀티모달 콘텐츠는 content parts 리스트로 표현
    * Content parts는 {"type": "...", ...} 형태의 딕셔너리

이 모듈은 두 가지 역할을 합니다:
    1. TypedDict 기반 타입 정의 (타입 힌트용)
    2. 파트 생성 헬퍼 함수 (text_part, image_url_part 등)

런타임 유틸리티 함수(extract_text, to_content_parts 등)는
core.common.content에서 re-export합니다.
"""

from typing import Any, Literal, TypedDict, Union

# ============================================================================
# Core UCF 함수 re-export (Single Source of Truth)
# ============================================================================

# ============================================================================
# Content Part Types (TypedDict - 타입 힌트용)
# ============================================================================


class TextContentPart(TypedDict):
    """
    텍스트 콘텐츠 파트

    Example:
        {"type": "text", "text": "Hello, world!"}
    """

    type: Literal["text"]
    text: str


class ImageURLContentPart(TypedDict, total=False):
    """
    이미지 URL 콘텐츠 파트

    Example:
        {
            "type": "image_url",
            "image_url": {
                "url": "https://example.com/image.jpg",
                "detail": "auto"
            }
        }

    Or direct URL format:
        {
            "type": "image_url",
            "image_url": "https://example.com/image.jpg"
        }
    """

    type: Literal["image_url"]
    image_url: str | dict[str, Any]  # URL string or {"url": str, "detail"?: str}


class ImageBase64ContentPart(TypedDict):
    """
    이미지 Base64 콘텐츠 파트

    Example:
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": "base64_encoded_data..."
            }
        }
    """

    type: Literal["image"]
    source: dict[str, Any]  # {"type": "base64", "media_type": str, "data": str}


class AudioContentPart(TypedDict):
    """
    오디오 콘텐츠 파트

    Example:
        {
            "type": "audio",
            "audio": {
                "url": "https://example.com/audio.mp3",
                "duration": 10.5
            }
        }
    """

    type: Literal["audio"]
    audio: dict[str, Any]  # {"url": str, "duration"?: float}


class VideoContentPart(TypedDict):
    """
    비디오 콘텐츠 파트

    Example:
        {
            "type": "video",
            "video": {
                "url": "https://example.com/video.mp4",
                "duration": 30.0
            }
        }
    """

    type: Literal["video"]
    video: dict[str, Any]  # {"url": str, "duration"?: float}


class ToolUseContentPart(TypedDict):
    """
    도구 사용 콘텐츠 파트 (Anthropic Claude 스타일)

    Example:
        {
            "type": "tool_use",
            "id": "toolu_123",
            "name": "get_weather",
            "input": {"location": "Seoul"}
        }
    """

    type: Literal["tool_use"]
    id: str
    name: str
    input: dict[str, Any]


class ToolResultContentPart(TypedDict):
    """
    도구 결과 콘텐츠 파트 (Anthropic Claude 스타일)

    Example:
        {
            "type": "tool_result",
            "tool_use_id": "toolu_123",
            "content": "The weather in Seoul is sunny, 25°C"
        }
    """

    type: Literal["tool_result"]
    tool_use_id: str
    content: str


# ============================================================================
# Union Types
# ============================================================================

ContentPart = Union[
    TextContentPart,
    ImageURLContentPart,
    ImageBase64ContentPart,
    AudioContentPart,
    VideoContentPart,
    ToolUseContentPart,
    ToolResultContentPart,
    dict[str, Any],  # Fallback for custom types
]

UniversalContent = Union[str, list[ContentPart]]


# ============================================================================
# Helper Functions
# ============================================================================


def text_part(text: str) -> TextContentPart:
    """
    텍스트 파트 생성

    Args:
        text: 텍스트 내용

    Returns:
        텍스트 콘텐츠 파트

    Example:
        >>> text_part("Hello, world!")
        {"type": "text", "text": "Hello, world!"}
    """
    return {"type": "text", "text": text}


def image_url_part(url: str, detail: str | None = None) -> ImageURLContentPart:
    """
    이미지 URL 파트 생성

    Args:
        url: 이미지 URL
        detail: 디테일 수준 ("auto", "low", "high")

    Returns:
        이미지 URL 콘텐츠 파트

    Example:
        >>> image_url_part("https://example.com/image.jpg")
        {"type": "image_url", "image_url": "https://example.com/image.jpg"}

        >>> image_url_part("https://example.com/image.jpg", detail="high")
        {"type": "image_url", "image_url": {"url": "...", "detail": "high"}}
    """
    if detail:
        return {"type": "image_url", "image_url": {"url": url, "detail": detail}}
    return {"type": "image_url", "image_url": url}


def image_base64_part(data: str, media_type: str = "image/jpeg") -> ImageBase64ContentPart:
    """
    이미지 Base64 파트 생성

    Args:
        data: Base64 인코딩된 이미지 데이터
        media_type: MIME 타입 (기본값: "image/jpeg")

    Returns:
        이미지 Base64 콘텐츠 파트

    Example:
        >>> image_base64_part("iVBORw0KGgo...", "image/png")
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": "iVBORw0KGgo..."
            }
        }
    """
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


def audio_part(url: str, duration: float | None = None) -> AudioContentPart:
    """
    오디오 파트 생성

    Args:
        url: 오디오 URL
        duration: 재생 시간 (초)

    Returns:
        오디오 콘텐츠 파트
    """
    audio_data: dict[str, Any] = {"url": url}
    if duration is not None:
        audio_data["duration"] = duration
    return {"type": "audio", "audio": audio_data}


def video_part(url: str, duration: float | None = None) -> VideoContentPart:
    """
    비디오 파트 생성

    Args:
        url: 비디오 URL
        duration: 재생 시간 (초)

    Returns:
        비디오 콘텐츠 파트
    """
    video_data: dict[str, Any] = {"url": url}
    if duration is not None:
        video_data["duration"] = duration
    return {"type": "video", "video": video_data}


def _normalize_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return str(value)


def to_content_parts(value: UniversalContent) -> list[ContentPart]:
    """
    UCF를 content parts 리스트로 변환합니다.
    """
    if isinstance(value, list):
        parts: list[ContentPart] = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, dict):
                parts.append(item)
            else:
                parts.append(text_part(_normalize_text(item)))
        return parts

    if isinstance(value, dict):
        return [value]

    return [text_part(_normalize_text(value))]


def extract_text(value: UniversalContent) -> str:
    """
    UCF에서 텍스트만 추출합니다.
    """
    if isinstance(value, str):
        return value

    if isinstance(value, list):
        chunks: list[str] = []
        for item in value:
            if isinstance(item, dict) and item.get("type") == "text":
                chunks.append(_normalize_text(item.get("text")))
            elif isinstance(item, str):
                chunks.append(_normalize_text(item))
        return " ".join(chunk for chunk in chunks if chunk).strip()

    if isinstance(value, dict):
        if "text" in value:
            return _normalize_text(value.get("text"))
        if "content" in value:
            return extract_text(value.get("content"))

    return _normalize_text(value)


def is_multimodal(content: UniversalContent) -> bool:
    """
    멀티모달 여부 확인 (텍스트 외 파트 포함 여부).
    """
    if isinstance(content, str):
        return False

    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") != "text":
                return True

    return False
