"""
Advanced Web Crawler with Multiple Backend Support
Supports: requests, selenium for dynamic content
"""

import asyncio
import logging
from enum import Enum

logger = logging.getLogger(__name__)


class CrawlerBackend(Enum):
    """Supported crawler backends"""

    REQUESTS = "requests"  # Simple, fast, no JS
    SELENIUM = "selenium"  # Alternative browser automation
    HTTPX = "httpx"  # Async HTTP client


class AdvancedWebCrawler:
    """
    Advanced web crawler with multiple backend support
    Automatically selects best backend based on content type
    """

    def __init__(self, backend: CrawlerBackend | None = None):
        self.backend = backend or CrawlerBackend.HTTPX
        self._selenium_driver = None

    async def fetch(
        self,
        url: str,
        backend: CrawlerBackend | None = None,
        wait_for_js: bool = False,
        timeout: int = 30,
        headers: dict[str, str] | None = None,
    ) -> str:
        """
        Fetch webpage content using specified backend

        Args:
            url: Target URL
            backend: Override default backend
            wait_for_js: Wait for JavaScript to render
            timeout: Request timeout in seconds
            headers: Custom headers

        Returns:
            HTML content as string
        """
        backend = backend or self.backend

        if backend == CrawlerBackend.HTTPX:
            return await self._fetch_httpx(url, timeout, headers)
        elif backend == CrawlerBackend.REQUESTS:
            return await self._fetch_requests(url, timeout, headers)
        elif backend == CrawlerBackend.SELENIUM:
            return await self._fetch_selenium(url, wait_for_js, timeout)
        else:
            raise ValueError(f"Unsupported backend: {backend}")

    async def _fetch_httpx(self, url: str, timeout: int, headers: dict | None) -> str:
        """Fetch using httpx (async)"""
        try:
            import httpx

            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(url, headers=headers or {})
                response.raise_for_status()
                return response.text
        except Exception as e:
            logger.error(f"HTTPX fetch failed: {e}")
            raise

    async def _fetch_requests(self, url: str, timeout: int, headers: dict | None) -> str:
        """Fetch using requests (sync wrapped in async)"""
        try:
            import requests

            loop = asyncio.get_event_loop()

            def fetch_sync():
                response = requests.get(url, timeout=timeout, headers=headers or {})
                response.raise_for_status()
                return response.text

            return await loop.run_in_executor(None, fetch_sync)
        except ImportError:
            logger.error("requests library not installed")
            raise
        except Exception as e:
            logger.error(f"Requests fetch failed: {e}")
            raise

    async def _fetch_selenium(self, url: str, wait_for_js: bool, timeout: int) -> str:
        """Fetch using Selenium (alternative browser automation)"""
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support import expected_conditions as EC
            from selenium.webdriver.support.ui import WebDriverWait

            loop = asyncio.get_event_loop()

            def fetch_with_selenium():
                options = Options()
                options.add_argument("--headless")
                options.add_argument("--no-sandbox")
                options.add_argument("--disable-dev-shm-usage")

                driver = webdriver.Chrome(options=options)
                driver.set_page_load_timeout(timeout)

                try:
                    driver.get(url)

                    if wait_for_js:
                        # Wait for body to be present
                        WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
                        # Additional wait for dynamic content
                        import time

                        from kait_os_main.core.config import config

                        time.sleep(config.WEB_CRAWLER_RETRY_DELAY)

                    return driver.page_source
                finally:
                    driver.quit()

            return await loop.run_in_executor(None, fetch_with_selenium)

        except ImportError:
            logger.error("selenium not installed. Install with: pip install selenium")
            raise
        except Exception as e:
            logger.error(f"Selenium fetch failed: {e}")
            raise

    async def detect_js_required(self, url: str) -> bool:
        """
        Detect if JavaScript rendering is required
        Quick check without full rendering
        """
        try:
            # First, try simple fetch
            content = await self._fetch_httpx(url, timeout=10, headers=None)

            # Check for common SPA indicators
            spa_indicators = [
                '<div id="root"',
                '<div id="app"',
                "React.createElement",
                "angular.module",
                "vue-app",
                "__NEXT_DATA__",
                "window.__INITIAL_STATE__",
            ]

            content_lower = content.lower()
            for indicator in spa_indicators:
                if indicator.lower() in content_lower:
                    logger.info(f"JS rendering likely required for {url}")
                    return True

            # Check if body has minimal content
            if "<body" in content_lower:
                body_start = content_lower.find("<body")
                body_end = content_lower.find("</body>")
                if body_start != -1 and body_end != -1:
                    body_content = content[body_start:body_end]
                    # If body is mostly empty or just has script tags
                    if len(body_content.strip()) < 500:
                        return True

            return False

        except Exception as e:
            logger.warning(f"Could not detect JS requirement: {e}")
            return False

    async def smart_fetch(self, url: str, force_js: bool = False) -> str:
        """
        Intelligently fetch content, auto-detecting if JS rendering is needed

        Args:
            url: Target URL
            force_js: Force JavaScript rendering

        Returns:
            HTML content
        """
        if force_js:
            # Try Selenium
            try:
                return await self.fetch(url, backend=CrawlerBackend.SELENIUM, wait_for_js=True)
            except Exception as e:
                logger.warning(f"JS rendering failed (Selenium): {e}, falling back to simple fetch")
                return await self.fetch(url, backend=CrawlerBackend.HTTPX)

        # Auto-detect
        js_required = await self.detect_js_required(url)

        if js_required:
            logger.info(f"JS rendering detected as required for {url}")
            return await self.smart_fetch(url, force_js=True)
        else:
            # Simple fetch is enough
            return await self.fetch(url, backend=CrawlerBackend.HTTPX)

    async def batch_fetch(self, urls: list[str], max_concurrent: int = 5, **kwargs) -> dict[str, str]:
        """
        Fetch multiple URLs concurrently

        Args:
            urls: List of URLs to fetch
            max_concurrent: Maximum concurrent requests
            **kwargs: Arguments passed to smart_fetch

        Returns:
            Dictionary mapping URL to content
        """
        semaphore = asyncio.Semaphore(max_concurrent)

        async def fetch_with_semaphore(url: str) -> tuple:
            async with semaphore:
                try:
                    content = await self.smart_fetch(url, **kwargs)
                    return (url, content)
                except Exception as e:
                    logger.error(f"Failed to fetch {url}: {e}")
                    return (url, None)

        tasks = [fetch_with_semaphore(url) for url in urls]
        results = await asyncio.gather(*tasks)

        return dict(results)


# Example usage
async def main():
    crawler = AdvancedWebCrawler()

    # Simple fetch
    content = await crawler.fetch("https://example.com")
    print(f"Simple fetch: {len(content)} chars")

    # Smart fetch (auto-detects JS requirement)
    content = await crawler.smart_fetch("https://example.com")
    print(f"Smart fetch: {len(content)} chars")

    # Batch fetch
    urls = ["https://example.com", "https://google.com"]
    results = await crawler.batch_fetch(urls)
    for url, content in results.items():
        if content:
            print(f"{url}: {len(content)} chars")


if __name__ == "__main__":
    asyncio.run(main())
