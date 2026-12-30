"""Storage config provider (sync, JSON-based)."""

from __future__ import annotations

import os
from typing import Any

from kait_os_main.core.interfaces.storage import StorageLocation

from ..core import parse_json_value


def parse_storage_locations(value: Any) -> list[StorageLocation]:
    if value is None:
        return []

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return []
        value = parse_json_value(value)

    locations: list[StorageLocation] = []

    if isinstance(value, dict):
        domains = value.get("domains") or value.get("locations") or value
        if isinstance(domains, dict):
            for domain, cfg in domains.items():
                if not isinstance(cfg, dict):
                    continue
                locations.append(
                    StorageLocation(
                        domain=str(domain),
                        provider=str(cfg.get("provider", "")),
                        root=cfg.get("root"),
                        options=dict(cfg.get("options") or {}),
                    )
                )
    elif isinstance(value, list):
        for entry in value:
            if not isinstance(entry, dict):
                continue
            locations.append(
                StorageLocation(
                    domain=str(entry.get("domain", "")),
                    provider=str(entry.get("provider", "")),
                    root=entry.get("root"),
                    options=dict(entry.get("options") or {}),
                )
            )

    return [loc for loc in locations if loc.domain and loc.provider]


def load_storage_locations(context: dict[str, Any] | None = None) -> list[StorageLocation]:
    context = context or {}

    if "storage_config" in context:
        return parse_storage_locations(context.get("storage_config"))

    if "storage_config_json" in context:
        return parse_storage_locations(context.get("storage_config_json"))

    env_value = os.getenv("STORAGE_CONFIG")
    if env_value:
        return parse_storage_locations(env_value)

    return []
