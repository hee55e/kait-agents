from __future__ import annotations

import io
import os
import re
from functools import lru_cache
from typing import Any

from ..base import ParserResult

_SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".xlsx"}
_MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_TRUE_VALUES = {"1", "true", "yes", "on"}


def _docling_enabled() -> bool:
    return str(os.getenv("KAIT_DOCLING_PARSER_ENABLED", "false")).strip().lower() in _TRUE_VALUES


def _normalize_docling_markdown(text: str) -> str:
    if not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+\n", "\n", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


@lru_cache(maxsize=1)
def _get_docling_converter() -> Any:
    from docling.datamodel.base_models import InputFormat
    from docling.document_converter import DocumentConverter

    return DocumentConverter(
        allowed_formats=[
            InputFormat.PDF,
            InputFormat.DOCX,
            InputFormat.PPTX,
            InputFormat.XLSX,
        ]
    )


def _docling_status_value(status: Any) -> str:
    value = getattr(status, "value", status)
    return str(value or "").strip().lower()


def _collect_docling_warnings(errors: Any) -> list[str]:
    warnings: list[str] = []
    for item in errors or []:
        message = getattr(item, "error_message", None)
        if not isinstance(message, str) or not message.strip():
            message = str(item)
        if message:
            warnings.append(message)
    return warnings


class DoclingDocumentParser:
    name = "docling_document"
    priority = 140

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return set(_SUPPORTED_EXTENSIONS)

    @classmethod
    def is_available(cls) -> bool:
        if not _docling_enabled():
            return False
        try:
            from docling.document_converter import DocumentConverter  # noqa: F401
            from docling.datamodel.base_models import DocumentStream  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        from docling.datamodel.base_models import DocumentStream

        ext = (os.path.splitext(filename)[1] or "").lower()
        converter = _get_docling_converter()
        stream = DocumentStream(name=filename, stream=io.BytesIO(content))
        result = converter.convert(stream, raises_on_error=False)

        status = _docling_status_value(getattr(result, "status", ""))
        if status not in {"success", "partial_success"}:
            raise ValueError(f"docling conversion failed: {status or 'unknown'}")

        document = getattr(result, "document", None)
        if document is None or not hasattr(document, "export_to_markdown"):
            raise ValueError("docling conversion returned no document")

        text = _normalize_docling_markdown(document.export_to_markdown())
        warnings = _collect_docling_warnings(getattr(result, "errors", None))

        metadata: dict[str, Any] = {"extractor": "docling", "format": "markdown"}
        pages = len(getattr(result, "pages", []) or [])
        if pages > 0:
            metadata["pages"] = pages
        if status == "partial_success":
            metadata["status"] = status

        return ParserResult(
            text=text,
            mime_hint=_MIME_BY_EXTENSION.get(ext, "application/octet-stream"),
            metadata=metadata,
            warnings=warnings,
        )
