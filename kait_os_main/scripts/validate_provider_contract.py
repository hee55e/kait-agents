#!/usr/bin/env python3
"""Validate provider type contract invariants across schema and manifests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.config.provider_contract import (
    INTERNAL_ONLY_PROVIDER_TYPES,
    list_allowed_provider_types,
)
from kait_os_main.schemas.jsonb_validation_models_utcp import UTCPProviderConfig


def _collect_handler_manifest_provider_types() -> set[str]:
    handlers_root = Path(__file__).resolve().parents[1] / "tools" / "handlers"
    provider_types: set[str] = set()

    for manifest_path in handlers_root.rglob("manifest.json"):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        raw = data.get("provider_types")
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    provider_types.add(item.strip().lower())
        for additional in data.get("additional_handlers", []) if isinstance(data, dict) else []:
            if not isinstance(additional, dict):
                continue
            extra = additional.get("provider_types")
            if isinstance(extra, list):
                for item in extra:
                    if isinstance(item, str) and item.strip():
                        provider_types.add(item.strip().lower())

    return provider_types


def _validate_provider_type_set(provider_types: set[str]) -> list[str]:
    errors: list[str] = []
    for provider_type in sorted(provider_types):
        try:
            UTCPProviderConfig(provider_type=provider_type)
        except ValidationError as exc:
            errors.append(f"{provider_type}: {exc.errors()[0].get('msg', str(exc))}")
    return errors


def main() -> int:
    static_allowed = set(list_allowed_provider_types(include_dynamic=False, refresh=True))
    manifest_types = _collect_handler_manifest_provider_types()
    manifest_public = {item for item in manifest_types if item not in INTERNAL_ONLY_PROVIDER_TYPES}

    static_errors = _validate_provider_type_set(static_allowed)
    manifest_errors = _validate_provider_type_set(manifest_public)

    unknown_error = None
    try:
        UTCPProviderConfig(provider_type="__invalid_provider__")
    except ValidationError:
        unknown_error = None
    else:
        unknown_error = "unknown provider type must be rejected"

    all_errors = [
        *[f"[static] {msg}" for msg in static_errors],
        *[f"[manifest] {msg}" for msg in manifest_errors],
    ]
    if unknown_error:
        all_errors.append(f"[unknown] {unknown_error}")

    if all_errors:
        print("Provider contract: FAILED")
        print(f"- Static providers checked: {len(static_allowed)}")
        print(f"- Manifest providers checked: {len(manifest_public)}")
        print(f"- Errors: {len(all_errors)}")
        for item in all_errors:
            print(f"  - {item}")
        return 1

    print("Provider contract: OK")
    print(f"- Static providers checked: {len(static_allowed)}")
    print(f"- Manifest providers checked: {len(manifest_public)}")
    print(f"- Internal providers excluded: {', '.join(sorted(INTERNAL_ONLY_PROVIDER_TYPES))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
