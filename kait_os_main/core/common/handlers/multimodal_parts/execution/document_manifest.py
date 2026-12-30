"""Generic document manifest helpers for attachment materialization.

PDF has a richer dedicated manifest owner in the parser/page materializer. This
module supplies the common fallback manifest for non-PDF document-like
attachments when a parser can only provide flat text or when parsing fails.
It intentionally keeps large parsed text out of the manifest to avoid duplicating
prompt/history payloads; the flat text projection remains owned by
``parsed_text`` in the attachment parse result.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

_DOCUMENT_EXTENSION_TYPES: dict[str, str] = {
    ".txt": "text",
    ".text": "text",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".jsonl": "jsonl",
    ".html": "html",
    ".htm": "html",
    ".hwp": "hwp",
    ".hwpx": "hwpx",
    ".doc": "doc",
    ".docx": "docx",
    ".ppt": "ppt",
    ".pptx": "pptx",
    ".xls": "xls",
    ".xlsx": "xlsx",
    ".csv": "csv",
    ".epub": "epub",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".tgz": "archive",
    ".rar": "archive",
    ".7z": "archive",
    ".pdf": "pdf",
}

_DOCUMENT_MIME_TYPES: dict[str, str] = {
    "text/plain": "text",
    "text/markdown": "markdown",
    "application/json": "json",
    "application/x-ndjson": "jsonl",
    "text/html": "html",
    "application/xhtml+xml": "html",
    "text/csv": "csv",
    "application/pdf": "pdf",
    "application/haansofthwp": "hwp",
    "application/haansofthwpx": "hwpx",
    "application/vnd.hancom.hwp": "hwp",
    "application/vnd.hancom.hwpx": "hwpx",
    "application/x-hwp": "hwp",
    "application/x-hwpx": "hwpx",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/epub+zip": "epub",
    "application/zip": "archive",
    "application/x-zip-compressed": "archive",
    "application/x-tar": "archive",
    "application/gzip": "archive",
    "application/x-7z-compressed": "archive",
    "application/vnd.rar": "archive",
}

_TEXTUAL_TYPES = {"text", "markdown", "json", "jsonl", "html", "csv"}
_ARCHIVE_TYPES = {"archive"}


def infer_document_type(filename: str | None = None, mime: str | None = None) -> str | None:
    """Infer a stable document_type for parser/materializer metadata."""
    normalized_mime = str(mime or "").split(";", 1)[0].strip().lower()
    if normalized_mime in _DOCUMENT_MIME_TYPES:
        return _DOCUMENT_MIME_TYPES[normalized_mime]

    name = str(filename or "").strip()
    suffix = PurePosixPath(name).suffix.lower() if name else ""
    return _DOCUMENT_EXTENSION_TYPES.get(suffix)


def is_document_like_attachment(filename: str | None = None, mime: str | None = None) -> bool:
    return infer_document_type(filename=filename, mime=mime) is not None


def _safe_original_file_payload(
    *,
    filename: str | None,
    mime: str | None,
    url: str | None,
    has_inline_content: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "filename": filename or "document",
        "mime_type": mime or "application/octet-stream",
        "inline_content_available": bool(has_inline_content),
    }
    if isinstance(url, str) and url:
        payload["url"] = url
        payload["reference"] = url
    return payload


def build_attachment_document_manifest(
    *,
    filename: str | None,
    mime: str | None,
    url: str | None = None,
    parsed_text: str | None = None,
    parser: str | None = None,
    status: str | None = None,
    error: str | None = None,
    truncated: bool | None = None,
    char_count: int | None = None,
    metadata: dict[str, Any] | None = None,
    has_inline_content: bool = False,
) -> dict[str, Any] | None:
    """Build a compact structured manifest for non-PDF parser results.

    The manifest is metadata, not prompt payload. It records provenance,
    parser/fallback status, and whether a flat text projection exists without
    duplicating full parsed text.
    """
    document_type = infer_document_type(filename=filename, mime=mime)
    if not document_type:
        return None

    meta = metadata if isinstance(metadata, dict) else {}
    text = str(parsed_text or "")
    count = int(char_count if char_count is not None else len(text))
    parse_status = str(status or "unknown")
    visual_status = "not_applicable" if document_type in _TEXTUAL_TYPES else "not_materialized"
    if document_type in _ARCHIVE_TYPES:
        visual_status = "container_only"

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "kind": "document",
        "document_type": document_type,
        "filename": filename or "document",
        "mime_type": mime or "application/octet-stream",
        "original_file": _safe_original_file_payload(
            filename=filename,
            mime=mime,
            url=url,
            has_inline_content=has_inline_content,
        ),
        "parse_status": parse_status,
        "text_extractor": parser or meta.get("parser") or None,
        "total_text_chars": count,
        "visual_status": visual_status,
        "structure_status": "flat_text_projection",
        "text_projection": {
            "available": bool(text),
            "owner": "parsed_text",
            "char_count": count,
            "truncated": bool(truncated),
        },
    }
    if error:
        manifest["error"] = str(error)
    if document_type in _TEXTUAL_TYPES and bool(text):
        manifest["sections"] = [
            {
                "section_id": "text-0000",
                "kind": "flat_text",
                "text_range": [0, count],
                "char_count": count,
            }
        ]
    if document_type in _ARCHIVE_TYPES:
        manifest["container"] = {
            "kind": "archive",
            "entries_status": meta.get("entries_status") or "parser_projection",
        }
    return manifest
