"""PDF page image rendering/materialization helpers.

This module owns the local PDF page-image materialization slice for the
multimodal document pipeline. It renders selected pages from an original PDF
into PNG files under the existing ``/files`` static surface and returns
reference metadata. It does not own parser truth, provider-specific conversion,
or completed-history durability.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.interfaces.storage import StorageLocation
from kait_os_main.core.storage.router import StorageRouter

_PDF_MIME = "application/pdf"
_DEFAULT_DPI = 144
_MAX_PAGES_PER_RENDER = 12
_FILES_STORAGE_DOMAIN = "files"
_PARSED_TEXT_PART_RE = re.compile(r"^<PARSED TEXT FOR PAGE:\s*(\d+)\s*/\s*(\d+)>\s*\n?(.*)$", re.DOTALL)
_IMAGE_PART_RE = re.compile(r"^<IMAGE FOR PAGE:\s*(\d+)\s*/\s*(\d+)>\s*\n?(.*)$", re.DOTALL)


@lru_cache(maxsize=1)
def _default_files_storage_router() -> StorageRouter:
    return StorageRouter(
        locations=[
            StorageLocation(
                domain=_FILES_STORAGE_DOMAIN,
                provider="local",
                root=str(CoreConfig.FILES_DIR),
            )
        ]
    )


@dataclass(frozen=True)
class PdfPageRenderResult:
    page_number: int
    page_index: int
    key: str
    url: str
    mime_type: str
    width: int
    height: int
    dpi: int
    storage_domain: str = "files"

    def to_manifest(self) -> dict[str, Any]:
        return {
            "kind": "page_image",
            "status": "materialized",
            "source": "original_pdf",
            "page_number": self.page_number,
            "page_index": self.page_index,
            "storage_domain": self.storage_domain,
            "key": self.key,
            "url": self.url,
            "reference": self.url,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "dpi": self.dpi,
        }


def select_pdf_pages(
    page_count: int,
    page_range: list[int] | tuple[int, ...] | None,
    *,
    max_pages: int | None = _MAX_PAGES_PER_RENDER,
) -> list[int]:
    """1-based pages to render: ``page_range`` in order (in-range, de-duplicated) or the first pages."""
    if page_count <= 0:
        return []
    page_limit = page_count if max_pages is None else max_pages
    if page_range is None:
        candidates = list(range(1, min(page_count, page_limit) + 1))
    else:
        candidates = []
        for raw in page_range:
            try:
                page_number = int(raw)
            except (TypeError, ValueError):
                continue
            if 1 <= page_number <= page_count and page_number not in candidates:
                candidates.append(page_number)
            if len(candidates) >= page_limit:
                break
    return candidates


def _extract_original_file_reference(document: dict[str, Any]) -> str | None:
    original = document.get("original_file") if isinstance(document, dict) else None
    if isinstance(original, dict):
        for key in ("url", "reference", "file_url"):
            value = original.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for key in ("url", "reference", "file_url"):
        value = document.get(key) if isinstance(document, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _files_key_from_reference(reference: str) -> str | None:
    ref = str(reference or "").strip()
    if not ref:
        return None
    if ref.startswith("/files/"):
        return ref[len("/files/") :].lstrip("/")
    if ref.startswith("files/"):
        return ref[len("files/") :].lstrip("/")
    return None


def _guess_pdf_filename(document: dict[str, Any], reference: str | None) -> str:
    original = document.get("original_file") if isinstance(document, dict) else None
    candidates = []
    if isinstance(original, dict):
        candidates.extend([original.get("filename"), original.get("name")])
    candidates.extend([document.get("filename"), document.get("name")])
    if reference:
        try:
            candidates.append(PurePosixPath(reference.split("?", 1)[0]).name)
        except Exception:
            pass
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return PurePosixPath(candidate.strip()).name or "document.pdf"
    return "document.pdf"


def render_pdf_page_pngs(
    pdf_bytes: bytes,
    *,
    page_numbers: list[int],
    dpi: int,
) -> list[tuple[int, bytes, int, int]]:
    """Render 1-based pages to ``(page_number, png_bytes, width, height)``; storage is the caller's."""
    import fitz  # PyMuPDF

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    rendered: list[tuple[int, bytes, int, int]] = []
    try:
        zoom = max(float(dpi), 1.0) / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        for page_number in page_numbers:
            pix = doc.load_page(page_number - 1).get_pixmap(matrix=matrix, alpha=False)
            rendered.append((page_number, pix.tobytes("png"), int(pix.width), int(pix.height)))
    finally:
        doc.close()
    return rendered


def _render_pdf_pages_sync(
    pdf_bytes: bytes,
    *,
    page_numbers: list[int],
    dpi: int,
    document_digest: str,
    filename: str,
) -> list[tuple[PdfPageRenderResult, bytes]]:
    safe_stem = PurePosixPath(filename).stem or "document"
    rendered: list[tuple[PdfPageRenderResult, bytes]] = []
    for page_number, data, width, height in render_pdf_page_pngs(pdf_bytes, page_numbers=page_numbers, dpi=dpi):
        key = f"document_pages/{document_digest}/{safe_stem}-page-{page_number:04d}.png"
        rendered.append(
            (
                PdfPageRenderResult(
                    page_number=page_number,
                    page_index=page_number - 1,
                    key=key,
                    url=f"/files/{key}",
                    mime_type="image/png",
                    width=width,
                    height=height,
                    dpi=int(dpi),
                ),
                data,
            )
        )
    return rendered


async def materialize_pdf_document_pages(
    document: dict[str, Any],
    *,
    page_range: list[int] | tuple[int, ...] | None = None,
    include_text: bool = True,
    include_images: bool = True,
    dpi: int = _DEFAULT_DPI,
    max_pages: int | None = _MAX_PAGES_PER_RENDER,
    storage_router: Any | None = None,
) -> list[dict[str, Any]]:
    """Build selected page text/image parts from a PDF document manifest.

    Returned image parts point to ``/files`` references and are intentionally not
    base64-expanded here. ``resolve_local_assets`` performs the final JIT
    base64/data-url materialization immediately before provider invocation.

    ``page_count`` may be unknown for provider-boundary fallback documents that
    only have an original ``/files`` PDF reference. In that case the renderer is
    allowed to probe the PDF and the selected page set is derived from rendered
    visual refs. ``max_pages=None`` explicitly requests full-document coverage;
    missing page images are an error rather than a successful partial attachment.
    """
    if not isinstance(document, dict):
        return []

    pages = [page for page in list(document.get("pages") or []) if isinstance(page, dict)]
    page_count = int(document.get("page_count") or len(pages) or 0)
    selected_pages = select_pdf_pages(page_count, page_range, max_pages=max_pages) if page_count > 0 else []

    visual_by_page: dict[int, dict[str, Any]] = {}
    rendered_page_count = 0
    if include_images:
        render_page_range = selected_pages or page_range
        for visual in await render_pdf_page_images(
            document,
            page_range=render_page_range,
            dpi=dpi,
            max_pages=max_pages,
            storage_router=storage_router,
        ):
            page_number = int(visual.get("page_number") or 0)
            rendered_page_count = max(rendered_page_count, int(visual.get("page_count") or 0))
            if page_number:
                visual_by_page[page_number] = visual
        if page_count <= 0 and visual_by_page:
            page_count = rendered_page_count or max(visual_by_page)

    if not selected_pages:
        if page_range is not None and page_count > 0:
            selected_pages = select_pdf_pages(page_count, page_range, max_pages=max_pages)
        elif visual_by_page:
            selected_pages = sorted(visual_by_page)[:max_pages]
        elif page_count > 0:
            selected_pages = select_pdf_pages(page_count, None, max_pages=max_pages)
    if max_pages is None and include_images:
        expected_pages = select_pdf_pages(page_count, page_range, max_pages=None)
        if not expected_pages or set(visual_by_page) != set(expected_pages):
            raise ValueError("PDF page materialization incomplete; full document images required")
    if not selected_pages:
        return []

    page_by_number = {
        int(page.get("page_number") or (int(page.get("page_index") or 0) + 1)): page
        for page in pages
    }
    parts: list[dict[str, Any]] = []
    filename = _guess_pdf_filename(document, _extract_original_file_reference(document))
    for page_number in selected_pages:
        page = page_by_number.get(page_number, {})
        if include_text:
            page_text = str(page.get("text") or "").strip()
            if page_text:
                parts.append(
                    {
                        "type": "text",
                        "text": f"<PARSED TEXT FOR PAGE: {page_number} / {page_count}>\n{page_text}",
                        "document_page": page_number,
                        "filename": filename,
                    }
                )
        visual = visual_by_page.get(page_number)
        if include_images and visual:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": visual["url"], "detail": "auto"},
                    "filename": filename,
                    "document_page": page_number,
                    "mime_type": visual.get("mime_type") or "image/png",
                    "reference": visual.get("url"),
                    "source": "pdf_page_image",
                }
            )
            parts.append(
                {
                    "type": "text",
                    "text": f"<IMAGE FOR PAGE: {page_number} / {page_count}>\n{visual['url']}",
                    "document_page": page_number,
                    "filename": filename,
                }
            )
    return parts


def _coerce_positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _ensure_page_entry(pages: dict[int, dict[str, Any]], page_number: int) -> dict[str, Any]:
    return pages.setdefault(
        page_number,
        {
            "page_number": page_number,
            "page_index": page_number - 1,
        },
    )


def _visual_manifest_from_url(
    *,
    page_number: int,
    url: str,
    part: dict[str, Any] | None = None,
) -> dict[str, Any]:
    part = part if isinstance(part, dict) else {}
    visual: dict[str, Any] = {
        "kind": "page_image",
        "status": "materialized",
        "source": part.get("source") or "pdf_page_image",
        "page_number": page_number,
        "page_index": page_number - 1,
        "url": url,
        "reference": url,
        "mime_type": part.get("mime_type") or "image/png",
    }
    for key in ("width", "height", "dpi", "storage_domain", "key"):
        if key in part:
            visual[key] = part[key]
    return visual


def build_pdf_document_manifest_from_materialized_parts(
    document: dict[str, Any],
    parts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return document manifest enriched from this module's page materialization parts."""

    if not isinstance(document, dict):
        return document

    enriched = dict(document)
    pages: dict[int, dict[str, Any]] = {}
    materialized_page_numbers: set[int] = set()
    max_declared_page_count = _coerce_positive_int(enriched.get("page_count")) or 0

    for existing in list(enriched.get("pages") or []):
        if not isinstance(existing, dict):
            continue
        page_number = _coerce_positive_int(existing.get("page_number"))
        if not page_number and existing.get("page_index") is not None:
            try:
                page_index = int(existing.get("page_index"))
            except (TypeError, ValueError):
                page_index = -1
            if page_index >= 0:
                page_number = page_index + 1
        if not page_number:
            continue
        entry = _ensure_page_entry(pages, page_number)
        entry.update(existing)
        max_declared_page_count = max(max_declared_page_count, page_number)

    for part in parts:
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        page_number = _coerce_positive_int(part.get("document_page"))
        text = str(part.get("text") or "")

        parsed_match = _PARSED_TEXT_PART_RE.match(text)
        if parsed_match:
            page_number = page_number or int(parsed_match.group(1))
            materialized_page_numbers.add(page_number)
            max_declared_page_count = max(max_declared_page_count, int(parsed_match.group(2)))
            page_text = parsed_match.group(3).strip()
            entry = _ensure_page_entry(pages, page_number)
            if page_text:
                entry["text"] = page_text
                entry["char_count"] = len(page_text)
            continue

        image_match = _IMAGE_PART_RE.match(text)
        if image_match:
            page_number = page_number or int(image_match.group(1))
            materialized_page_numbers.add(page_number)
            max_declared_page_count = max(max_declared_page_count, int(image_match.group(2)))
            image_url = image_match.group(3).strip()
            if image_url:
                entry = _ensure_page_entry(pages, page_number)
                if "visual" not in entry:
                    entry["visual"] = _visual_manifest_from_url(
                        page_number=page_number,
                        url=image_url,
                        part=part,
                    )
            continue

        if part_type == "image_url" and page_number:
            materialized_page_numbers.add(page_number)
            image_payload = part.get("image_url") if isinstance(part.get("image_url"), dict) else {}
            image_url = str(image_payload.get("url") or part.get("reference") or "").strip()
            if image_url:
                _ensure_page_entry(pages, page_number)["visual"] = _visual_manifest_from_url(
                    page_number=page_number,
                    url=image_url,
                    part=part,
                )
                max_declared_page_count = max(max_declared_page_count, page_number)

    if not pages:
        return enriched

    ordered_pages = [pages[page_number] for page_number in sorted(pages)]
    citation_map: list[dict[str, Any]] = []
    total_text_chars = 0
    for page in ordered_pages:
        text = str(page.get("text") or "")
        char_count = int(page.get("char_count") or len(text))
        page["char_count"] = char_count
        if text:
            citation_map.append(
                {
                    "page_number": page["page_number"],
                    "page_index": page["page_index"],
                    "text_range": [total_text_chars, total_text_chars + char_count],
                    "source": "page_text",
                }
            )
            total_text_chars += char_count

    enriched["page_count"] = max(max_declared_page_count, ordered_pages[-1]["page_number"])
    enriched["pages"] = ordered_pages
    enriched["citation_map"] = citation_map
    enriched["total_text_chars"] = total_text_chars
    enriched["visual_status"] = enriched.get("visual_status") or "jit_available"
    materialization_policy = enriched.get("materialization_policy")
    if isinstance(materialization_policy, dict):
        materialization_policy = dict(materialization_policy)
        materialization_policy["materialized_page_count"] = len(materialized_page_numbers)
        materialization_policy["truncated"] = enriched["page_count"] > len(materialized_page_numbers)
        enriched["materialization_policy"] = materialization_policy
    return enriched


async def render_pdf_page_images(
    document: dict[str, Any],
    *,
    page_range: list[int] | tuple[int, ...] | None = None,
    dpi: int = _DEFAULT_DPI,
    max_pages: int | None = _MAX_PAGES_PER_RENDER,
    storage_router: Any | None = None,
) -> list[dict[str, Any]]:
    """Render selected PDF pages into /files PNG references.

    The input document manifest remains the structural SSOT. This function only
    materializes visual references and returns manifests suitable for replacing
    ``pages[].visual`` at JIT time.
    """
    if not isinstance(document, dict):
        return []
    reference = _extract_original_file_reference(document)
    file_key = _files_key_from_reference(reference or "")
    if not file_key:
        return []

    router = storage_router or _default_files_storage_router()
    files_storage = router.get_storage(_FILES_STORAGE_DOMAIN)
    if not await files_storage.exists(file_key):
        return []
    pdf_bytes = await files_storage.read_bytes(file_key)

    page_count = int(document.get("page_count") or 0)
    if page_count <= 0:
        try:
            import fitz

            probe = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                page_count = int(getattr(probe, "page_count", 0) or 0)
            finally:
                probe.close()
        except Exception:
            page_count = 0
    selected_pages = select_pdf_pages(page_count, page_range, max_pages=max_pages)
    if not selected_pages:
        return []

    filename = _guess_pdf_filename(document, reference)
    document_digest = hashlib.sha256(pdf_bytes).hexdigest()[:24]
    rendered = await asyncio.to_thread(
        _render_pdf_pages_sync,
        pdf_bytes,
        page_numbers=selected_pages,
        dpi=int(dpi),
        document_digest=document_digest,
        filename=filename,
    )

    results: list[dict[str, Any]] = []
    for result, image_bytes in rendered:
        if not await files_storage.exists(result.key):
            await files_storage.write_bytes(result.key, image_bytes)
        manifest = result.to_manifest()
        manifest["page_count"] = page_count
        results.append(manifest)
    return results


def enrich_pdf_document_for_rag(document: dict[str, Any], *, chunk_size: int = 1200) -> dict[str, Any]:
    """Return a document manifest with deterministic page chunks/citation hooks.

    This is a schema-level enrichment for downstream search/index owners. It does
    not write search indexes by itself.
    """
    if not isinstance(document, dict):
        return document
    enriched = dict(document)
    pages = []
    citation_map = list(enriched.get("citation_map") or [])
    for page in list(enriched.get("pages") or []):
        if not isinstance(page, dict):
            continue
        page_copy = dict(page)
        text = str(page_copy.get("text") or "")
        page_number = int(page_copy.get("page_number") or (int(page_copy.get("page_index") or 0) + 1))
        chunks: list[dict[str, Any]] = []
        if text:
            cursor = 0
            chunk_index = 0
            while cursor < len(text):
                end = min(len(text), cursor + max(1, int(chunk_size)))
                chunk_id = f"p{page_number:04d}-c{chunk_index:04d}"
                chunk = {
                    "chunk_id": chunk_id,
                    "page_number": page_number,
                    "page_index": page_number - 1,
                    "text_range": [cursor, end],
                    "text": text[cursor:end],
                    "bbox": None,
                    "section_heading": page_copy.get("section_heading"),
                    "table_refs": list(page_copy.get("table_refs") or []),
                    "source": "page_text",
                }
                chunks.append(chunk)
                citation_map.append(
                    {
                        "chunk_id": chunk_id,
                        "page_number": page_number,
                        "page_index": page_number - 1,
                        "text_range": [cursor, end],
                        "bbox": None,
                        "section_heading": chunk.get("section_heading"),
                        "table_refs": chunk.get("table_refs"),
                        "source": "page_text",
                    }
                )
                chunk_index += 1
                cursor = end
        page_copy["chunks"] = chunks
        page_copy.setdefault("layout", {"bbox": None, "section_heading": page_copy.get("section_heading"), "tables": []})
        pages.append(page_copy)
    enriched["pages"] = pages
    enriched["citation_map"] = citation_map
    enriched["rag"] = {
        "schema_version": 1,
        "chunk_size": int(chunk_size),
        "chunk_count": sum(len(page.get("chunks") or []) for page in pages if isinstance(page, dict)),
        "index_status": "manifest_ready",
    }
    return enriched
