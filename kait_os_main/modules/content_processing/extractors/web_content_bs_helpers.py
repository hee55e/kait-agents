import logging
from typing import Any
from urllib.parse import urljoin

STRUCTURAL_NOISE_TAGS: tuple[str, ...] = (
    "script",
    "style",
    "nav",
    "header",
    "footer",
    "aside",
    "noscript",
    "iframe",
    "embed",
    "object",
    "param",
    "svg",
    "canvas",
)

NOISE_SELECTORS: tuple[str, ...] = (
    ".advertisement",
    ".ads",
    "#cookie-notice",
    ".cookie-banner",
    ".sidebar",
    ".menu",
    ".navigation",
    ".breadcrumb",
    ".social-share",
    ".comments",
    ".related-posts",
    ".popup",
    ".modal",
    ".overlay",
    '[class*="cookie"]',
    '[class*="banner"]',
    '[class*="popup"]',
    '[class*="modal"]',
    '[class*="overlay"]',
    '[class*="share"]',
    '[id*="cookie"]',
    '[id*="banner"]',
    '[id*="popup"]',
    '[id*="advertisement"]',
    '[id*="sidebar"]',
    '[id*="menu"]',
    ".hidden",
    '[style*="display:none"]',
    '[style*="visibility:hidden"]',
)


def remove_noise_elements(soup: Any, logger: logging.Logger) -> None:
    """Remove common non-content elements from soup."""
    for element in soup(list(STRUCTURAL_NOISE_TAGS)):
        element.decompose()

    for selector in NOISE_SELECTORS:
        try:
            for element in soup.select(selector):
                element.decompose()
        except Exception as exc:  # pragma: no cover - defensive selector handling
            logger.debug(f"Failed to remove noise elements with selector '{selector}': {exc}")


def extract_title(soup: Any) -> str | None:
    if soup.title:
        return soup.title.get_text(strip=True)
    h1 = soup.find("h1")
    if h1:
        return h1.get_text(strip=True)
    return None


def extract_main_text(soup: Any) -> str:
    main_content = soup.find("main") or soup.find("article") or soup.find("body")
    if main_content:
        return main_content.get_text(separator="\n", strip=True)
    return soup.get_text(separator="\n", strip=True)


def extract_links(soup: Any, base_url: str, limit: int = 20) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for link in soup.find_all("a", href=True):
        href = urljoin(base_url, link["href"])
        text_content = link.get_text(strip=True)
        if href and text_content:
            links.append({"url": href, "text": text_content[:100]})
    return links[:limit]


def extract_images(soup: Any, base_url: str, limit: int = 10) -> list[str]:
    images: list[str] = []
    for image in soup.find_all("img", src=True):
        images.append(urljoin(base_url, image["src"]))
    return images[:limit]


def extract_metadata(soup: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for meta in soup.find_all("meta"):
        name = meta.get("name", "").lower()
        property_attr = meta.get("property", "").lower()
        content = meta.get("content", "").strip()
        if not content:
            continue
        if name in ["author", "creator"] or property_attr == "article:author":
            metadata["author"] = content
        elif name == "description" or property_attr == "og:description":
            metadata["description"] = content
        elif name == "keywords":
            metadata["keywords"] = [item.strip() for item in content.split(",")]
        elif name in ["article:published_time", "pubdate"] or property_attr == "article:published_time":
            metadata["publish_date"] = content
    return metadata
