from dataclasses import dataclass, field
from time import time
from typing import Any


@dataclass
class LinkPreviewData:
    """Link preview metadata with caching metadata."""

    url: str
    title: str | None = None
    description: str | None = None
    image: str | None = None
    site_name: str | None = None
    favicon: str | None = None
    og_type: str | None = None
    video: str | None = None
    author: str | None = None
    published_time: str | None = None
    _is_fallback: bool = field(default=False, repr=False)
    _fetched_at: float = field(default_factory=time, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "description": self.description,
            "image": self.image,
            "site_name": self.site_name,
            "favicon": self.favicon,
            "og_type": self.og_type,
            "video": self.video,
            "author": self.author,
            "published_time": self.published_time,
        }


@dataclass
class CacheEntry:
    """Cache entry with TTL tracking."""

    data: LinkPreviewData
    expires_at: float
    is_error: bool = False
