"""Conservative, credential-free first attempt for World's default public read."""
from __future__ import annotations

import asyncio
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from kait_os_main.core.common.network_url_safety import PublicNetworkAddressError, PublicNetworkAsyncHTTPTransport, validate_public_http_url

from .jina import ReaderDocument, ReaderError, check_page, public_read_url, redact_links, redact_url
from .output import utc_now_iso


async def read_public_page(url: str, timeout_ms: int) -> ReaderDocument:
    timeout = min(8.0, timeout_ms / 1000)
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(transport=PublicNetworkAsyncHTTPTransport(), trust_env=False, timeout=timeout) as client:
                current = url
                for _ in range(5):
                    # Never carry a target's Set-Cookie into another request.
                    client.cookies.clear()
                    async with client.stream("GET", current, follow_redirects=False) as response:
                        status = response.status_code
                        if status in (301, 302, 303, 307, 308) and response.headers.get("location"):
                            current = public_read_url(urljoin(current, response.headers["location"]))
                            verdict = await validate_public_http_url(current)
                            if not verdict.ok:
                                raise ReaderError(verdict.error_code or "invalid_url", "The target redirect is not publicly addressable.")
                            continue
                        check_page(status=status, title="", body="", warning="", final_url=current)
                        if status != 200:
                            raise ReaderError("direct_unreadable", "The direct public read did not return a full document.")
                        mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                        if mime not in ("text/html", "application/xhtml+xml", "text/plain", "text/markdown"):
                            raise ReaderError("direct_unreadable", "The direct public read did not return a text document.")
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(raw) + len(chunk) > 2 * 1024 * 1024:
                                raise ReaderError("direct_unreadable", "The direct public document exceeded the extraction budget.")
                            raw.extend(chunk)
                        return await asyncio.to_thread(_extract, bytes(raw), mime, current, response.charset_encoding)
    except PublicNetworkAddressError as exc:
        raise ReaderError(exc.result.error_code or "blocked_private_url", "The direct network destination is not publicly addressable.") from None
    except (TimeoutError, httpx.HTTPError):
        raise ReaderError("direct_unavailable", "The direct public read could not connect or timed out.") from None
    raise ReaderError("direct_unreadable", "The direct public read exceeded the redirect limit.")


def _extract(raw: bytes, mime: str, url: str, charset: str | None) -> ReaderDocument:
    title = ""
    if mime in ("text/html", "application/xhtml+xml"):
        soup = BeautifulSoup(raw, "html.parser", from_encoding=charset)
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if soup.select_one('input[type="password" i]') and not soup.select_one("main article, article"):
            raise ReaderError("login_required", "The target returned a login gate; use the visible browser if needed.")
        for node in soup(["script", "style", "noscript", "template", "nav", "footer", "header", "aside"]):
            node.decompose()
        main = soup.select_one('main, article, [role="main"]')
        root = main or soup.body or soup
        body = root.get_text("\n", strip=True)
        check_page(status=200, title=title, body=body, warning="", final_url=url)
        # A header/menu with no substantive page text is a common JS shell.
        if len("".join(body.split())) < (80 if main else 180) or body.lower().startswith(("enable javascript", "you need to enable javascript")):
            raise ReaderError("direct_unreadable", "The direct read found a short page or application shell, not a useful body.")
    else:
        try:
            body = raw.decode(charset or "utf-8", "replace")
        except LookupError:
            body = raw.decode("utf-8", "replace")
        check_page(status=200, title="", body=body, warning="", final_url=url)
        if not body.strip():
            raise ReaderError("direct_unreadable", "The direct public document was empty.")
    return ReaderDocument(redact_links(title), redact_url(url), redact_links(body), "markdown" if mime == "text/markdown" else "text", utc_now_iso())
