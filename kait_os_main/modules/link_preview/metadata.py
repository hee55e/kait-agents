from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .models import LinkPreviewData


def extract_metadata(url: str, soup: BeautifulSoup) -> LinkPreviewData:
    """Extract preview metadata from parsed HTML."""
    preview = LinkPreviewData(url=url)
    preview.title = (
        get_og_tag(soup, "og:title")
        or get_twitter_tag(soup, "twitter:title")
        or get_meta_tag(soup, "title")
        or (soup.find("title").get_text().strip() if soup.find("title") else None)
        or urlparse(url).netloc
    )
    preview.description = (
        get_og_tag(soup, "og:description")
        or get_twitter_tag(soup, "twitter:description")
        or get_meta_tag(soup, "description")
    )
    if preview.description and len(preview.description) > 300:
        preview.description = preview.description[:297] + "..."

    image_url = (
        get_og_tag(soup, "og:image")
        or get_og_tag(soup, "og:image:url")
        or get_twitter_tag(soup, "twitter:image")
        or get_twitter_tag(soup, "twitter:image:src")
        or get_meta_tag(soup, "image")
    )
    if image_url:
        preview.image = urljoin(url, image_url)

    preview.site_name = get_og_tag(soup, "og:site_name") or get_twitter_tag(soup, "twitter:site") or urlparse(url).netloc
    preview.favicon = extract_favicon(url, soup)
    preview.og_type = get_og_tag(soup, "og:type")
    preview.video = get_og_tag(soup, "og:video") or get_og_tag(soup, "og:video:url")
    preview.author = get_meta_tag(soup, "author") or get_og_tag(soup, "article:author")
    preview.published_time = get_og_tag(soup, "article:published_time")
    return preview


def extract_favicon(url: str, soup: BeautifulSoup) -> str | None:
    icon_link = soup.find(
        "link",
        rel=lambda x: x and "icon" in x.lower()
        if isinstance(x, str)
        else any("icon" in r.lower() for r in x)
        if x
        else False,
    )
    if icon_link and icon_link.get("href"):
        return urljoin(url, icon_link["href"])

    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    return f"{base_url}/favicon.ico"


def get_og_tag(soup: BeautifulSoup, property_name: str) -> str | None:
    tag = soup.find("meta", property=property_name)
    if tag and tag.get("content"):
        return tag["content"].strip()

    tag = soup.find("meta", attrs={"name": property_name})
    if tag and tag.get("content"):
        return tag["content"].strip()
    return None


def get_twitter_tag(soup: BeautifulSoup, name: str) -> str | None:
    tag = soup.find("meta", attrs={"name": name})
    if tag and tag.get("content"):
        return tag["content"].strip()

    tag = soup.find("meta", property=name)
    if tag and tag.get("content"):
        return tag["content"].strip()
    return None


def get_meta_tag(soup: BeautifulSoup, name: str) -> str | None:
    tag = soup.find("meta", attrs={"name": name})
    if tag and tag.get("content"):
        return tag["content"].strip()
    return None
