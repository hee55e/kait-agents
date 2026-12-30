from __future__ import annotations

import logging
from urllib.parse import urljoin, urlparse

import httpx

from kait_os_main.core.interfaces.storage import StorageInterface
from kait_os_main.utils.logger import summarize_url_for_log


async def download_video_with_redirects(
    *,
    storage: StorageInterface,
    video_url: str,
    storage_key: str,
    headers: dict | None,
    max_redirects: int,
    stream_chunk_size: int,
    logger: logging.Logger,
) -> bool:
    """Download a video while handling redirect policy and streamed writes."""
    logger.debug("[VideoStorage] Downloading video from: %s", summarize_url_for_log(video_url))
    logger.debug(f"[VideoStorage] Download headers: {list(headers.keys()) if headers else 'None'}")

    try:
        timeout = httpx.Timeout(connect=15.0, read=300.0, write=60.0, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            current_url = video_url
            use_headers = headers

            for redirect_count in range(max_redirects):
                logger.debug(
                    "[VideoStorage] Request #%s: %s",
                    redirect_count + 1,
                    summarize_url_for_log(current_url),
                )
                logger.debug(f"[VideoStorage] Using headers: {list(use_headers.keys()) if use_headers else 'None'}")

                async with client.stream("GET", current_url, headers=use_headers, follow_redirects=False) as response:
                    status = response.status_code
                    logger.debug(f"[VideoStorage] Response status: {status}")

                    if status in (301, 302, 303, 307, 308):
                        redirect_url = response.headers.get("location")
                        if not redirect_url:
                            logger.warning("[VideoStorage] Redirect without location header")
                            return False
                        if not redirect_url.startswith("http"):
                            redirect_url = urljoin(current_url, redirect_url)
                        logger.debug("[VideoStorage] Redirect to: %s", summarize_url_for_log(redirect_url))

                        original_host = urlparse(current_url).netloc
                        redirect_host = urlparse(redirect_url).netloc
                        if original_host != redirect_host:
                            logger.debug("[VideoStorage] Cross-origin redirect detected, dropping custom headers")
                            use_headers = None

                        current_url = redirect_url
                        continue

                    if status == 200:
                        async with storage.open_write(storage_key) as writer:
                            async for chunk in response.aiter_bytes(stream_chunk_size):
                                await writer.write(chunk)
                        logger.info(f"[VideoStorage] Downloaded successfully: {storage_key}")
                        return True

                    logger.warning(
                        "[VideoStorage] Download failed with status %s for %s",
                        status,
                        summarize_url_for_log(current_url),
                    )
                    return False

            logger.error("[VideoStorage] Too many redirects")
            return False

    except Exception as exc:
        logger.error("[VideoStorage] Download error: error_type=%s", type(exc).__name__)
        return False
