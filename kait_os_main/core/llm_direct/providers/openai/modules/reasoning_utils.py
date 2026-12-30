"""Policy-free reasoning text extraction helpers for OpenAI-compatible payloads."""

from __future__ import annotations

from typing import Any


def _attr_or_item(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def extract_reasoning_text_values(value: Any) -> list[str]:
    """Extract textual values from a reasoning field without choosing field precedence.

    Handles SDK objects, mapping payloads, strings, and list payloads such as
    ``[{"type": "summary_text", "text": "..."}]``.  Provider mixins decide
    which fields to inspect and in what order.
    """
    if value is None or value == "":
        return []

    if isinstance(value, str):
        return [value]

    if isinstance(value, list):
        texts: list[str] = []
        for item in value:
            texts.extend(extract_reasoning_text_values(item))
        return texts

    text = _attr_or_item(value, "text")
    if isinstance(text, str) and text:
        return [text]

    return []


def extract_reasoning_field_texts(reasoning: Any, field_name: str) -> list[str]:
    """Extract text values from one named reasoning payload field."""
    if not reasoning:
        return []
    return extract_reasoning_text_values(_attr_or_item(reasoning, field_name))


def extract_reasoning_summary_texts(reasoning: Any) -> list[str]:
    """Extract text values from the ``summary`` field only."""
    return extract_reasoning_field_texts(reasoning, "summary")


def extract_reasoning_content_texts(reasoning: Any) -> list[str]:
    """Extract text values from the ``content`` field only."""
    return extract_reasoning_field_texts(reasoning, "content")


def extract_reasoning_raw_texts(reasoning: Any) -> list[str]:
    """Extract text values from the raw ``text`` field only."""
    return extract_reasoning_field_texts(reasoning, "text")


def join_reasoning_texts(texts: list[str]) -> str | None:
    """Join extracted texts while preserving streaming word boundaries."""
    joined = "\n".join(part for part in texts if isinstance(part, str) and part)
    return joined or None
