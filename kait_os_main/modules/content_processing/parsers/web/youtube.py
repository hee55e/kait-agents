from __future__ import annotations

from ..base import ParserResult
from . import youtube_url_core as core


class YouTubeUrlParser:
    """Parses YouTube URLs by extracting transcript (if available).

    This is URL-based, not extension-based. We expose via a pseudo extension
    so UniversalFileParser can route when given a virtual filename ending with
    .yturl. Higher-level URL router should call this directly.
    """

    priority = 100

    @classmethod
    def is_available(cls) -> bool:
        try:
            import youtube_transcript_api  # noqa: F401

            return True
        except Exception:
            return False

    @classmethod
    def supported_extensions(cls) -> list[str]:
        return [".yturl"]

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        del filename
        url = core.decode_url_content(content)
        try:
            return core.parse_youtube_url(url, detailed=False)
        except Exception as e:
            return ParserResult(text=f"[YouTube parsing failed] {e}", mime_hint="text/plain", metadata={"source": url})
