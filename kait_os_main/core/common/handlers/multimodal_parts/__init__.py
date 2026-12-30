"""Internal multimodal implementation package facade."""

from .core.support import MAX_FILE_SIZE_MB
from .execution.assets import resolve_local_assets
from .execution.document import parse_document_attachments, parse_document_attachments_async
from .execution.image import extract_image_data_urls, extract_media_parts, optimize_image_for_model
from .execution.pdf_pages import enrich_pdf_document_for_rag, materialize_pdf_document_pages, render_pdf_page_images
from .flows.processing import build_multimodal_content, process_attachments

__all__ = [
    "MAX_FILE_SIZE_MB",
    "build_multimodal_content",
    "extract_image_data_urls",
    "extract_media_parts",
    "optimize_image_for_model",
    "parse_document_attachments",
    "parse_document_attachments_async",
    "render_pdf_page_images",
    "materialize_pdf_document_pages",
    "enrich_pdf_document_for_rag",
    "process_attachments",
    "resolve_local_assets",
]
