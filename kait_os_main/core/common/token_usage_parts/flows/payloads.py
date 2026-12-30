from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast

from kait_os_main.core.common.token_billing import merge_request_conditions
from kait_os_main.core.common.token_usage_parts.contracts.constants import (
    TOKEN_GRID_SCOPES,
    TokenGridScope,
)
from kait_os_main.core.common.token_usage_parts.core.normalization import (
    _safe_int,
    merge_usage_totals,
    normalize_observed_usage_payload,
    normalize_usage_payload,
    usage_has_observed_io,
)
from kait_os_main.utils.json_utils import clone_json_value

USAGE_REPORTING_KEY = "usage_reporting"


def reported_token_count(value: Any) -> int | None:
    """Presence evidence, not billing coercion: never truncate a fraction to zero."""
    if isinstance(value, str):
        value = value.strip()
        if not (value.isascii() and value.isdecimal() and len(value) <= 19):
            return None
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else None


def build_usage_reporting_payload(
    reported_values: Mapping[str, Any] | None, *, derived_fields: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Keep per-call evidence outside compatibility zeros and multi-call totals."""
    if not reported_values:
        return None
    reported = {key for key, value in reported_values.items() if reported_token_count(value) is not None}
    unknown = set(reported_values) - reported
    derived = unknown.intersection(derived_fields)
    return {
        "version": "v1", "scope": "provider_call",
        "reported_fields": sorted(reported), "derived_fields": sorted(derived),
        "unknown_fields": sorted(unknown - derived),
    }


def build_token_usage_payload(
    *,
    usage: dict[str, Any] | None,
    iteration: int | None = None,
    prompt_snapshot: dict[str, Any] | None = None,
    context_token_trace: dict[str, Any] | None = None,
    tool_binding_trace: dict[str, Any] | None = None,
    tool_context_trace: dict[str, Any] | None = None,
    overflow_recovery_mode: str | None = None,
    request_conditions: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """표준 token_usage payload 생성.

    ``request_conditions``는 프로바이더가 **실제로 보낸 요청**에서 관측한 과금 조건이다
    (예: 캐시 TTL, 서비스 티어). ``totals``는 화이트리스트 정규화라 숫자 버킷만 남으므로,
    조건은 별도 최상위 키로 실어야 원장까지 살아남는다.
    """
    normalized_usage = normalize_usage_payload(usage if isinstance(usage, dict) else {})
    has_payload = bool(
        normalized_usage or prompt_snapshot or context_token_trace or tool_binding_trace or tool_context_trace
    )
    if not has_payload:
        return None

    payload: dict[str, Any] = {"version": "v1"}

    if iteration is not None:
        payload["iteration"] = iteration
    if prompt_snapshot:
        payload["prompt"] = clone_json_value(prompt_snapshot)
    if context_token_trace:
        payload["context"] = clone_json_value(context_token_trace)
    if tool_binding_trace:
        payload["tools"] = clone_json_value(tool_binding_trace)
    if tool_context_trace:
        payload["tool_context"] = clone_json_value(tool_context_trace)
    if normalized_usage:
        payload["totals"] = clone_json_value(normalized_usage)
    if isinstance(overflow_recovery_mode, str) and overflow_recovery_mode.strip():
        payload["overflow_recovery_mode"] = overflow_recovery_mode.strip().lower()
    if isinstance(request_conditions, dict) and request_conditions:
        payload["request_conditions"] = clone_json_value(request_conditions)

    return payload


def _resolve_prompt_capacity(prompt_snapshot: dict[str, Any] | None) -> int | None:
    if not isinstance(prompt_snapshot, dict):
        return None
    limits = prompt_snapshot.get("limits")
    if not isinstance(limits, dict):
        return None

    prompt_budget = cast("int | None", _safe_int(limits.get("prompt_budget")))
    if prompt_budget is not None and prompt_budget > 0:
        return prompt_budget
    input_limit = cast("int | None", _safe_int(limits.get("input_limit")))
    if input_limit is not None and input_limit > 0:
        return input_limit
    return None


def _build_grid_segments(
    *,
    usage: dict[str, int],
    context_tokens: int,
    tools_tokens: int,
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []

    def _append_segment(key: str, tokens: int) -> None:
        safe_tokens = max(int(tokens), 0)
        if safe_tokens <= 0:
            return
        segments.append({"key": key, "tokens": safe_tokens})

    _append_segment("context", context_tokens)
    _append_segment("tools", tools_tokens)
    _append_segment("input", usage.get("input_tokens", 0))
    _append_segment("output", usage.get("output_tokens", 0))
    _append_segment("cached", usage.get("cached_tokens", 0))
    _append_segment("reasoning", usage.get("reasoning_tokens", 0))
    return segments


def build_token_grid_payload(
    token_usage: dict[str, Any] | None,
    *,
    step: int | None = None,
    processor_name: str | None = None,
    scope: TokenGridScope = "turn",
) -> dict[str, Any] | None:
    """
    Claude Code 스타일의 토큰 공간(grid) 업데이트 payload를 생성합니다.
    """
    if not isinstance(token_usage, dict):
        return None

    usage_candidate = token_usage.get("usage") or token_usage.get("totals")
    usage = normalize_usage_payload(usage_candidate if isinstance(usage_candidate, dict) else {})

    prompt_snapshot = token_usage.get("prompt")
    prompt_total = _safe_int(prompt_snapshot.get("total_tokens")) if isinstance(prompt_snapshot, dict) else None
    capacity = _resolve_prompt_capacity(prompt_snapshot if isinstance(prompt_snapshot, dict) else None)

    context_trace = token_usage.get("context")
    context_totals = context_trace.get("totals") if isinstance(context_trace, dict) else {}
    context_tokens = _safe_int(context_totals.get("estimated_tokens")) if isinstance(context_totals, dict) else 0

    tool_context_trace = token_usage.get("tool_context")
    tool_context_totals = tool_context_trace.get("totals") if isinstance(tool_context_trace, dict) else {}
    tool_context_tokens = None
    if isinstance(tool_context_trace, dict):
        tool_context_tokens = _safe_int(tool_context_trace.get("applied_payload_tokens"))
        if tool_context_tokens is None:
            tool_context_tokens = _safe_int(tool_context_trace.get("estimated_tokens"))
    if tool_context_tokens is None and isinstance(tool_context_totals, dict):
        tool_context_tokens = _safe_int(tool_context_totals.get("payload_tokens"))

    tool_trace = token_usage.get("tools")
    tools_tokens = (
        tool_context_tokens
        if tool_context_tokens is not None
        else (_safe_int(tool_trace.get("estimated_tokens")) if isinstance(tool_trace, dict) else 0)
    )

    used_tokens = 0
    remaining = None
    usage_percent = None

    # scope="turn"은 누적 사용량(중복 없는 총량)을 기준으로 표시합니다.
    # prompt snapshot(단일 iteration 기준)과 섞이면 모순된 숫자가 나와 capacity/remaining은 비활성화합니다.
    if scope not in TOKEN_GRID_SCOPES:
        raise ValueError(f"Unsupported token grid scope: {scope!r}")

    if scope == "turn":
        used_tokens = (
            _safe_int(usage.get("total_tokens"))
            or _safe_int(usage.get("input_tokens"))
            or 0
        )
        used_tokens = max(used_tokens, 0)
        capacity = None
    else:
        used_tokens = _safe_int(prompt_total)
        if used_tokens is None:
            used_tokens = _safe_int(usage.get("input_tokens"))
        used_tokens = max(used_tokens or 0, 0)

        if capacity is not None and capacity > 0:
            remaining = max(capacity - used_tokens, 0)
            usage_percent = round(max((used_tokens / capacity) * 100.0, 0.0), 2)

    payload: dict[str, Any] = {
        "version": "v1",
        "scope": scope,
        "grid_metric": "turn_provider_usage" if scope == "turn" else "prompt_occupancy",
        "grid": {
            "used_tokens": used_tokens,
            "capacity_tokens": capacity,
            "remaining_tokens": remaining,
            "usage_percent": usage_percent,
        },
        "segments": _build_grid_segments(
            usage=usage,
            context_tokens=context_tokens or 0,
            tools_tokens=tools_tokens or 0,
        ),
        "totals": usage or None,
    }

    if isinstance(prompt_snapshot, dict) and prompt_snapshot:
        # token_grid_update follows token_usage in the live stream. Preserve the
        # prompt snapshot on both events so the later grid event cannot downgrade
        # current prompt occupancy into cumulative provider usage.
        payload["prompt_snapshot"] = clone_json_value(prompt_snapshot)
    if step is not None:
        payload["step"] = step
    if processor_name:
        payload["processor_name"] = processor_name
    if isinstance(token_usage.get("iteration"), int):
        payload["iteration"] = token_usage["iteration"]
    if isinstance(token_usage.get("overflow_recovery_mode"), str) and token_usage.get("overflow_recovery_mode", "").strip():
        payload["overflow_recovery_mode"] = token_usage["overflow_recovery_mode"].strip().lower()
    if isinstance(context_trace, dict) and context_trace:
        # Keep live token_grid_update rich enough for the Studio footprint panel.
        # Persistence still owns the canonical copy under token_usage.context;
        # this root projection prevents grid-only updates from degrading to a
        # segment-only "breakdown unavailable" view when the final streaming
        # persistence event is the only event carrying ContextBuilder trace data.
        payload["context_token_trace"] = clone_json_value(context_trace)
    if isinstance(tool_context_trace, dict) and tool_context_trace:
        # Keep live token_grid_update rich enough for the Studio footprint panel.
        # Persistence still owns the canonical copy under token_usage.tool_context;
        # this root projection prevents grid-only updates from degrading to a
        # segment-only "breakdown unavailable" view when providers do not emit a
        # separate usage_metadata event.
        payload["tool_context_trace"] = clone_json_value(tool_context_trace)

    return payload


def _to_iteration_records(
    token_usage: dict[str, Any],
    *,
    skip_iterations: set[int] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(token_usage, dict):
        return []

    records = token_usage.get("iterations")
    if isinstance(records, list):
        valid = [item for item in records if isinstance(item, dict)]
        if valid:
            if skip_iterations is not None:
                # Callers that already hold the winning record for an iteration
                # pass it here: the replaced record is dropped by the dedup pass
                # below, so cloning it is pure waste on a cumulative accumulator
                # (93 iterations x 260 turn messages measured 3.3s of cloning).
                valid = [
                    item
                    for item in valid
                    if _safe_int(item.get("iteration")) not in skip_iterations
                ]
                if not valid:
                    return []
            return [clone_json_value(item) for item in valid]

    single = clone_json_value(token_usage)
    single.pop("iterations", None)
    return [single]


def merge_token_usage_payload(base: dict[str, Any] | None, incoming: dict[str, Any] | None) -> dict[str, Any] | None:
    """token_usage payload를 재귀 iteration 기준으로 누적 병합."""
    if not isinstance(base, dict) and not isinstance(incoming, dict):
        return None
    if not isinstance(base, dict):
        return cast("dict[str, Any]", clone_json_value(incoming))
    if not isinstance(incoming, dict):
        return cast("dict[str, Any]", clone_json_value(base))

    merged: dict[str, Any] = {"version": "v1"}

    incoming_records = _to_iteration_records(incoming)
    # The dedup pass below is last-writer-wins per iteration, so a base record
    # whose iteration the incoming payload also carries can never survive. Skip
    # cloning it: on a cumulative snapshot stream this removes the base half of
    # the merge entirely instead of re-cloning every prior iteration per message.
    overwritten_iterations = {
        iteration
        for iteration in (_safe_int(record.get("iteration")) for record in incoming_records)
        if iteration is not None
    }
    all_records = (
        _to_iteration_records(base, skip_iterations=overwritten_iterations)
        + incoming_records
    )
    deduped_records: dict[int, dict[str, Any]] = {}
    append_records: list[dict[str, Any]] = []

    for record in all_records:
        iteration = _safe_int(record.get("iteration"))
        if iteration is None:
            append_records.append(record)
            continue
        deduped_records[iteration] = record

    iterations = [deduped_records[key] for key in sorted(deduped_records.keys())] + append_records
    if iterations:
        merged["iterations"] = iterations

    totals: dict[str, int] = {}
    for record in iterations:
        usage = record.get("usage") or record.get("totals")
        if isinstance(usage, dict):
            observed_usage = normalize_observed_usage_payload(usage)
            if usage_has_observed_io(observed_usage):
                totals = merge_usage_totals(totals, observed_usage)
    if totals:
        merged["totals"] = totals

    for key in ("context", "tools", "tool_context", "prompt"):
        incoming_value = incoming.get(key)
        base_value = base.get(key)
        if incoming_value is not None:
            merged[key] = clone_json_value(incoming_value)
        elif base_value is not None:
            merged[key] = clone_json_value(base_value)

    # Pricing conditions must NOT follow the last-writer rule above: an entry that
    # rolls up one base request and one surcharged request is described by neither
    # observation, so disagreement collapses to a mixed marker instead of a winner.
    merged_conditions = merge_request_conditions(
        base.get("request_conditions") if isinstance(base.get("request_conditions"), dict) else None,
        incoming.get("request_conditions") if isinstance(incoming.get("request_conditions"), dict) else None,
    )
    if merged_conditions:
        merged["request_conditions"] = merged_conditions

    if "iteration" in incoming and isinstance(incoming.get("iteration"), int):
        merged["iteration"] = incoming["iteration"]
    elif "iteration" in base and isinstance(base.get("iteration"), int):
        merged["iteration"] = base["iteration"]

    incoming_mode = incoming.get("overflow_recovery_mode")
    base_mode = base.get("overflow_recovery_mode")
    if isinstance(incoming_mode, str) and incoming_mode.strip():
        merged["overflow_recovery_mode"] = incoming_mode.strip().lower()
    elif isinstance(base_mode, str) and base_mode.strip():
        merged["overflow_recovery_mode"] = base_mode.strip().lower()

    return merged


__all__ = [
    "USAGE_REPORTING_KEY",
    "build_token_usage_payload",
    "build_token_grid_payload",
    "build_usage_reporting_payload",
    "reported_token_count",
    "merge_token_usage_payload",
]
