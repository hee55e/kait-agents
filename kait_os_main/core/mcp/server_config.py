"""
Canonical MCP server config helpers.

This module keeps MCP server definitions in one normalized shape across
connector registration, connector records, router sync, and runtime paths.
"""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import parse_qsl, urlparse, urlunparse

from kait_os_main.utils.json_utils import clone_json_value

_SUPPORTED_TRANSPORTS = {"stdio", "http", "sse"}
_CORE_CONFIG_KEYS = {
    "transport",
    "command",
    "args",
    "env",
    "inherit_env",
    "url",
    "mcp_server_url",
    "headers",
    "query_params",
    "connector_owned_env_keys",
    "isolate_working_directory",
}


def _normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    stringified = str(value).strip()
    return stringified or None


def _normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        normalized = _normalize_text(value)
        return [normalized] if normalized else []
    if not isinstance(value, (list, tuple, set)):
        return []

    result: list[str] = []
    for item in value:
        normalized = _normalize_text(item)
        if normalized:
            result.append(normalized)
    return result


def _normalize_query_value(value: Any) -> str | None:
    if isinstance(value, (list, tuple, set)):
        for item in value:
            normalized = _normalize_text(item)
            if normalized is not None:
                return normalized
        return None
    return _normalize_text(value)


def _normalize_string_map(value: Any, *, for_query: bool = False) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}

    normalized: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = _normalize_text(raw_key)
        if not key:
            continue
        value_text = _normalize_query_value(raw_value) if for_query else _normalize_text(raw_value)
        if value_text is None:
            continue
        normalized[key] = value_text
    return normalized


def _split_url_and_query(url: str | None) -> tuple[str | None, dict[str, str]]:
    normalized_url = _normalize_text(url)
    if not normalized_url:
        return None, {}

    parsed = urlparse(normalized_url)
    extracted_query: dict[str, str] = {}
    for raw_key, raw_value in parse_qsl(parsed.query, keep_blank_values=False):
        key = _normalize_text(raw_key)
        value_text = _normalize_text(raw_value)
        if key and value_text is not None:
            extracted_query[key] = value_text

    clean_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, "", parsed.fragment))
    return clean_url or normalized_url, extracted_query


def _infer_remote_transport(*, url: str | None, query_params: Mapping[str, str]) -> str:
    parsed = urlparse(url or "")
    scheme = (parsed.scheme or "").lower()
    if scheme in {"ws", "wss"}:
        return "sse"
    lowered_query_keys = {str(key).strip().lower() for key in query_params}
    if {"api_key", "profile"} <= lowered_query_keys:
        return "sse"
    return "http"


def normalize_mcp_server_config(server_config: Mapping[str, Any] | None) -> dict[str, Any]:
    """
    Canonicalize an MCP server config so all paths store and compare the same shape.
    """
    if not isinstance(server_config, Mapping):
        return {}

    raw = dict(server_config)
    transport = (_normalize_text(raw.get("transport")) or "").lower()
    command = _normalize_text(raw.get("command"))
    url_value = _normalize_text(raw.get("url")) or _normalize_text(raw.get("mcp_server_url"))
    clean_url, query_from_url = _split_url_and_query(url_value)
    query_params = query_from_url | _normalize_string_map(raw.get("query_params"), for_query=True)

    if transport:
        if transport == "stdio" and not command and clean_url:
            transport = _infer_remote_transport(url=clean_url, query_params=query_params)
        if transport not in _SUPPORTED_TRANSPORTS:
            raise ValueError(f"Unsupported MCP transport: {transport}")
    elif command:
        transport = "stdio"
    elif clean_url:
        transport = _infer_remote_transport(url=clean_url, query_params=query_params)
    else:
        transport = "stdio"

    passthrough: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _CORE_CONFIG_KEYS or value is None:
            continue
        passthrough[str(key)] = clone_json_value(value)

    normalized = passthrough
    normalized["transport"] = transport

    auth_type = _normalize_text(raw.get("auth_type"))
    if auth_type:
        normalized["auth_type"] = auth_type.lower()

    connector_type = _normalize_text(raw.get("connector_type"))
    if connector_type:
        normalized["connector_type"] = connector_type.lower()

    initialization_params = raw.get("initialization_params")
    if isinstance(initialization_params, Mapping):
        normalized["initialization_params"] = clone_json_value(dict(initialization_params))

    if transport == "stdio":
        if not command:
            raise ValueError("command is required for stdio transport")
        connector_owned_env_keys = _normalize_string_list(raw.get("connector_owned_env_keys"))
        if connector_owned_env_keys:
            normalized["connector_owned_env_keys"] = list(dict.fromkeys(connector_owned_env_keys))
        normalized["command"] = command
        args = _normalize_string_list(raw.get("args"))
        if args:
            normalized["args"] = args
        env = _normalize_string_map(raw.get("env"))
        if env:
            normalized["env"] = env

        if "inherit_env" in raw:
            inherit_env = raw.get("inherit_env")
            if not isinstance(inherit_env, bool):
                raise ValueError("inherit_env must be a boolean for stdio transport")
            normalized["inherit_env"] = inherit_env
        if "isolate_working_directory" in raw:
            isolate_working_directory = raw.get("isolate_working_directory")
            if not isinstance(isolate_working_directory, bool):
                raise ValueError("isolate_working_directory must be a boolean for stdio transport")
            normalized["isolate_working_directory"] = isolate_working_directory
        return normalized

    if not clean_url:
        raise ValueError("url is required for remote MCP transport")

    normalized["url"] = clean_url
    headers = _normalize_string_map(raw.get("headers"))
    if headers:
        normalized["headers"] = headers
    if query_params:
        normalized["query_params"] = query_params
    return normalized
