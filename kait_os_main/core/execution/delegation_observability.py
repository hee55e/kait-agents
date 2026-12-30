from __future__ import annotations

from kait_os_main.core.execution.delegation_events import (
    extract_delegation_parent_linkage, should_await_parent_notification, should_track_in_parent_session,
)

import json
import logging
from typing import Any
from uuid import UUID

from kait_os_main.utils.logger import mask_identifier

OBS_DOMAIN = "delegate"

_MASKED_ID_KEYS = {
    "delegate_request_id",
    "ticket_id",
    "child_execution_id",
    "parent_execution_id",
    "parent_tool_call_id",
    "parent_processor_id",
    "session_id",
    "user_id",
    "caller_ai_id",
    "target_ai_id",
    "ai_instance_id",
}


def _normalize_scalar(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    return value


def _should_mask_identifier(key: str) -> bool:
    normalized = str(key or "").strip().lower()
    if not normalized:
        return False
    return normalized in _MASKED_ID_KEYS or normalized.endswith("_id")


def _normalize_field(key: str, value: Any) -> Any:
    value = _normalize_scalar(value)
    if value in (None, ""):
        return None

    if isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, (list, tuple, set)):
        items = []
        for item in value:
            normalized = _normalize_scalar(item)
            if normalized in (None, ""):
                continue
            items.append(normalized)
        return items or None

    if isinstance(value, dict):
        normalized_dict: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            child_key = str(raw_key or "").strip()
            if not child_key:
                continue
            normalized_value = _normalize_field(child_key, raw_value)
            if normalized_value in (None, ""):
                continue
            normalized_dict[child_key] = normalized_value
        return normalized_dict or None

    text = str(value).strip()
    if not text:
        return None
    if _should_mask_identifier(key):
        return mask_identifier(text)
    return text


def build_delegate_obs_context(
    base: dict[str, Any] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    merged: dict[str, Any] = {"obs_domain": OBS_DOMAIN}
    if isinstance(base, dict):
        for raw_key, raw_value in base.items():
            key = str(raw_key or "").strip()
            if not key:
                continue
            normalized_value = _normalize_field(key, raw_value)
            if normalized_value in (None, ""):
                continue
            merged[key] = normalized_value

    for key, raw_value in fields.items():
        if raw_value in (None, ""):
            continue
        normalized_value = _normalize_field(str(key), raw_value)
        if normalized_value in (None, ""):
            continue
        merged[str(key)] = normalized_value

    return merged


def _format_obs_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _serialize_obs_fields(fields: dict[str, Any]) -> str:
    chunks: list[str] = []
    for key in sorted(fields):
        value = fields[key]
        if value in (None, ""):
            continue
        chunks.append(f"{key}={_format_obs_value(value)}")
    return " ".join(chunks)


def emit_delegate_obs(
    logger: logging.Logger,
    level: str,
    event: str,
    context: dict[str, Any] | None = None,
    **fields: Any,
) -> None:
    payload = build_delegate_obs_context(context, obs_event=event, **fields)
    serialized = _serialize_obs_fields(payload)
    log_method = getattr(logger, str(level or "info").lower(), logger.info)
    if serialized:
        log_method("[DelegateObs] %s", serialized)
        return
    log_method("[DelegateObs] obs_domain=%s obs_event=%s", OBS_DOMAIN, event)


__all__ = [
    "OBS_DOMAIN",
    "build_delegate_obs_context",
    "emit_delegate_obs",
]


def build_delegate_execution_obs_context(
    *,
    execution_id: str,
    state: object,
    input_data: object | None = None,
) -> dict[str, object]:
    effective_input_data = input_data if isinstance(input_data, dict) else getattr(state, "input_data", None)
    linkage = extract_delegation_parent_linkage(effective_input_data)
    return build_delegate_obs_context(
        {
            "ticket_id": execution_id,
            "child_execution_id": execution_id,
            "parent_execution_id": linkage.get("parent_execution_id"),
            "parent_tool_call_id": linkage.get("parent_tool_call_id"),
            "parent_processor_id": linkage.get("parent_processor_id"),
            "session_id": getattr(state, "session_id", None),
            "target_ai_id": getattr(state, "ai_instance_id", None),
            "user_id": getattr(state, "user_id", None),
            "await_notification": should_await_parent_notification(effective_input_data),
            "track_in_parent_session": should_track_in_parent_session(effective_input_data),
        },
        stage="child_execution",
    )
