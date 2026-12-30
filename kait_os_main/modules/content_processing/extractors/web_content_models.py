from dataclasses import dataclass


@dataclass
class ExtractedContent:
    """Structured content extracted from a webpage."""

    url: str
    title: str | None = None
    text: str = ""
    author: str | None = None
    publish_date: str | None = None
    description: str | None = None
    keywords: list[str] | None = None
    images: list[str] | None = None
    links: list[dict[str, str]] | None = None
    language: str | None = None
    raw_html: str | None = None
    extraction_method: str = "unknown"
