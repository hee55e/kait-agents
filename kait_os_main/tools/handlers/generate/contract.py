from __future__ import annotations

from collections.abc import Mapping

from kait_os_main.utils.json_utils import JSONValue, clone_json_value

from kait_os_main.core.generate_direct.actions import GENERATE_PUBLIC_ACTIONS, GENERATE_SETTINGS_ACTIONS

CAPABILITY_SETTINGS_PREVIEW_FIELDS = {"slot_selections", "engine_env_key_refs", "engine_options"}


GENERATE_ACTION_FIELDS: dict[str, set[str]] = {
    "run": {"action", "from", "to", "prompt", "sources", "items", "binding_set", "options"},
    "capabilities": {"action", "from", "to", "binding_set", "options"} | CAPABILITY_SETTINGS_PREVIEW_FIELDS,
    "resolve": {"action", "from", "to", "prompt", "sources", "binding_set", "options"},
    "list_engine_options": {"action", "engine_id", "option_name", "options"},
    "list_binding_sets": {"action", "options"},
    "get_binding_set": {"action", "binding_set", "options"},
    "upsert_binding_set": {"action", "binding_set", "name", "display_name", "description", "slot_selections", "engine_env_key_refs", "engine_options", "bindings", "is_default", "is_active"},
    "delete_binding_set": {"action", "binding_set"},
    "activate_binding_set": {"action", "binding_set", "scope"},
    "get_task": {"action", "task_id", "options"},
    "list_tasks": {"action", "options"},
    "wait_task": {"action", "task_id", "options"},
    "mark_task_seen": {"action", "task_id"},
    "cancel_task": {"action", "task_id", "options"},
    "retry_task": {"action", "task_id", "options"},
}

TRACE_FIELDS = {"trace_id", "execution_id", "request_id"}
CONTEXT_FIELDS = {"processor_id", "current_processor_id"}
SUPPORTED_FROM = {"TEXT", "IMAGE", "VIDEO", "AUDIO"}
SUPPORTED_TO = {"IMAGE", "VIDEO", "AUDIO", "TTS", "STT"}

MAX_RUN_BATCH_ITEMS = 10
RUN_ITEM_FIELDS = {"prompt", "sources", "options", "binding_set"}


def normalize_generate_params(params: Mapping[str, object] | None) -> dict[str, object]:
    normalized = dict(clone_json_value(dict(params or {})))
    options = normalized.get("options")
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, dict):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    normalized["action"] = str(normalized.get("action") or "").strip().lower()
    raw_from = normalized.get("from")
    if raw_from is not None:
        normalized["from"] = str(raw_from).strip().upper()
    raw_to = normalized.get("to")
    if raw_to is not None:
        normalized["to"] = str(raw_to).strip().upper()
    if isinstance(options, dict) and normalized["action"] in {"run", "resolve"}:
        target = options.pop("target", None)
        if isinstance(target, dict):
            merged_options = dict(options)
            for key, value in target.items():
                merged_options.setdefault(str(key), value)
            normalized["options"] = merged_options
    return normalized


def normalize_generate_run_items(params: Mapping[str, object]) -> list[dict[str, object]] | None:
    raw_items = params.get("items")
    if raw_items in (None, ""):
        return None
    if not isinstance(raw_items, list) or not raw_items:
        return []
    normalized: list[dict[str, object]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            normalized.append({"_invalid": "item must be an object"})
            continue
        normalized.append(dict(clone_json_value(item)))
    return normalized

def validate_generate_action_fields(params: Mapping[str, object]) -> dict[str, JSONValue] | None:
    action = str(params.get("action") or "").strip().lower()
    allowed = GENERATE_ACTION_FIELDS.get(action)
    if allowed is None:
        return {
            "success": False,
            "ok": False,
            "action": action,
            "error_code": "invalid_action",
            "error": f"unsupported generate action: {action or '<empty>'}",
            "detail": {"allowed_actions": sorted(GENERATE_PUBLIC_ACTIONS)},
        }
    unexpected = sorted(
        key for key in params.keys() if key not in allowed and key not in TRACE_FIELDS and key not in CONTEXT_FIELDS
    )
    if unexpected:
        return {
            "success": False,
            "ok": False,
            "action": action,
            "error_code": "unexpected_fields",
            "error": f"Action '{action}' only accepts its dedicated argument set. Unexpected field(s): {', '.join(unexpected)}.",
            "detail": {
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(field for field in allowed if field != "action"),
            },
        }
    if action == "run" and "items" in params:
        items = normalize_generate_run_items(params)
        if not items:
            return {
                "success": False,
                "ok": False,
                "action": action,
                "error_code": "invalid_items",
                "error": "items must be a non-empty array",
                "detail": {"max_items": MAX_RUN_BATCH_ITEMS},
            }
        if len(items) > MAX_RUN_BATCH_ITEMS:
            return {
                "success": False,
                "ok": False,
                "action": action,
                "error_code": "too_many_items",
                "error": f"items supports at most {MAX_RUN_BATCH_ITEMS} generate requests",
                "detail": {"max_items": MAX_RUN_BATCH_ITEMS, "count": len(items)},
            }
        for index, item in enumerate(items):
            unexpected_item_fields = sorted(key for key in item if key not in RUN_ITEM_FIELDS)
            if item.get("_invalid") or unexpected_item_fields:
                return {
                    "success": False,
                    "ok": False,
                    "action": action,
                    "error_code": "invalid_item",
                    "error": "generate run item has unsupported fields",
                    "detail": {"index": index, "unexpected_fields": unexpected_item_fields, "allowed_fields": sorted(RUN_ITEM_FIELDS)},
                }

    if action in {"run", "resolve", "capabilities"}:
        from_modality = params.get("from")
        to_modality = params.get("to")
        if from_modality is not None and from_modality not in SUPPORTED_FROM:
            return {
                "success": False,
                "ok": False,
                "action": action,
                "error_code": "invalid_from_modality",
                "error": f"Unsupported v1 source modality: {from_modality}",
                "detail": {"allowed_from": sorted(SUPPORTED_FROM)},
            }
        if to_modality is not None and to_modality not in SUPPORTED_TO:
            return {
                "success": False,
                "ok": False,
                "action": action,
                "error_code": "invalid_to_modality",
                "error": f"Unsupported v1 target modality: {to_modality}",
                "detail": {"allowed_to": sorted(SUPPORTED_TO)},
            }
    return None
