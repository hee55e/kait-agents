"""
Parsers submodule for content processing
"""

from __future__ import annotations

from .archives import ArchiveLister  # noqa: F401
from .base import ParserResult
from .documents.docling_parser import DoclingDocumentParser  # noqa: F401
from .documents.emails_and_books import EmlParser, EpubParser, MsgParser  # noqa: F401
from .documents.office_parsers import DocxParser, PptxParser, XlsxParser  # noqa: F401
from .documents.pdf_parser import PdfMinerPdfParser, PyMuPdfPdfParser  # noqa: F401
from .odt_xml_markdown import MarkdownPassthrough, OdtParser, XmlParser  # noqa: F401
from .registry import registry
from .rtf_and_images import ImageOcrParser, RtfParser  # noqa: F401

# Import parsers from reorganized structure
from .html_parser import HTMLParser  # noqa: F401
from .text.text_like import CsvTsvParser, JsonParser, PlainTextParser, YamlParser  # noqa: F401
from .universal import UniversalFileParser
from .web.web_article import WebArticleParser  # noqa: F401
from .web.youtube import YouTubeUrlParser  # noqa: F401

# Import YouTube standard parser
try:
    from .web.youtube_standard import YouTubeStandardParser  # noqa: F401
except ImportError:
    pass  # Standard parser not available

__all__ = ["UniversalFileParser", "ParserResult", "registry"]
