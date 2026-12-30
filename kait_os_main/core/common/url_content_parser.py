from __future__ import annotations

import logging

from kait_os_main.core.common.unicode_safety import strip_invisible_carriers
from kait_os_main.modules.content_processing.parsers import UniversalFileParser
from kait_os_main.modules.content_processing.parsers.web.youtube_url_core import (
    is_youtube_url,
    parse_youtube_url,
    pseudo_filename_for_url,
)
from kait_os_main.core.runtime.service_ports import parse_url_with_service

logger = logging.getLogger(__name__)


def _has_parsed_text(text: str | None) -> bool:
    return bool(isinstance(text, str) and text.strip())


def _parse_with_universal_parser(url: str) -> tuple[str, str]:
    pseudo_name = pseudo_filename_for_url(url)
    return UniversalFileParser.parse(pseudo_name, url.encode("utf-8"))


def _parse_youtube_direct(url: str) -> tuple[str, str] | None:
    if not is_youtube_url(url):
        return None
    try:
        result = parse_youtube_url(url)
    except Exception as exc:
        logger.warning("[url_content_parser] Direct YouTube parser failed for %s: %s", url, exc)
        return f"[YouTube parsing failed] {exc}", "text/plain"
    return result.text, result.mime_hint


def parse_url_content(url: str) -> tuple[str, str]:
    """Parse URL content with service contract first, then non-empty fallbacks.

    The runtime service port remains the primary owner, but an empty text body is
    not a useful terminal URL-parse result for prompt expansion. Treat it like a
    soft miss and try the local pseudo-extension parser before surfacing empty
    content to callers.

    Every branch below returns third-party text, so the result passes through
    ``strip_invisible_carriers`` once at the end: a fetched page or transcript is
    untrusted data, and runs of variation selectors or fillers carry instructions a
    reader cannot see. Line structure is preserved because it is evidence.
    """
    text, mime = _parse_url_content_uncarried(url)
    return strip_invisible_carriers(text), mime


def _parse_url_content_uncarried(url: str) -> tuple[str, str]:
    service_result: tuple[str, str] | None = None
    try:
        service_result = parse_url_with_service(url)
        service_text, service_mime = service_result
        if _has_parsed_text(service_text):
            return service_text, service_mime
        logger.debug("[url_content_parser] Service parser returned empty content for %s", url)
    except Exception as exc:
        logger.debug("[url_content_parser] Service parser failed for %s: %s", url, exc)

    fallback_result: tuple[str, str] | None = None
    try:
        fallback_result = _parse_with_universal_parser(url)
        fallback_text, fallback_mime = fallback_result
        if _has_parsed_text(fallback_text):
            return fallback_text, fallback_mime
        logger.debug("[url_content_parser] Universal parser returned empty content for %s", url)
    except Exception as exc:
        logger.debug("[url_content_parser] Universal parser failed for %s: %s", url, exc)

    youtube_result = _parse_youtube_direct(url)
    if youtube_result is not None:
        youtube_text, youtube_mime = youtube_result
        if _has_parsed_text(youtube_text):
            return youtube_text, youtube_mime

    if fallback_result is not None:
        return fallback_result
    if service_result is not None:
        return service_result

    # Preserve the previous failure surface when both primary and fallback
    # paths raised before producing any result.
    return _parse_with_universal_parser(url)
