"""Prompt/template resolution helpers for graph LLM nodes."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.content import attachment_to_mapping, extract_text, is_media_part

from kait_os_main.core.common.enums import ContentPartType, EdgeType
from kait_os_main.core.common.utils.expression_resolver import ExpressionResolver

logger = logging.getLogger(__name__)

_NOT_FOUND = object()
_ASSET_URL_PATTERN = r"/api/v1/(image|video)-search/assets/[a-f0-9\\-]+"


@dataclass
class PromptResolutionResult:
    input_text: Any
    raw_input: Any
    raw_multimodal_input: Any
    extracted_multimodal: list[dict[str, Any]]
    user_prompt_template: str | None


def try_parse_json(value: Any) -> Any:
    """Parse JSON-like strings, including markdown fenced blocks."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped.startswith("```"):
        lines = stripped.split("\n")
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    is_json_text = (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    )
    if not is_json_text:
        return value
    try:
        return json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return value


def extract_asset_parts_from_text(payload: str) -> list[dict[str, Any]]:
    """Recover local asset URLs from plain text as UCF parts."""
    if not isinstance(payload, str) or not payload:
        return []
    parts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in re.finditer(_ASSET_URL_PATTERN, payload):
        url = match.group(0)
        if url in seen:
            continue
        seen.add(url)
        if "/image-search/" in url:
            parts.append({"type": "image_url", "image_url": {"url": url, "detail": "auto"}})
        else:
            parts.append({"type": ContentPartType.TEXT.value, "text": f"[Video Source: {url}]"})
    return parts


def _attachment_part_url(part: dict[str, Any]) -> str | None:
    image_url = part.get("image_url")
    if isinstance(image_url, Mapping):
        url = image_url.get("url")
        return str(url).strip() if url else None
    for key in ("file_url", "reference", "url"):
        url = part.get(key)
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


def _multimodal_part_identity(part: dict[str, Any]) -> tuple[str, str] | None:
    url = _attachment_part_url(part)
    if url:
        return (str(part.get("type") or ""), url)
    return None


def _dedupe_multimodal_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for part in parts:
        if not isinstance(part, dict):
            continue
        identity = _multimodal_part_identity(part)
        if identity is not None:
            if identity in seen:
                continue
            seen.add(identity)
        deduped.append(part)
    return deduped


def attachment_refs_to_multimodal_parts(attachments: list[Any] | None) -> list[dict[str, Any]]:
    """Convert graph request attachments into safe UCF media references.

    Graph LLM prompt resolution must not serialize attachment ``content_base64``
    into prompt text or execution snapshots. The normal conversation preflight
    persists incoming binary attachments to local URLs, and the LLM provider path
    resolves those local references JIT immediately before the provider call.
    If no URL is available, fail closed to a text notice instead of injecting raw
    base64 into the graph prompt path.
    """
    if not attachments:
        return []

    parts: list[dict[str, Any]] = []
    for attachment in attachments:
        source = attachment_to_mapping(attachment)
        if source is None:
            continue

        filename = str(source.get("filename") or source.get("name") or "attachment")
        mime = str(source.get("mime") or source.get("mime_type") or "").strip().lower()
        url = str(source.get("url") or "").strip()
        has_inline_payload = bool(source.get("content_base64") or source.get("data"))

        if not url:
            if has_inline_payload:
                parts.append(
                    {
                        "type": ContentPartType.TEXT.value,
                        "text": f"[Attachment {filename} omitted: URL reference unavailable]",
                    }
                )
            continue

        if mime.startswith("image/"):
            parts.append(
                {
                    "type": ContentPartType.IMAGE_URL.value,
                    "image_url": {"url": url, "detail": "auto"},
                }
            )
            continue

        parts.append(
            {
                "type": ContentPartType.FILE.value,
                "file_url": url,
                "mime_type": mime or None,
                "filename": filename,
            }
        )

    return _dedupe_multimodal_parts(parts)


def _contains_media_part(content: Any) -> bool:
    if isinstance(content, list):
        return any(is_media_part(part) for part in content)
    if isinstance(content, dict):
        return is_media_part(content)
    return False


_RAW_MULTIMODAL_PAYLOAD_KEYS = frozenset({"content_base64", "data", "file_data"})


def sanitize_multimodal_snapshot(value: Any) -> Any:
    """Return a copy safe for logs/executed-processor snapshots.

    Provider-call payloads may legitimately contain inline data after JIT local
    asset resolution, but graph execution logs and processor snapshots must not
    become raw binary/base64 storage owners.
    """
    if isinstance(value, list):
        return [sanitize_multimodal_snapshot(item) for item in value]
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str in _RAW_MULTIMODAL_PAYLOAD_KEYS and isinstance(item, str) and item:
                sanitized[key_str] = "[redacted multimodal payload]"
                continue
            if key_str == "image_url" and isinstance(item, Mapping):
                image_payload = dict(item)
                url = image_payload.get("url")
                if isinstance(url, str) and url.startswith("data:"):
                    image_payload["url"] = "[redacted data URL]"
                sanitized[key_str] = sanitize_multimodal_snapshot(image_payload)
                continue
            sanitized[key_str] = sanitize_multimodal_snapshot(item)
        return sanitized
    return value


def _text_safe_input_snapshot(content: Any) -> Any:
    """Return a text-safe snapshot for prompt text substitution/logging.

    UCF media lists can contain inline base64. They must stay structured for
    multimodal delivery, but they must not be flattened into text prompts.
    """
    if _contains_media_part(content):
        return extract_text(content) or ""
    return content


def coerce_multimodal_content(content: Any) -> list[dict[str, Any]]:
    """Normalize :multimodal resolved value into UCF content parts."""
    if content is None:
        return []
    if isinstance(content, list):
        return content
    if isinstance(content, dict):
        return [content]
    if not isinstance(content, str):
        if isinstance(content, (int, float, bool)):
            return [{"type": ContentPartType.TEXT.value, "text": json.dumps(content, ensure_ascii=False)}]
        if isinstance(content, (bytes, bytearray, memoryview)):
            return [{"type": ContentPartType.TEXT.value, "text": bytes(content).decode("utf-8", errors="replace")}]
        logger.warning(
            "[LLMNode] Unsupported multimodal expression value type=%s. Skipping injection.",
            type(content).__name__,
        )
        return []

    parsed = try_parse_json(content)
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return [parsed]

    recovered: list[dict[str, Any]] = []
    for chunk in re.split(r"\n-{3,}\n", content):
        chunk = chunk.strip()
        if not chunk:
            continue
        chunk_parsed = try_parse_json(chunk)
        if isinstance(chunk_parsed, list):
            recovered.extend(chunk_parsed)
        elif isinstance(chunk_parsed, dict):
            recovered.append(chunk_parsed)
    if recovered:
        return recovered

    assets = extract_asset_parts_from_text(content)
    if assets:
        logger.warning("[LLMNode] Recovered %d asset part(s) from stringified multimodal payload", len(assets))
        return assets

    if content.strip().startswith("data:"):
        logger.warning(
            "[LLMNode] :multimodal expression resolved to a raw data URL string (len=%d). Skipping unsafe text injection.",
            len(content),
        )
        return []

    return [{"type": ContentPartType.TEXT.value, "text": content}]


def _resolve_path(value: Any, path: list[str]) -> Any:
    current = value
    for key in path:
        if isinstance(current, dict):
            if key not in current:
                return _NOT_FOUND
            current = current[key]
            continue
        if isinstance(current, list):
            if not key.isdigit():
                return _NOT_FOUND
            index = int(key)
            if index < 0 or index >= len(current):
                return _NOT_FOUND
            current = current[index]
            continue
        return _NOT_FOUND
    return current


def _serialize_value(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    raise TypeError(
        f"Unsupported expression value type: {type(value).__name__}. "
        "Automatic string serialization is disabled."
    )


def _resolve_text_expression(
    expr: str,
    *,
    input_data: Any,
    await_outputs: dict[str, Any],
    await_merged: Any,
    node_outputs: dict[str, Any],
) -> str | None:
    parsed_input = try_parse_json(input_data)

    if expr == "input":
        return _serialize_value(parsed_input)
    if expr.startswith("input."):
        value = _resolve_path(parsed_input, expr[6:].split("."))
        return None if value is _NOT_FOUND else _serialize_value(value)

    if expr == EdgeType.AWAIT.value:
        if await_merged is not None:
            return _serialize_value(await_merged)
        return json.dumps(await_outputs, ensure_ascii=False) if await_outputs else "{}"

    if expr.startswith("await."):
        parts = expr[6:].split(".")
        node_value = await_outputs.get(parts[0], _NOT_FOUND)
        value = _resolve_path(node_value, parts[1:]) if len(parts) > 1 else node_value
        if value is _NOT_FOUND:
            return None
        return _serialize_value(value)

    parts = expr.split(".")
    node_value = node_outputs.get(parts[0], _NOT_FOUND)
    value = _resolve_path(node_value, parts[1:]) if len(parts) > 1 else node_value
    if value is _NOT_FOUND:
        return None
    return _serialize_value(value)


def _is_input_multimodal_expression(expression: str) -> bool:
    match = ExpressionResolver.EXPRESSION_PATTERN.fullmatch(expression.strip())
    if not match:
        return False
    inner = (match.group(1) or match.group(2) or "").strip()
    suffix = f":{ExpressionResolver.MULTIMODAL_MODIFIER}"
    if inner.endswith(suffix):
        inner = inner[: -len(suffix)].strip()
    return inner in {"input", "user_input"}


def _merge_expression_multimodal_parts(
    *,
    expression: str,
    resolved_parts: list[dict[str, Any]],
    attachment_parts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not attachment_parts or not _is_input_multimodal_expression(expression):
        return resolved_parts
    return _dedupe_multimodal_parts([*resolved_parts, *attachment_parts])


def _extract_multimodal_from_text(
    text: str,
    *,
    input_data: Any,
    user_input_data: Any,
    node_outputs: dict[str, Any],
    await_outputs: dict[str, Any],
    raw_multimodal_input: Any,
    attachment_parts: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    multimodal_contents: list[dict[str, Any]] = []
    expressions = ExpressionResolver.extract_multimodal_expressions(text)
    if not expressions:
        return text, multimodal_contents

    resolve_context = {
        "current_input": raw_multimodal_input if raw_multimodal_input is not None else input_data,
        "user_input": user_input_data,
        "nodes": node_outputs,
        "await_outputs": await_outputs,
    }
    output_text = text
    safe_attachment_parts = attachment_parts or []
    for expression in expressions:
        content = ExpressionResolver.resolve_multimodal(expression, resolve_context)
        resolved_parts = coerce_multimodal_content(content) if content is not None else []
        multimodal_contents.extend(
            _merge_expression_multimodal_parts(
                expression=expression,
                resolved_parts=resolved_parts,
                attachment_parts=safe_attachment_parts,
            )
        )
        output_text = output_text.replace(expression, "")
    return output_text, _dedupe_multimodal_parts(multimodal_contents)


def substitute_expressions(
    text: str,
    input_data: Any,
    user_input_data: Any,
    node_outputs: dict[str, Any] | None = None,
    await_outputs: dict[str, Any] | None = None,
    await_merged: Any = None,
    extract_multimodal: bool = False,
    raw_multimodal_input: Any = None,
    attachment_parts: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]] | str:
    """Substitute ${...} expressions and optionally extract :multimodal parts."""
    if not isinstance(text, str):
        return (text, []) if extract_multimodal else text

    resolved_node_outputs = node_outputs or {}
    resolved_await_outputs = await_outputs or {}
    output_text = text
    extracted: list[dict[str, Any]] = []

    if extract_multimodal:
        output_text, extracted = _extract_multimodal_from_text(
            output_text,
            input_data=input_data,
            user_input_data=user_input_data,
            node_outputs=resolved_node_outputs,
            await_outputs=resolved_await_outputs,
            raw_multimodal_input=raw_multimodal_input,
            attachment_parts=attachment_parts,
        )

    output_text = output_text.replace("${user_input}", str(user_input_data))

    def replacer(match: re.Match[str]) -> str:
        expression = match.group(1)
        resolved = _resolve_text_expression(
            expression,
            input_data=input_data,
            await_outputs=resolved_await_outputs,
            await_merged=await_merged,
            node_outputs=resolved_node_outputs,
        )
        return match.group(0) if resolved is None else resolved

    result_text = re.sub(r"\$\{([^}]+)\}", replacer, output_text)
    if extract_multimodal:
        return result_text, extracted
    return result_text


def resolve_prompt_template(llm_config: dict[str, Any], node_data: dict[str, Any]) -> str | None:
    """Resolve user_prompt/input_template from known node config variants."""
    candidates = [
        llm_config,
        node_data,
        node_data.get("config"),
        node_data.get("llm_config"),
        node_data.get("llmConfig"),
        node_data.get("data"),
        (node_data.get("data") or {}).get("config") if isinstance(node_data.get("data"), dict) else None,
    ]
    for container in candidates:
        if not isinstance(container, dict):
            continue
        for key in ("user_prompt", "userPrompt", "input_template", "inputTemplate"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def prepare_prompt_input(
    *,
    llm_config: dict[str, Any],
    node_data: dict[str, Any],
    current_input: Any,
    node_outputs: dict[str, Any],
    await_outputs: dict[str, Any],
    await_merged: Any,
    attachments: list[Any] | None = None,
) -> PromptResolutionResult:
    """Prepare input text/raw snapshot/multimodal parts for processor router."""
    raw_multimodal_input = current_input
    raw_input: Any = _text_safe_input_snapshot(current_input)
    if isinstance(raw_input, (dict, list)):
        raw_input = json.dumps(raw_input, ensure_ascii=False)

    attachment_parts = attachment_refs_to_multimodal_parts(attachments)
    user_prompt_template = resolve_prompt_template(llm_config, node_data)
    extracted_multimodal: list[dict[str, Any]] = []
    if user_prompt_template:
        input_text, extracted_multimodal = substitute_expressions(
            user_prompt_template,
            raw_input,
            raw_input,
            node_outputs,
            await_outputs,
            await_merged,
            extract_multimodal=True,
            raw_multimodal_input=raw_multimodal_input,
            attachment_parts=attachment_parts,
        )
        input_text = " ".join(str(input_text).split())
    else:
        input_text = raw_input
        if _contains_media_part(current_input):
            extracted_multimodal.extend(coerce_multimodal_content(current_input))
        if attachment_parts:
            extracted_multimodal.extend(attachment_parts)
        extracted_multimodal = _dedupe_multimodal_parts(extracted_multimodal)

    return PromptResolutionResult(
        input_text=input_text,
        raw_input=raw_input,
        raw_multimodal_input=raw_multimodal_input,
        extracted_multimodal=extracted_multimodal,
        user_prompt_template=user_prompt_template,
    )
