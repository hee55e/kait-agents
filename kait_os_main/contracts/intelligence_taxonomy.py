"""Single-source contract for Intelligence Taxonomy category paths."""

from __future__ import annotations

import re
from typing import Final

UNCATEGORIZED_CATEGORY: Final[str] = "_uncategorized"

_UNCATEGORIZED_ALIASES: Final[frozenset[str]] = frozenset(
    {
        "",
        "none",
        "null",
        "uncategorized",
        "_uncategorized",
    }
)

_CATEGORY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")

# NOTE: metadata dictionaries are used by API defaults and runtime category tree rendering.
DEFAULT_PROCESSOR_CATEGORIES: Final[dict[str, dict[str, str]]] = {
    "analysis.strategy": {
        "name": "📊 Analysis & Strategy",
        "description": "Systems for analysis, planning, and strategic thinking",
        "icon": "📊",
        "color": "#4A90E2",
    },
    "creativity.expression": {
        "name": "🎨 Creativity & Expression",
        "description": "Creative and artistic intelligence units",
        "icon": "🎨",
        "color": "#F5A623",
    },
    "technology.development": {
        "name": "💻 Technology & Development",
        "description": "Technical and engineering focused units",
        "icon": "💻",
        "color": "#7ED321",
    },
    "human.society": {
        "name": "👥 Human & Society",
        "description": "Understanding human psychology and social dynamics",
        "icon": "👥",
        "color": "#BD10E0",
    },
    "challenge.verification": {
        "name": "⚔️ Challenge & Verification",
        "description": "Critical thinking, testing, and adversarial units",
        "icon": "⚔️",
        "color": "#D0021B",
    },
    "meta.management": {
        "name": "🔮 Meta & Management",
        "description": "Self-reflection and system management",
        "icon": "🔮",
        "color": "#9013FE",
    },
    "knowledge.inquiry": {
        "name": "📚 Knowledge & Inquiry",
        "description": "Teaching, learning, and knowledge exploration",
        "icon": "📚",
        "color": "#50E3C2",
    },
}

DEFAULT_INSTANCE_CATEGORIES: Final[dict[str, dict[str, str]]] = {
    "development.assistant": {
        "name": "🛠️ Development Assistant",
        "description": "AI instances for coding and development support",
        "icon": "🛠️",
        "color": "#4A90E2",
    },
    "content.creation": {
        "name": "✍️ Content Creation",
        "description": "AI instances for creating various content types",
        "icon": "✍️",
        "color": "#F5A623",
    },
    "business.analysis": {
        "name": "📈 Business Analysis",
        "description": "AI instances for business and market analysis",
        "icon": "📈",
        "color": "#7ED321",
    },
    "personal.exploration": {
        "name": "🔍 Personal Exploration",
        "description": "AI instances for personal development and exploration",
        "icon": "🔍",
        "color": "#BD10E0",
    },
}


def _canonicalize_category_path(value: str | None) -> str:
    if value is None:
        return UNCATEGORIZED_CATEGORY

    text = str(value).strip()
    if text.lower() in _UNCATEGORIZED_ALIASES:
        return UNCATEGORIZED_CATEGORY

    # Accept legacy separators and normalize to dot notation.
    text = text.replace("\\", "/")
    text = text.strip("/")
    text = text.replace("/", ".")
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"\.+", ".", text).strip(".")
    text = text.lower()

    return text or UNCATEGORIZED_CATEGORY


def validate_category_path(value: str | None) -> bool:
    """Return True when a category path is valid under the canonical contract."""
    normalized = _canonicalize_category_path(value)
    if normalized == UNCATEGORIZED_CATEGORY:
        return True
    return _CATEGORY_PATTERN.fullmatch(normalized) is not None


def normalize_category_path(value: str | None) -> str:
    """Normalize and validate category path according to the taxonomy contract."""
    normalized = _canonicalize_category_path(value)
    if normalized == UNCATEGORIZED_CATEGORY:
        return normalized
    if _CATEGORY_PATTERN.fullmatch(normalized) is None:
        raise ValueError(
            "Invalid category path format. Use dot-separated tokens (a-z, 0-9, '_', '-') or '_uncategorized'."
        )
    return normalized


def parse_category_path(value: str | None) -> list[str]:
    """Split a normalized category path into hierarchical segments."""
    normalized = normalize_category_path(value)
    if normalized == UNCATEGORIZED_CATEGORY:
        return []
    return normalized.split(".")
