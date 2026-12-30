from __future__ import annotations

import logging
import os
import re
from html import unescape
from typing import Any, NamedTuple

from kait_os_main.core.common.attachment_parsing_policy import extract_url_hint_from_text

from ..base import ParserResult
from .go_bridge import parse_web_url_with_go
from .youtube_url_core import is_youtube_url

logger = logging.getLogger(__name__)

_HTML_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>")
_HTML_TAG_RE = re.compile(r"(?is)<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[0-9A-Za-z_]+|[가-힣]+")

# Generic UI/feedback markers that should not dominate extracted article body.
_NOISE_MARKERS = (
    "thumb-up",
    "thumb-down",
    "easytounderstand",
    "solvedmyproblem",
    "missingtheinformationineed",
    "toocomplicatedtoomanysteps",
    "translationissue",
    "samplescodeissue",
)

_GO_FAST_ACCEPT_SCORE = 0.64
_MIN_CANDIDATE_SCORE = 0.22


class _ExtractionCandidate(NamedTuple):
    text: str
    engine: str
    score: float
    mime_hint: str
    metadata: dict[str, Any]


def _extract_url_from_content(content: bytes) -> str:
    text = (content or b"").decode("utf-8", errors="ignore").strip()
    return extract_url_hint_from_text(text) or text


def _normalize_extracted_text(raw_text: str | None) -> str:
    if not isinstance(raw_text, str):
        return ""
    text = unescape(raw_text)
    if "<" in text and ">" in text:
        text = _HTML_SCRIPT_STYLE_RE.sub(" ", text)
        text = _HTML_TAG_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def _looks_like_noise_payload(text: str) -> bool:
    normalized = text.strip()
    if not normalized:
        return True

    lowered = normalized.lower()
    marker_hits = sum(1 for marker in _NOISE_MARKERS if marker in lowered)
    if marker_hits >= 1 and "[[" in lowered and "]]" in lowered and len(normalized) <= 1000:
        return True
    if marker_hits >= 2 and len(normalized) <= 900:
        return True

    # Structural noise heuristic: high bracket density with dense delimiters.
    structural_chars = sum(normalized.count(ch) for ch in "[]{}")
    structural_ratio = structural_chars / max(len(normalized), 1)
    if structural_ratio >= 0.08 and normalized.count(",") >= 12:
        return True
    return False


def _score_extracted_text(text: str) -> float:
    normalized = text.strip()
    if not normalized or normalized == "(No content extracted)":
        return 0.0
    if _looks_like_noise_payload(normalized):
        return 0.0

    lowered = normalized.lower()
    length = len(normalized)
    alpha_chars = sum(1 for ch in normalized if ch.isalpha())
    digit_chars = sum(1 for ch in normalized if ch.isdigit())
    punctuation_chars = sum(1 for ch in normalized if ch in ".!?;:")
    tokens = _WORD_RE.findall(lowered)
    unique_ratio = (len(set(tokens)) / len(tokens)) if tokens else 0.0

    length_score = min(length / 1800.0, 1.0)
    punctuation_score = min(punctuation_chars / 10.0, 1.0)
    alpha_ratio = alpha_chars / max(length, 1)
    alpha_score = min(max((alpha_ratio - 0.20) / 0.55, 0.0), 1.0)
    diversity_score = min(max(unique_ratio, 0.0), 1.0)

    marker_hits = sum(1 for marker in _NOISE_MARKERS if marker in lowered)
    bracket_ratio = sum(normalized.count(ch) for ch in "[]{}") / max(length, 1)
    digit_ratio = digit_chars / max(length, 1)
    penalty = 0.0
    if marker_hits > 0:
        penalty += min(0.45, marker_hits * 0.15)
    if bracket_ratio > 0.04:
        penalty += min(0.45, (bracket_ratio - 0.04) * 6.0)
    if digit_ratio > 0.25:
        penalty += min(0.20, (digit_ratio - 0.25) * 1.4)

    score = (
        0.40 * length_score
        + 0.20 * punctuation_score
        + 0.20 * alpha_score
        + 0.20 * diversity_score
        - penalty
    )
    return max(0.0, min(score, 1.0))


def _build_candidate(
    *,
    text: str,
    engine: str,
    metadata: dict[str, Any],
    mime_hint: str = "text/html",
) -> _ExtractionCandidate | None:
    normalized = _normalize_extracted_text(text)
    if not normalized:
        return None

    score = _score_extracted_text(normalized)
    if score < _MIN_CANDIDATE_SCORE:
        return None

    meta = dict(metadata)
    meta["engine"] = engine
    meta["quality_score"] = round(score, 3)
    return _ExtractionCandidate(
        text=normalized,
        engine=engine,
        score=score,
        mime_hint=mime_hint or "text/html",
        metadata=meta,
    )


def _is_youtube_url(url: str) -> bool:
    return is_youtube_url(url)


def _prefer_standard_youtube_parser() -> bool:
    mode = str(os.getenv("KAIT_YOUTUBE_PARSER_MODE", "fast")).strip().lower()
    return mode in {"standard", "detailed", "rich"}


class WebArticleParser:
    """Extracts main text from web pages using trafilatura, with fallback.

    URL-based via pseudo extension .url. Higher layer should pass the URL as
    content bytes.
    """

    priority = 90

    @classmethod
    def is_available(cls) -> bool:
        try:
            import trafilatura  # noqa: F401

            return True
        except Exception:
            # still allow fallback via readability if installed later
            return True

    @classmethod
    def supported_extensions(cls) -> list[str]:
        return [".url"]

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        url = _extract_url_from_content(content)
        meta = {"source": url}
        candidates: list[_ExtractionCandidate] = []

        if _is_youtube_url(url):
            # .url/.webloc에 담긴 YouTube 링크는 자막 파서로 위임한다.
            if _prefer_standard_youtube_parser():
                try:
                    from .youtube_standard import YouTubeStandardParser

                    if YouTubeStandardParser.is_available():
                        return YouTubeStandardParser.parse("link.yturl", url.encode("utf-8"))
                except Exception:
                    pass
            try:
                from .youtube import YouTubeUrlParser

                return YouTubeUrlParser.parse("link.yturl", url.encode("utf-8"))
            except Exception:
                pass
            if not _prefer_standard_youtube_parser():
                try:
                    from .youtube_standard import YouTubeStandardParser

                    if YouTubeStandardParser.is_available():
                        return YouTubeStandardParser.parse("link.yturl", url.encode("utf-8"))
                except Exception:
                    pass

        # Go parser bridge (non-YouTube only):
        # If available, prefer it for network-heavy web extraction.
        # Any failure or empty result falls back to Python extractors.
        try:
            go_result = parse_web_url_with_go(url)
            if go_result:
                go_meta = dict(getattr(go_result, "metadata", {}) or {})
                go_meta.setdefault("source", url)
                go_engine = str(go_meta.get("engine") or "go_web_parser")
                go_mime = str(getattr(go_result, "mime_hint", "text/html") or "text/html")
                go_candidate = _build_candidate(
                    text=str(getattr(go_result, "text", "") or ""),
                    engine=go_engine,
                    metadata=go_meta,
                    mime_hint=go_mime,
                )
                if go_candidate:
                    if go_candidate.score >= _GO_FAST_ACCEPT_SCORE:
                        return ParserResult(
                            text=go_candidate.text,
                            mime_hint=go_candidate.mime_hint,
                            metadata=go_candidate.metadata,
                        )
                    candidates.append(go_candidate)
                else:
                    logger.debug("[WebArticleParser] Discarded low-quality Go parser payload for %s", url)
        except Exception:
            pass

        # Try trafilatura. If it yields an acceptable article body, do not
        # perform a live readability request just to re-rank against unrelated
        # network fallback content; choose the best candidate collected so far.
        trafilatura_candidate: _ExtractionCandidate | None = None
        try:
            import trafilatura

            downloaded = trafilatura.fetch_url(url)
            if downloaded:
                extracted = trafilatura.extract(
                    downloaded, include_links=False, include_images=False, include_tables=False
                )
                candidate = _build_candidate(
                    text=str(extracted or ""),
                    engine="trafilatura",
                    metadata=meta,
                    mime_hint="text/html",
                )
                if candidate:
                    candidates.append(candidate)
                    trafilatura_candidate = candidate
        except Exception:
            pass

        if trafilatura_candidate is not None:
            best = max(candidates, key=lambda item: item.score)
            return ParserResult(text=best.text, mime_hint=best.mime_hint, metadata=best.metadata)

        # Fallback: readability-lxml
        try:
            import requests
            from readability import Document  # type: ignore

            html = requests.get(url, timeout=15).text
            doc = Document(html)
            summary_html = doc.summary(html_partial=False)
            candidate = _build_candidate(
                text=str(summary_html or ""),
                engine="readability",
                metadata=meta,
                mime_hint="text/html",
            )
            if candidate:
                candidates.append(candidate)
        except Exception:
            pass

        if candidates:
            best = max(candidates, key=lambda item: item.score)
            return ParserResult(text=best.text, mime_hint=best.mime_hint, metadata=best.metadata)

        return ParserResult(text="(No content extracted)", mime_hint="text/html", metadata=meta)
