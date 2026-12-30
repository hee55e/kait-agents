from __future__ import annotations

from typing import Any


def bind_tools_into_config(provider: Any, tools: list[dict[str, Any]]):
    if not provider.config:
        provider.config = {}
    provider.config["tools"] = tools
    return provider


def extract_base_url_from_provider_config(config: dict[str, Any] | None) -> str | None:
    if not config:
        return None
    nested_config = config.get("config", {})
    return nested_config.get("base_url") or config.get("base_url")
