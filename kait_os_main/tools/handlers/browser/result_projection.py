from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from .media_projection import (
    collect_browser_coordinate_frame,
    collect_browser_element_capture,
    minimal_model_image_part,
)
from .response_compaction import (
    _compact_browser_state_payload,
    _normalize_id,
    _prune_browser_session_payload,
)

_AFTER_PROJECTION_KEYS = {"snapshot", "extract", "state"}


def browser_url_domain(url: object) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url)
    except Exception:
        return None
    if parsed.scheme == "about":
        return "about"
    return parsed.netloc or parsed.scheme or None


def extract_discovery_page_state(
    live_state_payload: dict[str, object] | None,
) -> dict[str, object] | None:
    if not isinstance(live_state_payload, dict) or live_state_payload.get("success") is False:
        return None
    candidates: list[dict[str, object]] = []
    payload = live_state_payload.get("payload")
    if isinstance(payload, dict):
        page_state = payload.get("page_state")
        if isinstance(page_state, dict):
            candidates.append(page_state)
        candidates.append(payload)
    page_state = live_state_payload.get("page_state")
    if isinstance(page_state, dict):
        candidates.append(page_state)
    candidates.append(live_state_payload)

    page: dict[str, object] = {}
    for candidate in candidates:
        url = candidate.get("url") or candidate.get("current_url") or candidate.get("post_action_url")
        title = candidate.get("title") or candidate.get("current_title") or candidate.get("post_action_title")
        target_id = candidate.get("target_id") or candidate.get("current_target_id") or candidate.get("targetId")
        is_loading = candidate.get("is_loading")
        if is_loading is None:
            is_loading = candidate.get("loading")
        if url is not None and "url" not in page:
            page["url"] = url
        if title is not None and "title" not in page:
            page["title"] = title
        if target_id is not None and "target_id" not in page:
            page["target_id"] = target_id
        if isinstance(is_loading, bool) and "is_loading" not in page:
            page["is_loading"] = is_loading
    domain = browser_url_domain(page.get("url"))
    if domain:
        page.setdefault("domain", domain)
    return page or None


def compact_session_shell(payload: dict[str, object]) -> dict[str, object]:
    return _prune_browser_session_payload(
        {key: value for key, value in payload.items() if value is not None},
        parent_key="surface_session",
    )


def compact_browser_session_shell(payload: dict[str, object]) -> dict[str, object]:
    normalized = _prune_browser_session_payload(
        {key: value for key, value in payload.items() if value is not None},
        parent_key="browser_session",
    )
    if normalized.get("status") == "pending" or normalized.get("is_connected") is False:
        normalized.pop("current_url", None)
        normalized.pop("current_title", None)
        normalized.pop("current_target_id", None)
    return normalized


def pop_display_snapshot_from_payload(payload: dict[str, object]) -> dict[str, object] | None:
    display_snapshot = payload.pop("display_snapshot", None)
    resolved_display_snapshot = display_snapshot if isinstance(display_snapshot, dict) else None
    for nested_key in ("resolved_target", "coordinate_transform"):
        nested = payload.get(nested_key)
        if not isinstance(nested, dict):
            continue
        nested_display_snapshot = nested.pop("display_snapshot", None)
        if resolved_display_snapshot is None and isinstance(nested_display_snapshot, dict):
            resolved_display_snapshot = nested_display_snapshot
    return resolved_display_snapshot


def strip_inline_screenshot_payload(value: object) -> object:
    """Normalize browser screenshot payloads without dropping model-visible media."""

    if isinstance(value, dict):
        normalized = {
            key: strip_inline_screenshot_payload(payload)
            for key, payload in value.items()
        }
        if normalized.get("saved") == normalized.get("path"):
            normalized.pop("saved", None)
        return normalized
    if isinstance(value, list):
        return [strip_inline_screenshot_payload(item) for item in value]
    return value


def is_browser_model_visible_content_part(part: object) -> bool:
    if not isinstance(part, dict):
        return False
    part_type = part.get("type")
    if part_type == "image_url":
        image_url = part.get("image_url")
        url = image_url.get("url") if isinstance(image_url, dict) else part.get("url")
        if not isinstance(url, str):
            return False
        normalized_url = url.strip().lower()
        return normalized_url.startswith(("data:image/", "http://", "https://", "/files/"))
    return part_type in {"image", "input_image"}


def dedupe_browser_output_segments(
    output_segments: list[dict[str, object]],
) -> list[dict[str, object]]:
    deduped: list[dict[str, object]] = []
    seen: set[str] = set()
    for segment in output_segments:
        if not isinstance(segment, dict):
            continue
        try:
            fingerprint = json.dumps(segment, sort_keys=True, ensure_ascii=False)
        except TypeError:
            fingerprint = repr(segment)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        deduped.append(dict(segment))
    return deduped


def collect_browser_model_content_parts(value: object) -> list[dict[str, object]]:
    """Collect the image parts the model sees, projected to their minimal shape.

    The raw artifact keeps its provenance for storage and the UI; what crosses
    into provider history is only the image plus its coordinate basis.
    """

    if not isinstance(value, dict):
        return []
    collected: list[dict[str, object]] = []
    content = value.get("content")
    if isinstance(content, list):
        collected.extend(
            minimal_model_image_part(part)
            for part in content
            if is_browser_model_visible_content_part(part)
        )
    for key in ("payload", "screenshot"):
        nested = value.get(key)
        if isinstance(nested, dict):
            collected.extend(collect_browser_model_content_parts(nested))
    return dedupe_browser_output_segments(collected)


def strip_browser_model_content_parts(value: object) -> object:
    if isinstance(value, list):
        return [strip_browser_model_content_parts(item) for item in value]
    if not isinstance(value, dict):
        return value
    normalized = {
        key: strip_browser_model_content_parts(payload)
        for key, payload in value.items()
    }
    content = normalized.get("content")
    if isinstance(content, list) and any(
        is_browser_model_visible_content_part(part) for part in content
    ):
        normalized.pop("content", None)
    return normalized


def strip_browser_overview_nested_output_segments(value: object) -> object:
    if isinstance(value, list):
        return [strip_browser_overview_nested_output_segments(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: strip_browser_overview_nested_output_segments(payload)
        for key, payload in value.items()
        if key != "output_segments"
    }


def append_browser_model_content(
    response: dict[str, object],
    content_parts: list[dict[str, object]],
) -> None:
    if not content_parts:
        return
    existing = response.get("content")
    merged: list[dict[str, object]] = []
    if isinstance(existing, list):
        merged.extend(dict(part) for part in existing if isinstance(part, dict))
    merged.extend(dict(part) for part in content_parts if isinstance(part, dict))
    response["content"] = dedupe_browser_output_segments(merged)


def take_output_segments(payload: dict[str, object]) -> list[dict[str, object]]:
    output_segments = payload.pop("output_segments", None)
    if not isinstance(output_segments, list):
        return []
    return [dict(segment) for segment in output_segments if isinstance(segment, dict)]


def promote_browser_output_segments(
    result_payload: dict[str, object],
) -> tuple[dict[str, object], list[dict[str, object]]]:
    normalized = dict(result_payload)
    promoted_segments = take_output_segments(normalized)
    payload = normalized.get("payload")
    if not isinstance(payload, dict):
        return normalized, dedupe_browser_output_segments(promoted_segments)

    compact_payload = dict(payload)
    promoted_segments.extend(take_output_segments(compact_payload))
    screenshot_payload = compact_payload.get("screenshot")
    if isinstance(screenshot_payload, dict):
        compact_screenshot = dict(screenshot_payload)
        promoted_segments.extend(take_output_segments(compact_screenshot))
        compact_payload["screenshot"] = compact_screenshot
    normalized["payload"] = compact_payload
    return normalized, dedupe_browser_output_segments(promoted_segments)


def append_browser_output_segments(
    response: dict[str, object],
    output_segments: list[dict[str, object]],
) -> None:
    if not output_segments:
        return
    existing = response.get("output_segments")
    if isinstance(existing, list):
        response["output_segments"] = dedupe_browser_output_segments(
            [*existing, *output_segments]
        )
    else:
        response["output_segments"] = dedupe_browser_output_segments(
            list(output_segments)
        )


def summarize_browser_screenshot_success(result_payload: dict[str, object]) -> dict[str, object]:
    payload = result_payload.get("payload") if isinstance(result_payload.get("payload"), dict) else {}
    summary: dict[str, object] = {"success": True, "kind": "screenshot"}
    for key in ("mime_type", "width", "height"):
        value = payload.get(key) if isinstance(payload, dict) else None
        if value is not None:
            summary[key] = value
    return summary


def summarize_browser_screenshot_failure(raw_result: dict[str, object]) -> dict[str, object]:
    payload = raw_result.get("payload") if isinstance(raw_result.get("payload"), dict) else {}
    error_code = _normalize_id(
        raw_result.get("error_code") or payload.get("error_code")
    ) or "browser_screenshot_failed"
    message = _normalize_id(
        raw_result.get("error") or payload.get("error")
    ) or "Screenshot evidence capture failed"
    return {"success": False, "error": {"code": error_code, "message": message}}


def browser_navigation_failure_code(result_payload: dict[str, object]) -> str:
    payload = result_payload.get("payload") if isinstance(result_payload.get("payload"), dict) else {}
    return _normalize_id(
        result_payload.get("error_code") or payload.get("error_code")
    ) or "browser_navigation_failed"


def normalize_after_projection_request(options: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(options, dict):
        return {}
    raw_after = options.get("after")
    if not isinstance(raw_after, dict):
        return {}
    normalized: dict[str, object] = {}
    for key in _AFTER_PROJECTION_KEYS:
        value = raw_after.get(key)
        if value is None or value is False:
            continue
        if value is True:
            normalized[key] = {}
        elif isinstance(value, dict):
            normalized[key] = dict(value)
        else:
            raise ValueError(f"options.after.{key} must be true or an object")
    return normalized


def compact_after_snapshot_payload(payload: dict[str, object]) -> dict[str, object]:
    compacted: dict[str, object] = {}
    for key in ("format", "snapshot", "refs_mode", "truncated", "stats"):
        value = payload.get(key)
        if value is not None:
            compacted[key] = value
    return compacted or dict(payload)


def compact_after_extract_result(result: object) -> dict[str, object]:
    if not isinstance(result, dict):
        return {"value": result}
    compacted: dict[str, object] = {}
    for key in ("content", "item", "items", "count", "coverage", "truncated", "stats"):
        value = result.get(key)
        if value is not None:
            compacted[key] = value
    return compacted or dict(result)


def compact_after_state_result(result_payload: dict[str, object]) -> dict[str, object]:
    payload = result_payload.get("payload") if isinstance(result_payload, dict) else None
    if not isinstance(payload, dict):
        return dict(result_payload)
    page_state = extract_discovery_page_state({"payload": payload}) or {}
    observed = payload.get("observed")
    if isinstance(observed, dict):
        page_state.setdefault("observed", observed)
    state = _compact_browser_state_payload(dict(payload))
    compacted: dict[str, object] = {}
    if page_state:
        compacted["page_state"] = page_state
    if state:
        compacted["state"] = state
    return compacted or {"success": result_payload.get("success") is not False}


def browser_external_content(kind: str) -> dict[str, object]:
    return {
        "untrusted": True,
        "source": "browser",
        "kind": kind,
        "wrapped": True,
    }


_UNTRUSTED_CONTENT_CLOSE_TAG_RE = re.compile(r"</(\s*browser_untrusted_content)", re.IGNORECASE)


def wrap_browser_untrusted_content(*, kind: str, text: object) -> str | None:
    normalized = _normalize_id(text)
    if normalized is None:
        return None
    # Page text must not be able to close the wrapper and speak outside it.
    normalized = _UNTRUSTED_CONTENT_CLOSE_TAG_RE.sub(r"<\\/\1", normalized)
    return (
        f'<browser_untrusted_content source="browser" kind="{kind}">\n'
        f"{normalized}\n"
        "</browser_untrusted_content>"
    )


def extract_browser_result_text(result: object) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in ("content", "excerpt", "text", "markdown"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value
    items = result.get("items")
    if not isinstance(items, list):
        return None
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = _normalize_id(
            item.get("text")
            or item.get("title")
            or item.get("content")
            or item.get("url")
        )
        if text:
            lines.append(text)
    return "\n".join(lines) if lines else None


def tabs_content_text(tabs: list[dict[str, object]]) -> str | None:
    lines: list[str] = []
    for index, tab in enumerate(tabs, start=1):
        title = _normalize_id(tab.get("title")) or "Untitled"
        url = _normalize_id(tab.get("url")) or ""
        active = " active" if tab.get("active") else ""
        # runtime='user_chrome': the owner's own tab in the KAIT group (KAIT may not close it).
        owner = " [owner's tab]" if tab.get("owner_shared") is True else ""
        lines.append(f"{index}.{active} {title} {url}{owner}".strip())
    return "\n".join(lines) if lines else None


def compact_action_result_shell(
    result_payload: dict[str, object],
) -> tuple[dict[str, object], dict[str, object] | None]:
    normalized = strip_inline_screenshot_payload(dict(result_payload))
    payload = normalized.get("payload")
    if not isinstance(payload, dict):
        return normalized, None
    compact_payload = dict(payload)
    display_snapshot = pop_display_snapshot_from_payload(compact_payload)
    normalized["payload"] = compact_payload
    return normalized, display_snapshot


__all__ = [
    "append_browser_model_content",
    "append_browser_output_segments",
    "browser_external_content",
    "collect_browser_coordinate_frame",
    "collect_browser_element_capture",
    "browser_navigation_failure_code",
    "browser_url_domain",
    "collect_browser_model_content_parts",
    "compact_action_result_shell",
    "compact_after_extract_result",
    "compact_after_snapshot_payload",
    "compact_after_state_result",
    "compact_browser_session_shell",
    "compact_session_shell",
    "dedupe_browser_output_segments",
    "extract_browser_result_text",
    "extract_discovery_page_state",
    "normalize_after_projection_request",
    "promote_browser_output_segments",
    "strip_browser_model_content_parts",
    "strip_browser_overview_nested_output_segments",
    "strip_inline_screenshot_payload",
    "summarize_browser_screenshot_failure",
    "summarize_browser_screenshot_success",
    "tabs_content_text",
    "wrap_browser_untrusted_content",
]
