from __future__ import annotations

from typing import Any

_TYPE_MAP = {
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
    "null": "STRING",
}


def _infer_json_type_from_value(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _format_type(type_value: str | None, *, uppercase: bool) -> str:
    if not isinstance(type_value, str):
        type_value = "string"
    normalized = type_value.lower()
    if uppercase:
        return _TYPE_MAP.get(normalized, "STRING")
    return normalized


def _schema_allows_null(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    schema_type = schema.get("type")
    if schema_type == "null":
        return True
    if isinstance(schema_type, list) and "null" in schema_type:
        return True
    enum_values = schema.get("enum")
    return isinstance(enum_values, list) and None in enum_values


def _first_non_null_schema(schemas: list[Any], defs: dict[str, Any], *, uppercase_types: bool, visited: set[str]) -> dict[str, Any]:
    nullable = any(_schema_allows_null(schema) for schema in schemas)
    for schema in schemas:
        if isinstance(schema, dict) and schema.get("type") == "null":
            continue
        converted = convert_json_schema_to_gemini_schema(
            schema,
            defs,
            uppercase_types=uppercase_types,
            _visited=visited,
        )
        if nullable:
            converted["nullable"] = True
        return converted
    return {"type": _format_type("string", uppercase=uppercase_types), "nullable": True}


def _schema_is_object_variant(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = next((item for item in schema_type if item != "null"), None)
    return schema_type == "object" or isinstance(schema.get("properties"), dict)


def _schema_variants_can_merge_as_object(schemas: list[Any]) -> bool:
    non_null = [
        schema
        for schema in schemas
        if not (isinstance(schema, dict) and schema.get("type") == "null")
    ]
    return len(non_null) > 1 and all(_schema_is_object_variant(schema) for schema in non_null)


def _as_enum_values(schema: dict[str, Any]) -> list[Any] | None:
    if isinstance(schema.get("enum"), list):
        return list(schema["enum"])
    if "const" in schema:
        return [schema["const"]]
    return None


def _merge_variant_property_schema(existing: Any, incoming: Any) -> Any:
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return existing

    merged = dict(existing)
    existing_enum = _as_enum_values(existing)
    incoming_enum = _as_enum_values(incoming)
    if existing_enum is not None or incoming_enum is not None:
        enum_values: list[Any] = []
        for value in (existing_enum or []) + (incoming_enum or []):
            if value not in enum_values:
                enum_values.append(value)
        if enum_values:
            merged.pop("const", None)
            merged["enum"] = enum_values

    existing_type = existing.get("type")
    incoming_type = incoming.get("type")
    if "type" not in merged and incoming_type is not None:
        merged["type"] = incoming_type
    elif existing_type is not None and incoming_type is not None and existing_type != incoming_type:
        merged["type"] = existing_type

    existing_props = existing.get("properties")
    incoming_props = incoming.get("properties")
    if isinstance(existing_props, dict) and isinstance(incoming_props, dict):
        properties = dict(existing_props)
        for name, prop_schema in incoming_props.items():
            if name in properties:
                properties[name] = _merge_variant_property_schema(properties[name], prop_schema)
            else:
                properties[name] = prop_schema
        merged["properties"] = properties

    if "description" not in merged and isinstance(incoming.get("description"), str):
        merged["description"] = incoming["description"]

    return merged


def _merge_object_variant_schemas(schemas: list[Any]) -> dict[str, Any]:
    non_null = [
        schema
        for schema in schemas
        if isinstance(schema, dict) and not (schema.get("type") == "null")
    ]
    merged: dict[str, Any] = {"type": "object", "properties": {}}
    required_sets: list[set[str]] = []
    property_order: list[str] = []
    additional_properties_values: list[Any] = []

    for schema in non_null:
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for name, prop_schema in properties.items():
                if name not in property_order:
                    property_order.append(name)
                if name in merged["properties"]:
                    merged["properties"][name] = _merge_variant_property_schema(
                        merged["properties"][name],
                        prop_schema,
                    )
                else:
                    merged["properties"][name] = prop_schema

        required = schema.get("required")
        if isinstance(required, list):
            required_sets.append({name for name in required if isinstance(name, str)})

        if "additionalProperties" in schema:
            additional_properties_values.append(schema["additionalProperties"])

    if required_sets:
        common_required = set.intersection(*required_sets) if required_sets else set()
        ordered_required = [name for name in property_order if name in common_required]
        if ordered_required:
            merged["required"] = ordered_required

    if additional_properties_values and all(value is False for value in additional_properties_values):
        merged["additionalProperties"] = False

    return merged


def convert_json_schema_to_gemini_schema(
    schema: Any,
    defs: dict[str, Any] | None = None,
    *,
    uppercase_types: bool = True,
    keep_empty_object: bool = False,
    _visited: set[str] | None = None,
) -> dict[str, Any]:
    """
    Convert JSON Schema to Gemini-compatible schema dict.

    - Simplifies anyOf/oneOf/allOf and resolves $ref
    - Normalizes types and enums
    - Avoids OBJECT with empty properties by converting to STRING (JSON string)
    """
    defs = defs or {}
    visited = _visited or set()

    if isinstance(schema, list):
        return _first_non_null_schema(schema, defs, uppercase_types=uppercase_types, visited=visited)

    if not isinstance(schema, dict):
        return {"type": _format_type("string", uppercase=uppercase_types)}

    if "anyOf" in schema and isinstance(schema.get("anyOf"), list):
        variants = schema["anyOf"]
        if _schema_variants_can_merge_as_object(variants):
            converted = convert_json_schema_to_gemini_schema(
                _merge_object_variant_schemas(variants),
                defs,
                uppercase_types=uppercase_types,
                _visited=visited,
            )
            if any(_schema_allows_null(variant) for variant in variants):
                converted["nullable"] = True
            return converted
        return _first_non_null_schema(variants, defs, uppercase_types=uppercase_types, visited=visited)

    if "oneOf" in schema and isinstance(schema.get("oneOf"), list):
        variants = schema["oneOf"]
        if _schema_variants_can_merge_as_object(variants):
            converted = convert_json_schema_to_gemini_schema(
                _merge_object_variant_schemas(variants),
                defs,
                uppercase_types=uppercase_types,
                _visited=visited,
            )
            if any(_schema_allows_null(variant) for variant in variants):
                converted["nullable"] = True
            return converted
        return _first_non_null_schema(variants, defs, uppercase_types=uppercase_types, visited=visited)

    if "allOf" in schema and isinstance(schema.get("allOf"), list):
        merged: dict[str, Any] = {}
        for item in schema["allOf"]:
            if isinstance(item, dict):
                merged.update(item)
        return convert_json_schema_to_gemini_schema(
            merged,
            defs,
            uppercase_types=uppercase_types,
            _visited=visited,
        )

    if "$ref" in schema:
        ref_path = schema.get("$ref")
        ref_name = ""
        if isinstance(ref_path, str):
            if ref_path.startswith("#/"):
                parts = ref_path.split("/")
                ref_name = parts[-1] if parts else ""
            else:
                ref_name = ref_path.split("/")[-1]

        if ref_name and ref_name in defs and ref_name not in visited:
            visited.add(ref_name)
            return convert_json_schema_to_gemini_schema(
                defs[ref_name],
                defs,
                uppercase_types=uppercase_types,
                _visited=visited,
            )

        # Fallback when reference cannot be resolved.
        return {
            "type": _format_type("object", uppercase=uppercase_types),
            "description": schema.get("description", f"Referenced type: {ref_name}"),
        }

    schema_type = schema.get("type")
    nullable = isinstance(schema_type, list) and "null" in schema_type
    enum_values = schema.get("enum")
    const_value = schema.get("const")
    if schema_type is None:
        if const_value is not None:
            schema_type = _infer_json_type_from_value(const_value)
        elif isinstance(enum_values, list) and enum_values:
            first_non_null = next((value for value in enum_values if value is not None), None)
            schema_type = _infer_json_type_from_value(first_non_null)
        else:
            schema_type = "string"
    if isinstance(schema_type, list):
        non_null_types = [t for t in schema_type if t is not None and t != "null"]
        schema_type = non_null_types[0] if non_null_types else "string"

    normalized_type = schema_type if isinstance(schema_type, str) else "string"
    result: dict[str, Any] = {"type": _format_type(normalized_type, uppercase=uppercase_types)}
    if nullable:
        result["nullable"] = True

    if "title" in schema:
        result["title"] = schema["title"]
    if "description" in schema:
        result["description"] = schema["description"]

    if const_value is not None and enum_values is None:
        enum_values = [const_value]

    if isinstance(enum_values, list):
        filtered_enum_values = [e for e in enum_values if e is not None]
        if filtered_enum_values:
            result["enum"] = filtered_enum_values

    if normalized_type == "string" and isinstance(schema.get("format"), str):
        result["format"] = schema["format"]

    if normalized_type in {"number", "integer"}:
        if schema.get("minimum") is not None:
            result["minimum"] = schema["minimum"]
        if schema.get("maximum") is not None:
            result["maximum"] = schema["maximum"]

    if normalized_type == "array":
        if "items" in schema:
            result["items"] = convert_json_schema_to_gemini_schema(
                schema["items"],
                defs,
                uppercase_types=uppercase_types,
                _visited=visited,
            )
        prefix_items = schema.get("prefixItems")
        if isinstance(prefix_items, list) and prefix_items:
            result["prefixItems"] = [
                convert_json_schema_to_gemini_schema(
                    item,
                    defs,
                    uppercase_types=uppercase_types,
                    _visited=visited,
                )
                for item in prefix_items
            ]
        if schema.get("minItems") is not None:
            result["minItems"] = schema["minItems"]
        if schema.get("maxItems") is not None:
            result["maxItems"] = schema["maxItems"]
    elif normalized_type == "object":
        properties = schema.get("properties", {})
        has_structured_object_shape = False
        if isinstance(properties, dict) and properties:
            has_structured_object_shape = True
            result["properties"] = {
                name: convert_json_schema_to_gemini_schema(
                    defn,
                    defs,
                    uppercase_types=uppercase_types,
                    keep_empty_object=keep_empty_object,
                    _visited=visited,
                )
                for name, defn in properties.items()
            }
            required = schema.get("required")
            if isinstance(required, list):
                filtered = [name for name in required if name in properties]
                if filtered:
                    result["required"] = filtered
        additional_properties = schema.get("additionalProperties")
        if isinstance(additional_properties, bool):
            has_structured_object_shape = True
            result["additionalProperties"] = additional_properties
        elif isinstance(additional_properties, dict):
            has_structured_object_shape = True
            result["additionalProperties"] = convert_json_schema_to_gemini_schema(
                additional_properties,
                defs,
                uppercase_types=uppercase_types,
                keep_empty_object=keep_empty_object,
                _visited=visited,
            )
        if not has_structured_object_shape:
            if keep_empty_object:
                # Keep object type and allow placeholder injection later if needed.
                result["description"] = result.get("description", "") + " (Empty object)"
            else:
                result["type"] = _format_type("string", uppercase=uppercase_types)
                result["description"] = result.get("description", "") + " (JSON string)"

    return result
