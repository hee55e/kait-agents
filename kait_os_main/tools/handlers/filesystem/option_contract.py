"""Manifest-owned validation for filesystem public options."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .validation_errors import validation_error_payload


OptionGroupContract = dict[str, dict[str, dict[str, Any]]]


def build_option_group_contract(options_props: Mapping[str, Any]) -> OptionGroupContract:
    """Extract canonical options.* group constraints from a resolved manifest schema."""

    contract: OptionGroupContract = {}
    for group_name, group_schema in options_props.items():
        if not isinstance(group_name, str) or not isinstance(group_schema, Mapping):
            continue
        group_props = group_schema.get("properties")
        if not isinstance(group_props, Mapping):
            contract[group_name] = {}
            continue
        contract[group_name] = {
            str(field_name): dict(field_schema)
            for field_name, field_schema in group_props.items()
            if isinstance(field_schema, Mapping)
        }
    return contract


def option_group_names(option_groups: OptionGroupContract) -> frozenset[str]:
    return frozenset(option_groups.keys())


def option_group_keys(option_groups: OptionGroupContract, group_name: str) -> frozenset[str]:
    return frozenset(option_groups.get(group_name, {}).keys())


def validate_canonical_options_contract(
    *,
    params: dict[str, Any],
    action: str,
    tool_name: str,
    option_groups: OptionGroupContract,
) -> dict[str, Any] | None:
    """Validate the public options envelope against the manifest-derived contract."""

    if "options" not in params:
        return None

    options = params.get("options")
    if not isinstance(options, dict):
        return validation_error_payload(
            message=f"{tool_name} options must be an object.",
            detail={
                "field": "options",
                "action": action,
                "expected_type": "object",
            },
        )

    allowed_groups = option_group_names(option_groups)
    unexpected_groups = sorted(key for key in options.keys() if key not in allowed_groups)
    if unexpected_groups:
        meta_like_groups = [
            group
            for group in unexpected_groups
            if group in {"reason", "purpose", "intent", "note", "notes", "comment", "comments"}
        ]
        hint = None
        if meta_like_groups:
            hint = (
                "Do not put call rationale or notes inside tool options. Keep rationale in the "
                "conversation/plan, and use only canonical options groups here."
            )
        return validation_error_payload(
            message=(
                f"Action '{action}' only accepts canonical options groups: "
                f"{', '.join(sorted(allowed_groups)) or '(none)'}. "
                f"Unexpected options group(s): {', '.join(unexpected_groups)}."
            ),
            detail={
                "field": "options",
                "action": action,
                "unexpected_groups": unexpected_groups,
                "allowed_groups": sorted(allowed_groups),
                "meta_like_groups": meta_like_groups,
            },
            hint=hint,
        )

    for group_name in sorted(allowed_groups):
        if group_name not in options:
            continue
        group_value = options.get(group_name)
        if not isinstance(group_value, dict):
            return validation_error_payload(
                message=f"{tool_name} options.{group_name} must be an object.",
                detail={
                    "field": f"options.{group_name}",
                    "action": action,
                    "expected_type": "object",
                },
            )

        allowed_keys = option_group_keys(option_groups, group_name)
        unexpected_keys = sorted(key for key in group_value.keys() if key not in allowed_keys)
        if unexpected_keys:
            return validation_error_payload(
                message=(
                    f"Action '{action}' only accepts options.{group_name} fields: "
                    f"{', '.join(sorted(allowed_keys)) or '(none)'}. "
                    f"Unexpected option field(s): {', '.join(unexpected_keys)}."
                ),
                detail={
                    "field": f"options.{group_name}",
                    "action": action,
                    "unexpected_fields": unexpected_keys,
                    "allowed_fields": sorted(allowed_keys),
                },
            )

        for key, value in group_value.items():
            error = _validate_option_value(
                action=action,
                field=f"options.{group_name}.{key}",
                value=value,
                schema=option_groups[group_name][key],
            )
            if error is not None:
                return error

    return None


def _validate_option_value(
    *,
    action: str,
    field: str,
    value: Any,
    schema: Mapping[str, Any],
) -> dict[str, Any] | None:
    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        expected_types = tuple(str(item) for item in expected_type)
    elif isinstance(expected_type, str):
        expected_types = (expected_type,)
    else:
        expected_types = ()

    if expected_types and not _matches_json_schema_type(value, expected_types):
        return validation_error_payload(
            message=f"Action '{action}' requires {field} to be {', '.join(expected_types)}.",
            detail={
                "field": field,
                "action": action,
                "provided": value,
                "expected_type": list(expected_types) if len(expected_types) > 1 else expected_types[0],
            },
            hint=f"Use {field} with the type declared in the tool manifest.",
        )

    allowed_values = schema.get("enum")
    if isinstance(allowed_values, list) and value not in allowed_values:
        return validation_error_payload(
            message=f"Action '{action}' requires {field} to be one of: {', '.join(str(item) for item in allowed_values)}.",
            detail={
                "field": field,
                "action": action,
                "provided": value,
                "allowed_values": list(allowed_values),
            },
        )

    minimum = schema.get("minimum")
    maximum = schema.get("maximum")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if minimum is not None and value < minimum:
            return _range_error(action=action, field=field, value=value, minimum=minimum, maximum=maximum)
        if maximum is not None and value > maximum:
            return _range_error(action=action, field=field, value=value, minimum=minimum, maximum=maximum)

    return None


def _matches_json_schema_type(value: Any, expected_types: tuple[str, ...]) -> bool:
    for expected_type in expected_types:
        if expected_type == "null" and value is None:
            return True
        if expected_type == "boolean" and isinstance(value, bool):
            return True
        if expected_type == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if expected_type == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if expected_type == "string" and isinstance(value, str):
            return True
        if expected_type == "object" and isinstance(value, dict):
            return True
        if expected_type == "array" and isinstance(value, list):
            return True
    return False


def _range_error(
    *,
    action: str,
    field: str,
    value: int | float,
    minimum: Any,
    maximum: Any,
) -> dict[str, Any]:
    if minimum is not None and maximum is not None:
        message = f"Action '{action}' requires {field} between {minimum} and {maximum}."
        hint = f"Use {field}={minimum}..{maximum}."
    elif minimum is not None:
        message = f"Action '{action}' requires {field} >= {minimum}."
        hint = f"Use {field}>={minimum}."
    else:
        message = f"Action '{action}' requires {field} <= {maximum}."
        hint = f"Use {field}<={maximum}."
    return validation_error_payload(
        message=message,
        detail={
            "field": field,
            "action": action,
            "provided": value,
            "minimum": minimum,
            "maximum": maximum,
        },
        hint=hint,
    )
