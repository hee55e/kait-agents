from __future__ import annotations

from ..base import ParserResult
from ..html_parser import HTMLParser


class HtmlToTextParser:
    name = "html_to_text"
    priority = 20

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return HTMLParser.supported_extensions()

    @classmethod
    def is_available(cls) -> bool:
        return HTMLParser.is_available()

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        result = HTMLParser.parse(filename, content)
        if isinstance(result, ParserResult):
            return result
        text, mime = result
        return ParserResult(text=text, mime_hint=mime)
