"""World-owned Context.dev adapter for ``URL->DOCUMENT``.

Context.dev is a hosted scraping API: JavaScript rendering and managed proxies
are always on, and one POST returns the page as Markdown. This adapter sends a
single fixed request to a fixed host and never forwards caller headers.

Credential contract: web scrape works without an API key (rate limited, never
billed, basic options only), so the engine is usable before a key exists. When
``CONTEXT_DEV_API_KEY`` is present it is sent as a bearer token and unlocks the
full option surface and the monthly credit allowance.

Provider contract: https://docs.context.dev/api-reference/web-scraping/scrape
"""
from __future__ import annotations

import asyncio
import json
from time import monotonic
from urllib.parse import urlsplit

import httpx

from .coordination import ReadCoordinator
from .jina import (
    MAX_RESPONSE_BYTES,
    ReaderDocument,
    ReaderError,
    ReaderOptions,
    SessionReadCache,
    check_page,
    redact_links,
    redact_url,
)
from .output import utc_now_iso

SCRAPE_ENDPOINT = "https://api.context.dev/v1/web/scrape"
API_KEY_ENV = "CONTEXT_DEV_API_KEY"
# Options the caller may set on other document engines but that this adapter
# cannot honor. Silently ignoring them would misreport what was extracted.
UNSUPPORTED_OPTIONS = frozenset(
    {"extract_depth", "only_main_content", "chunks_per_source", "include_images", "include_favicon", "include_usage"}
)
_SUPPORTED_FORMATS = frozenset({"markdown"})


class ContextDevReader:
    """One service-owned upstream queue; no cross-account result reuse."""

    def __init__(self, coordinator: ReadCoordinator | None = None) -> None:
        self._slots = asyncio.Semaphore(4)
        self._cache = SessionReadCache(coordinator, stage="contextdev")

    async def read(
        self, url: str, options: ReaderOptions, *, api_key: str | None, scope: tuple[str, str] | None
    ) -> tuple[ReaderDocument, bool]:
        return await self._cache.read(url, options, scope=scope, fetch=lambda: self._retrieve(url, options, api_key))

    async def _retrieve(self, url: str, options: ReaderOptions, api_key: str | None) -> ReaderDocument:
        # ``timeout_ms`` is the total wall-clock budget for this read. A scrape
        # is billed, so the adapter never retries: a second attempt would spend
        # credits on the same page. Context.dev retries fetches internally.
        deadline = monotonic() + max(1.0, options.timeout_ms / 1000)
        try:
            async with asyncio.timeout(deadline - monotonic()):
                async with self._slots:
                    return await self._request(url, options, api_key, deadline)
        except (TimeoutError, httpx.TimeoutException):
            raise ReaderError("reader_timeout", "Context.dev timed out after the bounded timeout policy.") from None

    async def _request(
        self, url: str, options: ReaderOptions, api_key: str | None, deadline: float
    ) -> ReaderDocument:
        payload: dict[str, object] = {"url": url, "formats": {"markdown": True}}
        if options.no_cache:
            # 0 means "always fetch fresh"; the provider default is a 3 day cache.
            payload["maxAgeMs"] = 0
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        # The transport grace may never extend past the caller's deadline.
        hard_timeout = max(0.1, min(options.timeout_ms / 1000 + 2, deadline - monotonic()))
        body = bytearray()
        try:
            async with asyncio.timeout(hard_timeout):
                async with httpx.AsyncClient(timeout=hard_timeout, follow_redirects=False, trust_env=False) as client:
                    async with client.stream("POST", SCRAPE_ENDPOINT, headers=headers, json=payload) as response:
                        status = response.status_code
                        if status == 429:
                            raise ReaderError("rate_limited", "Context.dev rate-limited the request.")
                        if status == 402:
                            raise ReaderError("reader_quota_exceeded", "Context.dev returned USAGE_EXCEEDED: no credits remain.")
                        if status == 401:
                            raise ReaderError("reader_invalid_key_configuration", "Context.dev rejected the configured API key.")
                        if status == 403:
                            raise ReaderError("reader_access_denied", "Context.dev denied the request for this account.")
                        if status in (408, 504):
                            raise TimeoutError
                        if 300 <= status < 400:
                            raise ReaderError("reader_unexpected_redirect", "Context.dev returned an unexpected redirect; it was not followed.")
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise ReaderError("reader_response_too_large", "Context.dev's response exceeded the bounded transport size.")
                            body.extend(chunk)
        except httpx.TimeoutException:
            raise
        except (httpx.HTTPError, UnicodeError):
            raise ReaderError("reader_transport_error", "Context.dev could not be reached.") from None
        try:
            envelope = json.loads(body)
        except (ValueError, UnicodeError):
            if status >= 400:
                raise ReaderError("reader_http_error", "Context.dev returned an HTTP error.", status=status) from None
            raise ReaderError("reader_invalid_response", "Context.dev did not return valid JSON.") from None
        if status >= 400:
            raise ReaderError("reader_http_error", "Context.dev returned an HTTP error.", status=status)
        return _parse(envelope, url=url, keyless=not api_key)


def _parse(payload: object, *, url: str, keyless: bool) -> ReaderDocument:
    if not isinstance(payload, dict):
        raise ReaderError("reader_invalid_response", "Context.dev did not return a document envelope.")
    markdown = payload.get("markdown")
    if not isinstance(markdown, dict):
        raise ReaderError("reader_invalid_response", "Context.dev did not return a markdown output.")
    if markdown.get("success") is False:
        # A 200 can still fail a single requested output; surface the provider
        # code instead of publishing an empty document as a successful read.
        code = str(markdown.get("error_code") or "reader_output_failed")
        message = str(markdown.get("message") or "Context.dev could not produce the markdown output.")
        raise ReaderError("reader_output_failed", message[:500], provider_error_code=code)
    raw_body = markdown.get("data")
    body = raw_body if isinstance(raw_body, str) else ""

    final = payload.get("url")
    if not isinstance(final, str) or not final:
        final = url
    try:
        parts = urlsplit(final)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None:
            final = url
    except ValueError:
        final = url

    metadata = payload.get("metadata")
    title = ""
    if isinstance(metadata, dict) and isinstance(metadata.get("title"), str):
        title = metadata["title"]
    check_page(status=None, title=title, body=body, warning="", final_url=final)
    if not body.strip():
        raise ReaderError("empty_document_extracted", "Context.dev returned no readable body for markdown.")

    warnings: list[dict[str, object]] = []
    cache = payload.get("cache_metadata")
    if isinstance(cache, dict) and cache.get("status") == "hit":
        warnings.append({"code": "reader_provider_cache_hit", "message": "Context.dev served a cached copy of this page."})
    if payload.get("isPartial") is True:
        warnings.append({"code": "reader_partial_output", "message": "Context.dev returned a partial result."})
    key_metadata = payload.get("key_metadata")
    credits = key_metadata.get("credits_consumed") if isinstance(key_metadata, dict) else None
    if type(credits) is int and credits > 0:
        warnings.append({"code": "reader_credits_consumed", "message": f"Context.dev consumed {credits} credit(s)."})
    if keyless:
        warnings.append({
            "code": "reader_keyless_request",
            "message": "No Context.dev API key is configured; this read used the rate-limited keyless tier.",
        })
    return ReaderDocument(
        redact_links(title),
        redact_url(final),
        redact_links(body),
        "markdown",
        utc_now_iso(),
        None,
        tuple(warnings),
    )


def validate_options(options: ReaderOptions) -> None:
    """Reject options this adapter cannot honor instead of silently dropping them."""
    mode = options.respond_with or "markdown"
    if mode not in _SUPPORTED_FORMATS:
        raise ReaderError(
            "unsupported_provider_option",
            "Context.dev returns markdown only; respond_with must be markdown or omitted.",
        )
    if options.token_budget is not None:
        raise ReaderError(
            "unsupported_provider_option",
            "Context.dev cannot enforce a token budget; use max_chars instead.",
        )
