"""Execution units for multimodal asset/document/image handling."""

from .assets import resolve_local_assets
from .document import parse_document_attachments, parse_document_attachments_async
from .image import extract_image_data_urls, extract_media_parts, optimize_image_for_model

__all__ = [
    "resolve_local_assets",
    "parse_document_attachments",
    "parse_document_attachments_async",
    "extract_image_data_urls",
    "extract_media_parts",
    "optimize_image_for_model",
]
