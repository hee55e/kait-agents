from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

# Import other parsers
from .archives import ArchiveLister  # noqa: F401
from .base import ParserResult  # noqa: F401
from .documents.emails_and_books import EmlParser, EpubParser  # noqa: F401
from .documents.docling_parser import DoclingDocumentParser  # noqa: F401
from .documents.hancom_parser import HwpParser, HwpxParser  # noqa: F401
from .documents.office_parsers import DocxParser, PptxParser, XlsxParser  # noqa: F401

# Import document parsers
from .documents.pdf_parser import PdfMinerPdfParser, PyMuPdfPdfParser  # noqa: F401
from .registry import registry  # noqa: F401
from .rtf_and_images import ImageOcrParser, RtfParser  # noqa: F401

# Import text parsers
from .text.text_like import CsvTsvParser, JsonParser, PlainTextParser, YamlParser  # noqa: F401

# Import web parsers
from .html_parser import HTMLParser  # noqa: F401
from .web.web_article import WebArticleParser  # noqa: F401
from .web.youtube import YouTubeUrlParser  # noqa: F401

# Import YouTube standard parser
try:
    from .web.youtube_standard import YouTubeStandardParser
except ImportError:
    YouTubeStandardParser = None


class UniversalFileParser:
    """Facade over per-type parsers via a small registry.

    - Keeps a single entrypoint while enabling easy addition/substitution of parsers
    - Returns (text, mime_hint) for compatibility with existing callers
    - Non-fatal parser issues are captured in ParserResult.warnings (not surfaced here)
    """

    _registered = False

    @classmethod
    def _ensure_registered(cls) -> None:
        if cls._registered:
            return
        # Register available parsers once
        parsers_to_register = [
            # Order does not matter; registry sorts by parser.priority
            PlainTextParser,
            JsonParser,
            YamlParser,
            CsvTsvParser,
            HTMLParser,
            DoclingDocumentParser,
            HwpParser,
            HwpxParser,
            PyMuPdfPdfParser,
            PdfMinerPdfParser,
            DocxParser,
            PptxParser,
            XlsxParser,
            ArchiveLister,
            EmlParser,
            EpubParser,
            RtfParser,
            ImageOcrParser,
            # URL parsers (pseudo extensions)
            WebArticleParser,
        ]

        youtube_parser_mode = str(os.getenv("KAIT_YOUTUBE_PARSER_MODE", "fast")).strip().lower()
        use_standard = youtube_parser_mode in {"standard", "detailed", "rich"}

        if use_standard and YouTubeStandardParser and YouTubeStandardParser.is_available():
            parsers_to_register.append(YouTubeStandardParser)
            logger.info("Using YouTube Standard Parser (mode=%s)", youtube_parser_mode)
        else:
            parsers_to_register.append(YouTubeUrlParser)
            logger.info("Using YouTube Basic Parser (mode=%s)", youtube_parser_mode or "fast")

        for parser in parsers_to_register:
            registry.register(parser)
        cls._registered = True

    @classmethod
    def parse_result(cls, filename: str, content: bytes) -> ParserResult:
        """Parse file content and preserve parser-owned structured metadata."""
        cls._ensure_registered()
        ext = (os.path.splitext(filename)[1] or "").lower()

        parser_candidates = registry.get_all(ext)
        if parser_candidates:
            empty_result: ParserResult | None = None
            last_success: ParserResult | None = None
            for parser_cls in parser_candidates:
                try:
                    result: ParserResult = parser_cls.parse(filename, content)
                except Exception:
                    continue
                last_success = result
                if result.text and result.text.strip():
                    return result
                if empty_result is None:
                    empty_result = result
            if empty_result is not None:
                return empty_result
            if last_success is not None:
                return last_success

        if parser_candidates:
            # Do NOT dump binary as text. Return empty body when all registered parsers fail.
            return ParserResult(text="", mime_hint="application/octet-stream")

        # Fallback only for clearly text-like extensions
        TEXT_EXTS = {
            ".txt",
            ".md",
            ".json",
            ".yaml",
            ".yml",
            ".csv",
            ".tsv",
            ".xml",
            ".html",
            ".htm",
            ".xhtml",
            ".ini",
            ".toml",
            ".py",
            ".js",
            ".ts",
            ".css",
            ".sql",
        }
        if ext in TEXT_EXTS:
            from .base import safe_decode_bytes

            text = safe_decode_bytes(content)
            return ParserResult(text=text, mime_hint="text/plain" if text else "application/octet-stream")

        return ParserResult(text="", mime_hint="application/octet-stream")

    @classmethod
    def parse(cls, filename: str, content: bytes) -> tuple[str, str]:
        """Backward-compatible text/mime projection over parse_result."""
        result = cls.parse_result(filename, content)
        return result.text, result.mime_hint
