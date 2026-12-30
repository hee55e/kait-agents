from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException


router = APIRouter(prefix="/system")

_MANIFEST_PATH = (
    Path(__file__).resolve().parents[2]
    / "core"
    / "viewport"
    / "slots"
    / "simulator"
    / "map_manifest.json"
)


def _load_manifest() -> dict[str, Any]:
    if not _MANIFEST_PATH.exists():
        raise HTTPException(status_code=500, detail="Simulator map manifest is missing.")
    try:
        content = _MANIFEST_PATH.read_text(encoding="utf-8")
        payload = json.loads(content)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - fail-closed runtime guard
        raise HTTPException(status_code=500, detail=f"Failed to load simulator manifest: {exc}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Simulator map manifest is malformed.")
    return payload


@router.get("/simulator/map-manifest")
async def get_simulator_map_manifest() -> dict[str, Any]:
    return _load_manifest()
