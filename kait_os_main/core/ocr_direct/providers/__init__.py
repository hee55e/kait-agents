"""
OCR Direct Providers (manifest-based).
"""

from ..base import BaseOCRProvider
from ..registry import OCRProviderRegistry


def get_ocr_provider(provider_name: str, api_key: str = None, **kwargs) -> BaseOCRProvider:
    """
    Get an OCR provider instance.

    Args:
        provider_name: Name of the provider (google_vision, azure, tesseract)
        api_key: API key for cloud providers (not needed for tesseract)
        **kwargs: Additional provider-specific configuration

    Returns:
        Configured provider instance
    """
    return OCRProviderRegistry.get_instance().create_provider(provider_name, api_key=api_key, **kwargs)


def list_ocr_providers() -> list[str]:
    """List available OCR provider names"""
    return OCRProviderRegistry.get_instance().list_types()


__all__ = [
    "get_ocr_provider",
    "list_ocr_providers",
]
