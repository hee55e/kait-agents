# 파일명: tools/processing/web_content_extractor.py
"""
웹 콘텐츠 추출기
HTML에서 의미있는 콘텐츠를 추출하고 정리
"""

import logging
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)


class WebContentExtractor:
    """웹페이지 콘텐츠 추출 전용 서비스"""

    # 노이즈 제거용 셀렉터
    NOISE_SELECTORS = [
        "script",
        "style",
        "nav",
        "header",
        "footer",
        "aside",
        '[class*="ad-"]',
        '[class*="advertisement"]',
        '[class*="banner"]',
        '[class*="popup"]',
        '[class*="modal"]',
        '[class*="overlay"]',
        '[id*="ad-"]',
        '[id*="advertisement"]',
        '[id*="banner"]',
        ".sidebar",
        ".widget",
        ".social-media",
        ".share-buttons",
        ".comments",
        ".related-posts",
        ".recommended",
    ]

    # 메인 콘텐츠 셀렉터
    MAIN_SELECTORS = [
        "main",
        "article",
        '[role="main"]',
        ".content",
        ".main-content",
        ".post-content",
        ".entry-content",
        ".article-content",
        ".page-content",
    ]

    async def extract(self, html_content: str, config: dict[str, Any] | None = None, url: str = "") -> str:
        """
        HTML에서 콘텐츠 추출

        Args:
            html_content: HTML 원본
            config: 추출 설정
            url: 원본 URL (이미지/링크 절대 경로 변환용)

        Returns:
            포맷팅된 콘텐츠
        """
        config = config or {}

        # 설정 파싱
        max_length = config.get("max_length", 0)
        include_metadata = config.get("include_metadata", True)
        include_images = config.get("include_images", False)
        include_links = config.get("include_links", False)
        chunk_size = config.get("chunk_size", 0)
        remove_ads = config.get("remove_ads", True)

        try:
            soup = BeautifulSoup(html_content, "html.parser")
            result = {}

            # 메타데이터 추출
            if include_metadata:
                result["metadata"] = self._extract_metadata(soup, url)

            # 노이즈 제거
            if remove_ads:
                self._remove_noise(soup)

            # 메인 콘텐츠 추출
            main_content = self._extract_main_content(soup)
            clean_text = self._clean_text(main_content)

            # 길이 제한
            if max_length > 0 and len(clean_text) > max_length:
                clean_text = truncate_text_middle(clean_text, max_chars=max_length)

            result["content"] = clean_text
            result["content_length"] = len(clean_text)

            # 이미지 추출
            if include_images:
                result["images"] = self._extract_images(soup, url)

            # 링크 추출
            if include_links:
                result["links"] = self._extract_links(soup, url)

            # 청킹
            if chunk_size > 0 and len(clean_text) > chunk_size:
                result["chunks"] = self._split_into_chunks(clean_text, chunk_size)

            # 결과 포맷팅
            return self._format_output(result, config, url)

        except Exception as e:
            logger.error(f"Content extraction failed: {e}")
            return f"[ERROR] 웹페이지 콘텐츠 추출 실패: {str(e)}"

    def _extract_metadata(self, soup: BeautifulSoup, url: str) -> dict[str, str]:
        """HTML 메타데이터 추출"""
        metadata = {}

        # 제목
        title_tag = soup.find("title")
        if title_tag:
            metadata["title"] = title_tag.get_text().strip()

        # 메타 태그
        for meta in soup.find_all("meta"):
            name = meta.get("name", "").lower()
            property_attr = meta.get("property", "").lower()
            content = meta.get("content", "").strip()

            if not content:
                continue

            if name in ["description", "og:description"]:
                metadata["description"] = content
            elif name == "keywords":
                metadata["keywords"] = content
            elif name in ["author", "creator"]:
                metadata["author"] = content
            elif name in ["article:published_time", "pubdate"]:
                metadata["publish_date"] = content
            elif property_attr == "og:title" and "title" not in metadata:
                metadata["title"] = content
            elif property_attr == "og:description" and "description" not in metadata:
                metadata["description"] = content

        return metadata

    def _remove_noise(self, soup: BeautifulSoup) -> None:
        """광고 및 노이즈 요소 제거"""
        for selector in self.NOISE_SELECTORS:
            for element in soup.select(selector):
                element.decompose()

    def _extract_main_content(self, soup: BeautifulSoup) -> str:
        """메인 콘텐츠 추출"""
        # 메인 콘텐츠 컨테이너 찾기
        main_content = None
        for selector in self.MAIN_SELECTORS:
            main_content = soup.select_one(selector)
            if main_content:
                break

        # 못 찾으면 body 사용
        if not main_content:
            main_content = soup.find("body") or soup

        return main_content.get_text()

    def _clean_text(self, text: str) -> str:
        """텍스트 정리 및 정규화"""
        # 여러 공백을 하나로
        text = re.sub(r"\s+", " ", text)
        # 여러 줄바꿈을 두 개로
        text = re.sub(r"\n\s*\n", "\n\n", text)
        # 앞뒤 공백 제거
        text = text.strip()

        return text

    def _extract_images(self, soup: BeautifulSoup, base_url: str) -> list[dict[str, str]]:
        """이미지 정보 추출"""
        images = []
        for img in soup.find_all("img"):
            src = img.get("src")
            if src:
                # 상대 URL을 절대 URL로 변환
                if src.startswith("//"):
                    src = "https:" + src
                elif src.startswith("/"):
                    src = urljoin(base_url, src)
                elif not src.startswith(("http://", "https://")):
                    src = urljoin(base_url, src)

                images.append({"src": src, "alt": img.get("alt", ""), "title": img.get("title", "")})

        return images

    def _extract_links(self, soup: BeautifulSoup, base_url: str) -> list[dict[str, str]]:
        """링크 정보 추출"""
        links = []
        for link in soup.find_all("a", href=True):
            href = link.get("href")
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                # 상대 URL을 절대 URL로 변환
                if href.startswith("//"):
                    href = "https:" + href
                elif href.startswith("/"):
                    href = urljoin(base_url, href)
                elif not href.startswith(("http://", "https://")):
                    href = urljoin(base_url, href)

                links.append({"href": href, "text": link.get_text().strip(), "title": link.get("title", "")})

        return links

    def _split_into_chunks(self, text: str, chunk_size: int) -> list[str]:
        """텍스트를 청크로 분할"""
        chunks = []
        words = text.split()
        current_chunk = []
        current_length = 0

        for word in words:
            word_length = len(word) + 1  # 공백 포함

            if current_length + word_length > chunk_size and current_chunk:
                chunks.append(" ".join(current_chunk))
                current_chunk = [word]
                current_length = len(word)
            else:
                current_chunk.append(word)
                current_length += word_length

        if current_chunk:
            chunks.append(" ".join(current_chunk))

        return chunks

    def _format_output(self, result: dict[str, Any], config: dict[str, Any], url: str) -> str:
        """결과를 읽기 쉬운 형식으로 포맷팅"""
        output_lines = []

        # 메타데이터
        if config.get("include_metadata") and result.get("metadata"):
            meta = result["metadata"]
            output_lines.append("=== 웹페이지 메타데이터 ===")
            if meta.get("title"):
                output_lines.append(f"제목: {meta['title']}")
            if meta.get("description"):
                output_lines.append(f"설명: {meta['description']}")
            if meta.get("keywords"):
                output_lines.append(f"키워드: {meta['keywords']}")
            if meta.get("author"):
                output_lines.append(f"작성자: {meta['author']}")
            if meta.get("publish_date"):
                output_lines.append(f"발행일: {meta['publish_date']}")
            output_lines.append(f"URL: {url}")
            output_lines.append(f"콘텐츠 길이: {result['content_length']}자")
            output_lines.append("")

        # 콘텐츠
        if config.get("chunk_size", 0) > 0 and result.get("chunks"):
            output_lines.append("=== 청크 분할된 콘텐츠 ===")
            for i, chunk in enumerate(result["chunks"], 1):
                output_lines.append(f"--- 청크 {i} ---")
                output_lines.append(chunk)
                output_lines.append("")
        else:
            output_lines.append("=== 웹페이지 콘텐츠 ===")
            output_lines.append(result["content"])

        # 이미지 목록
        if config.get("include_images") and result.get("images"):
            output_lines.append("\n=== 이미지 목록 ===")
            for i, img in enumerate(result["images"], 1):
                output_lines.append(f"{i}. {img.get('alt', '(설명 없음)')}")
                output_lines.append(f"   URL: {img['src']}")

        # 링크 목록
        if config.get("include_links") and result.get("links"):
            output_lines.append("\n=== 링크 목록 ===")
            for i, link in enumerate(result["links"], 1):
                output_lines.append(f"{i}. {link.get('text', '(텍스트 없음)')}")
                output_lines.append(f"   URL: {link['href']}")

        return "\n".join(output_lines)
