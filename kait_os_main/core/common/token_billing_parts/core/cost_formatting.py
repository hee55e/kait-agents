from __future__ import annotations


def _format_usd(value: float | None) -> str | None:
    if value is None:
        return None
    if value < 0:
        value = 0.0
    formatted = f"{value:.6f}".rstrip("0").rstrip(".")
    if not formatted:
        formatted = "0"
    return f"${formatted}"


__all__ = [
    "_format_usd",
]
