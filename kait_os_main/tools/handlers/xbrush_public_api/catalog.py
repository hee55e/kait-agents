from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from kait_os_main.utils.json_utils import clone_json_value

DEFAULT_CATALOG_TTL_SECONDS = 300.0
MAX_MODELS = 200
MAX_PARAMS_PER_MODEL = 128
_ALLOWED_PARAM_TYPES = {"string", "number", "boolean", "string[]"}
_OPERATION_CONTRACTS: dict[str, tuple[str, str]] = {
    "image_generate": ("image", "generate"),
    "image_edit": ("image", "edit"),
    "image_upscale": ("image", "upscale"),
    "image_background_remove": ("image", "remove_bg"),
    "video_generate": ("video", "i2v"),
    "video_upscale": ("video", "upscale"),
}

_URL_PARAM_NAMES = {
    "imageurl",
    "maskurl",
    "referenceimageurls",
}
_URL_PARAM_SUFFIXES = ("url", "urls")


_PROVIDER_PARAM_ALIASES = {
    "aspect_ratio": "aspectRatio",
    "image_count": "imageCount",
    "output_format": "outputFormat",
    "generate_audio": "generateAudio",
    "negative_prompt": "negativePrompt",
    "reference_image_urls": "referenceImageUrls",
    "mask_url": "maskUrl",
    "image_url": "imageUrl",
}
_SIZE_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")
_SCHEMA_DETAIL_KEYS = ("name", "type", "required", "default", "enum", "min", "max", "maxItems", "format")


def _clone_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    cloned = clone_json_value(value)
    if not isinstance(cloned, dict):  # pragma: no cover - dict input invariant
        raise TypeError("JSON object clone must remain an object")
    return cloned


def _clone_catalog_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_clone_json_dict(model) for model in models]


class XBrushCatalogError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "MODEL_SCHEMA_VALIDATION_FAILED",
        detail: dict[str, Any] | None = None,
        schema_mismatch: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = _clone_json_dict(detail) if isinstance(detail, dict) else {}
        self.schema_mismatch = bool(schema_mismatch)

    def public_detail(self) -> dict[str, Any]:
        return {
            **_clone_json_dict(self.detail),
            "schema_mismatch": self.schema_mismatch,
        }


_cache_lock = asyncio.Lock()
_cache_models: list[dict[str, Any]] | None = None
_cache_expires_at = 0.0
_cache_fetched_at: str | None = None
_cache_source: str | None = None


def reset_model_catalog_cache() -> None:
    global _cache_models, _cache_expires_at, _cache_fetched_at, _cache_source
    _cache_models = None
    _cache_expires_at = 0.0
    _cache_fetched_at = None
    _cache_source = None


def operation_contract(operation: str) -> tuple[str, str]:
    normalized = str(operation or "").strip().lower()
    contract = _OPERATION_CONTRACTS.get(normalized)
    if contract is None:
        raise XBrushCatalogError(f"Unsupported XBRUSH operation: {operation}")
    return contract


def _require_nonempty_string(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise XBrushCatalogError(f"XBRUSH model catalog field {field} must be a non-empty string")
    return value.strip()


def _validate_param(raw: Any, *, model_id: str, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise XBrushCatalogError(f"XBRUSH model {model_id} params[{index}] must be an object")
    param = _clone_json_dict(raw)
    name = _require_nonempty_string(param.get("name"), field=f"{model_id}.params[{index}].name")
    param_type = _require_nonempty_string(param.get("type"), field=f"{model_id}.{name}.type")
    if param_type not in _ALLOWED_PARAM_TYPES:
        raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name} has unsupported type {param_type}")
    required = param.get("required", False)
    if not isinstance(required, bool):
        raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name}.required must be boolean")
    param["name"] = name
    param["type"] = param_type
    param["required"] = required

    enum = param.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or not enum or len(enum) > 256:
            raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name}.enum is invalid")
        if any(isinstance(item, (dict, list)) or item is None for item in enum):
            raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name}.enum must contain scalar values")

    for bound in ("min", "max"):
        value = param.get(bound)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name}.{bound} must be numeric")
    if param.get("min") is not None and param.get("max") is not None and param["min"] > param["max"]:
        raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name} has min greater than max")

    max_items = param.get("maxItems")
    if max_items is not None and (isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 0):
        raise XBrushCatalogError(f"XBRUSH model {model_id} parameter {name}.maxItems must be a non-negative integer")
    return param


def validate_model_catalog(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_MODELS:
        raise XBrushCatalogError(f"XBRUSH /models must return a non-empty array with at most {MAX_MODELS} records")
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise XBrushCatalogError(f"XBRUSH /models[{index}] must be an object")
        model = _clone_json_dict(item)
        model_id = _require_nonempty_string(model.get("id"), field=f"models[{index}].id")
        if model_id in seen:
            raise XBrushCatalogError(f"XBRUSH /models contains duplicate model id {model_id}")
        seen.add(model_id)
        model["id"] = model_id
        model["displayName"] = _require_nonempty_string(
            model.get("displayName") or model_id,
            field=f"{model_id}.displayName",
        )
        raw_domain = model.get("domain")
        if raw_domain is not None:
            model["domain"] = _require_nonempty_string(raw_domain, field=f"{model_id}.domain").lower()
        model["featureType"] = _require_nonempty_string(
            model.get("featureType"), field=f"{model_id}.featureType"
        ).lower()
        params = model.get("params")
        if not isinstance(params, list) or len(params) > MAX_PARAMS_PER_MODEL:
            raise XBrushCatalogError(
                f"XBRUSH model {model_id}.params must be an array with at most {MAX_PARAMS_PER_MODEL} records"
            )
        model["params"] = [_validate_param(param, model_id=model_id, index=i) for i, param in enumerate(params)]
        pricing = model.get("pricing")
        if pricing is not None and not isinstance(pricing, dict):
            raise XBrushCatalogError(f"XBRUSH model {model_id}.pricing must be an object when present")
        validated.append(model)
    return validated


async def get_model_catalog(
    fetcher: Callable[[], Awaitable[Any]],
    *,
    ttl_seconds: float = DEFAULT_CATALOG_TTL_SECONDS,
    source: str = "https://api.xbrush.ai/v1/models",
    force_refresh: bool = False,
) -> dict[str, Any]:
    global _cache_models, _cache_expires_at, _cache_fetched_at, _cache_source
    ttl = float(ttl_seconds)
    if not 1.0 <= ttl <= 3600.0:
        raise XBrushCatalogError("catalog_ttl_seconds must be between 1 and 3600")
    now = time.monotonic()
    if not force_refresh and _cache_models is not None and now < _cache_expires_at:
        return {
            "models": _clone_catalog_models(_cache_models),
            "fetched_at": _cache_fetched_at,
            "source": _cache_source,
            "cache": "hit",
        }
    async with _cache_lock:
        now = time.monotonic()
        if not force_refresh and _cache_models is not None and now < _cache_expires_at:
            return {
                "models": _clone_catalog_models(_cache_models),
                "fetched_at": _cache_fetched_at,
                "source": _cache_source,
                "cache": "hit",
            }
        # Deliberately do not return an expired snapshot when refresh fails. The
        # dynamic provider schema is request validation authority and must fail closed.
        raw = await fetcher()
        models = validate_model_catalog(raw)
        fetched_at = datetime.now(timezone.utc).isoformat()
        _cache_models = _clone_catalog_models(models)
        _cache_expires_at = time.monotonic() + ttl
        _cache_fetched_at = fetched_at
        _cache_source = source
        return {
            "models": _clone_catalog_models(models),
            "fetched_at": fetched_at,
            "source": source,
            "cache": "refresh",
        }


def _infer_domain(model: dict[str, Any]) -> str | None:
    raw_domain = model.get("domain")
    if isinstance(raw_domain, str) and raw_domain.strip():
        return raw_domain.strip().lower()
    feature_type = str(model.get("featureType") or "").strip().lower()
    if feature_type in {"generate", "edit", "remove_bg"}:
        return "image"
    if feature_type == "i2v":
        return "video"
    if feature_type == "upscale":
        param_names = {
            str(item.get("name") or "").strip()
            for item in model.get("params", [])
            if isinstance(item, dict)
        }
        if "requestId" in param_names:
            return "video"
        if "imageUrl" in param_names:
            return "image"
    return None


def is_url_parameter(definition: dict[str, Any]) -> bool:
    if str(definition.get("format") or "").strip().lower() == "url":
        return True
    name = str(definition.get("name") or "").strip()
    normalized = name.lower()
    return normalized in _URL_PARAM_NAMES or normalized.endswith(_URL_PARAM_SUFFIXES)



def project_model_parameter_schema(model: dict[str, Any]) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for raw in model.get("params", []):
        if not isinstance(raw, dict):
            continue
        item = {key: clone_json_value(raw[key]) for key in _SCHEMA_DETAIL_KEYS if key in raw}
        if item.get("name"):
            projected.append(item)
    return projected


def _model_schema_detail(
    model: dict[str, Any],
    *,
    operation: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    supported = project_model_parameter_schema(model)
    names = [str(item["name"]) for item in supported]
    detail: dict[str, Any] = {
        "model": model.get("id"),
        "operation": operation,
        "supported_parameter_names": names,
        "supported_parameters": supported,
        "sizing_parameters": [
            name for name in names if name in {"width", "height", "aspectRatio", "resolution", "scale"}
        ],
    }
    if extra:
        detail.update(_clone_json_dict(extra))
    return detail


def _model_schema_error(
    message: str,
    model: dict[str, Any],
    *,
    operation: str,
    code: str = "MODEL_SCHEMA_VALIDATION_FAILED",
    schema_mismatch: bool = True,
    extra: dict[str, Any] | None = None,
) -> XBrushCatalogError:
    return XBrushCatalogError(
        message,
        code=code,
        detail=_model_schema_detail(model, operation=operation, extra=extra),
        schema_mismatch=schema_mismatch,
    )


def filter_models(models: list[dict[str, Any]], *, operation: str | None = None) -> list[dict[str, Any]]:
    if not operation:
        return _clone_catalog_models(models)
    domain, feature_type = operation_contract(operation)
    return [
        _clone_json_dict(model)
        for model in models
        if _infer_domain(model) == domain and model.get("featureType") == feature_type
    ]


def get_model_for_operation(models: list[dict[str, Any]], *, operation: str, model_id: str) -> dict[str, Any]:
    domain, feature_type = operation_contract(operation)
    normalized_model_id = str(model_id or "").strip()
    for model in models:
        if model.get("id") != normalized_model_id:
            continue
        if _infer_domain(model) != domain or model.get("featureType") != feature_type:
            raise XBrushCatalogError(
                f"XBRUSH model {normalized_model_id} is not compatible with operation {operation}",
                code="MODEL_OPERATION_MISMATCH",
                detail=_model_schema_detail(model, operation=operation),
                schema_mismatch=True,
            )
        return _clone_json_dict(model)
    raise XBrushCatalogError(
        f"Unknown XBRUSH model for operation {operation}: {normalized_model_id}",
        code="UNKNOWN_MODEL",
        detail={
            "model": normalized_model_id,
            "operation": operation,
            "available_models": [
                str(model.get("id"))
                for model in filter_models(models, operation=operation)
                if model.get("id")
            ],
        },
        schema_mismatch=True,
    )


def _validate_url(value: str, *, field: str) -> str:
    candidate = value.strip()
    if len(candidate) > 2048:
        raise XBrushCatalogError(f"{field} exceeds the 2048 character URL limit")
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise XBrushCatalogError(f"{field} must be a public http(s) URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise XBrushCatalogError(f"{field} must be a public http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise XBrushCatalogError(f"{field} must not contain embedded URL credentials")
    hostname = parsed.hostname.strip().lower().rstrip(".")
    if hostname in {"localhost", "localhost.localdomain", "metadata.google.internal"} or hostname.endswith(
        ".localhost"
    ):
        raise XBrushCatalogError(f"{field} must not target a local or private network host")
    try:
        address = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        address = None
    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    ):
        raise XBrushCatalogError(f"{field} must not target a local or private network address")
    if port is not None and not 1 <= port <= 65535:
        raise XBrushCatalogError(f"{field} contains an invalid URL port")
    return candidate


def normalize_model_params(
    models: list[dict[str, Any]],
    *,
    operation: str,
    model_id: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(params, dict):
        raise XBrushCatalogError("XBRUSH provider params must be an object")
    model = get_model_for_operation(models, operation=operation, model_id=model_id)
    definitions = {str(item["name"]): item for item in model.get("params", [])}
    normalized = _clone_json_dict(params)
    unsupported_aliases: list[dict[str, str]] = []

    for alias, target in _PROVIDER_PARAM_ALIASES.items():
        if alias not in normalized:
            continue
        if target not in definitions:
            unsupported_aliases.append({"alias": alias, "target": target})
        elif target not in normalized:
            normalized[target] = normalized[alias]
        normalized.pop(alias, None)

    if "size" in normalized:
        raw_size = normalized.pop("size")
        match = _SIZE_RE.fullmatch(raw_size) if isinstance(raw_size, str) else None
        if match is None:
            raise _model_schema_error(
                f'XBRUSH size for {model_id} must use the "WIDTHxHEIGHT" format',
                model,
                operation=operation,
                code="INVALID_SIZE_ALIAS",
                schema_mismatch=False,
                extra={"unsupported_fields": ["size"], "received": raw_size},
            )
        if not {"width", "height"}.issubset(definitions):
            unsupported_aliases.append({"alias": "size", "target": "width+height"})
        else:
            width, height = (int(match.group(1)), int(match.group(2)))
            normalized.setdefault("width", width)
            normalized.setdefault("height", height)

    if unsupported_aliases:
        aliases = [item["alias"] for item in unsupported_aliases]
        raise _model_schema_error(
            f"Unsupported XBRUSH parameter alias(es) for {model_id}: {', '.join(aliases)}",
            model,
            operation=operation,
            code="UNSUPPORTED_PARAMETER_ALIAS",
            extra={
                "unsupported_fields": aliases,
                "unsupported_aliases": unsupported_aliases,
            },
        )
    return normalized, model


def validate_model_params(
    models: list[dict[str, Any]],
    *,
    operation: str,
    model_id: str,
    params: dict[str, Any],
    validate_urls: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(params, dict):
        raise XBrushCatalogError("XBRUSH provider params must be an object")
    model = get_model_for_operation(models, operation=operation, model_id=model_id)
    definitions = {str(item["name"]): item for item in model.get("params", [])}
    unknown = sorted(set(params) - set(definitions))
    if unknown:
        raise _model_schema_error(
            f"Unsupported XBRUSH parameter(s) for {model_id}: {', '.join(unknown)}",
            model,
            operation=operation,
            code="UNSUPPORTED_MODEL_PARAMETER",
            extra={"unsupported_fields": unknown},
        )

    normalized: dict[str, Any] = {}
    for name, definition in definitions.items():
        if name in params:
            value = params[name]
        elif "default" in definition:
            value = clone_json_value(definition["default"])
        elif definition.get("required"):
            raise _model_schema_error(
                f"Missing required XBRUSH parameter {name} for model {model_id}",
                model,
                operation=operation,
                code="MISSING_REQUIRED_PARAMETER",
                extra={"missing_fields": [name]},
            )
        else:
            continue

        param_type = definition["type"]
        if param_type == "string":
            if not isinstance(value, str):
                raise _model_schema_error(
                    f"XBRUSH parameter {name} must be a string",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_TYPE",
                    extra={"parameter": name, "expected_type": param_type, "received_type": type(value).__name__},
                )
            value = value.strip()
            if definition.get("required") and not value:
                raise _model_schema_error(
                    f"XBRUSH parameter {name} must not be empty",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_VALUE",
                    extra={"parameter": name},
                )
            if validate_urls and is_url_parameter(definition):
                try:
                    value = _validate_url(value, field=name)
                except XBrushCatalogError as exc:
                    raise _model_schema_error(
                        str(exc),
                        model,
                        operation=operation,
                        code="INVALID_PARAMETER_URL",
                        schema_mismatch=False,
                        extra={"parameter": name},
                    ) from exc
        elif param_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise _model_schema_error(
                    f"XBRUSH parameter {name} must be a number",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_TYPE",
                    extra={"parameter": name, "expected_type": param_type, "received_type": type(value).__name__},
                )
            if definition.get("min") is not None and value < definition["min"]:
                raise _model_schema_error(
                    f"XBRUSH parameter {name} is below minimum {definition['min']}",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_VALUE",
                    extra={"parameter": name, "minimum": definition["min"]},
                )
            if definition.get("max") is not None and value > definition["max"]:
                raise _model_schema_error(
                    f"XBRUSH parameter {name} is above maximum {definition['max']}",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_VALUE",
                    extra={"parameter": name, "maximum": definition["max"]},
                )
        elif param_type == "boolean":
            if not isinstance(value, bool):
                raise _model_schema_error(
                    f"XBRUSH parameter {name} must be boolean",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_TYPE",
                    extra={"parameter": name, "expected_type": param_type, "received_type": type(value).__name__},
                )
        elif param_type == "string[]":
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise _model_schema_error(
                    f"XBRUSH parameter {name} must be an array of strings",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_TYPE",
                    extra={"parameter": name, "expected_type": param_type, "received_type": type(value).__name__},
                )
            max_items = definition.get("maxItems")
            if max_items is not None and len(value) > max_items:
                raise _model_schema_error(
                    f"XBRUSH parameter {name} exceeds maxItems={max_items}",
                    model,
                    operation=operation,
                    code="INVALID_PARAMETER_VALUE",
                    extra={"parameter": name, "maxItems": max_items},
                )
            if validate_urls and is_url_parameter(definition):
                try:
                    value = [_validate_url(item, field=f"{name}[]") for item in value]
                except XBrushCatalogError as exc:
                    raise _model_schema_error(
                        str(exc),
                        model,
                        operation=operation,
                        code="INVALID_PARAMETER_URL",
                        schema_mismatch=False,
                        extra={"parameter": name},
                    ) from exc

        enum = definition.get("enum")
        if enum is not None and value not in enum:
            raise _model_schema_error(
                f"XBRUSH parameter {name} must be one of {enum}",
                model,
                operation=operation,
                code="INVALID_PARAMETER_ENUM",
                extra={
                    "parameter": name,
                    "allowed_values": clone_json_value(enum),
                    "received": value,
                },
            )
        normalized[name] = value
    return normalized, model


__all__ = [
    "DEFAULT_CATALOG_TTL_SECONDS",
    "XBrushCatalogError",
    "filter_models",
    "get_model_catalog",
    "get_model_for_operation",

    "is_url_parameter",
    "normalize_model_params",
    "operation_contract",
    "project_model_parameter_schema",
    "reset_model_catalog_cache",
    "validate_model_catalog",
    "validate_model_params",
]
