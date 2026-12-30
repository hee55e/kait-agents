from __future__ import annotations

import hashlib
import json
import os
import re
import time
import warnings
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.utils.json_utils import to_json_compatible


class _TokenCounterLike(Protocol):
    encoding: Any

    def count_tokens(self, text: str | list[dict[str, Any]]) -> int: ...


def _create_prompt_token_counter(model_name: str | None) -> _TokenCounterLike:
    from kait_os_main.core.llm_direct.utils.runtime.token_counter import TokenCounter

    return TokenCounter(model=model_name)


_TOOL_PAYLOAD_CAPTURE_ENABLED_ENV = "KAIT_PROVIDER_TOOL_PAYLOAD_CAPTURE_ENABLED"
_TOOL_PAYLOAD_CAPTURE_DIR_ENV = "KAIT_PROVIDER_TOOL_PAYLOAD_CAPTURE_DIR"
_DEFAULT_TOOL_PAYLOAD_CAPTURE_DIR = ".kait-runtime/provider-tool-payloads"


def _provider_json_compatible(value: object, *, _seen: set[int] | None = None) -> object:
    """Best-effort JSON view of the provider payload that is about to be sent.

    Provider SDK/Pydantic objects are dumped with alias names and null/default noise
    removed where possible so the debug footprint tracks the wire-facing request
    shape rather than Python object reprs.
    """

    if _seen is None:
        _seen = set()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    value_id = id(value)
    if value_id in _seen:
        return None
    _seen.add(value_id)
    try:
        if isinstance(value, dict):
            return {
                str(key): _provider_json_compatible(item, _seen=_seen)
                for key, item in value.items()
                if item is not None
            }
        if isinstance(value, (list, tuple, set, frozenset)):
            return [_provider_json_compatible(item, _seen=_seen) for item in value]

        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            for kwargs in (
                {"mode": "json", "by_alias": True, "exclude_none": True},
                {"by_alias": True, "exclude_none": True},
                {"exclude_none": True},
                {},
            ):
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        dumped = model_dump(**kwargs)
                except TypeError:
                    continue
                except Exception:
                    continue
                return _provider_json_compatible(dumped, _seen=_seen)

        to_dict = getattr(value, "to_dict", None)
        if callable(to_dict):
            try:
                return _provider_json_compatible(to_dict(), _seen=_seen)
            except Exception:
                pass

        return to_json_compatible(value, circular_value=None)
    finally:
        _seen.discard(value_id)


def stable_provider_json(value: object) -> str:
    compatible = _provider_json_compatible(value)
    return json.dumps(compatible, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def build_request_token_footprint(llm: object, messages: list[Any], *, model_name: str, provider: str | None = None, streaming: bool = True) -> dict[str, object]:
    """Request-local tool authority, computed without sending or formatting media.

    The receipt carries counts/digest only, never a second copy of definitions.
    It is not persisted configuration, billing usage or permission authority.
    """
    from kait_os_main.core.llm_direct.utils.runtime.token_counter import TokenCounter

    direct = getattr(llm, "provider", None)
    owner = direct if direct is not None and not isinstance(direct, str) else llm
    name_reader = getattr(owner, "get_provider_name", None)
    actual_provider = name_reader() if callable(name_reader) else None
    if not isinstance(actual_provider, str):
        actual_provider = None
    projector = getattr(owner, "get_prompt_tools_payload", None)
    known = callable(projector)
    if known:
        payload = projector(messages, streaming=streaming)
    else:
        # Unknown adapters retain a conservative declared-tools estimate. Never
        # claim zero shipped tools merely because no projection hook exists.
        config = getattr(owner, "config", None)
        payload = config.get("tools") if isinstance(config, dict) else None
    counter = TokenCounter(model=model_name, provider=actual_provider)
    serialized = stable_provider_json(payload) if payload else ""
    return {
        "provider": actual_provider,
        "requested_provider": provider,
        "tool_definition_tokens": counter.count_tokens(serialized) if serialized else 0,
        "tool_payload_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        "tools_projection_known": known,
        "count_policy": counter.COUNT_POLICY_VERSION,
    }


def _count_serialized_payload(counter: _TokenCounterLike, serialized: str) -> dict[str, object]:
    payload_bytes = serialized.encode("utf-8")
    return {
        "tokens": int(counter.count_tokens(serialized)),
        "bytes": len(payload_bytes),
        "chars": len(serialized),
        "lines": serialized.count("\n") + 1 if serialized else 0,
        "sha256_12": hashlib.sha256(payload_bytes).hexdigest()[:12],
    }


def _count_payload(counter: _TokenCounterLike, value: object) -> dict[str, object]:
    return _count_serialized_payload(counter, stable_provider_json(value))


def _raw_payload_capture_enabled() -> bool:
    return is_truthy_env_var(_TOOL_PAYLOAD_CAPTURE_ENABLED_ENV, default="false")


def _raw_payload_capture_root() -> Path:
    configured = os.getenv(_TOOL_PAYLOAD_CAPTURE_DIR_ENV)
    return Path(configured).expanduser() if configured else Path(_DEFAULT_TOOL_PAYLOAD_CAPTURE_DIR)


def _safe_slug(value: object, *, fallback: str = "payload", max_length: int = 80) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "")).strip("-._")
    return (slug or fallback)[:max_length]


def _write_raw_payload_artifact(
    *,
    serialized: str,
    counted: dict[str, object],
    artifact_kind: str,
    label: str,
    provider: str | None,
    provider_variant: str | None,
    model_name: str | None,
    request_field: str | None,
    json_path: str | None = None,
    name: str | None = None,
) -> dict[str, object]:
    root = _raw_payload_capture_root()
    root.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    provider_slug = _safe_slug(provider_variant or provider or "provider")
    kind_slug = _safe_slug(artifact_kind, fallback="payload", max_length=40)
    label_slug = _safe_slug(label, fallback="payload")
    sha = str(counted.get("sha256_12") or hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:12])
    path = root / f"{timestamp}_{time.time_ns()}_{provider_slug}_{kind_slug}_{label_slug}_{sha}.json"
    path.write_text(serialized, encoding="utf-8")
    ref: dict[str, object] = {
        "kind": artifact_kind,
        "path": str(path),
        "sha256_12": counted.get("sha256_12"),
        "tokens": counted.get("tokens"),
        "bytes": counted.get("bytes"),
        "chars": counted.get("chars"),
        "lines": counted.get("lines"),
        "provider": provider,
        "provider_variant": provider_variant or provider,
        "model": model_name,
        "request_field": request_field,
        "basis": "actual_provider_request_tools_payload",
        "serialization": "stable_provider_json",
    }
    if json_path is not None:
        ref["json_path"] = json_path
    if name is not None:
        ref["name"] = name
    return ref


def _capture_raw_payload_artifacts(
    *,
    counter: _TokenCounterLike,
    tools_payload: object,
    payload_counted: dict[str, object],
    rows: list[dict[str, object]],
    provider: str | None,
    provider_variant: str | None,
    model_name: str | None,
    request_field: str | None,
) -> dict[str, object]:
    payload_serialized = stable_provider_json(tools_payload)
    payload_ref = _write_raw_payload_artifact(
        serialized=payload_serialized,
        counted=payload_counted,
        artifact_kind="provider_tools_payload",
        label="tools",
        provider=provider,
        provider_variant=provider_variant,
        model_name=model_name,
        request_field=request_field,
    )

    per_tool_refs: list[dict[str, object]] = []
    for index, (logical, row) in enumerate(zip(_logical_tool_items(tools_payload), rows, strict=False)):
        item = logical.get("item")
        serialized = stable_provider_json(item)
        counted = {
            "tokens": row.get("tokens"),
            "bytes": row.get("bytes"),
            "chars": row.get("chars"),
            "lines": row.get("lines"),
            "sha256_12": row.get("sha256_12"),
        }
        per_tool_refs.append(
            _write_raw_payload_artifact(
                serialized=serialized,
                counted=counted,
                artifact_kind="provider_tool_payload",
                label=f"{index}_{row.get('name') or 'tool'}",
                provider=provider,
                provider_variant=provider_variant,
                model_name=model_name,
                request_field=request_field,
                json_path=str(row.get("json_path")) if row.get("json_path") is not None else None,
                name=str(row.get("name")) if row.get("name") is not None else None,
            )
        )

    return {
        "payload_capture": {
            "enabled": True,
            "mode": "artifact_refs",
            "status": "captured",
            "raw_json_embedded": False,
            "artifact_dir": str(_raw_payload_capture_root()),
            "env_flag": _TOOL_PAYLOAD_CAPTURE_ENABLED_ENV,
        },
        "payload_ref": payload_ref,
        "per_tool_refs": per_tool_refs,
    }


def _tokenizer_info(counter: _TokenCounterLike, *, provider: str | None, model_name: str | None) -> dict[str, object]:
    encoding = getattr(counter, "encoding", None)
    encoding_name = getattr(encoding, "name", None)
    method = "heuristic_chars_div_4" if encoding is None else f"tiktoken:{encoding_name or 'unknown'}"
    provider_key = str(provider or "").strip().lower()
    is_openai_family = provider_key.startswith("openai") or provider_key in {"custom", "deepseek", "kimi", "grok"}
    local_provider_family = bool(is_openai_family and encoding is not None)
    return {
        "method": method,
        "model": model_name,
        "provider": provider,
        "tokenizer_accuracy": "local_provider_family_tokenizer" if local_provider_family else "local_estimate",
        "fallback_estimate": not local_provider_family,
        "billing_equivalent": False,
        "basis": "actual provider request tool payload counted locally",
    }


def _path_get(value: object, path: tuple[str, ...]) -> object:
    current = value
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def find_first_request_tools_payload(
    request_payload: dict[str, object] | None,
    candidate_paths: Iterable[tuple[str, ...]] = (("tools",), ("extra_body", "tools")),
) -> tuple[tuple[str, ...] | None, object | None]:
    if not isinstance(request_payload, dict):
        return None, None
    for path in candidate_paths:
        value = _path_get(request_payload, path)
        if value is not None:
            return path, value
    return None, None


def _json_path(path: tuple[str, ...] | None) -> str | None:
    if not path:
        return None
    rendered = "$"
    for part in path:
        rendered += f".{part}"
    return rendered


def _logical_tool_items(payload: object) -> list[dict[str, object]]:
    compatible = _provider_json_compatible(payload)
    if compatible in (None, ""):
        return []
    values = compatible if isinstance(compatible, list) else [compatible]
    items: list[dict[str, object]] = []

    for index, item in enumerate(values):
        if not isinstance(item, dict):
            items.append({"item": item, "json_path": f"$[{index}]", "kind": "unknown"})
            continue

        declarations = None
        declarations_key = None
        for key in ("functionDeclarations", "function_declarations"):
            if isinstance(item.get(key), list):
                declarations = item.get(key)
                declarations_key = key
                break
        if declarations is not None:
            for declaration_index, declaration in enumerate(declarations):
                items.append(
                    {
                        "item": declaration,
                        "json_path": f"$[{index}].{declarations_key}[{declaration_index}]",
                        "kind": "function_declaration",
                        "container_index": index,
                    }
                )
            continue

        items.append({"item": item, "json_path": f"$[{index}]", "kind": str(item.get("type") or "tool")})
    return items


def _get_nested(value: object, path: tuple[str, ...]) -> object:
    current = value
    for part in path:
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _logical_tool_name(item: object) -> str:
    if not isinstance(item, dict):
        return "<non_object_tool>"
    for path in (("function", "name"), ("name",)):
        value = _get_nested(item, path)
        if isinstance(value, str) and value.strip():
            return value.strip()
    tool_type = item.get("type")
    if isinstance(tool_type, str) and tool_type.strip():
        return tool_type.strip()
    return "<unnamed_tool>"


def _tool_rows(counter: _TokenCounterLike, payload: object) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for logical in _logical_tool_items(payload):
        item = logical.get("item")
        counted = _count_payload(counter, item)
        row: dict[str, object] = {
            "name": _logical_tool_name(item),
            "kind": logical.get("kind"),
            "json_path": logical.get("json_path"),
            "tokens": counted["tokens"],
            "bytes": counted["bytes"],
            "chars": counted["chars"],
            "lines": counted["lines"],
            "sha256_12": counted["sha256_12"],
        }
        if logical.get("container_index") is not None:
            row["container_index"] = logical.get("container_index")
        rows.append(row)
    return rows


def build_provider_tool_context_trace(
    *,
    provider: str | None,
    provider_variant: str | None = None,
    model_name: str | None = None,
    request_field: str | None,
    tools_payload: object | None,
    request_payload_path: tuple[str, ...] | None = None,
    conversion_path: str | None = None,
    omitted_reason: str | None = None,
) -> dict[str, object]:
    """Build a compact ledger for the actual provider-native tools payload.

    This is intentionally scoped to the provider request `tools` field only. It is
    not provider billing usage and it excludes messages/system/context framing.
    """

    counter = _create_prompt_token_counter(model_name)
    applied = not (tools_payload is None or tools_payload == [] or tools_payload == {})
    if applied:
        counted = _count_payload(counter, tools_payload)
        rows = _tool_rows(counter, tools_payload)
    else:
        counted = {"tokens": 0, "bytes": 0, "chars": 0, "lines": 0, "sha256_12": None}
        rows = []
    per_tool_sum = sum(int(row.get("tokens", 0) or 0) for row in rows)
    names = [str(row.get("name")) for row in rows if row.get("name")]

    trace: dict[str, object] = {
        "version": "v2",
        "basis": "actual_provider_request_tools_payload",
        "scope": "tools_field_only",
        "applied": bool(applied),
        "provider": provider,
        "provider_variant": provider_variant or provider,
        "model": model_name,
        "request_field": request_field,
        "request_payload_path": _json_path(request_payload_path),
        "conversion_path": conversion_path,
        "counting": _tokenizer_info(counter, provider=provider_variant or provider, model_name=model_name),
        # Compatibility owner used by token_grid and older dashboards.
        "estimated_tokens": counted["tokens"],
        "applied_payload_tokens": counted["tokens"],
        "payload_bytes": counted["bytes"],
        "payload_chars": counted["chars"],
        "payload_lines": counted["lines"],
        "payload_sha256_12": counted["sha256_12"],
        "bound_tool_count": len(rows),
        "bound_tool_names": names,
        "totals": {
            "payload_tokens": counted["tokens"],
            "payload_bytes": counted["bytes"],
            "payload_chars": counted["chars"],
            "payload_lines": counted["lines"],
            "logical_tool_count": len(rows),
            "per_tool_token_sum": per_tool_sum,
            "container_and_separator_delta_tokens": int(counted["tokens"]) - per_tool_sum,
        },
        "tools": rows,
        "billing_equivalent": False,
    }
    if applied and _raw_payload_capture_enabled():
        try:
            trace.update(
                _capture_raw_payload_artifacts(
                    counter=counter,
                    tools_payload=tools_payload,
                    payload_counted=counted,
                    rows=rows,
                    provider=provider,
                    provider_variant=provider_variant,
                    model_name=model_name,
                    request_field=request_field,
                )
            )
        except Exception as exc:
            trace["payload_capture"] = {
                "enabled": True,
                "mode": "artifact_refs",
                "status": "failed",
                "env_flag": _TOOL_PAYLOAD_CAPTURE_ENABLED_ENV,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            }
    if not applied:
        trace["omitted_reason"] = omitted_reason or "no tools payload applied to provider request"
    return trace


def build_provider_tool_context_trace_from_request(
    *,
    provider: str | None,
    provider_variant: str | None = None,
    model_name: str | None = None,
    request_payload: dict[str, object] | None,
    candidate_paths: Iterable[tuple[str, ...]] = (("tools",), ("extra_body", "tools")),
    conversion_path: str | None = None,
    omitted_reason: str | None = None,
) -> dict[str, object]:
    path, payload = find_first_request_tools_payload(request_payload, candidate_paths=candidate_paths)
    request_field = ".".join(path) if path else None
    return build_provider_tool_context_trace(
        provider=provider,
        provider_variant=provider_variant,
        model_name=model_name,
        request_field=request_field,
        tools_payload=payload,
        request_payload_path=path,
        conversion_path=conversion_path,
        omitted_reason=omitted_reason,
    )


__all__ = [
    "build_provider_tool_context_trace",
    "build_provider_tool_context_trace_from_request",
    "find_first_request_tools_payload",
    "stable_provider_json",
]
