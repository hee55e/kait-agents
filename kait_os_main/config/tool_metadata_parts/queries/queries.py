from __future__ import annotations

from typing import Any

from ..categories.categories import OUTPUT_TYPES, PROVIDER_CATEGORIES, TOOL_CATEGORIES
from ..providers import PROVIDER_METADATA


def get_allowed_provider_types(*, include_dynamic: bool = True) -> list[str]:
    """허용된 provider type 목록을 반환합니다."""
    types = list(PROVIDER_METADATA.keys())
    for provider_data in PROVIDER_METADATA.values():
        aliases = provider_data.get("aliases")
        if isinstance(aliases, list):
            types.extend(aliases)

    if include_dynamic:
        try:
            from kait_os_main.tools.handlers.registry import get_handler_registry

            registry = get_handler_registry()
            types.extend(list(registry.list_provider_types()))
        except Exception:
            pass

    seen: set[str] = set()
    deduped: list[str] = []
    for provider_type in types:
        if provider_type in seen:
            continue
        seen.add(provider_type)
        deduped.append(provider_type)
    return deduped


def get_visible_provider_types() -> list[dict[str, Any]]:
    """UI에 표시 가능한 provider 목록을 반환합니다."""
    visible: list[dict[str, Any]] = []
    for provider_type, data in PROVIDER_METADATA.items():
        category_data = PROVIDER_CATEGORIES.get(data.get("category", "common"), {})
        if category_data.get("hidden"):
            continue
        visible.append({"type": provider_type, **data})
    return visible


def get_tool_metadata() -> dict[str, Any]:
    """프론트엔드용 통합 도구 메타데이터를 반환합니다."""
    return {
        "provider_types": get_visible_provider_types(),
        "all_provider_types": list(PROVIDER_METADATA.keys()),
        "categories": PROVIDER_CATEGORIES,
        "output_types": OUTPUT_TYPES,
        "tool_categories": TOOL_CATEGORIES,
    }
