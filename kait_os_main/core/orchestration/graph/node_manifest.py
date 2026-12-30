"""Node manifest loader (shared by schema validator and API)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .node_types import resolve_node_type

logger = logging.getLogger(__name__)

_MANIFESTS_DIR = Path(__file__).parent / "nodes" / "manifests"
_manifest_cache: dict[str, dict[str, Any]] = {}
_missing_manifest_cache: set[str] = set()


def _normalize_manifest_name(node_type: str) -> str | None:
    if not node_type:
        return None

    node_type = node_type.strip().lower()
    resolved = resolve_node_type({"type": node_type})
    if resolved:
        return f"{resolved.value}_node"

    if node_type.endswith("_node"):
        return node_type

    return node_type


def load_node_manifest(node_type: str) -> dict[str, Any] | None:
    """Load a node manifest by node type or alias."""
    manifest_name = _normalize_manifest_name(node_type)
    if not manifest_name:
        return None

    if manifest_name in _manifest_cache:
        return _manifest_cache[manifest_name]

    manifest_path = _MANIFESTS_DIR / f"{manifest_name}.json"
    if not manifest_path.exists():
        if manifest_name not in _missing_manifest_cache:
            logger.debug(
                "[NodeManifest] Manifest not found for node type '%s' (%s)",
                node_type,
                manifest_path,
            )
            _missing_manifest_cache.add(manifest_name)
        return None

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.error("[NodeManifest] Failed to read %s: %s", manifest_path, exc)
        return None

    _manifest_cache[manifest_name] = manifest
    _missing_manifest_cache.discard(manifest_name)
    return manifest


def list_node_manifests() -> dict[str, dict[str, Any]]:
    """Return all node manifests keyed by normalized manifest name."""
    if not _MANIFESTS_DIR.exists():
        return {}

    manifests: dict[str, dict[str, Any]] = {}
    for manifest_path in _MANIFESTS_DIR.glob("*.json"):
        manifest_name = manifest_path.stem
        if manifest_name in _manifest_cache:
            manifests[manifest_name] = _manifest_cache[manifest_name]
            continue

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error("[NodeManifest] Failed to read %s: %s", manifest_path, exc)
            continue

        _manifest_cache[manifest_name] = manifest
        manifests[manifest_name] = manifest

    return manifests
