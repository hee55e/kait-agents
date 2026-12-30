from __future__ import annotations

from datetime import datetime, timezone
from email.utils import formatdate, parsedate_to_datetime
from typing import Any

from fastapi import Request, Response

_ASSET_CACHE_CONTROL = "private, max-age=31536000, immutable"


def _coerce_mtime(value: Any) -> float:
    try:
        return max(0.0, float(value))
    except Exception:
        return 0.0


def _coerce_size(value: Any) -> int:
    try:
        return max(0, int(value))
    except Exception:
        return 0


def _build_etag(stat: dict[str, Any]) -> str:
    raw_etag = stat.get("etag")
    if isinstance(raw_etag, str) and raw_etag.strip():
        stripped = raw_etag.strip()
        if stripped.startswith(("\"", "W/\"")):
            return stripped
        return f'"{stripped}"'

    size = _coerce_size(stat.get("size"))
    mtime_ms = int(_coerce_mtime(stat.get("mtime")) * 1000)
    return f'"{size:x}-{mtime_ms:x}"'


def build_asset_cache_headers(
    stat: dict[str, Any],
    *,
    cache_control: str = _ASSET_CACHE_CONTROL,
) -> dict[str, str]:
    mtime = _coerce_mtime(stat.get("mtime"))
    return {
        "Cache-Control": cache_control,
        "ETag": _build_etag(stat),
        "Last-Modified": formatdate(mtime, usegmt=True),
    }


def _normalize_if_none_match_values(raw_value: str) -> set[str]:
    values: set[str] = set()
    for part in raw_value.split(","):
        normalized = part.strip()
        if normalized:
            values.add(normalized)
    return values


def is_asset_not_modified(request: Request, headers: dict[str, str]) -> bool:
    current_etag = headers.get("ETag")
    if_none_match = request.headers.get("if-none-match")
    if current_etag and if_none_match:
        normalized = _normalize_if_none_match_values(if_none_match)
        if "*" in normalized or current_etag in normalized:
            return True

    if if_none_match:
        return False

    if_modified_since = request.headers.get("if-modified-since")
    last_modified = headers.get("Last-Modified")
    if not if_modified_since or not last_modified:
        return False

    try:
        request_dt = parsedate_to_datetime(if_modified_since)
        last_modified_dt = parsedate_to_datetime(last_modified)
    except Exception:
        return False

    if request_dt is None or last_modified_dt is None:
        return False

    if request_dt.tzinfo is None:
        request_dt = request_dt.replace(tzinfo=timezone.utc)
    if last_modified_dt.tzinfo is None:
        last_modified_dt = last_modified_dt.replace(tzinfo=timezone.utc)

    request_dt = request_dt.astimezone(timezone.utc)
    last_modified_dt = last_modified_dt.astimezone(timezone.utc)
    request_dt = request_dt.replace(microsecond=0)
    last_modified_dt = last_modified_dt.replace(microsecond=0)
    return request_dt >= last_modified_dt


def build_not_modified_response(headers: dict[str, str]) -> Response:
    return Response(status_code=304, headers=headers)


def build_variant_asset_cache_headers(
    stat: dict[str, Any],
    *,
    variant_key: str,
    cache_control: str = _ASSET_CACHE_CONTROL,
) -> dict[str, str]:
    headers = build_asset_cache_headers(stat, cache_control=cache_control)
    headers["ETag"] = f'{headers["ETag"][:-1]}:{variant_key}"' if headers["ETag"].endswith('"') else headers["ETag"]
    return headers


__all__ = [
    "build_asset_cache_headers",
    "build_variant_asset_cache_headers",
    "is_asset_not_modified",
    "build_not_modified_response",
]
