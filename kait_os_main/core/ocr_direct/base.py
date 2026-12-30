"""
Base interfaces for OCR Direct providers.

Defines the abstraction layer for OCR service providers.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class OCRLanguage(str, Enum):
    """Common OCR language codes"""

    ENGLISH = "en"
    KOREAN = "ko"
    JAPANESE = "ja"
    CHINESE_SIMPLIFIED = "zh-CN"
    CHINESE_TRADITIONAL = "zh-TW"
    SPANISH = "es"
    FRENCH = "fr"
    GERMAN = "de"
    RUSSIAN = "ru"
    ARABIC = "ar"
    AUTO = "auto"


@dataclass
class OCRBoundingBox:
    """Bounding box for text region"""

    x: int
    y: int
    width: int
    height: int

    # Optional: polygon vertices for rotated text
    vertices: list[tuple[int, int]] | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }
        if self.vertices:
            result["vertices"] = self.vertices
        return result


@dataclass
class OCRBlock:
    """A block of detected text"""

    text: str
    confidence: float  # 0.0 to 1.0
    bounding_box: OCRBoundingBox | None = None
    block_type: str = "text"  # text, word, line, paragraph
    language: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "confidence": self.confidence,
            "bounding_box": self.bounding_box.to_dict() if self.bounding_box else None,
            "block_type": self.block_type,
            "language": self.language,
        }


@dataclass
class OCRResult:
    """Result from OCR extraction"""

    text: str  # Full extracted text
    confidence: float  # Overall confidence
    blocks: list[OCRBlock] = field(default_factory=list)
    languages_detected: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "confidence": self.confidence,
            "blocks": [b.to_dict() for b in self.blocks],
            "languages_detected": self.languages_detected,
            "metadata": self.metadata,
        }

    @property
    def word_count(self) -> int:
        return len(self.text.split())

    @property
    def line_count(self) -> int:
        return len(self.text.splitlines())


class BaseOCRProvider(ABC):
    """
    Abstract base class for OCR providers.

    Implementations should handle text extraction from images
    and optionally provide structured output with bounding boxes.
    """

    def __init__(self, api_key: str | None = None, **kwargs):
        self.api_key = api_key
        self.config = kwargs

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Unique identifier for this provider"""
        pass

    @property
    def supports_bounding_boxes(self) -> bool:
        """Whether provider returns text location information"""
        return True

    @property
    def supports_language_detection(self) -> bool:
        """Whether provider can detect text language"""
        return True

    @property
    def supported_languages(self) -> list[str]:
        """List of supported language codes"""
        return [lang.value for lang in OCRLanguage]

    @abstractmethod
    async def extract_text(self, image: bytes | str, languages: list[str] | None = None, **kwargs) -> OCRResult:
        """
        Extract text from an image.

        Args:
            image: Image bytes or file path
            languages: Hint for expected languages (optional)
            **kwargs: Provider-specific options

        Returns:
            OCRResult with extracted text and metadata
        """
        pass

    async def extract_text_from_pdf(
        self, pdf: bytes | str, pages: list[int] | None = None, languages: list[str] | None = None, **kwargs
    ) -> list[OCRResult]:
        """
        Extract text from PDF pages.

        Default implementation raises NotImplementedError.
        Providers with PDF support should override.

        Args:
            pdf: PDF bytes or file path
            pages: Specific pages to process (None = all)
            languages: Hint for expected languages

        Returns:
            List of OCRResult, one per page
        """
        raise NotImplementedError(f"{self.provider_name} does not support PDF OCR")

    async def extract_structured(self, image: bytes | str, **kwargs) -> dict[str, Any]:
        """
        Extract structured data (tables, forms, etc.)

        Default implementation falls back to basic text extraction.
        Providers with document intelligence should override.

        Returns:
            Dict with structured content (tables, key-value pairs, etc.)
        """
        result = await self.extract_text(image, **kwargs)
        return {
            "text": result.text,
            "type": "unstructured",
        }
