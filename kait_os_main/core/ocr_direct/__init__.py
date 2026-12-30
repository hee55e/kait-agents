"""
OCR Direct - Optical Character Recognition Infrastructure

Provides abstracted interface for various OCR service providers.
Supports cloud services (Google Vision, Azure, AWS) and local engines (Tesseract).

Usage:
    from kait_os_main.core.ocr_direct import get_ocr_provider, BaseOCRProvider

    provider = get_ocr_provider("google_vision", api_key="...")
    result = await provider.extract_text(image_bytes)
    print(result.text)
"""

from .base import (
    BaseOCRProvider,
    OCRBlock,
    OCRBoundingBox,
    OCRLanguage,
    OCRResult,
)
from .providers import get_ocr_provider, list_ocr_providers

__all__ = [
    "BaseOCRProvider",
    "OCRResult",
    "OCRBlock",
    "OCRBoundingBox",
    "OCRLanguage",
    "get_ocr_provider",
    "list_ocr_providers",
]
