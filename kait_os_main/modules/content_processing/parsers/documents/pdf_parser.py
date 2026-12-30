from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

from ..base import ParserResult

_PDF_CHAR_TRANSLATION = str.maketrans(
    {
        "\u00a0": " ",
        "\u00ad": "",
        "\u2007": " ",
        "\u202f": " ",
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
    }
)
_SENTENCE_ENDINGS = (".", "!", "?", ":", ";", ")", "]", "}", '"', "'")
_LIST_PREFIX_RE = re.compile(r"^(?:[-*•]|(?:\d+|[A-Za-z])[.)])\s+")
_WORD_RE = re.compile(r"\w+", flags=re.UNICODE)


@dataclass(slots=True)
class _PdfExtractionCandidate:
    engine: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    quality_score: float = 0.0


def _normalize_pdf_block_text(text: str) -> str:
    return _normalize_pdf_text(text, preserve_line_breaks=True)


def _normalize_pdf_text(text: str, *, preserve_line_breaks: bool = False) -> str:
    if not text:
        return ""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    normalized = normalized.translate(_PDF_CHAR_TRANSLATION)
    normalized = re.sub(r"[ \t\f\v]+\n", "\n", normalized)
    normalized = re.sub(r"\n[ \t\f\v]+", "\n", normalized)
    normalized = re.sub(r"[ \t\f\v]{2,}", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)

    paragraphs: list[str] = []
    for raw_paragraph in re.split(r"\n{2,}", normalized):
        lines = [line.strip() for line in raw_paragraph.splitlines() if line.strip()]
        if not lines:
            continue
        paragraphs.append(_merge_wrapped_lines(lines, preserve_line_breaks=preserve_line_breaks))

    return "\n\n".join(paragraphs).strip()


def _merge_wrapped_lines(lines: list[str], *, preserve_line_breaks: bool) -> str:
    merged: list[str] = [lines[0]]
    for line in lines[1:]:
        previous = merged[-1]

        if previous.endswith("-") and line[:1].islower():
            merged[-1] = previous[:-1] + line.lstrip()
            continue

        if not preserve_line_breaks and _should_join_pdf_lines(previous, line):
            merged[-1] = f"{previous.rstrip()} {line.lstrip()}"
            continue

        merged.append(line)

    return "\n".join(merged)


def _should_join_pdf_lines(previous: str, current: str) -> bool:
    if not previous or not current:
        return False
    if _looks_like_list_item(previous) or _looks_like_list_item(current):
        return False
    if previous.endswith(_SENTENCE_ENDINGS):
        return False
    if previous.endswith((",", "(", "[", "{", "/")):
        return True
    if current[:1].islower():
        return True
    if len(previous) >= 80 and not current[:1].isupper():
        return True
    return False


def _looks_like_list_item(text: str) -> bool:
    return bool(_LIST_PREFIX_RE.match(text.strip()))


def _fragmented_line_ratio(text: str) -> float:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return 1.0
    fragmented = sum(1 for line in lines if len(line) <= 3)
    return fragmented / len(lines)


def _score_pdf_text_quality(text: str) -> float:
    stripped = text.strip()
    if not stripped:
        return float("-inf")

    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if not lines:
        return float("-inf")

    words = _WORD_RE.findall(stripped)
    visible_chars = [char for char in stripped if not char.isspace()]
    visible_count = len(visible_chars)
    if visible_count == 0:
        return float("-inf")

    avg_line_len = sum(len(line) for line in lines) / len(lines)
    weird_count = stripped.count("\ufffd")
    fragmented_ratio = _fragmented_line_ratio(stripped)
    blank_runs = stripped.count("\n\n")

    score = 0.0
    score += min(len(words), 4000) * 1.5
    score += min(avg_line_len, 120.0)
    score += min(visible_count / 150.0, 60.0)
    score -= weird_count * 35.0
    score -= fragmented_ratio * 120.0
    score -= blank_runs * 1.5
    return score


def _should_compare_with_pdfminer(candidate: _PdfExtractionCandidate) -> bool:
    text = candidate.text.strip()
    if not text:
        return True
    if len(text) < 240:
        return True
    if "\ufffd" in text:
        return True
    if _fragmented_line_ratio(text) >= 0.2:
        return True
    return candidate.quality_score < 140.0


def _choose_best_candidate(candidates: list[_PdfExtractionCandidate]) -> _PdfExtractionCandidate:
    return max(candidates, key=lambda item: (item.quality_score, len(item.text)))


def _extract_pymupdf_page_text(page: Any) -> str:
    blocks: list[Any] = []
    try:
        blocks = list(page.get_text("blocks", sort=True) or [])
    except TypeError:
        try:
            blocks = list(page.get_text("blocks") or [])
        except Exception:
            blocks = []
    except Exception:
        blocks = []

    block_texts: list[str] = []
    for block in blocks:
        if not isinstance(block, (list, tuple)) or len(block) < 5:
            continue
        block_type = block[6] if len(block) > 6 else 0
        if block_type not in (0, None):
            continue
        text = _normalize_pdf_block_text(str(block[4] or ""))
        if text:
            block_texts.append(text)

    if block_texts:
        return "\n\n".join(block_texts)

    try:
        fallback = page.get_text(sort=True)
    except TypeError:
        fallback = page.get_text()
    return str(fallback or "")


def _extract_with_pymupdf(content: bytes) -> _PdfExtractionCandidate:
    import fitz

    doc = fitz.open(stream=content, filetype="pdf")
    page_texts: list[str] = []
    pages: list[dict[str, Any]] = []
    warnings: list[str] = []
    page_count = int(getattr(doc, "page_count", 0) or 0)
    try:
        for page_number, page in enumerate(doc, start=1):
            rect = getattr(page, "rect", None)
            width = float(getattr(rect, "width", 0) or 0) or None
            height = float(getattr(rect, "height", 0) or 0) or None
            try:
                page_text = _normalize_pdf_text(_extract_pymupdf_page_text(page))
            except Exception:
                warnings.append(f"page_{page_number}_extract_failed")
                page_text = ""
            if page_text:
                page_texts.append(page_text)
            pages.append(
                _build_pdf_page_payload(
                    page_number=page_number,
                    text=page_text,
                    extractor="pymupdf",
                    width=width,
                    height=height,
                )
            )
    finally:
        doc.close()

    text = "\n\n".join(page_texts).strip()
    candidate = _PdfExtractionCandidate(
        engine="pymupdf",
        text=text,
        metadata={
            "pages": page_count,
            "document": _build_pdf_document_payload(
                page_count=page_count,
                pages=pages,
                extractor="pymupdf",
            ),
        },
        warnings=warnings,
    )
    candidate.quality_score = _score_pdf_text_quality(candidate.text)
    return candidate


def _extract_with_pdfminer(content: bytes) -> _PdfExtractionCandidate:
    from pdfminer.high_level import extract_text

    raw_text = str(extract_text(io.BytesIO(content)) or "")
    raw_page_texts = [_normalize_pdf_text(part) for part in raw_text.split("\f") if part.strip()]
    text = _normalize_pdf_text(raw_text)
    page_count = 0
    try:
        import fitz

        doc = fitz.open(stream=content, filetype="pdf")
        try:
            page_count = int(getattr(doc, "page_count", 0) or 0)
        finally:
            doc.close()
    except Exception:
        page_count = 0
    pages = [
        _build_pdf_page_payload(
            page_number=idx,
            text=page_text,
            extractor="pdfminer",
        )
        for idx, page_text in enumerate(raw_page_texts or ([text] if text else []), start=1)
    ]
    candidate = _PdfExtractionCandidate(
        engine="pdfminer",
        text=text,
        metadata={
            "pages": page_count or len(pages),
            "document": _build_pdf_document_payload(
                page_count=page_count or len(pages),
                pages=pages,
                extractor="pdfminer",
            ),
        },
    )
    candidate.quality_score = _score_pdf_text_quality(candidate.text)
    return candidate


def _merge_candidate_metadata(
    best: _PdfExtractionCandidate,
    candidates: list[_PdfExtractionCandidate],
) -> dict[str, Any]:
    metadata = dict(best.metadata)
    metadata["extractor"] = best.engine
    page_count = next(
        (
            pages
            for candidate in candidates
            if candidate.metadata and (pages := int(candidate.metadata.get("pages") or 0)) > 0
        ),
        0,
    )
    metadata["pages"] = int(metadata.get("pages") or page_count)
    alternatives = [candidate.engine for candidate in candidates if candidate.engine != best.engine]
    if alternatives:
        metadata["fallback_candidates"] = alternatives
    return metadata


def _build_pdf_page_visual_payload(
    *,
    page_number: int,
    width: float | None = None,
    height: float | None = None,
) -> dict[str, Any]:
    visual: dict[str, Any] = {
        "kind": "page_image",
        "status": "jit_available",
        "source": "original_pdf",
        "page_number": page_number,
        "page_index": page_number - 1,
    }
    if width is not None:
        visual["width"] = float(width)
    if height is not None:
        visual["height"] = float(height)
    return visual


def _build_pdf_page_payload(
    *,
    page_number: int,
    text: str,
    extractor: str,
    width: float | None = None,
    height: float | None = None,
) -> dict[str, Any]:
    page: dict[str, Any] = {
        "page_number": page_number,
        "page_index": page_number - 1,
        "text": text,
        "char_count": len(text or ""),
        "citations": [
            {
                "page_number": page_number,
                "page_index": page_number - 1,
                "text_range": [0, len(text or "")],
                "source": "page_text",
            }
        ] if text else [],
        "visual": _build_pdf_page_visual_payload(page_number=page_number, width=width, height=height),
        "extractor": extractor,
    }
    if width is not None:
        page["width"] = float(width)
    if height is not None:
        page["height"] = float(height)
    return page


def _build_pdf_document_payload(
    *,
    page_count: int,
    pages: list[dict[str, Any]],
    extractor: str,
    visual_status: str = "jit_available",
) -> dict[str, Any]:
    total_text_chars = sum(int(page.get("char_count") or 0) for page in pages)
    return {
        "schema_version": 1,
        "kind": "document",
        "document_type": "pdf",
        "mime_type": "application/pdf",
        "page_count": int(page_count or len(pages)),
        "pages": pages,
        "citation_map": [
            {
                "page_number": page.get("page_number"),
                "page_index": page.get("page_index"),
                "text_range": [0, int(page.get("char_count") or 0)],
                "source": "page_text",
            }
            for page in pages
        ],
        "visual_status": visual_status,
        "text_extractor": extractor,
        "total_text_chars": total_text_chars,
    }


class PyMuPdfPdfParser:
    name = "pymupdf_pdf"
    priority = 100

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".pdf"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import fitz  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        warnings: list[str] = []
        try:
            primary = _extract_with_pymupdf(content)
        except Exception as exc:
            warnings.append(f"pymupdf_failed:{exc.__class__.__name__}")
            if not PdfMinerPdfParser.is_available():
                raise
            fallback = _extract_with_pdfminer(content)
            warnings.extend(fallback.warnings)
            return ParserResult(
                text=fallback.text,
                mime_hint="application/pdf",
                metadata=_merge_candidate_metadata(fallback, [fallback]),
                warnings=warnings,
            )

        candidates = [primary]
        warnings.extend(primary.warnings)

        if PdfMinerPdfParser.is_available() and _should_compare_with_pdfminer(primary):
            try:
                fallback = _extract_with_pdfminer(content)
            except Exception as exc:
                warnings.append(f"pdfminer_failed:{exc.__class__.__name__}")
            else:
                candidates.append(fallback)
                warnings.extend(fallback.warnings)

        best = _choose_best_candidate(candidates)
        return ParserResult(
            text=best.text,
            mime_hint="application/pdf",
            metadata=_merge_candidate_metadata(best, candidates),
            warnings=warnings,
        )


class PdfMinerPdfParser:
    name = "pdfminer_pdf"
    priority = 80

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".pdf"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            from pdfminer.high_level import extract_text  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        candidate = _extract_with_pdfminer(content)
        return ParserResult(
            text=candidate.text,
            mime_hint="application/pdf",
            metadata=_merge_candidate_metadata(candidate, [candidate]),
            warnings=candidate.warnings,
        )
