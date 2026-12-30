from __future__ import annotations

from typing import Any

from kait_os_main.utils.json_utils import clone_json_value


def resolve_schema_refs(
    schema: dict[str, Any] | None,
    *,
    root_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {}

    schema_root = root_schema if isinstance(root_schema, dict) else schema
    expanded = _expand_schema_refs(schema, root_schema=schema_root)
    return expanded if isinstance(expanded, dict) else {}


def _resolve_local_schema_ref(root_schema: dict[str, Any], ref: str) -> Any | None:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None

    cursor: Any = root_schema
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor.get(part)
    return clone_json_value(cursor)


def _expand_schema_refs(
    schema_node: Any,
    *,
    root_schema: dict[str, Any],
    ref_stack: tuple[str, ...] = (),
) -> Any:
    if isinstance(schema_node, list):
        return [
            _expand_schema_refs(item, root_schema=root_schema, ref_stack=ref_stack)
            for item in schema_node
        ]

    if not isinstance(schema_node, dict):
        return clone_json_value(schema_node)

    schema_ref = schema_node.get("$ref")
    if isinstance(schema_ref, str):
        resolved = _resolve_local_schema_ref(root_schema, schema_ref)
        if resolved is not None:
            if schema_ref not in ref_stack:
                resolved = _expand_schema_refs(
                    resolved,
                    root_schema=root_schema,
                    ref_stack=(*ref_stack, schema_ref),
                )

            sibling_items = {key: value for key, value in schema_node.items() if key != "$ref"}
            if sibling_items and isinstance(resolved, dict):
                expanded_siblings = _expand_schema_refs(
                    sibling_items,
                    root_schema=root_schema,
                    ref_stack=ref_stack,
                )
                if isinstance(expanded_siblings, dict):
                    merged = dict(resolved)
                    for key, value in expanded_siblings.items():
                        if key == "required" and isinstance(merged.get(key), list) and isinstance(value, list):
                            merged[key] = list(merged[key]) + [item for item in value if item not in merged[key]]
                            continue
                        if key in {"properties", "$defs", "definitions"} and isinstance(merged.get(key), dict) and isinstance(value, dict):
                            merged[key] = {**merged[key], **value}
                            continue
                        merged[key] = value
                    return merged
            return resolved

    return {
        key: _expand_schema_refs(value, root_schema=root_schema, ref_stack=ref_stack)
        for key, value in schema_node.items()
    }


__all__ = ["resolve_schema_refs"]
