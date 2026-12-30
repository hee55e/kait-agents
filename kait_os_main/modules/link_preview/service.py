"""
Link Preview Service

Extracts Open Graph and basic metadata from URLs for rich link previews.
Supports caching with TTL, LRU eviction, and request deduplication.

Best Practices Applied (2025):
- TTL-based caching with separate durations for success/failure
- LRU eviction to prevent memory leaks
- In-flight request deduplication to avoid redundant fetches
- Graceful degradation with fallback metadata
- Security-conscious URL handling

References:
- https://www.opengraph.io/unfurl-url
- https://developer.mozilla.org/en-US/docs/Glossary/Debounce
"""

import asyncio
import ipaddress
import logging
import re
from collections import OrderedDict
from time import time
from typing import Any
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from .metadata import (
    extract_favicon as metadata_extract_favicon,
    extract_metadata as metadata_extract_preview,
    get_meta_tag as metadata_get_meta_tag,
    get_og_tag as metadata_get_og_tag,
    get_twitter_tag as metadata_get_twitter_tag,
)
from .models import CacheEntry, LinkPreviewData

logger = logging.getLogger(__name__)


class LinkPreviewService:
    """
    Service for extracting link preview metadata from URLs.

    Features:
    - TTL-based caching (success: 1 hour, failure: 5 minutes)
    - LRU eviction (max 1000 entries by default)
    - In-flight request deduplication
    - Graceful error handling with fallbacks

    Extraction priority:
    1. Open Graph tags (og:*)
    2. Twitter Card tags (twitter:*)
    3. Standard HTML meta tags
    4. Fallback to HTML title/description
    """

    # Default configuration
    DEFAULT_TIMEOUT = 10  # seconds
    DEFAULT_MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5MB
    DEFAULT_CACHE_TTL = 3600  # 1 hour for successful fetches
    DEFAULT_ERROR_TTL = 300  # 5 minutes for failed fetches
    DEFAULT_MAX_CACHE_SIZE = 1000  # LRU eviction threshold
    DEFAULT_HEAD_SCAN_LIMIT = 256 * 1024  # 256KB (head/meta 중심 파싱)
    DEFAULT_MAX_CONNECTIONS = 100
    DEFAULT_MAX_KEEPALIVE_CONNECTIONS = 20

    def __init__(
        self,
        timeout: int = DEFAULT_TIMEOUT,
        max_content_length: int = DEFAULT_MAX_CONTENT_LENGTH,
        cache_ttl: int = DEFAULT_CACHE_TTL,
        error_ttl: int = DEFAULT_ERROR_TTL,
        max_cache_size: int = DEFAULT_MAX_CACHE_SIZE,
        head_scan_limit: int = DEFAULT_HEAD_SCAN_LIMIT,
        allow_url_patterns: list[str] | None = None,
    ):
        """
        Initialize the link preview service.

        Args:
            timeout: Request timeout in seconds
            max_content_length: Maximum content length to download
            cache_ttl: TTL for successful cache entries (seconds)
            error_ttl: TTL for failed cache entries (seconds)
            max_cache_size: Maximum cache entries before LRU eviction
            head_scan_limit: Maximum bytes to scan while parsing head metadata
            allow_url_patterns: Optional allowlist for outbound preview fetches.
        """
        self.timeout = timeout
        self.max_content_length = max_content_length
        self.cache_ttl = cache_ttl
        self.error_ttl = error_ttl
        self.max_cache_size = max_cache_size
        self.head_scan_limit = head_scan_limit
        self.allow_url_patterns = (
            self._normalize_allow_url_patterns(allow_url_patterns)
            if allow_url_patterns is not None
            else self._load_allow_url_patterns_from_config()
        )

        # LRU cache using OrderedDict
        self._cache: OrderedDict[str, CacheEntry] = OrderedDict()
        # In-flight requests for deduplication
        self._in_flight: dict[str, asyncio.Future] = {}
        # Lock for thread-safe cache operations
        self._lock = asyncio.Lock()
        # Shared HTTP client (connection pool reuse)
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()

    async def _get_http_client(self) -> httpx.AsyncClient:
        """Get or create shared AsyncClient (keep-alive / connection pooling)."""
        if self._client is not None and not self._client.is_closed:
            return self._client

        async with self._client_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout),
                    follow_redirects=True,
                    headers={
                        "User-Agent": "Mozilla/5.0 (compatible; KAITBot/1.0; +https://kait.ai)",
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "en-US,en;q=0.9",
                    },
                    limits=httpx.Limits(
                        max_connections=self.DEFAULT_MAX_CONNECTIONS,
                        max_keepalive_connections=self.DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
                    ),
                )
            return self._client

    async def aclose(self):
        """Close shared HTTP client."""
        async with self._client_lock:
            if self._client is not None and not self._client.is_closed:
                await self._client.aclose()
            self._client = None

    def _is_blocked_url(self, url: str) -> bool:
        """Check if URL is blocked for security reasons."""
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").strip().rstrip(".").lower()
        if not hostname:
            return True

        if hostname == "localhost" or hostname.endswith(".localhost"):
            return True

        parsed_ip = self._parse_hostname_ip(hostname)
        if parsed_ip is None:
            return False

        return any(
            (
                parsed_ip.is_private,
                parsed_ip.is_loopback,
                parsed_ip.is_link_local,
                parsed_ip.is_multicast,
                parsed_ip.is_reserved,
                parsed_ip.is_unspecified,
            )
        )

    def _normalize_url(self, url: str) -> str:
        """Normalize URL for consistent cache keys."""
        candidate = str(url or "").strip()
        if not candidate:
            return ""

        if not re.match(r"^[a-z][a-z0-9+.-]*://", candidate, re.I):
            candidate = f"https://{candidate}"

        parsed = urlsplit(candidate)
        scheme = (parsed.scheme or "https").lower()
        if scheme not in {"http", "https"}:
            return candidate

        hostname = (parsed.hostname or "").strip().rstrip(".")
        if not hostname:
            return candidate

        try:
            normalized_hostname = hostname.encode("idna").decode("ascii").lower()
        except Exception:
            normalized_hostname = hostname.lower()

        default_port = 80 if scheme == "http" else 443
        try:
            port = parsed.port
        except ValueError:
            return candidate
        netloc = normalized_hostname
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"

        path = parsed.path or ""
        if path == "/":
            path = ""

        return urlunsplit((scheme, netloc, path, parsed.query, ""))

    def _load_allow_url_patterns_from_config(self) -> list[str]:
        from kait_os_main.core.config import config

        raw_value = getattr(config, "LINK_PREVIEW_ALLOW_URLS", "")
        return self._normalize_allow_url_patterns(str(raw_value).split(","))

    def _normalize_allow_url_patterns(self, patterns: list[str] | tuple[str, ...] | set[str] | Any) -> list[str]:
        normalized: list[str] = []
        for raw_pattern in patterns or []:
            pattern = str(raw_pattern or "").strip()
            if not pattern:
                continue
            normalized.append(pattern)
        return normalized

    def _is_allowed_by_pattern(self, pattern: str, url: str, hostname: str) -> bool:
        if pattern.startswith("host:"):
            return hostname == pattern.split(":", 1)[1].strip().lower()

        if pattern.startswith("regex:"):
            regex_pattern = pattern.split(":", 1)[1]
            try:
                return re.search(regex_pattern, url) is not None
            except re.error:
                logger.warning("Invalid link preview allowlist regex: %s", regex_pattern)
                return False

        return self._normalize_url(pattern) == url

    def _is_allowed_url(self, url: str) -> bool:
        if not self.allow_url_patterns:
            return True

        normalized_url = self._normalize_url(url)
        hostname = (urlsplit(normalized_url).hostname or "").strip().rstrip(".").lower()
        if not hostname:
            return False

        for pattern in self.allow_url_patterns:
            if self._is_allowed_by_pattern(pattern, normalized_url, hostname):
                return True
        return False

    def _parse_hostname_ip(self, hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
        try:
            return ipaddress.ip_address(hostname)
        except ValueError:
            pass

        integer_host = hostname.lower()
        base = 10

        if re.fullmatch(r"0x[0-9a-f]+", integer_host):
            base = 16
        elif re.fullmatch(r"0o[0-7]+", integer_host):
            base = 8
        elif re.fullmatch(r"0[0-7]+", integer_host):
            base = 8
        elif not integer_host.isdigit():
            return None

        try:
            integer_value = int(integer_host, base)
        except ValueError:
            return None

        if integer_value < 0 or integer_value > 0xFFFFFFFF:
            return None

        try:
            return ipaddress.IPv4Address(integer_value)
        except ipaddress.AddressValueError:
            return None

    def _has_public_preview_host_shape(self, url: str) -> bool:
        """Reject single-label DNS names that cannot be public web preview targets."""
        hostname = (urlsplit(url).hostname or "").strip().rstrip(".").lower()
        if not hostname:
            return False
        if self._parse_hostname_ip(hostname) is not None:
            return True
        return "." in hostname

    def _fallback_for_url(self, url: str) -> LinkPreviewData:
        return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)

    async def _complete_expected_failure(
        self,
        url: str,
        future: asyncio.Future[LinkPreviewData],
        *,
        use_cache: bool,
    ) -> LinkPreviewData:
        fallback = self._fallback_for_url(url)
        if use_cache:
            await self._add_to_cache(url, fallback, is_error=True)
        if not future.done():
            future.set_result(fallback)
        return fallback

    def _log_fetch_failure(self, url: str, error: Exception) -> None:
        """Classify expected upstream failures separately from internal defects."""
        if isinstance(error, httpx.HTTPStatusError):
            status_code = error.response.status_code
            log_method = logger.debug if 400 <= status_code < 500 else logger.warning
            log_method(
                "Link preview upstream returned HTTP %s for %s; using fallback",
                status_code,
                url,
            )
            return

        if isinstance(error, httpx.RequestError):
            logger.info(
                "Link preview request failed for %s (%s); using fallback",
                url,
                type(error).__name__,
            )
            return

        logger.error(
            "Unexpected link preview failure for %s",
            url,
            exc_info=(type(error), error, error.__traceback__),
        )

    async def get_preview(self, url: str, use_cache: bool = True) -> LinkPreviewData:
        """
        Get link preview metadata for a URL.

        Features:
        - Automatic caching with TTL
        - Request deduplication (concurrent requests for same URL share result)
        - Security checks for internal URLs

        Args:
            url: The URL to fetch metadata from
            use_cache: Whether to use cached results

        Returns:
            LinkPreviewData object with extracted metadata
        """
        url = self._normalize_url(url)
        if not re.match(r"^https?://", url, re.I):
            logger.warning(f"Unsupported link preview URL: {url}")
            title = urlparse(url).netloc or url
            return LinkPreviewData(url=url, title=title, _is_fallback=True)

        # Security check
        if self._is_blocked_url(url):
            logger.warning(f"Blocked URL attempt: {url}")
            return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)
        if not self._has_public_preview_host_shape(url):
            logger.debug("Skipping link preview for non-public host shape: %s", urlparse(url).netloc)
            return self._fallback_for_url(url)
        if not self._is_allowed_url(url):
            logger.warning("Link preview URL not allowed by allowlist: %s", url)
            return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)

        # Check cache
        if use_cache:
            cached = await self._get_from_cache(url)
            if cached is not None:
                logger.debug(f"Cache hit for {url}")
                return cached

        # Check for in-flight request (deduplication)
        should_fetch = False
        future: asyncio.Future[LinkPreviewData]
        async with self._lock:
            in_flight = self._in_flight.get(url)
            if in_flight is not None:
                logger.debug(f"Joining in-flight request for {url}")
                future = in_flight
            else:
                # NOTE: lock 내부에서 await 하지 않는다.
                # 다른 URL 요청까지 직렬화되는 병목을 방지한다.
                future = asyncio.get_running_loop().create_future()
                self._in_flight[url] = future
                should_fetch = True

        # Existing in-flight request: wait outside lock
        if not should_fetch:
            return await future

        try:
            # Fetch and process
            preview = await self._fetch_preview(url)

            # Update cache
            if use_cache:
                await self._add_to_cache(url, preview)

            # Resolve in-flight future
            if not future.done():
                future.set_result(preview)
            return preview

        except (httpx.HTTPStatusError, httpx.RequestError) as e:
            self._log_fetch_failure(url, e)
            return await self._complete_expected_failure(url, future, use_cache=use_cache)

        except Exception as e:
            self._log_fetch_failure(url, e)
            if not future.done():
                future.set_exception(e)
                future.add_done_callback(lambda completed: completed.exception())
            raise

        finally:
            # Remove from in-flight
            async with self._lock:
                if self._in_flight.get(url) is future:
                    self._in_flight.pop(url, None)

    async def _fetch_preview(self, url: str) -> LinkPreviewData:
        """Fetch and parse URL metadata"""
        client = await self._get_http_client()
        async with client.stream("GET", url) as response:
            response.raise_for_status()

            # Check content type
            content_type = response.headers.get("content-type", "")
            if not any(ct in content_type.lower() for ct in ["text/html", "application/xhtml"]):
                logger.warning(f"Non-HTML content for {url}: {content_type}")
                return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)

            # Check content length
            content_length = int(response.headers.get("content-length", 0) or 0)
            if content_length > self.max_content_length:
                logger.warning(f"Content too large for {url}: {content_length} bytes")
                return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)

            # Head 중심 파싱: 전체 페이지 다운로드 대신 metadata가 주로 있는 구간만 스트리밍 파싱
            html_snippet = await self._extract_head_html(response)
            if not html_snippet:
                return LinkPreviewData(url=url, title=urlparse(url).netloc, _is_fallback=True)

            soup = BeautifulSoup(html_snippet, "html.parser")
            return self._extract_metadata(url, soup)

    async def _extract_head_html(self, response: httpx.Response) -> str:
        """
        Stream response and capture only the likely metadata zone.
        Stops early when </head> appears or scan limit is reached.
        """
        chunks: list[bytes] = []
        total_bytes = 0
        marker_window = b""

        async for chunk in response.aiter_bytes():
            if not chunk:
                continue
            chunks.append(chunk)
            total_bytes += len(chunk)

            lowered = chunk.lower()
            marker_window = (marker_window + lowered)[-128:]

            if b"</head>" in marker_window or b"</head " in marker_window:
                break

            if total_bytes >= self.head_scan_limit:
                break

        if not chunks:
            return ""

        # Response 인코딩 정보가 없으면 utf-8로 안전 디코딩
        encoding = response.encoding or "utf-8"
        return b"".join(chunks).decode(encoding, errors="ignore")

    def _extract_metadata(self, url: str, soup: BeautifulSoup) -> LinkPreviewData:
        return metadata_extract_preview(url=url, soup=soup)

    def _extract_favicon(self, url: str, soup: BeautifulSoup) -> str | None:
        return metadata_extract_favicon(url=url, soup=soup)

    def _get_og_tag(self, soup: BeautifulSoup, property_name: str) -> str | None:
        return metadata_get_og_tag(soup=soup, property_name=property_name)

    def _get_twitter_tag(self, soup: BeautifulSoup, name: str) -> str | None:
        return metadata_get_twitter_tag(soup=soup, name=name)

    def _get_meta_tag(self, soup: BeautifulSoup, name: str) -> str | None:
        return metadata_get_meta_tag(soup=soup, name=name)

    async def _get_from_cache(self, url: str) -> LinkPreviewData | None:
        """Get from cache if not expired"""
        async with self._lock:
            if url not in self._cache:
                return None

            entry = self._cache[url]
            if time() > entry.expires_at:
                # Expired, remove from cache
                del self._cache[url]
                return None

            # Move to end (most recently used)
            self._cache.move_to_end(url)
            return entry.data

    async def _add_to_cache(self, url: str, data: LinkPreviewData, is_error: bool = False):
        """Add to cache with LRU eviction"""
        ttl = self.error_ttl if is_error else self.cache_ttl
        entry = CacheEntry(data=data, expires_at=time() + ttl, is_error=is_error)

        async with self._lock:
            # Remove if exists (to update position)
            if url in self._cache:
                del self._cache[url]

            # Add to end
            self._cache[url] = entry

            # LRU eviction
            while len(self._cache) > self.max_cache_size:
                # Remove oldest (first item)
                self._cache.popitem(last=False)

    async def get_cache_stats(self) -> dict[str, Any]:
        """Get cache statistics"""
        async with self._lock:
            now = time()
            valid_entries = sum(1 for e in self._cache.values() if e.expires_at > now)
            error_entries = sum(1 for e in self._cache.values() if e.is_error and e.expires_at > now)

            return {
                "total_entries": len(self._cache),
                "valid_entries": valid_entries,
                "error_entries": error_entries,
                "in_flight_requests": len(self._in_flight),
                "max_cache_size": self.max_cache_size,
            }

    async def clear_cache(self):
        """Clear the preview cache"""
        async with self._lock:
            self._cache.clear()
            logger.info("Link preview cache cleared")

    def clear_cache_sync(self):
        """Clear cache synchronously (for non-async contexts)"""
        self._cache.clear()
        logger.info("Link preview cache cleared (sync)")


# Singleton instance
_service_instance: LinkPreviewService | None = None


def get_link_preview_service() -> LinkPreviewService:
    """Get or create the singleton LinkPreviewService instance"""
    global _service_instance
    if _service_instance is None:
        _service_instance = LinkPreviewService()
    return _service_instance


async def close_link_preview_service():
    """Close singleton service resources (shared HTTP client)."""
    global _service_instance
    if _service_instance is not None:
        await _service_instance.aclose()
        _service_instance = None
