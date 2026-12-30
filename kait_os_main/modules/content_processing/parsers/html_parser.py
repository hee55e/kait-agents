"""HTML document parser.

This parser is intentionally lightweight and deterministic for attachment
materialization. It avoids browser/network execution and converts HTML markup to
a compact text projection plus structured metadata. The richer document manifest
is created later by the multimodal attachment materialization layer.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any

from .base import ParserResult

try:  # Optional, preferred when available.
    from bs4 import BeautifulSoup  # type: ignore
except Exception:  # pragma: no cover - environment dependent optional import
    BeautifulSoup = None  # type: ignore

_SCRIPT_STYLE_RE = re.compile(r"<\s*(script|style|noscript|template)[^>]*>.*?<\s*/\s*\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_RE = re.compile(r"\n{3,}")
_TITLE_RE = re.compile(r"<\s*title[^>]*>(.*?)<\s*/\s*title\s*>", re.IGNORECASE | re.DOTALL)


def _decode_html_bytes(data: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "cp949", "euc-kr", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _normalize_text(text: str) -> str:
    text = text.replace("\xa0", " ")
    text = _WS_RE.sub(" ", text)
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return _BLANK_RE.sub("\n\n", text).strip()


def _append_anchor_urls_with_bs4(soup: Any) -> None:
    """Preserve visible HTML link targets in the flat text projection.

    The attachment parser owns a text-only, no-network HTML projection.  Dropping
    href values loses the only durable source URL once markup is stripped, so the
    visible anchor text is annotated in-place before ``get_text`` flattens the
    document.
    """

    for anchor in soup.find_all("a"):
        href = str(anchor.get("href") or "").strip()
        if not href:
            continue
        label = anchor.get_text(" ", strip=True)
        if not label or href in label:
            continue
        anchor.append(f" ({href})")


def _extract_text_with_bs4(html: str) -> tuple[str, str | None]:
    soup = BeautifulSoup(html, "html.parser")  # type: ignore[misc]
    for node in soup(["script", "style", "noscript", "template"]):
        node.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    _append_anchor_urls_with_bs4(soup)
    text = soup.get_text(" ", strip=True)
    return _normalize_text(text), title


def _extract_href_from_attrs(attrs: str) -> str | None:
    match = re.search(r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", attrs, flags=re.IGNORECASE)
    if not match:
        return None
    href = next((group for group in match.groups() if group), "")
    href = unescape(href).strip()
    return href or None


def _replace_anchor_with_href_text(attrs: str, body: str) -> str:
    href = _extract_href_from_attrs(attrs)
    label = _normalize_text(unescape(_TAG_RE.sub(" ", body)))
    if not href or not label or href in label:
        return f" {label or href} "
    return f" {label} ({href}) "


def _extract_text_with_regex(html: str) -> tuple[str, str | None]:
    title_match = _TITLE_RE.search(html)
    title = _normalize_text(unescape(title_match.group(1))) if title_match else None
    stripped = _SCRIPT_STYLE_RE.sub("\n", html)
    stripped = re.sub(
        r"<a\b([^>]*)>(.*?)</a\s*>",
        lambda match: _replace_anchor_with_href_text(match.group(1), match.group(2)),
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    stripped = re.sub(r"<\s*(br|p|div|li|tr|h[1-6]|section|article|header|footer)[^>]*>", "\n", stripped, flags=re.IGNORECASE)
    text = _TAG_RE.sub(" ", stripped)
    return _normalize_text(unescape(text)), title


class HTMLParser:
    """Parse HTML bytes into a safe flat text projection."""

    name = "html_parser"
    priority = 30
    supported_mimes = {"text/html", "application/xhtml+xml"}

    @classmethod
    def supported_extensions(cls) -> set[str]:
        return {".html", ".htm", ".xhtml"}

    @classmethod
    def is_available(cls) -> bool:
        return True

    @staticmethod
    def _parse_bytes(content: bytes) -> tuple[str, str]:
        html = _decode_html_bytes(content)
        if BeautifulSoup is not None:
            text, title = _extract_text_with_bs4(html)
        else:
            text, title = _extract_text_with_regex(html)
        metadata_lines = []
        if title:
            metadata_lines.append(f"# {title}")
        if text:
            metadata_lines.append(text)
        return "\n\n".join(metadata_lines).strip(), "text/html"

    @classmethod
    def parse(
        cls,
        content_or_filename: bytes | bytearray | str,
        content: bytes | bytearray | None = None,
        *,
        filename: str | None = None,
        **_: Any,
    ) -> ParserResult | tuple[str, str]:
        """Parse HTML via the FileParser interface while preserving legacy callers.

        UniversalFileParser calls ``parse(filename, content)`` and expects
        ``ParserResult``. Older direct tests/tools call ``parse(content,
        filename=...)`` and expect ``(text, mime)``.
        """

        if isinstance(content_or_filename, (bytes, bytearray)) and content is None:
            _ = filename
            return cls._parse_bytes(bytes(content_or_filename))

        if content is None:
            data = b""
        else:
            data = bytes(content)
        text, mime = cls._parse_bytes(data)
        return ParserResult(text=text, mime_hint=mime)
