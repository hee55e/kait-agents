"""
Connector Manifest Compiler

connectors/native 및 connectors/external 하위의 manifest.json들을
단일 connectors/manifest.json으로 검증·컴파일한다.

Leaf manifests are the authoring SSOT. The compiled root intentionally keeps the
legacy ``{connector_id: config}`` shape for runtime/API compatibility.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from kait_os_main.services.connector_auth_runtime import (
    AUTH_MODE_COUPANG_HMAC,
    AUTH_MODE_STATIC_CREDENTIAL_PAIR,
    CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES,
    connector_auth_implementation_is_selectable,
    connector_availability_is_ready,
    connector_availability_status_is_selectable,
    get_connector_auth_capability,
    get_connector_auth_modes,
    get_connector_availability,
    get_connector_credential_env_pair,
    get_connector_credential_fields,
    get_connector_oauth_token_policy,
)

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_PATH = BASE_DIR / "manifest.json"
SCHEMA_PATH = BASE_DIR / "manifest.schema.json"
SNAPSHOT_PATH = BASE_DIR / "generated" / "catalog_snapshot.json"
SEARCH_DIRS = (
    BASE_DIR / "native",
    BASE_DIR / "external",
)
CURRENT_SCHEMA_VERSION = 1
_SUPPORTED_CONNECTOR_TYPES = {"native", "rest", "mcp", "oauth1"}
_STRICT_REST_CONTRACT_VERSION = 1
_STRICT_REST_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_STRICT_REST_EFFECTS = {"read", "create", "update", "delete", "send", "payment", "cancel"}
_STRICT_REST_RISK_LEVELS = {"safe", "moderate", "high"}
_STRICT_REST_IDEMPOTENCY_MODES = {"not_applicable", "required", "provider", "verified_exception"}
_STRICT_REST_HIGH_RISK_EFFECTS = {"delete", "send", "payment", "cancel"}
_STRICT_REST_IDEMPOTENCY_EFFECTS = {"send", "payment", "cancel"}
_STRICT_REST_QUERY_SERIALIZER_KEYS = {"mode", "separator"}
_STRICT_REST_PARTIAL_SUCCESS_KEYS = {"expected", "actual"}
_STRICT_REST_PARTIAL_OPERAND_KEYS = {"source", "path"}
_STRICT_REST_PARTIAL_OPERAND_SOURCES = {"input_count", "response_count", "response_value"}

_STRICT_REST_ROOT_KEYS = {
    "contract_version",
    "connector_id",
    "display_name",
    "description",
    "base_url",
    "allowed_origins",
    "authorization_strategy",
    "auth_header",
    "auth_prefix",
    "headers",
    "content_type",
    "env_keys",
    "query",
    "query_params",
    "query_order",
    "query_param_serializers",
    "omit_body",
    "payload",
    "body_preprocessor",
    "multipart_file_fields",
    "async_operation",
    "treat_ok_false_as_error",
    "error_status_map",
    "api_error_hints",
    "tools",
}
_STRICT_REST_TOOL_KEYS = {
    "name",
    "display_name",
    "description",
    "endpoint",
    "method",
    "inputs",
    "safety",
    "output",
    "error",
    "pagination",
    "body_template",
    "content_type",
    "headers",
    "env_keys",
    "query",
    "query_params",
    "query_order",
    "query_param_serializers",
    "omit_body",
    "payload",
    "body_preprocessor",
    "multipart_file_fields",
    "async_operation",
    "treat_ok_false_as_error",
    "error_status_map",
    "api_error_hints",
}
_STRICT_REST_SAFETY_KEYS = {
    "effect",
    "risk_level",
    "requires_confirmation",
    "idempotency",
    "audit_receipt",
}
_STRICT_REST_OUTPUT_KEYS = {
    "mode",
    "response_path",
    "max_items",
    "max_chars",
    "allow_full_provider_json",
    "partial_success",
}
_STRICT_REST_ERROR_KEYS = {"mode", "json_error_contract"}
_STRICT_REST_PAGINATION_KEYS = {
    "mode",
    "items_path",
    "next_path",
    "next_cursor_path",
    "next_token_path",
    "next_page_path",
    "next_link_path",
    "next_header",
}


def _load_schema() -> dict[str, Any]:
    with SCHEMA_PATH.open("r", encoding="utf-8") as schema_file:
        schema = json.load(schema_file)
    Draft202012Validator.check_schema(schema)
    return schema


def _normalize_leaf_manifest(data: dict[str, Any], *, path: Path) -> tuple[str, dict[str, Any]]:
    if "connector_id" not in data:
        raise ValueError(
            f"Leaf manifest must declare connector_id (multi-entry leaf manifests are no longer authored): {path}"
        )

    connector_id = str(data.get("connector_id") or "").strip()
    if not connector_id:
        raise ValueError(f"Leaf manifest connector_id must not be empty: {path}")

    config = dict(data)
    config["connector_id"] = connector_id
    raw_schema_version = config.get("schema_version", CURRENT_SCHEMA_VERSION)
    try:
        schema_version = int(raw_schema_version)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid schema_version for connector '{connector_id}' in {path}") from exc
    config["schema_version"] = schema_version
    return connector_id, config


def _project_canonical_auth_contract(
    *,
    connector_id: str,
    config: dict[str, Any],
    path: Path,
) -> None:
    """Validate canonical auth/availability semantics and emit legacy projections.

    Legacy-only leaf manifests remain accepted during migration. Their compiled
    representation receives the same structured contract as newly authored
    manifests. When both shapes are authored, divergence fails closed.
    """
    connector_type = str(config.get("connector_type") or "").strip().lower()
    raw_capability = config.get("auth_capability")

    if isinstance(raw_capability, dict):
        raw_modes = raw_capability.get("supported_modes")
        modes = [mode for mode in raw_modes if isinstance(mode, dict)] if isinstance(raw_modes, list) else []
        mode_ids = [str(mode.get("id") or "").strip().lower() for mode in modes]
        legacy_aliases = [str(mode.get("legacy_alias") or "").strip().lower() for mode in modes]
        duplicate_mode_ids = sorted(mode_id for mode_id, count in Counter(mode_ids).items() if mode_id and count > 1)
        if duplicate_mode_ids:
            raise ValueError(
                f"Duplicate auth_capability mode id(s) {duplicate_mode_ids} for connector '{connector_id}' in {path}"
            )
        duplicate_legacy_aliases = sorted(
            alias for alias, count in Counter(legacy_aliases).items() if alias and count > 1
        )
        if duplicate_legacy_aliases:
            raise ValueError(
                f"Duplicate auth_capability legacy_alias value(s) {duplicate_legacy_aliases} "
                f"for connector '{connector_id}' in {path}"
            )

        primary_mode_id = str(raw_capability.get("primary_mode") or "").strip().lower()
        if mode_ids.count(primary_mode_id) != 1:
            raise ValueError(
                f"auth_capability.primary_mode '{primary_mode_id}' must reference exactly one supported mode "
                f"for connector '{connector_id}' in {path}"
            )

        for mode in modes:
            implementation_status = str(mode.get("implementation_status") or "").strip().lower()
            derived_selectable = connector_auth_implementation_is_selectable(implementation_status)
            if "selectable" in mode and mode.get("selectable") is not derived_selectable:
                raise ValueError(
                    f"auth_capability mode '{mode.get('id')}' selectable must be derived from "
                    f"implementation_status='{implementation_status}' for connector '{connector_id}' in {path}"
                )

    capability = get_connector_auth_capability(config, connector_type=connector_type)
    primary_alias = capability.primary_legacy_alias
    projected_auth_modes = list(capability.selectable_legacy_aliases)
    if primary_alias not in projected_auth_modes:
        projected_auth_modes.insert(0, primary_alias)

    authored_auth_type = str(config.get("auth_type") or "").strip().lower()
    if isinstance(raw_capability, dict) and authored_auth_type != primary_alias:
        raise ValueError(
            f"auth_type '{authored_auth_type}' diverges from auth_capability primary legacy_alias "
            f"'{primary_alias}' for connector '{connector_id}' in {path}"
        )
    authored_auth_modes = config.get("auth_modes")
    if isinstance(raw_capability, dict) and authored_auth_modes is not None:
        normalized_authored_modes = [str(mode or "").strip().lower() for mode in authored_auth_modes]
        if normalized_authored_modes != projected_auth_modes:
            raise ValueError(
                f"auth_modes {normalized_authored_modes} diverge from auth_capability projection "
                f"{projected_auth_modes} for connector '{connector_id}' in {path}"
            )

    raw_refresh_config = config.get("token_refresh_config")
    if isinstance(raw_refresh_config, dict):
        refresh_config = dict(raw_refresh_config)
        authored_refresh_encodings: dict[str, str] = {}
        for field in ("request_encoding", "body_format"):
            if field not in refresh_config:
                continue
            normalized_encoding = str(refresh_config.get(field) or "").strip().lower()
            if normalized_encoding not in CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES:
                allowed = ", ".join(sorted(CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES))
                raise ValueError(
                    f"token_refresh_config.{field}={refresh_config.get(field)!r} is invalid; "
                    f"expected one of: {allowed} for connector '{connector_id}' in {path}"
                )
            authored_refresh_encodings[field] = normalized_encoding

        if len(set(authored_refresh_encodings.values())) > 1:
            raise ValueError(
                f"token_refresh_config.request_encoding and body_format diverge for connector "
                f"'{connector_id}' in {path}"
            )
        if authored_refresh_encodings:
            if "request_encoding" in authored_refresh_encodings:
                canonical_refresh_encoding = authored_refresh_encodings["request_encoding"]
            else:
                canonical_refresh_encoding = authored_refresh_encodings["body_format"]
            refresh_config.pop("body_format", None)
            refresh_config["request_encoding"] = canonical_refresh_encoding
            config["token_refresh_config"] = refresh_config

    raw_oauth_token_policy = config.get("oauth_token_policy")
    if isinstance(raw_oauth_token_policy, dict):
        oauth_token_policy = get_connector_oauth_token_policy(
            config,
            mode=primary_alias,
            connector_type=connector_type,
        )
        callback_policy = oauth_token_policy.callback
        refresh_policy = oauth_token_policy.refresh

        legacy_callback_fields = {
            "token_request_auth_method": callback_policy.client_auth_method,
            "token_request_body_format": callback_policy.request_encoding,
            "use_pkce": callback_policy.use_pkce,
        }
        for field, projected in legacy_callback_fields.items():
            if field in config and config.get(field) != projected:
                raise ValueError(
                    f"{field}={config.get(field)!r} diverges from oauth_token_policy projection "
                    f"{projected!r} for connector '{connector_id}' in {path}"
                )
            config[field] = projected

        refresh_config = config.get("token_refresh_config")
        refresh_config = dict(refresh_config) if isinstance(refresh_config, dict) else {}
        legacy_refresh_fields = {
            "client_auth_method": refresh_policy.client_auth_method,
            "include_client_id": refresh_policy.include_client_id,
        }
        for field, projected in legacy_refresh_fields.items():
            if field in refresh_config and refresh_config.get(field) != projected:
                raise ValueError(
                    f"token_refresh_config.{field}={refresh_config.get(field)!r} diverges from "
                    f"oauth_token_policy projection {projected!r} for connector '{connector_id}' in {path}"
                )
            refresh_config[field] = projected

        authored_refresh_encoding = (
            refresh_config.get("request_encoding")
            if "request_encoding" in refresh_config
            else refresh_config.get("body_format")
        )
        if authored_refresh_encoding is not None and authored_refresh_encoding != refresh_policy.request_encoding:
            raise ValueError(
                f"token_refresh_config request encoding {authored_refresh_encoding!r} diverges from "
                f"oauth_token_policy projection {refresh_policy.request_encoding!r} "
                f"for connector '{connector_id}' in {path}"
            )
        refresh_config.pop("body_format", None)
        refresh_config["request_encoding"] = refresh_policy.request_encoding
        config["token_refresh_config"] = refresh_config

    raw_availability = config.get("availability")
    if isinstance(raw_availability, dict):
        availability_status = str(raw_availability.get("status") or "").strip().lower()
        derived_selectable = connector_availability_status_is_selectable(availability_status)
        if "selectable" in raw_availability and raw_availability.get("selectable") is not derived_selectable:
            raise ValueError(
                f"availability.selectable must be derived from status='{availability_status}' "
                f"for connector '{connector_id}' in {path}"
            )

    availability = get_connector_availability(config)
    projected_is_ready = connector_availability_is_ready(config)
    if isinstance(raw_availability, dict) and "is_ready" in config:
        if config.get("is_ready") is not projected_is_ready:
            raise ValueError(
                f"is_ready={config.get('is_ready')!r} diverges from availability projection "
                f"{projected_is_ready!r} for connector '{connector_id}' in {path}"
            )

    config["auth_capability"] = capability.to_dict()
    config["auth_type"] = primary_alias
    config["auth_modes"] = projected_auth_modes
    config["availability"] = availability.to_dict()
    config["is_ready"] = projected_is_ready


def _validate_leaf_manifest(
    *,
    connector_id: str,
    config: dict[str, Any],
    path: Path,
    validator: Draft202012Validator,
    validate_source_layout: bool,
) -> None:
    errors = sorted(validator.iter_errors(config), key=lambda error: list(error.absolute_path))
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}" for error in errors
        )
        raise ValueError(f"Invalid connector manifest '{connector_id}' ({path}): {details}")

    _project_canonical_auth_contract(
        connector_id=connector_id,
        config=config,
        path=path,
    )

    connector_type = str(config.get("connector_type") or "").strip().lower()
    if connector_type not in _SUPPORTED_CONNECTOR_TYPES:
        raise ValueError(f"Unsupported connector_type '{connector_type}' for connector '{connector_id}' in {path}")

    auth_modes = get_connector_auth_modes(config, connector_type=connector_type)
    primary_auth_mode = get_connector_auth_modes(
        {"auth_type": config.get("auth_type")},
        connector_type=connector_type,
    )[0]
    if primary_auth_mode and primary_auth_mode not in auth_modes:
        raise ValueError(
            f"auth_type '{primary_auth_mode}' must be included in auth_modes for connector '{connector_id}' in {path}"
        )
    if "token" in auth_modes and not str(config.get("token_env") or "").strip():
        raise ValueError(f"Token-capable connector '{connector_id}' is missing token_env in {path}")

    if AUTH_MODE_STATIC_CREDENTIAL_PAIR in auth_modes:
        if primary_auth_mode != AUTH_MODE_STATIC_CREDENTIAL_PAIR or auth_modes != [AUTH_MODE_STATIC_CREDENTIAL_PAIR]:
            raise ValueError(
                f"Static credential pair connector '{connector_id}' must use static_credential_pair exclusively in {path}"
            )
        credential_fields = get_connector_credential_fields(config)
        if len(credential_fields) != 2:
            raise ValueError(
                f"Static credential pair connector '{connector_id}' requires exactly two metadata.credential_fields in {path}"
            )
        credential_keys = [str(field.get("key") or "").strip() for field in credential_fields]
        credential_env_keys = [str(field.get("env") or "").strip() for field in credential_fields]
        if len(set(credential_keys)) != 2 or len(set(credential_env_keys)) != 2:
            raise ValueError(
                f"Static credential pair connector '{connector_id}' requires distinct credential field keys and env keys in {path}"
            )
        if any(field.get("required") is not True for field in credential_fields):
            raise ValueError(
                f"Static credential pair connector '{connector_id}' requires both credential fields in {path}"
            )
        if any(field.get("secret") is not True for field in credential_fields):
            raise ValueError(
                f"Static credential pair connector '{connector_id}' must classify both credential fields as secret in {path}"
            )

    if AUTH_MODE_COUPANG_HMAC in auth_modes:
        if primary_auth_mode != AUTH_MODE_COUPANG_HMAC or auth_modes != [AUTH_MODE_COUPANG_HMAC]:
            raise ValueError(f"Coupang HMAC connector '{connector_id}' must use coupang_hmac exclusively in {path}")
        if connector_id != "coupang_open_api" or connector_type != "rest":
            raise ValueError(f"coupang_hmac is reserved for the Coupang Open API REST connector in {path}")
        credential_fields = get_connector_credential_fields(config)
        if len(credential_fields) != 3:
            raise ValueError(
                f"Coupang HMAC connector '{connector_id}' requires exactly three metadata.credential_fields in {path}"
            )
        expected_fields = (
            ("vendor_id", "COUPANG_VENDOR_ID", False),
            ("access_key", "COUPANG_ACCESS_KEY", True),
            ("secret_key", "COUPANG_SECRET_KEY", True),
        )
        actual_fields = tuple(
            (
                str(field.get("key") or "").strip(),
                str(field.get("env") or "").strip(),
                field.get("secret"),
            )
            for field in credential_fields
        )
        if actual_fields != expected_fields:
            raise ValueError(
                f"Coupang HMAC connector '{connector_id}' must declare vendor_id/access_key/secret_key with canonical env ownership in {path}"
            )
        if any(field.get("required") is not True for field in credential_fields):
            raise ValueError(f"Coupang HMAC connector '{connector_id}' requires all three credential fields in {path}")

    metadata = config.get("metadata")
    skill_surface = metadata.get("skill_surface") if isinstance(metadata, dict) else None
    if isinstance(skill_surface, dict):
        associations = skill_surface.get("associations")
        if isinstance(associations, list):
            skill_names = [
                str(association.get("skill") or "").strip()
                for association in associations
                if isinstance(association, dict)
            ]
            duplicate_skill_names = sorted(
                skill_name for skill_name, count in Counter(skill_names).items() if skill_name and count > 1
            )
            if duplicate_skill_names:
                duplicates = ", ".join(duplicate_skill_names)
                raise ValueError(
                    f"Duplicate metadata.skill_surface association(s) for connector '{connector_id}' in {path}: {duplicates}"
                )

    if validate_source_layout:
        expected_parent = path.parent.name
        if connector_id != expected_parent:
            raise ValueError(f"connector_id '{connector_id}' must match leaf directory '{expected_parent}' in {path}")

    if connector_type == "rest" and validate_source_layout:
        template_path = path.with_name("template.json")
        explicitly_not_ready = not connector_availability_is_ready(config)
        if not template_path.exists() and not explicitly_not_ready:
            raise ValueError(
                f"REST connector '{connector_id}' requires template.json or explicit is_ready=false: {path}"
            )
        if template_path.exists():
            _validate_rest_template(
                connector_id=connector_id,
                config=config,
                template_path=template_path,
            )


def _strict_rest_manifest_version(config: dict[str, Any]) -> int | None:
    metadata = config.get("metadata")
    contract = metadata.get("rest_api_contract") if isinstance(metadata, dict) else None
    if not isinstance(contract, dict) or "contract_version" not in contract:
        return None
    raw_version = contract.get("contract_version")
    if isinstance(raw_version, bool):
        return None
    try:
        return int(raw_version)
    except (TypeError, ValueError):
        return None


def _strict_rest_template_version(template: dict[str, Any]) -> int | None:
    if "contract_version" not in template:
        return None
    raw_version = template.get("contract_version")
    if isinstance(raw_version, bool):
        return None
    try:
        return int(raw_version)
    except (TypeError, ValueError):
        return None


def _normalized_https_origin(value: Any) -> str | None:
    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    if parsed.path not in {"", "/"}:
        return None
    netloc = parsed.hostname.lower()
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return f"https://{netloc}"


def _https_origin_from_base_url(value: Any) -> str | None:
    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    if parsed.path and not parsed.path.startswith("/"):
        return None
    netloc = parsed.hostname.lower()
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return f"https://{netloc}"


def _reject_unknown_strict_rest_keys(
    *,
    connector_id: str,
    location: str,
    value: Any,
    allowed_keys: set[str],
) -> None:
    if not isinstance(value, dict):
        return
    unknown_keys = sorted(set(value) - allowed_keys)
    if unknown_keys:
        raise ValueError(
            f"Strict REST {location} contains unknown key(s) {unknown_keys} for connector '{connector_id}'"
        )


def _validate_strict_rest_safety(*, connector_id: str, index: int, safety: Any) -> None:
    if not isinstance(safety, dict):
        raise ValueError(f"Strict REST template tool[{index}].safety must be an object for connector '{connector_id}'")
    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location=f"template tool[{index}].safety",
        value=safety,
        allowed_keys=_STRICT_REST_SAFETY_KEYS,
    )
    required = {"effect", "risk_level", "requires_confirmation", "idempotency", "audit_receipt"}
    missing = sorted(required - set(safety))
    if missing:
        raise ValueError(
            f"Strict REST template tool[{index}].safety is missing {missing} for connector '{connector_id}'"
        )

    effect = str(safety.get("effect") or "").strip().lower()
    risk_level = str(safety.get("risk_level") or "").strip().lower()
    idempotency = str(safety.get("idempotency") or "").strip().lower()
    requires_confirmation = safety.get("requires_confirmation")
    audit_receipt = safety.get("audit_receipt")
    if effect not in _STRICT_REST_EFFECTS:
        raise ValueError(f"Strict REST template tool[{index}].safety.effect is invalid for connector '{connector_id}'")
    if risk_level not in _STRICT_REST_RISK_LEVELS:
        raise ValueError(
            f"Strict REST template tool[{index}].safety.risk_level is invalid for connector '{connector_id}'"
        )
    if idempotency not in _STRICT_REST_IDEMPOTENCY_MODES:
        raise ValueError(
            f"Strict REST template tool[{index}].safety.idempotency is invalid for connector '{connector_id}'"
        )
    if not isinstance(requires_confirmation, bool) or not isinstance(audit_receipt, bool):
        raise ValueError(
            f"Strict REST template tool[{index}].safety confirmation/audit flags must be boolean for connector '{connector_id}'"
        )

    if effect in _STRICT_REST_HIGH_RISK_EFFECTS and risk_level != "high":
        raise ValueError(
            f"Strict REST template tool[{index}] effect={effect} requires risk_level=high for connector '{connector_id}'"
        )
    if effect in _STRICT_REST_HIGH_RISK_EFFECTS and requires_confirmation is not True:
        raise ValueError(
            f"Strict REST template tool[{index}] effect={effect} requires confirmation for connector '{connector_id}'"
        )
    if effect in _STRICT_REST_IDEMPOTENCY_EFFECTS and idempotency not in {"required", "provider", "verified_exception"}:
        raise ValueError(
            f"Strict REST template tool[{index}] effect={effect} requires an idempotency contract for connector '{connector_id}'"
        )
    if effect != "read" and audit_receipt is not True:
        raise ValueError(
            f"Strict REST template tool[{index}] effect={effect} requires audit_receipt=true for connector '{connector_id}'"
        )


def _validate_strict_rest_query_order(
    *,
    connector_id: str,
    index: int,
    query_order: Any,
    query_template: Any,
) -> None:
    if query_order is None:
        return
    if not isinstance(query_order, list) or any(not isinstance(key, str) or not key.strip() for key in query_order):
        raise ValueError(
            f"Strict REST template tool[{index}].query_order must be an array of non-empty strings "
            f"for connector '{connector_id}'"
        )
    normalized_order = [key.strip() for key in query_order]
    if len(normalized_order) != len(set(normalized_order)):
        raise ValueError(
            f"Strict REST template tool[{index}].query_order must not contain duplicates for connector '{connector_id}'"
        )
    if not isinstance(query_template, dict):
        raise ValueError(
            f"Strict REST template tool[{index}].query_order requires a query/query_params object "
            f"for connector '{connector_id}'"
        )
    query_keys = [str(key) for key in query_template]
    if normalized_order != query_keys:
        raise ValueError(
            f"Strict REST template tool[{index}].query_order must exactly match query keys in authored order "
            f"for connector '{connector_id}'"
        )


def _validate_strict_rest_query_param_serializers(
    *,
    connector_id: str,
    index: int,
    serializers: Any,
    inputs: dict[str, Any],
) -> None:
    if serializers is None:
        return
    if not isinstance(serializers, dict) or not serializers:
        raise ValueError(
            f"Strict REST template tool[{index}].query_param_serializers must be a non-empty object "
            f"for connector '{connector_id}'"
        )
    declared_inputs = inputs.get("properties") if isinstance(inputs.get("properties"), dict) else {}
    for field, serializer in serializers.items():
        if field not in declared_inputs:
            raise ValueError(
                f"Strict REST template tool[{index}].query_param_serializers references undeclared input "
                f"'{field}' for connector '{connector_id}'"
            )
        if not isinstance(serializer, dict):
            raise ValueError(
                f"Strict REST template tool[{index}].query_param_serializers.{field} must be an object "
                f"for connector '{connector_id}'"
            )
        _reject_unknown_strict_rest_keys(
            connector_id=connector_id,
            location=f"template tool[{index}].query_param_serializers.{field}",
            value=serializer,
            allowed_keys=_STRICT_REST_QUERY_SERIALIZER_KEYS,
        )
        mode = str(serializer.get("mode") or "").strip()
        separator = serializer.get("separator")
        if mode != "join" or not isinstance(separator, str) or not 1 <= len(separator) <= 8:
            raise ValueError(
                f"Strict REST template tool[{index}].query_param_serializers.{field} must declare "
                f"mode=join and a 1..8 character separator for connector '{connector_id}'"
            )
        field_schema = declared_inputs.get(field)
        if not isinstance(field_schema, dict) or field_schema.get("type") != "array":
            raise ValueError(
                f"Strict REST template tool[{index}].query_param_serializers.{field} requires an array input "
                f"for connector '{connector_id}'"
            )


def _validate_strict_rest_partial_success(*, connector_id: str, index: int, contract: Any) -> None:
    if contract is None:
        return
    if not isinstance(contract, dict):
        raise ValueError(
            f"Strict REST template tool[{index}].output.partial_success must be an object for connector '{connector_id}'"
        )
    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location=f"template tool[{index}].output.partial_success",
        value=contract,
        allowed_keys=_STRICT_REST_PARTIAL_SUCCESS_KEYS,
    )
    if set(contract) != _STRICT_REST_PARTIAL_SUCCESS_KEYS:
        raise ValueError(
            f"Strict REST template tool[{index}].output.partial_success requires expected and actual "
            f"for connector '{connector_id}'"
        )
    for operand_name in ("expected", "actual"):
        operand = contract.get(operand_name)
        if not isinstance(operand, dict):
            raise ValueError(
                f"Strict REST template tool[{index}].output.partial_success.{operand_name} must be an object "
                f"for connector '{connector_id}'"
            )
        _reject_unknown_strict_rest_keys(
            connector_id=connector_id,
            location=f"template tool[{index}].output.partial_success.{operand_name}",
            value=operand,
            allowed_keys=_STRICT_REST_PARTIAL_OPERAND_KEYS,
        )
        source = str(operand.get("source") or "").strip()
        path = str(operand.get("path") or "").strip()
        if source not in _STRICT_REST_PARTIAL_OPERAND_SOURCES or not path:
            raise ValueError(
                f"Strict REST template tool[{index}].output.partial_success.{operand_name} has an invalid "
                f"source/path for connector '{connector_id}'"
            )


def _validate_strict_rest_output(*, connector_id: str, index: int, output: Any) -> None:
    if not isinstance(output, dict):
        raise ValueError(f"Strict REST template tool[{index}].output must be an object for connector '{connector_id}'")
    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location=f"template tool[{index}].output",
        value=output,
        allowed_keys=_STRICT_REST_OUTPUT_KEYS,
    )
    mode = str(output.get("mode") or "").strip()
    if mode not in {"extract", "provider_json", "empty_success"}:
        raise ValueError(f"Strict REST template tool[{index}].output.mode is invalid for connector '{connector_id}'")

    _validate_strict_rest_partial_success(
        connector_id=connector_id,
        index=index,
        contract=output.get("partial_success"),
    )

    if mode == "empty_success":
        unexpected = sorted(set(output) - {"mode"})
        if unexpected:
            raise ValueError(
                f"Strict REST template tool[{index}].output empty_success contains unsupported key(s) {unexpected} "
                f"for connector '{connector_id}'"
            )
        return

    max_chars = output.get("max_chars")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1 <= max_chars <= 2_000_000:
        raise ValueError(
            f"Strict REST template tool[{index}].output.max_chars must be 1..2000000 for connector '{connector_id}'"
        )
    if mode == "extract" and not str(output.get("response_path") or "").strip():
        raise ValueError(
            f"Strict REST template tool[{index}].output.response_path is required for connector '{connector_id}'"
        )
    if mode == "provider_json" and output.get("allow_full_provider_json") is not True:
        raise ValueError(
            f"Strict REST template tool[{index}].output provider_json requires allow_full_provider_json=true for connector '{connector_id}'"
        )
    max_items = output.get("max_items")
    if max_items is not None and (isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1):
        raise ValueError(
            f"Strict REST template tool[{index}].output.max_items must be a positive integer for connector '{connector_id}'"
        )


def _validate_strict_rest_error(*, connector_id: str, index: int, error_contract: Any) -> None:
    if not isinstance(error_contract, dict):
        raise ValueError(f"Strict REST template tool[{index}].error must be an object for connector '{connector_id}'")
    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location=f"template tool[{index}].error",
        value=error_contract,
        allowed_keys=_STRICT_REST_ERROR_KEYS,
    )
    mode = str(error_contract.get("mode") or "").strip()
    if mode not in {"http_status", "json_contract"}:
        raise ValueError(f"Strict REST template tool[{index}].error.mode is invalid for connector '{connector_id}'")
    if mode == "json_contract" and not error_contract.get("json_error_contract"):
        raise ValueError(
            f"Strict REST template tool[{index}].error.json_error_contract is required for connector '{connector_id}'"
        )


def _validate_strict_rest_pagination(*, connector_id: str, index: int, pagination: Any) -> None:
    if not isinstance(pagination, dict):
        raise ValueError(
            f"Strict REST template tool[{index}].pagination must be an object for connector '{connector_id}'"
        )
    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location=f"template tool[{index}].pagination",
        value=pagination,
        allowed_keys=_STRICT_REST_PAGINATION_KEYS,
    )
    mode = str(pagination.get("mode") or "").strip()
    if mode not in {"none", "cursor", "offset", "page", "token", "link", "header"}:
        raise ValueError(
            f"Strict REST template tool[{index}].pagination.mode is invalid for connector '{connector_id}'"
        )
    if mode != "none":
        items_path = str(pagination.get("items_path") or "").strip()
        continuation_paths = (
            pagination.get("next_path"),
            pagination.get("next_cursor_path"),
            pagination.get("next_token_path"),
            pagination.get("next_page_path"),
            pagination.get("next_link_path"),
            pagination.get("next_header"),
        )
        if not items_path or not any(str(value or "").strip() for value in continuation_paths):
            raise ValueError(
                f"Strict REST template tool[{index}].pagination requires items_path and a continuation path for connector '{connector_id}'"
            )


def _validate_strict_rest_template(
    *,
    connector_id: str,
    config: dict[str, Any],
    template: dict[str, Any],
    template_path: Path,
) -> None:
    manifest_version = _strict_rest_manifest_version(config)
    template_version = _strict_rest_template_version(template)
    if manifest_version is None and template_version is None:
        return
    if manifest_version != template_version or manifest_version != _STRICT_REST_CONTRACT_VERSION:
        raise ValueError(
            f"REST connector '{connector_id}' strict contract_version must be declared as 1 in both manifest and template: {template_path}"
        )

    _reject_unknown_strict_rest_keys(
        connector_id=connector_id,
        location="template root",
        value=template,
        allowed_keys=_STRICT_REST_ROOT_KEYS,
    )

    required_root_fields = {"connector_id", "display_name", "description", "base_url", "allowed_origins", "tools"}
    missing_root_fields = sorted(required_root_fields - set(template))
    if missing_root_fields:
        raise ValueError(
            f"Strict REST template is missing {missing_root_fields} for connector '{connector_id}': {template_path}"
        )
    if str(template.get("connector_id") or "").strip() != connector_id:
        raise ValueError(f"Strict REST template connector_id must match '{connector_id}': {template_path}")

    auth_modes = get_connector_auth_modes(config, connector_type=config.get("connector_type"))
    if AUTH_MODE_STATIC_CREDENTIAL_PAIR in auth_modes:
        if str(template.get("authorization_strategy") or "").strip() != "none":
            raise ValueError(
                f"Static credential pair REST connector '{connector_id}' requires authorization_strategy='none': {template_path}"
            )
        if str(template.get("auth_header") or "").strip() or str(template.get("auth_prefix") or "").strip():
            raise ValueError(
                f"Static credential pair REST connector '{connector_id}' must not declare auth_header/auth_prefix: {template_path}"
            )
        client_id_env, client_secret_env = get_connector_credential_env_pair(
            config,
            allow_legacy_fields=False,
        )
        headers = template.get("headers")
        if not isinstance(headers, dict):
            raise ValueError(
                f"Static credential pair REST connector '{connector_id}' requires template headers: {template_path}"
            )
        expected_placeholders = {
            f"${{env.{client_id_env}}}",
            f"${{env.{client_secret_env}}}",
        }
        header_values = {str(value).strip() for value in headers.values()}
        if not expected_placeholders.issubset(header_values):
            raise ValueError(
                f"Static credential pair REST connector '{connector_id}' must declare both credential env placeholders in headers: {template_path}"
            )
        serialized_template = json.dumps(template, ensure_ascii=False)
        if "${ACCESS_TOKEN}" in serialized_template:
            raise ValueError(
                f"Static credential pair REST connector '{connector_id}' must not contain ${{ACCESS_TOKEN}}: {template_path}"
            )

    if AUTH_MODE_COUPANG_HMAC in auth_modes:
        if str(template.get("authorization_strategy") or "").strip() != "coupang_cea_hmac":
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' requires authorization_strategy='coupang_cea_hmac': {template_path}"
            )
        if str(template.get("auth_header") or "").strip() or str(template.get("auth_prefix") or "").strip():
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' must not declare auth_header/auth_prefix: {template_path}"
            )
        if template.get("headers") not in (None, {}):
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' must not author credential or Authorization headers: {template_path}"
            )
        credential_fields = get_connector_credential_fields(config)
        env_keys = set(str(value or "").strip() for value in template.get("env_keys", []))
        expected_env_keys = {str(field.get("env") or "").strip() for field in credential_fields}
        if env_keys != expected_env_keys:
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' must declare exactly its three credential env keys: {template_path}"
            )
        serialized_template = json.dumps(template, ensure_ascii=False)
        forbidden_fragments = (
            "${ACCESS_TOKEN}",
            "${env.COUPANG_VENDOR_ID}",
            "${env.COUPANG_ACCESS_KEY}",
            "${env.COUPANG_SECRET_KEY}",
            '"Authorization"',
        )
        if any(fragment in serialized_template for fragment in forbidden_fragments):
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' must keep credentials and Authorization inside the provider-specific send boundary: {template_path}"
            )
    if not str(template.get("display_name") or "").strip() or not str(template.get("description") or "").strip():
        raise ValueError(f"Strict REST template display_name/description are required for connector '{connector_id}'")

    base_origin = _https_origin_from_base_url(template.get("base_url"))
    if base_origin is None:
        raise ValueError(f"Strict REST template base_url must be an HTTPS URL for connector '{connector_id}'")
    raw_allowed_origins = template.get("allowed_origins")
    if not isinstance(raw_allowed_origins, list) or not raw_allowed_origins:
        raise ValueError(
            f"Strict REST template allowed_origins must be a non-empty array for connector '{connector_id}'"
        )
    allowed_origins = {_normalized_https_origin(value) for value in raw_allowed_origins}
    if None in allowed_origins or base_origin not in allowed_origins:
        raise ValueError(
            f"Strict REST template allowed_origins must contain only HTTPS origins including base_url for connector '{connector_id}'"
        )

    tools = template.get("tools")
    if not isinstance(tools, list) or not tools:
        raise ValueError(f"Strict REST template tools must be a non-empty array for connector '{connector_id}'")
    metadata = config.get("metadata") if isinstance(config.get("metadata"), dict) else {}
    provider_group = metadata.get("provider_group") if isinstance(metadata.get("provider_group"), dict) else {}
    provider_prefix = str(provider_group.get("id") or metadata.get("provider") or "").strip().lower()
    accepted_prefixes = {connector_id}
    if provider_prefix:
        accepted_prefixes.add(provider_prefix)
    for index, tool in enumerate(tools):
        if isinstance(tool, str):
            tool_name = tool.strip()
            if not tool_name:
                raise ValueError(
                    f"Strict REST template tool[{index}] system-tool ref must not be empty for connector '{connector_id}'"
                )
            if not any(tool_name.startswith(f"{prefix}_") for prefix in accepted_prefixes):
                raise ValueError(
                    f"Strict REST template tool[{index}] system-tool ref must be provider-prefixed for connector '{connector_id}'"
                )
            continue
        if not isinstance(tool, dict):
            raise ValueError(
                f"Strict REST template tool[{index}] must be a system-tool string ref or inline object for connector '{connector_id}'"
            )
        _reject_unknown_strict_rest_keys(
            connector_id=connector_id,
            location=f"template tool[{index}]",
            value=tool,
            allowed_keys=_STRICT_REST_TOOL_KEYS,
        )
        for field in (
            "name",
            "display_name",
            "description",
            "endpoint",
            "method",
            "inputs",
            "safety",
            "output",
            "error",
            "pagination",
        ):
            if field not in tool:
                raise ValueError(f"Strict REST template tool[{index}] requires {field} for connector '{connector_id}'")
        tool_name = str(tool.get("name") or "").strip()
        if not any(tool_name.startswith(f"{prefix}_") for prefix in accepted_prefixes):
            raise ValueError(
                f"Strict REST template tool[{index}].name must be provider-prefixed for connector '{connector_id}'"
            )
        if not str(tool.get("display_name") or "").strip() or not str(tool.get("description") or "").strip():
            raise ValueError(
                f"Strict REST template tool[{index}] display_name/description are required for connector '{connector_id}'"
            )
        method = str(tool.get("method") or "").strip()
        if method not in _STRICT_REST_METHODS:
            raise ValueError(
                f"Strict REST template tool[{index}].method must be an uppercase HTTP method for connector '{connector_id}'"
            )
        endpoint = str(tool.get("endpoint") or "").strip()
        if not endpoint:
            raise ValueError(f"Strict REST template tool[{index}].endpoint is required for connector '{connector_id}'")
        if endpoint.startswith(("http://", "https://")):
            endpoint_origin = _normalized_https_origin(f"{urlsplit(endpoint).scheme}://{urlsplit(endpoint).netloc}")
            if endpoint_origin not in allowed_origins:
                raise ValueError(
                    f"Strict REST template tool[{index}].endpoint origin must be listed in allowed_origins for connector '{connector_id}'"
                )
        elif not endpoint.startswith("/"):
            raise ValueError(
                f"Strict REST template tool[{index}].endpoint must be relative or use an allowed origin for connector '{connector_id}'"
            )
        inputs = tool.get("inputs")
        if not isinstance(inputs, dict) or inputs.get("type") != "object":
            raise ValueError(
                f"Strict REST template tool[{index}].inputs.type must be 'object' for connector '{connector_id}'"
            )
        if not isinstance(inputs.get("properties"), dict):
            raise ValueError(
                f"Strict REST template tool[{index}].inputs.properties must be an object for connector '{connector_id}'"
            )
        try:
            Draft202012Validator.check_schema(inputs)
        except Exception as exc:
            raise ValueError(
                f"Strict REST template tool[{index}].inputs is not valid Draft 2020-12 JSON Schema "
                f"for connector '{connector_id}': {exc}"
            ) from exc
        required_inputs = inputs.get("required", [])
        if not isinstance(required_inputs, list) or any(name not in inputs["properties"] for name in required_inputs):
            raise ValueError(
                f"Strict REST template tool[{index}].inputs.required must reference declared properties for connector '{connector_id}'"
            )
        query_template = tool.get("query")
        if not isinstance(query_template, dict):
            query_template = tool.get("query_params")
        if not isinstance(query_template, dict):
            query_template = template.get("query")
        if not isinstance(query_template, dict):
            query_template = template.get("query_params")
        query_order = tool.get("query_order", template.get("query_order"))
        omit_body = tool.get("omit_body", template.get("omit_body", False))
        if not isinstance(omit_body, bool):
            raise ValueError(
                f"Strict REST template tool[{index}].omit_body must be boolean for connector '{connector_id}'"
            )
        if omit_body:
            if method in {"GET", "DELETE"}:
                raise ValueError(
                    f"Strict REST template tool[{index}].omit_body is only valid for body-capable methods for connector '{connector_id}'"
                )
            if not isinstance(query_template, dict) or not query_template:
                raise ValueError(
                    f"Strict REST template tool[{index}].omit_body requires a non-empty query/query_params object for connector '{connector_id}'"
                )
            if tool.get("body_template") is not None or tool.get("payload") is not None:
                raise ValueError(
                    f"Strict REST template tool[{index}].omit_body forbids body_template/payload for connector '{connector_id}'"
                )
        _validate_strict_rest_query_order(
            connector_id=connector_id,
            index=index,
            query_order=query_order,
            query_template=query_template,
        )
        if AUTH_MODE_COUPANG_HMAC in auth_modes and query_order is None:
            raise ValueError(
                f"Coupang HMAC REST connector '{connector_id}' requires explicit query_order on every tool: {template_path}"
            )
        _validate_strict_rest_query_param_serializers(
            connector_id=connector_id,
            index=index,
            serializers=tool.get("query_param_serializers", template.get("query_param_serializers")),
            inputs=inputs,
        )
        _validate_strict_rest_safety(connector_id=connector_id, index=index, safety=tool.get("safety"))
        _validate_strict_rest_output(connector_id=connector_id, index=index, output=tool.get("output"))
        _validate_strict_rest_error(connector_id=connector_id, index=index, error_contract=tool.get("error"))
        _validate_strict_rest_pagination(connector_id=connector_id, index=index, pagination=tool.get("pagination"))


def _validate_rest_template(*, connector_id: str, config: dict[str, Any], template_path: Path) -> None:
    try:
        template = json.loads(template_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid REST template JSON for connector '{connector_id}': {template_path}: {exc}") from exc

    if not isinstance(template, dict):
        raise ValueError(f"REST template must be an object for connector '{connector_id}': {template_path}")
    _validate_strict_rest_template(
        connector_id=connector_id,
        config=config,
        template=template,
        template_path=template_path,
    )
    if not str(template.get("base_url") or "").strip():
        raise ValueError(f"REST template requires base_url for connector '{connector_id}': {template_path}")

    tools = template.get("tools")
    if not isinstance(tools, list):
        raise ValueError(f"REST template tools must be an array for connector '{connector_id}': {template_path}")

    seen_tool_names: set[str] = set()
    for index, tool in enumerate(tools):
        if isinstance(tool, str):
            tool_name = tool.strip()
        elif isinstance(tool, dict):
            tool_name = str(tool.get("name") or "").strip()
            method = tool.get("method")
            if method is not None and not str(method).strip():
                raise ValueError(f"REST template tool[{index}].method must not be empty for connector '{connector_id}'")
        else:
            raise ValueError(f"REST template tool[{index}] must be a string or object for connector '{connector_id}'")

        if not tool_name:
            raise ValueError(f"REST template tool[{index}] requires name for connector '{connector_id}'")
        if tool_name in seen_tool_names:
            raise ValueError(f"Duplicate REST template tool name '{tool_name}' for connector '{connector_id}'")
        seen_tool_names.add(tool_name)


def _load_manifest_file(
    path: Path,
    *,
    validator: Draft202012Validator | None = None,
    validate_source_layout: bool = True,
) -> dict[str, dict[str, Any]]:
    with path.open("r", encoding="utf-8") as manifest_file:
        data = json.load(manifest_file)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid manifest JSON (object required): {path}")

    connector_id, leaf_config = _normalize_leaf_manifest(data, path=path)
    active_validator = validator or Draft202012Validator(_load_schema())
    _validate_leaf_manifest(
        connector_id=connector_id,
        config=leaf_config,
        path=path,
        validator=active_validator,
        validate_source_layout=validate_source_layout,
    )

    compiled_config = {key: value for key, value in leaf_config.items() if key != "connector_id"}
    return {connector_id: compiled_config}


def compile_leaf_manifest(
    path: Path,
    *,
    validate_source_layout: bool = True,
) -> dict[str, dict[str, Any]]:
    """Compile one leaf manifest through the canonical schema/semantic pipeline.

    Authoring and release surfaces should compare this canonical projection with
    the compiled catalog instead of comparing raw leaf JSON. The compiler may
    add compatibility projections such as structured auth capability and
    availability fields, so raw source equality is not a valid drift check.
    """
    return _load_manifest_file(
        path,
        validate_source_layout=validate_source_layout,
    )


def validate_compiled_manifest(data: dict[str, Any], *, path: Path) -> dict[str, dict[str, Any]]:
    """Validate a compiled/plugin manifest while preserving the root map shape."""
    if not isinstance(data, dict):
        raise ValueError(f"Connector manifest must be an object: {path}")

    validator = Draft202012Validator(_load_schema())
    validated: dict[str, dict[str, Any]] = {}
    for connector_id, raw_config in data.items():
        if not isinstance(raw_config, dict):
            raise ValueError(f"Connector '{connector_id}' config must be an object: {path}")
        leaf_config = {"connector_id": str(connector_id), **raw_config}
        leaf_config.setdefault("schema_version", CURRENT_SCHEMA_VERSION)
        _validate_leaf_manifest(
            connector_id=str(connector_id),
            config=leaf_config,
            path=path,
            validator=validator,
            validate_source_layout=False,
        )
        validated[str(connector_id)] = {key: value for key, value in leaf_config.items() if key != "connector_id"}
    return validated


def compile_manifest() -> dict[str, dict[str, Any]]:
    compiled: dict[str, dict[str, Any]] = {}
    validator = Draft202012Validator(_load_schema())

    for root in SEARCH_DIRS:
        if not root.exists():
            continue
        for manifest_path in sorted(root.rglob("manifest.json")):
            items = _load_manifest_file(manifest_path, validator=validator)
            for connector_id, config in items.items():
                if connector_id in compiled:
                    raise ValueError(f"Duplicate connector_id '{connector_id}' in {manifest_path}")
                compiled[connector_id] = config

    return compiled


def build_catalog_snapshot(compiled: dict[str, dict[str, Any]]) -> dict[str, Any]:
    connector_type_counts = Counter(str(config.get("connector_type") or "unknown") for config in compiled.values())
    auth_type_counts = Counter(str(config.get("auth_type") or "unknown") for config in compiled.values())
    auth_mode_counts: Counter[str] = Counter()
    manual_token_connector_ids: list[str] = []

    for connector_id, config in compiled.items():
        modes = get_connector_auth_modes(config, connector_type=config.get("connector_type"))
        auth_mode_counts.update(modes)
        if "token" in modes:
            manual_token_connector_ids.append(connector_id)

    return {
        "schema_version": 1,
        "manifest_schema_version": CURRENT_SCHEMA_VERSION,
        "connector_count": len(compiled),
        "connector_ids": sorted(compiled),
        "counts": {
            "connector_type": dict(sorted(connector_type_counts.items())),
            "auth_type": dict(sorted(auth_type_counts.items())),
            "auth_mode_occurrences": dict(sorted(auth_mode_counts.items())),
        },
        "manual_token_connector_ids": sorted(manual_token_connector_ids),
    }


def write_manifest(
    output_path: Path = OUTPUT_PATH,
    *,
    snapshot_path: Path | None = SNAPSHOT_PATH,
) -> None:
    compiled = compile_manifest()
    ordered = {key: compiled[key] for key in sorted(compiled)}
    output_path.write_text(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if snapshot_path is not None:
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot = build_catalog_snapshot(ordered)
        snapshot_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_manifest()
