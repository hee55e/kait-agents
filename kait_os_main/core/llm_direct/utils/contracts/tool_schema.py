from __future__ import annotations

from typing import Literal

from kait_os_main.core.common.json_schema_refs import resolve_schema_refs
from kait_os_main.utils.json_utils import clone_json_value

_PROVIDER_UNSAFE_TOOL_SCHEMA_KEYS = {
    "default",
    "deprecated",
    "not",
}
_TOP_LEVEL_SCHEMA_COMBINERS = ("oneOf", "anyOf", "allOf")
_ACTION_DISCRIMINATOR_PROPERTY = "action"
_ACTION_UNION_REQUEST_ENVELOPE_NAME = "request"
_KAIT_SCHEMA_EXTENSION_PREFIXES = ("x-kait-", "x_kait_")
_SCHEMA_DEFINITION_KEYS = ("$defs", "definitions")
_FLAT_PROJECTION_STRIPPED_KEYS = (*_SCHEMA_DEFINITION_KEYS, "$ref")

ToolSchemaProjectionMode = Literal["flat", "branch_union"]
TOOL_SCHEMA_PROJECTION_FLAT: ToolSchemaProjectionMode = "flat"
TOOL_SCHEMA_PROJECTION_BRANCH_UNION: ToolSchemaProjectionMode = "branch_union"
DEFAULT_TOOL_SCHEMA_PROJECTION_MODE: ToolSchemaProjectionMode = TOOL_SCHEMA_PROJECTION_FLAT
_PROJECTION_MODE_ALIASES = {
    "": DEFAULT_TOOL_SCHEMA_PROJECTION_MODE,
    "default": DEFAULT_TOOL_SCHEMA_PROJECTION_MODE,
    "model": DEFAULT_TOOL_SCHEMA_PROJECTION_MODE,
    "flat": TOOL_SCHEMA_PROJECTION_FLAT,
    "flat_v2": TOOL_SCHEMA_PROJECTION_FLAT,
    "model_flat": TOOL_SCHEMA_PROJECTION_FLAT,
    "branch": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
    "branches": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
    "branch_union": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
    "legacy_branch_union": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
    "rich": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
    "rich_union": TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
}


def _clone_schema_value(value: object) -> object:
    """Clone JSON-schema payloads without generic copy.deepcopy debt.

    Tool schemas are JSON-like manifest payloads: dict/list containers plus
    scalar leaves.  Keeping this clone owner local preserves the mutation
    isolation expected by projection code without reintroducing unbounded
    generic object graph cloning.
    """
    return clone_json_value(value)


def normalize_tool_schema_projection_mode(value: object = None) -> ToolSchemaProjectionMode:
    """Normalize public/internal projection mode aliases to the SSOT mode token.

    `flat` is the model-facing default.  The branch-union mode is retained only
    as an explicit opt-in for fallback/debug/provider cases where the extra
    token cost is intentional.
    """
    if value is None:
        return DEFAULT_TOOL_SCHEMA_PROJECTION_MODE
    token = str(value).strip().lower().replace("-", "_")
    normalized = _PROJECTION_MODE_ALIASES.get(token)
    if normalized is None:
        allowed = ", ".join(sorted({TOOL_SCHEMA_PROJECTION_FLAT, TOOL_SCHEMA_PROJECTION_BRANCH_UNION}))
        raise ValueError(f"Unsupported tool schema projection mode: {value!r}. Allowed: {allowed}")
    return normalized


def _normalize_schema_type_values(type_value: object) -> list[str]:
    if isinstance(type_value, str):
        normalized = type_value.strip().lower()
        return [normalized] if normalized else []

    if isinstance(type_value, list):
        normalized_types: list[str] = []
        for item in type_value:
            if not isinstance(item, str):
                continue
            normalized = item.strip().lower()
            if normalized and normalized not in normalized_types:
                normalized_types.append(normalized)
        return normalized_types

    return []


def _normalize_schema_type_value(type_value: object) -> str | None:
    normalized_types = _normalize_schema_type_values(type_value)
    non_null_types = [item for item in normalized_types if item != "null"]
    if non_null_types:
        return non_null_types[0]
    if normalized_types:
        return normalized_types[0]
    return None


def _prefer_structured_schema_types(type_values: list[str], schema: dict[str, object]) -> list[str]:
    ordered = list(type_values)
    preferred: list[str] = []
    has_object_shape = (
        isinstance(schema.get("properties"), dict)
        or isinstance(schema.get("required"), list)
        or "additionalProperties" in schema
        or "minProperties" in schema
        or "maxProperties" in schema
    )
    if "object" in ordered and has_object_shape:
        preferred.append("object")
    if "array" in ordered and isinstance(schema.get("items"), dict):
        preferred.append("array")
    return preferred + [value for value in ordered if value not in preferred]


def _set_schema_type_value(schema: dict[str, object], type_values: list[str]) -> None:
    ordered = _prefer_structured_schema_types(
        [value for value in type_values if value],
        schema,
    )
    if not ordered:
        schema.pop("type", None)
        return

    non_null_types = [value for value in ordered if value != "null"]
    if len(non_null_types) == 1 and "null" in ordered:
        schema["type"] = [non_null_types[0], "null"]
        return

    # Provider-facing flat projection intentionally exposes one callable type
    # instead of JSON Schema type unions.  Structured variants are ordered first
    # by _prefer_structured_schema_types, otherwise the manifest order wins.
    schema["type"] = ordered[0]


def _json_schema_type_for_const(value: object) -> str | None:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if value is None:
        return "null"
    return None


def _is_kait_schema_extension_key(key: str) -> bool:
    return key.startswith(_KAIT_SCHEMA_EXTENSION_PREFIXES)


def _sanitize_tool_schema_node(
    schema: object,
    *,
    strip_unsafe_keywords: bool,
    const_to_enum: bool = False,
) -> object:
    if isinstance(schema, dict):
        normalized: dict[str, object] = {}
        for key, value in schema.items():
            if _is_kait_schema_extension_key(str(key)):
                continue
            if strip_unsafe_keywords and key in _PROVIDER_UNSAFE_TOOL_SCHEMA_KEYS:
                continue
            normalized[key] = _sanitize_tool_schema_node(
                value,
                strip_unsafe_keywords=strip_unsafe_keywords,
                const_to_enum=const_to_enum,
            )

        if const_to_enum and "const" in normalized:
            const_value = normalized.pop("const")
            normalized.setdefault("enum", [const_value])
            normalized.setdefault("type", _json_schema_type_for_const(const_value))

        schema_types = _normalize_schema_type_values(normalized.get("type"))
        if schema_types:
            _set_schema_type_value(normalized, schema_types)
        elif isinstance(normalized.get("properties"), dict):
            normalized["type"] = "object"

        schema_type = _normalize_schema_type_value(normalized.get("type"))
        if schema_type == "array" and not isinstance(normalized.get("items"), dict):
            normalized["items"] = {}

        return normalized

    if isinstance(schema, list):
        return [
            _sanitize_tool_schema_node(
                item,
                strip_unsafe_keywords=strip_unsafe_keywords,
                const_to_enum=const_to_enum,
            )
            for item in schema
        ]

    return schema


def _collect_local_definition_refs(node: object, *, include_definition_blocks: bool = False) -> set[str]:
    refs: set[str] = set()
    if isinstance(node, dict):
        raw_ref = node.get("$ref")
        if isinstance(raw_ref, str):
            for prefix in ("#/$defs/", "#/definitions/"):
                if raw_ref.startswith(prefix):
                    refs.add(raw_ref.removeprefix(prefix).split("/", 1)[0])
        for key, value in node.items():
            if not include_definition_blocks and key in set(_SCHEMA_DEFINITION_KEYS):
                continue
            refs.update(
                _collect_local_definition_refs(
                    value,
                    include_definition_blocks=include_definition_blocks,
                )
            )
    elif isinstance(node, list):
        for value in node:
            refs.update(
                _collect_local_definition_refs(
                    value,
                    include_definition_blocks=include_definition_blocks,
                )
            )
    return refs


def _root_definition_map(schema: object) -> dict[str, object]:
    definitions: dict[str, object] = {}
    if not isinstance(schema, dict):
        return definitions
    for key in _SCHEMA_DEFINITION_KEYS:
        value = schema.get(key)
        if isinstance(value, dict):
            definitions.update(value)
    return definitions


def _transitive_referenced_definition_names(schema: object, definitions: dict[str, object]) -> set[str]:
    retained: set[str] = set()
    pending = list(_collect_local_definition_refs(schema))
    while pending:
        name = pending.pop()
        if name in retained or name not in definitions:
            continue
        retained.add(name)
        for child_ref in _collect_local_definition_refs(
            definitions[name],
            include_definition_blocks=True,
        ):
            if child_ref not in retained:
                pending.append(child_ref)
    return retained


def _attach_referenced_definitions(schema: dict[str, object], root_schema: dict[str, object]) -> dict[str, object]:
    definitions = _root_definition_map(root_schema)
    referenced = _transitive_referenced_definition_names(schema, definitions)
    if not referenced:
        return schema
    schema = _clone_schema_value(schema)
    schema["$defs"] = {
        name: _sanitize_tool_schema_node(
            _clone_schema_value(definitions[name]),
            strip_unsafe_keywords=True,
            const_to_enum=True,
        )
        for name in sorted(referenced)
        if name in definitions
    }
    return schema


def _ordered_union(existing: list[object] | None, incoming: list[object] | None) -> list[object] | None:
    values: list[object] = []
    for sequence in (existing, incoming):
        if not isinstance(sequence, list):
            continue
        for item in sequence:
            if item not in values:
                values.append(item)
    return values or None


def _merge_flat_property_schema(existing: object, incoming: object) -> object:
    """Merge branch-local property schemas into one flat public field owner.

    Flat projection cannot preserve branch-specific schema owners.  This merge
    therefore keeps one canonical public field while unioning safe constraints
    such as enum values and nested object properties.  Conflicting primitive
    types are relaxed instead of choosing a misleading branch owner.
    """
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return _clone_schema_value(existing)

    merged = _clone_schema_value(existing)
    incoming = _clone_schema_value(incoming)

    existing_types = _normalize_schema_type_values(merged.get("type"))
    incoming_types = _normalize_schema_type_values(incoming.get("type"))
    if existing_types or incoming_types:
        merged_types: list[str] = []
        for type_name in existing_types + incoming_types:
            if type_name not in merged_types:
                merged_types.append(type_name)
        _set_schema_type_value(merged, merged_types)

    enum_values = _ordered_union(merged.get("enum"), incoming.get("enum"))
    if enum_values is not None:
        merged["enum"] = enum_values

    if isinstance(merged.get("properties"), dict) and isinstance(incoming.get("properties"), dict):
        target_props = merged["properties"]
        for key, value in incoming["properties"].items():
            if key in target_props:
                target_props[key] = _merge_flat_property_schema(target_props[key], value)
            else:
                target_props[key] = _clone_schema_value(value)
    elif "properties" not in merged and isinstance(incoming.get("properties"), dict):
        merged["properties"] = _clone_schema_value(incoming["properties"])
        merged.setdefault("type", "object")

    if isinstance(merged.get("items"), dict) and isinstance(incoming.get("items"), dict):
        merged["items"] = _merge_flat_property_schema(merged["items"], incoming["items"])
    elif "items" not in merged and isinstance(incoming.get("items"), dict):
        merged["items"] = _clone_schema_value(incoming["items"])

    if "additionalProperties" not in merged and "additionalProperties" in incoming:
        merged["additionalProperties"] = _clone_schema_value(incoming["additionalProperties"])

    for key, value in incoming.items():
        if key in {
            "type",
            "enum",
            "properties",
            "items",
            "description",
            "required",
            "additionalProperties",
        }:
            continue
        if key not in merged:
            merged[key] = _clone_schema_value(value)

    if existing_types or incoming_types:
        merged_types: list[str] = []
        for type_name in existing_types + incoming_types:
            if type_name not in merged_types:
                merged_types.append(type_name)
        _set_schema_type_value(merged, merged_types)

    return merged


def _project_branch_properties_into_root(
    schema: dict[str, object],
    *,
    preserve_combiners: bool,
) -> dict[str, object]:
    projected = _clone_schema_value(schema)
    root_properties = projected.get("properties")
    if not isinstance(root_properties, dict):
        root_properties = {}
        projected["properties"] = root_properties

    for combiner in _TOP_LEVEL_SCHEMA_COMBINERS:
        branches = projected.get(combiner)
        if not isinstance(branches, list):
            continue

        for branch in branches:
            if not isinstance(branch, dict):
                continue

            branch_properties = branch.get("properties")
            if isinstance(branch_properties, dict):
                for key, value in branch_properties.items():
                    sanitized_value = _sanitize_tool_schema_node(
                        value,
                        strip_unsafe_keywords=True,
                        const_to_enum=True,
                    )
                    if key in root_properties:
                        root_properties[key] = _merge_flat_property_schema(root_properties[key], sanitized_value)
                    else:
                        root_properties[key] = _clone_schema_value(sanitized_value)

            for defs_key in _SCHEMA_DEFINITION_KEYS:
                branch_defs = branch.get(defs_key)
                if not isinstance(branch_defs, dict):
                    continue
                root_defs = projected.get(defs_key)
                if not isinstance(root_defs, dict):
                    root_defs = {}
                    projected[defs_key] = root_defs
                for key, value in branch_defs.items():
                    if key not in root_defs:
                        root_defs[key] = _clone_schema_value(value)

        if not preserve_combiners:
            projected.pop(combiner, None)

    if projected.get("type") is None and isinstance(projected.get("properties"), dict):
        projected["type"] = "object"

    return projected


def _schema_action_literal_values(schema: object) -> tuple[str, ...]:
    if not isinstance(schema, dict):
        return ()

    if "const" in schema:
        const_value = schema.get("const")
        return (const_value,) if isinstance(const_value, str) and const_value else ()

    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        values = tuple(value for value in enum_values if isinstance(value, str) and value)
        return values if len(values) == len(enum_values) else ()

    return ()


def _branch_action_literal_values(branch: object) -> tuple[str, ...]:
    if not isinstance(branch, dict):
        return ()

    properties = branch.get("properties")
    if isinstance(properties, dict):
        direct_values = _schema_action_literal_values(properties.get(_ACTION_DISCRIMINATOR_PROPERTY))
        if direct_values:
            return direct_values

    discovered: list[str] = []
    for combiner in _TOP_LEVEL_SCHEMA_COMBINERS:
        children = branch.get(combiner)
        if not isinstance(children, list):
            continue
        for child in children:
            for value in _branch_action_literal_values(child):
                if value not in discovered:
                    discovered.append(value)
    return tuple(discovered)


def _schema_root_action_values(schema: dict[str, object]) -> tuple[str, ...]:
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return ()
    return _schema_action_literal_values(properties.get(_ACTION_DISCRIMINATOR_PROPERTY))



def extract_flat_action_contract(value: dict[str, object] | None) -> dict[str, object] | None:
    """Return a normalized flat-action contract from a manifest/metadata/schema.

    Source manifests now keep public inputs flat.  Action-specific grammar lives
    next to the schema in ``metadata.action_contract`` so handlers and explicit
    branch-union debug projections do not need to reverse-engineer stale
    ``oneOf`` request branches.
    """
    if not isinstance(value, dict):
        return None

    candidates: list[object] = [value, value.get("action_contract")]
    metadata = value.get("metadata")
    if isinstance(metadata, dict):
        candidates.insert(0, metadata.get("action_contract"))

    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("style") != "flat_action":
            continue
        actions = candidate.get("actions")
        if not isinstance(actions, dict) or not actions:
            continue
        discriminator = candidate.get("discriminator") or _ACTION_DISCRIMINATOR_PROPERTY
        if not isinstance(discriminator, str) or not discriminator:
            continue
        normalized = _clone_schema_value(candidate)
        normalized["discriminator"] = discriminator
        return normalized
    return None


def _field_group_schema(groups: object) -> list[dict[str, list[str]]]:
    if not isinstance(groups, list):
        return []
    normalized: list[dict[str, list[str]]] = []
    for group in groups:
        if isinstance(group, str):
            fields = [group]
        elif isinstance(group, list):
            fields = [str(field) for field in group if isinstance(field, str) and field]
        else:
            continue
        if fields:
            normalized.append({"required": fields})
    return normalized


def _action_requirement_to_schema(requirement: object) -> dict[str, object] | None:
    if not isinstance(requirement, dict):
        return None

    # Compatibility with already-materialized JSON-Schema snippets.  Metadata is
    # not model-facing by default, but preserving these keys lets old migrations
    # be normalized without data loss while source inputs stay flat.
    for combiner in _TOP_LEVEL_SCHEMA_COMBINERS:
        value = requirement.get(combiner)
        if isinstance(value, list) and value:
            return {combiner: _clone_schema_value(value)}

    mode = str(requirement.get("mode") or "").strip().lower()
    groups = requirement.get("field_groups") or requirement.get("groups")
    if mode in {"any", "any_of", "anyof"}:
        schemas = _field_group_schema(groups)
        return {"anyOf": schemas} if schemas else None
    if mode in {"one", "exactly_one", "one_of", "oneof"}:
        schemas = _field_group_schema(groups)
        return {"oneOf": schemas} if schemas else None
    if mode in {"all", "all_of", "allof"}:
        children = [
            child_schema
            for child in (requirement.get("requirements") or [])
            if (child_schema := _action_requirement_to_schema(child))
        ]
        return {"allOf": children} if children else None

    for key, combiner in (
        ("required_any", "anyOf"),
        ("required_one", "oneOf"),
        ("required_exactly_one", "oneOf"),
    ):
        schemas = _field_group_schema(requirement.get(key))
        if schemas:
            return {combiner: schemas}
    return None


def _apply_action_contract_requirements(branch: dict[str, object], action_spec: dict[str, object]) -> None:
    requirement_schemas: list[dict[str, object]] = []
    for raw_requirement in action_spec.get("requirements") or []:
        schema = _action_requirement_to_schema(raw_requirement)
        if schema:
            requirement_schemas.append(schema)

    for key, combiner in (
        ("required_any", "anyOf"),
        ("required_one", "oneOf"),
        ("required_exactly_one", "oneOf"),
    ):
        schemas = _field_group_schema(action_spec.get(key))
        if schemas:
            requirement_schemas.append({combiner: schemas})

    if not requirement_schemas:
        return
    if len(requirement_schemas) == 1:
        branch.update(requirement_schemas[0])
        return
    branch["allOf"] = requirement_schemas


def _action_contract_branch_schemas_for_model(
    schema: dict[str, object],
    action_contract: dict[str, object],
    *,
    strip_defaults: bool,
) -> list[dict[str, object]]:
    expanded = resolve_schema_refs(schema, root_schema=schema)
    source = expanded if isinstance(expanded, dict) else schema
    root_properties = source.get("properties") if isinstance(source.get("properties"), dict) else {}
    discriminator = str(action_contract.get("discriminator") or _ACTION_DISCRIMINATOR_PROPERTY)
    actions = action_contract.get("actions")
    if not isinstance(actions, dict) or not isinstance(root_properties, dict):
        return []
    if discriminator not in root_properties:
        return []

    branches: list[dict[str, object]] = []
    for action, raw_spec in actions.items():
        if not isinstance(action, str) or not action:
            continue
        branch_properties = next((branch.get("properties", {}) for branch in source.get("oneOf", [])
            if isinstance(branch, dict) and isinstance(branch.get("properties"), dict)
            and action in _schema_action_literal_values(branch["properties"].get(discriminator))), {})
        action_properties = {**branch_properties, **root_properties}
        raw_specs = raw_spec if isinstance(raw_spec, list) else [raw_spec]
        for raw_variant_spec in raw_specs:
            action_spec = raw_variant_spec if isinstance(raw_variant_spec, dict) else {}
            raw_fields = action_spec.get("fields") or []
            if not isinstance(raw_fields, list):
                raw_fields = []

            branch_properties: dict[str, object] = {}
            field_descriptions = action_spec.get("field_descriptions")
            if not isinstance(field_descriptions, dict):
                field_descriptions = {}
            field_overrides = action_spec.get("field_overrides")
            if not isinstance(field_overrides, dict):
                field_overrides = {}

            action_schema = _clone_schema_value(root_properties.get(discriminator) or {"type": "string"})
            action_schema.pop("const", None)
            action_schema["enum"] = [action]
            action_schema.setdefault("type", "string")
            action_description = field_descriptions.get(discriminator)
            if isinstance(action_description, str) and action_description.strip():
                action_schema["description"] = action_description.strip()
            branch_properties[discriminator] = action_schema

            for field in raw_fields:
                if not isinstance(field, str) or not field or field == discriminator:
                    continue
                if field in action_properties:
                    field_schema = _clone_schema_value(action_properties[field])
                    override = field_overrides.get(field)
                    if isinstance(override, dict):
                        if "const" in override:
                            field_schema.pop("enum", None)
                            field_schema.pop("default", None)
                        if "enum" in override:
                            field_schema.pop("const", None)
                        field_schema.update(_clone_schema_value(override))
                    field_description = field_descriptions.get(field)
                    if isinstance(field_description, str) and field_description.strip():
                        field_schema["description"] = field_description.strip()
                    branch_properties[field] = field_schema

            required: list[str] = [discriminator]
            for field in action_spec.get("required") or []:
                if isinstance(field, str) and field and field != discriminator and field not in required:
                    required.append(field)

            branch: dict[str, object] = {
                "type": "object",
                "properties": branch_properties,
                "required": required,
            }
            branch_description = action_spec.get("description")
            if isinstance(branch_description, str) and branch_description.strip():
                branch["description"] = branch_description.strip()
            if "additionalProperties" in action_spec:
                branch["additionalProperties"] = bool(action_spec.get("additionalProperties"))
            _apply_action_contract_requirements(branch, action_spec)
            branches.append(
                _sanitize_tool_schema_node(
                    branch,
                    strip_unsafe_keywords=strip_defaults,
                    const_to_enum=True,
                )
            )
    return branches

def infer_action_union_request_envelope_name(
    schema: dict[str, object] | None,
    *,
    action_contract: dict[str, object] | None = None,
) -> str | None:
    """Return the legacy/call compatibility envelope for action-union schemas.

    The envelope name is still inferred for backward-compatible runtime
    unwrapping and explicit branch-union projection mode.  The default
    model-facing projection is flat and does not generate this envelope.
    """
    if not isinstance(schema, dict):
        return None

    normalized_contract = extract_flat_action_contract(action_contract) if isinstance(action_contract, dict) else None
    if normalized_contract is None:
        normalized_contract = extract_flat_action_contract(schema)
    if normalized_contract is not None:
        properties = schema.get("properties")
        discriminator = normalized_contract.get("discriminator") or _ACTION_DISCRIMINATOR_PROPERTY
        actions = normalized_contract.get("actions")
        if isinstance(properties, dict) and isinstance(actions, dict) and discriminator in properties:
            return _ACTION_UNION_REQUEST_ENVELOPE_NAME

    branches = schema.get("oneOf")
    if not isinstance(branches, list) or not branches:
        return None

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return None

    root_action_values = _schema_action_literal_values(properties.get(_ACTION_DISCRIMINATOR_PROPERTY))
    if not root_action_values:
        return None
    root_action_set = set(root_action_values)

    branch_action_values: list[str] = []
    for branch in branches:
        values = _branch_action_literal_values(branch)
        if not values:
            return None
        if any(value not in root_action_set for value in values):
            return None
        branch_action_values.extend(values)

    if not root_action_set.issubset(set(branch_action_values)):
        return None

    return _ACTION_UNION_REQUEST_ENVELOPE_NAME


def _envelope_action_schema_for_model(
    schema: dict[str, object],
    *,
    action_contract: dict[str, object] | None = None,
    strip_defaults: bool = True,
) -> dict[str, object] | None:
    normalized_contract = extract_flat_action_contract(action_contract) if isinstance(action_contract, dict) else None
    if normalized_contract is None:
        normalized_contract = extract_flat_action_contract(schema)

    envelope_name = infer_action_union_request_envelope_name(schema, action_contract=normalized_contract)
    if not envelope_name:
        return None

    request_branches: list[dict[str, object]] = []
    if normalized_contract is not None:
        request_branches = _action_contract_branch_schemas_for_model(
            schema,
            normalized_contract,
            strip_defaults=strip_defaults,
        )
    else:
        branches = schema.get("oneOf")
        if not isinstance(branches, list) or not branches:
            return None
        for branch in branches:
            if not isinstance(branch, dict):
                continue
            request_branches.append(
                _sanitize_tool_schema_node(
                    _clone_schema_value(branch),
                    strip_unsafe_keywords=strip_defaults,
                    const_to_enum=True,
                )
            )
    if not request_branches:
        return None

    request_schema = _attach_referenced_definitions(
        {
            "type": "object",
            "description": "Object containing exactly one selected action branch and its action-specific fields.",
            "oneOf": request_branches,
        },
        schema,
    )
    root_schema: dict[str, object] = {
        "type": "object",
        "properties": {
            envelope_name: request_schema,
        },
        "required": [envelope_name],
        "additionalProperties": False,
    }
    request_defs = request_schema.pop("$defs", None)
    if isinstance(request_defs, dict) and request_defs:
        root_schema["$defs"] = request_defs
    return root_schema


def _strip_schema_keys_recursive(value: object, *, keys: set[str], in_properties_map: bool = False) -> object:
    if isinstance(value, list):
        return [_strip_schema_keys_recursive(item, keys=keys) for item in value]
    if not isinstance(value, dict):
        return value

    if in_properties_map:
        return {
            property_name: _strip_schema_keys_recursive(property_schema, keys=keys)
            for property_name, property_schema in value.items()
        }

    stripped: dict[str, object] = {}
    for key, child in value.items():
        if key in keys:
            continue
        stripped[key] = _strip_schema_keys_recursive(
            child,
            keys=keys,
            in_properties_map=(key == "properties"),
        )
    return stripped


def _fallback_model_property_type(schema: dict[str, object]) -> str | None:
    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        enum_types = [
            inferred
            for value in enum_values
            if (inferred := _json_schema_type_for_const(value)) and inferred != "null"
        ]
        if enum_types and len(set(enum_types)) == 1:
            return enum_types[0]

    if "const" in schema:
        return _json_schema_type_for_const(schema.get("const"))

    if any(key in schema for key in ("properties", "additionalProperties", "required", "minProperties", "maxProperties")):
        return "object"
    if any(key in schema for key in ("items", "minItems", "maxItems", "uniqueItems", "contains")):
        return "array"
    if any(key in schema for key in ("minLength", "maxLength", "pattern", "format", "contentEncoding", "contentMediaType")):
        return "string"
    if any(key in schema for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")):
        return "number"
    return "string"


def _ensure_model_safe_property_types(value: object, *, in_properties_map: bool = False) -> object:
    """Ensure model-facing property schemas are not description-only.

    Raw JSON Schema can intentionally omit `type` to mean "any JSON value".
    Provider-facing callable schemas need a concrete, compact hint.  This
    fallback applies only to property schemas and never mutates raw manifests.
    """
    if isinstance(value, list):
        return [_ensure_model_safe_property_types(item) for item in value]
    if not isinstance(value, dict):
        return value

    if in_properties_map:
        properties: dict[str, object] = {}
        for property_name, property_schema in value.items():
            normalized = _ensure_model_safe_property_types(property_schema)
            if isinstance(normalized, dict) and not _normalize_schema_type_values(normalized.get("type")):
                if any(isinstance(normalized.get(combiner), list) for combiner in _TOP_LEVEL_SCHEMA_COMBINERS):
                    properties[property_name] = normalized
                    continue
                fallback_type = _fallback_model_property_type(normalized)
                if fallback_type:
                    normalized = _clone_schema_value(normalized)
                    normalized["type"] = fallback_type
                    if fallback_type == "array" and not isinstance(normalized.get("items"), dict):
                        normalized["items"] = {}
            properties[property_name] = normalized
        return properties

    normalized: dict[str, object] = {}
    for key, child in value.items():
        normalized[key] = _ensure_model_safe_property_types(
            child,
            in_properties_map=(key == "properties"),
        )
    return normalized


def _flat_schema_for_model(schema: dict[str, object], *, strip_defaults: bool) -> dict[str, object]:
    expanded = resolve_schema_refs(schema, root_schema=schema)
    source = expanded if isinstance(expanded, dict) else _clone_schema_value(schema)
    projected = _sanitize_tool_schema_node(
        source,
        strip_unsafe_keywords=strip_defaults,
        const_to_enum=True,
    )
    projected = _strip_schema_keys_recursive(projected, keys=set(_FLAT_PROJECTION_STRIPPED_KEYS))
    projected = _ensure_model_safe_property_types(projected)

    if projected.get("type") is None and isinstance(projected.get("properties"), dict):
        projected["type"] = "object"
    projected.setdefault("type", "object")
    projected.setdefault("properties", {})
    return projected


def _branch_union_schema_for_model(
    schema: dict[str, object],
    *,
    strip_defaults: bool,
    action_contract: dict[str, object] | None = None,
) -> dict[str, object]:
    normalized = _envelope_action_schema_for_model(
        schema,
        action_contract=action_contract,
        strip_defaults=strip_defaults,
    )
    if normalized is None and isinstance(schema.get("oneOf"), list):
        request_schema = _attach_referenced_definitions(
            {
                "type": "object",
                "description": "Object containing exactly one selected action branch and its action-specific fields.",
                "oneOf": _sanitize_tool_schema_node(
                    _clone_schema_value(schema.get("oneOf")),
                    strip_unsafe_keywords=strip_defaults,
                    const_to_enum=True,
                ),
            },
            schema,
        )
        normalized = {
            "type": "object",
            "properties": {_ACTION_UNION_REQUEST_ENVELOPE_NAME: request_schema},
            "required": [_ACTION_UNION_REQUEST_ENVELOPE_NAME],
            "additionalProperties": False,
        }
        request_defs = request_schema.pop("$defs", None)
        if isinstance(request_defs, dict) and request_defs:
            normalized["$defs"] = request_defs
    if normalized is None:
        normalized = _project_branch_properties_into_root(schema, preserve_combiners=False)
        normalized = _sanitize_tool_schema_node(
            normalized,
            strip_unsafe_keywords=strip_defaults,
            const_to_enum=True,
        )

    if normalized.get("type") is None and isinstance(normalized.get("properties"), dict):
        normalized["type"] = "object"
    normalized.setdefault("type", "object")
    normalized.setdefault("properties", {})
    return normalized


def project_tool_schema_for_callable(
    schema: dict[str, object] | None,
    *,
    preserve_combiners: bool = True,
    projection_mode: ToolSchemaProjectionMode | str | None = None,
    action_contract: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    Project a manifest input schema for local callable argument models.

    The default projection is the same flat schema used for model-facing tool
    definitions.  The legacy branch-union/request-envelope projection remains
    available only through explicit `projection_mode="branch_union"` opt-in.
    """
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    mode = normalize_tool_schema_projection_mode(projection_mode)
    if mode == TOOL_SCHEMA_PROJECTION_BRANCH_UNION:
        if infer_action_union_request_envelope_name(schema, action_contract=action_contract):
            return sanitize_tool_schema_for_model(
                schema,
                projection_mode=TOOL_SCHEMA_PROJECTION_BRANCH_UNION,
                action_contract=action_contract,
            )
        projected = _project_branch_properties_into_root(schema, preserve_combiners=preserve_combiners)
        return _sanitize_tool_schema_node(projected, strip_unsafe_keywords=True, const_to_enum=True)

    projected = sanitize_tool_schema_for_model(schema, projection_mode=TOOL_SCHEMA_PROJECTION_FLAT)
    if not preserve_combiners:
        projected = _strip_schema_keys_recursive(projected, keys=set(_TOP_LEVEL_SCHEMA_COMBINERS))
    return projected


def sanitize_tool_schema_for_model(
    schema: dict[str, object] | None,
    *,
    strip_defaults: bool = True,
    projection_mode: ToolSchemaProjectionMode | str | None = None,
    action_contract: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    Normalize tool input schema before sending it to model providers.

    Default `flat` mode is intentionally provider/model friendly without
    silently rewriting tool-authored schema combiners:
    - Keeps schema as JSON object root (fallback object when invalid)
    - Preserves `oneOf`/`anyOf`/`allOf` instead of merging or deleting them
    - Resolves local `$ref` values and removes definition blocks/reference keys
    - Strips provider-unsafe recursive annotation keys (`default`,
      `deprecated`, `not`) and KAIT-only schema extensions
    - Leaves action-specific required/unexpected validation to runtime handlers

    `projection_mode="branch_union"` preserves the request-envelope action-union
    shape as an explicit opt-in for fallback/debug/provider cases.
    """
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    mode = normalize_tool_schema_projection_mode(projection_mode)
    if mode == TOOL_SCHEMA_PROJECTION_BRANCH_UNION:
        return _branch_union_schema_for_model(
            schema,
            strip_defaults=strip_defaults,
            action_contract=action_contract,
        )
    return _flat_schema_for_model(schema, strip_defaults=strip_defaults)
