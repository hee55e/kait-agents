"""Translate the Brave Search wire contract at the World provider boundary."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping

_WEB_FRESHNESS = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
_UNSUPPORTED_OPTIONS = (
    "include_domains", "domains", "exclude_domains", "search_depth", "include_answer",
    "include_raw_content", "chunks_per_source", "include_images", "include_image_descriptions",
    "include_favicon", "auto_parameters", "exact_match", "offset",
)


def map_brave_search_args(
    target_ref: str, request: Mapping[str, object], options: Mapping[str, object],
) -> dict[str, object]:
    is_image = target_ref == "brave_image_search"

    def value(*keys: str) -> object:
        for scope in (request, options):
            for key in keys:
                if key in scope and scope[key] is not None:
                    return scope[key]
        return None

    query = request.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 400 or len(query.split()) > 50:
        raise ValueError("Brave needs a non-empty query of at most 400 characters and 50 words.")
    mapped: dict[str, object] = {"query": query}
    limit = 200 if is_image else 20
    count = value("max_results")
    if count is not None:
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= limit:
            raise ValueError(f"Brave {target_ref} max_results must be an integer in 1..{limit}.")
        mapped["count"] = count
    else:
        mapped["count"] = 10

    for field in _UNSUPPORTED_OPTIONS:
        if field in {"include_domains", "domains"}:
            if field == "domains":
                continue
            supplied = value("include_domains", "domains")
        else:
            supplied = value(field)
        if supplied not in (None, False, "", "false", [], ()) or (field == "offset" and supplied is not None):
            raise ValueError(f"{target_ref} does not support the requested {field} constraint.")

    safe = value("safe_search")
    if safe is not None:
        if isinstance(safe, bool):
            safe = "active" if safe else "off"
        elif isinstance(safe, str):
            safe = safe.strip().lower()
        if safe == "active":
            safe = "strict" if is_image else "moderate"
        supported = ("off", "strict") if is_image else ("off", "moderate", "strict")
        if safe not in supported:
            raise ValueError(f"{target_ref} safe_search supports {', '.join(supported)} or active.")
        mapped["safesearch"] = safe

    country = value("country")
    if country is not None:
        if not isinstance(country, str) or not re.fullmatch(r"[A-Z]{2}|ALL", country.strip().upper()):
            raise ValueError("Brave country must be a two-letter country code or ALL.")
        mapped["country"] = country.strip().upper()

    topic, time_range, start, end = (value(k) for k in ("topic", "time_range", "start_date", "end_date"))
    if topic not in (None, "general"):
        raise ValueError(f"{target_ref} does not support the requested topic.")
    if is_image and any(v is not None for v in (time_range, start, end)):
        raise ValueError("Brave Image Search does not support freshness constraints.")
    if start is not None or end is not None:
        if time_range is not None or not all(isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) for v in (start, end)):
            raise ValueError("Brave requires both start_date and end_date (YYYY-MM-DD), without time_range.")
        assert isinstance(start, str) and isinstance(end, str)
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("Brave start_date must not be after end_date.")
        mapped["freshness"] = f"{start}to{end}"
    elif time_range is not None:
        if not isinstance(time_range, str) or time_range not in _WEB_FRESHNESS:
            raise ValueError("Brave time_range must be day, week, month or year.")
        mapped["freshness"] = _WEB_FRESHNESS[time_range]
    return mapped


def brave_web_results(payload: object) -> list[object]:
    web = payload.get("web") if isinstance(payload, dict) else None
    records = web.get("results") if isinstance(web, dict) else None
    return records if isinstance(records, list) else []


def _http_url(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip().startswith(("https://", "http://")) else None


def brave_image_results(payload: object) -> list[object]:
    records = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(records, list):
        return []
    result: list[object] = []
    for item in records:
        if not isinstance(item, dict):
            result.append(None)
            continue
        properties, thumbnail = item.get("properties"), item.get("thumbnail")
        original_url = _http_url(properties.get("url")) if isinstance(properties, dict) else None
        thumbnail_url = _http_url(thumbnail.get("src")) if isinstance(thumbnail, dict) else None
        result.append({
            "image_url": original_url or thumbnail_url,
            "width": properties.get("width") if original_url else None,
            "height": properties.get("height") if original_url else None,
            "thumbnail_url": thumbnail_url,
            "source_url": _http_url(item.get("url")),
            "title": item.get("title"),
        })
    return result
