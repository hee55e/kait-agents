"""
Standard YouTube parser.

기존 클래스/엔트리포인트 계약은 유지하고,
실제 파싱 엔진은 youtube_url_core(SSOT)로 단일화한다.
"""

from __future__ import annotations

import logging

from ..base import ParserResult
from . import youtube_url_core as core

logger = logging.getLogger(__name__)


class YouTubeStandardParser:
    """YouTube standard parser facade."""

    priority = 100

    @classmethod
    def is_available(cls) -> bool:
        try:
            import youtube_transcript_api  # noqa: F401

            return True
        except Exception:
            logger.warning("youtube-transcript-api not installed")
            return False

    @classmethod
    def supported_extensions(cls) -> list[str]:
        return [".yturl", ".youtube"]

    @classmethod
    def extract_video_id(cls, url: str) -> str | None:
        return core.extract_video_id(url)

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        del filename
        url = core.decode_url_content(content)
        if not url or not url.startswith(("http://", "https://")):
            return ParserResult(
                text="[YouTube Parser] Invalid URL",
                mime_hint="text/plain",
                metadata={"error": "Invalid URL"},
            )

        try:
            return core.parse_youtube_url(url, detailed=True)
        except Exception as exc:
            logger.error("YouTube standard parsing failed: %s", exc)
            return ParserResult(
                text=f"[YouTube Parser Error] {exc}",
                mime_hint="text/plain",
                metadata={"url": url, "error": str(exc)},
            )
