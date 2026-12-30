from __future__ import annotations

"""Pure normalization contracts shared by Browser-Use viewport session owners."""

from collections.abc import Mapping


def normalize_optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalized_navigation_url(value: object) -> str | None:
    """Normalize a browser URL for post-navigation equality checks."""
    normalized = normalize_optional_text(value)
    if normalized is None:
        return None
    try:
        from urllib.parse import urlsplit, urlunsplit

        parsed = urlsplit(normalized)
    except (TypeError, ValueError):
        return normalized
    if not parsed.scheme or not parsed.netloc:
        return normalized
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, ""))


def navigation_state_matches_requested_url(
    state: Mapping[str, object],
    requested_url: str,
) -> bool:
    current_url = normalized_navigation_url(state.get("current_url") or state.get("url"))
    expected_url = normalized_navigation_url(requested_url)
    return bool(
        state.get("connected")
        and current_url
        and expected_url
        and current_url == expected_url
    )


def browser_use_result_success(result: object) -> bool:
    return not (
        isinstance(result, Mapping)
        and normalize_optional_text(result.get("error"))
    )


def normalize_summary_screenshot_base64(value: object) -> str | None:
    text = normalize_optional_text(value)
    if text is None:
        return None
    if text.startswith("data:") and "," in text:
        _, _, payload = text.partition(",")
        return normalize_optional_text(payload)
    return text


def is_opaque_like_browser_url(url: str | None) -> bool:
    normalized = normalize_optional_text(url)
    if normalized is None:
        return False
    return normalized.lower().startswith(("data:", "about:", "blob:"))


def positive_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        resolved = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return resolved if resolved > 0 else None


def browser_screenshot_coordinate_space(
    state: Mapping[str, object],
) -> dict[str, object] | None:
    viewport_width = positive_int(state.get("viewport_width"))
    viewport_height = positive_int(state.get("viewport_height"))
    if viewport_width is None or viewport_height is None:
        return None
    payload: dict[str, object] = {
        "coordinate_system": "viewport_css_px",
        "unit": "css_px",
        "origin": "top_left",
        "viewport_width": viewport_width,
        "viewport_height": viewport_height,
        "width": viewport_width,
        "height": viewport_height,
    }
    for source_key, target_key in (
        ("page_width", "page_width"),
        ("page_height", "page_height"),
        ("scroll_x", "scroll_x"),
        ("scroll_y", "scroll_y"),
        ("device_scale_factor", "device_scale_factor"),
        ("current_target_id", "target_id"),
        ("current_url", "current_url"),
        ("current_title", "current_title"),
    ):
        value = state.get(source_key)
        if value not in (None, ""):
            payload[target_key] = value
    return payload


def resolved_title_for_browser_tab(
    *,
    tab_title: object,
    tab_url: object,
    current_title: object,
    current_url: object,
    active: bool,
) -> str | None:
    title = normalize_optional_text(tab_title)
    url = normalize_optional_text(tab_url)
    resolved_current_title = normalize_optional_text(current_title)
    resolved_current_url = normalize_optional_text(current_url)
    if active and resolved_current_title:
        return resolved_current_title
    if title and title != "Empty Tab" and title != url:
        return title
    if resolved_current_title and (
        active or (resolved_current_url and resolved_current_url == url)
    ):
        return resolved_current_title
    if title and title != "Empty Tab":
        return title
    return resolved_current_title or title or url


__all__ = [
    "browser_screenshot_coordinate_space",
    "browser_use_result_success",
    "is_opaque_like_browser_url",
    "navigation_state_matches_requested_url",
    "normalize_optional_text",
    "normalize_summary_screenshot_base64",
    "positive_int",
    "resolved_title_for_browser_tab",
]
