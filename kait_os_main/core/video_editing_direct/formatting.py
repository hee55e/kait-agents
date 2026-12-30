from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .contracts import VideoEditingError


def slug(value: Any, fallback: str = "video_project") -> str:
    text = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(value or fallback)).strip("._-")
    return (text or fallback)[:96]


def local_identifier(value: Any, *, field: str) -> str:
    """Validate filename components, never normalize a path into an identifier."""
    text = str(value or "").strip()
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,127}", text)
        or text.endswith(".")
        or text.split(".", 1)[0].upper() in reserved
    ):
        raise VideoEditingError(
            f"{field} must be a safe local identifier, not a path",
            error_code="invalid_identifier",
            detail={"field": field},
        )
    return text


def coerce_path(value: Any, *, field: str, required: bool = False) -> Path | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise VideoEditingError(f"{field} is required", error_code="missing_path", detail={"field": field})
        return None
    return Path(str(value)).expanduser().resolve()


def coerce_project_path(
    value: Any,
    *,
    field: str,
    project_dir: Path,
    required: bool = False,
    extra_roots: tuple[Path, ...] = (),
) -> Path | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise VideoEditingError(f"{field} is required", error_code="missing_path", detail={"field": field})
        return None
    path = Path(str(value)).expanduser()
    if path.is_absolute():
        return path.resolve()
    roots = (project_dir, *extra_roots)
    candidates = [(root / path).expanduser() for root in roots]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return candidates[0].resolve()


def fmt(seconds: float) -> str:
    return f"{max(0.0, float(seconds)):06.2f}"


def srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - math.floor(seconds)) * 1000))
    if ms >= 1000:
        s += 1
        ms -= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def word_text(word: dict[str, Any]) -> str:
    text = str(word.get("text") or "").strip()
    if word.get("type") == "audio_event" and text and not text.startswith("("):
        return f"({text})"
    return text


def grade_filter(value: Any) -> str:
    raw = str(value or "").strip()
    presets = {
        "": "",
        "none": "",
        "auto": "eq=contrast=1.03:saturation=0.98",
        "subtle": "eq=contrast=1.03:saturation=0.98",
        "neutral_punch": "eq=contrast=1.06:brightness=0.0:saturation=1.0,curves=master='0/0 0.25/0.23 0.75/0.77 1/1'",
        "warm_cinematic": "eq=contrast=1.12:brightness=-0.02:saturation=0.88",
    }
    return presets.get(raw, raw)
