from __future__ import annotations

from pathlib import Path
from typing import Any


def media_type_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    if suffix in {".mp4", ".m4v"}:
        return "video/mp4"
    if suffix == ".mov":
        return "video/quicktime"
    if suffix == ".srt":
        return "text/plain"
    if suffix == ".json":
        return "application/json"
    if suffix == ".md":
        return "text/markdown"
    return "application/octet-stream"


def artifact_record(path: Path, *, role: str, title: str | None = None) -> dict[str, Any]:
    return {
        "role": role,
        "title": title or path.name,
        "path": str(path),
        "filename": path.name,
        "media_type": media_type_for_path(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else None,
        "asset_hint": {
            "tool": "assets",
            "action": "materialize",
            "source": {"kind": "local_path", "value": str(path)},
            "destination": f"assets/imported/{path.name}",
        },
    }


def timeline_visual_block(path: Path, *, title: str, start: float, end: float) -> dict[str, Any]:
    return {
        "type": "visual_block",
        "component": "video_timeline_view",
        "component_version": "1.0",
        "schema_version": "1.0",
        "title": title,
        "interactive": True,
        "data": {
            "image": {"path": str(path), "media_type": media_type_for_path(path)},
            "time_range": {"start": start, "end": end},
            "asset_hint": artifact_record(path, role="timeline_view")["asset_hint"],
        },
    }


def video_generation_segment(path: Path, *, title: str = "Rendered video", duration: float | None = None) -> dict[str, Any]:
    segment: dict[str, Any] = {
        "type": "video_generation",
        "url": str(path),
        "media_type": media_type_for_path(path),
        "content": {"path": str(path), "asset_hint": artifact_record(path, role="rendered_video")["asset_hint"]},
        "title": title,
    }
    if duration is not None:
        segment["duration"] = duration
    return segment
