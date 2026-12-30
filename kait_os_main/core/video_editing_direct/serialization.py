from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .contracts import VideoEditingError


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise VideoEditingError("JSON file not found", error_code="file_not_found", detail={"path": str(path)}) from exc
    except json.JSONDecodeError as exc:
        raise VideoEditingError("Invalid JSON", error_code="invalid_json", detail={"path": str(path), "line": exc.lineno, "column": exc.colno}) from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
