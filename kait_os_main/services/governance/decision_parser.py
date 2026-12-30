from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.common.content import extract_text
from kait_os_main.schemas.governance import SupervisorDecision
from kait_os_main.services.governance.contracts import ACTION_INJECT, ACTION_NOOP, ParsedDecisionResult


def _extract_json_object_string(raw_text: str) -> str | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
            if text.lower().startswith("json\n"):
                text = text[5:].strip()
    if text.startswith("{") and text.endswith("}"):
        return text

    start = text.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _coerce_raw_mapping(raw_output: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if isinstance(raw_output, dict):
        return dict(raw_output), None
    if isinstance(raw_output, str):
        stripped = raw_output.strip()
        if not stripped:
            return None, {"error": "empty_supervisor_output"}
        candidate = _extract_json_object_string(stripped) or stripped
        try:
            parsed = json.loads(candidate)
        except Exception as exc:
            return None, {"error": "invalid_json", "message": str(exc)}
        if isinstance(parsed, dict):
            return parsed, None
        return None, {"error": "json_not_object", "type": type(parsed).__name__}
    return None, {"error": "unsupported_output_type", "type": type(raw_output).__name__}


def _has_message_payload(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value) and bool(extract_text(value).strip() or value)
    if isinstance(value, dict):
        return bool(value)
    return bool(value)


def _noop_result(*, raw_output: Any, reason: str, error_info: dict[str, Any] | None = None) -> ParsedDecisionResult:
    info = dict(error_info or {})
    info.setdefault("fallback_action", ACTION_NOOP)
    info.setdefault("reason", reason)
    return ParsedDecisionResult(
        action=ACTION_NOOP,
        raw_output=raw_output,
        error_info=info,
    )


def parse_supervisor_decision(
    raw_output: Any,
    *,
    config: dict[str, Any] | None = None,
) -> ParsedDecisionResult:
    """Parse supervisor output into a safe MVP decision.

    This function is deliberately fail-closed: any malformed or unsupported
    output becomes noop so governance cannot accidentally create a synthetic turn.
    """

    decision_config = config if isinstance(config, dict) else {}
    allowed_actions = set(decision_config.get("allowed_actions") or [ACTION_NOOP, ACTION_INJECT])
    if not allowed_actions.issubset({ACTION_NOOP, ACTION_INJECT}):
        allowed_actions = {ACTION_NOOP, ACTION_INJECT}
    min_confidence = min(1.0, max(0.0, float(decision_config.get("min_confidence_for_inject", 0.55))))

    raw_mapping, parse_error = _coerce_raw_mapping(raw_output)
    if parse_error is not None or raw_mapping is None:
        return _noop_result(raw_output=raw_output, reason="parse_error", error_info=parse_error)

    action = str(raw_mapping.get("action") or "").strip().lower()
    if action not in allowed_actions:
        return _noop_result(
            raw_output=raw_output,
            reason="action_not_allowed",
            error_info={"action": action or None, "allowed_actions": sorted(allowed_actions)},
        )

    if action not in {ACTION_NOOP, ACTION_INJECT}:
        return _noop_result(raw_output=raw_output, reason="unsupported_action", error_info={"action": action})

    if action == ACTION_INJECT and not _has_message_payload(raw_mapping.get("message")):
        return _noop_result(raw_output=raw_output, reason="empty_inject_message")

    try:
        decision = SupervisorDecision.model_validate(raw_mapping)
    except ValidationError as exc:
        return _noop_result(
            raw_output=raw_output,
            reason="validation_error",
            error_info={"errors": exc.errors()},
        )

    if decision.action == ACTION_INJECT:
        confidence = 1.0 if decision.confidence is None else decision.confidence
        if confidence < min_confidence:
            return _noop_result(
                raw_output=raw_output,
                reason="confidence_below_threshold",
                error_info={"confidence": confidence, "min_confidence_for_inject": min_confidence},
            )

    return ParsedDecisionResult(
        action=decision.action,
        message=decision.message,
        confidence=decision.confidence,
        reason=decision.reason,
        target_ai_id=UUID(str(decision.target_ai_id)) if decision.target_ai_id else None,
        metadata=dict(decision.metadata or {}),
        raw_output=raw_output,
        error_info=None,
    )
