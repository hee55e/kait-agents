from __future__ import annotations

import json
from pathlib import Path

from kait_os_main.schemas.template_catalog import TemplateCatalogEntry

SYSTEM_TEMPLATE_ROOT = Path(__file__).resolve().parent / "system"
SYSTEM_TEMPLATE_MANIFEST_PATH = SYSTEM_TEMPLATE_ROOT / "manifest.json"


def _read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def iter_system_template_files() -> list[Path]:
    manifest = _read_json(SYSTEM_TEMPLATE_MANIFEST_PATH)
    families = manifest.get("families") or []
    files: list[Path] = []

    for family in families:
        family_dir = SYSTEM_TEMPLATE_ROOT / family
        if not family_dir.exists():
            continue
        files.extend(sorted(family_dir.glob("*.json")))

    return files


def load_system_templates() -> list[TemplateCatalogEntry]:
    entries: list[TemplateCatalogEntry] = []
    for path in iter_system_template_files():
        payload = _read_json(path)
        entry = TemplateCatalogEntry.model_validate(payload)
        entries.append(entry)
    return entries
