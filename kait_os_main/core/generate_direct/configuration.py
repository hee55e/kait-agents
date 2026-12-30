"""Executable Generate configuration owner; diagnostics are derived, never execution inputs.

Storage and credentials retain their existing owners. This module merges only
configurable dependency values; adapters translate the result to dependency wire
shape and service owns policy, source orchestration and task lifecycle.
"""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping
from kait_os_main.tools.utcp_locator import find_utcp_tool_manifest
from .binding_sets import normalize_engine_options_payload
from .registry import get_generate_registry

# Control-plane keys are never provider arguments. `provider_options` is the single
# chokepoint where request/saved options become provider options, so routing identity
# must be filtered here or it reaches the dependency wire shape.
# `engine_id` leaked into mapped_args for openai_generate_image and the adapter rejected
# the whole call as a schema violation (2026-12-09, task a6c6930a): the selected engine
# was openai_gpt_image_2 while the leaked value was flux2_flex, so it was a stale routing
# hint, not a provider setting. No UTCP manifest declares engine_id/route_id/target_ref
# as an input, and nothing reads them back out of resolved options.
CONTROLS = frozenset({"runtime", "output", "operation", "view", "engine_id", "route_id", "target_ref"})
_INPUT_FIELDS = frozenset({"prompt", "text", "source", "sources", "image", "images", "video", "image_url", "video_url", "input_image", "first_frame_image_url"})
# Explicitly admitted execution defaults from the pre-consolidation Generate
# mapper. JSON Schema defaults are annotations, NOT an insertion instruction.
# Other manual defaults remain UI hints only. Model fallback is the existing
# Generate effective-model contract; no other provider setting is inferred.
_EXECUTION_DEFAULT_FIELDS = {
    "openai_generate_image": ("action", "register_asset"),
    "doublezero_gpt_image_2": ("action", "register_asset"),
    "xai_imagine_image": ("action", "register_asset"),
    "google_generate_image": ("register_asset",),
    "google_lyria_generate_music": ("register_asset",),
    "elevenlabs_generate_music": ("output_format", "register_asset"),
    "elevenlabs_tts_generate": ("output_format", "register_asset"),
    "veo_generate_video": ("aspect_ratio", "resolution", "duration_seconds", "number_of_videos", "register_asset"),
    "xai_imagine_video": ("duration", "wait_for_completion", "register_asset"),
    "openai_tts_generate": ("voice",),
    "google_tts_generate": ("voice_name", "register_asset"),
    "byteplus_modelark_wait_video_task": ("register_asset",),
}


def _normalize_operation(value: Any) -> str | None:
    return str(value or "").strip().lower() or None


def _secret_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    if normalized in {"token", "key", "headers", "credentials"} or normalized.endswith("_token"):
        return True
    return any(part in normalized for part in ("api_key", "apikey", "access_token", "refresh_token", "oauth_token", "password", "secret", "authorization", "cookie", "credential"))


def public_options(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): public_options(v) for k, v in value.items() if not _secret_key(str(k))}
    if isinstance(value, (list, tuple)):
        return [public_options(v) for v in value]
    if isinstance(value, str):
        from kait_os_main.utils.logger import redact_sensitive_text
        from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
        try:
            parsed = urlsplit(value)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                netloc = parsed.netloc.rsplit("@", 1)[-1]
                query = urlencode([(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not _secret_key(k) and k.lower() not in {"sig", "signature"}])
                value = urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))
        except ValueError:
            return "[invalid URL]"
        return redact_sensitive_text(value)
    return deepcopy(value)


def provider_options(options: Any) -> dict[str, Any]:
    return {str(k): deepcopy(v) for k, v in (options or {}).items() if k not in CONTROLS} if isinstance(options, Mapping) else {}

_OPTION_SCHEMA_KEYS = ("type", "enum", "default", "suggested_values", "minimum", "maximum", "description", "oneOf", "anyOf", "items", "minItems", "maxItems", "minLength", "maxLength", "multipleOf", "properties", "required", "additionalProperties", "pattern", "not", "allOf", "exclusiveMinimum", "exclusiveMaximum")


@lru_cache(maxsize=128)
def _manual_input_properties(tool_name: str) -> dict[str, Any]:
    manifest_path = find_utcp_tool_manifest(tool_name)
    if manifest_path is None:
        return {}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    inputs = manifest.get("inputs") if isinstance(manifest, dict) else None
    properties = inputs.get("properties") if isinstance(inputs, dict) else None
    if not isinstance(properties, dict):
        return {}
    merged: dict[str, Any] = {}
    nested_options = properties.get("options")
    nested_properties = nested_options.get("properties") if isinstance(nested_options, dict) else None
    if isinstance(nested_properties, dict):
        merged.update(nested_properties)
    merged.update({key: value for key, value in properties.items() if key != "options"})
    return merged


def _compact_option_schema(schema: Any) -> dict[str, Any] | None:
    if not isinstance(schema, dict):
        return None
    compact = {key: schema[key] for key in _OPTION_SCHEMA_KEYS if key in schema}
    return compact or None


def _route_option_schema(route: Any) -> dict[str, Any]:
    manual_name = str(getattr(route, "dependency_manual_name", "") or getattr(route, "target_ref", "") or "").strip()
    properties = _manual_input_properties(manual_name)
    options: dict[str, Any] = {}
    for field in properties:
        if field in CONTROLS or field in _INPUT_FIELDS or _secret_key(field):
            continue
        compact = _compact_option_schema(properties.get(field))
        if compact is not None:
            options[field] = compact
    return options


def _selected_route_options_payload(route: Any, configuration: ResolvedGenerateConfiguration | None = None) -> dict[str, Any] | None:
    if route is None:
        return None
    options = _route_option_schema(route)
    if configuration is not None:
        from .adapters import configuration_option_constraints
        for key, constraint in configuration_option_constraints(route, configuration.options).items():
            if constraint.get("not") == {}:
                options.pop(key, None)
            elif key in options:
                options[key] = {**options[key], **constraint}
        if getattr(route, "target_ref", None) == "openai_generate_image" and "model" in options:
            from kait_os_main.tools.utcp_locator import get_utcp_input_default
            auth = str(configuration.options.get("auth_mode") or configuration.options.get("auth_method") or "auto").strip().lower()
            options["model"] = {**options["model"], "default": get_utcp_input_default("openai_generate_image", "model", auth_mode=auth)}
    if not options:
        return None
    return {
        "source": "utcp_manual",
        "dependency_manual_name": getattr(route, "dependency_manual_name", None),
        "fields": public_options(options),
    }


def _required_route_options(route: Any) -> list[str]:
    metadata = getattr(route, "metadata", None)
    metadata = metadata if isinstance(metadata, dict) else {}
    raw = metadata.get("required_options")
    if not isinstance(raw, (list, tuple, set)):
        return []
    required: list[str] = []
    for value in raw:
        option_name = str(value or "").strip()
        if option_name and option_name not in required:
            required.append(option_name)
    return required


def _nonempty_option_value(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))



def _saved_options(route: Any, binding_payload: Mapping[str, Any] | None) -> tuple[dict[str, Any], dict[str, str]]:
    all_options = normalize_engine_options_payload(binding_payload or {})
    engine_id = str(getattr(route, "engine_id", "") or "")
    metadata = getattr(route, "metadata", {}) or {}
    operation = _normalize_operation(metadata.get("operation"))
    engine = get_generate_registry().get_engine(engine_id)
    alias = str((getattr(engine, "metadata", {}) or {}).get("compatibility_alias_for") or "")
    options: dict[str, Any] = {}
    sources: dict[str, str] = {}
    # Compatibility routes retain their durable ids; logical XBRUSH config is
    # inherited before a legacy route-specific override, never vice versa.
    for source_id in (alias, engine_id):
        source = all_options.get(source_id, {})
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            if (metadata.get("provider") == "xbrush" and key in {"models", "params"}) or (not _nonempty_option_value(value) and not (metadata.get("provider") == "openai" and key == "model")):
                continue
            if metadata.get("provider") == "xbrush" and key == "model" and source_id == "xbrush":
                continue
            options[key] = deepcopy(value)
            sources[key] = "binding_set"
    if operation:
        for source in (all_options.get(alias, {}), all_options.get(engine_id, {})):
            if not isinstance(source, dict):
                continue
            models = source.get("models")
            if isinstance(models, dict) and _nonempty_option_value(models.get(operation)):
                options["model"] = deepcopy(models[operation])
                sources["model"] = "binding_set_operation"
            params = source.get("params")
            scoped = params.get(operation) if isinstance(params, dict) else None
            if isinstance(scoped, dict):
                options["provider_params"] = {**(options.get("provider_params") if isinstance(options.get("provider_params"), dict) else {}), **deepcopy(scoped)}
                sources["provider_params"] = "binding_set_operation"
    return provider_options(options), {k: v for k, v in sources.items() if k not in CONTROLS}


@lru_cache(maxsize=128)
def _option_validator(schema_json: str):
    from jsonschema import Draft202012Validator
    schema = json.loads(schema_json)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _validate_options(options: dict[str, Any], fields: dict[str, Any]) -> list[dict[str, str]]:
    from jsonschema.exceptions import SchemaError
    import math

    # Cache schema compilation, not request validation or request values.
    schema = {"type": "object", "properties": fields, "additionalProperties": True}
    try:
        validator = _option_validator(json.dumps(schema, sort_keys=True))
    except SchemaError:
        return [{"field": "options", "message": "Dependency option schema is invalid"}]
    errors = [{"field": ".".join(str(part) for part in error.absolute_path) or "options",
               "message": "Invalid option constraint: " + str(error.validator)}
              for error in validator.iter_errors(options)]
    # Python accepts non-finite floats; JSON provider contracts do not.
    def finite(value: Any, path: str) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            errors.append({"field": path, "message": "Expected a finite JSON number"})
        elif isinstance(value, dict):
            for key, child in value.items():
                finite(child, path + "." + str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                finite(child, path + "." + str(index))
    finite(options, "options")
    return errors


@dataclass(frozen=True)
class ResolvedGenerateConfiguration:
    route: Any
    options: dict[str, Any]
    option_sources: dict[str, str]
    errors: list[dict[str, str]]

    def public_payload(self) -> dict[str, Any]:
        metadata = getattr(self.route, "metadata", {}) or {}
        options = public_options(self.options)
        payload = {
            "engine_id": getattr(self.route, "engine_id", None),
            "route_id": getattr(self.route, "route_id", None),
            "target_ref": getattr(self.route, "target_ref", None),
            "provider": metadata.get("provider"),
            "model": options.get("model"),
            "model_source": self.option_sources.get("model"),
            "options": options,
            "option_sources": {k: self.option_sources[k] for k in options},
        }
        for key in ("auth_mode", "oauth_profile_id", "oauth_responses_model"):
            if key in options:
                payload[key] = options[key]
        if getattr(self.route, "target_ref", None) == "openai_generate_image":
            oauth = str(options.get("auth_mode") or options.get("auth_method") or "auto").strip().lower() in {"oauth", "device_code"}
            payload["model_selection_mode"] = "service_managed" if oauth else "explicit_model" if options.get("auth_mode") == "api_key" else "auth_dependent"
            # Configuration is a request, never evidence of the served version.
            payload["served_image_model"] = None
            payload["model_selection_verified"] = False
        if metadata.get("operation"):
            payload["operation"] = metadata["operation"]
        return payload

    def readiness_payload(self) -> dict[str, Any] | None:
        required = _required_route_options(self.route)
        # Retain existing diagnostic fields, but derive them from executable
        # resolution. Defaults live in effective_configuration, not this view.
        explicit = {k: v for k, v in self.options.items() if self.option_sources[k] in {"request", "binding_set", "binding_set_operation"}}
        if not required and not explicit:
            return None
        metadata = getattr(self.route, "metadata", {}) or {}
        scoped = metadata.get("provider") == "xbrush" and metadata.get("operation")
        payload = {"required_options": required, "resolved_options": public_options(explicit),
                   "missing_options": [k for k in required if not _nonempty_option_value(self.options.get(k))],
                   "source": "binding_set_operation" if scoped else "binding_set"}
        if scoped:
            payload["operation"] = metadata["operation"]
        return payload


def resolve_generate_configuration(
    route: Any,
    *,
    binding_payload: Mapping[str, Any] | None = None,
    request_options: Mapping[str, Any] | None = None,
) -> ResolvedGenerateConfiguration:
    """Request > operation-scoped saved > saved > route > admitted manual defaults.

    Connection defaults are intentionally not materialized: credential/endpoint
    owners may resolve a user environment or OAuth transport at invocation time.
    Their documented fallbacks remain available in selected_options.fields.
    """
    metadata = getattr(route, "metadata", {}) or {}
    fields = _route_option_schema(route)
    target = str(getattr(route, "target_ref", ""))
    admitted_defaults = (*_EXECUTION_DEFAULT_FIELDS.get(target, ()), "model")
    options = {k: deepcopy(fields[k]["default"]) for k in admitted_defaults
               if k in fields and "default" in fields[k]}
    sources = {k: "utcp_manual_default" for k in options}
    defaults = dict(metadata.get("default_options") or {})
    if metadata.get("model"):
        defaults["model"] = metadata["model"]
    options.update(defaults)
    sources.update({k: "route_metadata" for k in defaults})
    saved, saved_sources = _saved_options(route, binding_payload)
    options.update(saved)
    sources.update(saved_sources)
    request = provider_options(request_options)
    for key, value in request.items():
        if key == "provider_params" and isinstance(value, dict):
            options[key] = {**(options.get(key) if isinstance(options.get(key), dict) else {}), **deepcopy(value)}
        else:
            options[key] = deepcopy(value)
        sources[key] = "request"
    if target == "openai_generate_image" and sources.get("model") in {"route_metadata", "utcp_manual_default"}:
        auth = str(options.get("auth_mode") or options.get("auth_method") or "auto").strip().lower()
        if auth in {"oauth", "device_code"}:
            from kait_os_main.tools.utcp_locator import get_utcp_input_default
            options["model"] = get_utcp_input_default(target, "model", auth_mode=auth)
            sources["model"] = "auth_default"
    # Preserve the established Lyria conditional default in the resolution
    # owner, rather than silently replacing the displayed model in an adapter.
    if target == "google_lyria_generate_music" and sources.get("model") in {"route_metadata", "utcp_manual_default"}:
        if options.get("response_mime_type") == "audio/wav" or options.get("duration_seconds", 30) != 30:
            options["model"] = "lyria-3-pro-preview"
            sources["model"] = "route_metadata"
    if target == "xai_imagine_video" and "duration_seconds" in options and sources.get("duration") == "utcp_manual_default":
        options.pop("duration", None)
        sources.pop("duration", None)
    from .adapters import configuration_option_constraints
    validation_fields = dict(fields)
    for key, constraint in configuration_option_constraints(route, options).items():
        validation_fields[key] = {**validation_fields.get(key, {}), **constraint}
    errors = _validate_options(options, validation_fields)
    if metadata.get("strict_options") and options.keys() - validation_fields.keys():
        # Reject unrecognized fields before a request can be snapshotted for
        # background execution. Never echo caller-provided keys or values.
        errors.append({"field": "options", "message": "Use declared options only; configure credentials in KAIT settings"})
    if errors:
        from .adapters import configuration_option_errors
        explanations = configuration_option_errors(route, options, {error["field"] for error in errors})
        for error in errors:
            if error["field"] in explanations:
                error["message"] = explanations[error["field"]]
    return ResolvedGenerateConfiguration(route, options, sources, errors)
