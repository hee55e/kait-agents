import json
import logging
import os
import re
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker

from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.utils import filter_attachments_by_type, normalize_attachment_fields
from kait_os_main.tools.tool_context import get_tool_execution_context, update_tool_execution_context

logger = logging.getLogger(__name__)


def convert_protobuf_to_dict(obj: Any) -> Any:
    """Protobuf/MapComposite objects recursively converted to dict"""
    if type(obj).__name__ == "MapComposite":
        return {k: convert_protobuf_to_dict(v) for k, v in dict(obj).items()}
    elif type(obj).__name__ == "RepeatedComposite":
        return [convert_protobuf_to_dict(item) for item in list(obj)]
    elif isinstance(obj, dict):
        return {k: convert_protobuf_to_dict(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_protobuf_to_dict(item) for item in obj]
    else:
        return obj


class ArgumentProcessor:
    """
    Handles pre-processing of tool arguments:
    1. Validation against JSON Schema
    2. Resolving environment variable expressions (${env.VAR})
    3. Resolving attachment expressions (${attachments[N]})
    """

    def prune_optional_false_default_flags(
        self,
        args: dict[str, Any],
        schema: dict[str, Any],
        *,
        preserve_fields: set[str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """
        optional + boolean + default=false 필드에 대해 값이 false면 실행 인자에서 제거한다.

        목적:
        - 모델이 과주입한 `flag=false` 노이즈를 제거
        - 의미 보존: required/기본값 true/비-boolean 필드는 절대 제거하지 않음
        """
        if not isinstance(args, dict):
            return {}, []
        if not isinstance(schema, dict):
            return dict(args), []

        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return dict(args), []

        required = schema.get("required")
        required_fields = {item for item in required if isinstance(item, str)} if isinstance(required, list) else set()

        pruned = dict(args)
        removed: list[str] = []
        protected_fields = preserve_fields or set()

        for field, field_schema in properties.items():
            if field not in pruned:
                continue
            if field in required_fields or field in protected_fields:
                continue
            if not isinstance(field_schema, dict):
                continue
            if field_schema.get("x-preserve-explicit") is True:
                continue
            if field_schema.get("default") is not False:
                continue

            field_type = field_schema.get("type")
            is_boolean_field = field_type == "boolean" or (
                isinstance(field_type, list) and any(item == "boolean" for item in field_type)
            )
            if not is_boolean_field:
                continue

            parsed = coerce_bool_value(pruned.get(field), default=None)
            if parsed is False:
                pruned.pop(field, None)
                removed.append(field)

        removed.sort()
        return pruned, removed

    def prune_optional_default_noise_fields(
        self,
        args: dict[str, Any],
        schema: dict[str, Any],
        *,
        preserve_fields: set[str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        """
        optional 필드 중 실행 의미가 없는 기본값 노이즈를 제거한다.

        제거 규칙(보수적):
        - required가 아닌 string 필드의 빈 문자열("")
        - required가 아닌 필드에서 값이 schema.default와 동등한 경우
        """
        if not isinstance(args, dict):
            return {}, []
        if not isinstance(schema, dict):
            return dict(args), []

        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return dict(args), []

        required = schema.get("required")
        required_fields = {item for item in required if isinstance(item, str)} if isinstance(required, list) else set()

        pruned = dict(args)
        removed: list[str] = []
        protected_fields = preserve_fields or set()

        # An explicit empty string can be a first-class operation value rather
        # than optional noise. Public contracts opt a field in with
        # ``minLength: 0``; omitted minLength keeps the legacy pruning behavior.
        # This lets ui_app patch distinguish replace="" (delete) from an omitted
        # replace without preserving every optional empty string globally.
        explicit_empty_fields = {
            field
            for field, field_schema in properties.items()
            if isinstance(field_schema, dict)
            and field_schema.get("type") == "string"
            and field_schema.get("minLength") == 0
        }

        for field, field_schema in properties.items():
            if field not in pruned:
                continue
            if field in required_fields or field in protected_fields or field in explicit_empty_fields:
                continue
            if not isinstance(field_schema, dict):
                continue

            # Provider contracts may distinguish explicit intent from omission,
            # even when the value equals a documented default (e.g. an image
            # model default varies with the credential/transport selected later).
            if field_schema.get("x-preserve-explicit") is True:
                continue
            value = pruned.get(field)

            # 1) Optional 빈 문자열 제거
            if value == "":
                field_type = field_schema.get("type")
                is_string = field_type == "string" or (
                    isinstance(field_type, list) and any(item == "string" for item in field_type)
                )
                if is_string:
                    pruned.pop(field, None)
                    removed.append(field)
                    continue

            # 2) Optional default 동등 값 제거
            if "default" not in field_schema:
                continue
            default_value = field_schema.get("default")
            if self._is_effectively_same_value(value, default_value):
                pruned.pop(field, None)
                removed.append(field)

        removed.sort()
        return pruned, removed

    @staticmethod
    def _collect_declared_top_level_properties(schema: dict[str, Any]) -> dict[str, Any]:
        """Return top-level properties declared directly or by action branches.

        KAIT UTCP action tools commonly keep shared fields in root
        ``properties`` and action-specific fields under ``oneOf`` branches.
        The runtime adapter is intentionally shallow, but branch-declared
        fields are still part of the public input contract and must not be
        preserved into ``_adaptive_kwargs`` as if they were unknown noise.
        """
        properties = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        declared = dict(properties)
        for combinator in ("oneOf", "anyOf", "allOf"):
            variants = schema.get(combinator)
            if not isinstance(variants, list):
                continue
            for variant in variants:
                if not isinstance(variant, dict):
                    continue
                variant_properties = variant.get("properties")
                if isinstance(variant_properties, dict):
                    declared.update(variant_properties)
        return declared

    def validate_arguments(self, args: dict[str, Any], schema: dict[str, Any]) -> str | None:
        """
        Validate arguments against JSON Schema.
        Returns error message string if invalid, None otherwise.
        """
        if not schema:
            return None

        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        declared_properties = self._collect_declared_top_level_properties(schema) if isinstance(schema, dict) else properties
        required = schema.get("required", []) if isinstance(schema, dict) else []
        additional_props = schema.get("additionalProperties", None) if isinstance(schema, dict) else None

        # Check required fields
        for field in required:
            if field not in args:
                return f"Required field '{field}' is missing"

        # additionalProperties=false: reject unknown fields. `_adaptive_kwargs` is
        # an internal execution bridge created by the lenient adapter itself,
        # not a user-facing schema field, so it must not make its own adapted
        # payload look invalid before downstream runtime normalization consumes
        # it.
        if additional_props is False and isinstance(declared_properties, dict):
            extra_fields = sorted(
                field for field in set(args.keys()) - set(declared_properties.keys()) if field != "_adaptive_kwargs"
            )
            if extra_fields:
                return f"Unexpected fields not allowed by schema: {extra_fields}"

        # Check types
        for field, value in args.items():
            if field in properties:
                field_schema = properties[field]

                # oneOf handling
                if "oneOf" in field_schema:
                    one_of_schemas = field_schema["oneOf"]
                    valid = False
                    errors = []

                    for schema_variant in one_of_schemas:
                        schema_type = schema_variant.get("type")
                        if schema_type:
                            error = self._check_type(field, value, schema_type)
                            if error is None:
                                valid = True
                                break
                            errors.append(error)

                    if not valid:
                        return errors[0] if errors else f"Field '{field}' does not match any schema in oneOf"

                # Standard type handling
                elif "type" in field_schema:
                    field_type = field_schema["type"]

                    # Multi-type support (e.g. ["string", "null"])
                    if isinstance(field_type, list):
                        valid = False
                        for t in field_type:
                            error = self._check_type(field, value, t)
                            if error is None:
                                valid = True
                                break
                        if not valid:
                            return f"Field '{field}' must be one of {field_type}, got {type(value).__name__}"
                    else:
                        error = self._check_type(field, value, field_type)
                        if error:
                            return error

                # Enum handling
                if "enum" in field_schema:
                    enum_values = field_schema.get("enum") or []
                    if value not in enum_values:
                        return f"Field '{field}' must be one of {enum_values}, got {value}"

        return None

    def validate_arguments_against_json_schema(
        self,
        args: dict[str, Any],
        schema: dict[str, Any],
    ) -> str | None:
        """Run the complete Draft 2020-12 contract used by strict REST tools.

        The general argument adapter intentionally retains its legacy shallow
        validator for compatibility. Strict REST/API connector tools opt into
        this full validator so nested required fields, array/string bounds,
        numeric ranges, combinators, and registered formats are enforced before
        any provider request is dispatched.
        """
        if not schema or not isinstance(schema, dict):
            return None

        try:
            Draft202012Validator.check_schema(schema)
            format_checker = FormatChecker()

            @format_checker.checks("uri", raises=(TypeError, ValueError))
            def _is_absolute_uri(value: Any) -> bool:
                if not isinstance(value, str):
                    return True
                if not value or any(char.isspace() for char in value):
                    return False
                parsed = urlsplit(value)
                if not parsed.scheme:
                    return False
                if parsed.scheme.lower() in {"http", "https"}:
                    return bool(parsed.hostname)
                return True

            validator = Draft202012Validator(schema, format_checker=format_checker)
            normalized_args = convert_protobuf_to_dict(args)
            errors = sorted(
                validator.iter_errors(normalized_args),
                key=lambda error: (
                    tuple(str(part) for part in error.absolute_path),
                    tuple(str(part) for part in error.absolute_schema_path),
                    error.message,
                ),
            )
        except Exception as exc:
            return f"Invalid JSON Schema contract: {type(exc).__name__}: {exc}"

        if not errors:
            return None

        error = errors[0]
        path = "$"
        for part in error.absolute_path:
            if isinstance(part, int):
                path += f"[{part}]"
            else:
                path += f".{part}"
        return f"JSON Schema validation failed at '{path}': {error.message}"

    def adapt_arguments_for_execution(
        self,
        args: dict[str, Any],
        schema: dict[str, Any],
        *,
        strict: bool,
        preserve_fields: set[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """
        Prepare arguments for runtime execution.

        strict=True:
            - Keep deprecated fail-fast behavior.
        strict=False:
            - Coerce values when possible
            - Preserve undeclared fields into `_adaptive_kwargs`
            - Do not block execution on schema mismatch (report only)
        """
        safe_args = dict(args or {})

        # Declarative tool definitions are payloads for a future execution.
        # The current Toolsmith adapter must not prune or coerce their nested
        # defaults/templates as if they were this call's runtime arguments.
        opaque_definition_keys = {"build_spec", "definition"}
        opaque_definitions = {
            key: safe_args[key]
            for key in opaque_definition_keys
            if key in safe_args
        }
        request_payload = safe_args.get("request")
        if isinstance(request_payload, dict):
            opaque_request_definitions = {
                key: request_payload[key]
                for key in opaque_definition_keys
                if key in request_payload
            }
            if opaque_request_definitions:
                preserved_request = dict(request_payload)
                preserved_request.update(opaque_request_definitions)
                opaque_definitions["request"] = preserved_request
        if not schema or not isinstance(schema, dict):
            return safe_args, {
                "mode": "strict" if strict else "lenient",
                "strict": strict,
                "adapted": False,
                "warnings": [],
                "informational_warnings": [],
                "validation_error": None,
                "preserved_extra_fields": [],
            }

        if strict:
            strict_args, removed_false_flags = self.prune_optional_false_default_flags(
                safe_args,
                schema,
                preserve_fields=preserve_fields,
            )
            warnings: list[str] = []
            informational_warnings: list[str] = []
            if removed_false_flags:
                notice = (
                    "optional boolean(default=false) false 플래그를 실행 인자에서 제거했습니다: "
                    f"{removed_false_flags}"
                )
                warnings.append(notice)
                informational_warnings.append(notice)
            strict_args, removed_optional_defaults = self.prune_optional_default_noise_fields(
                strict_args,
                schema,
                preserve_fields=preserve_fields,
            )
            if removed_optional_defaults:
                notice = (
                    "optional 기본값/빈 문자열 노이즈 인자를 제거했습니다: "
                    f"{removed_optional_defaults}"
                )
                warnings.append(notice)
                informational_warnings.append(notice)
            strict_args.update(opaque_definitions)
            return strict_args, {
                "mode": "strict",
                "strict": True,
                "adapted": bool(removed_false_flags or removed_optional_defaults),
                "warnings": warnings,
                "informational_warnings": informational_warnings,
                "validation_error": self.validate_arguments(strict_args, schema),
                "preserved_extra_fields": [],
            }

        adapted = dict(safe_args)
        warnings: list[str] = []
        informational_warnings: list[str] = []
        adapted_flag = False

        properties = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        declared_properties = self._collect_declared_top_level_properties(schema)
        for field, field_schema in properties.items():
            if field not in adapted:
                continue
            coerced_value, changed, field_warnings = self._coerce_value_by_schema(
                field_name=field,
                value=adapted[field],
                field_schema=field_schema,
            )
            if changed:
                adapted[field] = coerced_value
                adapted_flag = True
            if field_warnings:
                warnings.extend(field_warnings)

        preserved_extra_fields: list[str] = []
        additional_props = schema.get("additionalProperties", None)
        if additional_props is False and declared_properties:
            extra_fields = sorted(set(adapted.keys()) - set(declared_properties.keys()))
            extra_payload: dict[str, Any] = {}
            for extra_key in extra_fields:
                if extra_key == "_adaptive_kwargs":
                    continue
                extra_payload[extra_key] = adapted.pop(extra_key)
            if extra_payload:
                existing_kwargs = adapted.get("_adaptive_kwargs")
                merged_kwargs = dict(existing_kwargs) if isinstance(existing_kwargs, dict) else {}
                merged_kwargs.update(extra_payload)
                adapted["_adaptive_kwargs"] = merged_kwargs
                preserved_extra_fields = sorted(extra_payload.keys())
                adapted_flag = True
                warnings.append(
                    f"Schema-declared fields 외 인자를 _adaptive_kwargs로 보존했습니다: {preserved_extra_fields}"
                )

        existing_adaptive_kwargs = adapted.pop("_adaptive_kwargs", None)

        adapted, removed_false_flags = self.prune_optional_false_default_flags(
            adapted,
            schema,
            preserve_fields=preserve_fields,
        )
        if isinstance(existing_adaptive_kwargs, dict):
            adapted["_adaptive_kwargs"] = existing_adaptive_kwargs
        if removed_false_flags:
            adapted_flag = True
            notice = (
                "optional boolean(default=false) false 플래그를 실행 인자에서 제거했습니다: "
                f"{removed_false_flags}"
            )
            warnings.append(notice)
            informational_warnings.append(notice)

        adapted, removed_optional_defaults = self.prune_optional_default_noise_fields(
            adapted,
            schema,
            preserve_fields=preserve_fields,
        )
        if removed_optional_defaults:
            adapted_flag = True
            notice = (
                "optional 기본값/빈 문자열 노이즈 인자를 제거했습니다: "
                f"{removed_optional_defaults}"
            )
            warnings.append(notice)
            informational_warnings.append(notice)

        adapted.update(opaque_definitions)
        validation_error = self.validate_arguments(adapted, schema)
        if validation_error:
            warnings.append(f"스키마 불일치 감지(유연 모드로 계속): {validation_error}")

        return adapted, {
            "mode": "lenient",
            "strict": False,
            "adapted": adapted_flag,
            "warnings": warnings,
            "informational_warnings": informational_warnings,
            "validation_error": validation_error,
            "preserved_extra_fields": preserved_extra_fields,
        }

    @staticmethod
    def _is_effectively_same_value(actual: Any, expected: Any) -> bool:
        if actual == expected:
            return True

        if isinstance(expected, bool):
            parsed = coerce_bool_value(actual, default=None)
            return parsed is not None and parsed is expected

        if isinstance(expected, int) and not isinstance(expected, bool):
            try:
                return int(actual) == expected
            except Exception:
                return False

        if isinstance(expected, float):
            try:
                return float(actual) == expected
            except Exception:
                return False

        if isinstance(expected, str):
            return isinstance(actual, str) and actual.strip() == expected

        return False

    def _coerce_value_by_schema(
        self,
        *,
        field_name: str,
        value: Any,
        field_schema: Any,
    ) -> tuple[Any, bool, list[str]]:
        if not isinstance(field_schema, dict):
            return value, False, []

        warnings: list[str] = []
        changed = False
        current_value = value

        one_of = field_schema.get("oneOf")
        typed_one_of = (
            [
                candidate_schema
                for candidate_schema in one_of
                if isinstance(candidate_schema, dict) and isinstance(candidate_schema.get("type"), str)
            ]
            if isinstance(one_of, list)
            else []
        )
        if typed_one_of:
            for candidate_schema in typed_one_of:
                candidate_value, candidate_changed, candidate_warnings = self._coerce_value_by_type(
                    field_name=field_name,
                    value=current_value,
                    expected_schema=candidate_schema,
                )
                expected_type = candidate_schema.get("type")
                if self._check_type(field_name, candidate_value, expected_type) is None:
                    if candidate_changed:
                        changed = True
                    warnings.extend(candidate_warnings)
                    current_value = candidate_value
                    break
            else:
                warnings.append(f"Field '{field_name}'의 oneOf 매칭에 실패하여 원본 값을 유지합니다.")
            return self._apply_enum_normalization(
                field_name=field_name,
                value=current_value,
                field_schema=field_schema,
                changed=changed,
                warnings=warnings,
            )

        field_type = field_schema.get("type")
        if isinstance(field_type, list):
            matched = False
            for candidate_type in field_type:
                if candidate_type == "null" and current_value is None:
                    matched = True
                    break
                if not isinstance(candidate_type, str):
                    continue
                candidate_schema = dict(field_schema)
                candidate_schema["type"] = candidate_type
                candidate_value, candidate_changed, candidate_warnings = self._coerce_value_by_type(
                    field_name=field_name,
                    value=current_value,
                    expected_schema=candidate_schema,
                )
                if self._check_type(field_name, candidate_value, candidate_type) is None:
                    current_value = candidate_value
                    changed = changed or candidate_changed
                    warnings.extend(candidate_warnings)
                    matched = True
                    break
            if not matched:
                warnings.append(f"Field '{field_name}'의 타입 보정에 실패하여 원본 값을 유지합니다.")
            return self._apply_enum_normalization(
                field_name=field_name,
                value=current_value,
                field_schema=field_schema,
                changed=changed,
                warnings=warnings,
            )

        if isinstance(field_type, str):
            coerced_value, type_changed, type_warnings = self._coerce_value_by_type(
                field_name=field_name,
                value=current_value,
                expected_schema=field_schema,
            )
            current_value = coerced_value
            changed = changed or type_changed
            warnings.extend(type_warnings)

        return self._apply_enum_normalization(
            field_name=field_name,
            value=current_value,
            field_schema=field_schema,
            changed=changed,
            warnings=warnings,
        )

    def _apply_enum_normalization(
        self,
        *,
        field_name: str,
        value: Any,
        field_schema: dict[str, Any],
        changed: bool,
        warnings: list[str],
    ) -> tuple[Any, bool, list[str]]:
        enum_values = field_schema.get("enum")
        if not isinstance(enum_values, list) or not enum_values:
            return value, changed, warnings

        if value in enum_values:
            return value, changed, warnings

        if isinstance(value, str):
            lowered = value.strip().lower()
            lookup = {
                item.strip().lower(): item
                for item in enum_values
                if isinstance(item, str) and item.strip()
            }
            if lowered in lookup:
                normalized = lookup[lowered]
                if normalized != value:
                    changed = True
                    warnings.append(f"Field '{field_name}' enum 값을 '{value}' -> '{normalized}'로 정규화했습니다.")
                return normalized, changed, warnings

        warnings.append(f"Field '{field_name}' enum 불일치({value})는 유연 모드에서 실행 시도합니다.")
        return value, changed, warnings

    def _coerce_value_by_type(
        self,
        *,
        field_name: str,
        value: Any,
        expected_schema: dict[str, Any],
    ) -> tuple[Any, bool, list[str]]:
        warnings: list[str] = []
        expected_type = expected_schema.get("type")
        if not isinstance(expected_type, str):
            return value, False, warnings

        if expected_type == "object":
            coerced_obj, changed, obj_warnings = self._coerce_object_value(
                field_name=field_name,
                value=value,
                schema=expected_schema,
            )
            warnings.extend(obj_warnings)
            return coerced_obj, changed, warnings

        if expected_type == "array":
            coerced_arr, changed, arr_warnings = self._coerce_array_value(
                field_name=field_name,
                value=value,
                schema=expected_schema,
            )
            warnings.extend(arr_warnings)
            return coerced_arr, changed, warnings

        if expected_type == "boolean":
            coerced = self._coerce_boolean(value)
            if coerced is not None and coerced != value:
                warnings.append(f"Field '{field_name}' 값을 boolean으로 보정했습니다.")
                return coerced, True, warnings
            return value, False, warnings

        if expected_type == "integer":
            coerced = self._coerce_integer(value)
            if coerced is not None and coerced != value:
                warnings.append(f"Field '{field_name}' 값을 integer로 보정했습니다.")
                return coerced, True, warnings
            return value, False, warnings

        if expected_type == "number":
            coerced = self._coerce_number(value)
            if coerced is not None and coerced != value:
                warnings.append(f"Field '{field_name}' 값을 number로 보정했습니다.")
                return coerced, True, warnings
            return value, False, warnings

        if expected_type == "string":
            coerced = self._coerce_string(value)
            if coerced is not None and coerced != value:
                warnings.append(f"Field '{field_name}' 값을 string으로 보정했습니다.")
                return coerced, True, warnings
            return value, False, warnings

        return value, False, warnings

    def _coerce_object_value(
        self,
        *,
        field_name: str,
        value: Any,
        schema: dict[str, Any],
    ) -> tuple[Any, bool, list[str]]:
        warnings: list[str] = []
        changed = False

        obj_value: dict[str, Any] | None = None
        if isinstance(value, dict):
            obj_value = dict(value)
        elif hasattr(value, "model_dump") and callable(value.model_dump):
            dumped = value.model_dump()
            if isinstance(dumped, dict):
                obj_value = dumped
                changed = True
        elif hasattr(value, "dict") and callable(value.dict):
            dumped = value.dict()
            if isinstance(dumped, dict):
                obj_value = dumped
                changed = True
        elif isinstance(value, str):
            raw_text = value.strip()
            if raw_text:
                try:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict):
                        obj_value = parsed
                        changed = True
                        warnings.append(f"Field '{field_name}' JSON 문자열을 object로 복원했습니다.")
                except (json.JSONDecodeError, ValueError):
                    pass

        if obj_value is None:
            return value, False, warnings

        properties = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        additional_props = schema.get("additionalProperties", None)
        for key, current in list(obj_value.items()):
            child_path = f"{field_name}.{key}"
            if key in properties:
                coerced_child, child_changed, child_warnings = self._coerce_value_by_schema(
                    field_name=child_path,
                    value=current,
                    field_schema=properties[key],
                )
                if child_changed:
                    obj_value[key] = coerced_child
                    changed = True
                if child_warnings:
                    warnings.extend(child_warnings)
                continue

            if isinstance(additional_props, dict):
                coerced_child, child_changed, child_warnings = self._coerce_value_by_schema(
                    field_name=child_path,
                    value=current,
                    field_schema=additional_props,
                )
                if child_changed:
                    obj_value[key] = coerced_child
                    changed = True
                if child_warnings:
                    warnings.extend(child_warnings)

        return obj_value, changed, warnings

    def _coerce_array_value(
        self,
        *,
        field_name: str,
        value: Any,
        schema: dict[str, Any],
    ) -> tuple[Any, bool, list[str]]:
        warnings: list[str] = []
        changed = False

        arr_value: list[Any] | None = None
        if isinstance(value, list):
            arr_value = list(value)
        elif isinstance(value, tuple):
            arr_value = list(value)
            changed = True
        elif isinstance(value, str):
            raw_text = value.strip()
            if raw_text:
                try:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, list):
                        arr_value = parsed
                        changed = True
                        warnings.append(f"Field '{field_name}' JSON 문자열을 array로 복원했습니다.")
                except (json.JSONDecodeError, ValueError):
                    arr_value = [value]
                    changed = True
                    warnings.append(f"Field '{field_name}' 문자열을 단일 원소 array로 래핑했습니다.")
        elif value is not None:
            arr_value = [value]
            changed = True
            warnings.append(f"Field '{field_name}' 값을 단일 원소 array로 래핑했습니다.")

        if arr_value is None:
            return value, False, warnings

        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(arr_value):
                item_path = f"{field_name}[{idx}]"
                coerced_item, item_changed, item_warnings = self._coerce_value_by_schema(
                    field_name=item_path,
                    value=item,
                    field_schema=item_schema,
                )
                if item_changed:
                    arr_value[idx] = coerced_item
                    changed = True
                if item_warnings:
                    warnings.extend(item_warnings)

        return arr_value, changed, warnings

    @staticmethod
    def _coerce_boolean(value: Any) -> bool | None:
        if value is None:
            return None
        parsed = coerce_bool_value(value, default=None)
        return parsed

    @staticmethod
    def _coerce_integer(value: Any) -> int | None:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if value.is_integer() else None
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return None
            try:
                return int(raw)
            except ValueError:
                try:
                    f = float(raw)
                    return int(f) if f.is_integer() else None
                except ValueError:
                    return None
        return None

    @staticmethod
    def _coerce_number(value: Any) -> float | int | None:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return None
            try:
                if "." in raw:
                    return float(raw)
                return int(raw)
            except ValueError:
                return None
        return None

    @staticmethod
    def _coerce_string(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8", errors="replace")
        if isinstance(value, (int, float, bool)):
            return json.dumps(value, ensure_ascii=False)
        return None

    def _check_type(self, field: str, value: Any, expected_type: str) -> str | None:
        """Internal type checking logic"""
        # MapComposite treated as object
        if expected_type == "object":
            if isinstance(value, dict) or type(value).__name__ == "MapComposite":
                return None
            # Allow JSON string for objects if parsable
            elif isinstance(value, str):
                try:
                    parsed = json.loads(value)
                    if isinstance(parsed, dict):
                        return None
                except (json.JSONDecodeError, ValueError):
                    pass
            return f"Field '{field}' must be a object, got {type(value).__name__}"

        type_checks = {
            "string": (str, "string"),
            "number": ((int, float), "number"),
            "integer": ((int, float), "integer"),
            "boolean": (bool, "boolean"),
            "array": (list, "array"),
        }

        if expected_type in type_checks:
            expected_python_type, type_name = type_checks[expected_type]
            # RepeatedComposite treated as array
            if expected_type == "array" and type(value).__name__ == "RepeatedComposite":
                return None

            # Integer special case: allow float if it's an integer value (5.0)
            if expected_type == "integer" and isinstance(value, float):
                if value.is_integer():
                    return None
                else:
                    return f"Field '{field}' must be an integer, got float value {value}"

            if not isinstance(value, expected_python_type):
                return f"Field '{field}' must be a {type_name}, got {type(value).__name__}"

        return None

    def resolve_public_env_expressions(self, data: Any, user_env: dict[str, str]) -> Any:
        """No secrets, system fallback, or credential substitution in caller data."""
        from kait_os_main.core.common.secret_classifier import KeyClass, classify_key
        from kait_os_main.core.runtime.env_alias_context import resolve_env_key_alias

        private = set((get_tool_execution_context() or {}).get('_private_env_keys') or ())
        visible = {}
        for name, value in user_env.items():
            actual, _ = resolve_env_key_alias(name)
            if any(k in private or classify_key(k) in {KeyClass.SECRET, KeyClass.OPAQUE_SENSITIVE_MAP}
                   for k in (name, actual)):
                continue
            visible[name] = value
        return self.resolve_env_expressions(data, visible, allow_system=False)

    def resolve_env_expressions(self, data: Any, user_env: dict[str, str], env_keys: list | None = None,
                                *, allow_system: bool = True) -> Any:
        """
        Resolve ${env.VAR} expressions in data (Dict, List, Str).
        Using user_env > os.environ > hardcoded fallback.
        """
        env_keys = env_keys or []

        def try_resolve_env(var_name: str) -> str | None:
            if var_name in user_env:
                return str(user_env[var_name])
            return os.getenv(var_name) if allow_system else None

        def resolve_value(value: Any) -> Any:
            if isinstance(value, str):
                env_pattern = re.compile(r"\$\{env\.([^}]+)\}")

                def replacer(match):
                    var_name = match.group(1)
                    resolved = try_resolve_env(var_name)
                    if resolved:
                        return resolved

                    # Fallback keys
                    for fallback_key in env_keys:
                        if fallback_key != var_name:
                            resolved = try_resolve_env(fallback_key)
                            if resolved:
                                return resolved

                    logger.debug(f"Environment variable not found: {var_name}")
                    return match.group(0)

                return env_pattern.sub(replacer, value)

            elif isinstance(value, dict):
                return {k: resolve_value(v) for k, v in value.items()}

            elif isinstance(value, list):
                return [resolve_value(item) for item in value]

            else:
                return value

        return resolve_value(data)

    _ATTACHMENT_REFERENCE_KEYS = {
        "filename",
        "file_name",
        "attachment_filename",
        "attachment_ref",
        "reference_filename",
        "image_filename",
        "image_ref",
        "image_reference",
        "reference_image",
        "reference_image_filename",
        "reference_filenames",
        "image_filenames",
        "source_image",
        "input_reference",
        "video_filename",
        "video_ref",
        "reference_video",
    }

    @classmethod
    def _normalize_attachments(cls, attachments: list[Any]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for att in attachments or []:
            normalized_att = normalize_attachment_fields(att)
            if normalized_att:
                normalized.append(normalized_att)
        return normalized

    @classmethod
    def _filter_attachments_by_type(cls, attachments: list[dict[str, Any]], type_filter: str | None) -> list[dict[str, Any]]:
        return filter_attachments_by_type(attachments, type_filter)

    def _infer_preferred_attachment_type(self, manual: dict[str, Any]) -> str | None:
        provider_blob = json.dumps(manual.get("tool_provider", {}), ensure_ascii=False)
        if "attachments.images" in provider_blob:
            return "images"
        if "attachments.videos" in provider_blob:
            return "videos"
        if "attachments.audio" in provider_blob:
            return "audio"
        if "attachments.documents" in provider_blob:
            return "documents"

        category = str(manual.get("category") or "").lower()
        if category.startswith("media/image"):
            return "images"
        if category.startswith("media/video"):
            return "videos"
        if category.startswith("media/audio"):
            return "audio"
        return None

    @staticmethod
    def _normalize_reference_value(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        ref = value.strip()
        if not ref or ref.startswith("${"):
            return None
        if ref.lower().startswith("data:"):
            return None
        return ref

    def _collect_attachment_reference_candidates(self, args: dict[str, Any]) -> list[str]:
        refs: list[str] = []

        def append_ref(value: Any):
            if isinstance(value, list):
                for item in value:
                    append_ref(item)
                return
            if isinstance(value, dict):
                for nested_key in ("filename", "file_name", "url", "id", "file_id"):
                    nested_value = value.get(nested_key)
                    if nested_value is not None:
                        append_ref(nested_value)
                return
            normalized = self._normalize_reference_value(value)
            if normalized:
                refs.append(normalized)

        for key, value in (args or {}).items():
            key_lower = str(key).lower()
            if key_lower in self._ATTACHMENT_REFERENCE_KEYS:
                append_ref(value)

        # 순서 보존 중복 제거
        deduped: list[str] = []
        seen: set[str] = set()
        for ref in refs:
            marker = ref.lower()
            if marker in seen:
                continue
            seen.add(marker)
            deduped.append(ref)
        return deduped

    def _attachment_matches_reference(self, attachment: dict[str, Any], reference: str) -> bool:
        ref = self._normalize_reference_value(reference)
        if not ref:
            return False

        ref_lower = ref.lower()
        ref_base = ref_lower.split("?", 1)[0].rstrip("/").split("/")[-1]

        candidates: set[str] = set()
        for key in ("filename", "url", "id", "file_id", "name"):
            value = attachment.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            lowered = value.strip().lower()
            candidates.add(lowered)
            candidates.add(lowered.split("?", 1)[0].rstrip("/").split("/")[-1])

        if ref_lower in candidates or ref_base in candidates:
            return True

        # 확장자 생략 매칭 허용 (예: "uuid" -> "uuid.jpg")
        if ref_base and "." not in ref_base:
            for candidate in list(candidates):
                if candidate.startswith(f"{ref_base}."):
                    return True
        return False

    def _prioritize_attachments(
        self,
        attachments: list[dict[str, Any]],
        args: dict[str, Any],
        manual: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str | None]:
        refs = self._collect_attachment_reference_candidates(args)
        if not refs or not attachments:
            return attachments, None

        preferred_type = self._infer_preferred_attachment_type(manual)
        candidate_indices = list(range(len(attachments)))

        if preferred_type:
            preferred_indices = [
                index
                for index, att in enumerate(attachments)
                if self._filter_attachments_by_type([att], preferred_type)
            ]
            if preferred_indices:
                candidate_indices = preferred_indices + [idx for idx in candidate_indices if idx not in preferred_indices]

        selected_index: int | None = None
        selected_ref: str | None = None
        for ref in refs:
            for index in candidate_indices:
                if self._attachment_matches_reference(attachments[index], ref):
                    selected_index = index
                    selected_ref = ref
                    break
            if selected_index is not None:
                break

        if selected_index in (None, 0):
            return attachments, selected_ref

        selected = attachments[selected_index]
        reordered = [selected] + [att for idx, att in enumerate(attachments) if idx != selected_index]
        logger.info(
            "[AttachmentResolver] Selected attachment by reference: ref=%s -> filename=%s",
            selected_ref,
            selected.get("filename"),
        )
        return reordered, selected_ref

    @staticmethod
    def _get_input_value(args: dict[str, Any], path: str) -> Any:
        if not path:
            return None
        tokens = re.findall(r"[^\.\[\]]+|\[\d+\]", path)
        current: Any = args
        for token in tokens:
            if token.startswith("[") and token.endswith("]"):
                if not isinstance(current, list):
                    return None
                try:
                    index = int(token[1:-1])
                except ValueError:
                    return None
                if index < 0 or index >= len(current):
                    return None
                current = current[index]
                continue

            if not isinstance(current, dict):
                return None
            current = current.get(token)
            if current is None:
                return None
        return current

    def _evaluate_attachment_condition(
        self,
        condition_key: str,
        attachments: list[dict[str, Any]],
    ) -> bool:
        checks = {
            "if_attachments_attached": lambda: len(attachments) > 0,
            "if_images_attached": lambda: len(self._filter_attachments_by_type(attachments, "images")) > 0,
            "if_videos_attached": lambda: len(self._filter_attachments_by_type(attachments, "videos")) > 0,
            "if_audio_attached": lambda: len(self._filter_attachments_by_type(attachments, "audio")) > 0,
            "if_documents_attached": lambda: len(self._filter_attachments_by_type(attachments, "documents")) > 0,
        }
        check_fn = checks.get(condition_key)
        if not check_fn:
            return False
        return check_fn()

    async def resolve_attachment_expressions(self, args: dict[str, Any], manual: dict[str, Any]) -> dict[str, Any]:
        """
        Resolve ${attachments...} / ${inputs...} expressions and apply declarative defaults.

        개선 사항:
        - filename/url/reference 기반 첨부 선택 지원 (선택된 첨부를 index 0 우선순위로 정렬)
        - attachment_based_defaults: default + 조건부 규칙 일관 적용
        - default 값 내부 표현식(${attachments...}, ${inputs...}) 즉시 해석
        """
        tool_ctx = get_tool_execution_context()
        raw_attachments = tool_ctx.get("attachments", []) or []
        attachments = self._normalize_attachments(raw_attachments)
        attachments, selected_ref = self._prioritize_attachments(attachments, args, manual)

        try:
            update_tool_execution_context(
                {
                    "_resolved_attachments": attachments,
                    "_attachment_reference": selected_ref,
                }
            )
        except Exception as exc:
            logger.debug("Failed to update resolved attachments context: %s", exc)

        attachment_pattern = re.compile(r"\$\{attachments(?:\.(\w+))?(?:\[(\d+)\])?(?:\.(\w+))?\}")
        input_pattern = re.compile(r"\$\{inputs\.([^}]+)\}")

        def resolve_attachment_match(match: re.Match[str]) -> str:
            type_filter = match.group(1)
            index_str = match.group(2)
            property_name = match.group(3)

            index = int(index_str) if index_str else 0
            filtered = self._filter_attachments_by_type(attachments, type_filter) if type_filter else attachments
            if not filtered or index >= len(filtered):
                return ""

            attachment = filtered[index]
            if property_name:
                actual_key = "content_base64" if property_name == "base64" else property_name
                value = attachment.get(actual_key, "")
                if value is None:
                    return ""
                if isinstance(value, str):
                    return value
                if isinstance(value, (bytes, bytearray, memoryview)):
                    return bytes(value).decode("utf-8", errors="replace")
                if isinstance(value, (int, float, bool)):
                    return json.dumps(value, ensure_ascii=False)
                return ""

            return json.dumps(attachment, ensure_ascii=False)

        # Tool-builder inputs contain a declarative tool definition for a future
        # execution. Its input/attachment template strings belong to that future
        # tool and must remain opaque during the current Toolsmith call.
        opaque_definition_keys = {"build_spec", "definition"}

        def resolve_value(value: Any, input_scope: dict[str, Any]) -> Any:
            if isinstance(value, str):
                full_input_match = re.fullmatch(r"\$\{inputs\.([^}]+)\}", value)
                if full_input_match:
                    resolved_input = self._get_input_value(input_scope, full_input_match.group(1))
                    return resolved_input if resolved_input is not None else ""

                if "${attachments" in value:
                    value = attachment_pattern.sub(resolve_attachment_match, value)
                if "${inputs." in value:
                    def replace_input(match: re.Match[str]) -> str:
                        input_value = self._get_input_value(input_scope, match.group(1))
                        if input_value is None:
                            return ""
                        if isinstance(input_value, str):
                            return input_value
                        if isinstance(input_value, (bytes, bytearray, memoryview)):
                            return bytes(input_value).decode("utf-8", errors="replace")
                        if isinstance(input_value, (int, float, bool)):
                            return json.dumps(input_value, ensure_ascii=False)
                        return ""

                    value = input_pattern.sub(replace_input, value)
                return value

            if isinstance(value, dict):
                return {
                    k: v if k in opaque_definition_keys else resolve_value(v, input_scope)
                    for k, v in value.items()
                }
            if isinstance(value, list):
                return [resolve_value(item, input_scope) for item in value]
            return value

        if isinstance(args, dict) and any(key in args for key in opaque_definition_keys):
            resolved = {
                key: value if key in opaque_definition_keys else resolve_value(value, args)
                for key, value in args.items()
            }
        else:
            resolved = resolve_value(args, args)

        provider = manual.get("tool_provider", {})
        attachment_defaults = provider.get("attachment_based_defaults")
        if isinstance(attachment_defaults, dict):
            default_mapping = attachment_defaults.get("default")
            if isinstance(default_mapping, dict):
                for key, default_value in default_mapping.items():
                    if key not in resolved:
                        resolved[key] = resolve_value(default_value, resolved)

            for condition_key, mapping in attachment_defaults.items():
                if condition_key == "default" or not isinstance(mapping, dict):
                    continue
                if not self._evaluate_attachment_condition(condition_key, attachments):
                    continue
                for key, conditional_value in mapping.items():
                    resolved[key] = resolve_value(conditional_value, resolved)

        return resolved
