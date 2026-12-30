from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.world_direct.contracts import WORLD_ACTIONS


WORLD_ACTION_FIELDS: dict[str, set[str]] = {
    "capabilities": {"action", "binding_set", "options"},
    "resolve": {"action", "request", "binding_set", "route", "engine", "options"},
    "run": {"action", "request", "binding_set", "route", "engine", "options"},
    "search": {"action", "request", "binding_set", "route", "engine", "options"},
    "open": {"action", "request", "binding_set", "route", "engine", "options"},
    "find": {"action", "request", "binding_set", "route", "engine", "options"},
    "passages": {"action", "request", "binding_set", "route", "engine", "options"},
    "image_search": {"action", "request", "binding_set", "route", "engine", "options"},
    "time": {"action", "request", "binding_set", "route", "engine", "options"},
    "calculate": {"action", "request", "binding_set", "route", "engine", "options"},
    "list_binding_sets": {"action", "options"},
    "get_binding_set": {"action", "binding_set", "name", "options"},
    "upsert_binding_set": {"action", "binding_set", "name", "display_name", "description", "route_selections", "bindings", "is_default", "is_active", "options"},
    "delete_binding_set": {"action", "binding_set", "options"},
    "activate_binding_set": {"action", "binding_set", "scope", "options"},
}

TRACE_FIELDS = {"trace_id", "execution_id", "request_id"}

# These are canonical public flat fields for normal World operations.  They are
# normalized into the internal request/options envelope before validation so the
# service layer still has a single owner for action payload semantics while the
# model-facing tool call can stay flat like GENERATE/native search tools.
_ACTION_REQUEST_FIELDS: dict[str, set[str]] = {
    "search": {
        "query",
        "max_results",
        "domains",
        "include_domains",
        "exclude_domains",
        "topic",
        "time_range",
        "country",
        "start_date",
        "end_date",
    },
    "image_search": {"query", "max_results", "safe_search", "domains", "include_domains", "exclude_domains"},
    "open": {"url", "format", "query"},
    "find": {"text", "url", "pattern", "case_sensitive", "max_matches"},
    "passages": {"text", "url", "query", "max_passages"},
    "time": {"timezone", "utc_offset"},
    "calculate": {"expression"},
}
_ACTION_REQUEST_FIELDS["resolve"] = {"operation", *set().union(*_ACTION_REQUEST_FIELDS.values())}
_ACTION_REQUEST_FIELDS["run"] = set(_ACTION_REQUEST_FIELDS["resolve"])

_READER_OPTION_FIELDS = {"max_chars", "timeout_ms", "respond_with", "token_budget", "no_cache"}

_ACTION_OPTION_FIELDS: dict[str, set[str]] = {
    "search": {
        "search_depth",
        "include_answer",
        "include_raw_content",
        "chunks_per_source",
        "include_images",
        "include_image_descriptions",
        "include_favicon",
        "auto_parameters",
        "exact_match",
        "safe_search",
    },
    "open": {
        *_READER_OPTION_FIELDS,
        "only_main_content",
        "extract_depth",
        "chunks_per_source",
        "include_images",
        "include_favicon",
    },
    "passages": {
        "target_chars",
        "max_passages",
    },
    "resolve": {
        "search_depth",
        "include_answer",
        "include_raw_content",
        "chunks_per_source",
        "include_images",
        "include_image_descriptions",
        "include_favicon",
        "auto_parameters",
        "exact_match",
        "safe_search",
        "only_main_content",
        "timeout_ms",
        "extract_depth",
    },
    "run": {
        *_READER_OPTION_FIELDS,
        "search_depth",
        "include_answer",
        "include_raw_content",
        "chunks_per_source",
        "include_images",
        "include_image_descriptions",
        "include_favicon",
        "auto_parameters",
        "exact_match",
        "safe_search",
        "only_main_content",
        "extract_depth",
    },
}


def _copy_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _absorb_flat_action_fields(normalized: dict[str, Any]) -> None:
    action = str(normalized.get("action") or "").strip().lower()

    request_fields = _ACTION_REQUEST_FIELDS.get(action) or set()
    if request_fields:
        request = _copy_mapping(normalized.get("request"))
        found_request_field = False
        for key in sorted(request_fields):
            if key not in normalized:
                continue
            found_request_field = True
            # Explicit request envelope wins over compatibility flat aliases.
            request.setdefault(key, normalized.pop(key))
        if found_request_field or request:
            normalized["request"] = request

    option_fields = _ACTION_OPTION_FIELDS.get(action) or set()
    if option_fields:
        options = _copy_mapping(normalized.get("options"))
        found_option_field = False
        for key in sorted(option_fields):
            if key not in normalized:
                continue
            found_option_field = True
            options.setdefault(key, normalized.pop(key))
        if found_option_field or options:
            normalized["options"] = options


def normalize_world_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    normalized = dict(params or {})
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, Mapping):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    normalized["action"] = str(normalized.get("action") or "").strip().lower()
    if isinstance(normalized.get("request"), Mapping):
        normalized["request"] = dict(normalized["request"])
    if isinstance(normalized.get("options"), Mapping):
        normalized["options"] = dict(normalized["options"])
    _absorb_flat_action_fields(normalized)

    # Prune flat fields that belong to other actions to prevent unexpected_fields errors
    action = normalized["action"]
    if action in {"search", "open", "find", "passages", "image_search", "time", "calculate"}:
        allowed = WORLD_ACTION_FIELDS.get(action)
        if allowed is not None:
            all_flat_fields = set()
            for fields in _ACTION_REQUEST_FIELDS.values():
                all_flat_fields.update(fields)
            for fields in _ACTION_OPTION_FIELDS.values():
                all_flat_fields.update(fields)
            
            fields_to_prune = all_flat_fields - allowed
            for key in list(normalized.keys()):
                if key in fields_to_prune:
                    normalized.pop(key)

    return normalized



def validate_world_action_fields(params: Mapping[str, Any]) -> dict[str, Any] | None:
    action = str(params.get("action") or "").strip().lower()
    allowed = WORLD_ACTION_FIELDS.get(action)
    if allowed is None:
        return {
            "success": False,
            "ok": False,
            "action": action,
            "error_code": "invalid_action",
            "error": f"unsupported world action: {action or '<empty>'}",
            "detail": {"allowed_actions": list(WORLD_ACTIONS)},
        }
    unexpected = sorted(key for key in params.keys() if key not in allowed and key not in TRACE_FIELDS)
    if unexpected:
        return {
            "success": False,
            "ok": False,
            "action": action,
            "error_code": "unexpected_fields",
            "error": f"Action '{action}' only accepts its dedicated argument set. Unexpected field(s): {', '.join(unexpected)}.",
            "detail": {"unexpected_fields": unexpected, "allowed_fields": sorted(field for field in allowed if field != "action")},
        }
    return None
