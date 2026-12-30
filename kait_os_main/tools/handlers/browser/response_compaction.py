"""Pure response-shaping helpers for browser tool results.

The dispatcher keeps the public action facade.  This module owns deterministic,
side-effect-free compaction/summary helpers so they can be tested without a live
browser runtime.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from kait_os_main.core.common.payload_sanitizer import redact_sensitive_payload, sanitize_text_payload
from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload

from .response_size import json_payload_size_bytes

_DEFAULT_MAX_URL_CHARS = 300
_DATA_URL_PREFIX = "data:"
_STALE_EMPTY_TAB_TITLE = "Empty Tab"
_MAX_COMPACT_CAPTURE_TRACE_ENTRIES = 8
_DEFAULT_SESSION_SUMMARY_BYTE_LIMIT = 1024
_BROWSER_SESSION_SUMMARY_DROP_KEYS = {
    "capabilities",
    "created_at",
    "updated_at",
    "handoff_policy",
    "interrupt_policy",
    "transport",
    "profile_strategy",
    "spatial_mode",
    "authority_profile",
    "authority_owner_kind",
    "semantic_owner_id",
    "operator_ai_id",
    "owner_profile_id",
    "bound_ai_id",
    "user_id",
    "diagnostics",
    "scope_diagnostics",
}
_BROWSER_SESSION_SUMMARY_DROP_PRIORITY = (
    "current_target_id",
    "current_title",
    "current_url",
    "surface_session_id",
)
_BROWSER_OCCUPANCY_PREFERRED_KEYS = (
    "state",
    "lease",
    "last_actor",
    "active_lease",
    "takeover",
    "recommended_action",
)
_BROWSER_OCCUPANCY_LEASE_SUMMARY_KEYS = ("active", "expired")
_BROWSER_OCCUPANCY_ACTIVE_LEASE_KEYS = (
    "lease_id",
    "holder",
    "action_kind",
    "acquired_at",
    "expires_at",
    "expired",
)
_BROWSER_OCCUPANCY_ACTOR_KEYS = ("kind", "actor_id", "source", "action_kind", "outcome", "at")
_BROWSER_OCCUPANCY_TAKEOVER_KEYS = ("allowed", "reason")
_BROWSER_SESSION_PREFERRED_KEYS = (
    "target_control",
    "browser_session_id",
    "surface_session_id",
    "viewport_id",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "current_url",
    "current_title",
    "current_target_id",
    "recommended_next_action",
)
_BROWSER_SESSION_ESSENTIAL_KEYS = (
    "target_control",
    "browser_session_id",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "recommended_next_action",
)
_SURFACE_SESSION_PREFERRED_KEYS = (
    "surface_session_id",
    "browser_session_id",
    "viewport_id",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "recommended_next_action",
)
_SURFACE_SESSION_ESSENTIAL_KEYS = (
    "surface_session_id",
    "browser_session_id",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "recommended_next_action",
)
_GENERIC_SESSION_PREFERRED_KEYS = (
    "target_control",
    "session_id",
    "viewport_id",
    "session_ref",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "current_page",
    "recommended_next_action",
)
_GENERIC_SESSION_ESSENTIAL_KEYS = (
    "target_control",
    "session_id",
    "viewport_id",
    "session_ref",
    "attachment",
    "runtime_mode",
    "status",
    "is_connected",
    "occupancy",
    "recommended_next_action",
)

_CAMEL_TO_SNAKE_OVERRIDES = {
    "canGoBack": "can_go_back",
    "canGoForward": "can_go_forward",
    "coordinateSpace": "coordinate_space",
    "targetId": "target_id",
    "mimeType": "mime_type",
    "includeScreenshot": "include_screenshot",
    "deltaX": "delta_x",
    "deltaY": "delta_y",
    "timeMs": "time_ms",
    "timeoutMs": "timeout_ms",
    "holdMs": "hold_ms",
    "textGone": "text_gone",
    "sourceRef": "source_ref",
    "targetRef": "target_ref",
    "currentUrl": "current_url",
    "currentTitle": "current_title",
    "currentTargetId": "current_target_id",
    "postActionUrl": "post_action_url",
    "postActionTitle": "post_action_title",
    "postActionTextExcerpt": "post_action_text_excerpt",
    "postActionTextLength": "post_action_text_length",
    "postActionActiveElement": "post_action_active_element",
    "postActionActiveElementRole": "post_action_active_element_role",
    "postActionActiveElementValue": "post_action_active_element_value",
    "postActionReady": "post_action_ready",
    "postActionLoading": "post_action_loading",
    "postActionChanged": "post_action_changed",
    "postActionSettled": "post_action_settled",
    "availablePresets": "available_presets",
    "displaySnapshot": "display_snapshot",
    "resolvedTarget": "resolved_target",
    "coordinateTransform": "coordinate_transform",
    "textSample": "text_sample",
    "textLength": "text_length",
    "isLoading": "is_loading",
    "pageWidth": "page_width",
    "pageHeight": "page_height",
    "scrollX": "scroll_x",
    "scrollY": "scroll_y",
    "viewportWidth": "viewport_width",
    "viewportHeight": "viewport_height",
    "deviceScaleFactor": "device_scale_factor",
}
_CAMEL_BOUNDARY_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_BOUNDARY_2 = re.compile(r"([a-z0-9])([A-Z])")
_BROWSER_STATIC_TMI_KEYS = {
    "available_presets",
    "available_preset",
    "preset_catalog",
    "coordinate_space_presets",
}
_BROWSER_METHOD_KEEP_PARENTS = {"asset", "image_to_dom"}
_BROWSER_DUPLICATE_SKIP_PARENTS = {
    "asset",
    "source",
    "provenance",
    "tabs",
    "sessions",
    "snapshot",
    "refs",
    "output_segments",
    "content",
    "image_url",
}
_PAGE_STATE_SOURCE_PATHS = (
    ("result", "payload"),
    ("navigation_result", "payload"),
    ("live_state", "payload"),
    ("browser_session",),
    ("display_snapshot",),
    ("result",),
    ("snapshot",),
)
_PAGE_STATE_FIELD_ALIASES = {
    "url": ("post_action_url", "current_url", "url"),
    "title": ("post_action_title", "current_title", "title"),
    "target_id": ("post_action_target_id", "current_target_id", "target_id"),
    "text_excerpt": ("post_action_text_excerpt", "text_excerpt", "text_sample", "excerpt"),
    "text_length": ("post_action_text_length", "text_length"),
    "is_loading": ("post_action_loading", "is_loading", "loading"),
    "ready": ("post_action_ready", "ready"),
    "changed": ("post_action_changed", "changed"),
    "settled": ("post_action_settled", "settled"),
    "observed": ("observed",),
    "document_observation": ("document_observation",),
}
# Which tab acted, not what the document said. These survive the
# authoritative-document narrowing in _extract_page_state.
_PAGE_STATE_IDENTITY_FIELDS = frozenset({"target_id"})
_DUPLICATE_KEYS_BY_PAGE_FIELD = {
    "url": {"url", "current_url", "post_action_url", "opened_url"},
    "title": {"title", "current_title", "post_action_title"},
    "target_id": {"target_id", "current_target_id", "active_target_id", "post_action_target_id"},
    "text_excerpt": {"text_excerpt", "text_sample", "excerpt", "post_action_text_excerpt"},
    "text_length": {"text_length", "post_action_text_length"},
    "is_loading": {"is_loading", "loading", "post_action_loading"},
    "ready": {"ready", "post_action_ready"},
    "changed": {"changed", "post_action_changed"},
    "settled": {"settled", "post_action_settled"},
    "observed": {"observed"},
}
_SNAPSHOT_ANCHOR_BOX_RE = re.compile(
    r"\[anchor=box:\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)\]"
)
_SNAPSHOT_COORD_BOX_RE = re.compile(
    r"\s*\[x\s*=\s*(-?\d+(?:\.\d+)?),\s*y\s*=\s*(-?\d+(?:\.\d+)?),\s*width\s*=\s*(-?\d+(?:\.\d+)?),\s*height\s*=\s*(-?\d+(?:\.\d+)?)\]"
)
_BROWSER_LATEST_EXTRACT_KINDS = {"latest_result", "latest_text_result"}
_BROWSER_STORAGE_BOOLEAN_KEYS = {"set": "set", "delete": "deleted", "clear": "cleared"}
_VISIBLE_MEDIA_SOURCE_KEYS = frozenset({"file_uri", "data_url", "src", "url", "href", "image_url"})
_VISIBLE_MEDIA_SEGMENT_DUPLICATE_KEYS = frozenset({"width", "height", "alt", "title", "mime_type"})
_SCOPE_BOUNDARY_INTERNAL_KEYS = frozenset({"requested", "actual"})



def _summarize_browser_url(value: str, *, max_url_chars: int) -> str:
    if len(value) <= max_url_chars and not value.startswith(_DATA_URL_PREFIX):
        return value
    digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16]
    if value.startswith(_DATA_URL_PREFIX):
        header = value.split(",", 1)[0]
        mime = header[5:].split(";", 1)[0] or "text/plain"
        return f"data:{mime};length={len(value)};sha256={digest}"
    if len(value) <= max_url_chars:
        return value
    suffix = f"…;length={len(value)};sha256={digest}"
    head_chars = max(20, max_url_chars - len(suffix))
    return f"{value[:head_chars]}{suffix}"


def _is_url_field(key: str) -> bool:
    normalized = key.lower()
    # Canonical media artifact handles are preserved under output_segments; nested payload copies may be compacted.
    return normalized == "url" or normalized.endswith("_url") or normalized == "href"


def _compact_browser_urls(value: Any, *, include_full_url: bool, max_url_chars: int, in_media_segment: bool = False) -> Any:
    if include_full_url:
        return value
    if isinstance(value, dict):
        media_segment = in_media_segment or value.get("type") == "image_url"
        compacted: dict[str, Any] = {}
        for key, item in value.items():
            nested_media = media_segment or key == "image_url" or key == "output_segments"
            if isinstance(item, str) and _is_url_field(str(key)) and not nested_media:
                compacted[key] = _summarize_browser_url(item, max_url_chars=max_url_chars)
            else:
                compacted[key] = _compact_browser_urls(
                    item,
                    include_full_url=include_full_url,
                    max_url_chars=max_url_chars,
                    in_media_segment=nested_media,
                )
        return compacted
    if isinstance(value, list):
        return [
            _compact_browser_urls(
                item,
                include_full_url=include_full_url,
                max_url_chars=max_url_chars,
                in_media_segment=in_media_segment,
            )
            for item in value
        ]
    return value


def _is_empty_value(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _snake_case_key(key: str) -> str:
    if key in _CAMEL_TO_SNAKE_OVERRIDES:
        return _CAMEL_TO_SNAKE_OVERRIDES[key]
    normalized = key.replace("-", "_")
    if not any(char.isupper() for char in normalized):
        return normalized
    normalized = _CAMEL_BOUNDARY_1.sub(r"\1_\2", normalized)
    normalized = _CAMEL_BOUNDARY_2.sub(r"\1_\2", normalized)
    return normalized.lower()


def _merge_duplicate_key_values(existing: Any, new: Any, *, prefer_new: bool) -> Any:
    if isinstance(existing, dict) and isinstance(new, dict):
        merged = dict(existing)
        for key, value in new.items():
            if key in merged:
                merged[key] = _merge_duplicate_key_values(merged[key], value, prefer_new=prefer_new)
            else:
                merged[key] = value
        return merged
    if existing == new:
        return existing
    if _is_empty_value(existing):
        return new
    if _is_empty_value(new):
        return existing
    return new if prefer_new else existing


_BROWSER_HEADER_MAP_KEYS = frozenset({"headers", "request_headers", "response_headers"})
_BROWSER_STORAGE_ENVELOPE_KEYS = {"kind", "area", "success", "error", "error_code"}
_BROWSER_STORAGE_VALUE_KEYS = {"result", "value", "cookies", "key", "url"}


def _looks_like_browser_storage_envelope(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    keys = {str(key) for key in value}
    return bool(keys.intersection(_BROWSER_STORAGE_ENVELOPE_KEYS) and keys.intersection(_BROWSER_STORAGE_VALUE_KEYS))


def _is_browser_evaluate_envelope_path(path: tuple[str, ...]) -> bool:
    return path == ("result",)



def _is_browser_evaluate_user_result_path(path: tuple[str, ...]) -> bool:
    return path == _BROWSER_EVALUATE_RESULT_DATA_PATH



def _normalize_browser_response_keys(
    value: Any,
    *,
    storage_context: bool = False,
    preserve_user_keys: bool = False,
    evaluate_context: bool = False,
    path: tuple[str, ...] = (),
) -> Any:
    """Normalize browser-owned output keys to snake_case and collapse alias duplicates."""

    if isinstance(value, dict):
        if preserve_user_keys:
            return {
                str(key): _normalize_browser_response_keys(
                    item,
                    storage_context=storage_context,
                    preserve_user_keys=True,
                    evaluate_context=evaluate_context,
                    path=(*path, str(key)),
                )
                for key, item in value.items()
            }
        current_storage_context = storage_context or _normalize_id(value.get("action")) == "storage"
        current_evaluate_context = evaluate_context or (
            _is_browser_evaluate_envelope_path(path) and _normalize_id(value.get("kind")) == "evaluate"
        )
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            raw_key = str(key)
            normalized_key = _snake_case_key(raw_key)
            child_path = (*path, normalized_key)
            preserve_item_keys = (
                # HTTP header names are data: "User-Agent" must not become "user__agent".
                (normalized_key in _BROWSER_HEADER_MAP_KEYS and isinstance(item, dict))
                or (
                    current_storage_context
                    and isinstance(item, dict)
                    and (
                        normalized_key == "value"
                        or (normalized_key == "result" and not _looks_like_browser_storage_envelope(item))
                    )
                )
                or (
                    current_evaluate_context
                    and _is_browser_evaluate_user_result_path(child_path)
                )
            )
            normalized_item = _normalize_browser_response_keys(
                item,
                storage_context=current_storage_context,
                preserve_user_keys=preserve_item_keys,
                evaluate_context=current_evaluate_context,
                path=child_path,
            )
            if normalized_key in normalized:
                normalized[normalized_key] = _merge_duplicate_key_values(
                    normalized[normalized_key],
                    normalized_item,
                    prefer_new=(raw_key == normalized_key),
                )
            else:
                normalized[normalized_key] = normalized_item
        return normalized
    if isinstance(value, list):
        return [
            _normalize_browser_response_keys(
                item,
                storage_context=storage_context,
                preserve_user_keys=preserve_user_keys,
                evaluate_context=evaluate_context,
                path=(*path, str(index)),
            )
            for index, item in enumerate(value)
        ]
    return value


def _drop_browser_response_tmi(value: Any, *, parent_key: str | None = None) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key in _BROWSER_STATIC_TMI_KEYS:
                continue
            if normalized_key == "method" and parent_key not in _BROWSER_METHOD_KEEP_PARENTS:
                continue
            cleaned[normalized_key] = _drop_browser_response_tmi(item, parent_key=normalized_key)
        return cleaned
    if isinstance(value, list):
        return [_drop_browser_response_tmi(item, parent_key=parent_key) for item in value]
    return value


def _redact_pre_action_verification(
    value: Any,
    *,
    include_pre_action_verification: bool,
    parent_key: str | None = None,
) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if (
                not include_pre_action_verification
                and parent_key == "verification"
                and normalized_key == "before"
            ):
                continue
            redacted[normalized_key] = _redact_pre_action_verification(
                item,
                include_pre_action_verification=include_pre_action_verification,
                parent_key=normalized_key,
            )
        return redacted
    if isinstance(value, list):
        return [
            _redact_pre_action_verification(
                item,
                include_pre_action_verification=include_pre_action_verification,
                parent_key=parent_key,
            )
            for item in value
        ]
    return value


def _candidate_title(value: Any) -> str | None:
    text = _normalize_id(value)
    if text and text != _STALE_EMPTY_TAB_TITLE:
        return text
    return None


def _find_final_browser_title(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ("post_action_title", "current_title", "title"):
            title = _candidate_title(value.get(key))
            if title:
                return title
        for item in value.values():
            title = _find_final_browser_title(item)
            if title:
                return title
    elif isinstance(value, list):
        for item in value:
            title = _find_final_browser_title(item)
            if title:
                return title
    return None


def _replace_stale_browser_titles(value: Any, *, final_title: str | None) -> Any:
    if not final_title:
        return value
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in {"title", "current_title", "post_action_title"} and item == _STALE_EMPTY_TAB_TITLE:
                normalized[key] = final_title
            else:
                normalized[key] = _replace_stale_browser_titles(item, final_title=final_title)
        return normalized
    if isinstance(value, list):
        return [_replace_stale_browser_titles(item, final_title=final_title) for item in value]
    return value



def _is_session_parent_key(parent_key: str | None) -> bool:
    if parent_key is None:
        return False
    normalized = parent_key.lower()
    return normalized == "sessions" or normalized.endswith("_session") or normalized.endswith("_sessions")


def _looks_like_browser_session_payload(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    keys = set(value)
    if keys.intersection({"browser_session_id", "surface_session_id", "session_id"}):
        return True
    return "viewport_id" in keys and bool(keys.intersection({"attachment", "runtime_mode", "status", "is_connected"}))


def _session_key_policy(parent_key: str | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if parent_key == "surface_session":
        return _SURFACE_SESSION_PREFERRED_KEYS, _SURFACE_SESSION_ESSENTIAL_KEYS
    if parent_key == "browser_session":
        return _BROWSER_SESSION_PREFERRED_KEYS, _BROWSER_SESSION_ESSENTIAL_KEYS
    return _GENERIC_SESSION_PREFERRED_KEYS, _GENERIC_SESSION_ESSENTIAL_KEYS


def _compact_occupancy_value(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) <= 160:
        return text
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{text[:80]}…;length={len(text)};sha256={digest}"


def _prune_browser_occupancy_actor(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    actor: dict[str, Any] = {}
    for key in _BROWSER_OCCUPANCY_ACTOR_KEYS:
        compacted = _compact_occupancy_value(value.get(key))
        if compacted is not None:
            actor[key] = compacted
    return actor or None


def _prune_browser_occupancy_payload(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    pruned: dict[str, Any] = {}
    state = _compact_occupancy_value(value.get("state"))
    if state is not None:
        pruned["state"] = state
    lease = value.get("lease")
    if isinstance(lease, dict):
        lease_summary: dict[str, Any] = {}
        for key in _BROWSER_OCCUPANCY_LEASE_SUMMARY_KEYS:
            compacted = _compact_occupancy_value(lease.get(key))
            if compacted is not None:
                lease_summary[key] = compacted
        if lease_summary:
            pruned["lease"] = lease_summary
    last_actor = _prune_browser_occupancy_actor(value.get("last_actor"))
    if last_actor is not None:
        pruned["last_actor"] = last_actor
    active_lease = value.get("active_lease")
    if isinstance(active_lease, dict):
        lease_payload: dict[str, Any] = {}
        for key in _BROWSER_OCCUPANCY_ACTIVE_LEASE_KEYS:
            if key == "holder":
                holder = _prune_browser_occupancy_actor(active_lease.get("holder"))
                if holder is not None:
                    lease_payload["holder"] = holder
                continue
            compacted = _compact_occupancy_value(active_lease.get(key))
            if compacted is not None:
                lease_payload[key] = compacted
        if lease_payload:
            pruned["active_lease"] = lease_payload
    takeover = value.get("takeover")
    if isinstance(takeover, dict):
        takeover_payload: dict[str, Any] = {}
        for key in _BROWSER_OCCUPANCY_TAKEOVER_KEYS:
            compacted = _compact_occupancy_value(takeover.get(key))
            if compacted is not None:
                takeover_payload[key] = compacted
        if takeover_payload:
            pruned["takeover"] = takeover_payload
    recommended_action = _compact_occupancy_value(value.get("recommended_action"))
    if recommended_action is not None:
        pruned["recommended_action"] = recommended_action
    return {key: pruned[key] for key in _BROWSER_OCCUPANCY_PREFERRED_KEYS if key in pruned} or None


def _compact_browser_target_control(value: Any) -> dict[str, Any] | None:
    """Carry known capability facts, not a second unbounded capabilities tree."""
    if not isinstance(value, dict):
        return None
    if type(value.get("contract_version")) is not int or value["contract_version"] != 1:
        return None
    if value.get("model") not in ("multi_target", "single_target"):
        return None
    compacted = {"contract_version": 1, "model": value["model"]}
    for key in ("supports_enumeration", "supports_activation", "supports_create", "supports_close",
                "supports_explicit_target", "supports_background_control"):
        if isinstance(value.get(key), bool):
            compacted[key] = value[key]
    return compacted if json_payload_size_bytes(compacted) <= 250 else None


def _prune_browser_session_payload(payload: dict[str, Any], *, parent_key: str | None = None) -> dict[str, Any]:
    normalized = {
        key: value
        for key, value in dict(payload).items()
        if value is not None and key not in _BROWSER_SESSION_SUMMARY_DROP_KEYS
    }
    if "target_control" in normalized:
        target_control = _compact_browser_target_control(normalized["target_control"])
        if target_control is None:
            normalized.pop("target_control", None)
        else:
            normalized["target_control"] = target_control
    if "occupancy" in normalized:
        occupancy = _prune_browser_occupancy_payload(normalized.get("occupancy"))
        if occupancy is None:
            normalized.pop("occupancy", None)
        else:
            normalized["occupancy"] = occupancy
    if parent_key == "sessions":
        canonical_session_id = (
            normalized.get("browser_session_id")
            or normalized.get("session_id")
            or normalized.get("surface_session_id")
            or normalized.get("viewport_id")
        )
        if canonical_session_id is not None:
            normalized["session_id"] = canonical_session_id
        for noisy_key in (
            "browser_session_id",
            "surface_session_id",
            "user_id",
            "current_url",
            "current_title",
            "current_target_id",
            "runtime_capability_hint",
        ):
            normalized.pop(noisy_key, None)
    preferred_keys, essential_keys = _session_key_policy(parent_key)
    ordered: dict[str, Any] = {}
    for key in preferred_keys:
        if key in normalized:
            ordered[key] = normalized[key]
    for key, value in normalized.items():
        if key not in ordered:
            ordered[key] = value
    if json_payload_size_bytes(ordered) <= _DEFAULT_SESSION_SUMMARY_BYTE_LIMIT:
        return ordered
    for key in _BROWSER_SESSION_SUMMARY_DROP_PRIORITY:
        if key in ordered:
            ordered.pop(key, None)
            if json_payload_size_bytes(ordered) <= _DEFAULT_SESSION_SUMMARY_BYTE_LIMIT:
                return ordered
    essential_key_set = set(essential_keys)
    for key in tuple(ordered):
        if key in essential_key_set:
            continue
        ordered.pop(key, None)
        if json_payload_size_bytes(ordered) <= _DEFAULT_SESSION_SUMMARY_BYTE_LIMIT:
            return ordered
    return ordered


def _prune_browser_response_sessions(value: Any, *, parent_key: str | None = None) -> Any:
    if isinstance(value, dict):
        if _is_session_parent_key(parent_key) and _looks_like_browser_session_payload(value):
            return _prune_browser_session_payload(value, parent_key=parent_key)
        return {key: _prune_browser_response_sessions(item, parent_key=str(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [_prune_browser_response_sessions(item, parent_key=parent_key) for item in value]
    return value


def _get_path(payload: dict[str, Any], path: tuple[str, ...]) -> Any:
    current: Any = payload
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _active_page_state_source_for_inactive_target(source: dict[str, Any]) -> dict[str, Any] | None:
    """Return the active/current page-state projection for inactive tab targets.

    Some action payloads intentionally carry two entities: the acted-on target
    (for example the newly created tab) and the still-active/current tab. Compact
    page_state is the canonical post-action page projection, so it must not mix
    current_url/current_title from the active tab with target_id/url from the
    inactive target.
    """

    if source.get("target_is_active") is not False:
        return None
    active_tab = source.get("active_tab")
    active_tab_payload = active_tab if isinstance(active_tab, dict) else {}
    active_source: dict[str, Any] = {}
    field_candidates = {
        "url": (source.get("current_url"), active_tab_payload.get("url")),
        "title": (source.get("current_title"), active_tab_payload.get("title")),
        "target_id": (
            source.get("active_target_id"),
            source.get("current_target_id"),
            active_tab_payload.get("target_id"),
        ),
    }
    for field, values in field_candidates.items():
        for value in values:
            if not _is_empty_value(value):
                active_source[field] = value
                break
    return active_source


def _page_state_sources(response: dict[str, Any]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    paths = _PAGE_STATE_SOURCE_PATHS
    live_state = response.get("live_state")
    if (response.get("action") in {"open", "start"}
            and isinstance(live_state, dict) and live_state.get("success") is True
            and isinstance(live_state.get("payload"), dict)):
        # open/start observe after navigation; that later document owns all fields.
        paths = (("live_state", "payload"),) + tuple(
            path for path in paths if path != ("live_state", "payload"))
    for path in paths:
        candidate = _get_path(response, path)
        if path == ("live_state", "payload") and isinstance(live_state, dict) and live_state.get("success") is False:
            continue
        if isinstance(candidate, dict):
            active_page_state_source = _active_page_state_source_for_inactive_target(candidate)
            if active_page_state_source is not None:
                if active_page_state_source:
                    sources.append(active_page_state_source)
                continue
            verification = candidate.get("verification")
            if isinstance(verification, dict):
                after = verification.get("after")
                if isinstance(after, dict):
                    sources.insert(0, after)
            sources.append(candidate)
    return sources


def _extract_first_non_empty(sources: list[dict[str, Any]], aliases: tuple[str, ...]) -> Any:
    for source in sources:
        for key in aliases:
            value = source.get(key)
            if not _is_empty_value(value):
                return value
    return None


def _extract_page_state(response: dict[str, Any]) -> dict[str, Any] | None:
    all_sources = _page_state_sources(response)
    if not all_sources:
        return None
    # The first document observation owns the whole page projection. Missing
    # body/readiness is unknown, not permission to borrow a previous page's body.
    authoritative = next((source for source in all_sources if
        isinstance(source.get("document_observation"), dict)
        or any(key in source for key in ("post_action_url", "url", "current_url"))), None)
    sources = [authoritative] if authoritative is not None else all_sources
    page_state: dict[str, Any] = {}
    for field, aliases in _PAGE_STATE_FIELD_ALIASES.items():
        # Tab identity is not a document field. The authoritative narrowing above
        # exists so a previous page's body cannot leak in; it must not also drop
        # target_id, which lives beside the action payload rather than inside the
        # document observation. Losing it here left target_id duplicated in the
        # payload instead of promoted into page_state.
        pool = all_sources if field in _PAGE_STATE_IDENTITY_FIELDS else sources
        value = _extract_first_non_empty(pool, aliases)
        if not _is_empty_value(value):
            page_state[field] = value
    return page_state or None


def _value_matches_page_state(value: Any, expected: Any) -> bool:
    if value == expected:
        return True
    if isinstance(value, str) and isinstance(expected, str):
        return value.strip() == expected.strip()
    return False


def _duplicate_page_state_field_for_key(key: str) -> str | None:
    for field, keys in _DUPLICATE_KEYS_BY_PAGE_FIELD.items():
        if key in keys:
            return field
    return None


def _remove_page_state_duplicates(
    value: Any,
    *,
    page_state: dict[str, Any] | None,
    parent_key: str | None = None,
) -> Any:
    if not page_state:
        return value
    if parent_key in _BROWSER_DUPLICATE_SKIP_PARENTS:
        return value
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key == "page_state":
                cleaned[normalized_key] = item
                continue
            field = _duplicate_page_state_field_for_key(normalized_key)
            if field is not None and field in page_state and _value_matches_page_state(item, page_state[field]):
                continue
            cleaned[normalized_key] = _remove_page_state_duplicates(
                item,
                page_state=page_state,
                parent_key=normalized_key,
            )
        return cleaned
    if isinstance(value, list):
        return [
            _remove_page_state_duplicates(item, page_state=page_state, parent_key=parent_key)
            for item in value
        ]
    return value


def _extract_screenshot_image_summary(response: dict[str, Any]) -> dict[str, Any] | None:
    result = response.get("result")
    payload = result.get("payload") if isinstance(result, dict) else None
    if not isinstance(payload, dict):
        return None
    file_uri = _normalize_id(payload.get("file_uri"))
    if file_uri is None:
        return None
    image = {
        "file_uri": file_uri,
        "mime_type": payload.get("mime_type") or payload.get("media_type") or "image/png",
        "size_bytes": payload.get("size_bytes") or payload.get("size"),
    }
    for key in ("width", "height", "coordinate_space", "original_width", "original_height", "resized_to_coordinate_space"):
        value = payload.get(key)
        if value not in (None, ""):
            image[key] = value
    return image


def _normalize_response_mode(response_mode: str | None) -> str:
    normalized = str(response_mode or "compact").strip().lower()
    return normalized if normalized in {"compact", "full"} else "compact"


def _finalize_browser_tool_response_base(
    response: dict[str, Any],
    *,
    include_full_url: bool,
    max_url_chars: int | None,
    include_pre_action_verification: bool,
    compact_payload: bool = False,
) -> dict[str, Any]:
    limit = max(80, int(max_url_chars or _DEFAULT_MAX_URL_CHARS))
    normalized = _normalize_browser_response_keys(response)
    final_title = _find_final_browser_title(normalized)
    normalized = _replace_stale_browser_titles(normalized, final_title=final_title)
    _promote_visible_media_output_segments(normalized)
    normalized = _compact_browser_urls(normalized, include_full_url=include_full_url, max_url_chars=limit)
    normalized = _redact_pre_action_verification(
        normalized,
        include_pre_action_verification=include_pre_action_verification,
    )
    if compact_payload:
        normalized = _prune_browser_response_sessions(normalized)
        normalized = _drop_browser_response_tmi(normalized)
        extracted_page_state = _extract_page_state(normalized)
        explicit_page_state = normalized.get("page_state") if isinstance(normalized.get("page_state"), dict) else None
        page_state = dict(extracted_page_state or {})
        if explicit_page_state:
            # Explicit page_state is already the canonical compact owner; use extracted state only to fill gaps.
            page_state.update(explicit_page_state)
        if page_state:
            normalized["page_state"] = page_state
            normalized = _remove_page_state_duplicates(normalized, page_state=page_state)
            normalized["page_state"] = page_state
    if normalized.get("action") == "screenshot" and isinstance(normalized, dict):
        image = _extract_screenshot_image_summary(normalized)
        if image is not None:
            normalized.setdefault("image", image)
    return normalized


def _sessions_are_duplicate(browser_session: Any, surface_session: Any) -> bool:
    if not isinstance(browser_session, dict) or not isinstance(surface_session, dict):
        return False
    core_keys = (
        "browser_session_id",
        "surface_session_id",
        "viewport_id",
        "attachment",
        "runtime_mode",
        "status",
        "is_connected",
    )
    comparable = 0
    for key in core_keys:
        left = browser_session.get(key)
        right = surface_session.get(key)
        if _is_empty_value(left) or _is_empty_value(right):
            continue
        comparable += 1
        if left != right:
            return False
    return comparable >= 3


def _coord_token(value: str) -> str:
    text = value.strip()
    try:
        number = float(text)
    except ValueError:
        return text
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _compact_snapshot_text_coordinate_duplicates(snapshot_text: str) -> str:
    """Drop duplicate coordinate brackets when semantic anchor already carries the same box."""

    def _compact_line(line: str) -> str:
        anchors = {
            tuple(_coord_token(part) for part in match.groups())
            for match in _SNAPSHOT_ANCHOR_BOX_RE.finditer(line)
        }
        if not anchors:
            return line

        def _replace_coord(match: re.Match[str]) -> str:
            coords = tuple(_coord_token(part) for part in match.groups())
            return "" if coords in anchors else match.group(0)

        return _SNAPSHOT_COORD_BOX_RE.sub(_replace_coord, line)

    return "".join(_compact_line(line) for line in snapshot_text.splitlines(keepends=True))


def _compact_snapshot_payload(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    compacted = dict(payload)
    compacted.pop("browser_session_id", None)
    compacted.pop("current_url", None)
    compacted.pop("current_title", None)
    snapshot_text = _normalize_id(compacted.get("snapshot"))
    if snapshot_text:
        snapshot_text = _compact_snapshot_text_coordinate_duplicates(snapshot_text)
        compacted["snapshot"] = snapshot_text
    refs = compacted.get("refs")
    if snapshot_text and isinstance(refs, dict):
        refs_are_inline = all(f"ref={ref_id}" in snapshot_text or str(ref_id) in snapshot_text for ref_id in refs)
        if refs_are_inline:
            compacted.pop("refs", None)
        else:
            compacted["refs"] = _compact_snapshot_refs(refs)
    return compacted


def _compact_snapshot_refs(refs: dict[str, Any]) -> dict[str, Any]:
    compacted: dict[str, Any] = {}
    for ref_id, ref_payload in refs.items():
        if not isinstance(ref_payload, dict):
            compacted[ref_id] = ref_payload
            continue
        keep = {
            key: value
            for key, value in ref_payload.items()
            if key in {"role", "name", "text", "selector", "href", "value"} and not _is_empty_value(value)
        }
        compacted[ref_id] = keep or {"ref": ref_id}
    return compacted


def _text_contains_item_lines(text: str, items: list[Any]) -> bool:
    comparable = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        line = _normalize_id(item.get("text") or item.get("content") or item.get("title") or item.get("url"))
        if line is None:
            continue
        comparable += 1
        if line not in text:
            return False
    return comparable > 0


def _compact_extract_result(
    result: Any,
    *,
    action: str | None,
    kind: str | None,
    page_state: dict[str, Any] | None,
    outer_ok: Any = None,
) -> Any:
    if not isinstance(result, dict):
        return result
    compacted = dict(result)
    compacted.pop("external_content", None)

    if compacted.get("success") == outer_ok:
        compacted.pop("success", None)
    if compacted.get("ok") == outer_ok:
        compacted.pop("ok", None)
    inner_kind = _normalize_id(compacted.get("kind"))
    duplicate_kinds = {candidate for candidate in (action, kind) if candidate}
    if inner_kind in duplicate_kinds:
        compacted.pop("kind", None)

    content = _normalize_id(compacted.get("content"))
    text = _normalize_id(compacted.get("text"))
    markdown = _normalize_id(compacted.get("markdown"))
    canonical_text = content or text or markdown
    if content is not None and text is not None and content == text:
        compacted.pop("text", None)
    if content is not None and markdown is not None and content == markdown:
        compacted.pop("markdown", None)

    item = compacted.get("item")
    items = compacted.get("items")
    if kind in _BROWSER_LATEST_EXTRACT_KINDS:
        if isinstance(items, list):
            if item is not None and len(items) == 1 and items[0] == item:
                compacted.pop("items", None)
                compacted["count"] = 1
            elif compacted.get("count") != len(items):
                compacted["count"] = len(items)
        elif item is not None and compacted.get("count") not in (None, 1):
            compacted["count"] = 1
        if compacted.get("items_count") is not None and compacted.get("count") is not None:
            compacted.pop("items_count", None)

    items = compacted.get("items")
    if canonical_text and isinstance(items, list) and _text_contains_item_lines(canonical_text, items):
        compacted.pop("items", None)
    if compacted.get("items_count") == compacted.get("count"):
        compacted.pop("items_count", None)
    elif compacted.get("count") is None and compacted.get("items_count") is not None:
        compacted["count"] = compacted.pop("items_count")

    if kind == "visible_text":
        # count is rendered body-text lines, not the bounded structured preview.
        if compacted.get("count") is not None:
            compacted["count_unit"] = "lines"
        returned_count = compacted.get("returned_count")
        if returned_count is not None and returned_count == compacted.get("count"):
            compacted.pop("returned_count", None)

        returned_item_count = compacted.get("returned_item_count")
        items_returned_count = compacted.get("items_returned_count")
        if returned_item_count is None and items_returned_count is not None:
            compacted["returned_item_count"] = items_returned_count
            returned_item_count = items_returned_count
        if returned_item_count is not None and items_returned_count == returned_item_count:
            compacted.pop("items_returned_count", None)
    stats = compacted.get("stats")
    if isinstance(stats, dict):
        compact_stats = dict(stats)
        if page_state and _value_matches_page_state(compact_stats.get("url"), page_state.get("url")):
            compact_stats.pop("url", None)
        if kind in {"markdown", "content"}:
            chars = (
                compact_stats.get("final_filtered_chars")
                or compact_stats.get("final_chars")
                or compact_stats.get("chars")
                or (len(canonical_text) if canonical_text is not None else None)
            )
            compact_stats = {"chars": chars} if chars is not None else {}
        elif kind == "visible_text":
            total_lines = compact_stats.get("total_lines")
            returned_lines = compact_stats.get("returned_lines")
            count = compacted.get("count")
            if total_lines is not None and total_lines == returned_lines == count:
                compact_stats.pop("total_lines", None)
                compact_stats.pop("returned_lines", None)
            if compact_stats.get("returned_item_lines") == compacted.get("returned_item_count"):
                compact_stats.pop("returned_item_lines", None)
        compacted["stats"] = compact_stats
    if kind in {"visible_text", "text", "markdown", "content"} and page_state and canonical_text:
        excerpt = _normalize_id(page_state.get("text_excerpt"))
        if excerpt and (excerpt == canonical_text or excerpt in canonical_text or canonical_text.startswith(excerpt)):
            page_state.pop("text_excerpt", None)
    if kind == "visible_media":
        for collection_key in ("items", "media", "images", "content"):
            collection = compacted.get(collection_key)
            if not isinstance(collection, list):
                continue
            compacted_items: list[Any] = []
            for item in collection:
                if not isinstance(item, dict):
                    if not _is_empty_value(item):
                        compacted_items.append(item)
                    continue
                has_media_url = _image_segment_url_from_item(item) is not None
                if not has_media_url:
                    compacted_items.append(item)
                    continue
                compact_item = {
                    key: value
                    for key, value in item.items()
                    if key not in _VISIBLE_MEDIA_SOURCE_KEYS
                    and key not in _VISIBLE_MEDIA_SEGMENT_DUPLICATE_KEYS
                    and not _is_empty_value(value)
                }
                if compact_item:
                    compacted_items.append(compact_item)
            if compacted_items:
                compacted[collection_key] = compacted_items
            else:
                compacted.pop(collection_key, None)
    return compacted

def _image_segment_url_from_item(item: dict[str, Any]) -> str | None:
    image_url = item.get("image_url")
    if isinstance(image_url, dict):
        url = _normalize_id(image_url.get("url"))
        if url:
            return url
    if isinstance(image_url, str):
        return _normalize_id(image_url)
    for key in ("file_uri", "data_url", "src", "url", "href"):
        url = _normalize_id(item.get(key))
        if url:
            return url
    return None


def _promote_visible_media_output_segments(response: dict[str, Any]) -> None:
    if response.get("action") != "extract" or response.get("kind") != "visible_media":
        return
    result = response.get("result")
    if not isinstance(result, dict):
        return
    candidates: list[Any] = []
    for key in ("items", "media", "images", "content"):
        value = result.get(key)
        if isinstance(value, list):
            candidates.extend(value)
    existing = response.get("output_segments")
    segments: list[dict[str, Any]] = [dict(segment) for segment in existing if isinstance(segment, dict)] if isinstance(existing, list) else []
    seen_urls = {
        _normalize_id(segment.get("image_url", {}).get("url"))
        for segment in segments
        if isinstance(segment.get("image_url"), dict)
    }
    for item in candidates:
        if not isinstance(item, dict):
            continue
        url = _image_segment_url_from_item(item)
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        segment: dict[str, Any] = {"type": "image_url", "image_url": {"url": url}}
        for key in ("width", "height", "alt", "title", "mime_type"):
            if not _is_empty_value(item.get(key)):
                segment[key] = item[key]
        segments.append(segment)
    if segments:
        response["output_segments"] = segments


_BROWSER_ACTION_PAYLOAD_DROP_KEYS = {
    "events",
    "fallback_events",
    "event_count",
    "fallback_event_count",
    "counts",
    "target_matched",
    "target_matched_flags",
    "target_matched_active_element",
    "target_matched_selector",
    "target_matched_text",
}
_BROWSER_ACTION_DIAGNOSTIC_KEYS = {
    "dispatch_verification",
    "events",
    "fallback_events",
    "event_count",
    "fallback_event_count",
    "expected_target",
    "initial_target",
}
_SCREENSHOT_DUPLICATE_KEYS = {
    "screenshot",
    "path",
    "file_uri",
    "url",
    "saved",
    "coordinate_space",
    "resized_to_coordinate_space",
    "original_width",
    "original_height",
}


def _compact_dispatch_verification(verification: Any) -> dict[str, Any] | None:
    if not isinstance(verification, dict):
        return None
    fallback_applied = verification.get("fallback_applied")
    if fallback_applied is None:
        fallback_events = verification.get("fallback_events")
        fallback_applied = bool(fallback_events) if isinstance(fallback_events, list) else None
    if fallback_applied:
        return {"fallback_applied": True}
    return None


def _compact_dom_dispatch(dispatch: Any) -> dict[str, Any] | None:
    if not isinstance(dispatch, dict):
        return None
    keep_keys = (
        "action",
        "target_matched",
        "observed_event_types",
        "match_count",
        "active_before",
        "active_after",
    )
    compacted = {key: dispatch[key] for key in keep_keys if not _is_empty_value(dispatch.get(key))}
    return compacted or None


def _compact_resolved_target(target: Any) -> Any:
    if not isinstance(target, dict):
        return target
    # Geometry is compact scalar evidence, not debug noise. Targeted browser
    # actions use these coordinates for dispatch; dropping them makes coordinate
    # regressions indistinguishable from result-rendering loss in live payloads.
    keep_keys = (
        "ref",
        "role",
        "name",
        "text",
        "target_id",
        "x",
        "y",
        "left",
        "top",
        "right",
        "bottom",
        "width",
        "height",
        "href",
        "value",
        "interception",
        "recovery",
        "reason",
        "input_dispatched",
        "side_effect_started",
    )
    compacted = {key: target[key] for key in keep_keys if not _is_empty_value(target.get(key))}
    return compacted or None


def _compact_verification_payload(
    verification: Any,
    *,
    include_pre_action_verification: bool = False,
) -> Any:
    if not isinstance(verification, dict):
        return verification
    # In compact mode page_state is the canonical post-action state owner.
    # Previous-page evidence is preserved only when the caller explicitly opts in.
    compacted = dict(verification)
    if not include_pre_action_verification:
        compacted.pop("before", None)
    compacted.pop("after", None)
    return {key: value for key, value in compacted.items() if not _is_empty_value(value)}


def _compact_action_payload_value(
    value: Any,
    *,
    include_pre_action_verification: bool = False,
    action_success: bool | None = None,
) -> Any:
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key in {"display_snapshot", "coordinate_transform"}:
                continue
            if normalized_key in _BROWSER_ACTION_PAYLOAD_DROP_KEYS:
                continue
            if normalized_key == "dispatch_verification":
                dispatch_summary = _compact_dispatch_verification(item)
                if dispatch_summary and dispatch_summary.get("fallback_applied"):
                    compacted["fallback_applied"] = True
                continue
            if normalized_key == "dom_dispatch":
                dom_dispatch = _compact_dom_dispatch(item)
                if dom_dispatch is not None:
                    compacted[normalized_key] = dom_dispatch
                continue
            if normalized_key == "resolved_target":
                resolved_target = _compact_resolved_target(item)
                if resolved_target is not None:
                    compacted[normalized_key] = resolved_target
                continue
            if normalized_key in {"expected_target", "initial_target"}:
                if action_success is False:
                    target = _compact_resolved_target(item)
                    if target is not None:
                        compacted[normalized_key] = target
                continue
            if normalized_key == "verification":
                verification = _compact_verification_payload(
                    item,
                    include_pre_action_verification=include_pre_action_verification,
                )
                if verification:
                    compacted[normalized_key] = verification
                continue
            compacted[normalized_key] = _compact_action_payload_value(
                item,
                include_pre_action_verification=include_pre_action_verification,
                action_success=action_success,
            )
        if compacted.get("requested_key") == compacted.get("key"):
            compacted.pop("requested_key", None)
        return compacted
    if isinstance(value, list):
        return [
            _compact_action_payload_value(
                item,
                include_pre_action_verification=include_pre_action_verification,
                action_success=action_success,
            )
            for item in value
        ]
    return value



def _strip_action_diagnostics_for_full(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_action_diagnostics_for_full(item)
            for key, item in value.items()
            if str(key) not in _BROWSER_ACTION_DIAGNOSTIC_KEYS
        }
    if isinstance(value, list):
        return [_strip_action_diagnostics_for_full(item) for item in value]
    return value


def _strip_screenshot_media_duplicates(value: Any, *, parent_key: str | None = None) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key in _SCREENSHOT_DUPLICATE_KEYS:
                continue
            cleaned[normalized_key] = _strip_screenshot_media_duplicates(item, parent_key=normalized_key)
        return cleaned
    if isinstance(value, list):
        return [_strip_screenshot_media_duplicates(item, parent_key=parent_key) for item in value]
    return value


def _summarize_failed_inline_screenshot(screenshot: dict[str, Any]) -> dict[str, Any] | None:
    success = screenshot.get("success")
    payload = screenshot.get("payload") if isinstance(screenshot.get("payload"), dict) else {}
    error = _normalize_id(screenshot.get("error") or payload.get("error"))
    error_code = _normalize_id(screenshot.get("error_code") or payload.get("error_code"))
    if success is not False and error is None and error_code is None:
        return None
    summary: dict[str, Any] = {"success": False}
    if error_code is not None:
        summary["error_code"] = error_code
    if error is not None:
        summary["error"] = error
    return summary


def _summarize_inline_screenshot_failures(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key == "screenshot" and isinstance(item, dict):
                summary = _summarize_failed_inline_screenshot(item)
                if summary is not None:
                    cleaned["screenshot_error"] = summary
                continue
            cleaned[normalized_key] = _summarize_inline_screenshot_failures(item)
        return cleaned
    if isinstance(value, list):
        return [_summarize_inline_screenshot_failures(item) for item in value]
    return value


def _enforce_browser_media_owner(response: dict[str, Any], *, compact_media: bool = True) -> None:
    if response.get("action") not in {"act", "screenshot"}:
        return
    has_media_segments = isinstance(response.get("output_segments"), list)
    if compact_media and has_media_segments:
        _compact_output_segments_for_default(response)
    result = response.get("result")
    if isinstance(result, dict):
        result = _summarize_inline_screenshot_failures(result)
        if compact_media and has_media_segments:
            result = _strip_screenshot_media_duplicates(result)
        response["result"] = result
    image = response.get("image")
    if compact_media and has_media_segments and isinstance(image, dict):
        response.pop("image", None)

def _value_has_wait_timeout_signal(value: Any) -> bool:
    if isinstance(value, str):
        lowered = value.lower()
        return "timeout" in lowered or "timed out" in lowered or "wait" in lowered
    if isinstance(value, dict):
        return any(_value_has_wait_timeout_signal(item) for item in value.values())
    if isinstance(value, list):
        return any(_value_has_wait_timeout_signal(item) for item in value)
    return False


def _detect_wait_timeout(response: dict[str, Any]) -> bool:
    if response.get("action") != "act":
        return False
    result = response.get("result")
    request = response.get("request")
    kind = None
    if isinstance(result, dict):
        kind = _normalize_id(result.get("kind"))
    if kind is None and isinstance(request, dict):
        kind = _normalize_id(request.get("kind"))
    if kind != "wait":
        return False
    if response.get("ok") is not False and not (isinstance(result, dict) and result.get("success") is False):
        return False
    return _value_has_wait_timeout_signal(response)


def _wait_timeout_recovery(response: dict[str, Any]) -> dict[str, Any]:
    timeout_ms = None
    request = response.get("request")
    if isinstance(request, dict):
        timeout_ms = request.get("timeout_ms") or request.get("time_ms")
    return {
        "safe_retry": True,
        "reason": "wait_timeout",
        "next_actions": [
            {"action": "snapshot", "hint": "Refresh refs and inspect current DOM/page state."},
            {"action": "get_state", "hint": "Check whether navigation/loading already settled."},
            {"action": "act", "kind": "wait", "hint": "Retry with a more specific selector/text or a longer timeout."},
        ],
        "hint": "The wait condition did not become true before timeout. Refresh browser state, verify the selector/text, then retry if the page is still expected to change.",
        **({"timeout_ms": timeout_ms} if timeout_ms is not None else {}),
    }


def _compact_action_failure_error(response: dict[str, Any]) -> None:
    if response.get("ok") is not False:
        return
    root_error = response.get("error")
    normalized_error = _normalize_id(root_error) if isinstance(root_error, str) else None
    if not normalized_error or normalized_error.lower() in {"true", "false"}:
        nested_error = _first_nested_text(response, ("error", "error_message", "message"))
        response["error"] = nested_error or "Browser action failed."
    if not _normalize_id(response.get("error_code")):
        nested_code = _first_nested_text(response, ("error_code", "code"))
        response["error_code"] = nested_code or "browser_action_failed"


def _compact_action_response(response: dict[str, Any], *, include_pre_action_verification: bool = False) -> None:
    if response.get("action") != "act":
        return
    is_wait_timeout = _detect_wait_timeout(response)
    result = response.get("result")
    if isinstance(result, dict):
        compact_result = dict(result)
        if compact_result.get("success") == response.get("ok"):
            compact_result.pop("success", None)
        result_error = compact_result.get("error")
        if result_error and not response.get("error"):
            response["error"] = result_error
        if result_error == response.get("error"):
            compact_result.pop("error", None)
        payload = compact_result.get("payload")
        if isinstance(payload, dict):
            compact_result["payload"] = _compact_action_payload_value(
                payload,
                include_pre_action_verification=include_pre_action_verification,
                action_success=response.get("ok") if isinstance(response.get("ok"), bool) else None,
            )
        response["result"] = compact_result
    if response.get("ok") is True:
        response["result"] = _compact_success_action_payload_noise(response.get("result"))
    if isinstance(response.get("output_segments"), list):
        _compact_output_segments_for_default(response)
        _enforce_browser_media_owner(response)
    response.pop("request", None)
    response.pop("display_snapshot", None)
    _compact_focus_mismatch_failure(response)
    if is_wait_timeout:
        response.setdefault("error_code", "browser_wait_timeout")
        response.setdefault("error", "Browser wait timed out before the requested condition was met.")
        response["recovery"] = _wait_timeout_recovery(response)
    _compact_action_failure_error(response)


def _compact_output_segments_for_default(response: dict[str, Any]) -> None:
    segments = response.get("output_segments")
    if not isinstance(segments, list):
        return
    compacted_segments: list[Any] = []
    for segment in segments:
        if not isinstance(segment, dict):
            compacted_segments.append(segment)
            continue
        compact_segment = dict(segment)
        # Coordinate metadata is actionable only when it is bound to a captured
        # frame.  Preserve a compact basis for canonical screenshot segments,
        # but drop orphan dimensions that could be mistaken for a reusable input
        # coordinate space after resize/navigation.
        has_coordinate_basis = bool(_normalize_id(compact_segment.get("basis_frame_id")))
        coordinate_space = (
            _compact_media_coordinate_space(compact_segment.get("coordinate_space"))
            if has_coordinate_basis
            else None
        )
        if coordinate_space:
            compact_segment["coordinate_space"] = coordinate_space
        else:
            compact_segment.pop("coordinate_space", None)
        compact_segment.pop("resized_to_coordinate_space", None)
        compact_segment.pop("viewport_frame", None)
        compacted_segments.append(compact_segment)
    response["output_segments"] = compacted_segments


def _compact_media_coordinate_space(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    keys = (
        "coordinate_system",
        "coordinate_space",
        "type",
        "unit",
        "origin",
        "viewport_width",
        "viewport_height",
        "width",
        "height",
        "image_is_1_to_1_with_ai_viewport",
        "is_1_to_1",
        "input_matches_ai_viewport",
        "image_to_input_scale_x",
        "image_to_input_scale_y",
        "viewport_profile_mode",
        "viewport_profile_preset",
        # A region image has local pixels, not the parent's full-viewport origin.
        # These measured mappings are action-critical, not optional diagnostics.
        "basis_frame_id",
        "region",
        "image_to_dom",
        "image_width",
        "image_height",
        "screenshot_width",
        "screenshot_height",
        "pixel_to_action_scale_x",
        "pixel_to_action_scale_y",
        "pixel_to_action_offset_x",
        "pixel_to_action_offset_y",
        "action_to_pixel_scale_x",
        "action_to_pixel_scale_y",
        "action_to_pixel_offset_x",
        "action_to_pixel_offset_y",
    )
    compacted = {key: value[key] for key in keys if not _is_empty_value(value.get(key))}
    return compacted or None


# UI App capture reads width/height/files_url; nothing model-facing needs more.
_SCREENSHOT_PAYLOAD_MODEL_KEYS = ("width", "height", "files_url", "mime_type")


def _compact_screenshot_response(response: dict[str, Any]) -> None:
    if response.get("action") != "screenshot":
        return
    if response.get("ok") is False:
        root_error = response.get("error")
        error = (_normalize_id(root_error) if isinstance(root_error, str) else None) or _first_nested_text(
            response,
            ("error", "screenshot_error", "error_message", "message"),
        )
        summary = _normalize_id(response.get("summary"))
        if not error and summary and "failed" in summary.lower():
            error = summary
        response["error"] = error or "Browser screenshot capture failed."
        response["error_code"] = (
            _normalize_id(response.get("error_code"))
            or _first_nested_text(response, ("error_code",))
            or "browser_screenshot_failed"
        )
        response.pop("summary", None)
    elif isinstance(response.get("output_segments"), list):
        response.pop("summary", None)
    _compact_output_segments_for_default(response)
    image = response.get("image")
    if isinstance(image, dict):
        compact_image = dict(image)
        compact_image.pop("coordinate_space", None)
        compact_image.pop("resized_to_coordinate_space", None)
        compact_image.pop("viewport_frame", None)
        compact_image.pop("original_width", None)
        compact_image.pop("original_height", None)
        response["image"] = compact_image
    result = response.get("result")
    payload = result.get("payload") if isinstance(result, dict) else None
    if isinstance(payload, dict):
        if response.get("ok") is False:
            compact_payload = dict(payload)
            compact_payload.pop("coordinate_space", None)
            compact_payload.pop("resized_to_coordinate_space", None)
            compact_payload.pop("viewport_frame", None)
            compact_payload.pop("original_width", None)
            compact_payload.pop("original_height", None)
        else:
            # A successful capture's payload is a file handle, not a second copy
            # of the coordinate facts: ``coordinate_frame`` owns those, and the
            # local path/frame provenance belongs to storage.
            compact_payload = {
                key: payload[key]
                for key in _SCREENSHOT_PAYLOAD_MODEL_KEYS
                if payload.get(key) is not None
            }
        result["payload"] = compact_payload


def _compact_overview_artifact_reference(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    keys = (
        "files_url",
        "mime_type",
        "media_type",
        "size",
        "size_bytes",
        "source",
        "width",
        "height",
        "frame_id",
        "basis_frame_id",
        "url",
        "title",
    )
    compacted = {key: value[key] for key in keys if not _is_empty_value(value.get(key))}
    for canonical, alias in (("mime_type", "media_type"), ("size_bytes", "size"), ("frame_id", "basis_frame_id")):
        if canonical in compacted and compacted.get(alias) == compacted[canonical]:
            compacted.pop(alias, None)
    return compacted or None


def _compact_overview_tile(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    compacted = {
        key: value[key]
        for key in ("index", "row", "column", "document_rect", "image_rect")
        if not _is_empty_value(value.get(key))
    }
    artifact = _compact_overview_artifact_reference(value.get("artifact"))
    if artifact is not None:
        compacted["artifact"] = artifact
    return compacted or None


def _compact_overview_response(response: dict[str, Any]) -> None:
    if response.get("action") != "overview":
        return
    result = response.get("result")
    payload = result.get("payload") if isinstance(result, dict) else None
    if response.get("ok") is False:
        error = (
            (_normalize_id(response.get("error")) if isinstance(response.get("error"), str) else None)
            or _first_nested_text(response, ("error", "error_message", "message"))
            or "Browser page overview capture failed."
        )
        response["error"] = error
        response["error_code"] = (
            _normalize_id(response.get("error_code"))
            or _first_nested_text(response, ("error_code",))
            or "browser_overview_failed"
        )
        response.pop("summary", None)
        return
    response.pop("summary", None)
    if not isinstance(payload, dict):
        return
    compact_payload: dict[str, Any] = {}
    for key in (
        "schema_version",
        "view",
        "source",
        "overview_only",
        "mutation_coordinates_supported",
        "interaction_guidance",
        "document",
        "source_image",
        "layout",
        "limits",
        "coverage",
        "geometry_coverage",
        "render_quality",
        "partial",
        "warnings",
    ):
        value = payload.get(key)
        if not _is_empty_value(value) or key == "warnings":
            compact_payload[key] = value
    for key in ("contact_sheet", "full_page"):
        reference = _compact_overview_artifact_reference(payload.get(key))
        if reference is not None:
            compact_payload[key] = reference
    tiles = payload.get("tiles")
    if isinstance(tiles, list):
        compact_tiles = [tile for tile in (_compact_overview_tile(item) for item in tiles) if tile is not None]
        compact_payload["tiles"] = compact_tiles
    result["payload"] = compact_payload
    for key in compact_payload:
        result.pop(key, None)
    _compact_output_segments_for_default(response)


def _strip_overview_nested_media(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _strip_overview_nested_media(item)
            for key, item in value.items()
            if str(key) not in {"content", "output_segments", "path", "saved", "file_uri"}
        }
    if isinstance(value, list):
        return [_strip_overview_nested_media(item) for item in value]
    return value


def _enforce_browser_overview_media_owner(response: dict[str, Any], *, compact_media: bool = True) -> None:
    if response.get("action") != "overview":
        return
    if compact_media and isinstance(response.get("output_segments"), list):
        _compact_output_segments_for_default(response)
    result = response.get("result")
    if isinstance(result, dict):
        response["result"] = _strip_overview_nested_media(result)


def _prune_empty_browser_containers(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            pruned = _prune_empty_browser_containers(item)
            if pruned == {} and key in {
                "payload",
                "verification",
                "stats",
                "resolved_target",
                "browser_session",
                "surface_session",
                "live_state",
                "navigation_result",
            }:
                continue
            cleaned[key] = pruned
        return cleaned
    if isinstance(value, list):
        return [_prune_empty_browser_containers(item) for item in value]
    return value



_BROWSER_COMPACT_SUCCESS_INTERNAL_KEYS = {
    "execution_mode",
    "focus_acquired",
    "focus_strategy_used",
    "target_matched_active_element",
    "focus_actual",
    "focus_actual_role",
    "focus_errors",
    "post_action_active_element_value",
    "post_action_selection_start",
    "post_action_selection_end",
    "selection_start",
    "selection_end",
    "dispatch_verification",
    "expected_target",
    "initial_target",
    "events",
    "fallback_events",
    "event_count",
    "fallback_event_count",
    "counts",
    "target_matched",
    "target_matched_flags",
    "target_matched_selector",
    "target_matched_text",
}
_BROWSER_COMPACT_STATE_KEYS = (
    "render_observation",
    "tab_count",
    "interactive_elements",
    "text_length",
    "active_element",
    "active_element_role",
    "ready",
    "settled",
    "changed",
    "is_loading",
)
_BROWSER_FOCUS_MISMATCH_TEXT = "focused target could not be verified before typing"


_BROWSER_EVALUATE_RESULT_DATA_PATH = ("result", "payload", "result")
_BROWSER_EVALUATE_RESULT_DATA_MARKER = "__kait_browser_evaluate_result_data__"
_MISSING_EVALUATE_RESULT_DATA = object()


def _is_browser_evaluate_action_public_payload(value: Any) -> bool:
    if not isinstance(value, dict) or str(value.get("action") or "").strip().lower() != "act":
        return False
    result = value.get("result")
    return isinstance(result, dict) and str(result.get("kind") or "").strip().lower() == "evaluate"


def _is_preserved_browser_evaluate_data_path(
    path: tuple[str, ...],
    *,
    preserve_evaluate_result_data: bool,
) -> bool:
    return preserve_evaluate_result_data and path == _BROWSER_EVALUATE_RESULT_DATA_PATH


def _prune_compact_empty_values(
    value: Any,
    *,
    parent_key: str | None = None,
    path: tuple[str, ...] = (),
    preserve_evaluate_result_data: bool = False,
) -> Any:
    del parent_key
    if _is_preserved_browser_evaluate_data_path(
        path,
        preserve_evaluate_result_data=preserve_evaluate_result_data,
    ):
        # `browser.act(kind="evaluate")` returns user JSON data here.  Null,
        # empty arrays/objects, and list positions are semantic data, not absent
        # optional browser metadata.  Preserve this subtree exactly.
        return value
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            child_path = (*path, str(key))
            child_is_preserved_data = _is_preserved_browser_evaluate_data_path(
                child_path,
                preserve_evaluate_result_data=preserve_evaluate_result_data,
            ) or (item is None and str(key) in _BROWSER_MEANINGFUL_NULL_KEYS)
            pruned = _prune_compact_empty_values(
                item,
                path=child_path,
                preserve_evaluate_result_data=preserve_evaluate_result_data,
            )
            if _is_empty_value(pruned) and not child_is_preserved_data:
                continue
            cleaned[key] = pruned
        return cleaned
    if isinstance(value, list):
        return [
            item
            for item in (
                _prune_compact_empty_values(
                    item,
                    path=(*path, str(index)),
                    preserve_evaluate_result_data=preserve_evaluate_result_data,
                )
                for index, item in enumerate(value)
            )
            if not _is_empty_value(item)
        ]
    return value


def _browser_model_visible_image_url(value: Any) -> str | None:
    if isinstance(value, str):
        candidate = value.strip()
    elif isinstance(value, dict):
        raw_url = value.get("url") or value.get("image_url")
        candidate = raw_url.strip() if isinstance(raw_url, str) else ""
    else:
        return None
    if not candidate:
        return None
    lowered = candidate.lower()
    if lowered.startswith(("data:image/", "http://", "https://", "/files/")):
        return candidate
    return None


def _is_browser_model_visible_content_part(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    part_type = str(value.get("type") or "").strip().lower()
    if part_type == "image_url":
        return _browser_model_visible_image_url(value.get("image_url") or value.get("url")) is not None
    if part_type == "input_image":
        image_url = value.get("image_url")
        if _browser_model_visible_image_url(image_url) is not None:
            return True
        return isinstance(value.get("image_base64"), str) and bool(value.get("image_base64"))
    if part_type == "image":
        source = value.get("source")
        if isinstance(source, dict):
            source_type = str(source.get("type") or "").strip().lower()
            if source_type == "base64" and isinstance(source.get("data"), str) and source.get("data"):
                return True
            if _browser_model_visible_image_url(source.get("url")) is not None:
                return True
        return isinstance(value.get("data"), str) and bool(value.get("data"))
    return False


def _clone_browser_public_owner_value(value: Any) -> Any:
    """Clone browser-owned JSON-like public/model payloads without broad deepcopy semantics."""

    if isinstance(value, dict):
        return {key: _clone_browser_public_owner_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_browser_public_owner_value(item) for item in value]
    return value


def _extract_browser_model_content_owner(value: Any) -> list[dict[str, Any]] | None:
    """Return top-level model-facing browser media content that public projection must not sanitize.

    Browser media has two separate owners: ``output_segments`` is the UI/file
    rendering owner, while top-level ``content`` is the provider-history owner.
    The shared public projector intentionally replaces inline data URLs for
    logs/live text, while local /files media refs must survive so the common
    multimodal resolver can materialize them immediately before provider calls.
    """

    if not isinstance(value, dict):
        return None
    from .media_projection import minimal_model_image_part

    content = value.get("content")
    if not isinstance(content, list):
        return None
    # Defence in depth: whichever route rebuilt this content, the model-facing
    # copy stays minimal, so no local artifact path can re-enter provider history.
    parts = [
        minimal_model_image_part(_clone_browser_public_owner_value(part))
        for part in content
        if _is_browser_model_visible_content_part(part)
    ]
    return parts or None


def _extract_browser_output_segments_owner(value: Any) -> list[Any] | None:
    """Return browser-owned rendered media segments after browser compaction.

    The generic public projector is intentionally conservative and replaces
    data URLs or credential-shaped keys for live/log safety. Browser
    ``output_segments`` is already the explicit rendered-media owner, so keep
    that compacted owner exact instead of letting the generic sanitizer turn an
    image handle into prose like ``[data-url omitted]``.
    """

    if not isinstance(value, dict):
        return None
    segments = value.get("output_segments")
    if not isinstance(segments, list):
        return None
    return _clone_browser_public_owner_value(segments)


def _browser_cookie_result_has_redacted_fact(value: Any) -> bool:
    if isinstance(value, dict):
        if value.get("value_redacted") is True or "cookie_count" in value:
            return True
        return any(_browser_cookie_result_has_redacted_fact(item) for item in value.values())
    if isinstance(value, list):
        return any(_browser_cookie_result_has_redacted_fact(item) for item in value)
    return False


def _browser_cookie_result_has_raw_value(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized_key = str(key).strip().lower()
            if normalized_key in {"value", "cookie", "set_cookie", "set-cookie"}:
                return True
            if normalized_key == "result" and isinstance(item, str):
                return True
            if _browser_cookie_result_has_raw_value(item):
                return True
        return False
    if isinstance(value, list):
        return any(_browser_cookie_result_has_raw_value(item) for item in value)
    return False


def _extract_browser_cookie_result_owner(value: Any) -> dict[str, Any] | None:
    """Return the already-redacted browser cookie result projection, if any.

    This owner is restored after the generic public sanitizer so browser compact
    mode does not lose facts such as ``cookie_count`` or per-cookie domains.
    Never restore a raw full-mode cookie payload here; let the generic
    sensitive-payload sanitizer own that case.
    """

    if not isinstance(value, dict):
        return None
    if str(value.get("action") or "").strip().lower() != "storage":
        return None
    result = value.get("result")
    if not isinstance(result, dict):
        return None
    area = result.get("area") or value.get("area")
    if str(area or "").strip().lower() != "cookies":
        return None
    if _browser_cookie_result_has_raw_value(result) or not _browser_cookie_result_has_redacted_fact(result):
        return None
    return _clone_browser_public_owner_value(result)


def _protect_browser_evaluate_result_data(value: Any) -> tuple[Any, Any]:
    if not _is_browser_evaluate_action_public_payload(value):
        return value, _MISSING_EVALUATE_RESULT_DATA
    result = value.get("result") if isinstance(value, dict) else None
    payload = result.get("payload") if isinstance(result, dict) else None
    if not isinstance(payload, dict) or "result" not in payload:
        return value, _MISSING_EVALUATE_RESULT_DATA
    protected = dict(value)
    protected_result = dict(result)
    protected_payload = dict(payload)
    original_data = protected_payload["result"]
    protected_payload["result"] = {_BROWSER_EVALUATE_RESULT_DATA_MARKER: True}
    protected_result["payload"] = protected_payload
    protected["result"] = protected_result
    return protected, original_data


def _restore_browser_evaluate_result_data(value: Any, original_data: Any) -> Any:
    if original_data is _MISSING_EVALUATE_RESULT_DATA or not isinstance(value, dict):
        return value
    restored = dict(value)
    result = restored.get("result")
    if not isinstance(result, dict):
        result = {"kind": "evaluate"}
    else:
        result = dict(result)
    payload = result.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    else:
        payload = dict(payload)
    payload["result"] = original_data
    result["payload"] = payload
    restored["result"] = result
    return restored


# Diagnostics have explicit native-owner budgets. Only these scalar/empty-list
# leaves may bypass *heuristic* blob omission, never an arbitrary result subtree,
# headers, credentials, media fields, or other actions. Bounds mirror the feature
# command contract, not untrusted response-supplied limits.
_BROWSER_DIAGNOSTIC_MAX_CHARS = 65536
_BROWSER_DIAGNOSTIC_MAX_ITEMS = 100
_BROWSER_DIAGNOSTIC_MESSAGE_BYTES = 96 * 1024
_BROWSER_DIAGNOSTIC_PAGE_BYTES = 256 * 1024
_BROWSER_DIAGNOSTIC_MARKER = "__kait_browser_diagnostic_value_"


def _browser_diagnostic_paths(value: Any) -> list[tuple[str | int, ...]]:
    if not isinstance(value, dict):
        return []
    result = value.get("result")
    if not isinstance(result, dict):
        return []
    action = value.get("action")
    kind = result.get("kind")
    top_kind = value.get("kind")
    is_console = (
        action in ("act", "console")
        and kind in (None, "console")
        and top_kind in (None, "console")
        and (action == "console" or kind == "console" or top_kind == "console")
    )
    if is_console:
        payload = result.get("payload")
        root: tuple[str | int, ...] = ("result", "payload")
        if not isinstance(payload, dict):
            # A direct public console result may omit the typed action wrapper.
            if action != "console":
                return []
            payload, root = result, ("result",)
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > _BROWSER_DIAGNOSTIC_MAX_ITEMS:
            return []
        if not items:
            return [(*root, "items")]
        return [(*root, "items", index, "message") for index, item in enumerate(items)
                if isinstance(item, dict) and isinstance(item.get("message"), str)]
    if action == "network":
        # Reject ambiguous envelopes rather than interpreting route/mock bodies
        # or metadata as the explicit response_body command's returned content.
        if top_kind is not None and kind is not None and top_kind != kind:
            return []
        network_kind = top_kind or kind
        if network_kind == "response_body" and isinstance(result.get("body"), str):
            return [("result", "body")]
        if network_kind in ("list", "status") and result.get("items") == []:
            return [("result", "items")]
    return []


def _browser_diagnostic_path_value(value: Any, path: tuple[str | int, ...]) -> Any:
    for key in path:
        if isinstance(key, int) and isinstance(value, list) and 0 <= key < len(value):
            value = value[key]
        elif isinstance(key, str) and isinstance(value, dict) and key in value:
            value = value[key]
        else:
            return None
    return value


def _replace_browser_diagnostic_path(value: Any, path: tuple[str | int, ...], replacement: Any) -> Any:
    """Copy just the already-validated JSON spine; never mutate the caller."""
    if not path:
        return replacement
    key, *tail = path
    copied = list(value) if isinstance(value, list) else dict(value)
    copied[key] = _replace_browser_diagnostic_path(value[key], tuple(tail), replacement)
    return copied


def _protect_browser_diagnostic_data(value: Any) -> tuple[Any, list[tuple[tuple[str | int, ...], str, Any]]]:
    paths = _browser_diagnostic_paths(value)
    # Key normalization can turn X-Api-Key into x_api__key before generic
    # projection sees it. Apply the existing credential rules while original
    # keys are intact; never restore any of those header/secret siblings.
    redacted = redact_sensitive_payload(value) if paths else value
    protected = redacted
    saved: list[tuple[tuple[str | int, ...], str, Any]] = []
    page_bytes = 0
    for path in paths:
        original = _browser_diagnostic_path_value(redacted, path)
        if isinstance(original, str):
            if len(original) > _BROWSER_DIAGNOSTIC_MAX_CHARS:
                continue
            is_message = path[-1] == "message"
            byte_limit = _BROWSER_DIAGNOSTIC_MESSAGE_BYTES if is_message else 4 * _BROWSER_DIAGNOSTIC_MAX_CHARS + 2
            byte_size = json_payload_size_bytes(original)
            if byte_size > byte_limit or is_message and page_bytes + byte_size > _BROWSER_DIAGNOSTIC_PAGE_BYTES:
                continue
            # This is NOT raw-value restoration: preserve generic credential
            # masking, control cleanup and explicit data-URL omission. Only the
            # base64-looking-token heuristic is inappropriate for this owner.
            safe = redact_sensitive_payload(sanitize_text_payload(original, preserve_semantic_text=True))
            page_bytes += byte_size
        elif original == []:
            safe = []
        else:
            continue
        marker = f"{_BROWSER_DIAGNOSTIC_MARKER}{len(saved)}__"
        protected = _replace_browser_diagnostic_path(protected, path, marker)
        saved.append((path, marker, safe))
    return protected, saved


def _restore_browser_diagnostic_data(value: Any, saved: list[tuple[tuple[str | int, ...], str, Any]]) -> Any:
    restored = value
    for path, marker, safe in saved:
        # No synthetic payload/ancestor creation. A transformed or missing
        # envelope must never cause unrelated data to be restored into it.
        if _browser_diagnostic_path_value(restored, path) == marker:
            restored = _replace_browser_diagnostic_path(restored, path, safe)
    return restored


def _restore_browser_meaningful_nulls(projected: object, original: object) -> object:
    """Put back ``side_effect_started: null`` and friends, wherever they stood.

    Walks the projected result beside the one it came from, so a null is restored
    only where the payload that stated it survived.
    """
    if isinstance(projected, dict) and isinstance(original, dict):
        for key, item in original.items():
            name = str(key)
            if item is None:
                if name in _BROWSER_MEANINGFUL_NULL_KEYS and name not in projected:
                    projected[name] = None
                continue
            if name in projected:
                _restore_browser_meaningful_nulls(projected[name], item)
        return projected
    if isinstance(projected, list) and isinstance(original, list) and len(projected) == len(original):
        for child, source in zip(projected, original, strict=True):
            _restore_browser_meaningful_nulls(child, source)
    return projected


def _project_browser_public_payload(value: Any) -> Any:
    browser_model_content = _extract_browser_model_content_owner(value)
    browser_output_segments = _extract_browser_output_segments_owner(value)
    browser_cookie_result = _extract_browser_cookie_result_owner(value)
    protected, evaluate_result_data = _protect_browser_evaluate_result_data(value)
    protected, diagnostic_data = _protect_browser_diagnostic_data(protected)
    projected = project_tool_result_public_payload(protected)
    projected = _restore_browser_evaluate_result_data(projected, evaluate_result_data)
    projected = _restore_browser_diagnostic_data(projected, diagnostic_data)
    if isinstance(projected, dict):
        if browser_output_segments is not None:
            projected["output_segments"] = browser_output_segments
        if browser_cookie_result is not None:
            projected["result"] = browser_cookie_result
        if browser_model_content:
            projected["content"] = browser_model_content
        if "ok" in projected:
            # Browser uses ok as its public status owner. The shared public
            # projection adds success=false for generic failure envelopes, but
            # exposing both ok and success in browser results creates a duplicate
            # status fact.
            projected.pop("success", None)
    return _restore_browser_meaningful_nulls(projected, value)


#: Keys whose ``null`` is an answer rather than an absent optional field. A result
#: that could not tell whether the page was touched has to keep saying so; dropping
#: the key turns "unknown" into "nothing happened", which is what the model then
#: acts on. Owners: the Desktop pointer result (T1) and evaluate (S1).
_BROWSER_MEANINGFUL_NULL_KEYS = frozenset({
    "side_effect_started",
    "sideEffectStarted",
    "autoscroll_ended",
})


def _prune_browser_null_values(value: Any) -> Any:
    projected = _project_browser_public_payload(value)
    return _prune_browser_null_values_preserving_evaluate_data(projected)


def _prune_browser_null_values_preserving_evaluate_data(
    value: Any,
    *,
    path: tuple[str, ...] = (),
) -> Any:
    if path == _BROWSER_EVALUATE_RESULT_DATA_PATH:
        return value
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            child_path = (*path, str(key))
            keep_null = child_path == _BROWSER_EVALUATE_RESULT_DATA_PATH or str(key) in _BROWSER_MEANINGFUL_NULL_KEYS
            if item is None and not keep_null:
                continue
            cleaned[key] = _prune_browser_null_values_preserving_evaluate_data(item, path=child_path)
        return cleaned
    if isinstance(value, list):
        return [
            _prune_browser_null_values_preserving_evaluate_data(item, path=(*path, str(index)))
            for index, item in enumerate(value)
        ]
    return value


def _compact_browser_state_payload(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    state = {key: payload[key] for key in _BROWSER_COMPACT_STATE_KEYS if not _is_empty_value(payload.get(key))}
    return state or None


def _action_result_payload(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    payload = result.get("payload")
    return payload if isinstance(payload, dict) else None


def _compact_success_action_payload_noise(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key in _BROWSER_COMPACT_SUCCESS_INTERNAL_KEYS:
                continue
            cleaned[normalized_key] = _compact_success_action_payload_noise(item)
        return cleaned
    if isinstance(value, list):
        return [_compact_success_action_payload_noise(item) for item in value]
    return value


def _find_focus_mismatch_payload(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        error_text = _normalize_id(value.get("error"))
        if error_text and _BROWSER_FOCUS_MISMATCH_TEXT in error_text.lower():
            return value
        for item in value.values():
            found = _find_focus_mismatch_payload(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_focus_mismatch_payload(item)
            if found is not None:
                return found
    return None


def _first_resolved_target_payload(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        target = value.get("resolved_target")
        if isinstance(target, dict):
            return _compact_resolved_target(target) or None
        for item in value.values():
            found = _first_resolved_target_payload(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _first_resolved_target_payload(item)
            if found is not None:
                return found
    return None


def _focus_mismatch_recovery() -> dict[str, Any]:
    return {
        "safe_retry": True,
        "reason": "browser_focus_mismatch",
        "next_actions": [
            {"action": "snapshot", "hint": "Refresh refs after the competing browser mutation changed focus."},
            {"action": "act", "hint": "Retry the failed fill/select after the previous mutation has completed."},
        ],
        "hint": "The browser focused a different interactive element before text insertion. Refresh refs/state and retry sequentially.",
    }


def _compact_focus_mismatch_failure(response: dict[str, Any]) -> None:
    if response.get("action") != "act" or response.get("ok") is not False:
        return
    mismatch_payload = _find_focus_mismatch_payload(response.get("result"))
    if mismatch_payload is None:
        return
    response.setdefault("error_code", "browser_focus_mismatch")
    response.setdefault("error", mismatch_payload.get("error") or "Focused target could not be verified before typing")
    expected_target = _first_resolved_target_payload(response.get("result"))
    if expected_target:
        response["expected_target"] = expected_target
    actual_focus = {
        "name": mismatch_payload.get("focus_actual"),
        "role": mismatch_payload.get("focus_actual_role"),
    }
    actual_focus = {key: value for key, value in actual_focus.items() if not _is_empty_value(value)}
    if actual_focus:
        response["actual_focus"] = actual_focus
    response["recovery"] = _focus_mismatch_recovery()
    result = response.get("result")
    if isinstance(result, dict):
        compact_result = {"kind": result.get("kind")}
        if not _is_empty_value(result.get("payload", {}).get("results") if isinstance(result.get("payload"), dict) else None):
            compact_result["field_count"] = len(result["payload"].get("results", []))
        response["result"] = compact_result

def _drop_duplicate_viewport_id(response: dict[str, Any]) -> None:
    # start explicitly reports creation provenance; other actions already expose the viewport through browser_session.
    if response.get("action") == "start":
        return
    viewport_id = _normalize_id(response.get("viewport_id"))
    browser_session = response.get("browser_session")
    session_viewport_id = _normalize_id(browser_session.get("viewport_id")) if isinstance(browser_session, dict) else None
    if viewport_id is not None and viewport_id == session_viewport_id:
        response.pop("viewport_id", None)


def _compact_duplicate_auto_selected_session(response: dict[str, Any]) -> None:
    # start explicitly reports selection provenance; open/navigate/etc. usually only need the canonical session id.
    if response.get("action") == "start":
        return
    auto_selected = _normalize_id(response.get("auto_selected_browser_session_id"))
    if auto_selected is None:
        return
    browser_session = response.get("browser_session")
    browser_session_id = browser_session.get("browser_session_id") if isinstance(browser_session, dict) else None
    if auto_selected == _normalize_id(browser_session_id):
        response.pop("auto_selected_browser_session_id", None)


def _drop_state_when_page_state_is_owner(response: dict[str, Any], *, action: str | None) -> None:
    if action == "get_state":
        return
    if isinstance(response.get("page_state"), dict):
        response.pop("state", None)


def _compact_result_payload(
    response: dict[str, Any],
    *,
    result_key: str = "result",
    include_pre_action_verification: bool = False,
) -> None:
    result = response.get(result_key)
    if not isinstance(result, dict):
        return
    compact_result = dict(result)
    payload = compact_result.get("payload")
    if isinstance(payload, dict):
        compact_payload = _compact_action_payload_value(
            payload,
            include_pre_action_verification=include_pre_action_verification,
            action_success=response.get("ok") if isinstance(response.get("ok"), bool) else None,
        )
        if compact_payload:
            compact_result["payload"] = compact_payload
        else:
            compact_result.pop("payload", None)
    response[result_key] = compact_result


def _compact_result_envelope_duplicates(response: dict[str, Any], *, result_key: str = "result") -> None:
    result = response.get(result_key)
    if not isinstance(result, dict):
        return
    compact_result = dict(result)
    outer_ok = response.get("ok")
    if compact_result.get("success") == outer_ok:
        compact_result.pop("success", None)
    if compact_result.get("ok") == outer_ok:
        compact_result.pop("ok", None)
    action = _normalize_id(response.get("action"))
    kind = _normalize_id(response.get("kind"))
    inner_kind = _normalize_id(compact_result.get("kind"))
    if inner_kind in {candidate for candidate in (action, kind) if candidate}:
        compact_result.pop("kind", None)
    if compact_result:
        response[result_key] = compact_result
    else:
        response.pop(result_key, None)


def _compact_open_or_navigate_response(
    response: dict[str, Any],
    *,
    include_pre_action_verification: bool = False,
) -> None:
    if response.get("action") not in {"open", "navigate"}:
        return
    for result_key in ("result", "navigation_result"):
        _compact_result_payload(
            response,
            result_key=result_key,
            include_pre_action_verification=include_pre_action_verification,
        )
        _compact_result_envelope_duplicates(response, result_key=result_key)


def _cookie_count_from_string(value: str) -> int:
    return len([part for part in value.split(";") if part.strip()])


def _redact_cookie_payload(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            if normalized_key == "value":
                redacted["value_redacted"] = True
                continue
            redacted[normalized_key] = _redact_cookie_payload(item) if normalized_key == "cookies" else item
        return redacted
    if isinstance(value, list):
        return [_redact_cookie_payload(item) for item in value]
    if isinstance(value, str):
        return {"value_redacted": True, "cookie_count": _cookie_count_from_string(value)}
    return value


def _compact_cookie_storage_result(compact_result: dict[str, Any]) -> None:
    cookies = compact_result.get("cookies")
    if isinstance(cookies, list):
        compact_result["cookies"] = _redact_cookie_payload(cookies)
    value = compact_result.get("value")
    if isinstance(value, str):
        compact_result.pop("value", None)
        compact_result.update(_redact_cookie_payload(value))
    elif isinstance(value, list):
        compact_result.pop("value", None)
        compact_result["cookies"] = _redact_cookie_payload(value)
    nested = compact_result.get("result")
    if isinstance(nested, dict) and isinstance(nested.get("cookies"), list):
        nested = dict(nested)
        nested["cookies"] = _redact_cookie_payload(nested["cookies"])
        compact_result["result"] = nested


def _compact_storage_response(response: dict[str, Any]) -> None:
    if response.get("action") != "storage":
        return
    result = response.get("result")
    if not isinstance(result, dict):
        return
    compact_result = dict(result)
    storage_kind = _normalize_id(response.get("kind")) or _normalize_id(compact_result.get("kind"))
    area = compact_result.get("area") or response.get("area")
    normalized_area = (_normalize_id(area) or "").lower()
    nested = compact_result.get("result")
    if isinstance(nested, dict):
        nested_result = nested.get("result")
        nested_success = nested.get("success")
        nested_remainder = dict(nested)
        if nested_success == response.get("ok") or nested_success is True:
            nested_remainder.pop("success", None)
        if nested_result is not None:
            nested_remainder.pop("result", None)
            if normalized_area == "cookies" and isinstance(nested_result, list):
                compact_result["cookies"] = _redact_cookie_payload(nested_result)
            elif normalized_area == "cookies" and isinstance(nested_result, str):
                compact_result.update(_redact_cookie_payload(nested_result))
            else:
                compact_result["value"] = nested_result
        if nested_remainder:
            compact_result["result"] = nested_remainder
        else:
            compact_result.pop("result", None)
    if storage_kind in _BROWSER_STORAGE_BOOLEAN_KEYS and compact_result.get("value") is True:
        compact_result[_BROWSER_STORAGE_BOOLEAN_KEYS[storage_kind]] = True
        compact_result.pop("value", None)
    if normalized_area == "cookies":
        _compact_cookie_storage_result(compact_result)
    if area is not None:
        compact_result["area"] = area
    response["result"] = compact_result
    _compact_result_envelope_duplicates(response)


def _regions_match(left: Any, right: Any) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    for key in ("x", "y", "width", "height"):
        left_value = left.get(key)
        right_value = right.get(key)
        try:
            if float(left_value) != float(right_value):
                return False
        except (TypeError, ValueError):
            if left_value != right_value:
                return False
    return True


def _compact_asset_capture_asset(asset: Any, *, provenance: dict[str, Any] | None) -> Any:
    if not isinstance(asset, dict):
        return asset
    compacted = dict(asset)
    workspace = compacted.pop("workspace", None)
    runtime_image = compacted.pop("runtime_image", None)
    # Download details have a top-level owner in browser download responses; keeping
    # the same nested object inside asset makes compact cards repeat path/filename
    # facts several times.
    compacted.pop("download", None)
    if isinstance(runtime_image, dict):
        if _is_empty_value(compacted.get("url")) and not _is_empty_value(runtime_image.get("url")):
            compacted["url"] = runtime_image["url"]
        if _is_empty_value(compacted.get("image_id")) and not _is_empty_value(runtime_image.get("image_id")):
            compacted["image_id"] = runtime_image["image_id"]
    if isinstance(workspace, dict):
        if _is_empty_value(compacted.get("workspace_path")) and not _is_empty_value(workspace.get("workspace_path")):
            compacted["workspace_path"] = workspace["workspace_path"]
        if _is_empty_value(compacted.get("content_hash")) and not _is_empty_value(workspace.get("content_hash")):
            compacted["content_hash"] = workspace["content_hash"]
        if _is_empty_value(compacted.get("reference_kind")) and not _is_empty_value(workspace.get("reference_kind")):
            compacted["reference_kind"] = workspace["reference_kind"]
    if provenance is not None:
        if compacted.get("method") == provenance.get("capture_method"):
            compacted.pop("method", None)
        if _regions_match(compacted.get("pixel_region"), provenance.get("region")):
            compacted.pop("pixel_region", None)
    if (not _is_empty_value(compacted.get("url")) or not _is_empty_value(compacted.get("workspace_path"))) and not _is_empty_value(
        compacted.get("local_path")
    ):
        compacted.pop("local_path", None)
    preferred_keys = (
        "asset_kind",
        "mime_type",
        "filename",
        "suggested_filename",
        "byte_size",
        "width",
        "height",
        "url",
        "workspace_path",
        "content_hash",
        "image_id",
        "reference_kind",
        "method",
        "pixel_region",
        "local_path",
    )
    ordered = {key: compacted[key] for key in preferred_keys if not _is_empty_value(compacted.get(key))}
    for key, value in compacted.items():
        if key not in ordered and not _is_empty_value(value):
            ordered[key] = value
    return ordered


def _compact_asset_capture_response(response: dict[str, Any]) -> None:
    if response.get("action") not in {"asset_capture", "download"}:
        return
    if response.get("success") is True or response.get("success") == response.get("ok"):
        response.pop("success", None)
    if response.get("source") == response.get("provenance"):
        response.pop("source", None)
    response.pop("browser_session", None)
    provenance = response.get("provenance")
    page_state = response.get("page_state") if isinstance(response.get("page_state"), dict) else None
    if isinstance(provenance, dict):
        keep_keys = (
            "source_kind",
            "capture_method",
            "browser_session_id",
            "viewport_id",
            "runtime_mode",
            "attachment",
            "url",
            "title",
            "point",
            "region",
            "asset_register",
            "captured_at",
        )
        compact_provenance = {key: provenance[key] for key in keep_keys if not _is_empty_value(provenance.get(key))}
        if page_state:
            if compact_provenance.get("url") == page_state.get("url"):
                compact_provenance.pop("url", None)
            if compact_provenance.get("title") == page_state.get("title"):
                compact_provenance.pop("title", None)
        if compact_provenance:
            response["provenance"] = compact_provenance
            provenance = compact_provenance
        else:
            response.pop("provenance", None)
            provenance = None
    else:
        provenance = None
    response["asset"] = _compact_asset_capture_asset(response.get("asset"), provenance=provenance)
    download = response.get("download")
    if isinstance(download, dict):
        nested_download = download.get("download")
        if isinstance(nested_download, dict):
            for key in ("downloads_dir", "timeout_ms"):
                if _is_empty_value(download.get(key)) and not _is_empty_value(nested_download.get(key)):
                    download[key] = nested_download[key]
            download.pop("download", None)
        asset = response.get("asset") if isinstance(response.get("asset"), dict) else {}
        for key in ("filename", "suggested_filename", "mime_type", "byte_size", "local_path", "path"):
            asset_value = asset.get(key) if isinstance(asset, dict) else None
            if asset_value == download.get(key):
                download.pop(key, None)
        if download.get("local_path") == download.get("path"):
            download.pop("local_path", None)
        preferred_download_keys = (
            "path",
            "save_path",
            "filename",
            "suggested_filename",
            "original_filename",
            "mime_type",
            "byte_size",
            "state",
            "url",
            "downloads_dir",
            "timeout_ms",
        )
        ordered_download = {key: download[key] for key in preferred_download_keys if not _is_empty_value(download.get(key))}
        for key, value in download.items():
            if key not in ordered_download and not _is_empty_value(value):
                ordered_download[key] = value
        response["download"] = ordered_download
    _compact_output_segments_for_default(response)


def _compact_network_response(response: dict[str, Any]) -> None:
    if response.get("action") != "network":
        return
    result = response.get("result")
    if not isinstance(result, dict):
        return
    compact_result = dict(result)
    route = compact_result.get("route")
    routes = compact_result.get("routes")
    network_kind = _normalize_id(response.get("kind")) or _normalize_id(compact_result.get("kind"))
    if isinstance(routes, list) and len(routes) == 1 and route == routes[0]:
        if network_kind == "list":
            compact_result.pop("route", None)
        else:
            compact_result.pop("routes", None)
    response["result"] = compact_result
    _compact_result_envelope_duplicates(response)


def _first_nested_text(value: Any, keys: tuple[str, ...]) -> str | None:
    if isinstance(value, dict):
        for key in keys:
            raw = value.get(key)
            if isinstance(raw, (dict, list)):
                found = _first_nested_text(raw, keys)
                if found is not None:
                    return found
                continue
            text = _normalize_id(raw)
            if text and text.lower() not in {"true", "false"}:
                return text
        for item in value.values():
            found = _first_nested_text(item, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _first_nested_text(item, keys)
            if found is not None:
                return found
    return None


def _compact_capture_trace(trace: Any) -> list[dict[str, Any]] | None:
    if not isinstance(trace, list):
        return None
    compacted: list[dict[str, Any]] = []
    for item in trace:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        for key in ("stage", "attempt", "width", "height", "has_image_data", "empty", "mime_type", "error", "rect"):
            value = item.get(key)
            if not _is_empty_value(value):
                entry[key] = value
        if entry:
            compacted.append(entry)
    if len(compacted) > _MAX_COMPACT_CAPTURE_TRACE_ENTRIES:
        head_count = _MAX_COMPACT_CAPTURE_TRACE_ENTRIES // 2
        tail_count = _MAX_COMPACT_CAPTURE_TRACE_ENTRIES - head_count - 1
        omitted_count = len(compacted) - head_count - tail_count
        compacted = [
            *compacted[:head_count],
            {"stage": "trace_omitted", "omitted_count": omitted_count},
            *compacted[-tail_count:],
        ]
    return compacted or None


def _compact_diagnostics_payload(diagnostics: Any, *, error: str | None, error_code: str | None) -> dict[str, Any] | None:
    if not isinstance(diagnostics, dict):
        return None
    compacted: dict[str, Any] = {}
    for key in (
        "reason",
        "stage",
        "hint",
        "safe_retry",
        "retryable",
        "viewport_id",
        "web_contents_id",
        "guest_id",
        "host_web_contents_id",
        "size",
        "capture_rect",
        "input_viewport",
        "visible",
        "focused",
        "destroyed",
    ):
        value = diagnostics.get(key)
        if not _is_empty_value(value):
            compacted[key] = value
    capture_trace = _compact_capture_trace(diagnostics.get("capture_trace"))
    if capture_trace:
        compacted["capture_trace"] = capture_trace
    diag_error = _normalize_id(diagnostics.get("error"))
    if diag_error and diag_error != error:
        compacted["error"] = diag_error
    diag_error_code = _normalize_id(diagnostics.get("error_code"))
    if diag_error_code and diag_error_code != error_code:
        compacted["error_code"] = diag_error_code
    return compacted or None


def _drop_duplicate_failure_fields(value: Any, *, error: str | None, error_code: str | None) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key)
            text = _normalize_id(item)
            if normalized_key in {"success", "ok"} and item is False:
                continue
            if normalized_key in {"error", "error_message", "screenshot_error"}:
                if item is True or (error and text == error):
                    continue
            if normalized_key == "error_code" and error_code and text == error_code:
                continue
            if normalized_key == "diagnostics":
                diagnostics = _compact_diagnostics_payload(item, error=error, error_code=error_code)
                if diagnostics:
                    cleaned[normalized_key] = diagnostics
                continue
            pruned = _drop_duplicate_failure_fields(item, error=error, error_code=error_code)
            if _is_empty_value(pruned) and not (pruned is None and normalized_key in _BROWSER_MEANINGFUL_NULL_KEYS):
                continue
            cleaned[normalized_key] = pruned
        return cleaned
    if isinstance(value, list):
        return [
            item
            for item in (_drop_duplicate_failure_fields(item, error=error, error_code=error_code) for item in value)
            if not _is_empty_value(item)
        ]
    return value


def _compact_failure_response(response: dict[str, Any]) -> None:
    if response.get("ok") is not False:
        return
    root_error = response.get("error")
    root_error_code = response.get("error_code")
    root_error_dict_code = (root_error.get("code") or root_error.get("error_code")) if isinstance(root_error, dict) else None
    error = (_normalize_id(root_error) if isinstance(root_error, str) else None) or _first_nested_text(
        response,
        ("error", "screenshot_error", "error_message", "message"),
    )
    error_code = _normalize_id(root_error_code) or _normalize_id(root_error_dict_code) or _first_nested_text(
        response,
        ("error_code", "code"),
    )
    if isinstance(root_error, dict):
        root_error_details = root_error.get("details") or root_error.get("detail") or root_error.get("error_details")
        if root_error_details is not None and "details" not in response and "detail" not in response:
            response["details"] = root_error_details
    if error:
        response["error"] = error
    if error_code:
        response["error_code"] = error_code
    if _normalize_id(response.get("screenshot_error")) == error:
        response.pop("screenshot_error", None)
    diagnostics = _compact_diagnostics_payload(response.get("diagnostics"), error=error, error_code=error_code)
    if diagnostics:
        response["diagnostics"] = diagnostics
    else:
        response.pop("diagnostics", None)
    result = response.get("result")
    if isinstance(result, dict):
        result = _drop_duplicate_failure_fields(result, error=error, error_code=error_code)
        if result:
            response["result"] = result
        else:
            response.pop("result", None)


def _compact_scope_boundary_payload(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    compacted: dict[str, Any] = {}
    for key, item in value.items():
        if key in _SCOPE_BOUNDARY_INTERNAL_KEYS:
            continue
        if key == "matching_session" and isinstance(item, dict):
            compacted[key] = _prune_browser_session_payload(item, parent_key="matching_session")
            continue
        compacted[key] = item
    return compacted


def _compact_scope_boundary_payloads(response: dict[str, Any]) -> None:
    for key in ("scope_mismatch", "scope_conflict"):
        value = response.get(key)
        if isinstance(value, dict):
            response[key] = _compact_scope_boundary_payload(value)


def _drop_duplicate_surface_session_shell(
    response: dict[str, Any],
    *,
    preserve_management_shells: bool = False,
) -> None:
    """Drop redundant surface_session shells where browser_session is the public owner.

    `start`/`status` still act as management/status shells and may keep both
    runtime projections in full mode. Compact mode and rendered browser actions
    such as `open` should not expose two session objects with the same identity
    facts.
    """

    action = _normalize_id(response.get("action"))
    if preserve_management_shells and action in {"start", "status"}:
        return
    if _sessions_are_duplicate(response.get("browser_session"), response.get("surface_session")):
        response.pop("surface_session", None)


def _compact_default_browser_response(
    response: dict[str, Any],
    *,
    include_pre_action_verification: bool = False,
) -> dict[str, Any]:
    compacted = dict(response)
    action = _normalize_id(compacted.get("action"))
    kind = _normalize_id(compacted.get("kind"))
    _drop_duplicate_surface_session_shell(compacted)
    _drop_duplicate_viewport_id(compacted)
    _compact_duplicate_auto_selected_session(compacted)
    page_state_is_owner = action != "get_state" and isinstance(compacted.get("page_state"), dict)
    live_state = compacted.get("live_state")
    if isinstance(live_state, dict):
        payload = live_state.get("payload")
        if isinstance(payload, dict):
            payload = dict(payload)
            state = _compact_browser_state_payload(payload)
            if state and not page_state_is_owner:
                compacted.setdefault("state", state)
            payload.pop("content", None)
            payload.pop("display_snapshot", None)
            live_state["payload"] = payload
        if live_state.get("success") is True and not live_state.get("error"):
            compacted.pop("live_state", None)
    if action == "get_state":
        result = compacted.get("result")
        payload = result.get("payload") if isinstance(result, dict) else None
        if isinstance(payload, dict):
            compact_payload = dict(payload)
            state = _compact_browser_state_payload(compact_payload)
            if state:
                compacted["state"] = state
            compact_payload.pop("content", None)
            compact_payload.pop("display_snapshot", None)
            result["payload"] = compact_payload
        if isinstance(result, dict) and result.get("success") is not False and not result.get("error"):
            compacted.pop("result", None)
    if action in {"tabs", "snapshot", "extract"}:
        compacted.pop("content_text", None)
    if action == "snapshot":
        compacted["snapshot"] = _compact_snapshot_payload(compacted.get("snapshot"))
    page_state = compacted.get("page_state") if isinstance(compacted.get("page_state"), dict) else None
    if action == "extract":
        compacted["result"] = _compact_extract_result(
            compacted.get("result"),
            action=action,
            kind=kind,
            page_state=page_state,
            outer_ok=compacted.get("ok"),
        )
        _promote_visible_media_output_segments(compacted)
        result_text = compacted.get("result")
        if isinstance(result_text, dict):
            # Some owner/transport projections also lift the reading text to the
            # top-level content field. Keep the existing result owner only when
            # these are exactly the same string; never discard media or a lead.
            for text_key in ("content", "text", "markdown"):
                text_value = result_text.get(text_key)
                if isinstance(text_value, str) and compacted.get("content") == text_value:
                    compacted.pop("content", None)
                    break
    _compact_action_response(
        compacted,
        include_pre_action_verification=include_pre_action_verification,
    )
    _compact_open_or_navigate_response(
        compacted,
        include_pre_action_verification=include_pre_action_verification,
    )
    _compact_storage_response(compacted)
    _compact_asset_capture_response(compacted)
    _compact_network_response(compacted)
    _compact_screenshot_response(compacted)

    _compact_overview_response(compacted)

    _enforce_browser_overview_media_owner(compacted)
    _enforce_browser_media_owner(compacted)
    _compact_scope_boundary_payloads(compacted)
    _drop_state_when_page_state_is_owner(compacted, action=action)
    if action in {"status", "start", "open", "navigate", "act"}:
        compacted.pop("display_snapshot", None)
    navigation_result = compacted.get("navigation_result")
    if isinstance(navigation_result, dict) and navigation_result.get("success") is not False and not navigation_result.get("error"):
        compacted.pop("navigation_result", None)
        compacted.pop("opened_url", None)
    _compact_failure_response(compacted)
    compacted = _prune_empty_browser_containers(compacted)
    projected = _project_browser_public_payload(compacted)
    return _prune_compact_empty_values(
        projected,
        preserve_evaluate_result_data=_is_browser_evaluate_action_public_payload(projected),
    )


def _label_browser_observation(payload: dict[str, Any]) -> dict[str, Any]:
    # Reissue the trust label from the browser boundary. Even a title, error,
    # console line or image can be authored by a page. Do not merge its claims.
    from .result_projection import browser_external_content

    action = _normalize_id(payload.get("action")) or "observation"
    kind = _normalize_id(payload.get("kind")) if action == "act" else action
    label = browser_external_content(kind or action)
    label["wrapped"] = str(payload.get("content_text") or "").startswith("<browser_untrusted_content ")
    payload["external_content"] = label
    return payload


def finalize_browser_tool_response(
    response: dict[str, Any],
    *,
    include_full_url: bool = False,
    max_url_chars: int | None = None,
    include_pre_action_verification: bool = False,
    response_mode: str | None = "compact",
) -> dict[str, Any]:
    if not isinstance(response, dict):
        return response
    mode = _normalize_response_mode(response_mode)
    # Evaluate JSON belongs to the caller, not browser diagnostics. Protect it
    # before any recursive metadata/media compactor can remove keys like events.
    protected, evaluate_result_data = _protect_browser_evaluate_result_data(response)
    protected, diagnostic_data = _protect_browser_diagnostic_data(protected)
    normalized = _finalize_browser_tool_response_base(
        protected,
        include_full_url=include_full_url,
        max_url_chars=max_url_chars,
        include_pre_action_verification=include_pre_action_verification,
        compact_payload=(mode == "compact"),
    )
    if mode == "compact":
        compacted = _compact_default_browser_response(
            normalized,
            include_pre_action_verification=include_pre_action_verification,
        )
        restored = _restore_browser_diagnostic_data(
            _restore_browser_evaluate_result_data(compacted, evaluate_result_data), diagnostic_data
        )
        return _label_browser_observation(restored)
    normalized.pop("request", None)
    _drop_duplicate_surface_session_shell(normalized, preserve_management_shells=True)
    _drop_duplicate_viewport_id(normalized)
    _compact_duplicate_auto_selected_session(normalized)
    if normalized.get("action") == "act":
        normalized["result"] = _strip_action_diagnostics_for_full(normalized.get("result"))
    _enforce_browser_media_owner(normalized, compact_media=False)

    _enforce_browser_overview_media_owner(normalized, compact_media=False)
    restored = _restore_browser_diagnostic_data(
        _restore_browser_evaluate_result_data(_prune_browser_null_values(normalized), evaluate_result_data),
        diagnostic_data,
    )
    return _label_browser_observation(restored)


def _normalize_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
