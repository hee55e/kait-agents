"""
Advanced content extractor with multiple extraction methods.
Supports BeautifulSoup, trafilatura, readability, newspaper3k.
"""

import importlib.util
import logging
import re
from typing import Any
from urllib.parse import urljoin

from kait_os_main.core.exceptions import FileProcessingError

from .web_content_bs_helpers import (
    extract_images,
    extract_links,
    extract_main_text,
    extract_metadata,
    extract_title,
    remove_noise_elements,
)
from .web_content_cleaning import clean_text
from .web_content_models import ExtractedContent

logger = logging.getLogger(__name__)

PRIORITY_ORDER: tuple[str, ...] = ("trafilatura", "readability", "newspaper", "beautifulsoup")
METHOD_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "trafilatura": ("trafilatura",),
    "readability": ("readability",),
    "newspaper": ("newspaper",),
    "beautifulsoup": ("bs4",),
}


class ContentExtractor:
    """Advanced content extractor with fallback extraction methods."""

    def __init__(self, prefer_method: str | None = None):
        self.prefer_method = prefer_method
        self._check_dependencies()

    def _check_dependencies(self):
        """Detect extraction libraries available in runtime."""
        self.available_methods: list[str] = []
        for method, dependency_modules in METHOD_DEPENDENCIES.items():
            if all(importlib.util.find_spec(module) is not None for module in dependency_modules):
                self.available_methods.append(method)
        logger.info(f"Available extraction methods: {self.available_methods}")

    async def extract(
        self,
        html: str,
        url: str,
        method: str | None = None,
        include_links: bool = True,
        include_images: bool = True,
        min_text_length: int = 100,
    ) -> ExtractedContent:
        """Extract content from HTML with method fallback."""
        requested_method = method or self.prefer_method
        if requested_method and requested_method in self.available_methods:
            result = await self._extract_with_method(html, url, requested_method, include_links, include_images)
            if result and len(result.text) >= min_text_length:
                return result

        for extraction_method in PRIORITY_ORDER:
            if extraction_method not in self.available_methods:
                continue
            result = await self._extract_with_method(html, url, extraction_method, include_links, include_images)
            if result and len(result.text) >= min_text_length:
                return result

        return await self._basic_extraction(html, url)

    async def _extract_with_method(
        self,
        html: str,
        url: str,
        method: str,
        include_links: bool,
        include_images: bool,
    ) -> ExtractedContent | None:
        """Extract using a specific method."""
        dispatch = {
            "trafilatura": self._extract_trafilatura,
            "readability": self._extract_readability,
            "newspaper": self._extract_newspaper,
            "beautifulsoup": self._extract_beautifulsoup,
        }
        handler = dispatch.get(method)
        if handler is None:
            return None
        try:
            return await handler(html, url, include_links, include_images)
        except Exception as exc:
            raise FileProcessingError(
                f"Content extraction failed with {method}",
                file_type=method,
                method=method,
                url=url,
            ) from exc

    async def _extract_trafilatura(
        self,
        html: str,
        url: str,
        include_links: bool,
        include_images: bool,
    ) -> ExtractedContent:
        """Extract using trafilatura."""
        import trafilatura
        from trafilatura.metadata import extract_metadata

        text = trafilatura.extract(
            html,
            include_comments=False,
            include_tables=True,
            include_links=include_links,
            include_images=include_images,
            output_format="txt",
            target_language="ko",
            deduplicate=True,
        )
        metadata = extract_metadata(html, default_url=url)
        images = self._extract_trafilatura_images(html, url) if include_images else None
        links = self._extract_links_from_html(html, url) if include_links and text else None
        return ExtractedContent(
            url=url,
            title=metadata.title if metadata else None,
            text=text or "",
            author=metadata.author if metadata else None,
            publish_date=metadata.date if metadata else None,
            description=metadata.description if metadata else None,
            keywords=metadata.tags if metadata else None,
            images=images,
            links=links,
            language=metadata.language if metadata else None,
            extraction_method="trafilatura",
        )

    def _extract_trafilatura_images(self, html: str, url: str) -> list[str] | None:
        import trafilatura
        from lxml import etree

        result_xml = trafilatura.extract(html, include_images=True, output_format="xml")
        if not result_xml:
            return None
        images: list[str] = []
        try:
            root = etree.fromstring(result_xml.encode())
            for image in root.xpath(".//graphic"):
                image_url = image.get("url")
                if image_url:
                    images.append(urljoin(url, image_url))
        except Exception as exc:  # pragma: no cover - optional extractor detail
            logger.debug(f"Failed to extract trafilatura images: {exc}")
            return None
        return images[:10] if images else None

    def _extract_links_from_html(self, html: str, url: str) -> list[dict[str, str]] | None:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        links = extract_links(soup, base_url=url, limit=20)
        return links if links else None

    async def _extract_readability(
        self,
        html: str,
        url: str,
        include_links: bool,
        include_images: bool,
    ) -> ExtractedContent:
        """Extract using readability-lxml."""
        from bs4 import BeautifulSoup
        from readability import Readability

        doc = Readability(html, url)
        summary_html = doc.summary()
        soup = BeautifulSoup(summary_html, "html.parser")
        text = soup.get_text(separator="\n", strip=True)
        images = extract_images(soup, base_url=url, limit=10) if include_images else None
        links = extract_links(soup, base_url=url, limit=20) if include_links else None
        return ExtractedContent(
            url=url,
            title=doc.title(),
            text=text,
            images=images,
            links=links,
            extraction_method="readability",
        )

    async def _extract_newspaper(
        self,
        html: str,
        url: str,
        include_links: bool,
        include_images: bool,
    ) -> ExtractedContent:
        """Extract using newspaper3k."""
        from newspaper import Article

        article = Article(url)
        article.set_html(html)
        article.parse()
        keywords, summary = self._extract_newspaper_nlp(article)
        links = self._extract_links_from_html(html, url) if include_links else None
        images = list(article.images)[:10] if include_images else None
        return ExtractedContent(
            url=url,
            title=article.title,
            text=article.text,
            author=", ".join(article.authors) if article.authors else None,
            publish_date=str(article.publish_date) if article.publish_date else None,
            keywords=keywords,
            images=images,
            links=links,
            description=summary,
            extraction_method="newspaper",
        )

    def _extract_newspaper_nlp(self, article: Any) -> tuple[list[str], str | None]:
        try:
            article.nlp()
            return article.keywords, article.summary
        except Exception as exc:  # pragma: no cover - library runtime variation
            logger.debug(f"NLP extraction failed: {exc}")
            return [], None

    async def _extract_beautifulsoup(
        self,
        html: str,
        url: str,
        include_links: bool,
        include_images: bool,
    ) -> ExtractedContent:
        """Extract using BeautifulSoup fallback parsing."""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        remove_noise_elements(soup, logger)
        title = extract_title(soup)
        text = self._clean_text(extract_main_text(soup))
        metadata = self._extract_metadata_bs(soup)
        images = extract_images(soup, base_url=url, limit=10) if include_images else None
        links = extract_links(soup, base_url=url, limit=20) if include_links else None
        return ExtractedContent(
            url=url,
            title=title,
            text=text,
            author=metadata.get("author"),
            publish_date=metadata.get("publish_date"),
            description=metadata.get("description"),
            keywords=metadata.get("keywords"),
            images=images,
            links=links,
            extraction_method="beautifulsoup",
        )

    async def _basic_extraction(self, html: str, url: str) -> ExtractedContent:
        """Basic extraction when no parser library is available."""
        text = re.sub("<[^<]+?>", "", html)
        text = " ".join(text.split())
        title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        title = title_match.group(1) if title_match else None
        return ExtractedContent(url=url, title=title, text=text, extraction_method="basic")

    def _extract_metadata_bs(self, soup: Any) -> dict[str, Any]:
        return extract_metadata(soup)

    def _clean_text(self, text: str) -> str:
        return clean_text(text)


__all__ = ["ContentExtractor", "ExtractedContent"]
