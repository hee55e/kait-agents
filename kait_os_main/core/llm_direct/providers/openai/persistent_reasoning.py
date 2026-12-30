"""OpenAI Responses persistent reasoning (beta) transport contract.

Single owner for the GPT-6.3 Astra persistent reasoning wire contract:

* request shape: ``reasoning.experimental.persistent.deadline = "24h"`` with the
  hosted ``clock`` tool and NO ``reasoning.effort``/``summary``;
* forbidden combinations: Conversations API, ``truncation`` parameter and
  Responses multi-agent;
* timing items returned in ``response.output`` (``reasoning_deadline``,
  ``current_time_reminder``, ``clock_call``, ``clock_call_output``) and the
  ``configuration_update`` input item used to renew a deadline.

Reference: developers.openai.com/api/docs/guides/persistent-reasoning
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

PERSISTENT_REASONING_DEADLINE = "24h"
PERSISTENT_REASONING_MODEL = "gpt-6.3-astra"
CLOCK_TOOL_TYPE = "clock"

TIMING_ITEM_TYPES: tuple[str, ...] = (
    "reasoning_deadline",
    "current_time_reminder",
    "clock_call",
    "clock_call_output",
)
CONFIGURATION_UPDATE_ITEM_TYPE = "configuration_update"
PERSISTENT_DIRECT_INPUT_TYPES: tuple[str, ...] = (
    *TIMING_ITEM_TYPES,
    CONFIGURATION_UPDATE_ITEM_TYPE,
)

# Deadline reasons documented by the guide. ``activated`` also repeats after
# context compaction with the SAME deadline; ``turn_start``/``updated`` renew.
DEADLINE_REASON_ACTIVATED = "activated"
DEADLINE_REASON_TURN_START = "turn_start"
DEADLINE_REASON_UPDATED = "updated"
DEADLINE_REASON_RENEWING = frozenset({DEADLINE_REASON_TURN_START, DEADLINE_REASON_UPDATED})

INCOMPLETE_REASON_DEADLINE_EXCEEDED = "reasoning_deadline_exceeded"


# Persistent requests may legitimately run the full 24h deadline (plus queue and
# a step already in flight when the cutoff passes). Background polling/resume
# budgets must cover that window instead of the ordinary short poll cap.
PERSISTENT_REASONING_BACKGROUND_WAIT_SECONDS = 25 * 3600.0


def supports_persistent_reasoning(model_name: Any) -> bool:
    """Persistent reasoning is a GPT-6.3 Astra Responses beta contract."""
    if not isinstance(model_name, str) or not model_name.strip():
        return False
    normalized = model_name.strip().lower()
    return normalized == PERSISTENT_REASONING_MODEL or normalized.startswith(
        f"{PERSISTENT_REASONING_MODEL}-"
    )


def _config_scopes(config: Any) -> list[dict[str, Any]]:
    scopes: list[dict[str, Any]] = []
    if not isinstance(config, dict):
        return scopes
    scopes.append(config)
    nested = config.get("config")
    if isinstance(nested, dict):
        scopes.append(nested)
    for scope in list(scopes):
        reasoning = scope.get("reasoning")
        if isinstance(reasoning, dict):
            scopes.append(reasoning)
        responses = scope.get("responses")
        if isinstance(responses, dict):
            scopes.append(responses)
    return scopes


def resolve_persistent_reasoning_settings(config: Any) -> dict[str, Any]:
    """Resolve persistent reasoning enablement from provider config scopes.

    ``reasoning.effort = "persistent"`` is the selector. Older boolean/map
    ``persistent`` and ``persistent_reasoning`` switches remain readable.
    An explicit reasoning OFF always wins.
    """
    scopes = _config_scopes(config)
    # Persistent is a local selector, not a fixed token budget. Old saved
    # processors may still have persistent=true alongside their last effort.
    for scope in scopes:
        reasoning = scope.get("reasoning")
        block = reasoning if isinstance(reasoning, dict) else {}
        toggle = next((v for v in (block.get("enabled"), block.get("show_reasoning"), scope.get("show_reasoning"))
                       if isinstance(v, bool)), None)
        effort = str(block.get("effort") or scope.get("reasoning_effort") or "").strip().lower()
        if toggle is False or (toggle is None and effort == "none"):
            return {"enabled": False, "deadline": PERSISTENT_REASONING_DEADLINE, "renew_deadline": False}
        if effort == "persistent":
            return {"enabled": True, "deadline": PERSISTENT_REASONING_DEADLINE, "renew_deadline": False}
        if block or effort:
            break

    raw_value: Any = None
    for scope in scopes:
        if "persistent" in scope and scope is not None:
            candidate = scope.get("persistent")
            if isinstance(candidate, (bool, dict)):
                raw_value = candidate
                break
        if "persistent_reasoning" in scope:
            candidate = scope.get("persistent_reasoning")
            if isinstance(candidate, (bool, dict)):
                raw_value = candidate
                break

    if raw_value is None:
        return {
            "enabled": False,
            "deadline": PERSISTENT_REASONING_DEADLINE,
            "renew_deadline": False,
        }

    enabled = True
    deadline = PERSISTENT_REASONING_DEADLINE
    renew_deadline = False
    if isinstance(raw_value, bool):
        enabled = raw_value
    elif isinstance(raw_value, dict):
        if isinstance(raw_value.get("enabled"), bool):
            enabled = raw_value["enabled"]
        if isinstance(raw_value.get("renew_deadline"), bool):
            renew_deadline = raw_value["renew_deadline"]
        raw_deadline = raw_value.get("deadline")
        if isinstance(raw_deadline, str) and raw_deadline.strip():
            if raw_deadline.strip() == PERSISTENT_REASONING_DEADLINE:
                deadline = PERSISTENT_REASONING_DEADLINE
            else:
                logger.warning(
                    "[OpenAI Persistent] Ignoring unsupported persistent.deadline=%s "
                    "(only '24h' is supported); using '24h'",
                    raw_deadline,
                )

    return {
        "enabled": enabled,
        "deadline": deadline,
        "renew_deadline": renew_deadline,
    }


def build_persistent_reasoning_payload(
    deadline: str = PERSISTENT_REASONING_DEADLINE,
) -> dict[str, Any]:
    """Top-level ``reasoning`` payload for persistent mode (no effort/summary)."""
    return {
        "experimental": {
            "persistent": {
                "deadline": deadline or PERSISTENT_REASONING_DEADLINE,
            }
        }
    }


def build_configuration_update_item(
    deadline: str = PERSISTENT_REASONING_DEADLINE,
) -> dict[str, Any]:
    """Input item that renews the deadline for another 24 hours."""
    return {
        "type": CONFIGURATION_UPDATE_ITEM_TYPE,
        "reasoning": build_persistent_reasoning_payload(deadline),
    }


def append_configuration_update_after_tool_output(
    input_items: Any,
    deadline: str = PERSISTENT_REASONING_DEADLINE,
) -> list[Any] | None:
    """Insert one ``configuration_update`` right after the last tool result.

    Returns ``None`` when the input has no ``function_call_output`` or already
    carries a ``configuration_update``; callers must not fabricate an item in
    those cases. The returned list is a shallow copy; the caller's list is left
    untouched so a failed retry cannot corrupt the original request.
    """
    if not isinstance(input_items, list) or not input_items:
        return None

    last_tool_output_index = -1
    for index, item in enumerate(input_items):
        if isinstance(item, dict) and item.get("type") == "function_call_output":
            last_tool_output_index = index
    if last_tool_output_index < 0:
        return None
    if any(
        isinstance(item, dict) and item.get("type") == CONFIGURATION_UPDATE_ITEM_TYPE
        for item in input_items
    ):
        return None

    updated = list(input_items)
    updated.insert(last_tool_output_index + 1, build_configuration_update_item(deadline))
    return updated


def build_clock_tool() -> dict[str, Any]:
    return {"type": CLOCK_TOOL_TYPE}


def ensure_clock_tool(tools: Any) -> list[dict[str, Any]]:
    """Return tool list with the hosted clock tool present exactly once."""
    normalized: list[dict[str, Any]] = []
    if isinstance(tools, list):
        normalized = [tool for tool in tools if isinstance(tool, dict)]
    if any(tool.get("type") == CLOCK_TOOL_TYPE for tool in normalized):
        return normalized
    return [*normalized, build_clock_tool()]


def request_uses_persistent_reasoning(responses_kwargs: dict[str, Any]) -> bool:
    reasoning = responses_kwargs.get("reasoning")
    if not isinstance(reasoning, dict):
        return False
    experimental = reasoning.get("experimental")
    if not isinstance(experimental, dict):
        return False
    persistent = experimental.get("persistent")
    return isinstance(persistent, dict) and bool(persistent.get("deadline"))


def background_wait_budget_seconds(responses_kwargs: Any) -> float | None:
    """Wall-clock budget for polling/resuming a background response.

    Returns the persistent 24h window (+ slack) for persistent reasoning
    requests, and ``None`` for ordinary background requests so their existing
    short poll cap is unchanged.
    """
    if isinstance(responses_kwargs, dict) and request_uses_persistent_reasoning(responses_kwargs):
        return PERSISTENT_REASONING_BACKGROUND_WAIT_SECONDS
    return None


def validate_persistent_reasoning_request(
    responses_kwargs: dict[str, Any],
    *,
    model_name: Any = None,
) -> None:
    """Fail closed on documented persistent reasoning limitations.

    Persistent reasoning is not supported with the Conversations API, the
    Responses ``truncation`` parameter, or Responses multi-agent.
    """
    if not request_uses_persistent_reasoning(responses_kwargs):
        return

    effective_model = responses_kwargs.get("model") or model_name
    if not supports_persistent_reasoning(effective_model):
        raise ValueError(
            "Persistent reasoning is only supported on gpt-6.3-astra in the Responses API "
            f"(model={effective_model!r}). Disable reasoning.persistent for this model."
        )

    if responses_kwargs.get("truncation") is not None:
        raise ValueError(
            "Persistent reasoning is not supported with the Responses API 'truncation' parameter. "
            "Remove truncation (or disable reasoning.persistent)."
        )

    if responses_kwargs.get("conversation") is not None:
        raise ValueError(
            "Persistent reasoning is not supported with the Conversations API ('conversation'). "
            "Use stateless history replay (store=false + reasoning.encrypted_content) or previous_response_id."
        )

    extra_body = responses_kwargs.get("extra_body")
    multi_agent = extra_body.get("multi_agent") if isinstance(extra_body, dict) else None
    if multi_agent or responses_kwargs.get("multi_agent"):
        raise ValueError(
            "Persistent reasoning is not supported with Responses multi-agent. "
            "Disable multi_agent (or reasoning.persistent)."
        )


def build_timing_content_part(
    item: Any,
    *,
    provider_name: str,
    get: Any,
    response_id: str | None = None,
) -> dict[str, Any] | None:
    """Convert one Responses timing output item into a durable UCF content part.

    The part keeps the wire fields needed for ordered stateless replay
    (``id``/``call_id``/``deadline``/``reason``/``current_time``/``output``).
    """
    item_type = get(item, "type")
    if item_type not in TIMING_ITEM_TYPES:
        return None

    part: dict[str, Any] = {
        "type": item_type,
        "provider": provider_name,
        "openai_input_item_type": item_type,
    }
    for key in ("id", "call_id", "deadline", "reason", "current_time", "output", "status"):
        value = get(item, key)
        if isinstance(value, str) and value.strip():
            part[key] = value.strip()
    if isinstance(response_id, str) and response_id.strip():
        part["openai_response_id"] = response_id.strip()
    return part


def normalize_direct_input_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a replayed timing / configuration_update input item."""
    item_type = item.get("type")
    if item_type == CONFIGURATION_UPDATE_ITEM_TYPE:
        reasoning = item.get("reasoning")
        if not isinstance(reasoning, dict):
            raise ValueError(
                "OpenAI configuration_update input item requires a 'reasoning' object "
                "with experimental.persistent.deadline='24h'"
            )
        normalized = build_configuration_update_item()
        # Preserve an explicit deadline only when it is the supported value.
        experimental = reasoning.get("experimental")
        persistent = experimental.get("persistent") if isinstance(experimental, dict) else None
        deadline = persistent.get("deadline") if isinstance(persistent, dict) else None
        if isinstance(deadline, str) and deadline.strip() and deadline.strip() != PERSISTENT_REASONING_DEADLINE:
            logger.warning(
                "[OpenAI Persistent] configuration_update deadline=%s is not supported; using '24h'",
                deadline,
            )
        return normalized

    if item_type not in TIMING_ITEM_TYPES:
        return None

    normalized: dict[str, Any] = {"type": item_type}
    for key in ("id", "call_id", "deadline", "reason", "current_time", "output", "status"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            normalized[key] = value.strip()
    if len(normalized) == 1:
        raise ValueError(f"OpenAI {item_type} input item is missing its wire fields")
    return normalized


def summarize_timing_items(output_items: Any, *, get: Any) -> dict[str, Any] | None:
    """Collect timing metadata (latest deadline, clock checks) from response.output."""
    if not isinstance(output_items, list):
        return None

    deadline_item: dict[str, Any] | None = None
    current_time: str | None = None
    clock_calls: list[dict[str, Any]] = []
    for item in output_items:
        item_type = get(item, "type")
        if item_type == "reasoning_deadline":
            deadline = get(item, "deadline")
            reason = get(item, "reason")
            if isinstance(deadline, str) and deadline.strip():
                deadline_item = {
                    "deadline": deadline.strip(),
                    "reason": reason.strip() if isinstance(reason, str) and reason.strip() else None,
                    "id": get(item, "id"),
                }
        elif item_type == "current_time_reminder":
            value = get(item, "current_time")
            if isinstance(value, str) and value.strip():
                current_time = value.strip()
        elif item_type == "clock_call_output":
            call_id = get(item, "call_id")
            output = get(item, "output")
            if isinstance(call_id, str) and call_id.strip():
                clock_calls.append({"call_id": call_id.strip(), "output": output})

    if deadline_item is None and current_time is None and not clock_calls:
        return None

    summary: dict[str, Any] = {}
    if deadline_item is not None:
        summary["deadline"] = deadline_item["deadline"]
        if deadline_item.get("reason"):
            summary["reason"] = deadline_item["reason"]
        if isinstance(deadline_item.get("id"), str) and deadline_item["id"].strip():
            summary["deadline_item_id"] = deadline_item["id"].strip()
    if current_time is not None:
        summary["current_time"] = current_time
    if clock_calls:
        summary["clock_checks"] = clock_calls
    return summary


def parse_utc_deadline(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def deadline_requires_renewal(
    deadline_value: Any,
    *,
    now: datetime | None = None,
    renew_before_seconds: float = 0.0,
) -> bool:
    """True when the previous cutoff has passed (or is within the renewal margin)."""
    deadline = parse_utc_deadline(deadline_value)
    if deadline is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return (deadline - current).total_seconds() <= max(0.0, float(renew_before_seconds or 0.0))


def _error_status_code(error: Any) -> int | None:
    for candidate in (
        getattr(error, "status_code", None),
        getattr(error, "status", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            return candidate
    match = re.search(r"\bhttp\s+(\d{3})\b", str(error or ""), re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def build_deadline_expiry_retry_kwargs(responses_kwargs: Any) -> dict[str, Any] | None:
    """Return a request copy carrying the documented expiry remedy.

    The guide's remedy for returning a tool result after the cutoff is: send the
    tool result followed by a ``configuration_update`` item **in the same input
    array**, keeping the original tools (including ``clock``). Setting ``24h``
    again in the top-level reasoning settings does not renew the deadline, so
    the retry only appends the input item.

    Returns ``None`` when the request is not persistent or its input has no tool
    result to anchor the item after.
    """
    if not isinstance(responses_kwargs, dict):
        return None
    if not request_uses_persistent_reasoning(responses_kwargs):
        return None
    updated_input = append_configuration_update_after_tool_output(
        responses_kwargs.get("input")
    )
    if updated_input is None:
        return None
    retry_kwargs = dict(responses_kwargs)
    retry_kwargs["input"] = updated_input
    return retry_kwargs


def should_retry_persistent_deadline_expiry(
    responses_kwargs: Any,
    error: Any,
    *,
    already_retried: bool = False,
) -> bool:
    """True when a provider 400 may be the expired-deadline rejection.

    The guide documents only the HTTP status (400) for returning a tool result
    after the cutoff; it publishes no error code. Detection is therefore
    structural: a 400 on a persistent request whose input carries a tool result
    but no ``configuration_update`` yet. Callers bound the retry to one attempt
    so an unrelated 400 cannot loop.
    """
    if already_retried:
        return False
    if _error_status_code(error) != 400:
        return False
    return build_deadline_expiry_retry_kwargs(responses_kwargs) is not None


def resolve_previous_deadline_from_messages(messages: Any, *, get_metadata: Any) -> str | None:
    """Find the latest persisted reasoning deadline from prior assistant metadata."""
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        metadata = get_metadata(message)
        if not isinstance(metadata, dict):
            continue
        persistent = metadata.get("persistent_reasoning")
        if isinstance(persistent, dict) and persistent.get("transport") != "codex":
            deadline = persistent.get("deadline")
            if isinstance(deadline, str) and deadline.strip():
                return deadline.strip()
        deadline = metadata.get("reasoning_deadline")
        if isinstance(deadline, str) and deadline.strip():
            return deadline.strip()
    return None


__all__ = [
    "PERSISTENT_REASONING_DEADLINE",
    "PERSISTENT_REASONING_MODEL",
    "CLOCK_TOOL_TYPE",
    "TIMING_ITEM_TYPES",
    "CONFIGURATION_UPDATE_ITEM_TYPE",
    "PERSISTENT_DIRECT_INPUT_TYPES",
    "DEADLINE_REASON_ACTIVATED",
    "DEADLINE_REASON_TURN_START",
    "DEADLINE_REASON_UPDATED",
    "DEADLINE_REASON_RENEWING",
    "INCOMPLETE_REASON_DEADLINE_EXCEEDED",
    "PERSISTENT_REASONING_BACKGROUND_WAIT_SECONDS",
    "supports_persistent_reasoning",
    "resolve_persistent_reasoning_settings",
    "build_persistent_reasoning_payload",
    "build_configuration_update_item",
    "append_configuration_update_after_tool_output",
    "build_clock_tool",
    "ensure_clock_tool",
    "request_uses_persistent_reasoning",
    "background_wait_budget_seconds",
    "validate_persistent_reasoning_request",
    "build_timing_content_part",
    "normalize_direct_input_item",
    "summarize_timing_items",
    "parse_utc_deadline",
    "deadline_requires_renewal",
    "build_deadline_expiry_retry_kwargs",
    "should_retry_persistent_deadline_expiry",
    "resolve_previous_deadline_from_messages",
]
