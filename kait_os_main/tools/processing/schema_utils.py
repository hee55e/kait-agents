from __future__ import annotations

from collections import OrderedDict
import threading

from kait_os_main.core.common.json_schema_refs import resolve_schema_refs
from kait_os_main.utils.json_utils import clone_json_value

SchemaDict = dict[str, object]

_INPUT_SCHEMA_CACHE_MAX = 256
_INPUT_SCHEMA_CACHE: OrderedDict[int, tuple[SchemaDict, SchemaDict]] = OrderedDict()
_INPUT_SCHEMA_CACHE_LOCK = threading.RLock()


def _clone_schema_dict(value: object) -> SchemaDict:
    cloned = clone_json_value(value)
    return cloned if isinstance(cloned, dict) else {}


def _resolve_input_schema_cached(schema: SchemaDict) -> SchemaDict:
    cache_key = id(schema)
    with _INPUT_SCHEMA_CACHE_LOCK:
        cached_entry = _INPUT_SCHEMA_CACHE.get(cache_key)
        if cached_entry is not None:
            cached_schema, cached_resolved = cached_entry
            if cached_schema is schema:
                _INPUT_SCHEMA_CACHE.move_to_end(cache_key)
                return _clone_schema_dict(cached_resolved)
            _INPUT_SCHEMA_CACHE.pop(cache_key, None)

        resolved = resolve_schema_refs(schema, root_schema=schema)
        _INPUT_SCHEMA_CACHE[cache_key] = (schema, resolved)
        if len(_INPUT_SCHEMA_CACHE) > _INPUT_SCHEMA_CACHE_MAX:
            _INPUT_SCHEMA_CACHE.popitem(last=False)
        return _clone_schema_dict(resolved)


def get_input_schema(manual: SchemaDict | None) -> SchemaDict:
    """UTCP 입력 스키마 추출 (inputs 우선, parameters 폴백)."""
    if not manual:
        return {}
    schema = manual.get("inputs") or manual.get("parameters") or {}
    if not isinstance(schema, dict):
        return {}
    return _resolve_input_schema_cached(schema)


def _schema_root_action_values(schema: SchemaDict | None) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return set()
    action_schema = properties.get("action")
    if not isinstance(action_schema, dict):
        return set()

    values: set[str] = set()
    const_value = action_schema.get("const")
    if isinstance(const_value, str) and const_value.strip():
        values.add(const_value.strip().lower())
    enum_values = action_schema.get("enum")
    if isinstance(enum_values, list):
        values.update(str(item).strip().lower() for item in enum_values if isinstance(item, str) and item.strip())
    return values


def _metadata_action_values(metadata: SchemaDict, key: str) -> set[str]:
    raw_actions = metadata.get(key)
    if not isinstance(raw_actions, list):
        return set()
    return {str(item).strip().lower() for item in raw_actions if isinstance(item, str) and item.strip()}


def _derive_settings_input_schema(base_schema: SchemaDict, settings_actions: set[str]) -> SchemaDict:
    derived = _clone_schema_dict(base_schema) if isinstance(base_schema, dict) else {"type": "object"}
    properties = derived.get("properties")
    if not isinstance(properties, dict):
        properties = {}
        derived["properties"] = properties

    action_schema = properties.get("action")
    if not isinstance(action_schema, dict):
        action_schema = {"type": "string"}
    else:
        action_schema = _clone_schema_dict(action_schema)
    action_schema["enum"] = sorted(settings_actions)
    action_schema.setdefault("type", "string")
    action_schema["description"] = "Connector settings/admin action. Not part of the default assistant-facing action enum."
    properties["action"] = action_schema

    # The default public schema intentionally omits admin-only payload keys such
    # as slot selections.  Handler-level validation owns the precise settings
    # action grammar, so this runtime-only projection allows those fields through
    # without reintroducing them to the model-facing callable schema.
    derived["additionalProperties"] = True
    derived["required"] = ["action"]
    return derived


def get_execution_input_schema(manual: SchemaDict | None, args: SchemaDict | None) -> SchemaDict:
    """Return the runtime input schema for this invocation.

    The default ``inputs`` schema is the model-facing/public tool contract.  Some
    native connectors also expose connector settings/admin actions through the
    same handler while intentionally keeping those actions out of the public
    enum.  When an invocation explicitly targets such a settings action, use a
    non-model-facing settings projection so direct admin callers do not have to
    rely on lenient enum-mismatch warnings.
    """
    base_schema = get_input_schema(manual)
    if not isinstance(manual, dict) or not isinstance(args, dict):
        return base_schema

    action = str(args.get("action") or "").strip().lower()
    if not action:
        return base_schema

    public_actions = _schema_root_action_values(base_schema)
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    if not isinstance(metadata, dict):
        return base_schema
    settings_actions = _metadata_action_values(metadata, "settings_actions")
    if action not in settings_actions:
        return base_schema

    if action in public_actions:
        settings_projection_actions = _metadata_action_values(metadata, "settings_projection_actions")
        if action not in settings_projection_actions:
            return base_schema
        base_properties = base_schema.get("properties") if isinstance(base_schema.get("properties"), dict) else {}
        has_settings_only_fields = any(key not in base_properties for key in args if key != "action")
        if not has_settings_only_fields:
            return base_schema

    settings_schema = metadata.get("settings_input_schema")
    if isinstance(settings_schema, dict):
        return _resolve_input_schema_cached(settings_schema)
    return _derive_settings_input_schema(base_schema, settings_actions)


def apply_schema_defaults(args: SchemaDict | None, schema: SchemaDict | None) -> SchemaDict:
    """기본값 자동 주입을 하지 않고 입력 인자를 그대로 복사해 반환한다."""
    del schema
    return dict(args) if args else {}
