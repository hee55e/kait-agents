from __future__ import annotations

import io

from .base import ParserResult, safe_decode_bytes


class OdtParser:
    name = "odt"
    priority = 15

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".odt"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import odf  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        from odf import text
        from odf.opendocument import load

        with io.BytesIO(content) as bio:
            doc = load(bio)
        texts = []
        for p in doc.getElementsByType(text.P):
            try:
                texts.append(str(p))
            except Exception:
                continue
        return ParserResult(text="\n".join(texts), mime_hint="application/vnd.oasis.opendocument.text")


class XmlParser:
    name = "xml"
    priority = 10

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".xml"}

    @classmethod
    def is_available(cls) -> bool:
        try:
            import lxml  # noqa: F401

            return True
        except Exception:
            try:
                import xml  # noqa: F401

                return True
            except Exception:
                return False

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        # Prefer lxml if available for robustness; fallback to ElementTree
        try:
            from lxml import etree  # type: ignore

            root = etree.fromstring(content)
            text = etree.tostring(root, pretty_print=True, encoding="unicode")
            return ParserResult(text=text, mime_hint="application/xml")
        except Exception:
            try:
                import xml.etree.ElementTree as ET

                root = ET.fromstring(safe_decode_bytes(content))
                text = ET.tostring(root, encoding="unicode")
                return ParserResult(text=text, mime_hint="application/xml")
            except Exception:
                return ParserResult(text=safe_decode_bytes(content), mime_hint="application/xml")


class MarkdownPassthrough:
    name = "markdown"
    priority = 10

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".md"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        return ParserResult(text=safe_decode_bytes(content), mime_hint="text/markdown")
