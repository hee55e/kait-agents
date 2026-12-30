from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from typing import Any, Iterable
from urllib.parse import parse_qs, unquote, urlparse

from ..base import ParserResult

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0 Safari/537.36"
)
_DEFAULT_ACCEPT_LANGUAGE = "en-US,ko;q=0.8"
_TRANSCRIPT_LANGS = ["ko", "en"]
_TRANSCRIPT_CACHE_TTL_SECONDS = 600.0
_OEMBED_CACHE_TTL_SECONDS = 1800.0
_EMPTY_TRANSCRIPT_CACHE_TTL_SECONDS = 300.0
_EMPTY_OEMBED_CACHE_TTL_SECONDS = 300.0
_CACHE_MAX_ITEMS = 256

_TRANSCRIPT_CACHE: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
_OEMBED_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_INFLIGHT_FETCHES: dict[str, threading.Event] = {}
_THREAD_LOCAL = threading.local()


def decode_url_content(content: bytes | None) -> str:
    return (content or b"").decode("utf-8", errors="ignore").strip()


def is_youtube_url(url: str) -> bool:
    return extract_video_id(url) is not None


def pseudo_filename_for_url(url: str) -> str:
    return "link.yturl" if is_youtube_url(url) else "link.url"


def extract_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if host.endswith("youtube.com"):
        query_video_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_video_id:
            return query_video_id
        path_parts = [unquote(part) for part in parsed.path.split("/") if part]
        if len(path_parts) >= 2 and path_parts[0] in {"shorts", "live", "embed", "v"}:
            return path_parts[1] or None
    if host.endswith("youtu.be"):
        path_parts = [unquote(part) for part in parsed.path.split("/") if part]
        return path_parts[0] if path_parts else None
    return None


def _resolve_proxy_settings() -> dict[str, str]:
    yt_proxy = os.getenv("YOUTUBE_PROXY")
    http_proxy = os.getenv("HTTP_PROXY") or os.getenv("http_proxy")
    https_proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    if yt_proxy:
        return {"http": yt_proxy, "https": yt_proxy}

    proxies: dict[str, str] = {}
    if http_proxy:
        proxies["http"] = http_proxy
    if https_proxy:
        proxies["https"] = https_proxy
    return proxies


def _build_new_http_session(proxies: dict[str, str]) -> Any:
    from requests import Session
    from requests.adapters import HTTPAdapter

    session = Session()
    session.headers.update(
        {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept-Language": _DEFAULT_ACCEPT_LANGUAGE,
        }
    )
    adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    if proxies:
        try:
            session.proxies.update(proxies)
        except Exception:
            pass
    return session


def build_http_session() -> Any:
    proxies = _resolve_proxy_settings()
    proxy_signature = tuple(sorted(proxies.items()))
    session = getattr(_THREAD_LOCAL, "youtube_http_session", None)
    if session is None or getattr(_THREAD_LOCAL, "youtube_http_proxy_signature", None) != proxy_signature:
        session = _build_new_http_session(proxies)
        _THREAD_LOCAL.youtube_http_session = session
        _THREAD_LOCAL.youtube_http_proxy_signature = proxy_signature
    return session


def _resolve_transcript_languages(preferred_languages: Iterable[str] | None = None) -> list[str]:
    if preferred_languages is not None:
        resolved = [str(language).strip().lower() for language in preferred_languages if str(language).strip()]
        return resolved or list(_TRANSCRIPT_LANGS)

    from kait_os_main.core.config import config

    raw_languages = getattr(config, "YOUTUBE_TRANSCRIPT_LANGS", ",".join(_TRANSCRIPT_LANGS))
    resolved = [part.strip().lower() for part in str(raw_languages).split(",") if part.strip()]
    return resolved or list(_TRANSCRIPT_LANGS)


def _resolve_preserve_formatting(preserve_formatting: bool | None = None) -> bool:
    if preserve_formatting is not None:
        return bool(preserve_formatting)

    from kait_os_main.core.config import config

    return bool(getattr(config, "YOUTUBE_PRESERVE_FORMATTING", False))


def _resolve_translation_fallback(enable_translation_fallback: bool | None = None) -> bool:
    if enable_translation_fallback is not None:
        return bool(enable_translation_fallback)

    from kait_os_main.core.config import config

    return bool(getattr(config, "YOUTUBE_ENABLE_TRANSLATION_FALLBACK", False))


def _resolve_empty_transcript_cache_ttl_seconds() -> float:
    from kait_os_main.core.config import config

    configured_ttl = getattr(config, "YOUTUBE_EMPTY_CACHE_TTL_SECONDS", _EMPTY_TRANSCRIPT_CACHE_TTL_SECONDS)
    try:
        return max(0.0, float(configured_ttl))
    except Exception:
        return _EMPTY_TRANSCRIPT_CACHE_TTL_SECONDS


def _resolve_empty_oembed_cache_ttl_seconds() -> float:
    from kait_os_main.core.config import config

    configured_ttl = getattr(config, "YOUTUBE_OEMBED_EMPTY_CACHE_TTL_SECONDS", _EMPTY_OEMBED_CACHE_TTL_SECONDS)
    try:
        return max(0.0, float(configured_ttl))
    except Exception:
        return _EMPTY_OEMBED_CACHE_TTL_SECONDS


def _translation_language_codes(transcript: Any) -> set[str]:
    available: set[str] = set()
    for translation in getattr(transcript, "translation_languages", []) or []:
        code = _get_snippet_field(translation, "language_code", None)
        if code is None and isinstance(translation, dict):
            code = translation.get("languageCode")
        if code is None:
            code = getattr(translation, "languageCode", None)
        if isinstance(code, str) and code.strip():
            available.add(code.strip().lower())
    return available


def _select_translatable_transcript(transcript_list: Any, languages: list[str]) -> Any | None:
    for transcript in transcript_list or []:
        if not getattr(transcript, "is_translatable", False):
            continue
        available_languages = _translation_language_codes(transcript)
        if not available_languages:
            continue
        for language in languages:
            if language in available_languages:
                try:
                    return transcript.translate(language)
                except Exception:
                    continue
    return None


def _select_transcript(
    transcript_list: Any,
    *,
    languages: list[str],
    enable_translation_fallback: bool,
) -> Any | None:
    try:
        return transcript_list.find_transcript(languages)
    except Exception:
        pass

    try:
        return transcript_list.find_manually_created_transcript(languages)
    except Exception:
        pass

    try:
        return transcript_list.find_generated_transcript(languages)
    except Exception:
        pass

    if enable_translation_fallback:
        translated = _select_translatable_transcript(transcript_list, languages)
        if translated is not None:
            return translated

    for transcript in transcript_list:
        return transcript
    return None


def _error_name(error: Exception) -> str:
    return error.__class__.__name__


def _is_retryable_transcript_error(error: Exception) -> bool:
    if _error_name(error) in {"IpBlocked", "RequestBlocked"}:
        return True
    message = str(error)
    return "429" in message or "TooManyRequests" in message or "RequestBlocked" in message


def _is_empty_transcript_result_cacheable(error: Exception) -> bool:
    return _error_name(error) in {
        "AgeRestricted",
        "InvalidVideoId",
        "NoTranscriptFound",
        "NotTranslatable",
        "TranscriptsDisabled",
        "TranslationLanguageNotAvailable",
        "VideoUnavailable",
        "VideoUnplayable",
    }


def _resolve_retry_attempts(max_attempts: int) -> int:
    from kait_os_main.core.config import config

    configured_attempts = getattr(config, "YOUTUBE_RETRY_ATTEMPTS", max_attempts)
    if isinstance(configured_attempts, int) and configured_attempts > 0:
        return configured_attempts
    return max_attempts if max_attempts > 0 else 1


def _get_snippet_field(item: Any, field: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(field, default)
    if hasattr(item, "get") and callable(getattr(item, "get")):
        try:
            return item.get(field, default)
        except Exception:
            pass
    return getattr(item, field, default)


def _normalize_transcript_items(items: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw_item in items or []:
        if raw_item is None:
            continue
        normalized.append(
            {
                "start": _get_snippet_field(raw_item, "start", 0),
                "text": _get_snippet_field(raw_item, "text", ""),
                "duration": _get_snippet_field(raw_item, "duration", 0),
            }
        )

    return normalized


def _sleep_before_retry(attempt: int) -> None:
    from kait_os_main.core.config import config

    base_delay = float(getattr(config, "YOUTUBE_RETRY_DELAY", 1.0))
    backoff = float(getattr(config, "YOUTUBE_RETRY_BACKOFF", 1.5))
    delay = base_delay + attempt * backoff
    time.sleep(max(0.05, min(delay, 2.5)))


def _cache_get_list(
    cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]],
    key: str,
) -> list[dict[str, Any]] | None:
    with _CACHE_LOCK:
        found = cache.get(key)
        if not found:
            return None
        expires_at, value = found
        now = time.monotonic()
        if expires_at <= now:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return list(value)


def _cache_set_list(
    cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]],
    key: str,
    value: list[dict[str, Any]],
    *,
    ttl_seconds: float,
) -> None:
    with _CACHE_LOCK:
        cache[key] = (time.monotonic() + ttl_seconds, list(value))
        cache.move_to_end(key)
        while len(cache) > _CACHE_MAX_ITEMS:
            cache.popitem(last=False)


def _cache_get_dict(
    cache: OrderedDict[str, tuple[float, dict[str, Any]]],
    key: str,
) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        found = cache.get(key)
        if not found:
            return None
        expires_at, value = found
        now = time.monotonic()
        if expires_at <= now:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return dict(value)


def _cache_set_dict(
    cache: OrderedDict[str, tuple[float, dict[str, Any]]],
    key: str,
    value: dict[str, Any],
    *,
    ttl_seconds: float,
) -> None:
    with _CACHE_LOCK:
        cache[key] = (time.monotonic() + ttl_seconds, dict(value))
        cache.move_to_end(key)
        while len(cache) > _CACHE_MAX_ITEMS:
            cache.popitem(last=False)


def _acquire_inflight(key: str) -> tuple[threading.Event, bool]:
    with _CACHE_LOCK:
        event = _INFLIGHT_FETCHES.get(key)
        if event is not None:
            return event, False
        event = threading.Event()
        _INFLIGHT_FETCHES[key] = event
        return event, True


def _release_inflight(key: str, event: threading.Event) -> None:
    with _CACHE_LOCK:
        current = _INFLIGHT_FETCHES.get(key)
        if current is event:
            _INFLIGHT_FETCHES.pop(key, None)
            event.set()


def _transcript_cache_key(
    video_id: str,
    *,
    languages: list[str],
    preserve_formatting: bool,
    enable_translation_fallback: bool,
) -> str:
    normalized_languages = ",".join(languages)
    return (
        f"{video_id}|langs={normalized_languages}|fmt={int(preserve_formatting)}"
        f"|translate={int(enable_translation_fallback)}"
    )


def _fetch_transcript_payload(transcript: Any, *, preserve_formatting: bool) -> Any:
    if preserve_formatting:
        try:
            return transcript.fetch(preserve_formatting=True)
        except TypeError:
            return transcript.fetch()
    return transcript.fetch()


def fetch_transcript_items_with_retry(
    video_id: str,
    session: Any,
    max_attempts: int = 3,
    *,
    languages: Iterable[str] | None = None,
    preserve_formatting: bool | None = None,
    enable_translation_fallback: bool | None = None,
) -> list[dict[str, Any]]:
    resolved_languages = _resolve_transcript_languages(languages)
    resolved_preserve_formatting = _resolve_preserve_formatting(preserve_formatting)
    resolved_translation_fallback = _resolve_translation_fallback(enable_translation_fallback)
    cache_key = _transcript_cache_key(
        video_id,
        languages=resolved_languages,
        preserve_formatting=resolved_preserve_formatting,
        enable_translation_fallback=resolved_translation_fallback,
    )
    cached_items = _cache_get_list(_TRANSCRIPT_CACHE, cache_key)
    if cached_items is not None:
        return cached_items

    inflight_event, is_leader = _acquire_inflight(f"transcript:{cache_key}")
    if not is_leader:
        inflight_event.wait()
        return _cache_get_list(_TRANSCRIPT_CACHE, cache_key) or []

    from youtube_transcript_api import YouTubeTranscriptApi

    try:
        api = YouTubeTranscriptApi(http_client=session)
        items: list[dict[str, Any]] = []

        attempt_limit = _resolve_retry_attempts(max_attempts)
        for attempt in range(attempt_limit):
            try:
                transcript_list = api.list(video_id)
                transcript = _select_transcript(
                    transcript_list,
                    languages=resolved_languages,
                    enable_translation_fallback=resolved_translation_fallback,
                )
                if transcript is not None:
                    items = _normalize_transcript_items(
                        _fetch_transcript_payload(
                            transcript,
                            preserve_formatting=resolved_preserve_formatting,
                        )
                        or []
                    )
                ttl_seconds = (
                    _TRANSCRIPT_CACHE_TTL_SECONDS
                    if items
                    else _resolve_empty_transcript_cache_ttl_seconds()
                )
                _cache_set_list(_TRANSCRIPT_CACHE, cache_key, items, ttl_seconds=ttl_seconds)
                return items
            except Exception as error:
                if _is_retryable_transcript_error(error):
                    _sleep_before_retry(attempt)
                    continue
                if _is_empty_transcript_result_cacheable(error):
                    _cache_set_list(
                        _TRANSCRIPT_CACHE,
                        cache_key,
                        [],
                        ttl_seconds=_resolve_empty_transcript_cache_ttl_seconds(),
                    )
                break
        return items
    finally:
        _release_inflight(f"transcript:{cache_key}", inflight_event)


def _safe_oembed_payload(session: Any, url: str) -> dict[str, Any]:
    cached = _cache_get_dict(_OEMBED_CACHE, url)
    if cached is not None:
        return cached

    inflight_event, is_leader = _acquire_inflight(f"oembed:{url}")
    if not is_leader:
        inflight_event.wait()
        return _cache_get_dict(_OEMBED_CACHE, url) or {}

    try:
        response = session.get(
            "https://www.youtube.com/oembed",
            params={"url": url, "format": "json"},
            timeout=10,
        )
        payload = response.json() if response.ok else {}
        if not isinstance(payload, dict):
            payload = {}
        ttl_seconds = _OEMBED_CACHE_TTL_SECONDS if payload else _resolve_empty_oembed_cache_ttl_seconds()
        _cache_set_dict(_OEMBED_CACHE, url, payload, ttl_seconds=ttl_seconds)
        return payload
    except Exception:
        empty_payload: dict[str, Any] = {}
        _cache_set_dict(
            _OEMBED_CACHE,
            url,
            empty_payload,
            ttl_seconds=_resolve_empty_oembed_cache_ttl_seconds(),
        )
        return empty_payload
    finally:
        _release_inflight(f"oembed:{url}", inflight_event)


def build_oembed_fallback_result(url: str, session: Any) -> ParserResult:
    payload = _safe_oembed_payload(session, url)
    title = payload.get("title") or "(Unknown title)"
    author = payload.get("author_name") or "(Unknown author)"
    text = f"[YouTube]\nTitle: {title}\nAuthor: {author}\nURL: {url}"
    return ParserResult(
        text=text,
        mime_hint="text/plain",
        metadata={"source": url, "segments": 0, "fallback": "oembed"},
    )


def _format_timestamp(seconds: float | int | str) -> str:
    try:
        value = float(seconds)
    except Exception:
        value = 0.0
    minutes = int(value) // 60
    secs = int(value) % 60
    return f"{minutes:02d}:{secs:02d}"


def build_transcript_result(url: str, items: list[dict[str, Any]]) -> ParserResult:
    transcript_text = "\n".join(
        [f"[{_format_timestamp(_get_snippet_field(item, 'start', 0))}] {_get_snippet_field(item, 'text', '')}" for item in (items or [])]
    )
    text = f"[YouTube Source]\nURL: {url}\n\n[Transcript]\n{transcript_text or '(No transcript)'}"
    return ParserResult(
        text=text,
        mime_hint="text/plain",
        metadata={"source": url, "segments": len(items or [])},
    )


def build_standard_transcript_result(url: str, items: list[dict[str, Any]], session: Any, video_id: str) -> ParserResult:
    payload = _safe_oembed_payload(session, url)
    title = payload.get("title") if isinstance(payload, dict) else None
    author = payload.get("author_name") if isinstance(payload, dict) else None
    transcript_text = "\n".join(
        [f"[{_format_timestamp(_get_snippet_field(item, 'start', 0))}] {_get_snippet_field(item, 'text', '')}" for item in (items or [])]
    )
    summary_lines = [
        "=== YouTube 비디오 ===",
        f"URL: {url}",
        f"제목: {title or '(Unknown title)'}",
        f"채널: {author or '(Unknown author)'}",
        "",
        "=== 자막 ===",
        transcript_text or "(No transcript)",
    ]
    return ParserResult(
        text="\n".join(summary_lines),
        mime_hint="text/plain",
        metadata={
            "source": url,
            "video_id": video_id,
            "title": title,
            "channel": author,
            "transcript_lines": len(items or []),
        },
    )


def parse_youtube_url(
    url: str,
    *,
    detailed: bool = False,
    preferred_languages: Iterable[str] | None = None,
    preserve_formatting: bool | None = None,
    enable_translation_fallback: bool | None = None,
) -> ParserResult:
    video_id = extract_video_id(url)
    if not video_id:
        raise ValueError("Invalid YouTube URL")

    session = build_http_session()
    items = fetch_transcript_items_with_retry(
        video_id,
        session=session,
        max_attempts=3,
        languages=preferred_languages,
        preserve_formatting=preserve_formatting,
        enable_translation_fallback=enable_translation_fallback,
    )
    if not items:
        return build_oembed_fallback_result(url, session)

    if detailed:
        return build_standard_transcript_result(url, items, session=session, video_id=video_id)
    return build_transcript_result(url, items)
