from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.utils.logger import summarize_url_for_log


async def download_audio_with_redirects(
    *,
    storage: StorageInterface,
    audio_url: str,
    storage_key: str,
    headers: dict[str, str] | None,
    max_redirects: int,
    stream_chunk_size: int,
    logger: logging.Logger,
) -> dict[str, Any] | None:
    """Download audio while handling redirects and streamed writes."""
    try:
        timeout = httpx.Timeout(connect=15.0, read=300.0, write=60.0, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            current_url = audio_url
            use_headers = headers

            for _redirect_count in range(max_redirects):
                async with client.stream("GET", current_url, headers=use_headers, follow_redirects=False) as response:
                    status = response.status_code

                    if status in (301, 302, 303, 307, 308):
                        redirect_url = response.headers.get("location")
                        if not redirect_url:
                            logger.warning("[AudioStorage] Redirect without location header")
                            return None
                        if not redirect_url.startswith("http"):
                            redirect_url = urljoin(current_url, redirect_url)

                        original_host = urlparse(current_url).netloc
                        redirect_host = urlparse(redirect_url).netloc
                        if original_host != redirect_host:
                            use_headers = None

                        current_url = redirect_url
                        continue

                    if status == 200:
                        async with storage.open_write(storage_key) as writer:
                            async for chunk in response.aiter_bytes(stream_chunk_size):
                                await writer.write(chunk)
                        content_type = str(response.headers.get("content-type") or "").split(";", 1)[0].strip() or None
                        return {"content_type": content_type}

                    logger.warning(
                        "[AudioStorage] Download failed with status %s for %s",
                        status,
                        summarize_url_for_log(current_url),
                    )
                    return None

            logger.error("[AudioStorage] Too many redirects")
            return None

    except Exception as exc:
        logger.error("[AudioStorage] Download error: error_type=%s", type(exc).__name__)
        return None
