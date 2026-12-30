"""
cURL parsed payload -> UTCP manual builder.
"""

import re
from typing import Any, Callable, cast
from urllib.parse import parse_qs, urlparse

from kait_os_main.utils.json_utils import clone_json_value

from .base import UTCP_TEMPLATE


def build_utcp_from_parsed_curl(
    parsed: dict[str, Any],
    service_name: str | None,
    category: str | None,
    sanitize_name: Callable[[str], str],
) -> dict[str, Any]:
    """Build a UTCP manual from normalized cURL parsing output."""
    manual = cast(dict[str, Any], clone_json_value(UTCP_TEMPLATE))
    parsed_url = urlparse(parsed["url"])

    manual["name"] = _build_tool_name(parsed_url, parsed["method"], service_name, sanitize_name)
    manual["display_name"] = manual["name"].replace("_", " ").title()
    manual["description"] = f"{parsed['method']} request to {parsed_url.path}"
    manual["category"] = category or "utility"

    manual["tool_provider"]["url_template"] = f"{parsed_url.scheme}://{parsed_url.netloc}{parsed_url.path}"
    manual["tool_provider"]["http_method"] = parsed["method"]

    headers, env_keys = _build_headers_and_env_keys(parsed.get("headers", {}), set(parsed.get("env_keys", [])))
    manual["tool_provider"]["headers"] = headers

    if parsed_url.query:
        query_template, query_properties = _build_query_template(parsed_url.query)
        manual["tool_provider"]["query"] = query_template
        manual["inputs"]["properties"].update(query_properties)

    if parsed.get("body"):
        body_template, body_properties = _build_body_template(parsed["body"])
        manual["tool_provider"]["body_template"] = body_template
        manual["inputs"]["properties"].update(body_properties)

    manual["env_keys"] = sorted(env_keys)
    return manual


def _build_tool_name(parsed_url, method: str, service_name: str | None, sanitize_name: Callable[[str], str]) -> str:
    path_parts = [p for p in parsed_url.path.split("/") if p and not p.startswith("{")]
    suffix = "_".join(path_parts[-2:])
    if service_name:
        raw_name = f"{service_name}_{method.lower()}_{suffix}"
    else:
        host_parts = parsed_url.netloc.split(".")
        api_name = host_parts[1] if len(host_parts) > 2 else host_parts[0]
        raw_name = f"{api_name}_{method.lower()}_{suffix}"
    return sanitize_name(raw_name)


def _build_headers_and_env_keys(headers: dict[str, str], env_keys: set[str]) -> tuple[dict[str, str], set[str]]:
    converted_headers: dict[str, str] = {}
    for name, value in headers.items():
        converted_value = re.sub(r"\$\{?(\w+)\}?", r"${env.\1}", value)
        converted_headers[name] = converted_value
        for match in re.finditer(r"\$\{env\.(\w+)\}", converted_value):
            env_keys.add(match.group(1))
    return converted_headers, env_keys


def _build_query_template(query: str) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    query_dict = parse_qs(query)
    query_template: dict[str, str] = {}
    properties: dict[str, dict[str, Any]] = {}
    for key, values in query_dict.items():
        query_template[key] = f"${{inputs.{key}}}"
        properties[key] = {
            "type": "string",
            "description": f"Query parameter: {key}",
            "default": values[0] if values else "",
        }
    return query_template, properties


def _build_body_template(body: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    body_template: dict[str, str] = {}
    properties: dict[str, dict[str, Any]] = {}
    for key, value in body.items():
        body_template[key] = f"${{inputs.{key}}}"
        properties[key] = {
            "type": _infer_schema_type(value),
            "description": f"Request body field: {key}",
        }
    return body_template, properties


def _infer_schema_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"
