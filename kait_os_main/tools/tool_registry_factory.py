from __future__ import annotations

import keyword
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field, create_model
from kait_os_main.core.llm_direct.utils import (
    infer_action_union_request_envelope_name,
    project_tool_schema_for_callable,
)
from kait_os_main.tools.processing.schema_utils import resolve_schema_refs
from kait_os_main.utils.json_utils import clone_json_value


_BASEMODEL_RESERVED_NAMES = set(dir(BaseModel))


def _normalize_field_name(
    original_key: str,
    used_names: set[str],
) -> str:
    """
    Convert arbitrary JSON schema property names into safe internal Pydantic field names.

    External API/schema names stay unchanged via `alias`.
    """
    candidate = re.sub(r"\W", "_", original_key)
    if not candidate:
        candidate = "field"
    if candidate[0].isdigit():
        candidate = f"field_{candidate}"
    if keyword.iskeyword(candidate):
        candidate = f"{candidate}_"
    if candidate.startswith("__"):
        candidate = f"field{candidate}"

    if candidate in _BASEMODEL_RESERVED_NAMES or candidate in used_names:
        base = f"{candidate}_"
        candidate = base
        suffix = 2
        while candidate in _BASEMODEL_RESERVED_NAMES or candidate in used_names:
            candidate = f"{base}{suffix}"
            suffix += 1

    return candidate


@dataclass
class StructuredTool:
    """KAIT 자체 도구 구조 구현 (DirectLLM 호환)"""

    name: str
    description: str
    args_schema: type | None = None
    # LLM 바인딩 시 action별 계약(oneOf 등)을 보존하기 위한 원본 JSON Schema
    raw_schema: dict[str, Any] | None = None
    func: Callable | None = None
    coroutine: Callable | None = None

    async def ainvoke(self, input_dict: dict[str, Any]) -> Any:
        """비동기 도구 실행"""
        if self.coroutine:
            return await self.coroutine(**input_dict)
        if self.func:
            return self.func(**input_dict)
        raise ValueError(f"Tool {self.name} has no execution method")

    def invoke(self, input_dict: dict[str, Any]) -> Any:
        """동기 도구 실행"""
        if self.func:
            return self.func(**input_dict)
        raise ValueError(f"Tool {self.name} has no sync execution method")


def _generic_array_type() -> type:
    return list[dict[str, Any] | str | float | int | bool | None]


def _primitive_py_type(field_type: str | None) -> type:
    return {
        "string": str,
        "number": float,
        "integer": int,
        "boolean": bool,
        "array": _generic_array_type(),
    }.get(field_type, str)


def _enum_type(spec: dict[str, Any]) -> type | None:
    if "const" in spec:
        const_value = spec.get("const")
        if const_value is None:
            return type(None)
        return Literal[const_value]

    enum_values = spec.get("enum")
    if not enum_values:
        return None

    valid_values = [v for v in enum_values if v is not None]
    if not valid_values:
        return None

    literal_type = Literal[tuple(valid_values)]
    if None in enum_values:
        return Optional[literal_type]
    return literal_type


def _union_type(
    model_name: str,
    key: str,
    spec: dict[str, Any],
    field_types: list[str],
    *,
    root_schema: dict[str, Any],
) -> type:
    """Build a typed Union from JSON-schema type array while preserving object/array details."""
    union_types: list[type] = []
    for idx, field_type in enumerate(field_types):
        if field_type == "object":
            properties = spec.get("properties")
            if isinstance(properties, dict):
                object_model = _create_dynamic_model(
                    f"{model_name}_{key}_ObjectOption{idx}",
                    {
                        "type": "object",
                        "properties": properties,
                        "required": spec.get("required", []),
                        "additionalProperties": spec.get("additionalProperties", True),
                    },
                    root_schema=root_schema,
                )
                union_types.append(object_model)
            else:
                union_types.append(dict[str, Any])
        elif field_type == "array":
            items_spec = spec.get("items")
            if isinstance(items_spec, dict):
                union_types.append(_array_item_type(model_name, key, items_spec, root_schema=root_schema))
            else:
                # Untyped array (items omitted) should still emit valid OpenAI schema items.type.
                union_types.append(_generic_array_type())
        elif field_type == "null":
            union_types.append(type(None))
        else:
            union_types.append(_primitive_py_type(field_type))

    if len(union_types) == 1:
        return union_types[0]
    return Union[tuple(union_types)]


def _schema_variant_type(
    model_name: str,
    key: str,
    variant: dict[str, Any],
    *,
    root_schema: dict[str, Any],
    index: int,
) -> type:
    resolved_variant = resolve_schema_refs(variant, root_schema=root_schema)
    enum_type = _enum_type(resolved_variant)
    if enum_type is not None:
        return enum_type

    variant_type = resolved_variant.get("type")
    if isinstance(variant_type, list):
        return _union_type(
            f"{model_name}_{key}_Choice{index}",
            "Value",
            resolved_variant,
            variant_type,
            root_schema=root_schema,
        )
    if variant_type == "object" or isinstance(resolved_variant.get("properties"), dict):
        return _create_dynamic_model(
            f"{model_name}_{key}_Choice{index}",
            resolved_variant,
            root_schema=root_schema,
        )
    if variant_type == "array":
        items_spec = resolved_variant.get("items")
        if isinstance(items_spec, dict):
            return _array_item_type(
                f"{model_name}_{key}_Choice{index}",
                "Item",
                items_spec,
                root_schema=root_schema,
            )
        return _generic_array_type()
    if variant_type == "null":
        return type(None)
    return _primitive_py_type(variant_type)


def _combiner_type(
    model_name: str,
    key: str,
    spec: dict[str, Any],
    *,
    root_schema: dict[str, Any],
) -> type | None:
    variants = spec.get("oneOf")
    if not isinstance(variants, list) or not variants:
        variants = spec.get("anyOf")
    if not isinstance(variants, list) or not variants:
        return None

    variant_types: list[type] = []
    for idx, variant in enumerate(variants):
        if isinstance(variant, dict):
            variant_types.append(
                _schema_variant_type(
                    model_name,
                    key,
                    variant,
                    root_schema=root_schema,
                    index=idx,
                )
            )
    if not variant_types:
        return None
    if len(variant_types) == 1:
        return variant_types[0]
    return Union[tuple(variant_types)]


def _array_item_type(
    model_name: str,
    key: str,
    items_spec: dict[str, Any],
    *,
    root_schema: dict[str, Any],
) -> type:
    resolved_items_spec = resolve_schema_refs(items_spec, root_schema=root_schema)

    item_type = resolved_items_spec.get("type")
    if isinstance(item_type, list):
        return list[
            _union_type(
                f"{model_name}_{key}",
                "Item",
                resolved_items_spec,
                item_type,
                root_schema=root_schema,
            )
        ]
    if item_type == "object":
        item_model = _create_dynamic_model(
            f"{model_name}_{key}_Item",
            resolved_items_spec,
            root_schema=root_schema,
        )
        return list[item_model]
    if item_type == "array":
        nested_items = resolved_items_spec.get("items")
        if isinstance(nested_items, dict):
            nested_type = _array_item_type(
                model_name,
                f"{key}_Item",
                nested_items,
                root_schema=root_schema,
            )
            item_arg = getattr(nested_type, "__args__", None)
            if isinstance(item_arg, tuple) and item_arg:
                return list[list[item_arg[0]]]
        return list[list[dict[str, Any] | str | float | int | bool | None]]
    return list[_primitive_py_type(item_type)]


def _resolve_field_type(
    model_name: str,
    key: str,
    spec: dict[str, Any],
    *,
    root_schema: dict[str, Any],
) -> type:
    resolved_spec = resolve_schema_refs(spec, root_schema=root_schema)
    combiner_type = _combiner_type(model_name, key, resolved_spec, root_schema=root_schema)
    if combiner_type is not None:
        return combiner_type

    enum_type = _enum_type(resolved_spec)
    if enum_type is not None:
        return enum_type

    field_type = resolved_spec.get("type")
    if isinstance(field_type, list):
        return _union_type(model_name, key, resolved_spec, field_type, root_schema=root_schema)
    if field_type == "object":
        properties = resolved_spec.get("properties")
        additional_properties = resolved_spec.get("additionalProperties")
        is_open_object = "additionalProperties" not in resolved_spec or additional_properties is True
        if (properties is None or properties == {}) and is_open_object:
            return dict[str, Any]
        return _create_dynamic_model(f"{model_name}_{key}", resolved_spec, root_schema=root_schema)
    if field_type == "array" and "items" in resolved_spec:
        return _array_item_type(model_name, key, resolved_spec["items"], root_schema=root_schema)
    if field_type == "array":
        return _generic_array_type()
    if field_type == "null":
        return type(None)
    return _primitive_py_type(field_type)


def _create_dynamic_model(
    model_name: str,
    schema: dict[str, Any],
    *,
    root_schema: dict[str, Any] | None = None,
) -> type:
    """Recursively creates a Pydantic model from a JSON schema."""
    schema_root = root_schema if isinstance(root_schema, dict) else schema
    resolved_schema = resolve_schema_refs(schema, root_schema=schema_root)
    props = resolved_schema.get("properties", {})
    required = set(resolved_schema.get("required", []))
    pyd_fields: dict[str, tuple[type, Any]] = {}
    used_field_names: set[str] = set()

    for key, spec in props.items():
        py_type = _resolve_field_type(model_name, key, spec, root_schema=schema_root)
        default = ... if key in required else spec.get("default")
        internal_key = _normalize_field_name(key, used_field_names)
        used_field_names.add(internal_key)

        field_kwargs: dict[str, Any] = {"description": spec.get("description", "")}
        if internal_key != key:
            field_kwargs["alias"] = key
        pyd_fields[internal_key] = (py_type, Field(default, **field_kwargs))

    try:
        from pydantic import ConfigDict

        config_kwargs: dict[str, Any] = {"populate_by_name": True}
        if resolved_schema.get("additionalProperties") is False:
            config_kwargs["extra"] = "forbid"
        model_config = ConfigDict(**config_kwargs)
    except ImportError:

        class CustomConfig:
            allow_population_by_field_name = True
            if resolved_schema.get("additionalProperties") is False:
                extra = "forbid"

        model_config = CustomConfig
    if not pyd_fields:
        return create_model(model_name, __config__=model_config)
    return create_model(model_name, __config__=model_config, **pyd_fields)


def _build_tool_description(name: str, manual: dict[str, Any], inputs_schema: dict[str, Any]) -> str:
    base_description = manual.get("description", f"UTCP tool: {name}")
    metadata = manual.get("metadata") if isinstance(manual.get("metadata"), dict) else {}
    if infer_action_union_request_envelope_name(
        manual.get("inputs"),
        action_contract=metadata.get("action_contract"),
    ):
        return base_description

    required_params_set = set(inputs_schema.get("required", []))
    if not required_params_set:
        return f"{base_description}\nRequired parameters: none (empty args call allowed)"

    required_params_info: list[str] = []
    properties = inputs_schema.get("properties", {})
    for param in required_params_set:
        param_info = properties.get(param, {})
        param_desc = param_info.get("description", "")
        param_type = param_info.get("type", "string")
        if param_desc:
            required_params_info.append(f"{param} ({param_type}): {param_desc}")
        else:
            required_params_info.append(f"{param} ({param_type})")
    return f"{base_description}\nRequired parameters: {', '.join(required_params_info)}"


def create_tool_from_manual(
    name: str,
    manual: dict[str, Any],
    *,
    schema_projection_mode: Any = None,
) -> StructuredTool:
    """Create a UTCP StructuredTool from manual definition."""
    from kait_os_main.services.tools.tool_executor_service import ToolExecutorService

    inputs_schema = manual.get("inputs") or manual.get("parameters", {})
    callable_schema = project_tool_schema_for_callable(
        inputs_schema,
        projection_mode=schema_projection_mode,
        action_contract=(manual.get("metadata") or {}).get("action_contract") if isinstance(manual.get("metadata"), dict) else None,
    )
    args_model = _create_dynamic_model(f"{name}_Args", callable_schema)

    async def execute_tool(**kwargs):
        executor = ToolExecutorService()
        return await executor.execute(manual, kwargs)

    description = _build_tool_description(name, manual, callable_schema)
    return StructuredTool(
        name=name,
        description=description,
        args_schema=args_model,
        raw_schema=clone_json_value(inputs_schema) if isinstance(inputs_schema, dict) else None,
        coroutine=execute_tool,
    )
