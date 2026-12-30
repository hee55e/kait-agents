"""Multimodal handler facade.

외부 계약(`MultimodalHandler.*`)은 유지하고,
내부 구현은 책임별 모듈로 분리한다.
"""

from .multimodal_parts import (
    MAX_FILE_SIZE_MB,
    build_multimodal_content,
    extract_image_data_urls,
    extract_media_parts,
    optimize_image_for_model,
    enrich_pdf_document_for_rag,
    materialize_pdf_document_pages,
    parse_document_attachments,
    parse_document_attachments_async,
    process_attachments,
    render_pdf_page_images,
    resolve_local_assets,
)


class MultimodalHandler:
    """멀티모달 콘텐츠 처리 facade."""

    MAX_FILE_SIZE_MB = MAX_FILE_SIZE_MB

    parse_document_attachments = staticmethod(parse_document_attachments)
    parse_document_attachments_async = staticmethod(parse_document_attachments_async)
    render_pdf_page_images = staticmethod(render_pdf_page_images)
    materialize_pdf_document_pages = staticmethod(materialize_pdf_document_pages)
    enrich_pdf_document_for_rag = staticmethod(enrich_pdf_document_for_rag)
    optimize_image_for_model = staticmethod(optimize_image_for_model)
    extract_image_data_urls = staticmethod(extract_image_data_urls)
    extract_media_parts = staticmethod(extract_media_parts)
    build_multimodal_content = staticmethod(build_multimodal_content)
    resolve_local_assets = staticmethod(resolve_local_assets)
    process_attachments = staticmethod(process_attachments)
