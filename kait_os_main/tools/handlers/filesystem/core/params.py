"""Filesystem handler parameter normalization (SSOT)."""

from __future__ import annotations

import codecs
from functools import lru_cache
import re
from typing import Any

from kait_os_main.tools.handlers.common.coercion import coerce_bool, coerce_int
from .errors import FS_VALIDATION_FAILED

_DEPRECATED_PARAM_ALIASES: dict[str, str] = {
    "file_path": "path",
    "source_path": "source",
    "destination_path": "destination",
    "show_hidden": "include_hidden",
    "search_mode": "search_preset",
}
_RUNTIME_TRACE_KEYS = {"trace_id", "execution_id", "request_id"}
_RUNTIME_OPTIONAL_KEYS = {"profile", "view", "include_normalized_size"}
_DESCRIPTION_REPAIR_DECLARED_TOOLS = {"grep", "glob", "glob_files", "search_files"}
_DESCRIPTION_ASSIGNMENT_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*$")
_DESCRIPTION_PATTERN_TOKEN_RE = re.compile(r"^\S+$")
_MAX_DESCRIPTION_PATTERN_LENGTH = 256


def _apply_nested_options_aliases(normalized: dict[str, Any]) -> None:
    """Flatten options.* aliases into canonical top-level keys (top-level wins)."""
    options = normalized.get("options")
    if not isinstance(options, dict):
        return

    guardrails = options.get("guardrails")
    if isinstance(guardrails, dict):
        for key in ("max_nodes", "max_total_bytes", "time_budget_ms", "max_results", "profile"):
            if (key not in normalized or normalized.get(key) is None) and guardrails.get(key) is not None:
                normalized[key] = guardrails.get(key)

    output = options.get("output")
    if isinstance(output, dict):
        for key in (
            "view",
            "include_normalized_size",
            "max_output_chars",
            "context_lines",
            "before_context",
            "after_context",
            "only_matching",
        ):
            if (key not in normalized or normalized.get(key) is None) and output.get(key) is not None:
                normalized[key] = output.get(key)

    read = options.get("read")
    if isinstance(read, dict):
        for key in ("mode", "max_lines", "offset", "limit", "encoding", "normalize_newlines"):
            if (key not in normalized or normalized.get(key) is None) and read.get(key) is not None:
                normalized[key] = read.get(key)


def _build_param_validation_error_payload(
    *,
    field: str,
    message: str,
    expected: str,
    provided: Any | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {"field": field, "expected": expected}
    return {
        "error": message,
        "error_code": FS_VALIDATION_FAILED,
        "detail": detail,
        "field": field,
        "expected": expected,
    }


def parse_text_encoding_param(
    value: Any,
    *,
    default: str = "utf-8",
    allow_auto: bool = False,
    auto_value: str = "auto",
    field: str = "encoding",
) -> tuple[str, dict[str, Any] | None]:
    encoding = str(default if value is None else value).strip() or default
    if allow_auto and encoding.lower() == "auto":
        return auto_value, None

    try:
        codecs.lookup(encoding)
    except LookupError:
        expected = "registered Python text encoding such as utf-8, utf-8-sig, or cp949"
        if allow_auto:
            expected += ", or auto"
        return encoding, _build_param_validation_error_payload(
            field=field,
            message="Unknown encoding.",
            expected=expected,
            provided=encoding,
        )
    return encoding, None


def coerce_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def coerce_str_list(value: Any, default: list[str] | None = None) -> list[str]:
    if value is None:
        return list(default or [])

    if isinstance(value, list):
        return [str(item) for item in value if item is not None]

    if isinstance(value, tuple):
        return [str(item) for item in value if item is not None]

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return list(default or [])
        if "," in text:
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]

    return [str(value)]


def _raise_if_deprecated_alias_used(params: dict[str, Any]) -> None:
    for alias, canonical in _DEPRECATED_PARAM_ALIASES.items():
        if alias in params and params.get(alias) is not None:
            raise ValueError(
                f"Deprecated parameter '{alias}' is not supported. Use '{canonical}' only.",
            )


def normalize_common_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize primitive coercions for filesystem tools."""
    normalized: dict[str, Any] = dict(params or {})
    _raise_if_deprecated_alias_used(normalized)
    _apply_nested_options_aliases(normalized)
    if "include_hidden" in normalized:
        normalized["include_hidden"] = coerce_bool(normalized.get("include_hidden"), default=False)

    return normalized


def resolve_handler_invocation(*args: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Resolve deprecated/modern invocation styles into raw (params, context)."""
    params: dict[str, Any] = {}

    context = kwargs.get("context")
    if context is None:
        context = kwargs.get("_context")

    provided_params = kwargs.get("params")
    if isinstance(provided_params, dict):
        params.update(provided_params)

    if args:
        first = args[0]
        if isinstance(first, dict):
            params.update(first)
        elif isinstance(first, list):
            params.setdefault("paths", first)
        elif isinstance(first, str):
            params.setdefault("path", first)
        elif first is not None:
            params.setdefault("value", first)

    if len(args) > 1:
        second = args[1]
        if context is None and isinstance(second, dict):
            context = second
        elif not isinstance(second, dict) and second is not None:
            params.setdefault("item_name", second)

    for key, value in kwargs.items():
        if key in {"context", "_context", "params"}:
            continue
        params[key] = value

    return params, context


@lru_cache(maxsize=256)
def _load_declared_param_keys_from_manual(tool_name: str, schema_aliases: tuple[str, ...]) -> tuple[str, ...]:
    try:
        from kait_os_main.tools.tool_registry import get_utcp_manual
    except Exception:
        return ()

    candidate_names = [tool_name]
    candidate_names.extend(alias for alias in schema_aliases if alias)

    for candidate in candidate_names:
        manual = get_utcp_manual(candidate, enforce_policy=False)
        if not isinstance(manual, dict):
            continue
        schema = manual.get("inputs") or manual.get("parameters") or {}
        if not isinstance(schema, dict):
            continue
        properties = schema.get("properties")
        if not isinstance(properties, dict) or not properties:
            continue
        return tuple(sorted(str(key) for key in properties.keys() if str(key)))

    return ()


def resolve_declared_param_keys(
    tool_name: str,
    *,
    schema_aliases: tuple[str, ...] = (),
    explicit_allowed_params: tuple[str, ...] = (),
) -> set[str]:
    """Resolve allowed parameter keys from manual schema + explicit allowlist."""
    declared = set(explicit_allowed_params)
    declared.update(_load_declared_param_keys_from_manual(tool_name, schema_aliases))
    return {str(key) for key in declared if str(key)}


def _parse_description_assignments(value: Any) -> dict[str, str]:
    if not isinstance(value, str):
        return {}

    segments = [segment.strip() for segment in re.split(r"[\n;]+", value) if segment.strip()]
    if not segments:
        return {}

    assignments: dict[str, str] = {}
    for segment in segments:
        match = _DESCRIPTION_ASSIGNMENT_RE.fullmatch(segment)
        if match is None:
            return {}
        key = match.group(1).strip()
        assigned_value = match.group(2).strip()
        if not key or not assigned_value or key in assignments:
            return {}
        assignments[key] = assigned_value
    return assignments


def _parse_description_pattern_candidate(value: Any) -> str | None:
    if not isinstance(value, str):
        return None

    candidate = value.strip()
    if not candidate or len(candidate) > _MAX_DESCRIPTION_PATTERN_LENGTH:
        return None
    if _DESCRIPTION_PATTERN_TOKEN_RE.fullmatch(candidate) is None:
        return None
    return candidate


def repair_known_param_misbindings(
    params: dict[str, Any] | None,
    *,
    tool_name: str,
    allowed_keys: set[str],
) -> tuple[dict[str, Any], list[str]]:
    """Repair narrowly-scoped model mistakes without widening the public contract."""
    if not isinstance(params, dict):
        return dict(params or {}), []

    normalized = dict(params)
    if "description" not in normalized:
        return normalized, []

    if tool_name not in _DESCRIPTION_REPAIR_DECLARED_TOOLS:
        return normalized, []

    extracted = _parse_description_assignments(normalized.get("description"))
    if extracted:
        if not set(extracted.keys()).issubset(allowed_keys):
            return normalized, []
        if any(normalized.get(key) is not None for key in extracted):
            return normalized, []

        normalized.pop("description", None)
        for key, value in extracted.items():
            normalized[key] = value

        repaired_keys = ", ".join(sorted(extracted.keys()))
        warnings = [f"Normalized description field into structured params for '{tool_name}': {repaired_keys}."]
        return normalized, warnings

    if "pattern" in allowed_keys and normalized.get("pattern") is None:
        candidate = _parse_description_pattern_candidate(normalized.get("description"))
        if candidate is None:
            return normalized, []

        normalized.pop("description", None)
        normalized["pattern"] = candidate
        warnings = [f"Normalized description field into structured params for '{tool_name}': pattern."]
        return normalized, warnings

    return normalized, []


def _build_unknown_param_hint(
    params: dict[str, Any],
    *,
    declared: set[str],
    unknown: list[str],
) -> str:
    if "description" not in unknown:
        return ""

    extracted = _parse_description_assignments(params.get("description"))
    if extracted and set(extracted.keys()).issubset(declared):
        fields = ", ".join(sorted(extracted.keys()))
        return f" Use structured arguments directly ({fields}) instead of placing them in 'description'."

    if "pattern" in declared and params.get("pattern") is None:
        return " Use 'pattern' instead of 'description' for the search expression."

    return ""


def validate_declared_param_keys(
    params: dict[str, Any] | None,
    *,
    tool_name: str,
    allowed_keys: set[str],
) -> None:
    """Fail-fast when unknown parameters are provided."""
    if not isinstance(params, dict):
        return

    declared = {str(key) for key in allowed_keys if str(key)}
    if not declared:
        return
    declared_with_trace = declared | _RUNTIME_TRACE_KEYS | _RUNTIME_OPTIONAL_KEYS
    unknown = sorted(key for key in params.keys() if key not in declared_with_trace)
    if not unknown:
        return

    allowed_display = ", ".join(sorted(declared))
    unknown_display = ", ".join(unknown)
    hint = _build_unknown_param_hint(params, declared=declared, unknown=unknown)
    raise ValueError(
        f"Invalid parameter(s) for '{tool_name}': {unknown_display}. "
        f"Allowed parameters: {allowed_display or '(none)'}.{hint}"
    )


__all__ = [
    "coerce_bool",
    "coerce_int",
    "coerce_str",
    "coerce_str_list",
    "normalize_common_params",
    "parse_text_encoding_param",
    "repair_known_param_misbindings",
    "resolve_declared_param_keys",
    "resolve_handler_invocation",
    "validate_declared_param_keys",
]
