"""Canonical markdown helpers for media emission."""

from __future__ import annotations


def build_image_markdown(url: str) -> str:
    normalized_url = str(url or "").strip()
    if not normalized_url:
        raise ValueError("image markdown url must be a non-empty string")
    return f"![image]({normalized_url})"
