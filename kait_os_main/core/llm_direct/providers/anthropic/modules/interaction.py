"""Anthropic provider request/stream interaction mixin."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any

from kait_os_main.core.common.enums import ChunkType, ContentPartType, SegmentType
from kait_os_main.core.common.error_payload import normalize_raw_error_snapshot
from kait_os_main.core.common.token_billing_parts.contracts.request_conditions import (
    normalize_request_conditions,
)
from kait_os_main.core.common.token_usage import build_provider_tool_context_trace_from_request
from kait_os_main.utils.json_utils import safe_json_dumps, to_json_compatible

from ....message import Message

logger = logging.getLogger(__name__)

_TOOL_CALL_PARTIAL_UPDATE_MIN_CHARS = 2048


def _tool_context_trace_has_applied_payload(trace: dict[str, Any] | None) -> bool:
    return isinstance(trace, dict) and bool(trace.get("applied"))


def _build_anthropic_tool_context_trace(provider: Any, request_kwargs: dict[str, Any], *, conversion_path: str) -> dict[str, Any]:
    return build_provider_tool_context_trace_from_request(
        provider="anthropic",
        provider_variant="anthropic_messages",
        model_name=getattr(provider, "model", None),
        request_payload=request_kwargs,
        conversion_path=conversion_path,
    )


def _build_tool_call_partial_event(
    *,
    tool_call_id: str,
    tool_name: str,
    partial_arguments: str,
    emitted_offset: int = 0,
) -> dict[str, Any]:
    return {
        "type": ChunkType.TOOL_CALL_PARTIAL.value,
        "id": tool_call_id,
        "tool_call_id": tool_call_id,
        "tool_use_id": tool_call_id,
        "name": tool_name,
        "tool_name": tool_name,
        # In-process only: the streaming handler records this in the progress
        # segment for re-entry/catchup and puts the delta on the wire. It is not
        # truncated — the model is still writing it, so a preview cap here only
        # ever damaged what the live UI could show.
        "partial_arguments": partial_arguments,
        # Characters added since the previous emit. Re-sending the accumulated
        # snapshot per update grew transfer with the square of the argument size.
        "partial_arguments_delta": partial_arguments[emitted_offset:],
        "partial_arguments_length": len(partial_arguments),
        "provider": "anthropic",
    }


def _resolve_tool_call_partial_emit_offset(state: dict[str, Any], *, current_length: int) -> int | None:
    """Offset already emitted for this tool call, or None when no update is due."""
    previous_length = state.get("partial_emit_length")
    if not isinstance(previous_length, int):
        previous_length = 0
    if current_length <= 0 or current_length - previous_length < _TOOL_CALL_PARTIAL_UPDATE_MIN_CHARS:
        return None
    state["partial_emit_length"] = current_length
    return previous_length


def _should_emit_tool_call_partial(state: dict[str, Any], *, current_length: int) -> bool:
    return _resolve_tool_call_partial_emit_offset(state, current_length=current_length) is not None


class AnthropicProviderInteractionMixin:
    @staticmethod
    def _normalize_sdk_payload(raw_payload: Any) -> dict[str, Any] | None:
        if raw_payload is None:
            return None

        candidate: Any
        if hasattr(raw_payload, "model_dump"):
            try:
                candidate = raw_payload.model_dump(mode="json", exclude_none=True)
            except TypeError:
                candidate = raw_payload.model_dump(exclude_none=True)
        elif hasattr(raw_payload, "__dict__"):
            candidate = {
                key: value
                for key, value in vars(raw_payload).items()
                if not str(key).startswith("_") and value is not None
            }
        elif isinstance(raw_payload, dict):
            candidate = dict(raw_payload)
        else:
            return None

        return candidate if isinstance(candidate, dict) and candidate else None

    @classmethod
    def _normalize_file_metadata_payload(cls, raw_payload: Any) -> dict[str, Any] | None:
        candidate = cls._normalize_sdk_payload(raw_payload)
        if not isinstance(candidate, dict):
            return None

        normalized: dict[str, Any] = {}
        for key in ("id", "type", "filename", "mime_type"):
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                normalized[key] = value.strip()

        size_bytes = candidate.get("size_bytes")
        if isinstance(size_bytes, int) and not isinstance(size_bytes, bool):
            normalized["size_bytes"] = size_bytes

        created_at = candidate.get("created_at")
        if isinstance(created_at, datetime):
            normalized["created_at"] = created_at.isoformat()
        elif isinstance(created_at, str) and created_at.strip():
            normalized["created_at"] = created_at.strip()

        downloadable = candidate.get("downloadable")
        if isinstance(downloadable, bool):
            normalized["downloadable"] = downloadable

        return normalized or None

    @classmethod
    def _normalize_files_page_payload(cls, raw_page: Any) -> dict[str, Any]:
        candidate = cls._normalize_sdk_payload(raw_page) or {}

        normalized: dict[str, Any] = {
            "data": [],
        }

        raw_items = candidate.get("data")
        if isinstance(raw_items, list):
            normalized["data"] = [
                item
                for raw_item in raw_items
                if (item := cls._normalize_file_metadata_payload(raw_item)) is not None
            ]

        has_more = candidate.get("has_more")
        if isinstance(has_more, bool):
            normalized["has_more"] = has_more

        for key in ("first_id", "last_id"):
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                normalized[key] = value.strip()

        return normalized

    def _resolve_files_api(self) -> Any:
        beta_api = getattr(self.client, "beta", None)
        files_api = getattr(beta_api, "files", None) if beta_api is not None else None
        if files_api is None:
            raise RuntimeError("Anthropic beta.files API is not available on this client.")
        return files_api

    @staticmethod
    def _normalize_caller_payload(raw_caller: Any) -> dict[str, Any] | None:
        if raw_caller is None:
            return None
        if hasattr(raw_caller, "model_dump"):
            candidate = raw_caller.model_dump(exclude_none=True)
        elif hasattr(raw_caller, "__dict__"):
            candidate = dict(vars(raw_caller))
        elif isinstance(raw_caller, dict):
            candidate = dict(raw_caller)
        else:
            return None
        return candidate if isinstance(candidate, dict) and candidate else None

    @staticmethod
    def _extract_container_metadata(response: Any) -> dict[str, Any] | None:
        container = getattr(response, "container", None)
        if container is None:
            return None

        if hasattr(container, "model_dump"):
            candidate = container.model_dump(exclude_none=True)
        elif hasattr(container, "__dict__"):
            candidate = dict(vars(container))
        elif isinstance(container, dict):
            candidate = dict(container)
        else:
            candidate = None

        if not isinstance(candidate, dict):
            return None

        container_id = candidate.get("id")
        expires_at = candidate.get("expires_at")
        normalized: dict[str, Any] = {}
        if isinstance(container_id, str) and container_id.strip():
            normalized["id"] = container_id.strip()
        if isinstance(expires_at, str) and expires_at.strip():
            normalized["expires_at"] = expires_at.strip()
        return normalized or None

    @staticmethod
    def _normalize_tool_search_references(raw_references: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_references, list):
            return []

        normalized_references: list[dict[str, Any]] = []
        for raw_reference in raw_references:
            if hasattr(raw_reference, "model_dump"):
                candidate = raw_reference.model_dump(exclude_none=True)
            elif hasattr(raw_reference, "__dict__"):
                candidate = dict(vars(raw_reference))
            elif isinstance(raw_reference, dict):
                candidate = dict(raw_reference)
            else:
                continue
            if isinstance(candidate, dict) and candidate.get("tool_name"):
                normalized_references.append(candidate)

        return normalized_references

    @staticmethod
    def _extract_usage_metadata(usage: Any) -> dict[str, int] | None:
        if not usage:
            return None
        metadata = {
            "prompt_tokens": getattr(usage, "input_tokens", 0) or 0,
            "completion_tokens": getattr(usage, "output_tokens", 0) or 0,
            "cached_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        }
        cache_creation_tokens = getattr(usage, "cache_creation_input_tokens", 0) or 0
        if cache_creation_tokens > 0:
            metadata["cache_creation_tokens"] = cache_creation_tokens
        return metadata

    def _recorded_request_pricing_conditions(self) -> dict[str, Any] | None:
        """Observations recorded when this request's payload was built, if any."""

        recorded = getattr(self, "_last_request_pricing_conditions", None)
        normalized = normalize_request_conditions(recorded, provider="anthropic")
        return normalized or None

    @staticmethod
    def _extract_usage_metadata_details(usage: Any) -> dict[str, Any] | None:
        if usage is None:
            return None

        usage_details: dict[str, Any] = {}

        raw_iterations = getattr(usage, "iterations", None)
        if raw_iterations is None and isinstance(usage, dict):
            raw_iterations = usage.get("iterations")
        if isinstance(raw_iterations, list):
            normalized_iterations: list[dict[str, Any]] = []
            for raw_iteration in raw_iterations:
                if hasattr(raw_iteration, "model_dump"):
                    candidate = raw_iteration.model_dump(exclude_none=True)
                elif hasattr(raw_iteration, "__dict__"):
                    candidate = dict(vars(raw_iteration))
                elif isinstance(raw_iteration, dict):
                    candidate = dict(raw_iteration)
                else:
                    continue

                if not isinstance(candidate, dict):
                    continue

                normalized: dict[str, Any] = {}
                iteration_type = candidate.get("type")
                if isinstance(iteration_type, str) and iteration_type.strip():
                    normalized["type"] = iteration_type.strip()
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                ):
                    value = candidate.get(key)
                    if isinstance(value, bool):
                        continue
                    if isinstance(value, (int, float)):
                        normalized[key] = int(value)
                        continue
                    if isinstance(value, str):
                        stripped = value.strip()
                        if not stripped:
                            continue
                        try:
                            normalized[key] = int(float(stripped))
                        except ValueError:
                            continue
                if normalized:
                    normalized_iterations.append(normalized)

            if normalized_iterations:
                usage_details["iterations"] = normalized_iterations

        raw_cache_creation = getattr(usage, "cache_creation", None)
        if raw_cache_creation is None and isinstance(usage, dict):
            raw_cache_creation = usage.get("cache_creation")
        if raw_cache_creation is not None:
            if hasattr(raw_cache_creation, "model_dump"):
                cache_creation_candidate = raw_cache_creation.model_dump(exclude_none=True)
            elif hasattr(raw_cache_creation, "__dict__"):
                cache_creation_candidate = dict(vars(raw_cache_creation))
            elif isinstance(raw_cache_creation, dict):
                cache_creation_candidate = dict(raw_cache_creation)
            else:
                cache_creation_candidate = None

            if isinstance(cache_creation_candidate, dict):
                normalized_cache_creation: dict[str, int] = {}
                for key, value in cache_creation_candidate.items():
                    if isinstance(key, str) and isinstance(value, bool):
                        continue
                    if isinstance(key, str) and isinstance(value, (int, float)):
                        normalized_cache_creation[key] = int(value)
                        continue
                    if isinstance(key, str) and isinstance(value, str):
                        stripped = value.strip()
                        if not stripped:
                            continue
                        try:
                            normalized_cache_creation[key] = int(float(stripped))
                        except ValueError:
                            continue
                if normalized_cache_creation:
                    usage_details["cache_creation"] = normalized_cache_creation

        return usage_details or None

    @staticmethod
    def _extract_context_management_metadata(response: Any) -> dict[str, Any] | None:
        raw_context_management = getattr(response, "context_management", None)
        if raw_context_management is None and isinstance(response, dict):
            raw_context_management = response.get("context_management")
        if raw_context_management is None:
            return None

        if hasattr(raw_context_management, "model_dump"):
            candidate = raw_context_management.model_dump(exclude_none=True)
        elif hasattr(raw_context_management, "__dict__"):
            candidate = dict(vars(raw_context_management))
        elif isinstance(raw_context_management, dict):
            candidate = dict(raw_context_management)
        else:
            return None

        if not isinstance(candidate, dict):
            return None

        raw_applied_edits = candidate.get("applied_edits")
        if not isinstance(raw_applied_edits, list):
            return None

        normalized_edits: list[dict[str, Any]] = []
        for raw_edit in raw_applied_edits:
            if hasattr(raw_edit, "model_dump"):
                edit_candidate = raw_edit.model_dump(exclude_none=True)
            elif hasattr(raw_edit, "__dict__"):
                edit_candidate = dict(vars(raw_edit))
            elif isinstance(raw_edit, dict):
                edit_candidate = dict(raw_edit)
            else:
                continue
            if isinstance(edit_candidate, dict) and edit_candidate:
                normalized_edits.append(edit_candidate)

        if not normalized_edits:
            return None

        return {"applied_edits": normalized_edits}

    @staticmethod
    def _extract_stop_metadata(response: Any) -> dict[str, Any]:
        metadata: dict[str, Any] = {}

        stop_reason = getattr(response, "stop_reason", None)
        if isinstance(stop_reason, str) and stop_reason.strip():
            metadata["stop_reason"] = stop_reason

        stop_sequence = getattr(response, "stop_sequence", None)
        if isinstance(stop_sequence, str) and stop_sequence:
            metadata["stop_sequence"] = stop_sequence

        return metadata

    @staticmethod
    def _normalize_input_token_count_response(response: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {}

        if hasattr(response, "model_dump"):
            candidate = response.model_dump(exclude_none=True)
            if isinstance(candidate, dict):
                payload.update(candidate)
        elif isinstance(response, dict):
            payload.update(response)

        if hasattr(response, "__dict__"):
            payload.update(
                {
                    key: value
                    for key, value in vars(response).items()
                    if not key.startswith("_") and key not in payload and value is not None
                }
            )

        input_tokens = payload.get("input_tokens", getattr(response, "input_tokens", 0))
        if not isinstance(input_tokens, int) or isinstance(input_tokens, bool):
            input_tokens = 0

        normalized: dict[str, Any] = {
            "input_tokens": input_tokens,
        }

        context_management = payload.get("context_management")
        if isinstance(context_management, dict) and context_management:
            normalized["context_management"] = context_management

        return normalized

    @staticmethod
    def _extract_system_text_content(content: Any) -> str | None:
        if isinstance(content, str):
            text = content.strip()
            return text or None
        if isinstance(content, list):
            text_parts = [
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == ContentPartType.TEXT.value
            ]
            merged = " ".join(part for part in text_parts if isinstance(part, str) and part).strip()
            return merged or None
        if isinstance(content, dict):
            text_value = content.get("text")
            if isinstance(text_value, str):
                text = text_value.strip()
                return text or None
            return None
        if content is None:
            return None
        raise ValueError(
            f"Unsupported Anthropic system content type: {type(content).__name__}. "
            "Automatic string serialization is disabled."
        )

    @staticmethod
    def _extract_stream_delta_type(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is None:
            return None

        delta_type = getattr(delta, "type", None)
        if isinstance(delta_type, str) and delta_type:
            return delta_type

        if hasattr(delta, "thinking"):
            return "thinking_delta"
        if hasattr(delta, "text"):
            return "text_delta"
        if hasattr(delta, "partial_json"):
            return "input_json_delta"
        if hasattr(delta, "signature"):
            return "signature_delta"
        return None

    @staticmethod
    def _extract_partial_json_delta(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is None:
            return None
        partial_json = getattr(delta, "partial_json", None)
        if isinstance(partial_json, str):
            return partial_json
        return None

    @staticmethod
    def _extract_compaction_delta_content(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is None:
            return None
        content = getattr(delta, "content", None)
        if isinstance(content, str):
            return content
        return None

    @staticmethod
    def _extract_stream_error_message(chunk: Any) -> str:
        error = getattr(chunk, "error", None)
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                return message
        message = getattr(error, "message", None)
        if isinstance(message, str) and message.strip():
            return message
        if error is not None:
            error_text = str(error).strip()
            if error_text:
                return error_text
        raw_event = to_json_compatible(chunk)
        if raw_event:
            return "Anthropic stream error event without message: " + safe_json_dumps(
                raw_event,
                ensure_ascii=False,
                sort_keys=True,
            )
        return "Anthropic stream error event did not include provider error payload"

    @staticmethod
    def _extract_stream_error_type(chunk: Any) -> str | None:
        error = getattr(chunk, "error", None)
        if isinstance(error, dict):
            error_type = error.get("type")
            return str(error_type).strip() if error_type not in (None, "") else None
        error_type = getattr(error, "type", None)
        return str(error_type).strip() if error_type not in (None, "") else None

    @staticmethod
    def _iter_server_tool_result_items(content: Any) -> list[Any]:
        if isinstance(content, list):
            return content
        if content is None:
            return []
        return [content]

    def _extract_server_tool_result_error(self, content: Any) -> dict[str, Any] | None:
        items = self._iter_server_tool_result_items(content)
        if len(items) != 1:
            return None

        item = items[0]
        item_type = self._get_attr_or_item(item, "type", None)
        if not isinstance(item_type, str) or not (
            item_type.endswith("_tool_result_error") or item_type.endswith("_tool_error")
        ):
            return None

        error_payload: dict[str, Any] = {"type": item_type}
        error_code = self._get_attr_or_item(item, "error_code", None)
        if isinstance(error_code, str) and error_code:
            error_payload["error_code"] = error_code
        return error_payload

    @staticmethod
    def _build_invalid_stream_tool_input_payload(
        raw_input: str,
        *,
        reason: str,
        error: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "reason": reason,
            "raw": raw_input,
            "wrapped": {"INVALID_JSON": raw_input},
        }
        if isinstance(error, str) and error.strip():
            payload["error"] = error.strip()
        return payload

    @staticmethod
    def _resolve_stream_tool_input(
        state: dict[str, Any] | None,
        content_block: Any,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        content_input = getattr(content_block, "input", None) if content_block is not None else None
        if isinstance(content_input, dict):
            return content_input, None

        state_input: dict[str, Any] = {}
        if isinstance(state, dict):
            candidate_state_input = state.get("input")
            if isinstance(candidate_state_input, dict):
                state_input = candidate_state_input
            buffered_input = state.get("input_buffer")
            if isinstance(buffered_input, str) and buffered_input:
                try:
                    parsed = json.loads(buffered_input)
                except json.JSONDecodeError as exc:
                    return state_input, AnthropicProviderInteractionMixin._build_invalid_stream_tool_input_payload(
                        buffered_input,
                        reason="invalid_json",
                        error=str(exc),
                    )
                if isinstance(parsed, dict):
                    return parsed, None
                return state_input, AnthropicProviderInteractionMixin._build_invalid_stream_tool_input_payload(
                    buffered_input,
                    reason="non_object_json",
                    error="Tool input stream did not resolve to a JSON object.",
                )

        return state_input, None

    def _build_pending_stream_tool_calls(
        self,
        stream_blocks_by_index: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Flush tool_use blocks that never received content_block_stop.

        Streams can terminate mid tool-call (max_tokens, provider error, lost
        stop event). OpenAI's accumulator always flushes pending tool calls at
        stream end; this is the Anthropic equivalent. Valid buffered JSON is
        surfaced as an executable tool call, invalid JSON keeps the
        invalid_tool_arguments recovery payload.
        """
        pending_calls: list[dict[str, Any]] = []
        for block_index in sorted(stream_blocks_by_index):
            block_state = stream_blocks_by_index[block_index]
            if not isinstance(block_state, dict) or block_state.get("type") != "tool_use":
                continue

            tool_id = block_state.get("id")
            safe_name = block_state.get("name")
            if not (isinstance(tool_id, str) and tool_id and isinstance(safe_name, str) and safe_name):
                continue

            tool_input, invalid_tool_arguments = self._resolve_stream_tool_input(block_state, None)

            event: dict[str, Any] = {
                "type": ChunkType.TOOL_CALL.value,
                "id": tool_id,
                "tool_call_id": tool_id,
                "tool_use_id": tool_id,
                "name": safe_name,
                "tool_name": safe_name,
                "original_name": self._resolve_tool_name(safe_name),
                "args": tool_input,
                "provider": "anthropic",
                **({"invalid_tool_arguments": invalid_tool_arguments} if invalid_tool_arguments else {}),
            }
            caller = self._normalize_caller_payload(block_state.get("caller"))
            if caller:
                event["caller"] = caller
            pending_calls.append(event)
        return pending_calls

    @staticmethod
    def _extract_stream_signature_delta(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is None:
            return None
        signature = getattr(delta, "signature", None)
        if isinstance(signature, str) and signature:
            return signature
        if isinstance(delta, dict):
            raw_signature = delta.get("signature")
            if isinstance(raw_signature, str) and raw_signature:
                return raw_signature
        return None

    @staticmethod
    def _extract_raw_stream_thinking_delta(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is not None:
            thinking = getattr(delta, "thinking", None)
            if isinstance(thinking, str):
                return thinking
            if isinstance(delta, dict):
                raw_thinking = delta.get("thinking")
                if isinstance(raw_thinking, str):
                    return raw_thinking

        direct_thinking = getattr(chunk, "thinking", None)
        if isinstance(direct_thinking, str):
            return direct_thinking
        return None

    @staticmethod
    def _extract_raw_stream_text_delta(chunk: Any) -> str | None:
        delta = getattr(chunk, "delta", None)
        if delta is None:
            return None
        text = getattr(delta, "text", None)
        if isinstance(text, str):
            return text
        if isinstance(delta, dict):
            raw_text = delta.get("text")
            if isinstance(raw_text, str):
                return raw_text
        return None

    @staticmethod
    def _resolve_stream_text_delta(
        state: dict[str, Any] | None,
        raw_text: str,
        turn_text_watermark: str = "",
    ) -> tuple[str, str, str]:
        """Return (text_delta, next_block_text, next_turn_text_watermark).

        Anthropic's native Messages stream sends `text_delta.text` as an
        incremental delta scoped to the current content block. Some
        Claude-Code-compatible Messages endpoints send a cumulative snapshot in
        the same field instead. A non-Claude-backed gateway that re-shapes a
        foreign model's native stream into Anthropic's wire format can go one
        step further and snapshot cumulative-since-the-start-of-the-TURN
        (spanning earlier content blocks, e.g. after an interleaved tool_use
        block) rather than cumulative-since-this-block -- and it can keep
        doing that for every delta of a block, not just the first one. The
        block-local `current_text` guard alone cannot catch this because a
        freshly-started block's state is empty and has no memory of earlier
        blocks. `turn_text_watermark` tracks everything already emitted as
        `content_delta=True` this astream() call, so the (larger) turn-wide
        overlap is stripped first, before falling back to the block-local
        comparison -- this keeps genuine tiny incremental deltas untouched
        (they are never a prefix match against the much longer watermark)
        while still catching a turn-cumulative snapshot at any point in a
        block's lifetime, not only its first delta.
        """
        if not isinstance(raw_text, str) or raw_text == "":
            current_text = state.get("text", "") if isinstance(state, dict) else ""
            current_text = current_text if isinstance(current_text, str) else ""
            return "", current_text, turn_text_watermark

        current_text = state.get("text", "") if isinstance(state, dict) else ""
        if not isinstance(current_text, str):
            current_text = ""

        if turn_text_watermark:
            if raw_text == turn_text_watermark:
                return "", current_text, turn_text_watermark
            if raw_text.startswith(turn_text_watermark):
                suffix = raw_text[len(turn_text_watermark) :]
                return suffix, f"{current_text}{suffix}", turn_text_watermark + suffix

        if not current_text:
            return raw_text, raw_text, turn_text_watermark + raw_text

        if raw_text == current_text:
            return "", current_text, turn_text_watermark

        if raw_text.startswith(current_text):
            delta = raw_text[len(current_text) :]
            return delta, raw_text, turn_text_watermark + delta

        return raw_text, f"{current_text}{raw_text}", turn_text_watermark + raw_text

    def _serialize_stream_assistant_block_state(self, state: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(state, dict):
            return None

        block_type = str(state.get("type") or "").strip()
        if not block_type:
            return None

        if block_type == "thinking":
            payload: dict[str, Any] = {
                "type": "thinking",
                "provider": "anthropic",
                "thinking": str(state.get("thinking") or ""),
            }
            signature = state.get("signature")
            if isinstance(signature, str) and signature:
                payload["signature"] = signature
            if not payload["thinking"] and "signature" not in payload:
                return None
            return payload

        if block_type == "redacted_thinking":
            payload = {"type": "redacted_thinking", "provider": "anthropic"}
            data = state.get("data")
            if data is not None:
                payload["data"] = data
            signature = state.get("signature")
            if isinstance(signature, str) and signature:
                payload["signature"] = signature
            return payload if len(payload) > 1 else None

        if block_type == "text":
            return {"type": "text", "text": str(state.get("text") or "")}

        if block_type == "tool_use":
            tool_id = state.get("id")
            tool_name = state.get("name")
            if not (isinstance(tool_id, str) and tool_id and isinstance(tool_name, str) and tool_name):
                return None
            tool_input, _ = self._resolve_stream_tool_input(state, None)
            payload = {
                "type": "tool_use",
                "id": tool_id,
                "name": tool_name,
                "input": tool_input,
            }
            caller = self._normalize_caller_payload(state.get("caller"))
            if caller:
                payload["caller"] = caller
            return payload

        if block_type == "compaction":
            content = state.get("content")
            if not isinstance(content, str) or not content:
                return None
            return {"type": "compaction", "content": content}

        return None

    def _build_stream_assistant_blocks_snapshot(
        self,
        assistant_blocks_by_index: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        snapshot: list[dict[str, Any]] = []
        for block_index in sorted(assistant_blocks_by_index):
            block = self._serialize_stream_assistant_block_state(assistant_blocks_by_index[block_index])
            if block is not None:
                snapshot.append(block)
        return snapshot

    def _build_stream_assistant_blocks_metadata_chunk(
        self,
        assistant_blocks_by_index: dict[int, dict[str, Any]],
    ) -> dict[str, Any] | None:
        assistant_blocks = self._build_stream_assistant_blocks_snapshot(assistant_blocks_by_index)
        if not assistant_blocks:
            return None
        return {
            "type": ChunkType.RESPONSE_METADATA.value,
            "anthropic_assistant_blocks": assistant_blocks,
        }

    async def ainvoke(self, messages: list[Message]) -> Message:
        """비동기 호출 (비스트리밍)"""
        kwargs = self._prepare_request_kwargs(messages)
        tool_context_trace = _build_anthropic_tool_context_trace(
            self,
            kwargs,
            conversion_path="anthropic.messages.create.kwargs",
        )
        response = await self.client.messages.create(**kwargs)

        # Assistant 블록 원형 보존 (thinking/redacted_thinking/tool_use 포함)
        assistant_blocks = self._serialize_assistant_content_blocks(getattr(response, "content", None))
        tool_calls = self._extract_tool_calls_from_assistant_blocks(assistant_blocks)
        text_content = "".join(
            block.get("text", "")
            for block in assistant_blocks
            if isinstance(block, dict) and block.get("type") == ContentPartType.TEXT.value
        )

        metadata = self._extract_stop_metadata(response) or None
        container_metadata = self._extract_container_metadata(response)
        if container_metadata:
            if metadata is None:
                metadata = {}
            metadata["container"] = container_metadata

        # 캐시 사용량 로깅
        if hasattr(response, "usage"):
            logger.debug(
                f"[Anthropic Cache] Creation: {getattr(response.usage, 'cache_creation_input_tokens', 0)}, Read: {getattr(response.usage, 'cache_read_input_tokens', 0)}"
            )

        usage_metadata = self._extract_usage_metadata(getattr(response, "usage", None))
        if usage_metadata:
            if not metadata:
                metadata = {}
            metadata["usage"] = usage_metadata
            request_conditions = self._recorded_request_pricing_conditions()
            if request_conditions:
                metadata["request_pricing_conditions"] = request_conditions
        usage_details = self._extract_usage_metadata_details(getattr(response, "usage", None))
        if usage_details:
            if not metadata:
                metadata = {}
            metadata["usage_details"] = usage_details
        context_management = self._extract_context_management_metadata(response)
        if context_management:
            if not metadata:
                metadata = {}
            metadata["context_management"] = context_management
        if _tool_context_trace_has_applied_payload(tool_context_trace):
            if not metadata:
                metadata = {}
            metadata["tool_context_trace"] = tool_context_trace
        return Message(
            role="assistant",
            content=assistant_blocks if assistant_blocks else text_content,
            tool_calls=tool_calls,
            metadata=metadata,
        )

    async def acount_input_tokens(
        self,
        messages: list[Message],
        **request_overrides: Any,
    ) -> dict[str, Any]:
        count_kwargs = self._prepare_request_kwargs(messages)
        if request_overrides:
            count_kwargs.update(request_overrides)
        count_kwargs = self._prepare_input_token_count_kwargs(count_kwargs)
        response = await self.client.messages.count_tokens(**count_kwargs)
        return self._normalize_input_token_count_response(response)

    async def aupload_file(
        self,
        file: Any,
        **request_overrides: Any,
    ) -> dict[str, Any]:
        response = await self._resolve_files_api().upload(file=file, **request_overrides)
        return self._normalize_file_metadata_payload(response) or {}

    async def alist_files(self, **request_overrides: Any) -> dict[str, Any]:
        page_or_paginator = self._resolve_files_api().list(**request_overrides)
        page = await page_or_paginator if hasattr(page_or_paginator, "__await__") else page_or_paginator
        return self._normalize_files_page_payload(page)

    async def aretrieve_file_metadata(
        self,
        file_id: str,
        **request_overrides: Any,
    ) -> dict[str, Any]:
        response = await self._resolve_files_api().retrieve_metadata(file_id, **request_overrides)
        return self._normalize_file_metadata_payload(response) or {}

    async def adelete_file(
        self,
        file_id: str,
        **request_overrides: Any,
    ) -> dict[str, Any]:
        response = await self._resolve_files_api().delete(file_id, **request_overrides)
        return self._normalize_sdk_payload(response) or {}

    async def adownload_file(
        self,
        file_id: str,
        **request_overrides: Any,
    ) -> bytes:
        response = await self._resolve_files_api().download(file_id, **request_overrides)
        try:
            return await response.read()
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                await close()

    async def astream(self, messages: list[Message]) -> AsyncGenerator:
        """비동기 스트리밍"""
        kwargs = self._prepare_request_kwargs(messages)
        tool_context_trace = _build_anthropic_tool_context_trace(
            self,
            kwargs,
            conversion_path="anthropic.messages.stream.kwargs",
        )
        stream_blocks_by_index: dict[int, dict[str, Any]] = {}
        assistant_blocks_by_index: dict[int, dict[str, Any]] = {}
        observed_tool_use_ids: list[str] = []
        turn_text_watermark: str = ""

        if _tool_context_trace_has_applied_payload(tool_context_trace):
            yield {"type": ChunkType.RESPONSE_METADATA.value, "tool_context_trace": tool_context_trace}

        # 스트리밍 시작
        async with self.client.messages.stream(**kwargs) as stream:
            async for chunk in stream:
                if chunk.type == "thinking_delta":
                    state = stream_blocks_by_index.get(0)
                    raw_thinking = self._extract_raw_stream_thinking_delta(chunk)
                    if isinstance(state, dict) and isinstance(raw_thinking, str):
                        state["thinking"] = f"{state.get('thinking', '')}{raw_thinking}"
                    thought_text = self._extract_thinking_text(chunk)
                    if thought_text:
                        logger.info(
                            f"[Claude Provider] Emitting thinking chunk, length: {len(thought_text)}, preview: {thought_text[:50]}..."
                        )
                        # Emit the reasoning chunk immediately so the UI can render it in real time.
                        yield {"type": ChunkType.THINKING.value, "content": thought_text, "provider": "anthropic"}
                    continue

                if chunk.type == "content_block_delta":
                    delta_type = self._extract_stream_delta_type(chunk)
                    if delta_type == "thinking_delta":
                        index = getattr(chunk, "index", None)
                        state = stream_blocks_by_index.get(index) if isinstance(index, int) else None
                        raw_thinking = self._extract_raw_stream_thinking_delta(chunk)
                        if isinstance(state, dict) and isinstance(raw_thinking, str):
                            state["thinking"] = f"{state.get('thinking', '')}{raw_thinking}"
                        thought_text = self._extract_thinking_text(chunk)
                        if thought_text:
                            yield {"type": ChunkType.THINKING.value, "content": thought_text, "provider": "anthropic"}
                        continue

                    if delta_type == "text_delta":
                        index = getattr(chunk, "index", None)
                        state = stream_blocks_by_index.get(index) if isinstance(index, int) else None
                        raw_text = self._extract_raw_stream_text_delta(chunk)
                        if not isinstance(raw_text, str):
                            continue
                        text_delta, next_text, turn_text_watermark = self._resolve_stream_text_delta(
                            state, raw_text, turn_text_watermark
                        )
                        if isinstance(state, dict):
                            state["text"] = next_text
                        if text_delta:
                            yield {
                                "type": ChunkType.CONTENT.value,
                                "content": text_delta,
                                "content_delta": True,
                                "provider": "anthropic",
                            }
                        continue

                    if delta_type == "input_json_delta":
                        index = getattr(chunk, "index", None)
                        partial_json = self._extract_partial_json_delta(chunk)
                        state = stream_blocks_by_index.get(index) if isinstance(index, int) else None
                        if not state or partial_json is None:
                            continue
                        state["input_buffer"] = f"{state.get('input_buffer', '')}{partial_json}"
                        if state.get("type") == "tool_use" and state.get("id") and state.get("name"):
                            input_buffer = str(state["input_buffer"])
                            emitted_offset = _resolve_tool_call_partial_emit_offset(
                                state, current_length=len(input_buffer)
                            )
                            if emitted_offset is not None:
                                yield _build_tool_call_partial_event(
                                    tool_call_id=str(state["id"]),
                                    tool_name=str(state["name"]),
                                    partial_arguments=input_buffer,
                                    emitted_offset=emitted_offset,
                                )
                        continue
                    if delta_type == "compaction_delta":
                        index = getattr(chunk, "index", None)
                        compaction_content = self._extract_compaction_delta_content(chunk)
                        state = stream_blocks_by_index.get(index) if isinstance(index, int) else None
                        if not state or compaction_content is None:
                            continue
                        state["content"] = f"{state.get('content', '')}{compaction_content}"
                        yield {
                            "type": ChunkType.RESPONSE_METADATA.value,
                            "compaction": {
                                "content": state["content"],
                            },
                        }
                        continue
                    if delta_type == "signature_delta":
                        index = getattr(chunk, "index", None)
                        state = stream_blocks_by_index.get(index) if isinstance(index, int) else None
                        signature = self._extract_stream_signature_delta(chunk)
                        if isinstance(state, dict) and isinstance(signature, str) and signature:
                            state["signature"] = signature
                            metadata_chunk = self._build_stream_assistant_blocks_metadata_chunk(assistant_blocks_by_index)
                            if metadata_chunk:
                                yield metadata_chunk
                        continue
                elif chunk.type == "content_block_start":
                    if hasattr(chunk, "content_block") and hasattr(chunk.content_block, "type"):
                        block_type = chunk.content_block.type
                        block_index = getattr(chunk, "index", None)
                        if isinstance(block_index, int):
                            initial_input = getattr(chunk.content_block, "input", None)
                            block_state = {
                                "type": block_type,
                                "id": getattr(chunk.content_block, "id", None),
                                "name": getattr(chunk.content_block, "name", None),
                                "input": initial_input if isinstance(initial_input, dict) else {},
                                "input_buffer": "",
                                "partial_emit_length": 0,
                                "thinking": getattr(chunk.content_block, "thinking", None)
                                if isinstance(getattr(chunk.content_block, "thinking", None), str)
                                else "",
                                "text": getattr(chunk.content_block, "text", None)
                                if isinstance(getattr(chunk.content_block, "text", None), str)
                                else "",
                                "content": getattr(chunk.content_block, "content", None)
                                if isinstance(getattr(chunk.content_block, "content", None), str)
                                else "",
                                "caller": self._normalize_caller_payload(getattr(chunk.content_block, "caller", None)),
                            }
                            signature = getattr(chunk.content_block, "signature", None)
                            if isinstance(signature, str) and signature:
                                block_state["signature"] = signature
                            data = getattr(chunk.content_block, "data", None)
                            if data is not None:
                                block_state["data"] = data
                            stream_blocks_by_index[block_index] = block_state
                            assistant_blocks_by_index[block_index] = block_state
                        logger.info(f"[Anthropic Stream] content_block_start type: {block_type}")

                        # 디버그: 블록의 모든 속성 로깅
                        if block_type in [
                            "server_tool_use",
                            "code_execution_tool_result",
                            "bash_execution_tool_result",
                        ]:
                            logger.info(f"[Anthropic Stream] Block attributes: {dir(chunk.content_block)}")
                            if hasattr(chunk.content_block, "name"):
                                logger.info(f"[Anthropic Stream] Block name: {chunk.content_block.name}")

                        # 도구 호출 시작 (UTCP 도구)
                        if block_type == "tool_use":
                            safe_name = chunk.content_block.name
                            original_name = self._resolve_tool_name(safe_name)
                            logger.info(f"[Anthropic Stream] UTCP tool call start: {original_name} (raw: {safe_name})")
                            observed_tool_use_id = getattr(chunk.content_block, "id", None)
                            if isinstance(observed_tool_use_id, str) and observed_tool_use_id:
                                observed_tool_use_ids.append(observed_tool_use_id)
                            event = {
                                "type": ChunkType.TOOL_CALL_START.value,
                                "id": chunk.content_block.id,
                                "tool_call_id": chunk.content_block.id,
                                "tool_use_id": chunk.content_block.id,
                                "name": safe_name,
                                "tool_name": safe_name,
                                "provider": "anthropic",
                            }
                            caller = self._normalize_caller_payload(getattr(chunk.content_block, "caller", None))
                            if caller:
                                event["caller"] = caller
                            yield event

                        # 네이티브 도구 호출 시작 (Claude native tools)
                        elif block_type == "server_tool_use":
                            tool_name = chunk.content_block.name
                            logger.info(f"[Anthropic Stream] Server tool call start: {tool_name}")

                            # ✅ Native tool detection - 도구 호출 시작
                            normalized_name = self._normalize_native_tool_name(tool_name)
                            if normalized_name:
                                logger.info(
                                    f"[Anthropic Stream] Native tool detected: {tool_name} -> {normalized_name}"
                                )
                                yield {
                                    "type": SegmentType.NATIVE_TOOL_CALL.value,
                                    "tool_name": normalized_name,
                                    "provider": "claude",
                                    "data": {
                                        "tool_id": chunk.content_block.id,
                                        "status": "calling",
                                        "actual_tool": tool_name,
                                    },
                                }

                        # ✅ Web search result - 검색 결과 수신
                        elif block_type == "web_search_tool_result":
                            logger.info("[Anthropic Stream] Web search result received")
                            # 결과 데이터 추출
                            result_data = {
                                "tool_use_id": getattr(chunk.content_block, "tool_use_id", None),
                                "results": [],
                            }

                            content = getattr(chunk.content_block, "content", None)
                            result_error = self._extract_server_tool_result_error(content)
                            if result_error:
                                result_data["error"] = result_error
                            else:
                                for item in self._iter_server_tool_result_items(content):
                                    if self._get_attr_or_item(item, "type", None) != "web_search_result":
                                        continue
                                    result_payload = {
                                        "url": self._get_attr_or_item(item, "url", ""),
                                        "title": self._get_attr_or_item(item, "title", ""),
                                        "page_age": self._get_attr_or_item(item, "page_age", ""),
                                    }
                                    encrypted_content = self._get_attr_or_item(item, "encrypted_content", None)
                                    if isinstance(encrypted_content, str) and encrypted_content:
                                        result_payload["encrypted_content"] = encrypted_content
                                    result_data["results"].append(result_payload)

                            yield {
                                "type": "native_tool_result",
                                "tool_name": "web_search",
                                "provider": "claude",
                                "data": result_data,
                            }

                        # ✅ Web fetch result - 웹 페이지 fetch 결과
                        elif block_type == "web_fetch_tool_result":
                            logger.info("[Anthropic Stream] Web fetch result received")
                            result_data = {
                                "tool_use_id": getattr(chunk.content_block, "tool_use_id", None),
                                "url": None,
                                "content_length": 0,
                            }

                            content = getattr(chunk.content_block, "content", None)
                            result_error = self._extract_server_tool_result_error(content)
                            if result_error:
                                result_data["error"] = result_error
                            else:
                                for item in self._iter_server_tool_result_items(content):
                                    if self._get_attr_or_item(item, "type", None) != "web_fetch_result":
                                        continue
                                    result_data["url"] = self._get_attr_or_item(item, "url", None)
                                    retrieved_at = self._get_attr_or_item(item, "retrieved_at", None)
                                    if isinstance(retrieved_at, str) and retrieved_at:
                                        result_data["retrieved_at"] = retrieved_at

                                    fetched_content = self._get_attr_or_item(item, "content", None)
                                    document_type = self._get_attr_or_item(fetched_content, "type", None)
                                    if isinstance(document_type, str) and document_type:
                                        result_data["document_type"] = document_type

                                    document_title = self._get_attr_or_item(fetched_content, "title", None)
                                    if isinstance(document_title, str) and document_title:
                                        result_data["document_title"] = document_title

                                    citations = self._get_attr_or_item(fetched_content, "citations", None)
                                    citations_enabled = self._get_attr_or_item(citations, "enabled", None)
                                    if isinstance(citations_enabled, bool):
                                        result_data["citations_enabled"] = citations_enabled

                                    source = self._get_attr_or_item(fetched_content, "source", None)
                                    source_type = self._get_attr_or_item(source, "type", None)
                                    if isinstance(source_type, str) and source_type:
                                        result_data["document_source_type"] = source_type

                                    media_type = self._get_attr_or_item(source, "media_type", None)
                                    if isinstance(media_type, str) and media_type:
                                        result_data["document_media_type"] = media_type

                                    source_data = self._get_attr_or_item(source, "data", None)
                                    if isinstance(source_data, str):
                                        result_data["content_length"] = len(source_data)
                                        continue

                                    text_content = self._get_attr_or_item(item, "text", "")
                                    result_data["content_length"] = len(text_content) if text_content else 0

                            yield {
                                "type": "native_tool_result",
                                "tool_name": "web_fetch",
                                "provider": "claude",
                                "data": result_data,
                            }

                        elif block_type == "tool_search_tool_result":
                            logger.info("[Anthropic Stream] Tool search result received")
                            result_data = {
                                "tool_use_id": getattr(chunk.content_block, "tool_use_id", None),
                                "tool_references": [],
                            }

                            content = getattr(chunk.content_block, "content", None)
                            result_error = self._extract_server_tool_result_error(content)
                            if result_error:
                                result_data["error"] = result_error
                            else:
                                for item in self._iter_server_tool_result_items(content):
                                    if self._get_attr_or_item(item, "type", None) != "tool_search_tool_search_result":
                                        continue
                                    tool_references = self._normalize_tool_search_references(
                                        self._get_attr_or_item(item, "tool_references", None)
                                    )
                                    if not tool_references:
                                        continue
                                    result_data["tool_references"] = tool_references
                                    result_data["tool_count"] = len(tool_references)

                            yield {
                                "type": "native_tool_result",
                                "tool_name": "tool_search",
                                "provider": "claude",
                                "data": result_data,
                            }

                        # ✅ Code execution result - 코드 실행 결과
                        # 실제 블록 타입: text_editor_code_execution_tool_result, bash_code_execution_tool_result
                        elif block_type in [
                            "text_editor_code_execution_tool_result",
                            "bash_code_execution_tool_result",
                            "code_execution_tool_result",
                        ]:
                            logger.info(f"[Anthropic Stream] Code execution result received: {block_type}")

                            result_data = {
                                "tool_use_id": getattr(chunk.content_block, "tool_use_id", None),
                                "output": None,
                                "error": None,
                                "execution_type": (
                                    "code_execution"
                                    if block_type == "code_execution_tool_result"
                                    else "bash" if "bash" in block_type else "text_editor"
                                ),
                            }

                            # content는 단일 객체 (리스트 아님)
                            # 구조: content = { type: "bash_code_execution_result", stdout: "...", stderr: "...", return_code: 0 }
                            if hasattr(chunk.content_block, "content"):
                                content_obj = chunk.content_block.content
                                content_type = self._get_attr_or_item(content_obj, "type", None)

                                logger.info(f"[Anthropic Stream] Content type: {content_type}")

                                # Bash 실행 결과
                                if content_type in {"bash_code_execution_result", "code_execution_result"}:
                                    stdout = self._get_attr_or_item(content_obj, "stdout", "")
                                    stderr = self._get_attr_or_item(content_obj, "stderr", "")
                                    return_code = self._get_attr_or_item(content_obj, "return_code", None)
                                    content_payload = self._get_attr_or_item(content_obj, "content", None)

                                    if stdout:
                                        result_data["output"] = stdout
                                    if stderr:
                                        result_data["error"] = stderr

                                    result_data["return_code"] = return_code
                                    if isinstance(content_payload, list) and content_payload:
                                        result_data["content"] = content_payload
                                    logger.info(
                                        f"[Anthropic Stream] Code execution result - stdout: {len(stdout)}, stderr: {len(stderr)}, return_code: {return_code}"
                                    )

                                # Text editor 실행 결과
                                elif content_type == "text_editor_code_execution_result":
                                    # View 결과
                                    if self._get_attr_or_item(content_obj, "content", None):
                                        result_data["output"] = self._get_attr_or_item(content_obj, "content", "")

                                    # Edit 결과 (diff 라인)
                                    if self._get_attr_or_item(content_obj, "lines", None):
                                        lines = self._get_attr_or_item(content_obj, "lines", [])
                                        result_data["output"] = "\n".join(lines)

                                    logger.info("[Anthropic Stream] Text editor result extracted")

                                # 에러 결과
                                elif content_type and "error" in content_type:
                                    error_code = self._get_attr_or_item(content_obj, "error_code", "unknown")
                                    result_data["error"] = f"Error: {error_code}"
                                    logger.info(f"[Anthropic Stream] Error result: {error_code}")

                            logger.info(
                                f"[Anthropic Stream] Final result - output: {len(result_data['output'] or '') > 0}, error: {len(result_data['error'] or '') > 0}"
                            )

                            event_data = {
                                "type": SegmentType.NATIVE_TOOL_RESULT.value,
                                "tool_name": "code_execution",
                                "provider": "claude",
                                "data": result_data,
                            }
                            logger.info(f"[Anthropic Stream] 🚀 YIELDING EVENT: {event_data}")
                            yield event_data
                elif chunk.type == "content_block_stop":
                    # 도구 호출 완료
                    block_index = getattr(chunk, "index", None)
                    block_state = stream_blocks_by_index.pop(block_index, None) if isinstance(block_index, int) else None
                    content_block = getattr(chunk, "content_block", None)
                    block_type = getattr(content_block, "type", None) or (
                        block_state.get("type") if isinstance(block_state, dict) else None
                    )
                    if block_type in {"tool_use", "server_tool_use"}:
                        tool_name = getattr(content_block, "name", None) or (
                            block_state.get("name") if isinstance(block_state, dict) else None
                        )
                        tool_id = getattr(content_block, "id", None) or (
                            block_state.get("id") if isinstance(block_state, dict) else None
                        )
                        tool_input, invalid_tool_arguments = self._resolve_stream_tool_input(block_state, content_block)
                        caller = self._normalize_caller_payload(
                            getattr(content_block, "caller", None)
                            or (block_state.get("caller") if isinstance(block_state, dict) else None)
                        )

                        # ✅ 네이티브 도구와 UTCP 도구 구분 (web_fetch/code_execution alias 포함)
                        normalized_native_name = self._normalize_native_tool_name(tool_name)
                        if block_type == "server_tool_use" and not normalized_native_name:
                            # server_tool_use는 Anthropic native 경로로 간주
                            normalized_native_name = tool_name
                        is_native_tool = bool(normalized_native_name)

                        if is_native_tool:
                            # ✅ 네이티브 도구: native_tool_update만 발생 (tool_call 발생하지 않음)
                            yield {
                                "type": "native_tool_update",
                                "tool_name": normalized_native_name,
                                "provider": "claude",
                                "data": {
                                    "tool_id": tool_id,
                                    "query": tool_input.get("query") or tool_input.get("url"),
                                    "status": "executing",
                                },
                            }
                        else:
                            # ✅ UTCP 도구: tool_call 이벤트 발생 (우리가 실행해야 함)
                            safe_name = tool_name
                            original_name = self._resolve_tool_name(safe_name)

                            yield {
                                "type": ChunkType.TOOL_CALL.value,
                                # OpenAI-shaped consumers (streaming tool scheduler,
                                # pre-execution SSE builder) resolve ids via "id";
                                # keep all canonical identity aliases so Anthropic-compatible
                                # Messages endpoints project live tool segments exactly once.
                                "id": tool_id,
                                "tool_call_id": tool_id,
                                "tool_use_id": tool_id,
                                "name": safe_name,
                                "tool_name": safe_name,
                                "original_name": original_name,
                                "args": tool_input,
                                "provider": "anthropic",
                                **({"invalid_tool_arguments": invalid_tool_arguments} if invalid_tool_arguments else {}),
                                **({"caller": caller} if caller else {}),
                            }

                        logger.info(f"[Anthropic Stream] Tool call complete: {tool_name}")
                    if block_type in {"thinking", "redacted_thinking", "compaction"}:
                        metadata_chunk = self._build_stream_assistant_blocks_metadata_chunk(assistant_blocks_by_index)
                        if metadata_chunk:
                            yield metadata_chunk
                elif chunk.type == "message_delta":
                    metadata_chunk: dict[str, Any] = {
                        "type": ChunkType.RESPONSE_METADATA.value,
                        **self._extract_stop_metadata(getattr(chunk, "delta", None)),
                    }
                    if _tool_context_trace_has_applied_payload(tool_context_trace):
                        metadata_chunk["tool_context_trace"] = tool_context_trace
                    usage_metadata = self._extract_usage_metadata(getattr(chunk, "usage", None))
                    if usage_metadata:
                        metadata_chunk["usage"] = usage_metadata
                        # Conditions explain how the usage above is priced, so they
                        # ride with it: attaching them on their own would emit a
                        # metadata chunk where the stream previously emitted none.
                        request_conditions = self._recorded_request_pricing_conditions()
                        if request_conditions:
                            metadata_chunk["request_pricing_conditions"] = request_conditions
                    usage_details = self._extract_usage_metadata_details(getattr(chunk, "usage", None))
                    if usage_details:
                        metadata_chunk["usage_details"] = usage_details
                    context_management = self._extract_context_management_metadata(chunk)
                    if context_management:
                        metadata_chunk["context_management"] = context_management
                    if len(metadata_chunk) > 1:
                        yield metadata_chunk
                elif chunk.type == "error":
                    error_payload = getattr(chunk, "error", None)
                    stream_error: dict[str, Any] = {
                        "type": "stream_error",
                        "error": self._extract_stream_error_message(chunk),
                        "provider_raw_error": normalize_raw_error_snapshot(error_payload or chunk),
                        "provider_raw_event": to_json_compatible(chunk),
                    }
                    error_type = self._extract_stream_error_type(chunk)
                    if error_type:
                        stream_error["error_type"] = error_type
                    yield stream_error

            # Stream이 content_block_stop 없이 끝난 tool_use 블록은 stop_reason과
            # 무관하게 플러시한다. (max_tokens 절단, 유실된 stop 이벤트 등)
            # 그렇지 않으면 재귀 루프가 tool_calls 없음으로 판단해 턴을 조용히 종료한다.
            for pending_tool_call in self._build_pending_stream_tool_calls(stream_blocks_by_index):
                yield pending_tool_call

            # UTCP tool_use 활동이 관측된 스트림임을 메타데이터로 남겨,
            # 실행 가능한 tool_call이 유실된 경우 재귀 루프의
            # missing_executable_tool_call fail-closed 가드가 작동하게 한다.
            if observed_tool_use_ids:
                yield {
                    "type": ChunkType.RESPONSE_METADATA.value,
                    "generic_function_call_activity_observed": True,
                    "generic_function_call_ids": list(observed_tool_use_ids),
                }

            # Stream 종료 후 최종 assistant 블록을 원형 보존하여 다음 턴에 재주입 가능하게 유지
            try:
                final_message = await stream.get_final_message()
                assistant_blocks = self._serialize_assistant_content_blocks(getattr(final_message, "content", None))
                metadata_chunk: dict[str, Any] = {
                    "type": ChunkType.RESPONSE_METADATA.value,
                    **self._extract_stop_metadata(final_message),
                }
                if _tool_context_trace_has_applied_payload(tool_context_trace):
                    metadata_chunk["tool_context_trace"] = tool_context_trace
                container_metadata = self._extract_container_metadata(final_message)
                if container_metadata:
                    metadata_chunk["container"] = container_metadata

                if assistant_blocks:
                    metadata_chunk["anthropic_assistant_blocks"] = assistant_blocks

                usage_metadata = self._extract_usage_metadata(getattr(final_message, "usage", None))
                if usage_metadata:
                    metadata_chunk["usage"] = usage_metadata
                    request_conditions = self._recorded_request_pricing_conditions()
                    if request_conditions:
                        metadata_chunk["request_pricing_conditions"] = request_conditions
                usage_details = self._extract_usage_metadata_details(getattr(final_message, "usage", None))
                if usage_details:
                    metadata_chunk["usage_details"] = usage_details
                context_management = self._extract_context_management_metadata(final_message)
                if context_management:
                    metadata_chunk["context_management"] = context_management

                if len(metadata_chunk) > 1:
                    yield metadata_chunk
            except Exception as exc:
                logger.warning("[Anthropic Stream] Failed to preserve final assistant blocks: %s", exc)

    def bind_tools(self, tools: list[dict[str, Any]]):
        """도구 바인딩"""
        self.config["tools"] = tools
        return self
