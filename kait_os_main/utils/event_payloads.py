from __future__ import annotations

from typing import Any


def build_error_event(message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    data = {"message": message}
    if details:
        data.update(details)
    return {"type": "error", "error": data}
