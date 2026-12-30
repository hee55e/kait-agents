"""Generic structured envelope formatter for list/search style tools."""

from __future__ import annotations

import json
import re
from typing import Any


def _as_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _to_text(value: Any) -> str | None:
    if isinstance(value, str):
        trimmed = value.strip()
        return trimmed if trimmed else None
    if isinstance(value, (int, float, bool)):
        return str(value)
    return None


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except Exception:
        return None


def _to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return None


def _get_path(source: Any, path: str) -> Any:
    current = source
    for raw_segment in path.split("."):
        segment = raw_segment.strip()
        if not segment:
            continue
        if not isinstance(current, dict):
            return None
        if segment not in current:
            return None
        current = current.get(segment)
    return current


def _pick_first(source: Any, paths: list[str]) -> Any:
    for path in paths:
        value = _get_path(source, path)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _extract_rich_text_plain_text(items: Any) -> str:
    chunks: list[str] = []
    for item in _as_list(items):
        row = _as_dict(item)
        if row is None:
            continue
        plain = _to_text(row.get("plain_text"))
        if plain:
            chunks.append(plain)
            continue
        text_obj = _as_dict(row.get("text"))
        if text_obj is None:
            continue
        content = _to_text(text_obj.get("content"))
        if content:
            chunks.append(content)
    return " ".join(chunks).strip()


def _extract_notion_title(item: dict[str, Any], raw: Any) -> str:
    direct = _to_text(raw)
    if direct:
        return direct
    if isinstance(raw, list):
        parsed = _extract_rich_text_plain_text(raw)
        if parsed:
            return parsed

    properties = _as_dict(item.get("properties"))
    if properties is None:
        return ""

    for value in properties.values():
        prop = _as_dict(value)
        if prop is None:
            continue
        if str(prop.get("type")).strip().lower() != "title":
            continue
        parsed = _extract_rich_text_plain_text(prop.get("title"))
        if parsed:
            return parsed
    return ""


def _normalize_status_open_completed(raw: Any) -> str:
    if isinstance(raw, bool):
        return "completed" if raw else "open"
    text = _to_text(raw)
    if text:
        normalized = text.lower()
        if normalized in {"completed", "done", "closed", "success"}:
            return "completed"
    return "open"


def _normalize_due_date(raw: Any) -> str | None:
    if isinstance(raw, str):
        trimmed = raw.strip()
        return trimmed or None
    if isinstance(raw, dict):
        for key in ("datetime", "date", "string"):
            value = _to_text(raw.get(key))
            if value:
                return value
    return None


def _apply_transform(transform: str | None, item: dict[str, Any], raw: Any, default: Any) -> Any:
    normalized = (transform or "").strip().lower()
    if normalized == "int":
        value = _to_int(raw)
        return value if value is not None else default
    if normalized == "bool":
        value = _to_bool(raw)
        return value if value is not None else default
    if normalized == "status_open_completed":
        return _normalize_status_open_completed(raw)
    if normalized == "due_date":
        value = _normalize_due_date(raw)
        return value if value is not None else default
    if normalized == "notion_title":
        title = _extract_notion_title(item, raw)
        return title if title else default
    if normalized == "string":
        value = _to_text(raw)
        return value if value is not None else default
    return raw if raw is not None else default


def _coerce_paths(spec: Any) -> list[str]:
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, list):
        return [str(item) for item in spec if isinstance(item, str) and item.strip()]
    return []


def _extract_items(payload: Any, item_paths: list[str]) -> list[Any]:
    if isinstance(payload, list):
        return payload

    payload_dict = _as_dict(payload)
    if payload_dict is None:
        return []

    for path in item_paths:
        candidate = _get_path(payload_dict, path)
        if isinstance(candidate, list):
            return candidate
    return []


def _parse_http_error(text: str) -> tuple[str, str] | None:
    match = re.match(r"^\[HTTP Error\s+(\d{3})\]\s*(.*)$", text.strip(), flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    code = f"http_{int(match.group(1))}"
    message = match.group(2).strip() or match.group(1)
    return code, message


class StructuredEnvelopeFormatter:
    """Config-driven formatter that standardizes tool results to `ok/data/meta/error`."""

    @staticmethod
    def _error_envelope(code: str, message: str, hint: str | None = None) -> dict[str, Any]:
        error_payload: dict[str, Any] = {"code": code, "message": message}
        if isinstance(hint, str) and hint.strip():
            error_payload["hint"] = hint.strip()
        return {
            "ok": False,
            "success": False,
            "error": error_payload,
        }

    @classmethod
    def _detect_error(
        cls,
        payload: Any,
        config: dict[str, Any],
    ) -> dict[str, Any] | None:
        hints = _as_dict(config.get("error_hints")) or {}

        if isinstance(payload, str):
            text = payload.strip()
            if not text:
                return None
            if "Missing required env key" in text:
                return cls._error_envelope(
                    code="missing_env",
                    message=text,
                    hint=_to_text(hints.get("missing_env")),
                )
            http_error = _parse_http_error(text)
            if http_error:
                code, message = http_error
                return cls._error_envelope(code=code, message=message, hint=_to_text(hints.get(code)))
            return cls._error_envelope(
                code="execution_error",
                message=text,
                hint=_to_text(hints.get("execution_error")),
            )

        payload_dict = _as_dict(payload)
        if payload_dict is None:
            return None

        ok = payload_dict.get("ok")
        success = payload_dict.get("success")
        if ok is False or success is False:
            error_obj = payload_dict.get("error")
            if isinstance(error_obj, dict):
                return cls._error_envelope(
                    code=str(error_obj.get("code") or "tool_error"),
                    message=str(error_obj.get("message") or "Tool reported failure"),
                    hint=_to_text(error_obj.get("hint")) or _to_text(hints.get(str(error_obj.get("code") or "tool_error"))),
                )
            return cls._error_envelope(code="tool_error", message=str(error_obj or "Tool reported failure"))

        if str(payload_dict.get("object")).strip().lower() == "error":
            provider_code = str(payload_dict.get("code") or "provider_error")
            return cls._error_envelope(
                code=provider_code,
                message=str(payload_dict.get("message") or "Provider error"),
                hint=_to_text(hints.get(provider_code)),
            )

        return None

    @staticmethod
    def _build_item(item: Any, mapping: dict[str, Any], index: int) -> dict[str, Any] | None:
        item_dict = _as_dict(item)
        if item_dict is None:
            return None

        output: dict[str, Any] = {}
        for out_key, spec in mapping.items():
            if isinstance(spec, str):
                paths = _coerce_paths(spec)
                raw = _pick_first(item_dict, paths) if paths else None
                output[out_key] = raw
                continue
            if isinstance(spec, list):
                paths = _coerce_paths(spec)
                raw = _pick_first(item_dict, paths) if paths else None
                output[out_key] = raw
                continue
            if isinstance(spec, dict):
                paths = _coerce_paths(spec.get("paths"))
                raw = _pick_first(item_dict, paths) if paths else None
                default = spec.get("default")
                transform = _to_text(spec.get("transform"))
                value = _apply_transform(transform, item_dict, raw, default)
                if value is None:
                    fallback = spec.get("fallback")
                    if fallback == "index_id":
                        value = f"item-{index}"
                if value is None:
                    continue
                output[out_key] = value
                continue

        return output

    @staticmethod
    def _extract_meta(payload: Any, config: dict[str, Any], count: int) -> dict[str, Any]:
        meta_config = _as_dict(config.get("meta")) or {}
        payload_dict = _as_dict(payload) or {}

        next_cursor_paths = _coerce_paths(meta_config.get("next_cursor_paths")) or [
            "next_cursor",
            "meta.next_cursor",
            "data.next_cursor",
        ]
        has_more_paths = _coerce_paths(meta_config.get("has_more_paths")) or [
            "has_more",
            "meta.has_more",
            "data.has_more",
        ]
        truncated_paths = _coerce_paths(meta_config.get("truncated_paths")) or [
            "truncated",
            "meta.truncated",
            "data.truncated",
        ]

        next_cursor_raw = _pick_first(payload_dict, next_cursor_paths)
        has_more_raw = _pick_first(payload_dict, has_more_paths)
        truncated_raw = _pick_first(payload_dict, truncated_paths)

        next_cursor = str(next_cursor_raw) if next_cursor_raw not in (None, "") else None
        has_more = _to_bool(has_more_raw)
        truncated = _to_bool(truncated_raw)
        if truncated is None:
            truncated = bool(next_cursor) or bool(has_more)

        meta: dict[str, Any] = {"count": count}
        if next_cursor is not None:
            meta["next_cursor"] = next_cursor
        if bool(truncated):
            meta["truncated"] = True

        include_has_more = _to_bool(meta_config.get("include_has_more"))
        if include_has_more:
            meta["has_more"] = bool(has_more)

        return meta

    def format_response(self, content: str, config: dict[str, Any] | None = None) -> Any:
        config = config if isinstance(config, dict) else {}

        try:
            payload = json.loads(content)
        except Exception:
            payload = content

        error = self._detect_error(payload, config)
        if error is not None:
            return error

        item_paths = _coerce_paths(config.get("item_paths")) or [
            "data",
            "results",
            "items",
            "tasks",
            "docs",
        ]
        mapping = _as_dict(config.get("item_mapping")) or {
            "id": {"paths": ["id"], "transform": "string", "fallback": "index_id"},
        }

        items_raw = _extract_items(payload, item_paths)
        items: list[dict[str, Any]] = []
        for index, item in enumerate(items_raw):
            normalized = self._build_item(item, mapping, index)
            if normalized is None:
                continue
            items.append(normalized)

        meta = self._extract_meta(payload, config, len(items))

        return {
            "ok": True,
            "success": True,
            "data": items,
            "meta": meta,
        }

