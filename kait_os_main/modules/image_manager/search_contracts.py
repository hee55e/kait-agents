"""Public image-search source and error contracts."""

from __future__ import annotations

from typing import Literal

ImageSearchSource = Literal["unsplash", "pixabay", "pexels"]
IMAGE_SEARCH_SOURCES = frozenset({"unsplash", "pixabay", "pexels"})


class ImageSearchCredentialsNotConfiguredError(RuntimeError):
    """Raised when a real provider search is requested without credentials."""

    error_code = "credentials_not_configured"

    def __init__(self, *, source: str, required_env: str) -> None:
        self.source = str(source)
        self.required_env = str(required_env)
        super().__init__(f"{self.source} image search requires {self.required_env}")

    def detail(self) -> dict[str, str]:
        return {
            "error": self.error_code,
            "message": str(self),
            "source": self.source,
            "required_env": self.required_env,
        }


class InvalidImageSearchSourceError(ValueError):
    """Raised when an internal caller bypasses request-schema source validation."""

    error_code = "invalid_source"

    def __init__(self, source: object) -> None:
        self.source = str(source or "")
        supported = ", ".join(sorted(IMAGE_SEARCH_SOURCES))
        super().__init__(f"Unsupported image search source '{self.source}'. Expected one of: {supported}")

    def detail(self) -> dict[str, object]:
        return {
            "error": self.error_code,
            "message": str(self),
            "source": self.source,
            "supported_sources": sorted(IMAGE_SEARCH_SOURCES),
        }


__all__ = [
    "IMAGE_SEARCH_SOURCES",
    "ImageSearchCredentialsNotConfiguredError",
    "ImageSearchSource",
    "InvalidImageSearchSourceError",
]
