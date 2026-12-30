"""Generic function-call identity and incremental argument/event assembly.

The stream caller owns provider event accounting, item attribution, retry/reset,
final response authority and native-tool dispatch. Read narrow live state fields;
do not copy stream state or retain provider/stream lifecycle objects.
"""
from __future__ import annotations

import logging
from typing import Protocol, cast

from kait_os_main.utils.json_utils import safe_json_dumps
from . import responses_stream_text as text_projection


class FunctionCallProvider(Protocol):
    def _get_attr_or_item(self, payload: object, key: str, default: object = None) -> object: ...
    def _parse_tool_arguments_with_metadata(self, raw_arguments: object) -> tuple[dict[str, object], dict[str, object] | None]: ...


class FunctionCallState(text_projection.Utf16StreamState, Protocol):
    generic_function_call_activity_observed: bool
    generic_function_call_item_ids: set[str]
    generic_function_call_call_ids: set[str]
    generic_function_call_name_by_call_id: dict[str, str]
    generic_function_call_call_id_by_item_id: dict[str, str]
    generic_function_call_partial_arguments: dict[str, str]
    generic_function_call_partial_emit_lengths: dict[str, int]
    surfaced_generic_tool_call_ids: set[str]


class _CallerModel(Protocol):
    def model_dump(self, *, exclude_none: bool) -> object: ...


logger = logging.getLogger("kait_os_main.core.llm_direct.providers.openai.modules.invocation_parts.execution.responses_stream")
_GENERIC_TOOL_CALL_PARTIAL_UPDATE_MIN_CHARS = 2048


def _normalize_optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _truncate_debug_text(value: object, *, max_len: int = 240) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else safe_json_dumps(value, ensure_ascii=False)
    normalized = text.strip()
    if not normalized:
        return None
    if len(normalized) <= max_len:
        return normalized
    return f"{normalized[:max_len].rstrip()}…"


def _log_generic_function_call_state(
    stage: str,
    state: FunctionCallState,
    *,
    call_id: str | None = None,
    function_name: str | None = None,
    item_id: str | None = None,
    payload: object = None,
) -> None:
    summary: dict[str, object] = {
        "stage": stage,
        "call_id": call_id,
        "function_name": function_name,
        "item_id": item_id,
        "observed": bool(state.generic_function_call_activity_observed),
        "call_ids": sorted(state.generic_function_call_call_ids),
        "item_ids": sorted(state.generic_function_call_item_ids),
        "surfaced_call_ids": sorted(state.surfaced_generic_tool_call_ids),
    }
    if call_id and call_id in state.generic_function_call_partial_arguments:
        summary["partial_arguments_preview"] = _truncate_debug_text(
            state.generic_function_call_partial_arguments.get(call_id)
        )
    if call_id and call_id in state.generic_function_call_name_by_call_id:
        summary["resolved_name"] = state.generic_function_call_name_by_call_id.get(call_id)
    payload_preview = _truncate_debug_text(payload)
    if payload_preview is not None:
        summary["payload_preview"] = payload_preview
    logger.debug("[OpenAI Stream][GenericToolCallState] %s", safe_json_dumps(summary, ensure_ascii=False))


def _build_generic_function_call_diagnostics(
    state: FunctionCallState,
    *,
    max_entries: int = 8,
) -> dict[str, object]:
    diagnostics: dict[str, object] = {
        "call_count": len(state.generic_function_call_call_ids),
        "item_count": len(state.generic_function_call_item_ids),
        "surfaced_call_count": len(state.surfaced_generic_tool_call_ids),
    }

    sorted_names = sorted(
        (call_id, name)
        for call_id, name in state.generic_function_call_name_by_call_id.items()
        if isinstance(call_id, str) and call_id and isinstance(name, str) and name
    )
    if sorted_names:
        diagnostics["call_names_by_id"] = dict(sorted_names[:max_entries])
        diagnostics["call_names_truncated"] = len(sorted_names) > max_entries

    sorted_remaps = sorted(
        (item_id, call_id)
        for item_id, call_id in state.generic_function_call_call_id_by_item_id.items()
        if isinstance(item_id, str) and item_id and isinstance(call_id, str) and call_id
    )
    if sorted_remaps:
        diagnostics["item_to_call_id"] = dict(sorted_remaps[:max_entries])
        diagnostics["item_to_call_id_truncated"] = len(sorted_remaps) > max_entries

    sorted_partials = sorted(
        (call_id, preview)
        for call_id, preview in (
            (
                call_id,
                _truncate_debug_text(partial_arguments),
            )
            for call_id, partial_arguments in state.generic_function_call_partial_arguments.items()
        )
        if isinstance(call_id, str) and call_id and isinstance(preview, str) and preview
    )
    if sorted_partials:
        diagnostics["partial_arguments_preview_by_id"] = dict(sorted_partials[:max_entries])
        diagnostics["partial_arguments_truncated"] = len(sorted_partials) > max_entries

    return diagnostics


def _resolve_function_call_identity(
    provider: FunctionCallProvider,
    payload: object,
    state: FunctionCallState,
) -> tuple[str | None, str | None, str | None]:
    item_id = _normalize_optional_str(provider._get_attr_or_item(payload, "item_id"))
    fallback_id = _normalize_optional_str(provider._get_attr_or_item(payload, "id"))
    call_id = _normalize_optional_str(provider._get_attr_or_item(payload, "call_id"))
    function_name = _normalize_optional_str(provider._get_attr_or_item(payload, "name"))

    if item_id is None:
        item_id = fallback_id
    if call_id is None and item_id is not None:
        call_id = state.generic_function_call_call_id_by_item_id.get(item_id)
    if call_id is None:
        call_id = fallback_id
    if function_name is None and call_id is not None:
        function_name = state.generic_function_call_name_by_call_id.get(call_id)

    if item_id is not None and call_id is not None:
        state.generic_function_call_call_id_by_item_id[item_id] = call_id
    if call_id is not None and function_name is not None:
        state.generic_function_call_name_by_call_id[call_id] = function_name

    return call_id, function_name, item_id


def _remember_generic_function_call(
    *,
    state: FunctionCallState,
    call_id: str | None,
    item_id: str | None,
    function_name: str | None,
) -> None:
    state.generic_function_call_activity_observed = True
    if item_id:
        state.generic_function_call_item_ids.add(item_id)
    if call_id:
        state.generic_function_call_call_ids.add(call_id)
    if item_id and call_id:
        state.generic_function_call_call_id_by_item_id[item_id] = call_id
    if call_id and function_name:
        state.generic_function_call_name_by_call_id[call_id] = function_name


def _extract_function_call_arguments_text(provider: FunctionCallProvider, payload: object) -> str | None:
    for key in ("delta.arguments", "arguments", "arguments_text", "text"):
        candidate = provider._get_attr_or_item(payload, key)
        if isinstance(candidate, str) and candidate:
            return candidate
    delta_payload = provider._get_attr_or_item(payload, "delta")
    if isinstance(delta_payload, dict):
        for key in ("arguments", "text"):
            candidate = delta_payload.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
    if isinstance(delta_payload, str) and delta_payload:
        return delta_payload
    return None


def _build_generic_tool_call_start_event(*, tool_call_id: str, function_name: str) -> dict[str, object]:
    return {
        "type": "tool_call_start",
        "id": tool_call_id,
        "name": function_name,
    }


def _build_generic_tool_call_partial_event(
    *,
    tool_call_id: str,
    function_name: str,
    partial_arguments: str,
    emitted_offset: int = 0,
) -> dict[str, object]:
    return {
        "type": "tool_call_partial",
        "id": tool_call_id,
        "name": function_name,
        # In-process only: the streaming handler records this in the progress
        # segment for re-entry/catchup and puts the delta on the wire. It is not
        # truncated — the model is still writing it, so a preview cap here only
        # ever damaged what the live UI could show.
        "partial_arguments": partial_arguments,
        # Characters added since the previous emit. Re-sending the accumulated
        # snapshot per update grew transfer with the square of the argument size.
        "partial_arguments_delta": partial_arguments[emitted_offset:],
        "partial_arguments_length": len(partial_arguments),
    }


def _resolve_generic_tool_call_partial_emit_offset(
    state: FunctionCallState,
    *,
    tool_call_id: str,
    current_length: int,
    force: bool = False,
) -> int | None:
    """Offset already emitted for this tool call, or None when no update is due."""
    if current_length <= 0:
        return None
    previous_length = state.generic_function_call_partial_emit_lengths.get(tool_call_id, 0)
    if not force and current_length - previous_length < _GENERIC_TOOL_CALL_PARTIAL_UPDATE_MIN_CHARS:
        return None
    state.generic_function_call_partial_emit_lengths[tool_call_id] = current_length
    return previous_length


def _build_generic_tool_call_event(
    provider: FunctionCallProvider,
    *,
    tool_call_id: str,
    function_name: str,
    raw_arguments: object,
) -> dict[str, object]:
    if isinstance(raw_arguments, str):
        raw_arguments = text_projection._normalize_complete_utf16_surrogates(raw_arguments)
    parsed_arguments, invalid_tool_arguments = provider._parse_tool_arguments_with_metadata(
        raw_arguments
    )
    event: dict[str, object] = {
        "type": "tool_call",
        "id": tool_call_id,
        "name": function_name,
        "args": parsed_arguments,
    }
    if isinstance(invalid_tool_arguments, dict) and invalid_tool_arguments:
        event["invalid_tool_arguments"] = invalid_tool_arguments
    return event


def _events_from_function_call_arguments_delta(
    provider: FunctionCallProvider,
    event: object,
    state: FunctionCallState,
) -> list[dict[str, object]]:
    tool_call_id, function_name, item_id = _resolve_function_call_identity(provider, event, state)
    if not tool_call_id or not function_name:
        return []

    delta = _extract_function_call_arguments_text(provider, event)
    if not isinstance(delta, str) or not delta:
        return []

    _remember_generic_function_call(
        state=state,
        call_id=tool_call_id,
        item_id=item_id,
        function_name=function_name,
    )
    delta = text_projection._coalesce_utf16_stream_fragment(
        state,
        channel=f"function_arguments:{tool_call_id}",
        fragment=delta,
    )
    if not delta:
        return []
    next_partial_arguments = f"{state.generic_function_call_partial_arguments.get(tool_call_id, '')}{delta}"
    state.generic_function_call_partial_arguments[tool_call_id] = next_partial_arguments
    _log_generic_function_call_state(
        "arguments_delta",
        state,
        call_id=tool_call_id,
        function_name=function_name,
        item_id=item_id,
        payload=delta,
    )
    emitted_offset = _resolve_generic_tool_call_partial_emit_offset(
        state,
        tool_call_id=tool_call_id,
        current_length=len(next_partial_arguments),
    )
    if emitted_offset is None:
        return []
    return [
        _build_generic_tool_call_partial_event(
            tool_call_id=tool_call_id,
            function_name=function_name,
            partial_arguments=next_partial_arguments,
            emitted_offset=emitted_offset,
        )
    ]


def _events_from_function_call_arguments_done(
    provider: FunctionCallProvider,
    event: object,
    state: FunctionCallState,
) -> list[dict[str, object]]:
    tool_call_id, function_name, item_id = _resolve_function_call_identity(provider, event, state)
    if not tool_call_id or not function_name:
        return []

    arguments_text = _extract_function_call_arguments_text(provider, event)
    if not isinstance(arguments_text, str) or not arguments_text:
        return []
    text_projection._clear_pending_utf16_stream_fragment(
        state,
        channel=f"function_arguments:{tool_call_id}",
    )
    arguments_text = text_projection._normalize_complete_utf16_surrogates(arguments_text)

    _remember_generic_function_call(
        state=state,
        call_id=tool_call_id,
        item_id=item_id,
        function_name=function_name,
    )
    state.generic_function_call_partial_arguments[tool_call_id] = arguments_text
    _log_generic_function_call_state(
        "arguments_done",
        state,
        call_id=tool_call_id,
        function_name=function_name,
        item_id=item_id,
        payload=arguments_text,
    )
    emitted_offset = _resolve_generic_tool_call_partial_emit_offset(
        state,
        tool_call_id=tool_call_id,
        current_length=len(arguments_text),
        force=True,
    )
    return [
        _build_generic_tool_call_partial_event(
            tool_call_id=tool_call_id,
            function_name=function_name,
            partial_arguments=arguments_text,
            emitted_offset=emitted_offset or 0,
        )
    ]


def _events_from_function_call_output(
    provider: FunctionCallProvider,
    event: object,
    state: FunctionCallState,
) -> list[dict[str, object]]:
    output = provider._get_attr_or_item(event, "output", {})
    function_name = provider._get_attr_or_item(output, "function_name")
    if function_name:
        tool_call_id, resolved_name, item_id = _resolve_function_call_identity(provider, output, state)
        _remember_generic_function_call(
            state=state,
            call_id=tool_call_id,
            item_id=item_id,
            function_name=resolved_name or function_name,
        )
        _log_generic_function_call_state(
            "function_call_output_added",
            state,
            call_id=tool_call_id,
            function_name=resolved_name or function_name,
            item_id=item_id,
            payload=output,
        )
        return []
    return []


def events_from_function_call_added(
    provider: FunctionCallProvider,
    item: object,
    state: FunctionCallState,
) -> list[dict[str, object]]:
    tool_call_id, function_name, item_id = _resolve_function_call_identity(provider, item, state)
    logger.info("[OpenAI Stream] Function call added: %s", function_name)
    if not tool_call_id or not function_name:
        return []

    _remember_generic_function_call(
        state=state,
        call_id=tool_call_id,
        item_id=item_id,
        function_name=function_name,
    )
    _log_generic_function_call_state(
        "output_item_added",
        state,
        call_id=tool_call_id,
        function_name=function_name,
        item_id=item_id,
        payload=item,
    )
    return [
        _build_generic_tool_call_start_event(
            tool_call_id=tool_call_id,
            function_name=function_name,
        )
    ]


def events_from_function_call_done(
    provider: FunctionCallProvider,
    item: object,
    state: FunctionCallState,
) -> list[dict[str, object]]:
    tool_call_id, function_name, item_id = _resolve_function_call_identity(provider, item, state)
    arguments = provider._get_attr_or_item(item, "arguments")
    if not tool_call_id or not function_name:
        return []
    text_projection._clear_pending_utf16_stream_fragment(
        state,
        channel=f"function_arguments:{tool_call_id}",
    )
    if isinstance(arguments, str):
        arguments = text_projection._normalize_complete_utf16_surrogates(arguments)

    _remember_generic_function_call(
        state=state,
        call_id=tool_call_id,
        item_id=item_id,
        function_name=function_name,
    )
    if isinstance(arguments, str) and arguments:
        state.generic_function_call_partial_arguments[tool_call_id] = arguments
    state.surfaced_generic_tool_call_ids.add(tool_call_id)
    _log_generic_function_call_state(
        "output_item_done",
        state,
        call_id=tool_call_id,
        function_name=function_name,
        item_id=item_id,
        payload=arguments,
    )
    tool_call_event = _build_generic_tool_call_event(
        provider,
        tool_call_id=tool_call_id,
        function_name=function_name,
        raw_arguments=arguments,
    )
    # GPT-5.6 Programmatic Tool Calling: program-issued function call은 caller
    # 링크({type: "program", caller_id: ...})를 유지해야 애플리케이션이
    # function_call_output에 call_id/caller를 그대로 되돌려줄 수 있다.
    caller = provider._get_attr_or_item(item, "caller")
    if isinstance(caller, str) and caller.strip():
        tool_call_event["caller"] = caller.strip()
    elif isinstance(caller, dict) and caller:
        tool_call_event["caller"] = caller
    elif caller is not None and hasattr(caller, "model_dump"):
        try:
            normalized_caller = cast(_CallerModel, caller).model_dump(exclude_none=True)
        except Exception:
            normalized_caller = None
        if isinstance(normalized_caller, dict) and normalized_caller:
            tool_call_event["caller"] = normalized_caller
    return [tool_call_event]
